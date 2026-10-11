"""CommanderArbiter (docs/COMMANDER.md 6.2): issues the current program step's call.

1. ``CodedScheduler.screen`` first: forced and safety picks are code's; the program is suspended
   while they run (the planner resumes it unless something material changed).
2. Coded fallback tiers when the planner says so (provider error, invalid program, backoff,
   takeover after repeated failures, budget / usage limit for the rest of the attempt).
3. Otherwise the offered option matching the planned skill becomes the ``SkillCall`` with
   ``tick_budget`` = the step's remaining budget (capped by the skill's max) and abort conditions
   = base aborts + ``commander.interrupt`` + step guards + program ``replan_if`` guards.
4. A planned skill the gates removed is GATE_BLOCKED: NO_OPTION this cycle and a replan.

The decision carries ``tier=commander`` (or ``tier=coded_*``) and ``model_id=commander:<role>``.
Core has no ``ArbiterKind.COMMANDER`` yet (core change request 3): the slow hosted kind is used, so
the executive pauses for decisions in the pause tier, like the LLM picker.
"""

from __future__ import annotations

from typing import Any, ClassVar

from rsg.arbiter.base import BaseArbiter, CallBuilder, DecisionDraft
from rsg.arbiter.coded import CodedScheduler, CodedSchedulerConfig
from rsg.core.arbiter import ArbiterKind, ArbiterStatus
from rsg.core.availability import Availability, HealthReport
from rsg.core.directive import Directive
from rsg.core.gates import OptionSet
from rsg.core.outcome import Outcome
from rsg.core.worldview import WorldView

from .planner import CommanderPlanner, Ticket

COMMANDER_KIND: ArbiterKind = getattr(ArbiterKind, "COMMANDER", ArbiterKind.JEV_HOSTED)
LABEL = "commander"


