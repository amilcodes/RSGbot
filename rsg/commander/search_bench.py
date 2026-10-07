"""Offline benchmark of the coded search policy on simulated worlds (no game, no body, no model).

``python -m rsg.commander.search_bench --worlds 60 --json out.json`` runs every target on the same
seeded worlds with four policies and reports success within the travel budget, blocks walked to the
find, probes, and the re-probe rate (probes within half a sight radius of an earlier one):

* ``coded`` - :func:`rsg.worldmodel.search_policy.decide` leg by leg (this module's subject);
* ``quadrant`` (Nether structures only) - what ``nether.structure_search`` + ``nether.search_step_out``
  do today: probe every 64 blocks toward the inner-quadrant centres in the calculator's order
  (``nether_quadrant_search_order``, 12 points), then one region (432) step-out after another;
* ``frontier`` - the spatial memory's greedy frontier advice (``SpatialMemory.frontier_yaw``), one
  leg at a time, probing after each leg (what explore legs do with the memory on);
* ``spiral`` - a square spiral from the origin, probing every slot pitch of the coded policy (reach x slot_factor).

``--interrupt K`` runs every policy as the LLM would call it: K probes per call, then a 48-block detour
in a random direction (the agent did something else), then the next call. The coded policy keeps its
state in the memory; ``quadrant`` and ``spiral`` restart their pattern from where the player stands (a
stateless skill called again does); ``frontier`` reads the memory, so it needs no state.

The worlds are TOY worlds built from the placement rules the policy assumes (Nether regions of 432
with P(fortress) 0.4 / P(bastion) 0.504, villages one per 512 cell with a per-world probability drawn
in 0.2-0.5, warped-forest / lava / exposed-iron blobs at made-up densities) and a per-world true sight
radius 0.75-1.25 x the policy's assumed one, detection probability 0.9 per probe, 10% of legs blocked
halfway. They measure how the policies compare on the same worlds, not live success rates.
The agent sees only what a probe or its own path reveals; the memory is the real SpatialMemory.

It lives with the Commander's offline tools (moved from ``rsg.worldmodel`` on 2026-10-07) because it
replays the Nether skills' probe pattern (:mod:`rsg.skills.nether.geometry`), and the world model
may not import skills (``tests/core/test_import_boundaries.py``).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import statistics
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from rsg.worldmodel.search_policy import NETHER, OVERWORLD, TARGETS, TargetSpec, decide, find_known, state_for
from rsg.worldmodel.spatial import SpatialMemory, bearing, direction

SPEED_BPS = {NETHER: 3.0, OVERWORLD: 4.3}
WALK_DETECT = 12.0  # anything this close to the path is found by walking past it
P_DETECT = 0.9
P_LEG_FAIL = 0.1
# a probe costs IGT too: the Nether probe (8-view turn, counter reads, pie chart) ~20 s = 60 blocks of travel
# at 3 b/s; an 8-view survey ~8 s = 35 blocks at 4.3 b/s. Budgets and the cost metric count both.
PROBE_COST = {NETHER: 60.0, OVERWORLD: 35.0}


@dataclass
class Thing:
    kind: str  # the memory kind a sighting records
    x: float
    z: float
    radius: float = 0.0  # blobs (biomes, pools): detected at the edge


@dataclass
class World:
    seed: int
    dim: str
    origin: tuple[float, float]
    things: list[Thing]
    sight_scale: float


def nether_world(seed: int) -> World:
    rng = random.Random(seed * 7919 + 1)
    a, r = rng.random() * 2 * math.pi, 200.0 * math.sqrt(rng.random())
    origin = (r * math.cos(a), r * math.sin(a))
    things: list[Thing] = []
    for rx in range(-5, 5):
        for rz in range(-5, 5):
            x = rx * 432 + rng.randrange(23) * 16 + 8
            z = rz * 432 + rng.randrange(23) * 16 + 8
            u = rng.random()
            if u < 0.4:
                things.append(Thing("structure:fortress", x, z))
            elif rng.random() >= 0.16:
                things.append(Thing("structure:bastion", x, z))
            n = _poisson(rng, 0.8)
            for _ in range(n):
                things.append(Thing("warped_forest", rx * 432 + rng.random() * 432, rz * 432 + rng.random() * 432, rng.uniform(30.0, 100.0)))
    return World(seed, NETHER, origin, things, rng.uniform(0.75, 1.25))


def overworld_world(seed: int) -> World:
    rng = random.Random(seed * 104729 + 2)
    origin = (rng.uniform(-100, 100), rng.uniform(-100, 100))
    things: list[Thing] = []
    p_village = rng.uniform(0.2, 0.5)
    for rx in range(-4, 4):
        for rz in range(-4, 4):
            if rng.random() < p_village:
                things.append(Thing("structure:village", rx * 512 + rng.randrange(24) * 16 + 8, rz * 512 + rng.randrange(24) * 16 + 8, 40.0))
    area = 1600.0 * 1600.0
    for kind, per_10k, rad in (("lava", 0.12, (3.0, 7.0)), ("ore:iron", 0.6, (0.0, 1.0))):
        n = _poisson(rng, area / 10_000.0 * per_10k)
        for _ in range(n):
            things.append(Thing(kind, rng.uniform(-800, 800), rng.uniform(-800, 800), rng.uniform(*rad)))
    return World(seed, OVERWORLD, origin, things, rng.uniform(0.75, 1.25))


def _poisson(rng: random.Random, lam: float) -> int:
    l, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= l:
            return k
        k += 1


class Agent:
    """Walks straight lines (10% of legs blocked halfway), feeds the real SpatialMemory, probes."""

    def __init__(self, world: World, spec: TargetSpec, seed: int) -> None:
        self.w = world
        self.spec = spec
        self.rng = random.Random(seed)
        self.mem = SpatialMemory()
        self.pos = world.origin
        self.t = 0.0
        self.travelled = 0.0
        self.probes: list[tuple[float, float]] = []
        self._revealed: set[int] = set()
        self.mem.observe_position(self.t, self.pos[0], 70.0, self.pos[1], world.dim, yaw=0.0)
        if world.dim == NETHER:
            self.mem.landmarks.append(_portal(world))

    def _reveal(self, i: int, th: Thing, x: float, z: float) -> None:
        if i in self._revealed:
            return
        self._revealed.add(i)
        # the sighting lands at the nearest point of the thing (approximate, as a detection would)
        d = math.hypot(th.x - x, th.z - z)
        k = max(0.0, d - th.radius) / d if d > 0 else 0.0
        self.mem.sight(self.w.dim, x + (th.x - x) * k, z + (th.z - z) * k, th.kind, t=self.t, approx=True, source="bench")

    def walk(self, to: tuple[float, float]) -> bool:
        x0, z0 = self.pos
        d = math.hypot(to[0] - x0, to[1] - z0)
        ok = True
        frac = 1.0
        if d > 8.0 and self.rng.random() < P_LEG_FAIL:
            ok, frac = False, self.rng.uniform(0.2, 0.8)
        yaw = bearing(x0, z0, to[0], to[1]) if d > 0 else 0.0
        steps = max(1, int(d * frac / 2.0))
        speed = SPEED_BPS[self.w.dim]
        for s in range(1, steps + 1):
            f = frac * s / steps
            x, z = x0 + (to[0] - x0) * f, z0 + (to[1] - z0) * f
            self.t += (d * frac / steps) / speed
            self.mem.observe_position(self.t, x, 70.0, z, self.w.dim, yaw=yaw)
            if s % 4 == 0 or s == steps:
                for i, th in enumerate(self.w.things):
                    if abs(th.x - x) < WALK_DETECT + th.radius and abs(th.z - z) < WALK_DETECT + th.radius and math.hypot(th.x - x, th.z - z) - th.radius <= WALK_DETECT:
                        self._reveal(i, th, x, z)
        self.travelled += d * frac
        self.pos = (x0 + (to[0] - x0) * frac, z0 + (to[1] - z0) * frac)
        if not ok:
            self.mem.on_outcome("nether.travel_blocked" if self.w.dim == NETHER else "motor.blocked", t=self.t)
        return ok

    def probe(self) -> None:
        x, z = self.pos
        self.t += 20.0
        self.mem.record_probe(self.spec.probe, x, z, t=self.t, dim=self.w.dim)
        self.probes.append((x, z))
        sight = self.spec.sight * self.w.sight_scale
        for i, th in enumerate(self.w.things):
            if th.kind in self.spec.kinds or th.kind in (self.spec.grid.family if self.spec.grid else ()):
                if math.hypot(th.x - x, th.z - z) - th.radius <= sight and self.rng.random() < P_DETECT:
                    self._reveal(i, th, x, z)

    @property
    def cost(self) -> float:
        return self.travelled + PROBE_COST[self.w.dim] * len(self.probes)

    def found(self) -> bool:
        return find_known(self.mem, self.spec, self.pos, dim=self.w.dim) is not None


def _portal(world: World) -> Any:
    from rsg.worldmodel.spatial import SpatialLandmark

    return SpatialLandmark("nether_portal", world.origin[0], 70.0, world.origin[1], world.dim, "coords", 0.0, "portal-0")


# -- policies -----------------------------------------------------------------------------------------------------------
CALL_END = "call_end"


def run_coded(a: Agent, budget: float, max_probes: int = 0) -> str:
    """One call of the coded policy (state kept in the memory across calls, as the skill does)."""
    st = state_for(a.mem, a.spec.name, here=a.pos)
    n = 0
    while a.cost < budget:
        d = decide(a.mem, st, a.spec, here=a.pos)
        if d.kind == "found":
            return "found"
        if d.kind == "give_up":
            return d.reason
        assert d.waypoint is not None
        frm = a.pos
        if math.hypot(d.waypoint[0] - frm[0], d.waypoint[1] - frm[1]) > 2.0:
            if a.walk(d.waypoint):
                st.leg_done(frm, a.pos)
            else:
                st.leg_failed(frm, d.waypoint, a.pos, t=a.t)
                continue
        if d.probe:
            a.probe()
            st.probes += 1
            n += 1
        if a.found():
            return "found"
        if max_probes and n >= max_probes:
            return CALL_END
    return "budget"


def _points_policy(points: Callable[[Agent], Sequence[tuple[float, float]] | None], reset: Callable[[Agent], None] = lambda a: None) -> Callable[[Agent, float, int], str]:
    """A probe-point generator as a policy. ``reset`` runs at the start of every call: a stateless skill
    called again starts its pattern afresh from where the player stands (nether.structure_search does)."""

    def run(a: Agent, budget: float, max_probes: int = 0) -> str:
        reset(a)
        a.probe()
        n = 1
        if a.found():
            return "found"
        while a.cost < budget:
            pts = points(a)
            if not pts:
                return "no_points"
            for p in pts:
                if max_probes and n >= max_probes:
                    return CALL_END
                a.walk(p)
                a.probe()
                n += 1
                if a.found():
                    return "found"
                if a.cost >= budget:
                    break
        return "budget"

    return run


def run_calls(policy: Callable[[Agent, float, int], str], a: Agent, budget: float, interrupt: int = 0) -> str:
    """Run a policy as the LLM would call it: ``interrupt`` probes per call (0: one call), and between calls a
    48-block detour in a random direction (the agent did something else: a fight, a gather, a replan)."""
    while True:
        r = policy(a, budget, interrupt)
        if r != CALL_END:
            return r
        if a.cost >= budget:
            return "budget"
        y = a.rng.uniform(-180.0, 180.0)
        dx, dz = direction(y)
        a.walk((a.pos[0] + dx * 48.0, a.pos[1] + dz * 48.0))


def quadrant_points(facts: Any) -> Callable[[Agent], Sequence[tuple[float, float]] | None]:
    from rsg.calculators.structures import nether_quadrant_search_order
    from rsg.core.units import Vec3
    from rsg.skills.nether.geometry import probe_points, quadrants_from_calc, step_out_target

    def pts(a: Agent) -> Sequence[tuple[float, float]]:
        ox, oz = a.w.origin  # the Nether portal (entry_point): the quadrant calculator and step-outs use it
        if not getattr(a, "_quad_done", False):
            a._quad_done = True  # type: ignore[attr-defined]
            calc = nether_quadrant_search_order(facts, entry_x=ox, entry_z=oz)
            quads = quadrants_from_calc(calc.value)
            return [p for _q, p in probe_points(a.pos, quads, 64.0, max_points=12)[1:]]
        _h, tgt = step_out_target(Vec3(a.pos[0], 70.0, a.pos[1]), Vec3(ox, 70.0, oz), 432.0)
        return [(tgt.x, tgt.z)]

    return pts


def frontier_points(a: Agent) -> Sequence[tuple[float, float]]:
    yaw = a.mem.frontier_yaw(a.pos[0], a.pos[1], heading=a.mem.yaw)
    if yaw is None:
        yaw = a.rng.uniform(-180, 180)
    dx, dz = direction(yaw)
    return [(a.pos[0] + dx * a.spec.leg, a.pos[1] + dz * a.spec.leg)]


def spiral_points(a: Agent) -> Sequence[tuple[float, float]]:
    if getattr(a, "_spiral", None) is None:
        s = a.spec.reach * a.spec.slot_factor
        ox, oz = getattr(a, "_spiral_origin", None) or a.w.origin
        verts = [(ox, oz)]
        x, z, n = ox, oz, 1
        dirs = [(1, 0), (0, 1), (-1, 0), (0, -1)]
        i = 0
        while n * s < 2 * a.spec.max_radius + 2 * s:
            for _ in range(2):
                dx, dz = dirs[i % 4]
                x, z = x + dx * n * s, z + dz * n * s
                verts.append((x, z))
                i += 1
            n += 1
        pts: list[tuple[float, float]] = []
        for (x0, z0), (x1, z1) in zip(verts, verts[1:]):
            k = max(1, int(round(math.hypot(x1 - x0, z1 - z0) / s)))
            pts += [(x0 + (x1 - x0) * j / k, z0 + (z1 - z0) * j / k) for j in range(1, k + 1)]
        a._spiral = pts  # type: ignore[attr-defined]
        return pts
    return []


# -- the bench ------------------------------------------------------------------------------------------------------
@dataclass
class Row:
    target: str
    policy: str
    seed: int
    found: bool
    travelled: float
    cost: float
    probes: int
    reprobes: int
    reason: str


def _reprobes(probes: Sequence[tuple[float, float]], sight: float) -> int:
    n = 0
    for i, (x, z) in enumerate(probes):
        if any(math.hypot(x - px, z - pz) < 0.5 * sight for px, pz in probes[:i]):
            n += 1
    return n


def budget_of(spec: TargetSpec) -> float:
    """The cost budget (blocks walked + probe cost) every policy gets: the target's travel limit (the coded policy's own limits count travel only, so they never bind first)."""
    return spec.max_travel


def _spiral_reset(a: Agent) -> None:
    a._spiral = None  # type: ignore[attr-defined]
    a._spiral_origin = a.pos  # type: ignore[attr-defined]


def _quadrant_reset(a: Agent) -> None:
    a._quad_done = False  # type: ignore[attr-defined]


def run_bench(worlds: int = 40, targets: Sequence[str] | None = None, policies: Sequence[str] | None = None, *, seed0: int = 1, interrupt: int = 0) -> list[Row]:
    facts = None
    rows: list[Row] = []
    for name in targets or TARGETS:
        spec = TARGETS[name]
        pols: dict[str, Callable[[Agent, float, int], str]] = {"coded": run_coded, "frontier": _points_policy(frontier_points), "spiral": _points_policy(spiral_points, _spiral_reset)}
        if spec.dim == NETHER and spec.grid is not None:
            if facts is None:
                from rsg.knowledge.facts import load_fact_base

                facts = load_fact_base()
            pols["quadrant"] = _points_policy(quadrant_points(facts), _quadrant_reset)
        for pname, run in pols.items():
            if policies and pname not in policies:
                continue
            for k in range(worlds):
                seed = seed0 + k
                w = nether_world(seed) if spec.dim == NETHER else overworld_world(seed)
                a = Agent(w, spec, seed * 31 + 7)
                res = run_calls(run, a, budget_of(spec), interrupt)
                found = a.found()
                rows.append(Row(name, pname, seed, found, round(a.travelled, 1), round(a.cost, 1), len(a.probes), _reprobes(a.probes, spec.sight), "found" if found else res))
    return rows


def summarize(rows: Sequence[Row]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        out.setdefault(r.target, {}).setdefault(r.policy, []).append(r)
    summ: dict[str, dict[str, Any]] = {}
    for t, by in out.items():
        summ[t] = {}
        for p, rs in by.items():
            ok = [r for r in rs if r.found]
            tr = sorted(r.cost for r in ok)
            probes = sum(r.probes for r in rs)
            summ[t][p] = {
                "worlds": len(rs),
                "success": round(len(ok) / len(rs), 3),
                "median_cost_to_find": round(statistics.median(tr), 0) if tr else None,
                "p90_cost_to_find": round(tr[min(len(tr) - 1, int(0.9 * len(tr)))], 0) if tr else None,
                "mean_cost_all": round(sum(r.cost for r in rs) / len(rs), 0),
                "mean_blocks_all": round(sum(r.travelled for r in rs) / len(rs), 0),
                "probes_per_world": round(probes / len(rs), 1),
                "reprobe_rate": round(sum(r.reprobes for r in rs) / probes, 3) if probes else 0.0,
                "end_reasons": {k: sum(1 for r in rs if r.reason == k) for k in sorted({r.reason for r in rs})},
            }
    return summ


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--worlds", type=int, default=40)
    ap.add_argument("--targets", nargs="*", default=None)
    ap.add_argument("--policies", nargs="*", default=None)
    ap.add_argument("--seed0", type=int, default=1)
    ap.add_argument("--interrupt", type=int, default=0, help="probes per call (0: one uninterrupted call); a 48-block detour between calls")
    ap.add_argument("--json", type=Path, default=None)
    a = ap.parse_args(argv)
    rows = run_bench(a.worlds, a.targets, a.policies, seed0=a.seed0, interrupt=a.interrupt)
    summ = summarize(rows)
    for t, by in summ.items():
        print(t)
        for p, s in by.items():
            print(f"  {p:9s} success {s['success']:.2f}  median {s['median_cost_to_find']}  p90 {s['p90_cost_to_find']}  probes {s['probes_per_world']}  reprobe {s['reprobe_rate']:.2f}  {s['end_reasons']}")
    if a.json is not None:
        a.json.write_text(json.dumps({"args": {k: (str(v) if isinstance(v, Path) else v) for k, v in vars(a).items()}, "summary": summ, "rows": [r.__dict__ for r in rows]}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
