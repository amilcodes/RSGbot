"""``rsg doctor``: what is enabled, what is not, and what to set.

Walks :data:`rsg.core.config.ENABLEMENT` (one row per external dependency, with the config
key, the env var and the docs/ENABLING.md anchor) and asks each module's own health check
where one exists. No check starts a model call, a game, a server or the bridge. A check that
raises ``NotConfigured`` is reported NOT_CONFIGURED with what to set; any other failure of a
check is reported UNAVAILABLE with the error, never as available.

"Ruleset run ready" needs the jar, the game directory, the OS permissions, the game window,
a clean practice-mod scan, and the operator kill switch installed (AVAILABLE or UNTESTED: a
hotkey listener cannot be proven without a key press); a safety-first agent that drives real
OS input never reads as ready without its kill switch.

The doctor runs in its own tool process (no ruleset installed, no guards), so it may import
the state-body doctor and the practice-mod scan; neither is ever imported by a ruleset AGENT.
"""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsg.core.availability import Availability, HealthReport
from rsg.core.config import ENABLEMENT, EnableItem, Settings
from rsg.core.errors import NotConfigured

__all__ = ["DoctorReport", "component_checks", "enablement_reports", "run_doctor", "summarise"]

Check = Callable[[Settings, Mapping[str, str]], list[HealthReport]]


def _hr(component: str, availability: Availability, detail: str = "", hint: str = "") -> HealthReport:
    return HealthReport(component=component, availability=availability, detail=detail, enable_hint=hint)


def _config_status(item: EnableItem, settings: Settings, env: Mapping[str, str]) -> HealthReport:
    """Configuration-level status of one ENABLEMENT row (set / unset / missing path)."""
    hint = "; ".join(x for x in (f"config {item.config_key}" if item.config_key else "", f"env {item.env_var}" if item.env_var else "", f"docs/ENABLING.md#{item.anchor}") if x)
    problems: list[str] = []
    if item.config_key:
        try:
            v = settings.get(item.config_key)
        except AttributeError:
            v = None
        if v is None or (isinstance(v, str) and not v):
            problems.append(f"{item.config_key} unset")
        elif isinstance(v, Path) and not v.exists():
            problems.append(f"{item.config_key} points to a missing path {v}")
    if item.env_var and not item.env_var.startswith("RSG__") and not env.get(item.env_var):
        problems.append(f"{item.env_var} not exported")
    if problems:
        return _hr(item.component, Availability.NOT_CONFIGURED, "; ".join(problems) + f" (blocks: {item.blocks})", hint)
    return _hr(item.component, Availability.UNTESTED, f"configured; check: {item.check}", hint)


def _not_configured_hint(exc: NotConfigured) -> str:
    parts = [f"config {exc.config_key}" if getattr(exc, "config_key", None) else "", f"env {exc.env_var}" if getattr(exc, "env_var", None) else "", str(getattr(exc, "doc", "") or "")]
    return "; ".join(p for p in parts if p)


def _guarded(component: str, fn: Callable[[], Any]) -> list[HealthReport]:
    try:
        res = fn()
    except NotConfigured as exc:  # a missing dependency stays NOT_CONFIGURED, with what to set
        return [_hr(exc.component or component, Availability.NOT_CONFIGURED, exc.what_to_set, _not_configured_hint(exc))]
    except Exception as exc:  # noqa: BLE001 - a broken check is reported, never hidden
        return [_hr(component, Availability.UNAVAILABLE, f"check failed: {type(exc).__name__}: {exc}")]
    if isinstance(res, HealthReport):
        return [res]
    return list(res)