class CommanderArbiter(BaseArbiter):
    kind = COMMANDER_KIND
    component: ClassVar[str] = "arbiter.commander"

    def __init__(self, planner: CommanderPlanner, *, coded: CodedScheduler | None = None, calls: CallBuilder | None = None, bus: Any = None, monitor: Any = None, facts: Any = None, safety_config: CodedSchedulerConfig | None = None) -> None:
        super().__init__(bus=bus, monitor=monitor, calls=calls)
        self.planner = planner
        self.guard = coded or CodedScheduler(safety_config, facts=facts, calls=self.calls)
        self.tiers: dict[str, int] = {}

    @property
    def label(self) -> str:
        return LABEL

    def availability(self) -> HealthReport:
        p = self.planner
        if p.mode == "coded_rest":
            return HealthReport(component=self.component, availability=Availability.DEGRADED, detail=f"coded for the rest of the attempt ({p.fallback or p.infra})")
        return HealthReport(component=self.component, availability=Availability.AVAILABLE, detail=f"commander {p.cfg.commander.model}; provider {p.cfg.provider}")

    def _tier(self, t: str) -> None:
        self.tiers[t] = self.tiers.get(t, 0) + 1

    async def _decide(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        sc = self.guard.screen(view, directive, options, forced=True)
        advisory = getattr(self.planner, "advisor", None) is not None
        if advisory:
            # advisory control (docs/ADVISORY_CONTROL.md): the screen's forced and safety picks are reported to the model,
            # not run; only an enabled class C interlock whose condition holds still runs (and is reported)
            self.planner.advise_options(view, options, sc)
            d = sc.draft
            if d is not None and d.status is ArbiterStatus.OK and d.call is not None:
                from .advisory import Advisory, interlock_for_skill

                il = interlock_for_skill(self.planner.cfg.advisory, d.call.skill, view)
                if il is not None:
                    st = self.planner.advisor.stats["interlocks"]  # type: ignore[union-attr]
                    st[il.name] = st.get(il.name, 0) + 1
                    self.planner.advise(Advisory("interlock", f"interlock:{il.name}", "high", f"{il.name}: {il.summary}", acted=f"ran {d.call.skill} ({d.rationale})"[:200], why="a class C last-resort interlock (flag advisory.interlocks)"))
                    self.planner.note_suspended(view)
                    self._tier("interlock")
                    return d.model_copy(update={"tier": "interlock"})
            sc = type(sc)(draft=None)
        if sc.draft is not None:
            if sc.draft.status is ArbiterStatus.OK and sc.draft.call is not None:
                self.planner.note_suspended(view)
                self._tier("screen")
            return sc.draft
        want = self.planner.want()
        if not isinstance(want, Ticket):
            if want in ("replanning", "no_program") and self.planner.mode == "commander" and ((self.planner.replan is not None and not self.planner.coded_once) or advisory):
                return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale=f"commander: {want}", tier="commander_wait")
            if getattr(self.planner, "lean", False):
                # lean pure control: code never acts in the model's place; wait for its next answer
                return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale=f"lean: no coded pick ({want}); waiting for the model", tier="lean_wait")
            # bounded to the goal the model was working on (its directive), and reported to it with its result
            # (2026-10-08 [early-fixes] FIX-3: an unbounded exit-gate kit ran 500 s and wore out the only pickaxe)
            d = self.guard.decide_covering(view, directive, options, why=str(want))
            self._tier(f"coded:{want}")
            self.planner.stats["coded_decisions"] += 1
            note = getattr(self.planner, "note_coded_issued", None)
            if note is not None and d.status is ArbiterStatus.OK and d.call is not None:
                note(d.call, str(want), d.rationale or "", view)
            if advisory and d.status is ArbiterStatus.OK and d.call is not None:
                # advisory control: the only coded picks left are class D (a provider error's one-off pick, the backoff
                # after repeated provider errors / invalid answers, the rest of an attempt the infrastructure ended);
                # they are never silent: the model hears what code ran in its place (review 2026-10-07 22:35)
                from .advisory import Advisory

                why = str(want).split(":", 1)[0]
                self.planner.advise(Advisory("infra", f"coded:{why}", "info", f"the coded scheduler ran {d.call.skill} in your place ({want})"[:300], acted=f"ran {d.call.skill}", why="class D infrastructure fallback: the model call failed or is backing off"))
            return d.model_copy(update={"tier": f"coded_fallback:{want}", "rationale": f"{d.rationale or ''}; commander: {want}"[:400]})
        skill = want.call.skill
        opt = next((o for o in options.offered if o.skill == skill), None)
        if opt is None:
            gates = [g for s, g in options.removed if s == skill]
            if gates:
                self.planner.gate_blocked(skill, gates)
                self._tier("gate_blocked")
                return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale=f"commander: {skill} removed by {','.join(gates)}; replanning", tier="commander_gate_blocked")
            self.planner.not_offered_now(skill)
            self._tier("not_offered")
            return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale=f"commander: {skill} not offered yet (directive resubmitted)", tier="commander_wait")
        base = self.calls.build(opt, view, directive, params=dict(want.call.params))
        if base is None:
            self.planner.not_offered_now(skill)
            return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale=f"commander: {skill} params unresolved", tier="commander_wait")
        call = base.model_copy(update={"tick_budget": want.budget_ticks, "abort_conditions": (*want.aborts, *base.abort_conditions)})
        self.planner.on_issued(call.call_id)
        self._tier("commander")
        return DecisionDraft(status=ArbiterStatus.OK, call=call, model_id=f"commander:{want.model}", tier="commander", rationale=want.label)

    def _on_outcome(self, outcome: Outcome, view: WorldView | None) -> None:
        self.guard.note_outcome(outcome, self.issued_params(outcome.call_id), view)
        if view is None:
            view = self.planner.view()
        note = getattr(self.planner, "note_coded_outcome", None)
        if note is not None:
            note(outcome, view)
        self.planner.on_outcome(outcome, view)

    def summary(self) -> dict[str, Any]:
        out = self.planner.summary()
        out["arbiter_tiers"] = dict(self.tiers)
        return out


__all__ = ["COMMANDER_KIND", "CommanderArbiter"]
