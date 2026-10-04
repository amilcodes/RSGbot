"""V05 dragon breath damage (``dragon.breath_damage_per_second``).

Procedure (RCON): Easy, crystals removed. The harness waits for the dragon's sitting-flaming
phase (``DragonPhase`` 5 in 1.16.1), finds the breath cloud (an ``area_effect_cloud`` near the
fountain), stands the unarmoured subject in it for ``exposure_s`` and records HP lost per
second, the cloud's radius over time and its lifetime (its ``Duration`` + ``WaitTime`` NBT, and
the age at which it was last seen while it is tracked to the end). Sample keys follow the
rsg-practice ``dragon_breath`` experiment: params ``mode, cloud, sample``; measured ``damage,
hp_per_s, exposure_ticks, radius_over_time, lifetime_ticks``. A perch during which the subject
died is invalid.

Pass criterion: rate and footprint recorded over 3 perches (a lifetime for every perch). The
fact is a safety budget, so it flips to the **worst** perch rate rounded up to half points (the
mean goes in the reason). Inconsistent rates (spread above a quarter of the mean, at least
1 HP/s) leave the fact conflicting so the 6 HP/s budget stays -- unless a perch exceeded that
budget, in which case the worst measured rate is recorded as the validated budget.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..errors import ReplyParseError
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe, mean, spread
from . import _common as K
from .base import FactScenario, ScenarioContext

SITTING_FLAMING = 5
"""``DragonPhase`` id of the sitting-flaming phase in 1.16.1 (``PhaseType`` registration order)."""


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V05"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE})
    sample_target: ClassVar[int | None] = 3
    default_params: ClassVar[Mapping[str, Any]] = {"samples": 3, "exposure_s": 6, "perch_timeout_s": 300, "extra_hp": 60, "track_limit_s": 40, "track_poll_ticks": 5}
    procedure_summary = "wait for a perch with breath, stand in the cloud, read HP per second and the cloud radius"

    async def _dragon_phase(self, ctx: ScenarioContext) -> int | None:
        end = Dimension.END
        reply = await ctx.lab.text(C.in_dimension(end, C.data_get_entity(C.selector("@e", type="ender_dragon", limit=1), "DragonPhase")))
        if "No entity was found" in reply:
            return None
        return int(C.parse_entity_number(reply))

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        end = Dimension.END
        await lab.set_difficulty("easy")
        await lab.set_gamerule("naturalRegeneration", False)
        if await lab.count(C.selector("@e", type="ender_dragon"), dimension=end) == 0:
            raise lab.abort("no live ender dragon in the End (use a fresh world)")
        await lab.cmd(C.in_dimension(end, C.kill(C.selector("@e", type="end_crystal"))), check=False)
        await lab.prepare_subject(max_health=ctx.p("extra_hp"))
        await lab.cmd(C.spreadplayers(0, 12, lab.player, dimension=end))
        cloud_sel = C.selector("@e", type="area_effect_cloud", limit=1, sort="nearest")
        for i in range(int(ctx.p("samples"))):
            waited = await lab.wait_until(lambda: self._is_flaming(ctx), timeout_ticks=int(ctx.p("perch_timeout_s")) * 20, poll_ticks=5)
            params = {"mode": "perch", "cloud": "sitting_flaming", "sample": i}
            if waited is None:
                ctx.sample(params, {"reason": "no sitting-flaming phase within the timeout"}, "error")
                continue
            try:
                cx, cy, cz = C.parse_entity_vec3(await lab.text(C.in_dimension(end, f"execute positioned 0 64 0 run {C.data_get_entity(cloud_sel, 'Pos')}")))
            except ReplyParseError:
                ctx.sample(params, {"reason": "no breath cloud appeared"}, "error")
                continue
            await lab.heal()

            async def cloud_num(path: str) -> float | None:
                try:
                    return C.parse_entity_number(await lab.text(C.in_dimension(end, f"execute positioned {C.xyz(cx, cy, cz)} run {C.data_get_entity(cloud_sel, path)}")))
                except ReplyParseError:
                    return None

            duration, wait_time = await cloud_num("Duration"), await cloud_num("WaitTime")
            await lab.teleport(cx, cy, cz, dimension=end)
            watch = await K.DeathWatch.start(lab)
            before = await lab.health()
            radius: list[dict[str, Any]] = []
            exposure = int(ctx.p("exposure_s")) * 20
            for t in range(0, exposure, 5):
                await lab.wait_ticks(5)
                if t % 20 == 0:
                    r = await cloud_num("Radius")
                    if r is None:
                        break
                    radius.append({"tick": t, "radius": r})
            lost = before - await lab.health()
            died = await watch.died()
            await lab.cmd(C.spreadplayers(0, 30, lab.player, dimension=end))
            # follow the cloud to its end: the last age seen bounds its observed lifetime
            last_age: float | None = None
            poll = int(ctx.p("track_poll_ticks"))
            for _ in range(0, int(ctx.p("track_limit_s")) * 20, poll):
                age = await cloud_num("Age")
                if age is None:
                    break
                last_age = age
                await lab.wait_ticks(poll)
            lifetime = None if duration is None else int(duration + (wait_time or 0))
            ctx.sample(
                params,
                {
                    "damage": round(lost, 3), "exposure_ticks": exposure, "hp_per_s": round(lost / (exposure / 20.0), 3),
                    "radius_over_time": radius, "lifetime_ticks": lifetime, "duration_nbt": duration, "wait_time_nbt": wait_time,
                    "last_age_seen": last_age, "died": died,
                },
                "invalid" if died else "ok",
            )
            await lab.heal()

    async def _is_flaming(self, ctx: ScenarioContext) -> bool:
        return await self._dragon_phase(ctx) == SITTING_FLAMING

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "dragon.breath_damage_per_second"
        perched = K.ok(runs, where=lambda s: s.params.get("cloud", "sitting_flaming") == "sitting_flaming")
        rates = K.nums(perched, "hp_per_s")
        radii = [float(p["radius"]) for s in perched for p in (s.measured.get("radius_over_time") or []) if isinstance(p, dict) and isinstance(p.get("radius"), (int, float))]
        life = K.nums(perched, "lifetime_ticks")
        details = {"hp_per_s": describe(rates), "radius": describe(radii), "lifetime_ticks": describe(life)}
        need = self.sample_target or 0
        if len(rates) < need:
            v = self.inconclusive(fid, f"{len(rates)} perches < {need}", n=len(rates))
        else:
            m = mean(rates) or 0.0
            worst = K.half_up(max(rates))
            tol = max(1.0, 0.25 * m)
            rec = facts.get(fid).value
            cons = facts.get(fid).conservative_value
            exceeds_budget = isinstance(cons, (int, float)) and worst > float(cons)
            if (spread(rates) or 0.0) > tol and not exceeds_budget:
                v = self.decide(fid, FactDecision.CONFLICTING, f"breath rates {rates} spread more than {tol:.2f} HP/s (worst {worst} HP/s)", value=worst, n=len(rates))
            else:
                v = self.decide(
                    fid, FactDecision.VALIDATED,
                    f"{len(rates)} perches: worst {max(rates):.2f} HP/s -> budget {worst} HP/s (mean {m:.2f}; radius {details['radius']['median']})",
                    value=worst, n=len(rates), agrees=None if rec is None else abs(worst - float(rec)) < 0.5,
                )
        lifetimes_complete = bool(perched) and len(life) == len(perched)
        details["lifetimes_complete"] = lifetimes_complete
        passed = None if not rates else (len(rates) >= need and lifetimes_complete)
        return self.verdict(runs, [v], passed=passed, details=details)
