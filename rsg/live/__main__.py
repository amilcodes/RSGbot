"""``python -m rsg.live``: run ONE segment attempt in this process (the process needs Screen
Recording, Accessibility and Input Monitoring; ``rsg segment run`` dispatches here through
Terminal when the caller lacks them).

    python -m rsg.live run SEGMENT [--arbiter commander|direct|direct2|llm|coded|random] [--knowledge phase_cards|none]
                                   [--commander-config JSON] [--wall-budget S]
                                   [--strategist-provider claude_code|anthropic|openai|none]
                                   [--picker-model M] [--strategist-model M] [--vision on|off]
                                   [--variant N] [--igt-budget S] [--out DIR] [--operator-log FILE]
                                   [--fix-note TEXT] [--config rsg.yaml] [--background]
                                   [--mode validation|training] [--think-pause tick_freeze|menu]
                                   [--instance N | --game-dir PATH] [--profile practice|practice_lean]
                                   [--results FILE]
    python -m rsg.live list

``--instance N`` / ``--game-dir PATH`` (or ``RSG_PRACTICE_GAME_DIR``) select the practice instance
(:mod:`rsg.practice.instances`): oracle / frame ports and token from that game directory, evidence
under ``<live>/attempts/i<N>``, rows in the shared ``<live>/attempts/results.json``, the instance's
own heartbeat file, and a mod-described game window (no OS window lookup). It needs
``--background``. The settings profile defaults to the one the instance's options.txt holds. A
second instance is only driven when the memory guard passes (``rsg instances guard``).

Claude is the top level, on the user's Claude Code login. ``--arbiter commander`` (the default since
2026-10-08, DECISIONS 00:50 [cleanup]: Claude writes short verified programs, docs/COMMANDER.md);
``--arbiter direct2`` (one persistent conversation per attempt, docs/DIRECT_V2.md: the intended central
controller, default once a live A/B adopts it); ``--arbiter direct`` (the per-step mode, docs/DIRECT.md);
``--arbiter llm`` (the legacy strategist + skill picker + vision spotter: a named comparison arm, not a
controller); ``--arbiter coded --knowledge none --vision off`` (the coded fallback as a comparison arm). See
docs/ARCHITECTURE.md section 0.2; live runs and ``rsg segment ab`` pass ``--arbiter`` explicitly. ``--background`` plays through the practice mod's remote input instead of OS
events and never activates the game window, so the operator can keep using the Mac
(:mod:`rsg.live.background`; needs the remote-input mod build and ``remote_input.enabled``). Each attempt directory gets ``model_calls.jsonl`` and ``decisions.md``.

Prints one JSON object (the attempt row written to results.json). Exit codes: 0 passed,
1 not passed, 2 refused, 3 crashed / game unavailable.
"""

from __future__ import annotations

import os

import argparse
import asyncio
import json
import signal
import sys
from pathlib import Path
from typing import Any

EXIT_PASSED, EXIT_NOT_PASSED, EXIT_REFUSED, EXIT_CRASHED = 0, 1, 2, 3


def default_out(settings: Any) -> Path:
    """``<paths.live_dir>/attempts`` (the persistent live workspace; never /tmp, rsg.live.paths)."""
    from .paths import live_paths

    return live_paths(settings).attempts


def exit_code(outcome: str) -> int:
    if outcome == "passed":
        return EXIT_PASSED
    if outcome == "refused":
        return EXIT_REFUSED
    if outcome in ("crashed", "game_unavailable"):
        return EXIT_CRASHED
    return EXIT_NOT_PASSED


def crash_count(results: Path, segment: str) -> int:
    from .evidence import load_results

    if not results.exists():
        return 0
    seg = load_results(results).get("segments", {}).get(segment, {})
    return sum(1 for a in seg.get("attempts", []) if a.get("outcome") in ("game_unavailable",) or str(a.get("failure_cause", "")).startswith("game crash"))


