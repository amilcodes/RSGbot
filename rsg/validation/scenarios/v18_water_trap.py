"""V18 dragon water trap (``dragon.water_trap_works``).

Procedure (observe only; an operator builds the trap): the operator builds the trap (obsidian
with water on top, high above the fountain) and passes its box as ``trap_box``
``[x1, y1, z1, x2, y2, z2]``. The harness polls the dragon's position and phase every
``interval_ticks`` for ``observe_s`` and calls the build "caught" when the dragon stays inside
the box for ``caught_ticks`` consecutive ticks. One sample per build: params ``build``; measured
``caught, seconds_to_catch``. The rsg-practice ``dragon_observer`` writes per-interval samples;
their ``caught`` decision comes from its summary.

Pass criterion: the outcome recorded over 3 builds. The safe route never relies on the trap; the
fact only says whether it works.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..errors import ReplyParseError
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from . import _common as K
from .base import FactScenario, ScenarioContext


def inside(p: tuple[float, float, float], box: list[float]) -> bool:
    lo = [min(box[i], box[i + 3]) for i in range(3)]
    hi = [max(box[i], box[i + 3]) + 1 for i in range(3)]
    return all(lo[i] <= p[i] <= hi[i] for i in range(3))


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V18"
    mode = "observe_only"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.GROUND_TRUTH})
    sample_target: ClassVar[int | None] = 3
    default_params: ClassVar[Mapping[str, Any]] = {"trap_box": None, "build": 0, "observe_s": 600, "interval_ticks": 5, "caught_ticks": 100}
    procedure_summary = "watch the dragon against the operator-built trap box; caught = inside the box for 100 ticks"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        box = ctx.p("trap_box")
        if not box or len(box) != 6:
            raise lab.abort("set trap_box [x1, y1, z1, x2, y2, z2] around the operator-built trap")
        dragon = C.selector("@e", type="ender_dragon", limit=1)
        streak = 0
        caught_at: int | None = None
        interval = int(ctx.p("interval_ticks"))
        for t in range(0, int(ctx.p("observe_s")) * 20, interval):
            try:
                pos = C.parse_entity_vec3(await lab.text(C.in_dimension(Dimension.END, C.data_get_entity(dragon, "Pos"))))
            except ReplyParseError:
                raise lab.abort("no ender dragon in the End") from None
            streak = streak + interval if inside(pos, [float(v) for v in box]) else 0
            if streak >= int(ctx.p("caught_ticks")):
                caught_at = t
                break
            await lab.wait_ticks(interval)
        ctx.sample({"build": ctx.p("build")}, {"caught": caught_at is not None, "seconds_to_catch": None if caught_at is None else caught_at / 20.0})

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "dragon.water_trap_works"
        outcomes = K.bool_values(K.ok(runs), "caught")
        for r in runs:  # the mod's observer decides per run in its summary
            if not r.ok_samples(where=lambda s: "caught" in s.measured) and isinstance(r.driver_measured_values.get(fid), dict):
                c = r.driver_measured_values[fid].get("caught")
                if isinstance(c, int):
                    outcomes.extend([True] * c + [False] * int(r.driver_measured_values[fid].get("not_caught") or 0))
        need = self.sample_target or 0
        if len(outcomes) < need:
            v = self.inconclusive(fid, f"{len(outcomes)} builds < {need}", n=len(outcomes))
        else:
            u = K.unanimous(outcomes)
            if u is None:
                v = self.decide(fid, FactDecision.CONFLICTING, f"caught in {sum(outcomes)} of {len(outcomes)} builds", value=None, n=len(outcomes))
            else:
                v = self.decide(fid, FactDecision.VALIDATED, f"caught in {sum(outcomes)} of {len(outcomes)} builds", value=u, n=len(outcomes))
        return self.verdict(runs, [v], passed=None if len(outcomes) < need else True, details={"outcomes": outcomes})
