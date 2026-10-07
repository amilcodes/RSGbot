"""Test builders for arbiter tests (and for eval ablations that drive arbiters offline). Never used at run time.

    offer / option_set      OfferedOption and OptionSet fixtures
    arbiter_view            a SIM WorldView with HUD / detections / subtitles readings
    directive               a fresh Directive for a view's stage epoch
    StubSkill / registry    a SkillRegistry of stub skills with optional params models
    MockDecisionServer      an httpx.MockTransport handler that records requests and scripts answers
"""

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

import httpx
from pydantic import BaseModel

from rsg.core.directive import Directive, ObjectiveSpec, RiskPolicyUpdate
from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.observation import Detection, HudState, Subtitle
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.core.testing import make_view, ok
from rsg.core.worldview import WorldView


def offer(skill: str, score: float | None = 1.0, *, params: dict[str, Any] | None = None, tags: Sequence[str] = (), summary: str | None = None) -> OfferedOption:
    return OfferedOption(skill=skill, summary=summary or f"run {skill}", params=dict(params or {}), score=score, tags=tuple(tags))


def option_set(*offers: OfferedOption, stage_epoch: int = 0, view_seq: int = 1, phase: str | None = "overworld_kit", directive_id: str | None = None) -> OptionSet:
    return OptionSet(view_seq=view_seq, stage_epoch=stage_epoch, phase=phase, offered=tuple(offers), directive_id=directive_id)


def arbiter_view(
    *,
    health: float | None = 20.0,
    hunger: int | None = 20,
    on_fire: bool | None = False,
    detections: Sequence[Detection] | None = None,
    subtitles: Sequence[Subtitle] | None = None,
    stage_epoch: int = 0,
    seq: int = 1,
    phase: str | None = "overworld_kit",
    igt_ticks: int | None = None,
    hud: bool = True,
    **fields: Any,
) -> WorldView:
    """A SIM-mode view; ``hud=False`` leaves the HUD channel UNAVAILABLE."""
    extra: dict[str, Any] = dict(fields)
    if hud:
        extra["hud"] = ok(HudState(health=health, hunger=hunger, on_fire=on_fire))
    if detections is not None:
        extra["detections"] = ok(tuple(detections))
    if subtitles is not None:
        extra["subtitles"] = ok(tuple(subtitles))
    view = make_view(seq=seq, phase=phase, stage_epoch=stage_epoch, **extra)
    if igt_ticks is not None:
        view = view.evolve(clock=view.clock.model_copy(update={"igt_ticks": igt_ticks}))
    return view


def directive(
    *,
    stage_epoch: int = 0,
    objectives: Sequence[ObjectiveSpec] = (),
    preferred: Sequence[str] = (),
    bias: dict[str, float] | None = None,
    risk: RiskPolicyUpdate | None = None,
    stage: str = "overworld_kit",
) -> Directive:
    return Directive(
        model_id="test-strategist",
        based_on_stage_epoch=stage_epoch,
        stage=stage,
        objectives=tuple(objectives),
        preferred_skills=tuple(preferred),
        option_bias=dict(bias or {}),
        risk_policy=risk,
    )


@dataclass
class StubSkill:
    """A registered skill that is never run by arbiter tests."""

    spec: SkillSpec

    async def run(self, ctx: SkillContext) -> Outcome:  # pragma: no cover - arbiters never execute skills
        raise NotImplementedError("stub skill")

    async def safe_idle(self, ctx: SkillContext) -> None:  # pragma: no cover
        return None


def stub_spec(
    name: str,
    *,
    params_model: type[BaseModel] | None = None,
    budget: int = 400,
    max_budget: int | None = None,
    milestones: Sequence[str] = (),
    tags: Sequence[str] = (),
    risk: RiskClass = RiskClass.LOW,
) -> SkillSpec:
    return SkillSpec(
        name=name,
        summary=f"stub {name}",
        params_model=params_model,
        default_tick_budget=budget,
        max_tick_budget=max_budget or budget * 4,
        milestones=tuple(milestones),
        gate_tags=tuple(tags),
        risk=risk,
    )