async def run_one(a: argparse.Namespace) -> dict[str, Any]:
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset

    from .arena import PracticeArena
    from .director import DirectorOptions, SegmentDirector
    from .profile import live_settings
    from .spec import get_segment

    spec = get_segment(a.segment)
    inst, profile, refusal = select_instance(a)
    if refusal is not None:
        return {"outcome": "refused", "detail": refusal, "instance": None if inst is None else inst.n}
    settings = live_settings(a.config, profile=profile)
    settings = apply_model_flags(settings, a)
    if inst is not None:
        from .paths import live_paths

        lp = live_paths(settings)
        out = Path(a.out) if a.out else lp.attempts_for(inst.n)
        results = Path(a.results) if getattr(a, "results", None) else lp.results
        guard = instance_memory_guard(inst, Path(a.operator_log) if a.operator_log else None)
        if guard is not None:
            return {"outcome": "refused", "detail": guard, "instance": inst.n}
    else:
        out = Path(a.out) if a.out else default_out(settings)
        results = Path(a.results) if getattr(a, "results", None) else None
    rm, role = (RunMode.TRAINING, ProcessRole.TRAINER) if getattr(a, "mode", "validation") == "training" else (RunMode.VALIDATION, ProcessRole.VALIDATOR)
    ruleset = install_ruleset(Ruleset.for_mode(rm, role, tier=TimingTier.PAUSE, run_id=f"segment-{spec.id}"))
    arena = PracticeArena.from_ruleset(ruleset, config=inst.client_config() if inst is not None else None)
    opts = DirectorOptions(
        out_root=out,
        arbiter=a.arbiter,
        knowledge_mode=a.knowledge,
        operator_log=Path(a.operator_log) if a.operator_log else None,
        igt_budget_s=a.igt_budget,
        wall_budget_s=getattr(a, "wall_budget", None),
        frame_period_s=float(os.environ.get("RSG_LIVE_FRAME_PERIOD_S", "10")),  # evidence frames (disk)
        variant=a.variant,
        anchor_set=getattr(a, "anchor_set", None),
        fix_note=a.fix_note or "",
        input_path="mod" if getattr(a, "background", False) else "os",
        verify_fov=True,
        check_screen_lock=True,
        think_pause=getattr(a, "think_pause", None) or ("tick_freeze" if getattr(a, "mode", "validation") == "training" else "menu"),
        commander=json.loads(a.commander_config) if getattr(a, "commander_config", None) else None,
        video=False if getattr(a, "no_video", False) else None,
        results_path=results,
        instance=None if inst is None else inst.n,
        profile=profile,
    )
    if getattr(a, "background", False):
        from .background import BackgroundInput

        bg = BackgroundInput(ruleset, instance=inst)
        return await SegmentDirector(spec, settings, ruleset, arena=arena, options=opts, body_factory=bg.body_factory, activate=bg.activate).run()
    return await SegmentDirector(spec, settings, ruleset, arena=arena, options=opts).run()


def select_instance(a: argparse.Namespace) -> tuple[Any, str | None, str | None]:
    """``(instance or None, profile or None, refusal or None)`` from ``--instance`` / ``--game-dir`` /
    ``RSG_PRACTICE_GAME_DIR`` and ``--profile``. Without any of them: the legacy single-instance run
    (no instance, the settings' own profile)."""
    import os

    from rsg.practice.config import GAME_DIR_ENV
    from rsg.practice.instances import InstanceError, resolve_instance

    explicit = getattr(a, "instance", None) is not None or getattr(a, "game_dir", None) is not None or bool(os.environ.get(GAME_DIR_ENV))
    profile = getattr(a, "profile", None)
    if not explicit:
        return None, profile, None
    try:
        inst = resolve_instance(getattr(a, "instance", None), getattr(a, "game_dir", None))
    except InstanceError as exc:
        return None, profile, str(exc)
    if not inst.exists():
        return inst, profile, f"instance {inst.n}: no game directory {inst.game_dir} (scripts/make_instance.py --n {inst.n})"
    if not getattr(a, "background", False):
        return inst, profile, "instance selection needs --background (OS input drives whichever game window is frontmost)"
    on_disk = inst.profile()
    if profile is None:
        profile = on_disk
    elif on_disk is not None and on_disk != profile:
        return inst, profile, f"instance {inst.n} runs profile {on_disk} (options.txt) but --profile {profile} was asked: the declared render settings would be wrong"
    os.environ.update(inst.env())  # code that reads RSG_PRACTICE_GAME_DIR (frame endpoint, tools) agrees
    return inst, profile, None


def instance_memory_guard(inst: Any, operator_log: Path | None) -> str | None:
    """The memory guard before driving a SECOND instance: None to go on, else the refusal."""
    from .instances import check_memory, guard_needed, running_instances

    if not guard_needed(inst, running_instances()):
        return None
    v = check_memory(who=f"rsg.live run (instance {inst.n})", operator_log=operator_log)
    return None if v.ok else v.reason


