"""V10 pie-chart spawner signal (``pie_chart.spawner_signal``).

Procedure (needs the client's own pie chart: the rsg-practice driver or another driver with a
client overlay): spawners are placed with commands at known distances from the subject (ground
truth by construction) and, as negatives, the same probe is made with no spawner in range. The
client's Shift+F3 chart at ``blockEntities`` is read; detection means a ``mob_spawner`` entry.

Samples: params ``distance`` (``None`` for a negative probe), ``render_distance``; measured
``detected``, ``percent``. A read whose chart is not on the ``blockEntities`` slice is an
``invalid`` sample, never a negative (a missing entry means nothing on another slice).

The chart is opened and descended (``tick > level > entities > blockEntities``, by the digit keys
the chart prints) through the driver's subject body when it has one (``press_chord``); otherwise
it must already be open on ``blockEntities``. The client draws the chart at full window
resolution whatever the GUI scale, so on a Retina window its text is small: the overlay reads the
full-resolution capture.

Pass criterion: calibrated percentages stored per machine and settings (20 spawners). The fact
becomes "the mob_spawner entry is a usable signal" only with at least 90% detection inside the
render distance and at most 10% false positives; otherwise it is recorded as conflicting and the
pie chart stays a tie-breaker.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.input_policy import PIE_DIGITS, Chord
from rsg.core.knowledge import FactBase
from rsg.core.observation import ObsChannel, PieChart

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe
from . import _common as K
from .base import FactScenario, ScenarioContext

SPAWNER_ENTRY = "mob_spawner"
TPR_MIN = 0.90
FPR_MAX = 0.10
PIE_DESCEND: tuple[str, ...] = ("tick", "level", "entities", "blockEntities")
TARGET_SLICE = PIE_DESCEND[-1]


def _on_target(chart: PieChart | None) -> bool:
    return chart is not None and bool(chart.path) and chart.path[-1] == TARGET_SLICE


def _child_index(chart: PieChart, name: str) -> int | None:
    for e in chart.entries:
        if e.name == name and e.index is not None:
            return e.index
    for e in chart.entries:
        if name in e.name and e.index is not None:
            return e.index
    return None


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V10"
    mode = "observe_only"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.CLIENT_OVERLAY, DriverCapability.INTEGRATED_WORLD, DriverCapability.PLAYER_STATE})
    sample_target: ClassVar[int | None] = 20
    default_params: ClassVar[Mapping[str, Any]] = {"distances": [8, 16, 24, 32, 48, 64, 80, 96], "repeats": 3, "negatives": 10, "settle_ticks": 40, "chart_settle_ticks": 4, "origin": [12_000, 120, 12_000]}
    procedure_summary = "spawners placed at known distances (and none for negatives); the client's pie chart is read for mob_spawner"

    async def _read(self, ctx: ScenarioContext) -> tuple[PieChart | None, int | None]:
        obs = await ctx.driver.observe()
        pie = obs.readings.get(ObsChannel.PIE_CHART)
        f3 = obs.readings.get(ObsChannel.F3)
        chart = pie.value_or_none() if pie is not None else None
        rd = None
        if f3 is not None and f3.value_or_none() is not None:
            rd = f3.value_or_none().render_distance
        return chart, rd

    async def open_chart(self, ctx: ScenarioContext) -> None:
        """Bring the chart to ``blockEntities`` through the subject body's chords (when it has
        them): Shift+F3 when no chart is shown, then one digit per level of :data:`PIE_DESCEND`."""
        chart, _ = await self._read(ctx)
        if _on_target(chart):
            return
        body = getattr(ctx.driver, "body", None)
        press = getattr(body, "press_chord", None)
        if not callable(press):
            raise ctx.lab.abort("the client pie chart is not on blockEntities and the driver has no subject body to open it (open Shift+F3 and descend tick > level > entities > blockEntities)")
        settle = int(ctx.p("chart_settle_ticks"))
        if chart is None:
            await press(Chord.SHIFT_F3)
            await ctx.lab.wait_ticks(settle)
            chart, _ = await self._read(ctx)
            if chart is None:
                raise ctx.lab.abort("Shift+F3 shows no readable pie chart (is F3 open? the chart text needs the full-resolution capture)")
        for name in PIE_DESCEND:
            if _on_target(chart):
                return
            assert chart is not None
            if name in chart.path:
                continue
            idx = _child_index(chart, name)
            if idx is None or not 0 <= idx < len(PIE_DIGITS):
                raise ctx.lab.abort(f"the pie chart at {'/'.join(chart.path)} has no {name!r} slice to descend into")
            await press(PIE_DIGITS[idx])
            await ctx.lab.wait_ticks(settle)
            chart, _ = await self._read(ctx)
            if chart is None:
                raise ctx.lab.abort("the pie chart became unreadable while descending")
        if not _on_target(chart):
            raise ctx.lab.abort(f"the pie chart stopped at {'/'.join(chart.path) if chart else None}, not blockEntities")

    async def _probe(self, ctx: ScenarioContext) -> tuple[bool | None, float | None, int | None]:
        """(detected, percent of the parent slice, render distance); detected is None when the
        chart is not on blockEntities (an invalid read, not a negative)."""
        chart, rd = await self._read(ctx)
        if chart is None:
            raise ctx.lab.abort("the client pie chart is not readable (open Shift+F3 at blockEntities)")
        if not _on_target(chart):
            return None, None, rd
        entry = chart.find(SPAWNER_ENTRY)
        return entry is not None, (entry.pct_of_parent if entry is not None else None), rd

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        x, y, z = (int(v) for v in ctx.p("origin"))
        await lab.platform(x, y - 1, z, 4, "stone", clear_height=3)
        await lab.prepare_subject()
        await lab.teleport(x + 0.5, y, z + 0.5, -90.0, 0.0)
        await self.open_chart(ctx)
        for d in [None] * int(ctx.p("negatives")) + [int(v) for v in ctx.p("distances")] * int(ctx.p("repeats")):
            if d is not None:
                await lab.setblock(x + d, y, z, 'spawner{SpawnData:{id:"minecraft:pig"}}')
            await lab.wait_ticks(int(ctx.p("settle_ticks")))
            detected, pct, rd = await self._probe(ctx)
            if detected is None:
                ctx.sample({"distance": d, "render_distance": rd}, {"reason": "pie chart not on blockEntities"}, "invalid")
            else:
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
