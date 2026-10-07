"""Live diagnostic: the aim-gain calibration sweep on the background (mod input + mod frames) body,
one row per turn: counts sent, the F3 facing read after ``--settle`` seconds, and the oracle's
facing (truth, judging only). Sends game input (camera turns only): run it only as the live
driver, with the operator pause off. Writes nothing but stdout (redirect it under ../live/).

    RSG__CLIENT__WINDOW_WIDTH=1708 RSG__CLIENT__WINDOW_HEIGHT=960 \
        .venv/bin/python scripts/diag_aim_calibration.py --settle 0.08 0.3 0.6
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main(settles: list[float], gate: bool = False, full_gate: str | None = None) -> None:
    from rsg.core.events import EventBus
    from rsg.core.clock import GameClock
    from rsg.core.observation import ObsChannel
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
    from rsg.knowledge import KnowledgeBase
    from rsg.live.arena import PracticeArena
    from rsg.live.background import BackgroundInput
    from rsg.live.profile import live_settings
    from rsg.core.latency import LatencyMonitor
    from rsg.shell.operator_pause import OperatorPause

    if OperatorPause().read().paused:
        raise SystemExit("operator pause is on: not sending input")
    settings = live_settings()
    ruleset = install_ruleset(Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id="diag-aim"))
    arena = PracticeArena.from_ruleset(ruleset)
    await arena.connect()
    bus = EventBus()
    kb = KnowledgeBase.load(settings, ruleset=ruleset)
    bg = BackgroundInput(ruleset)
    body = bg.body_factory(settings, ruleset, GameClock(), bus, facts=kb.facts, latency=LatencyMonitor(settings.latency, publish=bus.publish))
    await body.start()
    act = body.actuator
    try:
        if full_gate is not None:
            import rsg.bodies.pixel.aim as aim_mod
            from rsg.runner.calibration_gate import ensure_profile_calibration

            log = []
            real = aim_mod.calibrate_aim_gain

            async def logged(turn, read_facing, **kw):
                async def t(dx, dy):
                    log.append({"turn": [dx, dy], "relock_pending": getattr(act, "relock_pending", None)})
                    return await turn(dx, dy)

                async def r():
                    fac = await read_facing()
                    meta = getattr(body.last_frame, "meta", {}) or {}
                    log.append({"f3": None if fac is None else [fac.yaw, fac.pitch], "seq": meta.get("mod.seq"), "age": meta.get("mod.age_ms")})
                    return fac

                return await real(t, r, **kw)

            aim_mod.calibrate_aim_gain = logged
            gs = settings.model_copy(update={"paths": settings.paths.model_copy(update={"calibration_dir": Path(full_gate)})})

            async def oracle():
                return (await arena.sample(with_scenario=False)).player

            try:
                rep = await ensure_profile_calibration(body, gs, oracle=oracle)
                print("REPORT", json.dumps(rep, default=str)[:1500])
            except Exception as exc:  # noqa: BLE001
                print("FULL GATE FAILED", type(exc).__name__, exc)
            for row in log:
                print(json.dumps(row, default=str))
            return
        if gate:
            from rsg.bodies.pixel.aim import calibrate_aim_gain

            log = []

            async def facing():
                await asyncio.sleep(float(getattr(getattr(act, "tuning", None), "turn_settle_s", 0.08)))
                obs = await body.observe(frozenset({ObsChannel.F3}))
                f3 = obs.f3.value_or_none()
                fac = getattr(f3, "facing", None)
                meta = getattr(body.last_frame, "meta", {}) or {}
                log.append({"f3": None if fac is None else [fac.yaw, fac.pitch], "seq": meta.get("mod.seq"), "age": meta.get("mod.age_ms"), "repeated": meta.get("mod.repeated")})
                return fac

            async def turn(dx, dy):
                log.append({"turn": [dx, dy], "relock_pending": getattr(act, "relock_pending", None)})
                await act.turn_counts(dx, dy, name="diag.gate")

            try:
                g = await calibrate_aim_gain(turn, facing, profile_key="diag")
                print("GAIN", g)
            except Exception as exc:  # noqa: BLE001
                print("GATE FAILED", type(exc).__name__, exc)
            for row in log:
                print(json.dumps(row, default=str))
            return
        for settle in settles:
            print(f"# settle {settle}s")
            for dx, dy in ((300, 0), (600, 0), (-900, 0), (0, 150), (0, -300), (0, 150)):
                t0 = time.monotonic()
                await act.turn_counts(dx, dy, name="diag.aim")
                t1 = time.monotonic()
                await asyncio.sleep(settle)
                obs = await body.observe(frozenset({ObsChannel.F3}))
                f3 = obs.f3.value_or_none()
                fac = getattr(f3, "facing", None)
                s = await arena.sample(with_scenario=False)
                p = s.player or {}
                print(json.dumps({
                    "counts": [dx, dy],
                    "turn_ms": round((t1 - t0) * 1000, 1),
                    "f3": None if fac is None else [round(fac.yaw, 1), round(fac.pitch, 1)],
                    "oracle": [p.get("yaw"), p.get("pitch")],
                    "frame_meta": {k: v for k, v in (getattr(body.last_frame, "meta", {}) or {}).items() if k.startswith("mod.")},
                }, default=str))
    finally:
        await body.stop()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--settle", type=float, nargs="+", default=[0.08, 0.5])
    ap.add_argument("--gate", action="store_true", help="run the calibration gate's own sweep (calibrate_aim_gain), logging every read")
    ap.add_argument("--full-gate", default=None, help="run ensure_profile_calibration (layout + aim) against an EMPTY calibration dir (e.g. ../live/checks/calib_diag)")
    a = ap.parse_args()
    asyncio.run(main(a.settle, a.gate, a.full_gate))
