"""V21 chest percentages from the 1.16.1 loot tables (``loot.chest_odds_source``).

Procedure (offline, no world): the user's 1.16.1 data pack (``JarAssetSource`` over the client
jar, or an mcmeta checkout) is the only source. For every ``loot.summary.*`` fact in the fact base
the table named in its value is re-summarised with the knowledge importer's closed-form engine
(:func:`rsg.knowledge.importers.datapack.summarize_loot_table`) and compared item by item; for
the playbook's simulated odds (``loot.iron_7plus``, ``loot.ruined_portal``) the calculator's
Monte Carlo (:func:`rsg.calculators.loot.loot_scenario`) is re-run from the same tables.

One sample per fact: params ``fact_id, table``; measured ``matches, max_abs_diff, status,
has_table_path``.

Pass criterion: all chest odds in ``data/facts`` come from 1.16.1 tables (status
``calculated``) with the table path recorded, and the recomputation agrees.
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase, FactStatus

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from . import _common as K
from .base import FactScenario, ScenarioContext

SUMMARY_PREFIX = "loot.summary."
CLOSED_FORM_TOL = 1e-4
"""Closed-form summaries are stored to 6 decimals; recomputation must agree to 1e-4."""

MC_TOL = 0.03
"""Monte Carlo agreement for simulated odds (the calculators' +-3% absolute convention)."""

SCENARIO_FACTS: dict[str, dict[str, str]] = {
    "loot.iron_7plus": {
        "village_weaponsmith_plus_golem": "iron7_village_weaponsmith_plus_golem",
        "shipwreck_treasure": "iron7_shipwreck_treasure",
        "buried_treasure": "iron7_buried_treasure",
        "shipwreck_and_buried": "iron7_shipwreck_and_buried",
    },
    "loot.ruined_portal": {
        "flint_and_steel_or_fire_charge": "ruined_portal_lighter",
        "gold_armour_piece": "ruined_portal_gold_armour",
    },
}
"""Simulated playbook odds: fact key -> ``loot_scenario`` name."""


def compare_summary(recorded: Mapping[str, Any], fresh: Mapping[str, Any]) -> tuple[bool, float, list[str]]:
    """Item-by-item comparison of two ``LootSummaryValue`` dicts: (matches, max |diff|, problems)."""
    problems: list[str] = []
    worst = 0.0
    a, b = recorded.get("items", {}) or {}, fresh.get("items", {}) or {}
    for item in sorted(set(a) | set(b)):
        if item not in a or item not in b:
            problems.append(f"{item} only in the {'recorded' if item in a else 'recomputed'} summary")
            continue
        for k in ("p_any", "mean"):
            d = abs(float(a[item][k]) - float(b[item][k]))
            worst = max(worst, d)
            if d > CLOSED_FORM_TOL:
                problems.append(f"{item}.{k}: {a[item][k]} vs {b[item][k]}")
    if int(recorded.get("pools", -1)) != int(fresh.get("pools", -2)):
        problems.append(f"pools {recorded.get('pools')} vs {fresh.get('pools')}")
    return not problems, worst, problems


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V21"
    mode = "not_applicable"
    requires = frozenset({DriverCapability.GAME_DATA})
    sample_target: ClassVar[int | None] = None
    default_params: ClassVar[Mapping[str, Any]] = {"trials": 20_000, "seed": 1161}
    procedure_summary = "re-derive every loot summary fact and the simulated playbook odds from the user's 1.16.1 data pack"

    async def procedure(self, ctx: ScenarioContext) -> None:
        from rsg.calculators.loot import loot_scenario
        from rsg.knowledge.importers.datapack import summarize_loot_table

        facts = ctx.require_facts()
        data = ctx.driver.game_data()
        for f in facts.by_prefix(SUMMARY_PREFIX):
            value = f.value if isinstance(f.value, dict) else {}
            table = value.get("table")
            params = {"fact_id": f.id, "table": table}
            base = {"status": f.status.value, "has_table_path": bool(table) and str(table) in f.source_url}
            if not table:
                ctx.sample(params, {**base, "matches": False, "reason": "no table path in the fact"})
                continue
            try:
                raw = data.loot_table(str(table))
            except Exception as exc:  # missing table in the user's data pack
                ctx.sample(params, {**base, "reason": f"table not readable: {exc!r}"}, "error")
                continue
            fresh = summarize_loot_table(str(table), raw).model_dump(mode="json")
            match, worst, problems = compare_summary(value, fresh)
            ctx.sample(params, {**base, "matches": match, "max_abs_diff": worst, "problems": problems[:20]})
        for fid, keys in SCENARIO_FACTS.items():
            if fid not in facts:
                continue
            f = facts.get(fid)
            for key, scenario in keys.items():
                params = {"fact_id": fid, "key": key, "scenario": scenario}
                try:
                    res = loot_scenario(facts, scenario=scenario, trials=int(ctx.p("trials")), seed=int(ctx.p("seed")), data=data)
                except Exception as exc:
                    ctx.sample(params, {"reason": f"simulation failed: {exc!r}"}, "error")
                    continue
                p = float(res.value["probability"])
                ref = float(f.value[key]) if isinstance(f.value, dict) and key in f.value else None
                ctx.sample(params, {"status": f.status.value, "has_table_path": True, "probability": p, "recorded": ref, "matches": ref is not None and abs(p - ref) <= MC_TOL, "max_abs_diff": None if ref is None else abs(p - ref)})

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "loot.chest_odds_source"
        rows = K.ok(runs)
        errors = [s for r in runs for s in r.samples if s.outcome == "error"]
        expected = {f.id for f in facts.by_prefix(SUMMARY_PREFIX) if isinstance(f.value, dict) and str(f.value.get("table", "")).startswith("chests/")}
        compared = {str(s.params.get("fact_id")) for s in rows}
        missing = sorted(expected - compared)
        bad = [s for s in rows if not s.measured.get("matches") or s.measured.get("status") != FactStatus.CALCULATED.value or not s.measured.get("has_table_path")]
        details = {"compared": len(rows), "missing": missing, "errors": len(errors), "mismatches": [{"fact": s.params.get("fact_id"), "key": s.params.get("key"), **{k: s.measured.get(k) for k in ("status", "has_table_path", "max_abs_diff", "problems")}} for s in bad][:50]}
        if not rows or missing or errors:
            v = self.inconclusive(fid, f"{len(rows)} facts compared; missing {missing[:5]}; {len(errors)} unreadable", n=len(rows))
            passed = None
        elif bad:
            v = self.decide(fid, FactDecision.CONFLICTING, f"{len(bad)} of {len(rows)} loot facts disagree with the 1.16.1 tables or lack a calculated status / table path", value=None, n=len(rows), agrees=False)
            passed = False
        else:
            v = self.decide(fid, FactDecision.VALIDATED, f"all {len(rows)} loot facts recomputed from the 1.16.1 tables", value=facts.get(fid).value, n=len(rows), agrees=True)
            passed = True
        return self.verdict(runs, [v], passed=passed, details=details)
