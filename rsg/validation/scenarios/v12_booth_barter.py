"""V12 booth bartering (``booth.barter_throughput``).

Procedure (semi-automatic, the agent barters): the ``booth_barter`` set piece in ``sessions``
practice bastion arenas (piglins around a booth site, ``piglin.baby_fraction`` of them babies),
each with ``ingots`` gold ingots; the agent's ``nether.booth_barter`` skill builds the booth and
throws gold. Everything is read from the server, never from the subject's report: pearls
gained and ingots spent, barters (an adult starting to hold gold), the adults served (tagged
when they took gold; the arena's adult count is an upper bound) and the loss (ingots spent
minus barters; gold left on the ground is reported). One ``kind=session`` sample per arena. The
rsg-practice ``barter_observer`` instead writes one sample per barter (params ``barter``;
measured ``pearls, seconds_since_first_throw``); both shapes are accepted.

Pass criterion: throughput and loss recorded over 100 ingots in 3 bastions, and the booth skill
passing >= 99% after retries. The measured value has the fact's shape: ``piglins`` served
[min, max] and ``minutes_per_100_ingots`` keyed by piglin count, so the pearl budget uses the
observed rate. The 99% half comes from a ``booth_barter`` set-piece score (a run whose summary
carries ``set_piece_meets_target``, e.g. from ``SetPieceRunner``); without one ``passed`` is None.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase

from ..driver import DriverCapability
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from ..set_pieces import BOOTH_BARTER, build_set_pieces
from ..stats import median
from ..trials import TrialRunner
from . import _common as K
from .base import FactScenario, ScenarioContext

MIN_SESSIONS = 3
"""Bastions required by the sample size ("100 ingots, 3 bastions")."""


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V12"
    mode = "semi_automatic"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS})
    sample_target: ClassVar[int | None] = 100
    default_params: ClassVar[Mapping[str, Any]] = {"sessions": 3, "piglins": 3, "ingots": 100, "baby_fraction": None}
    procedure_summary = "booth_barter set piece in 3 arenas; pearls gained and ingots spent are polled"

    async def procedure(self, ctx: ScenarioContext) -> None:
        from ..set_pieces import OBSERVERS, SETUPS

        subject = ctx.require_subject(self.experiment, "nether.booth_barter")
        facts = ctx.require_facts()
        spec = build_set_pieces(facts)[BOOTH_BARTER].model_copy(update={"max_retries": 0, "kit": {"minecraft:gold_ingot": int(ctx.p("ingots")), "minecraft:cobblestone": 64, "minecraft:iron_pickaxe": 1}})
        engine = TrialRunner(ctx.driver, subject, SETUPS, observers=OBSERVERS, facts=facts)
        frac = ctx.params.get("baby_fraction")
        if frac is None:
            frac = facts.num("piglin.baby_fraction") if "piglin.baby_fraction" in facts else 0.0
        params = {**ctx.params, "baby_fraction": float(frac)}
        for i in range(int(ctx.p("sessions"))):
            rec = await engine.trial(spec, i, params)
            if rec.setup_error or not rec.attempts:
                ctx.sample({"kind": "session", "session": i}, {"reason": rec.setup_error or "no attempt"}, "error")
                continue
            obs = rec.attempts[0].observed
            if "observer_error" in obs:
                ctx.sample({"kind": "session", "session": i}, {"reason": obs["observer_error"]}, "error")
                continue
            series = obs.get("series", [])
            last = series[-1] if series else {}
            ctx.sample(
                {"kind": "session", "session": i, "piglins": int(ctx.p("piglins")), "adult_piglins": obs.get("adult_piglins"), "baby_piglins": obs.get("baby_piglins")},
                {
                    "ingots_spent": last.get("ingots_spent"),
                    "pearls": last.get("pearls"),
                    "seconds": None if "tick" not in last else last["tick"] / 20.0,
                    "barters": obs.get("barters"),
                    "piglins_served": obs.get("piglins_served"),
                    "items_lost": obs.get("items_lost"),
                    "gold_on_ground": obs.get("gold_on_ground"),
                    "subject_status": rec.attempts[0].subject_status,
                },
            )

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        fid = "booth.barter_throughput"
        sessions: list[dict[str, Any]] = []
        for r in runs:
            for s in r.ok_samples(kind="session"):
                if isinstance(s.measured.get("ingots_spent"), (int, float)) and isinstance(s.measured.get("seconds"), (int, float)):
                    served = s.measured.get("piglins_served")
                    if not isinstance(served, (int, float)) or isinstance(served, bool) or served <= 0:
                        served = None  # never the subject's account; an unserved session has no piglin count
                    sessions.append({"ingots": float(s.measured["ingots_spent"]), "seconds": float(s.measured["seconds"]), "pearls": s.measured.get("pearls"), "piglins": served, "items_lost": s.measured.get("items_lost"), "barters": s.measured.get("barters")})
            barters = [s for s in r.ok_samples() if "barter" in s.params]
            if barters:  # the mod's per-barter samples: one ingot each
                secs = K.nums(barters, "seconds_since_first_throw")
                sessions.append({"ingots": float(len(barters)), "seconds": max(secs) if secs else None, "pearls": sum(int(s.measured.get("pearls") or 0) for s in barters), "piglins": r.params.get("piglins"), "items_lost": r.summary.get("items_lost")})
        usable = [x for x in sessions if x["seconds"] is not None and x["ingots"] > 0]
        ingots = sum(x["ingots"] for x in usable)
        need = self.sample_target or 0
        details: dict[str, Any] = {"sessions": usable, "ingots": ingots}
        if len(usable) < MIN_SESSIONS or ingots < need:
            v = self.inconclusive(fid, f"{len(usable)} sessions (need {MIN_SESSIONS}) with {ingots:g} ingots (need {need})", n=int(ingots))
            return self.verdict(runs, [v], passed=None, details=details)
        by_piglins: dict[int, list[dict[str, Any]]] = defaultdict(list)
        for x in usable:
            if x["piglins"] is not None:
                by_piglins[int(x["piglins"])].append(x)
        minutes = {str(k): round(sum(y["seconds"] for y in g) / 60.0 / sum(y["ingots"] for y in g) * 100.0, 2) for k, g in sorted(by_piglins.items())}
        served = sorted(by_piglins) or [None]
        value = {"piglins": [served[0], served[-1]], "minutes_per_100_ingots": minutes}
        if not minutes:
            v = self.inconclusive(fid, "no session with a server-measured count of piglins served", n=int(ingots))
            return self.verdict(runs, [v], passed=None, details=details)
        pearls = [x["pearls"] for x in usable if isinstance(x["pearls"], (int, float))]
        lost = [x["items_lost"] for x in usable if isinstance(x["items_lost"], (int, float))]
        details.update({
            "pearls_per_100_ingots": None if not pearls else round(sum(pearls) / ingots * 100.0, 2),
            "median_session_minutes": median([x["seconds"] / 60.0 for x in usable]),
            "ingots_lost_per_100": None if not lost else round(sum(lost) / ingots * 100.0, 2),
        })
        v = self.decide(fid, FactDecision.VALIDATED, f"{ingots:g} ingots over {len(usable)} booths: {minutes} minutes per 100 ingots", value=value, n=int(ingots))
        scores = [r.summary["set_piece_meets_target"] for r in runs if isinstance(r.summary.get("set_piece_meets_target"), bool)]
        details["set_piece_scores"] = scores
        passed = None if not scores else all(scores)
        return self.verdict(runs, [v], passed=passed, details=details)
