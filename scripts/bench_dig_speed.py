"""Offline bench: where a staircase step spends game time (IGT) under the TRAINING tick freeze, and what
frozen reads save.

Live 2026-10-09 (Direct v2 / Opus 5.5, attempt 20261009-024230, iron pickaxe, tick-freeze think pauses):
every ``overworld.staircase_down`` slice (400 ticks) timed out after 1-3 steps ("about 2 blocks per
20-s slice"), with ~250 captures of ~100 ms each per slice and no pause inside the skill: every read ran
with the world going.

The simulator advances game time only inside body calls, so this bench charges what the live pipeline
costs while the world runs (an accumulator in milliseconds, 50 ms per tick):

* a capture while the world runs: ``--capture-ms`` (live: ~100 ms of perception plus the grab); the
  pixel body's fast motor read (``capture_motor``: F3, HUD and death on a GUI-resolution frame)
  ``--motor-capture-ms``;
* the first capture after a camera turn waits the turn settle first: ``--turn-settle-ms`` (80 ms,
  ``PixelTuning.turn_settle_s``; the body's ``_await_turn_render``); after a hotbar tap the input
  settle, ``--input-settle-ms`` (100 ms, ``key_settle_s``);
* a turn itself costs no tick (``action_ticks["look"] = 0``; the counts reach the mod in ~1-3 ms);
* each tick freeze lets the world run ``--freeze-ms`` more (release the keys, ``tick.freeze``, its
  confirmation) and each unfreeze ``--unfreeze-ms`` (its confirmation) before the next action;
* captures while frozen cost nothing.

The think pause is the sim model of ``TickFreezePauser`` (:class:`rsg.bodies.sim.SimTickFreezer`).
Arms: ``off`` (``MotorConfig(freeze_reads=False)``: every read with the world going; on 2026-10-09 it
equals main's motor row for row) and ``on`` (the defaults: reads and turns frozen, frozen reads reused,
the probe from the read in hand, centring nudges, fast hold checks). On code without the flag the
``off`` arm runs the default config.
Every game tick is attributed to the phase of the staircase step it was spent in (from the motor call
stack) and to what spent it (a running capture, a turn or input settle, freeze overhead, holding attack,
walking, waiting). The outcome (steps, cells broken, end cell) must be the same in both arms. The world
is a stone block with vanilla walking inertia (``SimConfig.walk_inertia``); per seed the heading, a dirt cap of
0-3 layers, four coal / iron ore blocks in the path and the start position within the cell vary.

    PYTHONPATH=. .venv/bin/python scripts/bench_dig_speed.py [--steps 8] [--seeds 1,2,3] [--pick iron|stone|wood] [--arms off,on] [--json out.json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from collections import Counter, defaultdict
from typing import Any

from rsg.bodies.sim import SimHarness
from rsg.bodies.sim.testkit import fill, flat_world, give, place_player, set_block
from rsg.core.bodylock import Priority
from rsg.core.outcome import Issuer, SkillCall
from rsg.knowledge.facts import load_fact_base
from rsg.motor import Motor, MotorConfig

PICKS = {"wood": "minecraft:wooden_pickaxe", "stone": "minecraft:stone_pickaxe", "iron": "minecraft:iron_pickaxe"}
TICK_MS = 50.0
PHASES = (
    # (label, call-stack test) - the first match wins, innermost phases first
    ("center (walk_to)", lambda st: "center" in st or "walk_to" in st),
    ("step down: settle", lambda st: "_step_into" in st and "settle" in st),
    ("step down: walk", lambda st: "_step_into" in st),
    ("floor probe", lambda st: "_floor_probe" in st),
    ("break: verify probe", lambda st: "break_target" in st and "probe_cell" in st),
    ("break: lava look", lambda st: "break_target" in st and "_look_into_cell" in st),
    ("break: select tool", lambda st: "break_target" in st and "select" in st),
    ("break: aim", lambda st: "break_target" in st and "aim_at_block" in st),
    ("break: hold attack", lambda st: "break_target" in st and "<attack held>" in st),
    ("break: other", lambda st: "break_target" in st),
    ("probe before break", lambda st: "ensure_clear" in st),
    ("step start", lambda st: "staircase_down" in st),
)
MOTOR_NAMES = frozenset({"staircase_down", "center", "walk_to", "_step_into", "settle", "_floor_probe", "probe_cell", "break_target", "_look_into_cell", "select", "aim_at_block", "ensure_clear", "look_to"})


def phase_of(stack: list[str]) -> str:
    st = set(stack)
    for label, test in PHASES:
        if test(st):
            return label
    return "other"


WORLD: Any = None  # the bench's world (motor_stack marks a read taken while attack is held)


def motor_stack() -> list[str]:
    f = sys._getframe(2)
    out: list[str] = []
    while f is not None:
        if f.f_code.co_name in MOTOR_NAMES and "rsg/motor" in f.f_code.co_filename.replace("\\", "/"):
            out.append(f.f_code.co_name)
        f = f.f_back
    if WORLD is not None and WORLD.player.attack_held:
        out.append("<attack held>")
    return out


class CostModel:
    """Charges live-pipeline wall time as game ticks while the world runs, attributing every tick."""

    def __init__(self, world: Any, *, capture_ms: float, motor_capture_ms: float, turn_settle_ms: float, input_settle_ms: float, freeze_ms: float, unfreeze_ms: float) -> None:
        self.w = world
        self.capture_ms, self.turn_settle_ms, self.input_settle_ms = capture_ms, turn_settle_ms, input_settle_ms
        self.motor_capture_ms = motor_capture_ms
        self.freeze_ms, self.unfreeze_ms = freeze_ms, unfreeze_ms
        self.debt = 0.0
        self.ticks: Counter[tuple[str, str]] = Counter()  # (phase, what) -> ticks
        self.counts: Counter[str] = Counter()
        self.turned = False
        self.tapped = False

    def charge(self, ms: float, what: str, stack: list[str]) -> None:
        if self.w.paused or ms <= 0:
            return
        self.debt += ms
        n = int(self.debt // TICK_MS)
        if n:
            self.debt -= n * TICK_MS
            ran = self.w.run(n, stop_on_death=False)
            self.ticks[(phase_of(stack), what)] += ran

    def tick_delta(self, t0: int, what: str, stack: list[str]) -> None:
        d = self.w.tick - t0
        if d:
            self.ticks[(phase_of(stack), what)] += d

    def install(self, body: Any, pause_actuator: Any, port: Any = None) -> None:
        w = self.w
        cap, look, sel = body.capture, body.look, body.select_slot
        move, wait = body.move, body.wait_ticks

        async def timed(ms: float, kind: str) -> Any:
            st = motor_stack()
            if w.paused:
                self.counts[f"{kind} frozen"] += 1
            else:
                self.counts[f"{kind} running"] += 1
                if self.turned:
                    self.charge(self.turn_settle_ms, "turn settle", st)
                if self.tapped:
                    self.charge(self.input_settle_ms, "input settle", st)
                self.charge(ms, f"running {kind}", st)
            self.turned = self.tapped = False
            return await cap()

        async def capture() -> Any:
            return await timed(self.capture_ms, "capture")

        async def capture_motor() -> Any:  # the pixel body's fast path (LeasedBody.capture_motor uses it when the body has one)
            return await timed(self.motor_capture_ms, "motor capture")

        async def look_(*a: Any, **k: Any) -> Any:
            self.counts["turn frozen" if w.paused else "turn running"] += 1
            self.turned = True
            t0 = w.tick
            r = await look(*a, **k)
            self.tick_delta(t0, "turn", motor_stack())
            return r

        async def select_slot(slot: int) -> Any:
            self.tapped = True
            t0 = w.tick
            r = await sel(slot)
            self.tick_delta(t0, "hotbar tap", motor_stack())
            return r

        async def move_(keys: Any, ticks: int) -> Any:
            t0 = w.tick
            r = await move(keys, ticks)
            self.tick_delta(t0, "walking (keys held)", motor_stack())
            return r

        async def wait_(ticks: int) -> Any:
            p = w.player
            held = "holding attack" if p.attack_held else ("walking (keys held)" if any((p.keys.forward, p.keys.back, p.keys.left, p.keys.right, p.keys.jump)) else "waiting")
            t0 = w.tick
            r = await wait(ticks)
            self.tick_delta(t0, held, motor_stack())
            return r

        body.capture, body.look, body.select_slot, body.move, body.wait_ticks = capture, look_, select_slot, move_, wait_
        body.capture_motor = capture_motor
        if port is not None:
            port_turn = port.turn

            async def turn(dyaw: float, dpitch: float) -> Any:
                self.counts["turn frozen" if w.paused else "turn running"] += 1
                return await port_turn(dyaw, dpitch)

            port.turn = turn
        pa_pause, pa_resume = pause_actuator.pause, pause_actuator.resume

        async def pause(variant: Any = None) -> Any:
            st = motor_stack()
            self.counts["freezes"] += 1
            self.charge(self.freeze_ms, "freeze overhead", st)
            return await pa_pause(variant)

        async def resume() -> Any:
            r = await pa_resume()
            self.counts["unfreezes"] += 1
            self.charge(self.unfreeze_ms, "freeze overhead", motor_stack())
            return r

        pause_actuator.pause, pause_actuator.resume = pause, resume


HEADINGS = ("south", "east", "north", "west")


async def one(seed: int, steps: int, arm: str, pick: str, facts: Any, model: dict[str, float]) -> dict[str, Any]:
    w = flat_world(seed=seed, passive_mobs=False, natural_spawning=False, walk_inertia=True)
    w.config = w.config.model_copy(update={"action_ticks": {**w.config.action_ticks, "look": 0}})
    r = 8 + 2 * steps
    fill(w, -r, 40, -r, r, 69, r, "minecraft:stone")
    heading = HEADINGS[seed % len(HEADINGS)]
    rng = random.Random(seed)
    dirt = rng.randint(0, 3)  # a dirt cap of 0-3 layers
    if dirt:
        fill(w, -r, 70 - dirt, -r, r, 69, r, "minecraft:dirt")
    hx, hz = {"south": (0, 1), "north": (0, -1), "east": (1, 0), "west": (-1, 0)}[heading]
    for _ in range(4):  # ore in the descent's path (slower to break than stone)
        k = rng.randint(2, steps)
        set_block(w, hx * k, 70 - k + rng.choice((0, 1)), hz * k, rng.choice(("minecraft:coal_ore", "minecraft:iron_ore")))
    place_player(w, 0.5 + rng.uniform(-0.2, 0.2), 70.0, 0.5 + rng.uniform(-0.2, 0.2))
    give(w, (pick, 1))
    broken: list[tuple[int, int, int]] = []
    w.store(w.player.dim).change_listeners.append(lambda x, y, z, old, new: broken.append((x, y, z)) if new == w.blocks.AIR and old != w.blocks.AIR else None)
    h = await SimHarness.create(w, think_pause="tick_freeze", inventory_mode="truth")
    h.facts = facts
    global WORLD
    WORLD = w
    cm = CostModel(w, **model)
    cm.install(h.body, h.pause.actuator, h.extras.get("quick_views"))
    call = SkillCall(skill="bench.dig_speed", tick_budget=400_000, issued_by=Issuer.TEST, stage_epoch=0)
    ctx, _lease = await h.context(call, Priority.SKILL)
    # the "off" arm also runs on code from before this change (no freeze_reads field: every read ran with the world going)
    cfg = MotorConfig() if arm == "on" or "freeze_reads" not in MotorConfig.model_fields else MotorConfig(freeze_reads=False)
    m = Motor(ctx, config=cfg)
    t0 = w.tick
    res = await m.move.staircase_down(int(w.player.y) - steps, heading, tool=pick, max_steps=steps)
    total = w.tick - t0
    n = int(res.data.get("steps", 0) or 0)
    by_phase: dict[str, int] = defaultdict(int)
    by_what: dict[str, int] = defaultdict(int)
    for (ph, what), t in cm.ticks.items():
        by_phase[ph] += t
        by_what[what] += t
    return {
        "seed": seed,
        "heading": heading,
        "arm": arm,
        "pick": pick,
        "ok": res.ok,
        "reason": res.reason,
        "steps": n,
        "ticks": total,
        "ticks_per_block": round(total / max(n, 1), 1),
        "blocks_per_20s": round(400.0 / (total / max(n, 1)), 2) if total else None,
        "by_phase": dict(sorted(by_phase.items(), key=lambda kv: -kv[1])),
        "by_what": dict(sorted(by_what.items(), key=lambda kv: -kv[1])),
        "detail": {f"{ph} / {what}": t for (ph, what), t in sorted(cm.ticks.items(), key=lambda kv: -kv[1])},
        "counts": dict(cm.counts),
        "attributed": sum(cm.ticks.values()),
        "end": (round(w.player.x, 2), round(w.player.y, 2), round(w.player.z, 2)),
        "end_cell": (int(w.player.x // 1), int(w.player.y // 1), int(w.player.z // 1)),
        "motor": {k: getattr(m.mc, k, None) for k in ("read_freezes", "frozen_captures", "reused_reads", "frozen_turns", "frozen_turn_misses", "frozen_turns_off")},
        "broken": sorted(set(broken)),
    }


async def main(a: argparse.Namespace) -> list[dict[str, Any]]:
    facts = load_fact_base()
    model = {"capture_ms": a.capture_ms, "motor_capture_ms": a.motor_capture_ms, "turn_settle_ms": a.turn_settle_ms, "input_settle_ms": a.input_settle_ms, "freeze_ms": a.freeze_ms, "unfreeze_ms": a.unfreeze_ms}
    rows = []
    for s in [int(x) for x in a.seeds.split(",")]:
        for arm in a.arms.split(","):
            rows.append(await one(s, a.steps, arm, PICKS[a.pick], facts, model))
    return rows


def report(rows: list[dict[str, Any]]) -> str:
    out = ["| seed | heading | arm | result | steps | IGT ticks | ticks / block | blocks / 20 s | captures running / frozen | freezes | same steps, cells, end cell as off |", "|---|---|---|---|---|---|---|---|---|---|---|"]
    by = {(r["seed"], r["arm"]): r for r in rows}
    for r in rows:
        ref = by.get((r["seed"], "off"))
        same = "" if r["arm"] == "off" or ref is None else ("yes" if (r["ok"], r["steps"], r["end_cell"], r["broken"]) == (ref["ok"], ref["steps"], ref["end_cell"], ref["broken"]) else "NO")
        c = r["counts"]
        out.append(f"| {r['seed']} | {r['heading']} | {r['arm']} | {r['reason']} | {r['steps']} | {r['ticks']} | {r['ticks_per_block']} | {r['blocks_per_20s']} | {c.get('capture running', 0) + c.get('motor capture running', 0)} / {c.get('capture frozen', 0) + c.get('motor capture frozen', 0)} | {c.get('freezes', 0)} | {same} |")
    for arm in sorted({r["arm"] for r in rows}):
        rs = [r for r in rows if r["arm"] == arm]
        blocks = sum(r["steps"] for r in rs) or 1
        ph: dict[str, float] = defaultdict(float)
        wh: dict[str, float] = defaultdict(float)
        for r in rs:
            for k, v in r["by_phase"].items():
                ph[k] += v
            for k, v in r["by_what"].items():
                wh[k] += v
        tot = sum(r["ticks"] for r in rs) / blocks
        out.append(f"\n**arm {arm}: {tot:.1f} IGT ticks per descended block ({tot / 20:.2f} s; {400 / tot:.1f} blocks per 20 s slice)**\n")
        out.append("| phase | ticks / block | share |\n|---|---|---|")
        for k, v in sorted(ph.items(), key=lambda kv: -kv[1]):
            out.append(f"| {k} | {v / blocks:.1f} | {v / blocks / tot:.0%} |")
        out.append("\n| spent on | ticks / block | share |\n|---|---|---|")
        for k, v in sorted(wh.items(), key=lambda kv: -kv[1]):
            out.append(f"| {k} | {v / blocks:.1f} | {v / blocks / tot:.0%} |")
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--seeds", default="1,2,3")
    ap.add_argument("--arms", default="off,on")
    ap.add_argument("--pick", default="iron", choices=sorted(PICKS))
    ap.add_argument("--capture-ms", type=float, default=120.0)
    ap.add_argument("--motor-capture-ms", type=float, default=35.0)
    ap.add_argument("--turn-settle-ms", type=float, default=80.0)
    ap.add_argument("--input-settle-ms", type=float, default=100.0)
    ap.add_argument("--freeze-ms", type=float, default=15.0)
    ap.add_argument("--unfreeze-ms", type=float, default=10.0)
    ap.add_argument("--json", default=None, help="also write the rows here")
    a = ap.parse_args()
    rows = asyncio.run(main(a))
    print(report(rows))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump({"args": vars(a), "rows": rows}, f, indent=1)
