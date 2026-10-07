"""Offline bench: how much IGT a staircase spends aiming, and what freezing ticks for aim + capture would save.

Live S1b 2026-10-07: a staircase step cost about 15 s IGT, and almost no aim pause was tick-frozen,
so every turn and every capture ran with the game ticking. The question for TRAINING mode: freeze the
world while the motor turns and reads F3 (turn + capture frozen), unfreeze only for keys that must
act on ticks (breaking, walking).

The simulator charges ``idle_ticks_per_capture`` game ticks per capture while the world runs and
``action_ticks["look"]`` (1) per turn. Arms, over the same staircases:

* ``ticking``: today's motor.
* ``paused``: the sim world paused (the Esc-menu model) for the whole of every ``look_to`` /
  ``look_at_point`` / ``probe_cell`` call. The sim refuses input while paused, as the game does under
  the Esc menu: this arm shows what happens when turns are NOT applied while frozen.
* ``frozen``: inside those calls turns apply at once and captures cost no tick (the optimistic tick
  freeze: the mod applies look events and renders F3 while ticks are frozen).

It reports IGT ticks per step, the share spent aiming, and whether the outcome (cells broken, final
position, result) matches ``ticking``. It does NOT show whether the live mod applies look events while
ticks are frozen (the night notes say look events are dropped around the freeze pause); only a live
check can.

    .venv/bin/python scripts/bench_aim_freeze.py [--steps 8] [--seeds 1,2,3] [--capture-ticks 1,2,3]
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
from typing import Any

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give
from rsg.core.bodylock import Priority
from rsg.core.outcome import Issuer, SkillCall
from rsg.knowledge.facts import load_fact_base
from rsg.motor import Motor
from rsg.motor.primitives import aim as aim_mod
from rsg.motor.primitives import blocks as blocks_mod
from rsg.motor.primitives import move as move_mod

PICK = "minecraft:stone_pickaxe"
AIM_FUNCS = ((aim_mod, "look_to"), (aim_mod, "look_at_point"), (blocks_mod, "look_to"), (blocks_mod, "look_at_point"), (blocks_mod, "probe_cell"), (move_mod, "look_to"), (move_mod, "probe_cell"))


class AimMeter:
    """Wraps the aim entry points: counts the ticks spent inside them and, when ``freeze``, pauses the world."""

    def __init__(self, world: Any, arm: str) -> None:
        self.world, self.arm = world, arm
        self.ticks = 0
        self.calls = 0
        self._depth = 0
        self._saved: list[tuple[Any, str, Any]] = []

    def wrap(self, fn: Any) -> Any:
        async def wrapped(*a: Any, **k: Any) -> Any:
            outer = self._depth == 0
            self._depth += 1
            t0, was, cfg = self.world.tick, self.world.paused, self.world.config
            if outer:
                self.calls += 1
                if self.arm == "paused":
                    self.world.paused = True
                elif self.arm == "frozen":
                    self.world.config = cfg.model_copy(update={"idle_ticks_per_capture": 0, "action_ticks": {**cfg.action_ticks, "look": 0}})
            try:
                return await fn(*a, **k)
            finally:
                self._depth -= 1
                if outer:
                    self.world.paused = was
                    self.world.config = cfg
                    self.ticks += self.world.tick - t0

        return wrapped

    def __enter__(self) -> "AimMeter":
        for mod, name in AIM_FUNCS:
            orig = getattr(mod, name)
            self._saved.append((mod, name, orig))
            setattr(mod, name, self.wrap(orig))
        return self

    def __exit__(self, *exc: Any) -> None:
        for mod, name, orig in reversed(self._saved):
            setattr(mod, name, orig)
        self._saved.clear()


async def one(seed: int, steps: int, capture_ticks: int, arm: str, facts: Any) -> dict[str, Any]:
    w = flat_world(seed=seed, idle_ticks_per_capture=capture_ticks, passive_mobs=False, natural_spawning=False)
    fill(w, -8, 40, -8, 8, 69, 8 + 2 * steps, "minecraft:stone")
    give(w, (PICK, 1))
    broken: list[tuple[int, int, int]] = []
    w.store(w.player.dim).change_listeners.append(lambda x, y, z, old, new: broken.append((x, y, z)) if new == w.blocks.AIR and old != w.blocks.AIR else None)
    h = await SimHarness.create(w)
    h.facts = facts
    call = SkillCall(skill="bench.aim_freeze", tick_budget=400_000, issued_by=Issuer.TEST, stage_epoch=0)
    ctx, _lease = await h.context(call, Priority.SKILL)
    m = Motor(ctx)
    t0 = w.tick
    with AimMeter(w, arm) as meter:
        res = await m.move.staircase_down(int(w.player.y) - steps, "south", tool=PICK, max_steps=steps)
    total = w.tick - t0
    n = int(res.data.get("steps", 0) or 0)
    return {
        "seed": seed,
        "capture_ticks": capture_ticks,
        "arm": arm,
        "ok": res.ok,
        "reason": res.reason,
        "steps": n,
        "ticks": total,
        "ticks_per_step": round(total / max(n, 1), 1),
        "aim_ticks": meter.ticks,
        "aim_calls": meter.calls,
        "aim_share": round(meter.ticks / max(total, 1), 3),
        "end": (round(w.player.x, 2), round(w.player.y, 2), round(w.player.z, 2)),
        "broken": sorted(set(broken)),
    }


async def main(steps: int, seeds: list[int], caps: list[int]) -> list[dict[str, Any]]:
    facts = load_fact_base()
    rows = []
    for c in caps:
        for s in seeds:
            for arm in ("ticking", "paused", "frozen"):
                rows.append(await one(s, steps, c, arm, facts))
    return rows


def report(rows: list[dict[str, Any]]) -> str:
    out = ["| capture ticks | seed | arm | result | steps | IGT ticks | ticks/step | aim ticks (share) | aim calls | same outcome |", "|---|---|---|---|---|---|---|---|---|---|"]
    by = {(r["capture_ticks"], r["seed"], r["arm"]): r for r in rows}
    for r in rows:
        other = by.get((r["capture_ticks"], r["seed"], "ticking"))
        same = "" if r["arm"] == "ticking" or other is None else ("yes" if (r["ok"], r["steps"], r["end"], r["broken"]) == (other["ok"], other["steps"], other["end"], other["broken"]) else "NO")
        out.append(f"| {r['capture_ticks']} | {r['seed']} | {r['arm']} | {r['reason']} | {r['steps']} | {r['ticks']} | {r['ticks_per_step']} | {r['aim_ticks']} ({r['aim_share']:.0%}) | {r['aim_calls']} | {same} |")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--capture-ticks", default="1,2,3")
    ap.add_argument("--json", default=None, help="also write the rows here")
    a = ap.parse_args()
    rows = asyncio.run(main(a.steps, [int(x) for x in a.seeds.split(",")], [int(x) for x in a.capture_ticks.split(",")]))
    print(report(rows))
    if a.json:
        with contextlib.suppress(OSError), open(a.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1)
