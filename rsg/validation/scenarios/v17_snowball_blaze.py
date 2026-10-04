"""V17 snowball-killed blazes drop rods (``blaze.snowball_kill_drops_rod``).

Procedure (RCON + bot): Easy, mob loot on. A stationary blaze (``NoAI``) is summoned four blocks
from the subject; the bot throws snowballs at it until it dies (the kill is credited to the
player, as in a real fight). Rod item entities near the death spot are counted, then removed.
Sample keys follow the rsg-practice ``snowball_blaze`` experiment: params ``kill, owner``;
measured ``rods, snowballs``.

Pass criterion: a drop rate consistent with 0.5 (the recorded ``blaze.rod_drop_chance``) or 0,
over 20 kills. Zero rods in 20 kills validates "no rods"; a rate the exact binomial test cannot
reject at 1% validates "rods drop"; anything else is conflicting.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import binomial_two_sided_p
from . import _common as K
from .base import FactScenario, ScenarioContext

ALPHA = 0.01


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V17"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 20
    default_params: ClassVar[Mapping[str, Any]] = {"kills": 20, "max_throws": 16, "throw_gap_ticks": 6, "origin": [5_000, 80, 5_000]}
    procedure_summary = "the bot snowballs a stationary blaze to death; rods near the death spot are counted"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        nether = Dimension.NETHER
        x, y, z = await K.damage_lab(ctx, origin=ctx.p("origin"), dimension=nether, floor="netherrack", radius=8)
        await lab.set_gamerule("doMobLoot", True)
        blaze = C.selector("@e", type="blaze", tag=C.HARNESS_TAG)
        rods = C.selector("@e", type="item", nbt={"Item": {"id": "minecraft:blaze_rod"}})
        for k in range(int(ctx.p("kills"))):
            await lab.kill(rods)
            await lab.teleport(x + 0.5, y, z + 0.5, dimension=nether)
            await lab.summon("blaze", x + 4.5, y, z + 0.5, {"NoAI": True, "PersistenceRequired": True}, dimension=nether)
            await lab.cmd(C.replaceitem(lab.player, "weapon.mainhand", "snowball", 16))
            await K.look_at(ctx, (x + 4.5, y + 0.9, z + 0.5))
            thrown = 0
            while await lab.count(blaze) > 0 and thrown < int(ctx.p("max_throws")):
                await lab.use(1)
                thrown += 1
                await lab.wait_ticks(int(ctx.p("throw_gap_ticks")))
            if await lab.count(blaze) > 0:
                await lab.kill(blaze)
                ctx.sample({"kill": k, "owner": "player"}, {"reason": "blaze survived the snowballs", "snowballs": thrown}, "error")
                continue
            await lab.wait_ticks(25)  # death animation, then the drops
            n = await lab.count(rods)
            ctx.sample({"kill": k, "owner": "player"}, {"rods": n, "snowballs": thrown})
            await lab.kill(rods)

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "blaze.snowball_kill_drops_rod"
        kills = [s for s in K.ok(runs) if s.params.get("owner", "player") == "player" and isinstance(s.measured.get("rods"), (int, float))]
        n = len(kills)
        with_rod = sum(1 for s in kills if s.measured["rods"] > 0)
        p_rod = facts.num("blaze.rod_drop_chance")
        details: dict[str, Any] = {"kills": n, "kills_with_rod": with_rod, "rods": sum(int(s.measured["rods"]) for s in kills), "recorded_rod_chance": p_rod}
        need = self.sample_target or 0
        if n < need:
            v = self.inconclusive(fid, f"{n} kills < {need}", n=n)
        elif with_rod == 0:
            v = self.decide(fid, FactDecision.VALIDATED, f"no rods in {n} snowball kills", value=False, n=n)
        else:
            p = binomial_two_sided_p(with_rod, n, p_rod)
            details["binomial_p"] = p
            if p is not None and p >= ALPHA:
                v = self.decide(fid, FactDecision.VALIDATED, f"rods in {with_rod}/{n} kills, consistent with {p_rod:g} (p = {p:.3f})", value=True, n=n)
            else:
                v = self.decide(fid, FactDecision.CONFLICTING, f"rods in {with_rod}/{n} kills, inconsistent with {p_rod:g} (p = {p})", value=None, n=n)
        return self.verdict(runs, [v], passed=None if n < need else v.decision is not FactDecision.INCONCLUSIVE, details=details)
