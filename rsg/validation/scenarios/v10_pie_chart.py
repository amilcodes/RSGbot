"""V10 pie-chart spawner signal (``pie_chart.spawner_signal``).

Procedure (needs the client's own pie chart: the rsg-practice driver or another driver with a
client overlay): spawners are placed with commands at known distances from the subject (ground
truth by construction) and, as negatives, the same probe is made with no spawner in range. The
client's Shift+F3 chart at ``blockEntities`` is read; detection means a ``mob_spawner`` entry.

Samples: params ``distance`` (``None`` for a negative probe), ``render_distance``; measured
``detected``, ``percent``.

Pass criterion: calibrated percentages stored per machine and settings (20 spawners). The fact
becomes "the mob_spawner entry is a usable signal" only with at least 90% detection inside the
render distance and at most 10% false positives; otherwise it is recorded as conflicting and the
pie chart stays a tie-breaker.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.observation import ObsChannel

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe
from . import _common as K
from .base import FactScenario, ScenarioContext

SPAWNER_ENTRY = "mob_spawner"
TPR_MIN = 0.90
FPR_MAX = 0.10


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V10"
    mode = "observe_only"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.CLIENT_OVERLAY, DriverCapability.INTEGRATED_WORLD, DriverCapability.PLAYER_STATE})
    sample_target: ClassVar[int | None] = 20
    default_params: ClassVar[Mapping[str, Any]] = {"distances": [8, 16, 24, 32, 48, 64, 80, 96], "repeats": 3, "negatives": 10, "settle_ticks": 40, "origin": [12_000, 120, 12_000]}
    procedure_summary = "spawners placed at known distances (and none for negatives); the client's pie chart is read for mob_spawner"

    async def _probe(self, ctx: ScenarioContext) -> tuple[bool, float | None, int | None]:
        obs = await ctx.driver.observe()
        pie = obs.readings.get(ObsChannel.PIE)
        f3 = obs.readings.get(ObsChannel.F3)
        chart = pie.value_or_none() if pie is not None else None
        rd = None
        if f3 is not None and f3.value_or_none() is not None:
            rd = f3.value_or_none().render_distance
        if chart is None:
            raise ctx.lab.abort("the client pie chart is not readable (open Shift+F3 at blockEntities)")
        entry = chart.find(SPAWNER_ENTRY)
        return entry is not None, (entry.pct_of_parent if entry is not None else None), rd

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        x, y, z = (int(v) for v in ctx.p("origin"))
        await lab.platform(x, y - 1, z, 4, "stone", clear_height=3)
        await lab.prepare_subject()
        await lab.teleport(x + 0.5, y, z + 0.5, -90.0, 0.0)
        for d in [None] * int(ctx.p("negatives")) + [int(v) for v in ctx.p("distances")] * int(ctx.p("repeats")):
            if d is not None:
                await lab.setblock(x + d, y, z, 'spawner{SpawnData:{id:"minecraft:pig"}}')
            await lab.wait_ticks(int(ctx.p("settle_ticks")))
            detected, pct, rd = await self._probe(ctx)
            ctx.sample({"distance": d, "render_distance": rd}, {"detected": detected, "percent": pct})
            if d is not None:
                await lab.setblock(x + d, y, z, "air")

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "pie_chart.spawner_signal"
        rows = [s for s in K.ok(runs) if isinstance(s.measured.get("detected"), bool)]

        def in_range(s: Any) -> bool:
            d, rd = s.params.get("distance"), s.params.get("render_distance")
            return d is not None and (rd is None or float(d) <= float(rd) * 16)

        pos = [s for s in rows if in_range(s)]
        neg = [s for s in rows if s.params.get("distance") is None]
        tp = sum(1 for s in pos if s.measured["detected"])
        fp = sum(1 for s in neg if s.measured["detected"])
        tpr = None if not pos else tp / len(pos)
        fpr = None if not neg else fp / len(neg)
        by_dist: dict[str, list[float]] = defaultdict(list)
        for s in pos:
            if isinstance(s.measured.get("percent"), (int, float)):
                by_dist[str(s.params["distance"])].append(float(s.measured["percent"]))
        calibration = {"name": "pie_chart_spawner", "percent_by_distance": {k: describe(v) for k, v in by_dist.items()}, "tpr": tpr, "fpr": fpr} if pos else None
        details = {"positives": len(pos), "negatives": len(neg), "tpr": tpr, "fpr": fpr}
        need = self.sample_target or 0
        if len(pos) < need or fpr is None:
            v = self.inconclusive(fid, f"{len(pos)} in-range spawner probes (need {need}) and {len(neg)} negative probes", n=len(pos))
            passed = None
        elif tpr is not None and tpr >= TPR_MIN and fpr <= FPR_MAX:
            v = self.decide(fid, FactDecision.VALIDATED, f"mob_spawner detected {tp}/{len(pos)} in range, {fp}/{len(neg)} false positives", value=facts.get(fid).value, n=len(pos), agrees=True)
            passed = True
        else:
            v = self.decide(fid, FactDecision.CONFLICTING, f"detection {tpr:.2f} / false positives {fpr:.2f} miss the {TPR_MIN:.0%}/{FPR_MAX:.0%} bar: tie-breaker only", value=facts.get(fid).conservative_value, n=len(pos), agrees=False)
            passed = True  # calibration recorded; the fact stays conservative
        return self.verdict(runs, [v], passed=passed, details=details, calibration=calibration)
