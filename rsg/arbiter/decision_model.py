"""Shared logic for Jev-style decision-model arbiters (hosted Jev, self-hosted OpenJev).

A decision model is a fast, typed chooser: it reads a text state and answers one
``choice`` question over the offered options. Per the research it has been shown only as
a mid-level selector over gated scripted skills, its value over a coded scheduler is
unproven (hence the ablation), and it is never placed at the motor base (RC-S11).

What this class adds around the model call:

* **Coded safety first.** Before the model is consulted the coded scheduler's screen
  runs (:meth:`rsg.arbiter.coded.CodedScheduler.screen`), as the research harness does
  (rmalde/minecraft-agent filters options before Jev decides): forced options and
  safety-rule picks (fire, creeper, low health, hunger) are taken by code with no model
  call; fights are removed below the retreat threshold; options on failure cool-down and
  idle options are removed while others remain. Only the remaining pool is put to the
  model, and a combat pick is swapped for ``survival.eat`` below the pre-fight hunger
  minimum. ``DecisionModelConfig.coded_safety_first=False`` switches this off for
  ablations (then only forced options are honoured).
* **Never at the motor base.** Options in the ``motor`` / ``reflex`` namespaces are never
  put to the model. If nothing else is offered the decision is UNAVAILABLE
  (``motor_base_refused``) and the executive falls back to the coded scheduler.
* **Forced options are not up for a vote.** A supervisor-forced option (generator score
  at or above the forced floor) is taken without a model call.
* **One option needs no model.** A single eligible option is taken without a call.
* **Strict answers.** The answer must be one of the request's keys (``a0..aN``);
  anything else is INVALID (counted, logged, no call issued).
* **Flip damping.** Jev-style models flip about 10% of top choices on identical input
  (bf16 numeric noise). When the response carries probabilities and the previous choice
  of this stage epoch is still offered within ``stickiness_margin`` of the top
  probability, the previous choice is kept (recorded in the rationale), unless that
  previous call was reported FAILED, UNVERIFIED or UNAVAILABLE.
* **One numbering.** The state's optional OPTIONS section is rendered from exactly the
  options put to the question, so ``aK`` names the same skill in both.
* **Health.** Consecutive transport failures degrade ``availability()``; a successful
  :meth:`probe` round trip under the latency budget marks the endpoint AVAILABLE.
"""

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.arbiter import ArbiterStatus
from rsg.core.availability import Availability, HealthReport
from rsg.core.directive import Directive
from rsg.core.events import EventBus
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import FactBase
from rsg.core.latency import LatencyMonitor
from rsg.core.outcome import Outcome
from rsg.core.worldview import WorldView

from .base import (
    FAILURE_STATUS_VALUES,
    MOTOR_BASE_NAMESPACES,
    BaseArbiter,
    CallBuilder,
    DecisionDraft,
    best_by_score,
    is_forced,
    namespace_of,
    option_index,
)
from .coded import CodedScheduler, CodedSchedulerConfig, CodedTier, Screened
from .text_state import QUESTION_INSTRUCTIONS, TextStateRenderer
from .wire import MAX_CHOICE_OPTIONS, ChoiceQuestion, DecisionClient, DecisionTransportError, InvalidChoice

PROBE_STATE = "Health check for the rsg-agent arbiter. No game is running."
PROBE_QUESTION = ChoiceQuestion(
    instructions="Choose the option that says first.",
    criteria={"a0": "first", "a1": "second"},
)


