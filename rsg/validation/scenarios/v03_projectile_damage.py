"""V03 projectile damage on Easy and Normal (``blaze.fireball_damage_easy``,
``drowned.trident_damage_normal``, ``damage.projectiles_scaled_by_easy``).

Procedure (RCON): unarmoured subject with raised max health and natural regeneration off, on a
sky platform. For each difficulty and projectile a hostile shooter (blaze, drowned holding a
trident, skeleton, ghast) is summoned at ``range`` blocks; the first health drop is the hit.
The shooter and stray projectiles are removed and the subject healed between samples; a
burning subject (a blaze fireball sets it on fire) is put out first (:meth:`Lab.heal`), so the
next sample's first drop is the projectile and not a burn tick. A sample during which the
subject died is invalid.

Sample keys follow the rsg-practice ``projectile_damage`` experiment: params ``projectile,
difficulty, repeat, range``; measured ``damage``, ``first_hit_damage``, ``ticks_to_hit``.

Pass criterion: at least 5 hits per projectile per difficulty; the facts flip to the measured
numbers. Scaling is decided on the blaze fireball and the trident only (skeleton arrows roll
their damage, a ghast's blast is an explosion): "scaled" only if every one of them is lower on
Easy, otherwise the Normal values stay the budget.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from .. import commands as C
from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import mean, median
from . import _common as K
from .base import FactScenario, ScenarioContext

BLAZE = "blaze_small_fireball"
TRIDENT = "drowned_trident"
ARROW = "skeleton_arrow"
GHAST = "ghast_fireball"

SHOOTERS: dict[str, tuple[str, dict[str, Any]]] = {
    BLAZE: ("blaze", {}),
    TRIDENT: ("drowned", {"HandItems": [{"id": "minecraft:trident", "Count": 1}, {}]}),
    ARROW: ("skeleton", {"HandItems": [{"id": "minecraft:bow", "Count": 1}, {}]}),
    GHAST: ("ghast", {}),
}
PROJECTILE_ENTITIES = ("small_fireball", "trident", "arrow", "fireball")

SCALING_PROBES = (BLAZE, TRIDENT)
"""Deterministic direct-hit projectiles that decide ``damage.projectiles_scaled_by_easy``."""

CONSISTENT_HP = 0.5
"""Hits of one deterministic projectile must agree within half a health point."""


def hit(s: Any) -> float | None:
    v = s.measured.get("first_hit_damage", s.measured.get("damage"))
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V03"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE})
    sample_target: ClassVar[int | None] = 5
    default_params: ClassVar[Mapping[str, Any]] = {
        "projectiles": [BLAZE, TRIDENT, ARROW, GHAST],
        "difficulties": ["easy", "normal"],
        "repeats": 5,
        "range": 8,
        "ghast_range": 14,
        "extra_hp": 60,
        "max_attempts": 6,
        "timeout_ticks": 200,
        "origin": [25_000, 150, 25_000],
    }
    procedure_summary = "a summoned shooter fires at the unarmoured subject; the first health drop is the hit"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        x, y, z = await K.damage_lab(ctx, origin=ctx.p("origin"), extra_hp=ctx.p("extra_hp"), radius=18)
        for diff in ctx.p("difficulties"):
            await lab.set_difficulty(diff)
            for proj in ctx.p("projectiles"):
                entity, nbt = SHOOTERS[proj]
                rng = float(ctx.p("ghast_range") if proj == GHAST else ctx.p("range"))
                for rep in range(int(ctx.p("repeats"))):
                    params = {"projectile": proj, "difficulty": diff, "repeat": rep, "range": rng}
                    measured: dict[str, Any] = {"damage": None}
                    attempts = 0
                    while attempts < int(ctx.p("max_attempts")):
                        attempts += 1
                        await lab.teleport(x + 0.5, y, z + 0.5, -90.0, 0.0)
                        await lab.heal()
                        await lab.summon(entity, x + 0.5 + rng, y + (4 if proj == GHAST else 0), z + 0.5, {**nbt, "PersistenceRequired": True})
                        measured = await K.measure_damage(ctx, timeout_ticks=int(ctx.p("timeout_ticks")))
                        await lab.kill(C.selector("@e", tag=C.HARNESS_TAG))
                        for pe in PROJECTILE_ENTITIES:
                            await lab.kill(C.selector("@e", type=pe))
                        if measured["damage"] is not None or measured.get("died"):
                            break
                    measured["attempts"] = attempts
                    ctx.sample(params, measured, K.damage_outcome(measured))
                    await lab.wait_ticks(10)

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        table: dict[str, dict[str, list[float]]] = {}
        for s in K.ok(runs):
            v = hit(s)
            if v is None:
                continue
            table.setdefault(str(s.params.get("projectile")), {}).setdefault(str(s.params.get("difficulty")), []).append(v)

        def value_fact(fact_id: str, proj: str, diff: str) -> Any:
            vals = table.get(proj, {}).get(diff, [])
            if len(vals) < need:
                return self.inconclusive(fact_id, f"{len(vals)} {proj} hits on {diff} < {need}", n=len(vals))
            med = K.half(median(vals) or 0.0)
            rec = facts.get(fact_id).value
            if not K.consistent(vals, CONSISTENT_HP):
                return self.decide(fact_id, FactDecision.CONFLICTING, f"{proj} hits on {diff} spread over {min(vals)}-{max(vals)} HP", value=med, n=len(vals))
            return self.decide(fact_id, FactDecision.VALIDATED, f"{len(vals)} {proj} hits on {diff}: median {med} HP", value=med, n=len(vals), agrees=None if rec is None else abs(med - float(rec)) < 1e-9)

        verdicts = [value_fact("blaze.fireball_damage_easy", BLAZE, "easy"), value_fact("drowned.trident_damage_normal", TRIDENT, "normal")]
        scaled: dict[str, bool] = {}
        for proj in SCALING_PROBES:
            e, n = table.get(proj, {}).get("easy", []), table.get(proj, {}).get("normal", [])
            if len(e) >= need and len(n) >= need:
                scaled[proj] = (mean(e) or 0.0) < (mean(n) or 0.0) - CONSISTENT_HP
        fid = "damage.projectiles_scaled_by_easy"
        if len(scaled) < len(SCALING_PROBES):
            verdicts.append(self.inconclusive(fid, f"easy and normal hits ({need} each) missing for {sorted(set(SCALING_PROBES) - set(scaled))}"))
        else:
            value = all(scaled.values())
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"lower on Easy: {scaled}", value=value, n=sum(len(table[p]['easy']) + len(table[p]['normal']) for p in SCALING_PROBES)))
        summary = {p: {d: {"n": len(v), "median": median(v), "min": min(v), "max": max(v)} for d, v in ds.items() if v} for p, ds in table.items()}
        passed = all(v.decision is not FactDecision.INCONCLUSIVE for v in verdicts) if table else None
        return self.verdict(runs, verdicts, passed=passed, details={"hits": summary, "scaled": scaled})
