"""V02 shield against bed and crystal blasts (``shield.blocks_bed_explosion``, ``shield.blocks_crystal_explosion``).

Procedure (RCON + bot): unarmoured subject with raised max health so no blast is lethal.

* Beds in the Nether: the bot clicks the bed's foot from ``distance`` blocks; the blast is centred
  on the pillow. A player cannot raise a shield and click a bed at once, so shielded bed samples
  need the rsg-practice driver (its husk stand-in); with RCON the bed fact stays inconclusive
  unless another driver contributes them.
* End crystals: summoned at the subject's foot level ``distance`` blocks away with no pedestal
  (a summoned crystal needs no base, and a pedestal would shade the lower body while the
  calculator assumes full exposure in the open), detonated by an arrow dropped onto them, with
  the shield raised or not and with an obsidian wall or none.

Sample keys follow the rsg-practice ``blast_damage`` experiment: params ``source, distance,
shield, cover, subject, repeat, difficulty``; measured ``damage`` (HP lost), optional
``easy_equivalent``, ``exposure``, ``distance_actual``, ``died``. A sample during which the
subject died is invalid (immediate respawn would read as damage).

Pass criterion: every configuration's mean damage matches the explosion calculator within
1 HP (unshielded configurations; the calculator is ``rsg.calculators.explosion`` over the fact
base, evaluated at each sample's own difficulty -- Easy and Normal; other difficulties have no
calculator branch and are reported without a comparison). A shield fact is decided from at
least 5 shielded samples against the unshielded control.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any, ClassVar, Mapping, Sequence

from rsg.calculators.base import FactReader
from rsg.calculators.explosion import explosion_breakdown, explosion_power
from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, Sample, ScenarioRun, ScenarioVerdict
from ..stats import mean
from . import _common as K
from .base import FactScenario, ScenarioContext

CALC_TOLERANCE_HP = 1.0
"""Pass criterion of validation_facts.yaml: damage within 1 HP of the calculator."""

BLOCKED_HP = 0.5
"""A shielded sample at or below this damage counts as blocked (health is stored in half points)."""


def source_family(source: str) -> str:
    """Explosion source key of ``explosion.power`` for a sample's ``source`` param."""
    s = source.lower()
    if s.startswith("bed"):
        return "bed"
    if s.startswith("respawn_anchor"):
        return "respawn_anchor"
    if s.startswith("end_crystal") or s == "crystal":
        return "end_crystal"
    raise ValueError(f"unknown blast source {source!r}")


CALC_DIFFICULTIES = ("easy", "normal")
"""Difficulties the explosion calculator models."""


def sample_difficulty(s: Sample, run: ScenarioRun) -> str:
    """The difficulty a sample was measured on: its own param, the run's param, then the world's."""
    for v in (s.params.get("difficulty"), run.params.get("difficulty"), run.world.difficulty):
        if isinstance(v, str) and v:
            return v.lower()
    return "unknown"


