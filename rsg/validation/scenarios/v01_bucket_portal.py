"""V01 bucket-portal placement order (facts ``portal.bucket_cast_order``, ``fluid.mixing``).

Procedure (semi-automatic, the agent casts): the ``portal_cast`` set piece
(:mod:`rsg.validation.set_pieces`) at a fresh lava pool per cast, with the frame cells polled
during each cast so every placement's result (obsidian, cobblestone, stone) is recorded. One
``kind=cast`` sample per cast (completed after retries, seconds, placements, mined failures)
and one ``kind=placement`` sample per frame-cell result, the same keys the rsg-practice
``v01_bucket_portal`` observer writes.

Pass criterion: at least 99% of casts complete within the time box after retries (the time box
is the conservative branch of ``portal.bucket_cast_order``; the rate is the set-piece target).
"""

from __future__ import annotations

from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..set_pieces import PORTAL_CAST, build_set_pieces, portal_time_box_s
from ..stats import median, quantile
from ..trials import TrialRunner, set_piece_target
from . import _common as K
from .base import FactScenario, ScenarioContext

SOLID_RESULTS = ("obsidian", "cobblestone", "stone")


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V01"
    mode = "semi_automatic"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 50
    default_params: ClassVar[Mapping[str, Any]] = {"casts": 50, "base": [20_000, 100, 20_000], "stride": 64}
    procedure_summary = "portal_cast set piece at a fresh pool per cast; frame cells polled for each placement's result"

    async def procedure(self, ctx: ScenarioContext) -> None:
        from ..set_pieces import OBSERVERS, SETUPS

        subject = ctx.require_subject(self.experiment, "portal.prepare_pool, portal.cast, portal.light")
        spec = build_set_pieces(ctx.require_facts())[PORTAL_CAST]
        engine = TrialRunner(ctx.driver, subject, SETUPS, observers=OBSERVERS, evidence=None, facts=ctx.facts)
        box = portal_time_box_s(ctx.require_facts())
        for cast in range(int(ctx.p("casts"))):
            rec = await engine.trial(spec, cast, ctx.params)
            if rec.setup_error:
                ctx.sample({"kind": "cast", "cast": cast}, {"reason": rec.setup_error}, "error")
                continue
            ticks = rec.ticks_to_pass
            seconds = None if ticks is None else ticks / 20.0
            placements = 0
            lava = water = mined = 0
            for a in rec.attempts:
                obs = a.observed
                for p in obs.get("placements", []):
                    placements += 1
                    ctx.sample({"kind": "placement", "cast": cast, "attempt": a.attempt}, {"pos": p["cell"], "result": p["result"], "seconds_into_cast": p["tick"] / 20.0})
                lava += int(obs.get("lava_placements", 0))
                water += int(obs.get("water_placements", 0))
                mined += int(obs.get("mined_failures", 0))
            ctx.sample(
                {"kind": "cast", "cast": cast},
                {
                    "completed": rec.passed,
                    "attempts": len(rec.attempts),
                    "seconds": seconds,
                    "within_time_box": rec.passed and seconds is not None and seconds <= box,
                    "placements": placements,
                    "lava_placements": lava,
                    "water_placements": water,
                    "mined_failures": mined,
                },
            )

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        box = portal_time_box_s(facts)
        target = set_piece_target()
        casts = K.ok(runs, kind="cast")
        attempted = 0
        for r in runs:  # mod runs emit a cast sample per finished cast; their attempt count is params.casts
            mine = r.ok_samples(kind="cast")
            if mine and all("completed" in s.measured for s in mine):
                attempted += len(mine)
            else:
                attempted += max(len(mine), int(r.params.get("casts", 0) or 0))
        good = 0
        for s in casts:
            completed = s.measured.get("completed", True)
            secs = s.measured.get("seconds")
            if completed and isinstance(secs, (int, float)) and secs <= box:
                good += 1
        rate = None if attempted == 0 else good / attempted
        secs = K.nums(casts, "seconds")
        recorded = facts.get("portal.bucket_cast_order").value
        details: dict[str, Any] = {"casts_attempted": attempted, "casts_within_box": good, "rate": rate, "time_box_s": box, "target": target}
        verdicts = []
        if attempted < (self.sample_target or 0):
            verdicts.append(self.inconclusive("portal.bucket_cast_order", f"{attempted} casts < {self.sample_target}", n=attempted))
        else:
            measured: dict[str, Any] = dict(recorded) if isinstance(recorded, dict) else {}
            carried = set(measured)
            lava = K.nums(casts, "lava_placements")
            water = K.nums(casts, "water_placements")
            if lava:
                measured["lava_trips"] = median(lava)
                carried.discard("lava_trips")
            if water:
                measured["water_placements"] = median(water)
                carried.discard("water_placements")
            if secs:
                measured["seconds"] = [round(quantile(secs, 0.1) or 0.0, 1), round(quantile(secs, 0.9) or 0.0, 1)]
                carried.discard("seconds")
            note = f"; carried from the recorded value: {sorted(carried)}" if carried else ""
            assert rate is not None
            if rate >= target:
                verdicts.append(self.decide("portal.bucket_cast_order", FactDecision.VALIDATED, f"{good}/{attempted} casts within {box:g} s (>= {target:.0%}){note}", value=measured, n=attempted, agrees=True))
            else:
                verdicts.append(self.decide("portal.bucket_cast_order", FactDecision.CONFLICTING, f"only {good}/{attempted} casts within {box:g} s (< {target:.0%}){note}", value=measured, n=attempted, agrees=False))
        results = [str(s.measured.get("result")) for s in K.ok(runs, kind="placement")]
        details["placement_results"] = {r: results.count(r) for r in sorted(set(results))}
        mixing = facts.get("fluid.mixing").value
        allowed = set(mixing.values()) if isinstance(mixing, dict) else set(SOLID_RESULTS)
        solid = [r for r in results if r not in ("lava", "water", "air_or_other", "nether_portal")]
        if not solid:
            verdicts.append(self.inconclusive("fluid.mixing", "no frame placement results were recorded"))
        elif all(r in allowed for r in solid) and "obsidian" in solid:
            verdicts.append(self.decide("fluid.mixing", FactDecision.VALIDATED, f"{len(solid)} placements, results {sorted(set(solid))} all predicted by the mixing rule", value=mixing, n=len(solid), agrees=True, target=None))
        else:
            # fluid.mixing has no conservative branch: an unexpected result is reported, never written
            # as conflicting (that would leave the refuted rule in force); there is no safe rule to record.
            details["fluid_mixing_refuted"] = sorted(set(solid) - allowed) or ["no obsidian placement"]
            verdicts.append(self.refute(facts, "fluid.mixing", f"unexpected placement results {sorted(set(solid) - allowed)}", n=len(solid), value=mixing))
        passed = None if rate is None or attempted < (self.sample_target or 0) else rate >= target
        if passed and "fluid_mixing_refuted" in details:
            passed = False
        return self.verdict(runs, verdicts, passed=passed, details=details)