def _assets(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    def check() -> HealthReport:
        from rsg.core.assets import JarAssetSource

        src = JarAssetSource(settings.require("paths.client_jar_path", component="assets.client_jar"))
        lang = src.lang()
        return _hr("assets.client_jar", Availability.AVAILABLE, f"1.16.1 jar readable ({len(lang)} language keys)")

    return _guarded("assets.client_jar", check)


def _game_dir(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    d = settings.paths.minecraft_dir
    if d is None:
        return [_hr("guards.game_dir", Availability.NOT_CONFIGURED, "paths.minecraft_dir unset: ruleset runs refuse to start", "config paths.minecraft_dir")]
    if not Path(d).is_dir():
        return [_hr("guards.game_dir", Availability.NOT_CONFIGURED, f"{d} is not a directory", "config paths.minecraft_dir")]
    return [_hr("guards.game_dir", Availability.AVAILABLE, f"{d} (forbidden to the agent at run time)")]


def _practice(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    d = settings.paths.minecraft_dir
    if d is None or not Path(d).is_dir():
        return [_hr("practice.preflight", Availability.NOT_CONFIGURED, "no game directory to scan", "config paths.minecraft_dir")]
    try:
        r = subprocess.run([sys.executable, "-m", "rsg.practice.detect", "--game-dir", str(d)], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as exc:
        return [_hr("practice.preflight", Availability.UNAVAILABLE, f"scan could not run: {exc!r}")]
    if r.returncode == 0:
        return [_hr("practice.preflight", Availability.AVAILABLE, "no rsg-practice traces (a ruleset run may start)")]
    return [_hr("practice.preflight", Availability.UNAVAILABLE, (r.stdout + r.stderr).strip()[-500:], "remove the practice mod and its marker files from the ruleset instance (docs/PRACTICE_MOD.md)")]


def _pixel(settings: Settings, env: Mapping[str, str], live: bool) -> list[HealthReport]:
    def check() -> list[HealthReport]:
        from rsg.bodies.pixel.doctor import doctor_checks

        return doctor_checks(settings, live=live)

    return _guarded("shell.os_permissions", check)


def _strategist(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    out: list[HealthReport] = []

    def anthropic() -> HealthReport:
        from rsg.llm.anthropic_client import anthropic_availability

        return anthropic_availability(settings, env)

    def openai() -> HealthReport:
        from rsg.llm.openai_client import openai_availability

        return openai_availability(settings, env)

    def claude_code() -> HealthReport:
        from rsg.llm.claude_code_client import claude_code_availability

        return claude_code_availability(settings)

    out += _guarded("strategist.anthropic", anthropic)
    out += _guarded("strategist.openai", openai)
    out += _guarded("strategist.claude_code", claude_code)
    return out


def _arbiters(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    from rsg.arbiter import arbiter_availability

    out: list[HealthReport] = []
    for kind in ("coded", "jev", "openjev", "llm"):
        out += _guarded(f"arbiter.{kind}", lambda k=kind: arbiter_availability(k, settings, env))
    return out


def _detector(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    def check() -> HealthReport:
        from rsg.perception.detector.runtime import detector_health

        return detector_health(settings)

    return _guarded("perception.detector", check)


def _policy(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    def check() -> HealthReport:
        from rsg.motor.policy.vpt import VptPolicy

        return VptPolicy(settings).availability()

    return _guarded("motor.policy", check)


def _bridge(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    def check() -> list[HealthReport]:
        from rsg.bodies.state.process import bridge_doctor

        return bridge_doctor(settings)

    return _guarded("bridge.mineflayer", check)


def _eval(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    e = settings.eval
    missing = [k for k, v in (("eval.speedrunigt_records_dir", e.speedrunigt_records_dir), ("eval.state_output_path", e.state_output_path), ("eval.video_dir", e.video_dir)) if v is None]
    if missing:
        return [_hr("eval.mods", Availability.NOT_CONFIGURED, f"unset: {', '.join(missing)} (runs stay unverifiable)", "docs/ENABLING.md#evaluator-mods")]
    return [_hr("eval.mods", Availability.UNTESTED, "evaluator inputs configured; read only by the evaluator process")]


def _audio(settings: Settings, env: Mapping[str, str]) -> list[HealthReport]:
    def check() -> HealthReport:
        from rsg.shell.audio import audio_availability

        return audio_availability(settings)

    return _guarded("audio.capture", check)


def component_checks(live: bool = False) -> dict[str, Check]:
    """ENABLEMENT component -> the module check that refines its configuration status."""
    return {
        "assets.client_jar": _assets,
        "guards.game_dir": _game_dir,
        "shell.os_permissions": lambda s, e: _pixel(s, e, live),
        "strategist.anthropic": _strategist,
        "arbiter.jev": _arbiters,
        "perception.detector": _detector,
        "motor.policy": _policy,
        "bridge.mineflayer": _bridge,
        "eval.mods": _eval,
        "audio.capture": _audio,
    }


def enablement_reports(settings: Settings, env: Mapping[str, str] | None = None) -> list[HealthReport]:
    """Configuration status of every ENABLEMENT row."""
    env = os.environ if env is None else env
    return [_config_status(item, settings, env) for item in ENABLEMENT]


@dataclass
class DoctorReport:
    enablement: list[HealthReport]
    checks: list[HealthReport]

    @property
    def all(self) -> list[HealthReport]:
        return self.enablement + self.checks

    REQUIRED_AVAILABLE: tuple[str, ...] = ("assets.client_jar", "guards.game_dir", "practice.preflight", "shell.screen_recording", "shell.accessibility", "shell.game_window")
    REQUIRED_INSTALLED: tuple[str, ...] = ("shell.kill_switch",)  # AVAILABLE or UNTESTED (listening, not provable without a key press)

    def ruleset_blockers(self) -> list[str]:
        """What keeps a ruleset run from starting safely (empty when ready)."""
        by: dict[str, Availability] = {}
        for r in self.checks:
            prev = by.get(r.component)
            if prev is None or prev is Availability.AVAILABLE:  # any non-available report of a component wins
                by[r.component] = r.availability
        out = [f"{c}: {by[c].value if c in by else 'not checked'}" for c in self.REQUIRED_AVAILABLE if by.get(c) is not Availability.AVAILABLE]
        out += [f"{c}: {by[c].value if c in by else 'not checked'} (the operator kill switch must be installed)" for c in self.REQUIRED_INSTALLED if by.get(c) not in (Availability.AVAILABLE, Availability.UNTESTED)]
        return out

    def ruleset_ready(self) -> bool:
        """The minimum for a ruleset run: jar, game directory, OS permissions, game window, no
        practice mod, and the operator kill switch installed."""
        return not self.ruleset_blockers()


def run_doctor(settings: Settings, *, env: Mapping[str, str] | None = None, live: bool = False, practice_scan: bool = True, components: Sequence[str] | None = None) -> DoctorReport:
    """Every ENABLEMENT row plus the module checks (``components`` limits the module checks)."""
    env = os.environ if env is None else env
    rows = enablement_reports(settings, env)
    checks: list[HealthReport] = []
    for comp, fn in component_checks(live).items():
        if components is not None and comp not in components:
            continue
        checks += fn(settings, env)
    if practice_scan and (components is None or "practice.preflight" in components):
        checks += _practice(settings, env)
    return DoctorReport(rows, checks)


def summarise(report: DoctorReport) -> str:
    """A plain-text table for the terminal."""
    lines = ["ENABLEMENT", "----------"]
    for r in report.enablement:
        lines.append(f"{r.availability.value:15s} {r.component:24s} {r.detail}" + (f"  [{r.enable_hint}]" if r.enable_hint and r.availability is not Availability.AVAILABLE else ""))
    lines += ["", "MODULE CHECKS", "-------------"]
    for r in report.checks:
        lines.append(f"{r.availability.value:15s} {r.component:24s} {r.detail}" + (f"  [{r.enable_hint}]" if r.enable_hint and r.availability is not Availability.AVAILABLE else ""))
    blockers = report.ruleset_blockers()
    lines += ["", f"ruleset run ready: {'yes' if not blockers else 'no'}"]
    lines += [f"  blocking: {b}" for b in blockers]
    return "\n".join(lines)