def apply_model_flags(settings: Any, a: argparse.Namespace) -> Any:
    """``--strategist-provider`` / ``--strategist-model`` / ``--picker-model`` / ``--vision`` over the settings."""
    models: dict[str, Any] = {}
    if getattr(a, "strategist_provider", None):
        models["strategist_provider"] = a.strategist_provider
    if getattr(a, "strategist_model", None):
        models["claude_code_model"] = a.strategist_model
        models["anthropic_model"] = a.strategist_model
    if getattr(a, "picker_model", None):
        models["llm_arbiter"] = settings.models.llm_arbiter.model_copy(update={"model": a.picker_model})
    update: dict[str, Any] = {}
    if models:
        update["models"] = settings.models.model_copy(update=models)
    if getattr(a, "vision", None) in ("on", "off"):
        update["vision"] = settings.vision.model_copy(update={"enabled": a.vision == "on"})
        if a.vision == "off":
            m = update.get("models", settings.models)
            update["models"] = m.model_copy(update={"llm_arbiter": m.llm_arbiter.model_copy(update={"include_frame": False})})
    return settings.model_copy(update=update) if update else settings


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("segment")
    r.add_argument("--arbiter", default="commander", choices=["commander", "direct", "direct2", "llm", "coded", "random"], help="commander (default): Claude writes short verified programs (rsg.commander); direct2: one persistent conversation per attempt (docs/DIRECT_V2.md; not the default until a live A/B adopts it); direct: the Commander's per-step mode (docs/DIRECT.md); llm: the legacy skill-picker comparison arm; coded: the fallback as a comparison arm")
    r.add_argument("--commander-config", default=None, help="JSON overrides of rsg.commander.config.CommanderConfig (models, glance, critic, budget ...)")
    r.add_argument("--knowledge", default=None, choices=["phase_cards", "none"], help="default: models.knowledge_mode (phase_cards: the strategist runs)")
    r.add_argument("--strategist-provider", default=None, choices=["claude_code", "anthropic", "openai", "none"], help="default: models.strategist_provider (claude_code)")
    r.add_argument("--strategist-model", default=None, help="e.g. claude-opus-5-5 (default)")
    r.add_argument("--picker-model", default=None, help="skill picker model, e.g. claude-sonnet-5-5 (default) or claude-opus-5-5")
    r.add_argument("--vision", default=None, choices=["on", "off"], help="default: vision.enabled (on)")
    r.add_argument("--variant", type=int, default=None, help="scenario variant; with a spawn-anchor set (S1 / S1b: s1_clean), the anchor index")
    r.add_argument("--anchor-set", default=None, help="spawn-anchor set (rsg.live.anchors: s1_clean | s1_stress), or 'none' for the raw scenario variants (default: the segment's)")
    r.add_argument("--igt-budget", type=float, default=None)
    r.add_argument("--wall-budget", type=float, default=None, help="override the segment's wall-clock budget (s)")
    r.add_argument("--out", default=None, help="evidence root (default: <paths.live_dir>/attempts, i.e. ../live/attempts; RSG__PATHS__LIVE_DIR)")
    r.add_argument("--operator-log", default=None)
    r.add_argument("--fix-note", default=None)
    r.add_argument("--config", default=None)
    r.add_argument("--background", action="store_true", help="input through the practice mod (remote_input), never activating the game window: the Mac stays usable")
    r.add_argument("--mode", default="validation", choices=["validation", "training"], help="training: TRAINING / TRAINER (oracle tick freeze for think and operator pauses)")
    r.add_argument("--think-pause", default=None, choices=["tick_freeze", "menu"], help="default: tick_freeze in training, menu otherwise")
    r.add_argument("--no-video", action="store_true", help="do not record <attempt>/video.mp4 (live.video is ON by default; RSG_LIVE_VIDEO=0 also turns it off)")
    r.add_argument("--instance", type=int, default=None, help="practice instance N (rsg.practice.instances): its game dir, ports, token, profile; evidence under attempts/i<N>")
    r.add_argument("--game-dir", default=None, help="the practice instance's game directory (alternative to --instance)")
    r.add_argument("--profile", default=None, choices=["practice", "practice_lean"], help="client settings profile (default: what the instance's options.txt holds)")
    r.add_argument("--results", default=None, help="results.json to append the row to (default: <out>/results.json; with an instance: <live>/attempts/results.json)")
    sub.add_parser("list")
    return ap


def main(argv: list[str] | None = None) -> int:
    a = parser().parse_args(argv)
    if a.cmd == "list":
        from .spec import CATALOGUE

        print(json.dumps({k: {"title": s.title, "scenario": s.setup.scenario, "phase": s.start_phase.value, "igt_budget_s": s.igt_budget_s, "exit_gate": s.exit_gate.describe()} for k, s in sorted(CATALOGUE.items())}, indent=1))
        return 0

    def _term(signum: int, frame: Any) -> None:  # noqa: ARG001
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGHUP, _term)
    try:
        res = asyncio.run(run_one(a))
    except KeyError as exc:
        print(json.dumps({"outcome": "refused", "detail": str(exc)}))
        return EXIT_REFUSED
    print(json.dumps(res, indent=1, default=str))
    return exit_code(res.get("outcome", "crashed"))


if __name__ == "__main__":
    sys.exit(main())
