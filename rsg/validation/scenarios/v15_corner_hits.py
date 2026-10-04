"""V15 corner hits into a 1-by-1 cell (``bug.mc2310_corner_hits``).

Procedure (RCON): Easy, night time frozen, regeneration off. For each configuration the subject
is sealed in a roofed cell with commands and a zombie (``mob``; the YAML's mob) is held in a
roofed 1x1 **pen** at the triggering spot, so the geometry the bug needs is guaranteed instead
of hoped for:

* ``1x1`` -- one-thick walls on the four sides only; the pen is the open corner diagonally
  adjacent to the subject (MC-2310: a mob there reaches through the corner);
* ``1x1_double_wall`` and ``3x3`` -- solid rings (corners filled); the pen sits diagonally just
  outside the ring's corner;
* ``control`` -- a 1x1 cell with the wall towards the pen removed and the pen orthogonally
  adjacent: a configuration certain to take hits, run in the same world, which shows that the
  mob was alive, targeting and able to hit.

Every poll records whether a live mob stands in its pen (``mob_present_ticks``). The subject's
health is polled for ``duration_s`` of game time; every drop is a hit (the subject is healed
when low; a death counts as a hit). Sample keys follow the rsg-practice ``corner_hits``
experiment: params ``config``; measured ``hits, damage, ticks``.

Pass criterion: the configuration with zero hits identified (5 minutes per configuration). The
fact (``bug.mc2310_corner_hits``: zombies hit through 1x1 corners) is the 1x1 result: hits are
positive evidence on their own; "no hits" validates ``False`` only when the control took hits
in the same run and the mob stood in the 1x1 pen for at least ``MIN_PRESENCE`` of the watch.
Otherwise it is inconclusive, so absence of evidence never flips the safety fact.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from . import _common as K
from .base import FactScenario, ScenarioContext

CONFIGS: dict[str, tuple[int, int, bool]] = {
    "1x1": (0, 1, False),
    "1x1_double_wall": (0, 2, True),
    "3x3": (1, 1, True),
    "control": (0, 1, False),
}
"""Configuration -> (interior half-width, wall thickness, corners filled)."""

CONTROL = "control"
MIN_PRESENCE = 0.9
"""Fraction of the polls a live mob must stand in the 1x1 pen for "no hits" to count."""


def pen_position(config: str, x: int, z: int) -> tuple[int, int]:
    """Where the mob is held for ``config`` (cell centred on ``x, z``)."""
    half, wall, corners = CONFIGS[config]
    outer = half + wall
    if config == CONTROL:
        return x + 1, z  # orthogonally adjacent, the wall between removed
    if not corners:
        return x + 1, z + 1  # the open corner, diagonally adjacent to the subject
    return x + outer + 1, z + outer + 1  # diagonally outside a filled corner


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V15"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE})
    sample_target: ClassVar[int | None] = 5
    default_params: ClassVar[Mapping[str, Any]] = {
        "configs": ["1x1", "1x1_double_wall", "3x3", CONTROL], "mobs": 1, "mob": "zombie", "duration_s": 300,
        "poll_ticks": 10, "extra_hp": 60, "night_time": 18000, "origin": [29_000, 100, 29_000],
    }
    procedure_summary = "the subject is sealed in each cell type with a zombie penned at the triggering spot (and an open control); health drops over 5 minutes are hits"

    async def _build(self, ctx: ScenarioContext, config: str, x: int, y: int, z: int) -> tuple[int, int]:
        lab = ctx.lab
        half, wall, corners = CONFIGS[config]
        outer = half + wall
        await lab.fill(x - 6, y, z - 6, x + 6, y + 4, z + 6, "air")
        await lab.fill(x - outer, y, z - outer, x + outer, y + 2, z + outer, "stone")
        await lab.fill(x - half, y, z - half, x + half, y + 1, z + half, "air")
        if not corners:  # walls on the four sides only
            for cx in (x - outer, x + outer):
                for cz in (z - outer, z + outer):
                    await lab.fill(cx, y, cz, cx, y + 1, cz, "air")
        mx, mz = pen_position(config, x, z)
        interior = {(ix, iz) for ix in range(x - half, x + half + 1) for iz in range(z - half, z + half + 1)}
        for px in range(mx - 1, mx + 2):
            for pz in range(mz - 1, mz + 2):
                if (px, pz) == (mx, mz) or (px, pz) in interior:
                    continue
                await lab.fill(px, y, pz, px, y + 1, pz, "stone")
        await lab.fill(mx - 1, y + 2, mz - 1, mx + 1, y + 2, mz + 1, "stone")  # pen roof
        await lab.fill(mx, y, mz, mx, y + 1, mz, "air")
        if config == CONTROL:
            await lab.fill(x + 1, y, z, x + 1, y + 1, z, "air")
        return mx, mz

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        x, y, z = await K.damage_lab(ctx, origin=ctx.p("origin"), extra_hp=ctx.p("extra_hp"), radius=10)
        await lab.set_time(int(ctx.p("night_time")))
        mob = str(ctx.p("mob"))
        for config in ctx.p("configs"):
            mx, mz = await self._build(ctx, config, x, y, z)
            await lab.teleport(x + 0.5, y, z + 0.5)
            await lab.heal()
            for _ in range(int(ctx.p("mobs"))):
                await lab.summon(mob, mx + 0.5, y, mz + 0.5, {"PersistenceRequired": True})
            penned = C.selector("@e", type=mob, tag=C.HARNESS_TAG, x=mx, y=y, z=mz, dx=0, dy=1, dz=0)
            hits = 0
            damage = 0.0
            deaths = 0
            present = polls = 0
            watch = await K.DeathWatch.start(lab)
            last = await lab.health()
            ticks = 0
            limit = int(ctx.p("duration_s")) * 20
            while ticks < limit:
                await lab.wait_ticks(int(ctx.p("poll_ticks")))
                ticks += int(ctx.p("poll_ticks"))
                polls += 1
                if await lab.count(penned) > 0:
                    present += 1
                if await watch.died():
                    hits += 1
                    deaths += 1
                    watch = await K.DeathWatch.start(lab)
                    await lab.teleport(x + 0.5, y, z + 0.5)
                    await lab.heal()
                    last = await lab.health()
                    continue
                hp = await lab.health()
                if hp < last - 1e-6:
                    hits += 1
                    damage += last - hp
                if hp < float(ctx.p("extra_hp")) / 2:
                    await lab.heal()
                    hp = await lab.health()
                last = hp
            alive_end = await lab.count(C.selector("@e", type=mob, tag=C.HARNESS_TAG)) > 0
            await lab.kill(C.selector("@e", tag=C.HARNESS_TAG))
            ctx.sample(
                {"config": config, "mob": mob, "pen": [mx, y, mz]},
                {"hits": hits, "damage": round(damage, 3), "deaths": deaths, "ticks": ticks, "mob_present_polls": present, "polls": polls,
                 "mob_present_fraction": round(present / polls, 3) if polls else None, "mob_alive_end": alive_end},
            )

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "bug.mc2310_corner_hits"
        minutes_needed = float(self.sample_target or 0)
        table: dict[str, dict[str, float]] = {}
        per_run: dict[str, dict[str, dict[str, float]]] = {}
        for r in runs:
            for s in r.ok_samples():
                c = s.params.get("config")
                if not isinstance(c, str):
                    continue
                minutes = float(s.measured.get("ticks") or (s.params.get("duration_s") or 0) * 20) / 1200.0
                hits = float(s.measured.get("hits") or 0)
                frac = s.measured.get("mob_present_fraction")
                for agg in (table.setdefault(c, {"hits": 0.0, "minutes": 0.0, "present_minutes": 0.0}), per_run.setdefault(r.run_id, {}).setdefault(c, {"hits": 0.0, "minutes": 0.0, "present_minutes": 0.0})):
                    agg["hits"] += hits
                    agg["minutes"] += minutes
                    agg["present_minutes"] += minutes * (float(frac) if isinstance(frac, (int, float)) else 0.0)
        full = {c: r for c, r in table.items() if r["minutes"] >= minutes_needed - 1e-6}
        zero = sorted(c for c, r in full.items() if r["hits"] == 0 and c != CONTROL)
        controlled = [rid for rid, cs in per_run.items() if cs.get(CONTROL, {}).get("hits", 0) > 0 and "1x1" in cs]
        details: dict[str, Any] = {"table": table, "zero_hit_configs": zero, "runs_with_hit_control": controlled}
        if "1x1" not in full:
            v = self.inconclusive(fid, f"the 1x1 cell was not watched for {minutes_needed:g} minutes")
        elif full["1x1"]["hits"] > 0:
            row = full["1x1"]
            v = self.decide(fid, FactDecision.VALIDATED, f"1x1 cell: {row['hits']:g} hits in {row['minutes']:.1f} min; zero-hit cells {zero}", value=True, n=int(row["minutes"]), agrees=facts.get(fid).value is True)
        else:
            row = full["1x1"]
            presence = row["present_minutes"] / row["minutes"] if row["minutes"] else 0.0
            details["one_by_one_presence"] = round(presence, 3)
            if not controlled:
                v = self.inconclusive(fid, "no hits in the 1x1 cell, but no control in the same run took hits: the mob may never have attacked")
            elif presence < MIN_PRESENCE:
                v = self.inconclusive(fid, f"no hits in the 1x1 cell, but a mob stood at the corner for only {presence:.0%} of the watch (< {MIN_PRESENCE:.0%})")
            else:
                v = self.decide(fid, FactDecision.VALIDATED, f"1x1 cell: no hits in {row['minutes']:.1f} min with a mob at the corner {presence:.0%} of the time while the control was hit", value=False, n=int(row["minutes"]), agrees=facts.get(fid).value is False)
        passed = None if not full else bool(zero)
        return self.verdict(runs, [v], passed=passed, details=details)
