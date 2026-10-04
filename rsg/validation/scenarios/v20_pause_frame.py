"""V20 pause frame (``validation.pause_frame_f3esc``, ``game.menu_freezes_world``).

Procedure (semi-automatic; needs a single-player client: frames, pausing and an integrated
world -- the rsg-practice driver, or a PixelBody-based driver on a single-player world): moving
entities are spawned near the subject; for each variant (Esc menu, F3+Esc) and each of
``pauses`` pauses the harness grabs a frame before pausing, pauses through the core
:class:`~rsg.core.clock.PauseController` (``driver.pause_controller``: the only component that
pauses, which confirms the pause from the frame and keeps the body's clock in step), reads the
game time, grabs frames across ``pause_ms``, reads the game time again and resumes. A pause or
resume that could not be confirmed makes the sample ``invalid`` -- a failed pause is never
read as "the world moved while paused". Frames are diffed with the F3
text regions masked (:func:`frame_motion`) and compared with the pre-pause frame for a menu
overlay (:func:`menu_score`). The rsg-practice ``pause_freeze`` experiment supplies the world-side
half (``world_time_advanced``, ``max_mover_displacement`` per pause); the frame half is computed
here from captured frames.

Pass criterion: world motion zero while paused (50 pauses per variant); a menu-free frame for
F3+Esc; the ruleset declares the pause tier.
"""

from __future__ import annotations

import asyncio
from typing import Any, ClassVar, Mapping, Sequence

import numpy as np

from rsg.core.clock import PauseReason, PauseVariant
from rsg.core.errors import Unavailable
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import Ruleset, TimingTier

from ..driver import DriverCapability
from ..results import FactDecision, Sample, ScenarioRun, ScenarioVerdict
from ..stats import describe
from . import _common as K
from .base import FactScenario, ScenarioContext

DEFAULT_MASK: tuple[tuple[float, float, float, float], ...] = ((0.0, 0.0, 0.55, 0.65), (0.6, 0.0, 1.0, 0.45))
"""Fractional boxes (x0, y0, x1, y1) hiding the F3 text columns (left and right) from the diff."""

MOTION_EPS = 1.0
"""Mean absolute pixel difference (0-255) below which consecutive paused frames count as still."""

MENU_DARKEN = 0.85
"""Brightness ratio (paused / before) below which a menu overlay is considered present."""


def _unmasked(frame: np.ndarray, mask: Sequence[Sequence[float]]) -> np.ndarray:
    h, w = frame.shape[:2]
    keep = np.ones((h, w), dtype=bool)
    for x0, y0, x1, y1 in mask:
        keep[int(y0 * h) : int(y1 * h), int(x0 * w) : int(x1 * w)] = False
    return frame.reshape(h * w, -1)[keep.reshape(-1)].astype(np.float32)


def frame_motion(frames: Sequence[np.ndarray], mask: Sequence[Sequence[float]] = DEFAULT_MASK) -> float:
    """Largest mean absolute difference between consecutive frames, F3 text masked out."""
    if len(frames) < 2:
        raise ValueError("need at least two frames")
    worst = 0.0
    for a, b in zip(frames, frames[1:]):
        if a.shape != b.shape:
            raise ValueError("frames differ in size")
        worst = max(worst, float(np.abs(_unmasked(a, mask) - _unmasked(b, mask)).mean()))
    return worst


def menu_score(before: np.ndarray, paused: np.ndarray, mask: Sequence[Sequence[float]] = DEFAULT_MASK) -> float:
    """Brightness of the paused frame relative to the frame before the pause (the Esc menu darkens)."""
    b = float(_unmasked(before, mask).mean())
    p = float(_unmasked(paused, mask).mean())
    return p / b if b > 0 else 1.0


def pause_variant(s: Sample) -> str:
    """Variant of a pause sample: params / measured ``variant``, else operator marks, else the Esc menu."""
    for src in (s.params, s.measured):
        v = src.get("variant")
        if isinstance(v, str):
            return "f3_esc" if v.replace("+", "_").lower() in ("f3_esc", "f3esc") else v
    for m in s.measured.get("marks") or []:
        if isinstance(m, dict) and str(m.get("key", "")).replace("+", "_").lower() in ("f3_esc", "f3esc", "variant"):
            val = str(m.get("value", m.get("key"))).replace("+", "_").lower()
            if "f3" in val:
                return "f3_esc"
    return PauseVariant.ESC_MENU.value


