"""Random-terrain sweep of the walking look-ahead in the sim: gaps, step-downs, gap+wall and rises; counts falls over 3 blocks.
Usage: PYTHONPATH=. .venv/bin/python scripts/probe_sweep.py (2026-10-16: 11/40 unsafe -> 0/40, 0/60 after the block-by-block check)."""
import asyncio, sys, random
sys.path.insert(0, ".")
from tests.commander.test_lean_control import _sim_direct
from rsg.bodies.sim.testkit import fill, flat_world, place_player

async def case(kind, a, b, c, keys, yaw):
    w = flat_world(seed=31)
    fill(w, -12, 40, -12, 12, 66, 40, "minecraft:stone")  # solid below (close the air layer)
    edge = a
    if kind == "gap":        # a gap of width b, depth c, from z=edge; far side level
        fill(w, -12, 69 - c + 1, edge, 12, 69, edge + b - 1, "minecraft:air")
    elif kind == "step":     # ground drops by c from z=edge on
        fill(w, -12, 69 - c + 1, edge, 12, 69, 40, "minecraft:air")
    elif kind == "gapwall":  # gap then a far wall c high
        fill(w, -12, 50, edge, 12, 69, edge + b - 1, "minecraft:air")
        fill(w, -12, 70, edge + b, 12, 69 + c, 40, "minecraft:stone")
    elif kind == "rise":
        fill(w, -12, 70, edge, 12, 69 + c, 40, "minecraft:stone")
    place_player(w, 0.5, 70.0, 0.5, yaw=yaw, pitch=0.0)
    h, reg = await _sim_direct(w)
    out = await h.run_skill(reg.get("direct.prims"), {"actions": [{"do": "move", "keys": keys, "ticks": 60}], "hazard_gate": False}, tick_budget=900)
    fell = 70.0 - w.player.y
    return fell, w.player.z, (out.detail or "")[:60]

async def main():
    rng = random.Random(7)
    bad = 0; n = 0
    for _ in range(40):
        kind = rng.choice(["gap", "step", "gapwall", "rise"])
        a = rng.randint(2, 9); b = rng.randint(1, 5); c = rng.randint(1, 12) if kind != "rise" else rng.randint(1, 3)
        keys = rng.choice([["forward"], ["forward", "sprint"], ["forward", "sprint", "jump"]])
        yaw = rng.uniform(-8, 8)
        fell, z, det = await case(kind, a, b, c, keys, yaw)
        n += 1
        safe_drop = (kind == "step" and c <= 3)
        unsafe = fell > 3.01
        if unsafe:
            bad += 1
        print(f"{kind:8s} edge={a} w={b} d/h={c:2d} {'+'.join(keys):22s} fell={fell:5.1f} z={z:5.1f} {'FELL!' if unsafe else ''} {det}")
    print("unsafe falls", bad, "of", n)
asyncio.run(main())
