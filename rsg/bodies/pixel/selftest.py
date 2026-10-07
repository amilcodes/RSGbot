"""The pre-run self-test of the PixelBody (runs inside the AGENT process).

A pause-tier ruleset run refuses to start unless it passes (:func:`require_selftest_pass`);
so does a realtime ruleset run, without the pause check. Two phases, because the settings
are read from the title screen before the world loads and everything else needs a world:

``title`` phase
    * ``window``: exactly one game window; the captured frame has the profile's size.
    * ``font_atlas``: the font page loads from the user's jar and covers the F3 characters.
    * ``settings``: the settings procedure (``settings_plan("title")`` from M04) clicks through
      the options screens with ``click_widget`` and reads each one; the client profile must
      verify (FOV, difficulty Easy, GUI scale, render distance, ... ; ``SettingsVerification``).

``world`` phase (world loaded, in game, F3 open)
    * ``window``, ``font_atlas`` as above.
    * ``f3_read``: a live frame parses to an F3 readout with position, facing and dimension.
    * ``aim_gain``: a calibrated gain exists for this machine and profile, or is calibrated now
      (``calibrate_aim=True``) from F3 readings and saved.
    * ``input_latency`` (the F3 round trip): inject N mouse counts, poll frames until the F3
      facing changes (end-to-end input latency), inject -N, and require the facing to return
      to the start reading.
    * ``pause_freeze`` (pause tier): the PauseController's own self-test with the chosen
      variant (pause, confirm from pixels, resume, confirm), plus a longer frozen-frame sample
      while paused: the pause screen must be shown, and the F3 position is read at the start
      and at the end of the sample (both inside the pause; F3 is read through the Esc menu's
      dim). Either an unchanged position or a frozen frame sample is positive evidence the
      world froze; a moving view or a changed position fails, and so does no evidence at all.
      Skipped in the realtime tier.
    * ``capture_rate``: about a second of back-to-back grabs must reach
      :data:`MIN_CAPTURE_FPS` (required in the realtime tier, advisory in the pause tier).
    * ``settings`` from the pause menu when the chosen variant is the Esc menu (otherwise
      the title phase's result is required).

The start gate (:func:`require_selftest_pass`) derives what must pass from the RULESET, not
from the reports it is handed: :func:`required_checks` (+ ``pause_freeze`` in the pause tier,
+ ``capture_rate`` in the realtime tier), every report made under the run's tier, at least one
world-phase report, and the pause check made with a variant the ruleset allows.
:func:`combined_ok` merges the phases: every required check must pass in some phase.
"""

from __future__ import annotations

import asyncio
import time
from enum import StrEnum
from typing import Any, Awaitable, Callable, Iterable, Literal, Protocol, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.clock import PauseController, PauseReason, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation, Unavailable
from rsg.core.observation import F3Readout, ObsChannel, ScreenType
from rsg.core.ruleset import Ruleset, TimingTier
from rsg.core.units import Facing, yaw_delta
from rsg.shell.errors import FocusLost, InputKilled

from .aim import AimCalibrationError, AimGainStore, calibrate_aim_gain
from .body import PixelBody
from .events import AimCalibrated, SelfTestCompleted

F3_CHARSET = "XYZ: Block Chunk Facing Towards in ( / ) 0123456789.- minecraft:overworld"

MIN_CAPTURE_FPS = 20.0
"""The spec's capture-rate floor (20+ Hz) for the pixel loop."""

BASE_REQUIRED_CHECKS: frozenset[str] = frozenset({"window", "font_atlas", "settings", "f3_read", "aim_gain", "input_latency"})
"""Checks every ruleset run needs, whatever the tier."""


def required_checks(ruleset: Ruleset) -> frozenset[str]:
    """What a run under ``ruleset`` must pass: the base checks, plus ``pause_freeze`` in the
    pause tier or ``capture_rate`` in the realtime tier."""
    extra = {"pause_freeze"} if ruleset.timing_tier is TimingTier.PAUSE else {"capture_rate"}
    return BASE_REQUIRED_CHECKS | extra


class CheckStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    SKIPPED = "skipped"
    NOT_CONFIGURED = "not_configured"


class SelfTestCheck(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    status: CheckStatus
    required: bool
    detail: str = ""
    metrics: dict[str, Any] = Field(default_factory=dict)


class SelfTestReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    phase: Literal["title", "world"]
    tier: str
    variant: str | None
    checks: tuple[SelfTestCheck, ...]
    duration_s: float

    @property
    def ok(self) -> bool:
        return all(c.status is CheckStatus.PASS for c in self.checks if c.required)

    def get(self, name: str) -> SelfTestCheck | None:
        return next((c for c in self.checks if c.name == name), None)

    def names(self, status: CheckStatus) -> list[str]:
        return [c.name for c in self.checks if c.status is status]

    def summary(self) -> str:
        head = f"pixel self-test ({self.phase}, {self.tier} tier): {'PASS' if self.ok else 'FAIL'}"
        lines = [head] + [f"  {c.status.value:>14}  {c.name}{' (required)' if c.required else ''}: {c.detail}" for c in self.checks]
        return "\n".join(lines)


def combined_ok(reports: Iterable[SelfTestReport], ruleset: Ruleset | None = None) -> tuple[bool, list[str]]:
    """Every required check must pass in some phase; returns (ok, missing).

    With ``ruleset`` the required set is :func:`required_checks` (what the run needs); without
    it, the checks the given reports marked required (a summary of those reports only).
    """
    reps = list(reports)
    required = set(required_checks(ruleset)) if ruleset is not None else {c.name for r in reps for c in r.checks if c.required}
    passed = {c.name for r in reps for c in r.checks if c.status is CheckStatus.PASS}
    missing = sorted(required - passed)
    return (bool(reps) and not missing), missing


def selftest_problems(reports: SelfTestReport | Iterable[SelfTestReport], ruleset: Ruleset, facts: Any = None) -> list[str]:
    """Why ``reports`` do not let a run under ``ruleset`` start (empty: they do).

    ``facts`` (a FactBase) decides whether F3+Esc is an allowed pause variant (V20); without
    it only the Esc menu is accepted in ruleset runs.
    """
    from . import pause_variants_for  # the package imports this module's dependencies first

    reps = [reports] if isinstance(reports, SelfTestReport) else list(reports)
    if not reps:
        return ["no self-test report"]
    tier = ruleset.timing_tier.value
    problems = [f"a {r.phase}-phase report was made under the {r.tier} tier, the run is {tier}" for r in reps if r.tier != tier]
    usable = [r for r in reps if r.tier == tier]
    if not any(r.phase == "world" for r in usable):
        problems.append("no world-phase report (f3_read, aim_gain, input_latency and the pause check need a loaded world)")
    ok, missing = combined_ok(usable, ruleset)
    if missing:
        problems.append("not passed: " + ", ".join(missing))
    if ruleset.timing_tier is TimingTier.PAUSE:
        allowed = {v.value for v in pause_variants_for(ruleset, facts)}
        for r in usable:
            pf = r.get("pause_freeze")
            if pf is not None and pf.status is CheckStatus.PASS and r.variant not in allowed:
                problems.append(f"the pause check used {r.variant!r}, the ruleset allows {sorted(allowed)}")
    return problems


def require_selftest_pass(reports: SelfTestReport | Iterable[SelfTestReport], ruleset: Ruleset, *, facts: Any = None) -> None:
    """Refuse to start a ruleset run whose self-test did not pass (no-op outside ruleset runs).

    What must pass comes from the ruleset (:func:`selftest_problems`), never from the reports.
    """
    if not ruleset.mode.is_ruleset:
        return
    problems = selftest_problems(reports, ruleset, facts)
    if problems:
        raise RulesetViolation(f"the pixel self-test did not pass ({'; '.join(problems)}); a {ruleset.timing_tier.value}-tier ruleset run refuses to start")


# ------------------------------------------------------------------------------------------------------------
# settings procedure


class SettingsNavigator(Protocol):
    """What the settings procedure needs from a body."""

    async def current_menu(self) -> str | None: ...

    async def click(self, widget: str) -> bool: ...

    async def read(self) -> Any: ...


class SettingsNavigationError(RuntimeError):
    pass


async def run_settings_procedure(navigator: SettingsNavigator, checker: Any, settings: Settings, start: Literal["title", "pause_menu"]) -> Any:
    """Execute ``settings_plan(start)`` (M04) and verify the profile. Returns ``SettingsVerification``."""
    from rsg.perception.gui.settings_check import settings_plan

    reads: list[Any] = []
    for step in settings_plan(start):
        menu = await navigator.current_menu()
        if step.expect_menu is not None and menu != step.expect_menu:
            raise SettingsNavigationError(f"expected the {step.expect_menu!r} screen before {step.action} {step.widget or ''}, saw {menu!r}")
        if step.action == "click":
            assert step.widget is not None
            if not await navigator.click(step.widget):
                raise SettingsNavigationError(f"could not click {step.widget!r} on {menu!r}")
        else:
            reads.append(await navigator.read())
    return checker.verify(reads, settings.client)


class BodySettingsNavigator:
    """SettingsNavigator over a PixelBody (click_widget through the input policy)."""

    def __init__(self, body: PixelBody, checker: Any) -> None:
        self.body = body
        self.checker = checker

    async def current_menu(self) -> str | None:
        await self.body.observe(frozenset({ObsChannel.SCREEN}))
        return self.body.view.screen_menu

    async def click(self, widget: str) -> bool:
        return (await self.body.click_widget(widget)).ok

    async def read(self) -> Any:
        await self.body.observe(frozenset({ObsChannel.SCREEN}))
        assert self.body.last_frame is not None
        return self.checker.read(self.body.last_frame)


def checker_from_body(body: PixelBody) -> Any:
    """A SettingsChecker over the body's ScreenSource context (NotConfigured without a language table)."""
    from rsg.perception.gui.settings_check import SettingsChecker

    src = body.source(ObsChannel.SCREEN)
    if src is not None and hasattr(src, "ctx"):
        return SettingsChecker(src.ctx)
    raise NotConfigured("body_pixel.selftest", "the settings check needs the M04 ScreenSource (client jar)")


def jar_font_check(settings: Settings) -> dict[str, Any]:
    """Load the font page from the user's jar; NotConfigured without a jar."""
    from rsg.core.assets import JarAssetSource
    from rsg.perception.text import BitmapFont

    jar = settings.require("paths.client_jar_path", component="body_pixel.selftest", what="set paths.client_jar_path to your 1.16.1 client jar")
    font = BitmapFont.from_assets(JarAssetSource(jar))
    return {"fingerprint": font.fingerprint, "glyphs": len(font.chars()), "f3_charset": font.supports(F3_CHARSET)}


# ------------------------------------------------------------------------------------------------------------
# the self-test


class PixelSelfTest:
    def __init__(
        self,
        body: PixelBody,
        settings: Settings,
        ruleset: Ruleset,
        *,
        pause: PauseController | None = None,
        publish: Callable[[Any], Any] | None = None,
        font_check: Callable[[], dict[str, Any]] | None = None,
        settings_checker: Any | None = None,
        navigator: SettingsNavigator | None = None,
        aim_store: AimGainStore | None = None,
        calibrate_aim: bool = False,
        latency_counts: int = 60,
        latency_timeout_s: float = 1.0,
        poll_interval_s: float = 0.02,
        freeze_window_s: float = 0.4,
        capture_window_s: float = 1.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.body = body
        self.settings = settings
        self.ruleset = ruleset
        self.pause = pause
        self._publish = publish
        self.font_check = font_check or (lambda: jar_font_check(settings))
        self.settings_checker = settings_checker
        self.navigator = navigator
        self.aim_store = aim_store
        self.calibrate_aim = calibrate_aim
        self.latency_counts = latency_counts
        self.latency_timeout_s = latency_timeout_s
        self.poll_interval_s = poll_interval_s
        self.freeze_window_s = freeze_window_s
        self.capture_window_s = capture_window_s
        self._sleep = sleep

    # -- helpers ------------------------------------------------------------------------------------------
    async def _f3(self) -> F3Readout | None:
        obs = await self.body.observe(frozenset({ObsChannel.F3}))
        return obs.f3.value_or_none()

    async def _facing(self) -> Facing | None:
        f3 = await self._f3()
        return f3.facing if f3 is not None else None

    @staticmethod
    def _same_facing(a: Facing, b: Facing, tol: float = 0.05) -> bool:
        return abs(yaw_delta(a.yaw, b.yaw)) <= tol and abs(a.pitch - b.pitch) <= tol

    async def _guarded(self, name: str, required: bool, fn: Callable[[], Awaitable[SelfTestCheck]]) -> SelfTestCheck:
        try:
            return await fn()
        except NotConfigured as exc:
            return SelfTestCheck(name=name, status=CheckStatus.NOT_CONFIGURED, required=required, detail=str(exc))
        except (FocusLost, InputKilled, Unavailable, RulesetViolation, AimCalibrationError, SettingsNavigationError) as exc:
            return SelfTestCheck(name=name, status=CheckStatus.FAIL, required=required, detail=f"{type(exc).__name__}: {exc}")

    # -- checks --------------------------------------------------------------------------------------------
    async def check_window(self) -> SelfTestCheck:
        geo = self.body.window.locate()
        frame = await self.body.capture_source.grab()
        self.body.view.update_frame(frame)
        want = (self.settings.client.window_width, self.settings.client.window_height)
        got = frame.size
        m = {"frame": list(got), "expected": list(want), "geometry_px": list(geo.size_px), "window": geo.window.title, "scale": geo.scale}
        if got != want:
            return SelfTestCheck(name="window", status=CheckStatus.FAIL, required=True, detail=f"frame is {got}, the profile declares {want} (calibration is keyed by size)", metrics=m)
        return SelfTestCheck(name="window", status=CheckStatus.PASS, required=True, detail=f"one window, {got[0]}x{got[1]} px", metrics=m)

    async def check_font(self) -> SelfTestCheck:
        info = self.font_check()
        ok = bool(info.get("f3_charset", False)) and int(info.get("glyphs", 0)) > 0
        return SelfTestCheck(
            name="font_atlas",
            status=CheckStatus.PASS if ok else CheckStatus.FAIL,
            required=True,
            detail="font page loaded and covers the F3 characters" if ok else "font page lacks F3 characters",
            metrics=info,
        )

    async def check_f3(self) -> SelfTestCheck:
        a = await self._f3()
        b = await self._f3()
        fields = {"xyz": a.xyz if a else None, "facing": a.facing if a else None, "dimension": a.dimension if a else None}
        missing = [k for k, v in fields.items() if v is None]
        if a is None or missing:
            return SelfTestCheck(name="f3_read", status=CheckStatus.FAIL, required=True, detail=f"F3 unreadable on a live frame (missing {missing or 'everything'}); open F3 (it stays open in the runner profile)")
        stable = b is not None and b.xyz == a.xyz and b.facing is not None and a.facing is not None and self._same_facing(a.facing, b.facing)
        m = {"xyz": [a.xyz.x, a.xyz.y, a.xyz.z] if a.xyz else None, "facing": [a.facing.yaw, a.facing.pitch] if a.facing else None, "dimension": a.dimension.value if a.dimension else None, "stable": stable}
        return SelfTestCheck(name="f3_read", status=CheckStatus.PASS, required=True, detail="position, facing and dimension read" + ("" if stable else " (changed between two reads)"), metrics=m)

    async def check_aim_gain(self) -> SelfTestCheck:
        act = self.body.actuator
        if act.gain is not None and not act.gain.provisional:
            return SelfTestCheck(name="aim_gain", status=CheckStatus.PASS, required=True, detail="calibrated gain present", metrics=act.gain.model_dump())
        if not self.calibrate_aim:
            why = "provisional (from facts)" if act.gain is not None else "missing"
            return SelfTestCheck(name="aim_gain", status=CheckStatus.FAIL, required=True, detail=f"aim gain {why}: run the self-test with calibrate_aim=True (rsg selftest --calibrate-aim)")
        gain = await calibrate_aim_gain(lambda dx, dy: act.turn_counts(dx, dy, name="selftest.calibrate"), self._settled_facing, profile_key=self.settings.client.calibration_key())
        act.gain = gain
        if self.aim_store is not None:
            self.aim_store.save(gain, self.settings.client)
        if self._publish is not None:
            self._publish(AimCalibrated(counts_per_degree_yaw=gain.counts_per_degree_yaw, counts_per_degree_pitch=gain.counts_per_degree_pitch, residual_deg=gain.residual_deg))
        return SelfTestCheck(name="aim_gain", status=CheckStatus.PASS, required=True, detail="calibrated now", metrics=gain.model_dump())

    async def _settled_facing(self) -> Facing | None:
        await self._sleep(self.body.actuator.tuning.turn_settle_s)
        return await self._facing()

    async def _wait_facing(self, pred: Callable[[Facing], bool]) -> tuple[Facing | None, float]:
        t0 = time.monotonic()
        while True:
            f = await self._facing()
            elapsed = time.monotonic() - t0
            if f is not None and pred(f):
                return f, elapsed
            if elapsed >= self.latency_timeout_s:
                return f, elapsed
            await self._sleep(self.poll_interval_s)

    async def check_latency(self) -> SelfTestCheck:
        start = await self._facing()
        if start is None:
            return SelfTestCheck(name="input_latency", status=CheckStatus.FAIL, required=True, detail="F3 facing unreadable")
        act = self.body.actuator
        n = self.latency_counts
        t_inject = time.monotonic()
        await act.turn_counts(n, 0, name="selftest.latency")
        moved, _ = await self._wait_facing(lambda f: not self._same_facing(f, start))
        latency_ms = (time.monotonic() - t_inject) * 1000.0
        if moved is None or self._same_facing(moved, start):
            await act.turn_counts(-n, 0, name="selftest.latency.back")
            return SelfTestCheck(name="input_latency", status=CheckStatus.FAIL, required=True, detail=f"no camera change within {self.latency_timeout_s} s of {n} counts (is the camera captured?)")
        await act.turn_counts(-n, 0, name="selftest.latency.back")
        back, _ = await self._wait_facing(lambda f: self._same_facing(f, start))
        returned = back is not None and self._same_facing(back, start)
        m = {"latency_ms": latency_ms, "counts": n, "start": [start.yaw, start.pitch], "moved": [moved.yaw, moved.pitch], "returned": returned}
        if not returned:
            return SelfTestCheck(name="input_latency", status=CheckStatus.FAIL, required=True, detail="the facing did not return after the opposite move (mouse acceleration?)", metrics=m)
        return SelfTestCheck(name="input_latency", status=CheckStatus.PASS, required=True, detail=f"input visible after {latency_ms:.0f} ms; round trip returned", metrics=m)

    async def check_pause(self) -> SelfTestCheck:
        if self.ruleset.timing_tier is TimingTier.REALTIME:
            return SelfTestCheck(name="pause_freeze", status=CheckStatus.SKIPPED, required=False, detail="realtime tier: no thinking pauses")
        if self.pause is None:
            raise NotConfigured("body_pixel.selftest", "pass the run's PauseController to the self-test")
        res = await self.pause.self_test()
        m: dict[str, Any] = dict(res)
        if not res.get("ok"):
            return SelfTestCheck(name="pause_freeze", status=CheckStatus.FAIL, required=True, detail=str(res.get("detail")), metrics=m)
        # a longer look while paused: menu shown, world frozen, position unchanged. Both F3
        # readings are taken INSIDE the pause (the world runs on either side of it: a player
        # drifting in water must not fail a pause that froze the world)
        async with self.pause.think(PauseReason.SELF_TEST):
            check = await self.body.check_paused()
            first = await self._f3()
            frames = await self.body.confirmer.sample(self.body.capture_source.grab, frames=max(3, int(self.freeze_window_s / self.body.confirmer.tuning.frame_interval_s) + 1), sleep=self._sleep)
            verdict = self.body.confirmer.verdict(frames, exclude_rects=self.body.view.exclusion_rects())
            last = await self._f3()
        m.update({"screen": check.screen.value if check.screen else None, "freeze": verdict.frozen, "changed_fraction": verdict.max_changed_fraction, "span_s": verdict.span_s})
        same_pos, which = self._position_unchanged(first, last)
        m["position_unchanged"] = same_pos
        m["position_field"] = which
        evidence = (["frames"] if verdict.frozen is True else []) + (["f3_position"] if same_pos is True else [])
        m["freeze_evidence"] = evidence
        if not check.confirmed:
            return SelfTestCheck(name="pause_freeze", status=CheckStatus.FAIL, required=True, detail=f"{check.reason}; long sample: {verdict.detail}", metrics=m)
        if verdict.frozen is False:
            return SelfTestCheck(name="pause_freeze", status=CheckStatus.FAIL, required=True, detail=f"the view moved while paused; long sample: {verdict.detail}", metrics=m)
        if same_pos is False:
            return SelfTestCheck(name="pause_freeze", status=CheckStatus.FAIL, required=True, detail=f"F3 position ({which}) changed while paused", metrics=m)
        if not evidence:
            return SelfTestCheck(name="pause_freeze", status=CheckStatus.FAIL, required=True, detail=f"no evidence the world froze: long sample undecided ({verdict.detail}) and the F3 position unreadable inside the pause", metrics=m)
        # F3 is read through the Esc menu's dim (and stays readable under F3+Esc): the position read
        # at both ends of the pause is positive evidence the world froze, alongside the frame sample
        parts = []
        if verdict.frozen is True:
            parts.append("world frozen (frames)")
        else:
            parts.append(f"frame sample undecided ({verdict.detail})")
        parts.append(f"F3 {which} unchanged across the pause" if same_pos else "F3 position unreadable inside the pause (freeze judged from the frames)")
        return SelfTestCheck(name="pause_freeze", status=CheckStatus.PASS, required=True, detail=f"{self.pause.variant.value}: pause screen shown, " + ", ".join(parts), metrics=m)

    @staticmethod
    def _position_unchanged(first: F3Readout | None, last: F3Readout | None) -> tuple[bool | None, str | None]:
        """Compare the F3 position read at the start and the end of the pause: XYZ when both
        readings have it, else the Block line (behind the Esc menu at large GUI scales the menu's
        buttons can cover the XYZ line while Block stays readable). None when neither is readable twice."""
        if first is None or last is None:
            return None, None
        if first.xyz is not None and last.xyz is not None:
            return first.xyz == last.xyz, "xyz"
        if first.block is not None and last.block is not None:
            return first.block == last.block, "block"
        return None, None

    async def check_capture_rate(self) -> SelfTestCheck:
        """Back-to-back grabs for ``capture_window_s``: the capture must reach MIN_CAPTURE_FPS."""
        required = self.ruleset.timing_tier is TimingTier.REALTIME
        grab = self.body.capture_source.grab
        first = await grab()
        last = first
        n = 1
        while last.wall - first.wall < self.capture_window_s:
            last = await grab()
            n += 1
        span = last.wall - first.wall
        fps = (n - 1) / span if span > 0 else 0.0
        m = {"fps": fps, "frames": n, "span_s": span, "min_fps": MIN_CAPTURE_FPS}
        ok = fps >= MIN_CAPTURE_FPS
        why = "" if required else " (advisory in the pause tier)"
        return SelfTestCheck(
            name="capture_rate",
            status=CheckStatus.PASS if ok else CheckStatus.FAIL,
            required=required,
            detail=(f"{fps:.1f} fps" if ok else f"{fps:.1f} fps is below {MIN_CAPTURE_FPS:.0f}") + why,
            metrics=m,
        )

    async def check_settings(self, start: Literal["title", "pause_menu"]) -> SelfTestCheck:
        checker = self.settings_checker or checker_from_body(self.body)
        nav = self.navigator or BodySettingsNavigator(self.body, checker)
        ver = await run_settings_procedure(nav, checker, self.settings, start)
        ok = bool(getattr(ver, "ok", False))
        summary = ver.summary() if hasattr(ver, "summary") else str(ver)
        return SelfTestCheck(name="settings", status=CheckStatus.PASS if ok else CheckStatus.FAIL, required=True, detail=summary, metrics={"start": start})

    # -- phases --------------------------------------------------------------------------------------------
    async def run(self, phase: Literal["auto", "title", "world"] = "auto") -> SelfTestReport:
        t0 = time.monotonic()
        if phase == "auto":
            await self.body.observe(frozenset({ObsChannel.SCREEN}))
            st = self.body.view.screen
            phase = "title" if (st is not None and st.screen is ScreenType.TITLE) else "world"
        checks: list[SelfTestCheck] = []
        checks.append(await self._guarded("window", True, self.check_window))
        checks.append(await self._guarded("font_atlas", True, self.check_font))
        if phase == "title":
            checks.append(await self._guarded("settings", True, lambda: self.check_settings("title")))
        else:
            if self.pause is not None and self.pause.paused:
                await self.pause.resume()
            checks.append(await self._guarded("f3_read", True, self.check_f3))
            checks.append(await self._guarded("aim_gain", True, self.check_aim_gain))
            checks.append(await self._guarded("input_latency", True, self.check_latency))
            checks.append(await self._guarded("capture_rate", self.ruleset.timing_tier is TimingTier.REALTIME, self.check_capture_rate))
            checks.append(await self._guarded("pause_freeze", self.ruleset.timing_tier is TimingTier.PAUSE, self.check_pause))
            if self.pause is not None and self.pause.variant is PauseVariant.ESC_MENU and self.ruleset.timing_tier is TimingTier.PAUSE:

                async def settings_in_menu() -> SelfTestCheck:
                    assert self.pause is not None
                    async with self.pause.think(PauseReason.SELF_TEST):
                        return await self.check_settings("pause_menu")

                checks.append(await self._guarded("settings", True, settings_in_menu))
            else:
                checks.append(SelfTestCheck(name="settings", status=CheckStatus.SKIPPED, required=True, detail="needs the Esc menu: run the title phase before world load"))
        report = SelfTestReport(
            phase=phase,
            tier=self.ruleset.timing_tier.value,
            variant=self.pause.variant.value if self.pause is not None else None,
            checks=tuple(checks),
            duration_s=time.monotonic() - t0,
        )
        if self._publish is not None:
            self._publish(
                SelfTestCompleted(
                    ok=report.ok,
                    phase=report.phase,
                    passed=report.names(CheckStatus.PASS),
                    failed=report.names(CheckStatus.FAIL) + report.names(CheckStatus.NOT_CONFIGURED),
                    skipped=report.names(CheckStatus.SKIPPED),
                )
            )
        return report


def summarise(reports: Sequence[SelfTestReport], ruleset: Ruleset | None = None, facts: Any = None) -> str:
    """The reports' summaries and a verdict (against ``ruleset`` when given, as the gate decides)."""
    if ruleset is not None:
        problems = selftest_problems(reports, ruleset, facts)
        tail = "self-test PASSED" if not problems else f"self-test FAILED ({'; '.join(problems)})"
    else:
        ok, missing = combined_ok(reports)
        tail = "self-test PASSED" if ok else f"self-test FAILED (missing: {', '.join(missing)})"
    return "\n".join([r.summary() for r in reports] + [tail])


__all__ = [
    "BodySettingsNavigator",
    "CheckStatus",
    "BASE_REQUIRED_CHECKS",
    "MIN_CAPTURE_FPS",
    "PixelSelfTest",
    "SelfTestCheck",
    "SelfTestReport",
    "SettingsNavigationError",
    "SettingsNavigator",
    "checker_from_body",
    "combined_ok",
    "jar_font_check",
    "require_selftest_pass",
    "required_checks",
    "run_settings_procedure",
    "selftest_problems",
    "summarise",
]