def registry(*specs: SkillSpec) -> SkillRegistry:
    reg = SkillRegistry()
    for s in specs:
        reg.register(StubSkill(s))
    return reg


Responder = Callable[[dict[str, Any]], httpx.Response]


@dataclass
class MockDecisionServer:
    """Records decision requests; answers with ``responder(body)`` or a fixed choice."""

    choice: Any = "a0"
    probabilities: Any = None
    confidence: float | None = 0.9
    model: str | None = "typesafe/jev-1.13"
    envelope: str | None = None  # "data" wraps the payload in {"data": ...}
    responder: Responder | None = None
    requests: list[httpx.Request] = field(default_factory=list)
    bodies: list[dict[str, Any]] = field(default_factory=list)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content.decode("utf-8"))
        self.bodies.append(body)
        if self.responder is not None:
            return self.responder(body)
        ans: dict[str, Any] = {"choice": self.choice}
        if self.probabilities is not None:
            ans["probabilities"] = self.probabilities
        if self.confidence is not None:
            ans["confidence"] = self.confidence
        payload: dict[str, Any] = {"answers": {"action": ans}}
        if self.model is not None:
            payload["model"] = self.model
        if self.envelope:
            payload = {self.envelope: payload}
        return httpx.Response(200, json=payload)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


# --- LLM arbiter fakes -----------------------------------------------------------------------------------------------

LlmResponder = Callable[[Any], Any]
"""``responder(LlmRequest) -> str | dict | LlmResponse | Exception`` (a dict is JSON-encoded)."""


@dataclass
class FakeLlmProvider:
    """An offline :class:`rsg.llm.base.LlmClient` for LLM-arbiter tests: never calls a real model.

    ``answer`` (a JSON-able dict, a text or an exception) or ``responder(request)`` decides each
    reply; ``delay_s`` simulates a slow provider; every request is recorded.
    """

    answer: Any = None
    responder: LlmResponder | None = None
    delay_s: float = 0.0
    provider: str = "fake"
    model: str = "fake-model"
    stop: Any = None  # StopKind; END by default
    usage: Any = None  # TokenUsage; a small default
    report_rounds: bool = True
    requests: list[Any] = field(default_factory=list)
    calls: int = 0

    async def complete(self, request: Any, execute_tool: Any, *, on_round: Any = None) -> Any:
        import asyncio as _asyncio

        from rsg.llm.base import LlmResponse, RoundUsage, StopKind, TokenUsage

        self.requests.append(request)
        self.calls += 1
        if self.delay_s:
            await _asyncio.sleep(self.delay_s)
        reply = self.responder(request) if self.responder is not None else self.answer
        if isinstance(reply, BaseException):
            raise reply
        if isinstance(reply, LlmResponse):
            return reply
        text = reply if isinstance(reply, str) or reply is None else json.dumps(reply)
        usage = self.usage or TokenUsage(input_tokens=300, output_tokens=40, cache_read_tokens=900)
        if on_round is not None and self.report_rounds:
            on_round(RoundUsage(provider=self.provider, model_served=self.model, round=1, usage=usage))
        return LlmResponse(
            provider=self.provider,
            model_requested=self.model,
            model_served=self.model,
            text=text,
            stop=self.stop or StopKind.END,
            usage=usage,
        )

    def availability(self) -> Any:
        from rsg.core.availability import Availability, HealthReport

        return HealthReport(component="llm.fake", availability=Availability.AVAILABLE, detail="test double")


def choose_skill(skill: str, rationale: str = "because the test says so") -> LlmResponder:
    """A responder that answers with the key whose OPTIONS line names ``skill``."""

    def respond(request: Any) -> Any:
        opts = next(b.text for b in request.blocks if b.name == "OPTIONS")
        for line in opts.splitlines():
            key, _, text = line.partition(": ")
            if f"[skill {skill}" in text:
                return {"choice": key, "rationale": rationale}
        return {"choice": "missing", "rationale": f"{skill} not offered"}

    return respond
