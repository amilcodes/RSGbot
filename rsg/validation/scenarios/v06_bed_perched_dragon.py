"""V06 bed damage to a perched dragon and the safe stance
(``dragon.bed_damage_perched``, ``bed.damage_fully_blocked``).

Procedure (semi-automatic, the agent detonates): Easy End, crystals removed. At each perch the
harness gives a bed and obsidian and runs the agent's ``endgame.perch_bed`` skill through the
subject; it reads the dragon's and the subject's health around the attempt (server truth).

The geometry is ground truth too, never the subject's report: while the attempt runs an
observer polls the subject's position and searches a box around the perched dragon for a bed
pillow (``clone ... filtered`` counts plus bisection, :meth:`Lab.find_blocks`). The pillow is the
first one found; the stance is the subject's position when it was found. Whether an obsidian
block stands on the line from the pillow to the subject's eyes is then read from the world.
When no pillow was seen (the bed was placed and clicked between two polls) the stance is
unknown and the detonation does not count for ``bed.damage_fully_blocked``.

Sample keys follow the rsg-practice ``bed_vs_dragon`` experiment: params ``how, stance``;
measured ``dragon_hp_removed, player_hp_lost, obsidian_between``. A detonation during which
the subject died is invalid.

Pass criterion: a stance that costs the player at most ``bed.damage_fully_blocked`` (its recorded
value, 1 HP) is identified over 5 detonations, and the dragon damage is recorded. The dragon
damage is the mean over every completed detonation including the ones that missed (rounded
down to half points; the mean of the hits is in the reason), so perch planning never assumes
more damage than was seen. A covered stance that cost more than the limit is recorded as the
validated worst case (the fact has no conservative branch).
"""

from __future__ import annotations

import asyncio
import math
from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..errors import CommandFailed, ReplyParseError
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import describe, mean
from ..trials import AttemptContext
from . import _common as K
from .base import FactScenario, ScenarioContext

PERCHED_PHASES = (5, 6, 7)
"""``DragonPhase`` ids of sitting flaming / scanning / attacking (1.16.1; see the core change request for a fact)."""