def sample_damage(s: Sample) -> float | None:
    """Damage a player would take: the proxy's Easy equivalent when the subject was a stand-in."""
    if s.params.get("subject") == "proxy":
        v = s.measured.get("easy_equivalent")
    else:
        v = s.measured.get("damage")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V02"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 5
    default_params: ClassVar[Mapping[str, Any]] = {
        "distances": [2, 3, 4],
        "repeats": 5,
        "extra_hp": 60,
        "difficulty": "easy",
        "crystal_covers": ["none", "obsidian"],
        "crystal_shield": [False, True],
        "nether_origin": [3_000, 80, 3_000],
        "overworld_origin": [24_000, 150, 24_000],
        "settle_ticks": 4,
    }
    procedure_summary = "bot clicks Nether beds (unshielded) and blocks arrow-detonated End crystals with and without obsidian cover"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        rep = int(ctx.p("repeats"))
        settle = int(ctx.p("settle_ticks"))
        diff = str(ctx.p("difficulty")).lower()
        # Nether beds (shield not possible while clicking).
        nx, ny, nz = await K.damage_lab(ctx, origin=ctx.p("nether_origin"), dimension=Dimension.NETHER, difficulty=ctx.p("difficulty"), extra_hp=ctx.p("extra_hp"), floor="netherrack")
        for d in ctx.p("distances"):
            for r in range(rep):
                await lab.fill(nx + 1, ny, nz - 1, nx + 6, ny + 2, nz + 1, "air", dimension=Dimension.NETHER)
                foot, head = (nx + int(d) - 1, ny, nz), (nx + int(d), ny, nz)
                await lab.setblock(*foot, "red_bed[facing=east,part=foot]", dimension=Dimension.NETHER)
                await lab.setblock(*head, "red_bed[facing=east,part=head]", dimension=Dimension.NETHER)
                await lab.teleport(nx + 0.5, ny, nz + 0.5, dimension=Dimension.NETHER)
                await lab.heal()
                await K.look_at(ctx, (foot[0] + 0.5, foot[1] + 0.3, foot[2] + 0.5))
                pos = await lab.position()
                watch = await K.DeathWatch.start(lab)
                before = await lab.health()
                await lab.use(1)
                await lab.wait_ticks(settle)
                after = await lab.health()
                died = await watch.died()
                centre = (head[0] + 0.5, head[1] + 0.5, head[2] + 0.5)
                ctx.sample(
                    {"source": "bed_nether", "distance": d, "shield": False, "cover": "none", "subject": "player", "repeat": r, "difficulty": diff},
                    {"damage": round(before - after, 3), "distance_actual": round(K.distance3(pos, centre), 3), "center": list(centre), "died": died},
                    "ok" if after < before and not died else "invalid",
                )
        # End crystals in the Overworld sky arena (the blast does not depend on the dimension).
        ox, oy, oz = await K.damage_lab(ctx, origin=ctx.p("overworld_origin"), difficulty=ctx.p("difficulty"), extra_hp=ctx.p("extra_hp"))
        for d in ctx.p("distances"):
            for cover in ctx.p("crystal_covers"):
                if cover == "obsidian" and int(d) < 2:
                    continue
                for shield in ctx.p("crystal_shield"):
                    for r in range(rep):
                        await lab.fill(ox + 1, oy, oz - 2, ox + 7, oy + 3, oz + 2, "air")
                        if cover == "obsidian":
                            await lab.fill(ox + 1, oy, oz - 1, ox + 1, oy + 2, oz + 1, "obsidian")
                        centre = (ox + int(d) + 0.5, float(oy), oz + 0.5)  # foot level, no pedestal
                        await lab.summon("end_crystal", *centre, {"ShowBottom": False})
                        await lab.teleport(ox + 0.5, oy, oz + 0.5)
                        await lab.cmd(C.clear(lab.player), check=False)
                        await lab.heal()
                        await K.look_at(ctx, centre)
                        pos = await lab.position()
                        hold: asyncio.Task[Any] | None = None
                        if shield:
                            await lab.equip("weapon.offhand", "shield")
                            hold = asyncio.create_task(lab.use(40))
                            await lab.wait_ticks(10)
                        watch = await K.DeathWatch.start(lab)
                        before = await lab.health()
                        await lab.summon("arrow", centre[0], centre[1] + 2.5, centre[2], {"Motion": [0.0, -1.0, 0.0]})
                        await lab.wait_ticks(settle + 4)
                        after = await lab.health()
                        if hold is not None:
                            await hold
                        died = await watch.died()
                        destroyed = await lab.count(C.selector("@e", type="end_crystal", tag=C.HARNESS_TAG)) == 0
                        ctx.sample(
                            {"source": "end_crystal", "distance": d, "shield": bool(shield), "cover": cover, "subject": "player", "repeat": r, "difficulty": diff},
                            {"damage": round(before - after, 3), "distance_actual": round(K.distance3(pos, centre), 3), "crystal_destroyed": destroyed, "died": died},
                            "ok" if destroyed and not died else "invalid",
                        )
                        await lab.kill(C.selector("@e", type="end_crystal", tag=C.HARNESS_TAG))

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        r = FactReader(facts)
        groups: dict[tuple[str, float, bool, str, str], list[Sample]] = defaultdict(list)
        for run in runs:
            for s in run.ok_samples():
                try:
                    fam = source_family(str(s.params.get("source", "")))
                except ValueError:
                    continue
                key = (fam, float(s.params.get("distance", -1)), bool(s.params.get("shield", False)), str(s.params.get("cover", "none")), sample_difficulty(s, run))
                groups[key].append(s)
        table: list[dict[str, Any]] = []
        calc_ok = True
        for (fam, d, shield, cover, diff), ss in sorted(groups.items()):
            vals = [v for v in (sample_damage(s) for s in ss) if v is not None]
            row: dict[str, Any] = {"source": fam, "distance": d, "shield": shield, "cover": cover, "difficulty": diff, "n": len(vals), "mean_damage": mean(vals)}
            expo = [float(s.measured["exposure"]) for s in ss if isinstance(s.measured.get("exposure"), (int, float))]
            # a proxy's easy_equivalent is already scaled to Easy
            calc_diff = "easy" if all(s.params.get("subject") == "proxy" for s in ss) else diff
            if not shield and vals and (cover == "none" or expo):
                if calc_diff not in CALC_DIFFICULTIES:
                    row["calculator"] = None
                    row["note"] = f"no calculator branch for {calc_diff}"
                else:
                    # Exposure is known in the open (1.0) or when the driver measured it (the mod does).
                    dist = [float(s.measured.get("distance_actual", d)) for s in ss]
                    exposure = float(mean(expo)) if expo else 1.0
                    calc = explosion_breakdown(r, explosion_power(r, fam, None), mean(dist) or d, exposure, calc_diff)  # type: ignore[arg-type]
                    row["calculator"] = round(float(calc["damage"]), 3)
                    row["within_1hp"] = abs((mean(vals) or 0.0) - float(calc["damage"])) <= CALC_TOLERANCE_HP
                    calc_ok = calc_ok and bool(row["within_1hp"])
            table.append(row)
        details = {"table": table, "calculator_agrees": calc_ok}

        def shield_fact(fact_id: str, families: tuple[str, ...]) -> Any:
            shielded = [s for (fam, _, sh, cov, _d), ss in groups.items() if fam in families and sh and cov == "none" for s in ss]
            control = [s for (fam, _, sh, cov, _d), ss in groups.items() if fam in families and not sh and cov == "none" for s in ss]
            sv = [v for v in (sample_damage(s) for s in shielded) if v is not None]
            cv = [v for v in (sample_damage(s) for s in control) if v is not None]
            if len(sv) < (self.sample_target or 0):
                return self.inconclusive(fact_id, f"{len(sv)} shielded samples < {self.sample_target}", n=len(sv))
            if not cv or (mean(cv) or 0.0) <= BLOCKED_HP:
                return self.inconclusive(fact_id, "no unshielded control with damage to compare against", n=len(sv))
            if not calc_ok:
                return self.decide(fact_id, FactDecision.CONFLICTING, "the unshielded controls disagree with the explosion calculator by more than 1 HP; setup suspect", value=None, n=len(sv))
            flags = [bool(s.measured.get("shield_blocked")) or (sample_damage(s) or 0.0) <= BLOCKED_HP for s in shielded]
            verdict = K.unanimous(flags)
            recorded = facts.get(fact_id).value
            if verdict is None:
                return self.decide(fact_id, FactDecision.CONFLICTING, f"shield blocked {sum(flags)}/{len(flags)} blasts", value=None, n=len(sv))
            return self.decide(
                fact_id, FactDecision.VALIDATED,
                f"shielded mean {mean(sv):.2f} HP vs unshielded {mean(cv):.2f} HP over {len(sv)} blasts",
                value=verdict, n=len(sv), agrees=None if recorded is None else verdict == recorded,
            )

        verdicts = [
            shield_fact("shield.blocks_bed_explosion", ("bed", "respawn_anchor")),
            shield_fact("shield.blocks_crystal_explosion", ("end_crystal",)),
        ]
        configs_full = all(row["n"] >= (self.sample_target or 0) for row in table)
        passed = None if not table else (calc_ok and configs_full)
        return self.verdict(runs, verdicts, passed=passed, details=details)
