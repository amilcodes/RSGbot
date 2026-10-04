"""V19 stronghold ring radii (``stronghold.first_ring_radius``).

Procedure (RCON, world rotation): for each of 200 fresh worlds, ``locate stronghold`` from six
points ``probe_radius`` blocks from the origin at 60-degree steps. From that radius every
first-ring stronghold is the nearest one to the probe in its own direction, and no second-ring
stronghold can be nearer, so the unique answers are the first ring. Sample keys follow the
rsg-practice ``stronghold_rings`` experiment: params ``ring, world``; measured ``distance,
bearing_deg``.

Pass criterion: the band confirmed over 200 worlds and the calculator constants updated through
the overlay. A sample envelope always lies strictly inside the generator's band, and the
calculators read the fact as the uniform ring band, so the envelope itself is never written
(that would rule out strongholds the game really places near the edges). Instead:

* the envelope fits a recorded candidate band within one chunk (``CHUNK``) at both edges ->
  validated with the **narrowest** such candidate; an envelope that extends more than a chunk
  past the narrow band selects the wide one;
* the envelope extends past every candidate -> validated with the union of the widest
  candidate and the envelope widened by a chunk (wider than anything recorded, so safe).

The raw envelope stays in ``details``. The stronghold Monte Carlo is re-run with the validated
band for the report.
"""

from __future__ import annotations

import math
from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe
from . import _common as K
from .base import FactScenario, ScenarioContext

CHUNK = 16
"""Distances are snapped by chunk placement; envelopes are compared with one chunk of slack."""


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V19"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.GROUND_TRUTH, DriverCapability.WORLD_ROTATION})
    sample_target: ClassVar[int | None] = 200
    default_params: ClassVar[Mapping[str, Any]] = {"seeds": None, "count": 200, "probe_radius": 1500, "probes": 6, "ring1_max": 3500}
    procedure_summary = "six locate probes at 1,500 blocks per fresh world; unique answers inside 3,500 blocks are the first ring"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        seeds = ctx.p("seeds") or [None] * int(ctx.p("count"))
        r = float(ctx.p("probe_radius"))
        for seed in seeds:
            world = await ctx.driver.new_world(seed)
            key = world.seed if world.seed is not None else seed
            found: dict[tuple[int, int], float] = {}
            for i in range(int(ctx.p("probes"))):
                a = 2 * math.pi * i / int(ctx.p("probes"))
                loc = await lab.locate("stronghold", at=(r * math.cos(a), 64.0, r * math.sin(a)), dimension=Dimension.OVERWORLD)
                if loc is not None:
                    found[(loc.x, loc.z)] = math.hypot(loc.x, loc.z)
            ring1 = {p: d for p, d in found.items() if d <= float(ctx.p("ring1_max"))}
            if not ring1:
                ctx.sample({"ring": 1, "world": key}, {"reason": "no first-ring stronghold located"}, "invalid")
            for (x, z), d in sorted(ring1.items()):
                ctx.sample({"ring": 1, "world": key}, {"target": [x, z], "distance": round(d, 1), "bearing_deg": round(math.degrees(math.atan2(z, x)), 2)})

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "stronghold.first_ring_radius"
        rows = [s for s in K.ok(runs) if int(s.params.get("ring", 1)) == 1 and isinstance(s.measured.get("distance"), (int, float))]
        dists = [float(s.measured["distance"]) for s in rows]
        worlds = K.world_keys(runs, rows)
        need = self.sample_target or 0
        details: dict[str, Any] = {"worlds": len(worlds), "distance": describe(dists)}
        if len(worlds) < need or not dists:
            v = self.inconclusive(fid, f"{len(worlds)} worlds < {need}", n=len(worlds))
            return self.verdict(runs, [v], passed=None, details=details)
        lo, hi = math.floor(min(dists)), math.ceil(max(dists))
        bands = sorted((tuple(int(x) for x in c) for c in K.candidates(facts, fid)), key=lambda b: b[1] - b[0])
        details["envelope"] = [lo, hi]
        # a candidate explains the envelope when both edges lie within a chunk of the band's edges
        fitting = [b for b in bands if b[0] - CHUNK <= lo <= b[0] + CHUNK and b[1] - CHUNK <= hi <= b[1] + CHUNK]
        containing = [b for b in bands if b[0] - CHUNK <= lo and hi <= b[1] + CHUNK]
        details["consistent_bands"] = [list(b) for b in containing]
        rec = facts.get(fid).value
        if fitting or containing:
            band = (fitting or containing)[0]  # narrowest first; never narrower than the matching candidate
            value = [band[0], band[1]]
            how = "fits" if fitting else "lies within"
            agrees = isinstance(rec, list) and [int(rec[0]), int(rec[1])] == value
            v = self.decide(fid, FactDecision.VALIDATED, f"{len(dists)} first-ring strongholds in {len(worlds)} worlds at {lo}-{hi} blocks {how} the band {value}", value=value, n=len(worlds), agrees=agrees)
            passed = True
        else:
            wide = bands[-1]
            value = [min(wide[0], lo - CHUNK), max(wide[1], hi + CHUNK)]
            v = self.decide(fid, FactDecision.VALIDATED, f"first-ring distances {lo}-{hi} fall outside every recorded band {[list(b) for b in bands]}; recorded the widened band {value}", value=value, n=len(worlds), agrees=False)
            passed = False
        try:
            from rsg.calculators.strongholds import stronghold_distance_monte_carlo

            mc = stronghold_distance_monte_carlo(facts, band=(float(value[0]), float(value[1])), trials=20_000)
            details["monte_carlo_origin"] = mc.value.get("distance")
        except Exception as exc:  # the report detail is optional; the verdict does not depend on it
            details["monte_carlo_error"] = repr(exc)
        return self.verdict(runs, [v], passed=passed, details=details)