def frozen(s: Sample) -> bool | None:
    if isinstance(s.measured.get("frozen"), bool):
        return bool(s.measured["frozen"])
    adv = s.measured.get("world_time_advanced")
    if isinstance(adv, (int, float)):
        disp = s.measured.get("max_mover_displacement", 0) or 0
        return adv == 0 and float(disp) < 1e-6
    return None


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V20"
    mode = "semi_automatic"
    requires = frozenset({DriverCapability.FRAMES, DriverCapability.PAUSE, DriverCapability.INTEGRATED_WORLD, DriverCapability.COMMANDS})
    sample_target: ClassVar[int | None] = 50
    default_params: ClassVar[Mapping[str, Any]] = {"variants": [PauseVariant.ESC_MENU.value, PauseVariant.F3_ESC.value], "pauses": 50, "pause_ms": 600, "frames_per_pause": 4, "movers": 3}
    procedure_summary = "pause with each variant, read game time and frames across the pause, diff frames with F3 masked"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        drv = ctx.driver
        x, y, z = await lab.position()
        for i in range(int(ctx.p("movers"))):
            await lab.summon("chicken", x + 3 + i, y, z + 2, {"PersistenceRequired": True})
        gap = float(ctx.p("pause_ms")) / 1000.0 / max(1, int(ctx.p("frames_per_pause")))
        for variant in ctx.p("variants"):
            controller = drv.pause_controller(PauseVariant(variant))
            for i in range(int(ctx.p("pauses"))):
                before = await drv.grab_frame()
                try:
                    await controller.pause(PauseReason.SELF_TEST)
                except Unavailable as exc:
                    ctx.sample({"variant": variant, "pause": i}, {"reason": f"pause not confirmed: {exc}"}, "invalid")
                    await lab.wait_ticks(10)
                    continue
                await asyncio.sleep(gap)
                t0 = await drv.game_time()
                frames = []
                for _ in range(int(ctx.p("frames_per_pause"))):
                    frames.append((await drv.grab_frame()).pixels)
                    await asyncio.sleep(gap)
                t1 = await drv.game_time()
                try:
                    await controller.resume()
                except Unavailable as exc:
                    ctx.sample({"variant": variant, "pause": i}, {"reason": f"resume not confirmed: {exc}"}, "invalid")
                    raise lab.abort("the client could not be resumed; stopping before more pauses") from exc
                motion = frame_motion(frames)
                score = menu_score(before.pixels, frames[0])
                if lab.evidence is not None and i == 0:
                    ctx.evidence_refs.append(lab.evidence.save_frame(before.pixels, f"{variant}-before"))
                    ctx.evidence_refs.append(lab.evidence.save_frame(frames[0], f"{variant}-paused"))
                ctx.sample(
                    {"variant": variant, "pause": i},
                    {"world_time_advanced": t1 - t0, "frame_motion": round(motion, 3), "menu_score": round(score, 3), "menu_present": score < MENU_DARKEN, "frozen": t1 == t0 and motion <= MOTION_EPS},
                )
                await lab.wait_ticks(10)

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        rows = K.ok(runs)
        esc = [s for s in rows if pause_variant(s) == PauseVariant.ESC_MENU.value]
        f3 = [s for s in rows if pause_variant(s) == PauseVariant.F3_ESC.value]
        verdicts = []
        fid = "game.menu_freezes_world"
        esc_frozen = [f for f in (frozen(s) for s in esc) if f is not None]
        if len(esc_frozen) < need:
            verdicts.append(self.inconclusive(fid, f"{len(esc_frozen)} Esc pauses < {need}", n=len(esc_frozen)))
        elif all(esc_frozen):
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"world frozen in all {len(esc_frozen)} Esc pauses", value=True, n=len(esc_frozen), agrees=True))
        else:
            # no conservative branch: the measured worst case ("the menu does not freeze the world") is recorded
            verdicts.append(self.refute(facts, fid, f"world moved in {esc_frozen.count(False)} of {len(esc_frozen)} confirmed Esc pauses", safe_value=False, value=False, n=len(esc_frozen)))
        fid = "validation.pause_frame_f3esc"
        both = [(frozen(s), s.measured.get("menu_present")) for s in f3]
        usable = [(fr, mp) for fr, mp in both if fr is not None and isinstance(mp, bool)]
        if len(usable) < need:
            verdicts.append(self.inconclusive(fid, f"{len(usable)} F3+Esc pauses with world and frame readings < {need}", n=len(usable)))
        else:
            ok_pauses = [fr and not mp for fr, mp in usable]
            u = K.unanimous(ok_pauses)
            if u is None:
                verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"F3+Esc froze with a menu-free frame in {sum(ok_pauses)} of {len(usable)} pauses", value=False, n=len(usable)))
            else:
                verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"F3+Esc: frozen and menu-free in {sum(ok_pauses)} of {len(usable)} pauses", value=u, n=len(usable), agrees=u == facts.get(fid).value))
        declares = Ruleset.ruleset_run(TimingTier.PAUSE).pauses_allowed
        details = {
            "esc_motion": describe(K.nums(esc, "frame_motion")),
            "f3esc_motion": describe(K.nums(f3, "frame_motion")),
            "f3esc_menu_score": describe(K.nums(f3, "menu_score")),
            "ruleset_declares_pause_tier": declares,
        }
        decided = [v for v in verdicts if v.decision is FactDecision.VALIDATED]
        passed = None if not rows else (declares and len(decided) == 2 and all(v.measured_value is True for v in decided))
        return self.verdict(runs, verdicts, passed=passed, details=details)
