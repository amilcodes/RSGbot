"""V04 fire resistance against blaze fireballs and melee
(``fire_resistance.blocks_blaze_fireball``, ``fire_resistance.blocks_blaze_melee``).

Procedure (RCON): Easy, unarmoured subject, regeneration off. With Fire Resistance active (and,
as a control, without it) a blaze is summoned at ``range`` blocks and the subject's health is
watched through a full volley; for melee a blaze is summoned beside the subject. Samples follow
the rsg-practice ``fire_res_blaze`` keys: params ``kind`` (volley | melee), ``fire_resistance``,
``index``; measured ``damage``, ``attack_landed``.

Pass criterion: fireball damage with the effect recorded (expected 0) over 3 volleys, and melee
still damages. The control must show that fireballs and melee actually landed; otherwise the
result is inconclusive rather than "immune".
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import mean
from . import _common as K
from .base import FactScenario, ScenarioContext

NO_DAMAGE_HP = 0.05


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V04"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE})
    sample_target: ClassVar[int | None] = 3
    default_params: ClassVar[Mapping[str, Any]] = {
        "volleys": 3, "melee_hits": 3, "control": True, "extra_hp": 60, "range": 6,
        "volley_ticks": 160, "melee_ticks": 60, "origin": [4_000, 80, 4_000],
    }
    procedure_summary = "blaze volleys and blaze melee against the subject with and without Fire Resistance"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        nether = Dimension.NETHER
        x, y, z = await K.damage_lab(ctx, origin=ctx.p("origin"), dimension=nether, extra_hp=ctx.p("extra_hp"), floor="netherrack", radius=14)
        settings = [True, False] if ctx.p("control") else [True]
        for fr in settings:
            for kind, count, dist, ticks in (("volley", int(ctx.p("volleys")), float(ctx.p("range")), int(ctx.p("volley_ticks"))), ("melee", int(ctx.p("melee_hits")), 1.2, int(ctx.p("melee_ticks")))):
                for i in range(count):
                    await lab.teleport(x + 0.5, y, z + 0.5, -90.0, 0.0, dimension=nether)
                    await lab.heal()
                    if fr:
                        await lab.cmd(C.effect_give(lab.player, "fire_resistance", 600, 0))
                    watch = await K.DeathWatch.start(lab)
                    before = await lab.health()
                    await lab.summon("blaze", x + 0.5 + dist, y, z + 0.5, {"PersistenceRequired": True}, dimension=nether)
                    lowest = before
                    for _ in range(0, ticks, 4):
                        await lab.wait_ticks(4)
                        lowest = min(lowest, await lab.health())
                    await lab.kill(C.selector("@e", tag=C.HARNESS_TAG))
                    await lab.kill(C.selector("@e", type="small_fireball"))
                    await lab.cmd(C.effect_clear(lab.player), check=False)
                    died = await watch.died()
                    lost = round(before - lowest, 3)
                    ctx.sample(
                        {"kind": kind, "fire_resistance": fr, "index": i},
                        {"damage": lost, "attack_landed": lost > NO_DAMAGE_HP if kind == "melee" else None, "died": died},
                        "invalid" if died else "ok",
                    )

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0

        def dmg(kind: str, fr: bool) -> list[float]:
            return K.nums(K.ok(runs, where=lambda s: s.params.get("kind") == kind and bool(s.params.get("fire_resistance")) is fr), "damage")

        verdicts = []
        fr_v, ctl_v = dmg("volley", True), dmg("volley", False)
        fid = "fire_resistance.blocks_blaze_fireball"
        if len(fr_v) < need:
            verdicts.append(self.inconclusive(fid, f"{len(fr_v)} volleys with the effect < {need}", n=len(fr_v)))
        elif ctl_v and (mean(ctl_v) or 0.0) <= NO_DAMAGE_HP:
            verdicts.append(self.inconclusive(fid, "control volleys did no damage: the fireballs did not land", n=len(fr_v)))
        else:
            blocked = K.unanimous([v <= NO_DAMAGE_HP for v in fr_v])
            if blocked is None:
                verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"damage with the effect varied: {fr_v}", value=None, n=len(fr_v)))
            else:
                note = "" if ctl_v else " (no control volleys)"
                verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"{len(fr_v)} volleys, mean {mean(fr_v):.2f} HP with the effect{note}", value=blocked, n=len(fr_v), agrees=blocked == facts.get(fid).value))
        fr_m, ctl_m = dmg("melee", True), dmg("melee", False)
        fid = "fire_resistance.blocks_blaze_melee"
        if len(fr_m) < need:
            verdicts.append(self.inconclusive(fid, f"{len(fr_m)} melee samples with the effect < {need}", n=len(fr_m)))
        elif all(v <= NO_DAMAGE_HP for v in fr_m) and (not ctl_m or (mean(ctl_m) or 0.0) <= NO_DAMAGE_HP):
            verdicts.append(self.inconclusive(fid, "no melee hit landed (neither with nor without the effect)", n=len(fr_m)))
        else:
            blocked = K.unanimous([v <= NO_DAMAGE_HP for v in fr_m])
            if blocked is None:
                # no conservative branch: some melee hits landed through the effect, so "not blocked" is the safe value
                verdicts.append(self.refute(facts, fid, f"melee damage with the effect varied: {fr_m}", safe_value=False, n=len(fr_m)))
            else:
                verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"{len(fr_m)} melee samples, mean {mean(fr_m):.2f} HP with the effect", value=blocked, n=len(fr_m), agrees=blocked == facts.get(fid).value))
        details = {"volley_fire_res": fr_v, "volley_control": ctl_v, "melee_fire_res": fr_m, "melee_control": ctl_m}
        passed = None if not (fr_v or fr_m) else all(v.decision is not FactDecision.INCONCLUSIVE for v in verdicts)
        return self.verdict(runs, verdicts, passed=passed, details=details)
