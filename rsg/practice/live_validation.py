"""Run client-overlay validation scenarios (V09 entity counter, V10 pie chart, V20 ...) live on the
practice instance: the rsg-practice oracle for commands / ground truth, a PixelBody on the same
client for the overlay (F3, pie chart) and the chart chords.

    python -m rsg.practice.live_validation V10 [--runs 1] [--write] [--param distances=[8,16]] [--game-dir DIR]

The RCON harness (``python -m rsg.validation run``) cannot run these: RCON only reaches dedicated
servers, which have no F3 spawn-cap line and no client pie chart. Here the driver is
:class:`~rsg.practice.validation_driver.PracticeModDriver` with ``body`` = ``overlay`` = the PixelBody,
so it claims ``CLIENT_OVERLAY`` (pixel perception of the subject's own client) and, on an
integrated world, ``INTEGRATED_WORLD``. V09 then probes Nether sites of the current world (no
world rotation on the practice driver).

Before the first scenario the active client profile's calibration is checked and missing records
measured (:mod:`rsg.runner.calibration_gate`): the F3 / pie readers and the pixel aim depend on
the profile (FOV, GUI scale, render and entity distance).

VALIDATION / VALIDATOR process ruleset (commands allowed); never a ruleset run. It lives in
rsg.practice because rsg.validation never imports the practice client.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

import yaml

from rsg.core.config import Settings
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset

PRACTICE_GAME_DIR = Path.home() / "Library" / "Application Support" / "minecraft-rsg-practice"
OVERLAY_SCENARIOS: tuple[str, ...] = ("V09", "V10")


def parse_params(items: Sequence[str]) -> dict[str, Any]:
    """``key=value`` pairs, values YAML-parsed (``distances=[8,16]``, ``count=5``)."""
    out: dict[str, Any] = {}
    for it in items:
        if "=" not in it:
            raise ValueError(f"--param {it!r}: expected key=value")
        k, v = it.split("=", 1)
        out[k.strip()] = yaml.safe_load(v)
    return out


def build_live_driver(settings: Settings, ruleset: Ruleset, bus: Any, *, game_dir: Path | None = None, client: Any = None, body: Any = None, clock: Any = None, facts: Any = None) -> Any:
    """The practice driver with a PixelBody as subject and overlay (injection points for tests)."""
    from rsg.core.clock import GameClock
    from .validation_driver import PracticeModDriver

    clock = clock if clock is not None else GameClock()
    if client is None:
        from . import PracticeClientConfig, PracticeOracleClient

        cfg = PracticeClientConfig.from_settings(None, game_dir=game_dir or PRACTICE_GAME_DIR)
        client = PracticeOracleClient(ruleset.require(Channel.MINEFLAYER_STATE_FULL), ruleset.require(Channel.COMMANDS), config=cfg)
    if body is None:
        from rsg.bodies.pixel import build_pixel_body

        body = build_pixel_body(settings, ruleset, clock, bus, facts=facts)
    frames = getattr(body, "capture_source", None)
    return PracticeModDriver(client, body=body, overlay=body, clock=clock, frames=frames, publish=bus.publish)


async def run_live(
    scenario_ids: Sequence[str],
    settings: Settings,
    *,
    runs: int | None = None,
    write: bool = False,
    params: Mapping[str, Any] | None = None,
    game_dir: Path | None = None,
    calibrate: bool = True,
    driver: Any = None,
) -> list[dict[str, Any]]:
    from rsg.core.events import EventBus, JsonlSink
    from rsg.knowledge.facts import load_fact_base

    from rsg.validation.harness import build_validation_harness

    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    chans = [Channel.COMMANDS, Channel.MINEFLAYER_STATE_FULL] + ([Channel.FACT_WRITE] if write else [])
    tokens = [rs.require(c) for c in chans]
    bus = EventBus(run_id="validation-live")
    bus.add_sink(JsonlSink(Path(settings.paths.runs_dir) / "validation" / "events.jsonl"))
    facts = load_fact_base(settings)
    drv = driver if driver is not None else build_live_driver(settings, rs, bus, game_dir=game_dir, facts=facts)
    out: list[dict[str, Any]] = []
    await drv.start()
    try:
        if calibrate and getattr(drv, "body", None) is not None and hasattr(getattr(drv.body, "actuator", None), "turn_counts"):
            from rsg.runner.calibration_gate import ensure_profile_calibration

            async def oracle() -> Any:
                p = await drv.client.state_player(inventory=False)
                return p if isinstance(p, Mapping) else None

            out.append({"calibration": await ensure_profile_calibration(drv.body, settings, oracle=oracle)})
        harness = build_validation_harness(settings, rs, bus, *tokens, driver=drv, facts=facts)
        for vid in scenario_ids:
            rep = await harness.run(vid, params=params, runs=runs, write=write)
            out.append({"validation_id": rep.validation_id, "status": rep.status, "detail": rep.detail, "run_files": list(rep.run_files), "passed": rep.verdict.passed if rep.verdict is not None else None})
    finally:
        await drv.stop()
    return out


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="rsg.practice.live_validation", description=__doc__.splitlines()[0])
    ap.add_argument("scenarios", nargs="+", help="validation ids (V09, V10, ...)")
    ap.add_argument("--runs", type=int, default=None)
    ap.add_argument("--write", action="store_true", help="write the validation overlay (FACT_WRITE)")
    ap.add_argument("--param", action="append", default=[], help="scenario parameter key=value (YAML value), repeatable")
    ap.add_argument("--game-dir", default=None)
    ap.add_argument("--no-calibrate", action="store_true")
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)
    from rsg.live.profile import live_settings  # the practice instance's client profile (rsg.live.profile)

    settings = live_settings(Path(args.config) if args.config else None)
    try:
        params = parse_params(args.param) or None
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    res = asyncio.run(run_live(args.scenarios, settings, runs=args.runs, write=args.write, params=params, game_dir=Path(args.game_dir) if args.game_dir else None, calibrate=not args.no_calibrate))
    print(json.dumps(res, indent=1, default=str))
    return 0 if all(r.get("status", "passed") not in ("error", "not_configured") for r in res) else 1


__all__ = ["OVERLAY_SCENARIOS", "build_live_driver", "parse_params", "run_live"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