class DecisionModelConfig(BaseModel):
    """Decision-model arbiter settings (sizes and harness choices, not game numbers)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_options: int = Field(32, ge=2, le=MAX_CHOICE_OPTIONS)  # the highest-scored options are put to the model
    stickiness_margin: float = Field(0.05, ge=0.0, le=0.5)  # 0 disables flip damping
    instructions: str = QUESTION_INSTRUCTIONS
    respect_forced: bool = True
    forced_score_floor: float = 50.0
    refuse_namespaces: tuple[str, ...] = MOTOR_BASE_NAMESPACES
    skip_single_option: bool = True
    degraded_after_failures: int = Field(1, ge=1)
    unavailable_after_failures: int = Field(3, ge=1)
    coded_safety_first: bool = True  # run the coded scheduler's screen (forced, safety, no-fight, cool-down, idle) before the model


class DecisionModelArbiter(BaseArbiter):
    """Base for Jev-style arbiters; subclasses set ``kind``, ``component`` and the client."""

    component: ClassVar[str] = "arbiter.decision_model"
    enable_hint: ClassVar[str] = ""

    def __init__(
        self,
        client: DecisionClient,
        *,
        latency_budget_ms: float,
        config: DecisionModelConfig | None = None,
        renderer: TextStateRenderer | None = None,
        calls: CallBuilder | None = None,
        bus: EventBus | None = None,
        monitor: LatencyMonitor | None = None,
        history: int = 8,
        facts: FactBase | None = None,
        safety_config: CodedSchedulerConfig | None = None,
    ) -> None:
        super().__init__(bus=bus, monitor=monitor, calls=calls, history=history)
        self.client = client
        self.config = config or DecisionModelConfig()
        self.renderer = renderer or TextStateRenderer()
        self.latency_budget_ms = latency_budget_ms
        self.model_calls = 0
        self.consecutive_failures = 0
        self.last_error: str | None = None
        self._probe: HealthReport | None = None
        self.guard: CodedScheduler | None = None
        if self.config.coded_safety_first:
            gcfg = safety_config or CodedSchedulerConfig(forced_score_floor=self.config.forced_score_floor)
            self.guard = CodedScheduler(gcfg, facts=facts, calls=self.calls)

    # -- health ------------------------------------------------------------------------------------------------
    def availability(self) -> HealthReport:
        c = self.config
        where = f"{self.client.dialect.value} {self.client.url}"
        if self.consecutive_failures >= c.unavailable_after_failures:
            return HealthReport(
                component=self.component,
                availability=Availability.UNAVAILABLE,
                detail=f"{self.consecutive_failures} consecutive failures at {where}: {self.last_error}",
                enable_hint=self.enable_hint,
            )
        if self.consecutive_failures >= c.degraded_after_failures:
            return HealthReport(
                component=self.component,
                availability=Availability.DEGRADED,
                detail=f"last request failed at {where}: {self.last_error}",
                enable_hint=self.enable_hint,
            )
        if self._probe is not None:
            return self._probe
        return HealthReport(
            component=self.component,
            availability=Availability.UNTESTED,
            detail=f"configured ({where}); not yet exercised against the live endpoint",
            enable_hint=self.enable_hint,
        )

    async def probe(self) -> HealthReport:
        """One tiny typed-question round trip (``rsg doctor``); never fabricates a result."""
        try:
            res = await self.client.decide(PROBE_STATE, PROBE_QUESTION)
        except (DecisionTransportError, InvalidChoice) as exc:
            self._failed(str(exc))
            report = HealthReport(
                component=self.component,
                availability=Availability.UNAVAILABLE,
                detail=f"probe failed: {exc}",
                enable_hint=self.enable_hint,
            )
            self._probe = report
            return report
        self.consecutive_failures = 0
        within = res.latency_ms <= self.latency_budget_ms
        report = HealthReport(
            component=self.component,
            availability=Availability.AVAILABLE if within else Availability.DEGRADED,
            detail=f"probe round trip {res.latency_ms:.0f} ms (budget {self.latency_budget_ms:.0f} ms), model {res.model_id}",
            enable_hint=self.enable_hint,
        )
        self._probe = report
        return report

    def _failed(self, detail: str) -> None:
        self.consecutive_failures += 1
        self.last_error = detail

    async def aclose(self) -> None:
        await self.client.aclose()

    # -- outcomes ----------------------------------------------------------------------------------------------------
    def _on_outcome(self, outcome: Outcome, view: WorldView | None) -> None:
        if self.guard is not None:
            self.guard.note_outcome(outcome, self.issued_params(outcome.call_id), view)

    # -- decision ----------------------------------------------------------------------------------------------------
    async def _decide(self, view: WorldView, directive: Directive | None, options: OptionSet) -> DecisionDraft:
        c = self.config
        order = option_index(options)
        sc: Screened | None = None
        if self.guard is not None:
            sc = self.guard.screen(view, directive, options, forced=c.respect_forced)
            if sc.draft is not None:
                if sc.draft.status is ArbiterStatus.OK:
                    return sc.draft.model_copy(update={"rationale": f"{sc.draft.rationale}; model not consulted"})
                return sc.draft
            resolved = [(o, sc.params[o.skill]) for o in sc.pool]
            unfiltered = [o.skill for o in options.offered]
        else:
            resolved = []
            seen: set[str] = set()
            for o in options.offered:
                if o.skill in seen:
                    continue
                p = self.calls.resolve_params(o, directive, view)
                if p is not None:
                    resolved.append((o, p))
                    seen.add(o.skill)
            unfiltered = [o.skill for o in options.offered]
            if c.respect_forced:
                forced = [o for o, _ in resolved if is_forced(o, c.forced_score_floor)]
                if forced:
                    o = best_by_score(forced, order)
                    p = next(pp for oo, pp in resolved if oo.skill == o.skill)
                    return self._pick(o, p, view, directive, tier="forced", why=f"forced option {o.skill}; model not consulted")
        params = {o.skill: p for o, p in resolved}
        eligible = [o for o, _ in resolved if namespace_of(o.skill) not in c.refuse_namespaces]
        if not eligible:
            refused = [n for n in unfiltered if namespace_of(n) in c.refuse_namespaces]
            if refused:
                return DecisionDraft(
                    status=ArbiterStatus.UNAVAILABLE,
                    unavailable_reason="motor_base_refused",
                    rationale=f"a decision model never chooses motor-base options ({', '.join(refused[:5])})",
                )
            return DecisionDraft(status=ArbiterStatus.NO_OPTION, rationale="no option has resolvable params")
        eligible.sort(key=lambda o: (-(o.score if o.score is not None else float("-inf")), order.get(o.skill, 1 << 30), o.skill))
        eligible = eligible[: c.max_options]
        if len(eligible) == 1 and c.skip_single_option:
            o = eligible[0]
            return self._top_up(o, params, sc, view, directive, tier="single", why="single eligible option; model not consulted")

        # The state's OPTIONS section (when enabled) and the question share one numbering.
        state = self.renderer.render(view, directive, eligible, list(self.recent)).render()
        crit = self.renderer.criteria(eligible, directive)
        by_key = {k: o for k, o, _ in crit}
        question = ChoiceQuestion(instructions=c.instructions, criteria={k: text for k, _, text in crit})
        self.model_calls += 1
        try:
            res = await self.client.decide(state, question)
        except InvalidChoice as exc:
            self.consecutive_failures = 0
            return DecisionDraft(status=ArbiterStatus.INVALID, invalid_answer=exc.answer, rationale=str(exc))
        except DecisionTransportError as exc:
            self._failed(str(exc))
            return DecisionDraft(status=ArbiterStatus.UNAVAILABLE, unavailable_reason=exc.reason, rationale=str(exc))
        self.consecutive_failures = 0
        ans = res.answer
        chosen = by_key[ans.choice]
        probs: dict[str, float] | None = None
        if ans.probabilities:
            probs = {}
            for k, p in ans.probabilities.items():
                probs[by_key[k].skill] = probs.get(by_key[k].skill, 0.0) + p
        why = f"model {res.model_id or self.client.model or 'unknown'} chose {ans.choice} in {res.latency_ms:.0f} ms"
        if ans.confidence is not None:
            why += f", confidence {ans.confidence:.2f}"
        tier = "model"
        prev = self.last_choice(view.stage_epoch)
        prev_ok = prev is not None and (prev.outcome is None or prev.outcome not in FAILURE_STATUS_VALUES)
        if probs and c.stickiness_margin > 0 and prev is not None and prev_ok and prev.skill != chosen.skill and prev.skill in probs:
            top = probs.get(chosen.skill, 0.0)
            if probs[prev.skill] >= top - c.stickiness_margin:
                kept = next(o for o in eligible if o.skill == prev.skill)
                why += f"; kept previous {kept.skill} (p {probs[prev.skill]:.2f} vs {top:.2f}, margin {c.stickiness_margin:.2f})"
                chosen, tier = kept, "model_sticky"
        draft = self._top_up(chosen, params, sc, view, directive, tier=tier, why=why)
        return draft.model_copy(update={"model_id": res.model_id or self.client.model, "probabilities": probs})

    def _top_up(
        self,
        o: OfferedOption,
        params: dict[str, dict],
        sc: Screened | None,
        view: WorldView,
        directive: Directive | None,
        *,
        tier: str,
        why: str,
    ) -> DecisionDraft:
        """The pick, or ``survival.eat`` instead of a fight below the pre-fight hunger minimum (coded screen only)."""
        if self.guard is not None and sc is not None:
            swap = self.guard.pre_fight_swap(view, o, sc)
            if swap is not None:
                return self._pick(
                    swap,
                    sc.params[swap.skill],
                    view,
                    directive,
                    tier=CodedTier.PRE_FIGHT,
                    why=f"{why}; top up before {o.skill} (hunger below {sc.risk.pre_fight_min_hunger})",
                )
        return self._pick(o, params[o.skill], view, directive, tier=tier, why=why)

    def _pick(self, o: OfferedOption, params: dict, view: WorldView, directive: Directive | None, *, tier: str, why: str) -> DecisionDraft:
        call = self.calls.build(o, view, directive, params)
        return DecisionDraft(status=ArbiterStatus.OK, call=call, tier=tier, rationale=why)
