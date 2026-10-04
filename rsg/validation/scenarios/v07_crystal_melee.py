"""V07 melee on an End crystal (``end_crystal.melee_outcome``).

Procedure (RCON + bot): Easy, unarmoured subject with raised max health so the outcome is a
number, not a death. A crystal stands on an obsidian pedestal ``crystal_distance`` blocks away;
the bot punches it in the open and with an obsidian block in front of its feet ("behind
block"). Sample keys follow the rsg-practice ``crystal_melee`` experiment: params ``stance,
repeat, crystal_distance``; measured ``damage, crystal_destroyed``.

Pass criterion: the outcome recorded for both stances (3 each). The fact's candidates are
``lethal`` (damage at least a full player's health, ``player.max_health``) and ``one_damage``;
the open-stance outcome decides it. Anything else, or a mix, leaves the fact conflicting so
crystals are never punched.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.calculators.base import FactReader
from rsg.core.knowledge import FactBase

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe, median
from . import _common as K
from .base import FactScenario, ScenarioContext

ONE_DAMAGE_MAX_HP = 1.5
"""Upper bound for the ``one_damage`` class: one point plus half a point of rounding."""


def classify(damage: float, max_health: float) -> str:
    if damage >= max_health:
        return "lethal"
    if damage <= ONE_DAMAGE_MAX_HP:
        return "one_damage"
    return "other"


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V07"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 3
    default_params: ClassVar[Mapping[str, Any]] = {"stances": ["open", "behind_block"], "repeats": 3, "crystal_distance": 2, "extra_hp": 60, "origin": [26_000, 150, 26_000]}
    procedure_summary = "the bot punches an End crystal in the open and behind a block; HP lost is recorded"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        x, y, z = await K.damage_lab(ctx, origin=ctx.p("origin"), extra_hp=ctx.p("extra_hp"), floor="obsidian", radius=8)
        gap = int(ctx.p("crystal_distance"))
        for stance in ctx.p("stances"):
            for i in range(int(ctx.p("repeats"))):
                await lab.fill(x + 1, y, z - 1, x + gap + 2, y + 3, z + 1, "air")
                await lab.setblock(x + gap, y, z, "obsidian")
                if stance == "behind_block":
                    await lab.setblock(x + 1, y, z, "obsidian")
                centre = (x + gap + 0.5, y + 1.0, z + 0.5)
                await lab.summon("end_crystal", *centre, {"ShowBottom": False})
                await lab.teleport(x + 0.5, y, z + 0.5)
                await lab.heal()
                await K.look_at(ctx, (centre[0], centre[1] + 0.5, centre[2]))
                watch = await K.DeathWatch.start(lab)
                before = await lab.health()
                await lab.attack(1)
                await lab.wait_ticks(4)
                after = await lab.health()
                died = await watch.died()
                destroyed = await lab.count(C.selector("@e", type="end_crystal", tag=C.HARNESS_TAG)) == 0
                ctx.sample(
                    {"stance": stance, "repeat": i, "crystal_distance": gap},
                    {"damage": round(before - after, 3), "crystal_destroyed": destroyed, "died": died},
                    "ok" if destroyed and not died else "invalid",
                )
                await lab.kill(C.selector("@e", type="end_crystal", tag=C.HARNESS_TAG))

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        max_hp = FactReader(facts).pending_num("player.max_health")
        by: dict[str, list[float]] = {st: K.nums(K.ok(runs, stance=st), "damage") for st in ("open", "behind_block")}
        details: dict[str, Any] = {st: {**describe(v), "classes": [classify(d, max_hp) for d in v]} for st, v in by.items()}
        fid = "end_crystal.melee_outcome"
        open_v = by["open"]
        if len(open_v) < need:
            v = self.inconclusive(fid, f"{len(open_v)} open-stance punches < {need}", n=len(open_v))
        else:
            classes = {classify(d, max_hp) for d in open_v}
            allowed = set(K.candidates(facts, fid))
            if len(classes) == 1 and next(iter(classes)) in allowed:
                outcome = next(iter(classes))
                v = self.decide(fid, FactDecision.VALIDATED, f"open stance: {len(open_v)} punches, median {median(open_v):g} HP -> {outcome}", value=outcome, n=len(open_v), agrees=outcome == facts.get(fid).value)
            else:
                v = self.decide(fid, FactDecision.CONFLICTING, f"open-stance outcomes {sorted(classes)} (damage {open_v}) are not one candidate", value=None, n=len(open_v))
        passed = None if not open_v else all(len(x) >= need for x in by.values())
        return self.verdict(runs, [v], passed=passed, details=details)
