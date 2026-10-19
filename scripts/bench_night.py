"""Night-survival bench: a model pilot (an arm, e.g. direct2@pure-astra-lockstep) spends a night in the open on a
bench world with a stone sword, a shield and food, with natural spawning on (segment BENCH_night_survival). The
oracle (score only; the agent never sees it) counts the hostile mobs that die near the player and the player's deaths.

    PYTHONPATH=. .venv/bin/python scripts/bench_night.py --instance 1 --arm pure-astra-lockstep [--igt-budget 300]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
from pathlib import Path

HOSTILE = {"minecraft:zombie", "minecraft:skeleton", "minecraft:spider", "minecraft:creeper", "minecraft:husk", "minecraft:stray",
           "minecraft:drowned", "minecraft:witch", "minecraft:cave_spider", "minecraft:enderman", "minecraft:slime", "minecraft:phantom"}


async def poll(instance: int, out: dict, stop: asyncio.Event) -> None:
    """Hostile mobs within 12 blocks: a mob whose last seen health was below its first and that then vanished, or that
    reads 0 health, counts as killed near the player (fire at dawn also kills: noted when the sky is light)."""
    from rsg.core.ruleset import Channel, active_ruleset
    from rsg.practice import PracticeOracleClient
    from rsg.practice.instances import resolve_instance

    for _ in range(200):
        rs = active_ruleset()
        if rs is not None:
            break
        await asyncio.sleep(0.1)
    c = PracticeOracleClient(rs.require(Channel.MINEFLAYER_STATE_FULL), config=resolve_instance(instance, None).client_config())
    await c.connect()
    seen: dict[str, dict] = {}
    out.update(kills={}, deaths=0, samples=0, min_health=20.0, hostiles_max=0)
    was_dead = False
    try:
        while not stop.is_set():
            try:
                pl = await c.state_player(inventory=False)
                pl = pl if isinstance(pl, dict) else pl.model_dump()
                ents = (await c.call("state.entities", {"radius": 24, "include_items": False})).get("entities") or []
                world = await c.call("state.world")
                day = ((world.get("world") or world).get("day_time") or 0) % 24000
                hp = pl.get("health") or 0.0
                out["samples"] += 1
                out["min_health"] = min(out["min_health"], hp)
                if hp <= 0 and not was_dead:
                    out["deaths"] += 1
                was_dead = hp <= 0
                pos = pl.get("pos") or [0, 0, 0]
                now = set()
                near = 0
                for e in ents:
                    if e.get("type") not in HOSTILE:
                        continue
                    uid = e.get("uuid")
                    now.add(uid)
                    d = math.dist(pos, e.get("pos") or pos)
                    near += d <= 16
                    r = seen.setdefault(uid, {"type": e.get("type"), "first": e.get("health"), "last": e.get("health"), "d": d})
                    r["last"], r["d"] = e.get("health"), d
                    if (e.get("health") or 0) <= 0 and not r.get("counted") and d <= 12:
                        r["counted"] = True
                        out["kills"][e.get("type")] = out["kills"].get(e.get("type"), 0) + 1
                out["hostiles_max"] = max(out["hostiles_max"], near)
                for uid, r in list(seen.items()):
                    if uid not in now and not r.get("counted"):
                        hurt = r["first"] is not None and r["last"] is not None and r["last"] < r["first"]
                        if hurt and r["d"] <= 12 and not (0 < day < 12500 and r["type"] in ("minecraft:zombie", "minecraft:skeleton")):
                            r["counted"] = True
                            out["kills"][r["type"]] = out["kills"].get(r["type"], 0) + 1
                        seen.pop(uid, None)
            except Exception as exc:  # noqa: BLE001
                out.setdefault("errors", []).append(str(exc)[:100])
            await asyncio.sleep(0.5)
    finally:
        await c.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--arm", default="pure-astra-lockstep")
    ap.add_argument("--igt-budget", type=float, default=300.0)
    ap.add_argument("--segment", default="BENCH_night_survival", help="also BENCH_fight_<mob>: one mob with a model pilot")
    a = ap.parse_args()
    from rsg.live import __main__ as live_main
    from rsg.live.parallel import ARM_VARIANTS

    cfg = dict(ARM_VARIANTS[a.arm])
    args = live_main.parser().parse_args(["run", a.segment, "--arbiter", "direct2", "--mode", "training", "--background", "--instance", str(a.instance),
                                          "--knowledge", "none", "--igt-budget", str(a.igt_budget), "--commander-config", json.dumps(cfg)])
    score: dict = {}

    async def both() -> dict:
        stop = asyncio.Event()
        task = asyncio.create_task(poll(a.instance, score, stop))
        try:
            return await live_main.run_one(args)
        finally:
            stop.set()
            await task

    out = asyncio.run(both())
    ev = out.get("evidence_dir")
    if ev:
        (Path(ev) / "night_score.json").write_text(json.dumps(score, indent=1))
    print(json.dumps({"outcome": out.get("outcome"), "detail": out.get("detail"), "igt_s": out.get("igt_s"), "rta_s": out.get("rta_s"), "evidence_dir": ev, "score": score}, default=str))


if __name__ == "__main__":
    main()
