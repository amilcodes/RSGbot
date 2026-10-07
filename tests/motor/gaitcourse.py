"""Mixed-terrain walking courses for the gait regression tests and the offline gait bench.

A course is a 20-30 block walk on the simulator with vanilla walking inertia: grass and flowers on
the path, a 1-high plateau (step up, step down), a 1-deep ditch (step down, jump out), a pond and a
4-deep pit beside the path (a confirmed edge and water within two blocks). The hazard channel is
rewritten into the pixel body's view-limited classical reading (``view_limited``: lava / fire /
magma only where the frustum shows them, never drops), which is what made the live T1 walks crouch
and hop. :class:`GaitProbe` scores a walk from the simulator's ground truth, tick by tick: sneak
toggles, jump presses and how many were real 1-high steps, stops (forward released with distance
left), blocks per second of game time, falls of more than 2 blocks and water entries.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any

from rsg.bodies.sim import SimWorld
from rsg.bodies.sim.testkit import fill, flat_world, set_block

FLOOR_Y = 69  # flat_world: the player stands at y 70 on a stone floor at 69
PLANTS = ("minecraft:grass",)  # the simulator's one ground plant (flowers and ferns behave the same for the F3 probe)


@dataclass
class Course:
    world: SimWorld
    target: tuple[float, float]
    length: float
    features: list[str]


def build_course(seed: int, *, length: float | None = None) -> Course:
    """A seeded course along +z (the walk's start yaw is random, so the first move turns)."""
    rng = random.Random(seed)
    w = flat_world(seed=seed, half=40, walk_inertia=True)
    L = length if length is not None else rng.uniform(20.0, 30.0)
    dx = rng.uniform(-3.0, 3.0)
    tx, tz = 0.5 + dx, 0.5 + L
    feats: list[str] = []
    # plants on and around the path (walked through; the F3 probe hits them at the feet level)
    for z in range(1, int(L) + 2):
        for x in range(-4, 5):
            if rng.random() < 0.3:
                set_block(w, x, FLOOR_Y + 1, z, PLANTS[0])
    # a 1-high plateau across the path (step up, then step down)
    za = rng.randint(5, 8)
    zb = za + rng.randint(2, 4)
    fill(w, -6, FLOOR_Y + 1, za, 6, FLOOR_Y + 1, zb, "minecraft:dirt")
    fill(w, -6, FLOOR_Y + 2, za, 6, FLOOR_Y + 2, zb, "minecraft:air")
    feats.append(f"plateau z{za}-{zb}")
    # a 1-deep ditch across the path (step down, jump out)
    zd = zb + rng.randint(4, 6)
    if zd < L - 3:
        fill(w, -6, FLOOR_Y, zd, 6, FLOOR_Y, zd, "minecraft:air")
        fill(w, -6, FLOOR_Y + 1, zd, 6, FLOOR_Y + 1, zd, "minecraft:air")
        feats.append(f"ditch z{zd}")
    # a pond and a deep pit beside the path (lateral 3 blocks), after the ditch
    zp = min(int(L) - 4, zd + rng.randint(3, 5))
    side = rng.choice((-1, 1))
    px0 = math.floor(0.5 + dx * zp / L) + 3 * side
    fill(w, min(px0, px0 + 2 * side), FLOOR_Y, zp, max(px0, px0 + 2 * side), FLOOR_Y, zp + 2, "minecraft:water")
    fill(w, min(px0, px0 + 2 * side), FLOOR_Y + 1, zp, max(px0, px0 + 2 * side), FLOOR_Y + 1, zp + 2, "minecraft:air")
    feats.append(f"pond x{px0} z{zp}")
    kx0 = math.floor(0.5 + dx * (zp + 4) / L) - 3 * side
    if zp + 6 < L:
        fill(w, min(kx0, kx0 - 2 * side), FLOOR_Y - 3, zp + 4, max(kx0, kx0 - 2 * side), FLOOR_Y + 1, zp + 6, "minecraft:air")
        feats.append(f"pit x{kx0} z{zp + 4}")
    w.player.yaw = rng.uniform(-180.0, 180.0)
    return Course(w, (tx, tz), math.hypot(tx - 0.5, tz - 0.5), feats)


@dataclass
class GaitProbe:
    """Ground-truth gait counters, sampled every simulated tick (see the module docstring)."""

    world: SimWorld
    target: tuple[float, float]
    tol: float = 0.5
    ticks: int = 0
    sneak_toggles: int = 0
    jumps: int = 0
    real_steps: int = 0
    stops: int = 0
    falls: int = 0
    water_entries: int = 0
    max_drop: float = 0.0
    path: float = 0.0
    arrived_tick: int | None = None
    _prev: Any = None
    _pending_jumps: list[tuple[int, float]] = field(default_factory=list)
    _ground_y: float | None = None

    def install(self) -> "GaitProbe":
        w = self.world
        original = w.step

        def step() -> None:
            original()
            self.sample()

        w.step = step  # type: ignore[method-assign]
        p = w.player
        self._prev = (p.keys.sneak, p.keys.jump, p.keys.forward, p.x, p.z, False)
        self._ground_y = p.y if p.on_ground else None
        return self

    def sample(self) -> None:
        w, p = self.world, self.world.player
        self.ticks += 1
        sneak, jump, fwd = bool(p.keys.sneak), bool(p.keys.jump), bool(p.keys.forward)
        psneak, pjump, pfwd, px, pz, pwater = self._prev
        in_water = w._fluid_state()[0]
        if sneak and not psneak:
            self.sneak_toggles += 1
        if jump and not pjump and p.on_ground is not None:
            self.jumps += 1
            self._pending_jumps.append((self.ticks, self._ground_y if self._ground_y is not None else p.y))
        dist = math.hypot(p.x - self.target[0], p.z - self.target[1])
        if pfwd and not fwd and dist > self.tol + 0.5:
            self.stops += 1
        if in_water and not pwater:
            self.water_entries += 1
        self.path += math.hypot(p.x - px, p.z - pz)
        if p.on_ground:
            if self._ground_y is not None and self._ground_y - p.y > 2.0:
                self.falls += 1
            if self._ground_y is not None:
                self.max_drop = max(self.max_drop, self._ground_y - p.y)
            self._ground_y = p.y
            keep = []
            for t0, y0 in self._pending_jumps:
                if p.y >= y0 + 0.9:
                    self.real_steps += 1
                elif self.ticks - t0 < 20:
                    keep.append((t0, y0))
            self._pending_jumps = keep
        if self.arrived_tick is None and dist <= self.tol + 0.1:
            self.arrived_tick = self.ticks
        self._prev = (sneak, jump, fwd, p.x, p.z, in_water)

    def report(self) -> dict[str, Any]:
        t = self.arrived_tick or self.ticks
        per10 = (lambda n: round(10.0 * n / self.path, 2)) if self.path > 0.5 else (lambda n: None)
        return {
            "ticks": self.ticks,
            "blocks": round(self.path, 2),
            "bps_igt": round(self.path / (t / 20.0), 2) if t else None,
            "sneak_toggles": self.sneak_toggles,
            "jumps": self.jumps,
            "real_steps": self.real_steps,
            "false_jumps": self.jumps - self.real_steps,
            "stops": self.stops,
            "stops_per_10_blocks": per10(self.stops),
            "falls_gt2": self.falls,
            "water_entries": self.water_entries,
        }


__all__ = ["Course", "GaitProbe", "build_course"]