PILLOW = "white_bed[part=head]"
"""The bed half the blast is centred on (the harness gives a white bed)."""


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V06"
    mode = "semi_automatic"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 5
    default_params: ClassVar[Mapping[str, Any]] = {
        "detonations": 5, "perch_timeout_s": 300, "extra_hp": 60, "line_samples": 12,
        "search_half_width": 8, "search_below": 4, "search_above": 4, "scratch_dy": 96, "poll_ticks": 1,
    }
    procedure_summary = "at each perch the agent's endgame.perch_bed detonates a bed; the pillow and stance are found from the world, dragon and player HP read"

    async def _num(self, ctx: ScenarioContext, sel: str, path: str) -> float | None:
        reply = await ctx.lab.text(C.in_dimension(Dimension.END, C.data_get_entity(sel, path)))
        if "No entity was found" in reply:
            return None
        return C.parse_entity_number(reply)

    async def _obsidian_between(self, ctx: ScenarioContext, a: list[float], b: list[float]) -> bool:
        n = int(ctx.p("line_samples"))
        seen: set[tuple[int, int, int]] = set()
        for k in range(1, n):
            t = k / n
            p = tuple(math.floor(a[i] + (b[i] - a[i]) * t) for i in range(3))
            if p in seen:
                continue
            seen.add(p)
            if await ctx.lab.block_is(p[0], p[1], p[2], "obsidian", dimension=Dimension.END):
                return True
        return False

    async def _watch(self, ctx: ScenarioContext, box: tuple[int, int, int, int, int, int], stop: asyncio.Event, out: dict[str, Any]) -> None:
        """Poll the subject's position and the box for a pillow until ``stop`` (records the first one)."""
        lab = ctx.lab
        while True:
            try:
                pos = await lab.position()
                if "pillow" not in out:
                    cells = await lab.find_blocks(box, PILLOW, scratch_dy=int(ctx.p("scratch_dy")), dimension=Dimension.END, limit=1)
                    if cells:
                        out["pillow"] = list(cells[0])
                        out["stance"] = list(pos)
                out["last_pos"] = list(pos)
            except (ReplyParseError, CommandFailed) as exc:
                out.setdefault("errors", []).append(repr(exc))
            if stop.is_set():
                return
            await lab.wait_ticks(int(ctx.p("poll_ticks")))

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        end = Dimension.END
        subject = ctx.require_subject(self.experiment, "endgame.perch_bed")
        dragon = C.selector("@e", type="ender_dragon", limit=1)
        await lab.set_difficulty("easy")
        await lab.set_gamerule("naturalRegeneration", False)
        if await lab.count(C.selector("@e", type="ender_dragon"), dimension=end) == 0:
            raise lab.abort("no live ender dragon in the End (use a fresh world)")
        await lab.cmd(C.in_dimension(end, C.kill(C.selector("@e", type="end_crystal"))), check=False)
        await lab.prepare_subject(max_health=ctx.p("extra_hp"))
        await lab.cmd(C.spreadplayers(0, 12, lab.player, dimension=end))
        hw, below, above = int(ctx.p("search_half_width")), int(ctx.p("search_below")), int(ctx.p("search_above"))
        for i in range(int(ctx.p("detonations"))):

            async def perched() -> bool:
                ph = await self._num(ctx, dragon, "DragonPhase")
                return ph is not None and int(ph) in PERCHED_PHASES

            if await lab.wait_until(perched, timeout_ticks=int(ctx.p("perch_timeout_s")) * 20, poll_ticks=5) is None:
                ctx.sample({"how": "agent", "stance": "obsidian_between"}, {"reason": "no perch within the timeout"}, "error")
                continue
            dx, dy, dz = (math.floor(v) for v in C.parse_entity_vec3(await lab.text(C.in_dimension(end, C.data_get_entity(dragon, "Pos")))))
            box = (dx - hw, dy - below, dz - hw, dx + hw, dy + above, dz + hw)
            await lab.give("white_bed", 1)
            await lab.give("obsidian", 4)
            await lab.heal()
            d_before = await self._num(ctx, dragon, "Health")
            watch = await K.DeathWatch.start(lab)
            p_before = await lab.health()
            seen: dict[str, Any] = {}
            stop = asyncio.Event()
            observer = asyncio.create_task(self._watch(ctx, box, stop, seen))
            try:
                report = await subject.attempt(AttemptContext(
                    spec_id=self.experiment, kind="set_piece", trial=i, attempt=0, skills=("endgame.perch_bed",),
                    anchors={"fountain": [0, 0]}, kit={"minecraft:white_bed": 1, "minecraft:obsidian": 4}, time_limit_ticks=600,
                ))
            finally:
                stop.set()
                await observer
            await lab.wait_ticks(5)
            d_after = await self._num(ctx, dragon, "Health")
            p_after = await lab.health()
            died = await watch.died()
            stance, pillow = seen.get("stance"), seen.get("pillow")
            covered: bool | None = None
            if stance is not None and pillow is not None:
                eye = [float(stance[0]), float(stance[1]) + ctx.fact_num("player.eye_height"), float(stance[2])]
                covered = await self._obsidian_between(ctx, [pillow[0] + 0.5, pillow[1] + 0.5, pillow[2] + 0.5], eye)
            ok = report.status in ("succeeded", "partial") and not died
            ctx.sample(
                {"how": "agent", "stance": "obsidian_between"},
                {
                    "dragon_hp_removed": None if d_before is None or d_after is None else round(d_before - d_after, 3),
                    "player_hp_lost": round(p_before - p_after, 3),
                    "obsidian_between": covered,
                    "subject_status": report.status,
                    "stance_pos": stance,
                    "pillow_pos": pillow,
                    "geometry_source": "server" if pillow is not None else "not_observed",
                    "died": died,
                },
                "ok" if ok else "invalid",
            )

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        samples = K.ok(runs)
        removed_all = K.nums(samples, "dragon_hp_removed")
        hits = [v for v in removed_all if v > 0]
        verdicts = []
        fid = "dragon.bed_damage_perched"
        if len(removed_all) < need:
            verdicts.append(self.inconclusive(fid, f"{len(removed_all)} completed detonations < {need}", n=len(removed_all)))
        else:
            m = mean(removed_all) or 0.0
            hit_note = f"; mean of the {len(hits)} that hurt it {mean(hits):.1f} HP" if hits else ""
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"{len(removed_all)} detonations: mean {m:.1f} HP removed including misses{hit_note}", value=K.half_down(m), n=len(removed_all)))
        covered = [s for s in samples if s.measured.get("obsidian_between") is True]
        lost = K.nums(covered, "player_hp_lost")
        fid = "bed.damage_fully_blocked"
        limit = float(facts.get(fid).value)
        if len(lost) < need:
            verdicts.append(self.inconclusive(fid, f"{len(lost)} detonations from a covered stance (seen from the world) < {need}", n=len(lost)))
        else:
            worst = max(lost)
            if worst <= limit + 1e-9:
                verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"covered stance: at most {worst:g} HP over {len(lost)} blasts (limit {limit:g})", value=facts.get(fid).value, n=len(lost), agrees=True))
            else:
                verdicts.append(self.refute(facts, fid, f"covered stance still cost up to {worst:g} HP (> {limit:g})", safe_value=K.half_up(worst), value=K.half_up(worst), n=len(lost)))
        details = {
            "dragon_hp_removed": describe(removed_all), "dragon_hp_removed_hits": describe(hits),
            "player_hp_lost_covered": describe(lost), "player_hp_lost_all": describe(K.nums(samples, "player_hp_lost")),
            "geometry_unobserved": sum(1 for s in samples if s.measured.get("obsidian_between") is None),
        }
        passed = None if len(lost) < need else max(lost) <= limit + 1e-9
        return self.verdict(runs, verdicts, passed=passed, details=details)
