"""V16 three guide statements against better sources (``stronghold.portal_room_distance``,
``dragon.perch_probability``, ``nether.fortress_generation_direction_independent``).

* **Fortress direction** (RCON): one fresh world per seed; ``locate fortress`` from the Nether
  origin gives the nearest fortress; its bearing falls in one of 8 sectors. Uniformity is
  tested with a chi-square goodness of fit over 100 seeds.
* **Portal-room distance**: rooms from the start to the portal room need the stronghold's piece
  graph, which only the rsg-practice experiment reads (``bfs_hops``); 50 strongholds.
* **Perch probability**: the formula ``1/(3 + c)`` is a per-path-end chance, so it can only be
  tested on ``kind=path_end`` samples (perched or not, crystals alive, player distance). Phase
  changes alone (exits to landing vs strafe) cannot test it, because the strafe odds depend on
  distance; such samples are reported but never decide the fact.

Every run also re-lints the phase cards: the rejected claims RC-G1..RC-G3 must not appear.

Pass criterion: better-source values confirmed and the lint clean. None of the three facts has a
conservative branch, so a contradiction is never written as ``conflicting`` (that would keep the
refuted value in force); it is recorded as the measured safe value instead:

* rooms: a sample minimum overstates the true "never within N rooms" bound, so samples can only
  lower the recorded bound (and the recorded "within 10 rooms" share), never raise it;
* fortress direction: non-uniform bearings validate ``False`` (direction matters);
* perch odds: when the path ends depart from ``1/(3 + c)`` but fit the family ``1/(k + c)``
  (and do not depend on the player's distance), the fitted formula is validated; otherwise the
  result is inconclusive.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any, ClassVar, Mapping, Sequence

from rsg.calculators.formula import evaluate_formula
from rsg.core.knowledge import FactBase, lint_text_against_rejected_claims, load_rejected_claims
from rsg.core.units import Dimension

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..stats import binomial_two_sided_p, chi2_uniform
from . import _common as K
from .base import FactScenario, ScenarioContext

SECTORS = 8
ALPHA = 0.05
"""Significance level of the uniformity and perch tests."""

FORTRESS_SEEDS = 100
FIGHTS = 20
GUIDE_CLAIMS = ("RC-G1", "RC-G2", "RC-G3")


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float | None:
    """Two-sided Fisher exact p-value of ``[[a, b], [c, d]]`` (None for an empty table)."""
    n = a + b + c + d
    if n == 0:
        return None
    row1, col1 = a + b, a + c
    lo, hi = max(0, row1 + col1 - n), min(row1, col1)

    def pmf(x: int) -> float:
        return math.comb(col1, x) * math.comb(n - col1, row1 - x) / math.comb(n, row1)

    observed = pmf(a)
    return min(1.0, sum(p for p in (pmf(x) for x in range(lo, hi + 1)) if p <= observed * (1 + 1e-7)))


def fit_perch_family(by_c: Mapping[int, Sequence[bool]]) -> dict[str, Any] | None:
    """Fit ``1/(k + c)`` to path-end outcomes by crystals alive; ``None`` without perches to fit.

    ``k`` is chosen by maximum likelihood over a grid (0.05 steps in [0.05, 20]); the result
    carries the formula string, ``k`` and the binomial p value of each crystal count under it.
    """
    if not by_c or not any(any(v) for v in by_c.values()):
        return None
    best_k, best_ll = None, -math.inf
    for i in range(1, 401):
        k = i * 0.05
        ll = 0.0
        for c, outcomes in by_c.items():
            p = 1.0 / (k + c)
            if not 0.0 < p < 1.0:
                ll = -math.inf
                break
            hits = sum(outcomes)
            ll += hits * math.log(p) + (len(outcomes) - hits) * math.log(1.0 - p)
        if ll > best_ll:
            best_k, best_ll = k, ll
    if best_k is None:
        return None
    k = round(best_k, 2)
    formula = f"1/({k:g} + c)"
    pv = {c: binomial_two_sided_p(sum(o), len(o), evaluate_formula(formula, c=float(c))) for c, o in sorted(by_c.items())}
    return {"formula": formula, "k": k, "p_values": pv}


def sector_of(bearing_deg: float) -> int:
    return int(((bearing_deg % 360.0) + 360.0) % 360.0 // (360.0 / SECTORS)) % SECTORS


def phase_name(v: Any) -> str:
    return str(v or "").lower().replace(" ", "").replace("_", "")


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V16"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.GROUND_TRUTH, DriverCapability.WORLD_ROTATION})
    sample_target: ClassVar[int | None] = 50
    default_params: ClassVar[Mapping[str, Any]] = {"seeds": None, "count": FORTRESS_SEEDS}
    procedure_summary = "fortress bearings from the Nether origin over fresh worlds (stronghold rooms and perch path ends come from the rsg-practice driver)"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        seeds = ctx.p("seeds") or [None] * int(ctx.p("count"))
        for seed in seeds:
            world = await ctx.driver.new_world(seed)
            loc = await lab.locate("fortress", at=(0.0, 64.0, 0.0), dimension=Dimension.NETHER)
            params = {"kind": "fortress", "world": world.seed if world.seed is not None else seed}
            if loc is None:
                ctx.sample(params, {"reason": "no fortress located"}, "invalid")
                continue
            bearing = math.degrees(math.atan2(loc.z, loc.x))
            ctx.sample(params, {"center": [loc.x, loc.z], "distance": loc.distance, "bearing_deg": round(bearing, 2), "sector": sector_of(bearing), "east_west": abs(loc.x) > abs(loc.z)})

    def _lint_cards(self) -> list[str]:
        try:
            from rsg.knowledge.cards import load_cards

            deck = load_cards(strict=False)
        except Exception as exc:  # the knowledge module or its data missing: report, do not pass
            return [f"cards unreadable: {exc!r}"]
        claims = [c for c in load_rejected_claims() if c.id in GUIDE_CLAIMS]
        hits = []
        for phase in deck.phases():
            for cid in lint_text_against_rejected_claims(deck.render(phase), claims):
                hits.append(f"{phase.value}: {cid}")
        return hits

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        verdicts = []
        details: dict[str, Any] = {}
        # -- stronghold rooms ------------------------------------------------------------------------------
        fid = "stronghold.portal_room_distance"
        rooms = [int(v) for v in K.nums(K.ok(runs, kind="stronghold"), "rooms", "bfs_hops")]
        rec = facts.get(fid).value
        if len(rooms) < (self.sample_target or 0):
            verdicts.append(self.inconclusive(fid, f"{len(rooms)} strongholds with a room count < {self.sample_target}", n=len(rooms)))
        else:
            n = len(rooms)
            sample_never = min(rooms) - 1
            sample_within10 = round(100.0 * sum(1 for r in rooms if r <= 10) / n, 2)
            rec_never = int(rec["never_within"]) if isinstance(rec, dict) and "never_within" in rec else None
            rec_within10 = float(rec["within_10_pct_min"]) if isinstance(rec, dict) and "within_10_pct_min" in rec else None
            # samples may lower a bound they contradict, never raise it
            never = sample_never if rec_never is None else min(rec_never, sample_never)
            within10 = sample_within10 if rec_within10 is None else min(rec_within10, sample_within10)
            measured = {"never_within": never, "exactly_6_pct": round(100.0 * rooms.count(6) / n, 2), "within_10_pct_min": within10}
            agrees = rec_never is not None and rec_within10 is not None and never == rec_never and within10 == rec_within10
            verdicts.append(self.decide(
                fid, FactDecision.VALIDATED,
                f"{n} strongholds: min {min(rooms)} rooms (sample bound {sample_never}), {sample_within10}% within 10 rooms; recorded bounds lowered only where contradicted",
                value=measured, n=n, agrees=agrees,
            ))
            details["rooms"] = {str(k): rooms.count(k) for k in sorted(set(rooms))}
        # -- fortress direction ----------------------------------------------------------------------------
        fid = "nether.fortress_generation_direction_independent"
        forts = K.ok(runs, kind="fortress")
        sectors = [int(s.measured["sector"]) if isinstance(s.measured.get("sector"), int) else sector_of(float(s.measured["bearing_deg"])) for s in forts if isinstance(s.measured.get("bearing_deg"), (int, float)) or isinstance(s.measured.get("sector"), int)]
        counts = [sectors.count(i) for i in range(SECTORS)]
        chi = chi2_uniform(counts)
        details["fortress_sectors"] = counts
        if len(sectors) < FORTRESS_SEEDS or chi is None:
            verdicts.append(self.inconclusive(fid, f"{len(sectors)} fortress bearings < {FORTRESS_SEEDS}", n=len(sectors)))
        elif chi.p_value >= ALPHA:
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"8-sector chi-square {chi.statistic:.2f}, p = {chi.p_value:.3f} over {chi.n} fortresses", value=True, n=chi.n, agrees=True, target=FORTRESS_SEEDS))
        else:
            verdicts.append(self.refute(facts, fid, f"bearings not uniform: chi-square {chi.statistic:.2f}, p = {chi.p_value:.4f}", safe_value=False, value=False, n=chi.n, target=FORTRESS_SEEDS))
        # -- perch probability -------------------------------------------------------------------------------
        fid = "dragon.perch_probability"
        formula = str(facts.get(fid).value)
        ends = K.ok(runs, kind="path_end")
        exits = K.ok(runs, kind="dragon_phase")
        details["phase_exits"] = {"to_landing": sum(1 for s in exits if "landing" in phase_name(s.measured.get("to"))), "to_strafe": sum(1 for s in exits if "strafe" in phase_name(s.measured.get("to")))}
        fights = {(s.params.get("fight"), r.run_id) for r in runs for s in r.ok_samples(kind="path_end")}
        by_c: dict[int, list[bool]] = defaultdict(list)
        for s in ends:
            c, p = s.measured.get("crystals_alive"), s.measured.get("perched")
            if isinstance(c, int) and isinstance(p, bool):
                by_c[c].append(p)
        if len(fights) < FIGHTS or not by_c:
            verdicts.append(self.inconclusive(fid, f"{len(fights)} fights with path-end samples (need {FIGHTS}); phase exits alone cannot test 1/(3 + c)", n=sum(len(v) for v in by_c.values())))
        else:
            pvals = {}
            for c, outcomes in sorted(by_c.items()):
                pvals[c] = binomial_two_sided_p(sum(outcomes), len(outcomes), evaluate_formula(formula, c=float(c)))
            near = [s for s in ends if isinstance(s.measured.get("player_distance"), (int, float))]
            dist_p = None
            if near:
                med = sorted(float(s.measured["player_distance"]) for s in near)[len(near) // 2]
                a = sum(1 for s in near if float(s.measured["player_distance"]) < med and s.measured.get("perched") is True)
                b = sum(1 for s in near if float(s.measured["player_distance"]) < med and s.measured.get("perched") is False)
                c2 = sum(1 for s in near if float(s.measured["player_distance"]) >= med and s.measured.get("perched") is True)
                d2 = sum(1 for s in near if float(s.measured["player_distance"]) >= med and s.measured.get("perched") is False)
                dist_p = fisher_exact_two_sided(a, b, c2, d2)
            details["perch_p_by_crystals"] = pvals
            details["perch_distance_p"] = dist_p
            ps = [p for p in [*pvals.values(), dist_p] if p is not None]
            n = sum(len(v) for v in by_c.values())
            if all(p >= ALPHA for p in ps):
                verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"{n} path ends consistent with {formula} and independent of distance", value=formula, n=n, agrees=True, target=FIGHTS))
            else:
                fitted = fit_perch_family(by_c)
                details["perch_fit"] = fitted
                safe = None
                if fitted is not None and (dist_p is None or dist_p >= ALPHA) and all(p >= ALPHA for p in fitted["p_values"].values()):
                    safe = fitted["formula"]
                verdicts.append(self.refute(facts, fid, f"path ends depart from {formula} (p values {pvals}, distance {dist_p})", safe_value=safe, value=formula, n=n, target=FIGHTS))
        lint = self._lint_cards()
        details["card_lint_hits"] = lint
        decided = [v for v in verdicts if v.decision is not FactDecision.INCONCLUSIVE]
        passed = None if not decided else (not lint and all(v.agrees_with_recorded for v in decided))
        return self.verdict(runs, verdicts, passed=passed, details=details)
