"""V13 golem pillar height (``golem.safe_pillar_height``, ``golem.cannot_attack_above``).

Procedure (RCON + bot): Easy, subject with raised max health. For each pillar height a stone
column of that height is built, the subject stands on top, and an iron golem is summoned two
blocks out. The bot hits the golem whenever it is in reach (so the golem is angry, as in a
real fight) for ``duration_s``; health drops count the golem's hits and the golem's own health
counts the hits that landed. Sample keys follow the rsg-practice ``golem_pillar`` experiment:
params ``height, fight``; measured ``hits_taken, damage_taken, player_hits_landed, knocked_off``.

When the highest listed height was still hit, the procedure keeps adding one block (up to
``max_height``) so the hit heights are bounded from above by an unhit height. A fight during
which the subject died counts as hit (its damage reading is dropped).

Pass criterion: the height with zero hits taken and hits landing, over 5 fights per height.
``golem.cannot_attack_above`` (feet height above the golem's feet at which it cannot hit) is
confirmed when no tested height above it was hit. It has no conservative branch, so when a
height above it was hit the measured worst case is recorded instead: the lowest fully tested
unhit height above every hit height (or nothing, if no tested height bounds the hits -- then
only ``golem.safe_pillar_height`` turns conflicting and the golem option is dropped).
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from . import _common as K
from .base import FactScenario, ScenarioContext


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V13"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 5
    default_params: ClassVar[Mapping[str, Any]] = {"heights": [3, 4], "max_height": 7, "fights_per_height": 5, "duration_s": 30, "attack_every_ticks": 12, "extra_hp": 60, "origin": [27_000, 120, 27_000]}
    procedure_summary = "subject on a stone pillar of each height, an iron golem 2 blocks out, the bot swinging whenever in reach"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        x, y, z = await K.damage_lab(ctx, origin=ctx.p("origin"), extra_hp=ctx.p("extra_hp"), radius=10)
        golem = C.selector("@e", type="iron_golem", tag=C.HARNESS_TAG, limit=1)
        heights = [int(h) for h in ctx.p("heights")]
        tested: list[int] = []
        while heights:
            h = heights.pop(0)
            tested.append(h)
            hit_here = False
            for fight in range(int(ctx.p("fights_per_height"))):
                await lab.fill(x - 3, y, z - 3, x + 3, y + int(h) + 4, z + 3, "air")
                await lab.fill(x, y, z, x, y + int(h) - 1, z, "stone")
                top = (x + 0.5, y + int(h), z + 0.5)
                await lab.teleport(*top)
                await lab.heal()
                watch = await K.DeathWatch.start(lab)
                await lab.summon("iron_golem", x + 2.5, y, z + 0.5, {"PersistenceRequired": True})
                hits = landed = 0
                damage = 0.0
                knocked = False
                last = await lab.health()
                g_hp = C.parse_entity_number(await lab.text(C.data_get_entity(golem, "Health")))
                for t in range(0, int(ctx.p("duration_s")) * 20, int(ctx.p("attack_every_ticks"))):
                    await K.look_at(ctx, (x + 2.5, y + 1.5, z + 0.5))
                    await lab.attack(1)
                    await lab.wait_ticks(int(ctx.p("attack_every_ticks")))
                    hp = await lab.health()
                    if hp < last - 1e-6:
                        hits += 1
                        damage += last - hp
                    last = hp
                    g_now = C.parse_entity_number(await lab.text(C.data_get_entity(golem, "Health")))
                    if g_now < g_hp - 1e-6:
                        landed += 1
                    g_hp = g_now
                    if (await lab.position())[1] < top[1] - 0.5:
                        knocked = True
                        break
                await lab.kill(golem)
                died = await watch.died()
                if died:  # a death is at least one hit (its damage reading is meaningless)
                    hits = max(hits, 1)
                hit_here = hit_here or hits > 0
                ctx.sample(
                    {"height": int(h), "fight": fight},
                    {"hits_taken": hits, "damage_taken": None if died else round(damage, 3), "player_hits_landed": landed, "knocked_off": knocked, "died": died},
                )
            if not heights and hit_here and h + 1 <= int(ctx.p("max_height")) and h + 1 not in tested:
                heights.append(h + 1)  # bound the hit heights from above

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        table: dict[int, dict[str, Any]] = {}
        for s in K.ok(runs):
            h = s.params.get("height")
            if not isinstance(h, (int, float)):
                continue
            row = table.setdefault(int(h), {"fights": 0, "hits_taken": 0.0, "landed": 0.0, "reach_ticks": 0.0})
            row["fights"] += 1
            row["hits_taken"] += float(s.measured.get("hits_taken") or 0)
            row["landed"] += float(s.measured.get("player_hits_landed") or 0)
            row["reach_ticks"] += float(s.measured.get("golem_in_player_reach_ticks") or 0)
        full = {h: r for h, r in table.items() if r["fights"] >= need}
        safe = next((h for h in sorted(full) if full[h]["hits_taken"] == 0 and (full[h]["landed"] > 0 or full[h]["reach_ticks"] > 0)), None)
        hit_heights = sorted(h for h, r in full.items() if r["hits_taken"] > 0)
        verdicts = []
        fid = "golem.safe_pillar_height"
        if not full:
            verdicts.append(self.inconclusive(fid, f"no height with {need} fights"))
        elif safe is None:
            verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"no tested height ({sorted(full)}) was both unhit and in reach: drop the golem option", value=None, n=sum(r["fights"] for r in full.values())))
        else:
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"height {safe}: 0 hits taken over {full[safe]['fights']} fights, {full[safe]['landed']:g} hits landed", value=safe, n=full[safe]["fights"], agrees=safe == facts.get(fid).value))
        fid = "golem.cannot_attack_above"
        limit = float(facts.get(fid).value)
        above = [h for h in full if h > limit]
        if not above:
            verdicts.append(self.inconclusive(fid, f"no height above {limit:g} tested {need} times"))
        elif any(h in hit_heights for h in above):
            top_hit = max(hit_heights)
            bound = next((h for h in sorted(full) if h > top_hit and full[h]["hits_taken"] == 0), None)
            verdicts.append(self.refute(
                facts, fid,
                f"hit on pillars {[h for h in above if h in hit_heights]} above {limit:g}" + (f"; unhit from {bound}" if bound is not None else "; no tested height bounds the hits"),
                safe_value=bound, n=sum(full[h]["fights"] for h in above),
            ))
        else:
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"no hits on pillars {sorted(above)} (all above {limit:g})", value=facts.get(fid).value, n=sum(full[h]["fights"] for h in above), agrees=True))
        passed = None if not full else safe is not None
        return self.verdict(runs, verdicts, passed=passed, details={"table": table, "hit_heights": hit_heights})
