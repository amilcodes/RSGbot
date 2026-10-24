"""The agent side of a live segment: the PixelBody under the real upper stack of ``rsg.runner``.

:func:`build_live_agent` wires exactly what ``rsg.runner.wiring.run_agent`` wires for a pixel
run (KnowledgeBase, LatencyMonitor, the PixelBody, PauseController with the V20 decision,
BodyLock + kill switch, the full skill registry and :func:`rsg.runner.stack.build_upper_stack`),
with three segment-specific choices:

* the supervisor starts in the segment's phase (``StackConfig.start_phase``);
* the executive's ``pause_for_decisions`` comes from the spec (pause tier: ``always`` freezes
  the world for every decision, also for the fast coded scheduler);
* the perception pump runs :class:`~rsg.live.audit.PixelOnlyAudit` on every capture.

The body factory is injectable (offline tests use a PixelBody over a FakeClient).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock, PauseController
from rsg.core.config import Settings
from rsg.core.events import EventBus
from rsg.core.latency import LatencyMonitor
from rsg.core.ruleset import Ruleset

from .audit import PixelOnlyAudit
from .spec import SegmentSpec

POLICY_ARBITERS = frozenset({"commander", "direct", "direct2"})
"""Arbiters that are modes of the Commander framework (rsg.commander): the segment goal is the root of their
objective stack (no goal directive), and they run with knowledge mode none."""

BodyFactory = Callable[..., Any]


@dataclass
class LiveAgent:
    settings: Settings
    ruleset: Ruleset
    clock: GameClock
    bus: EventBus
    body: Any
    pause: PauseController
    lock: BodyLock
    knowledge: Any
    latency: LatencyMonitor
    stack: Any  # rsg.runner.stack.UpperStack
    audit: PixelOnlyAudit
    arbiter_kind: str

    @property
    def supervisor(self) -> Any:
        return self.stack.supervisor

    @property
    def world_model(self) -> Any:
        return self.stack.world_model

    @property
    def executive(self) -> Any:
        return self.stack.executive


def default_body_factory(settings: Settings, ruleset: Ruleset, clock: GameClock, bus: EventBus, *, facts: Any, latency: LatencyMonitor) -> Any:
    from rsg.bodies.pixel import build_pixel_body

    return build_pixel_body(settings, ruleset, clock, bus, facts=facts, latency=latency)


def v20_validated(facts: Any) -> bool:
    from rsg.runner.wiring import _v20_validated

    return _v20_validated(facts)


def build_live_agent(
    settings: Settings,
    ruleset: Ruleset,
    clock: GameClock,
    bus: EventBus,
    spec: SegmentSpec,
    *,
    arbiter: str = "coded",
    knowledge_mode: str | None = None,
    body_factory: BodyFactory | None = None,
    audit: PixelOnlyAudit | None = None,
    strategist: Any = None,
    stack_overrides: dict[str, Any] | None = None,
    skill_policy: Any = None,
    commander: dict[str, Any] | None = None,
    commander_clients: dict[str, Any] | None = None,
) -> LiveAgent:
    """Build (not start) the body and the upper stack for one attempt."""
    from rsg.knowledge import KnowledgeBase
    from rsg.runner.registry import build_skill_registry
    from rsg.runner.stack import StackConfig, build_upper_stack
    from rsg.supervisor import SupervisorConfig
    from rsg.supervisor.config import StallConfig
    from rsg.worldmodel.config import WorldModelConfig
    from rsg.supervisor.config import ExecutiveConfig

    knowledge = KnowledgeBase.load(settings, ruleset=ruleset)
    latency = LatencyMonitor(settings.latency, publish=bus.publish)
    factory = body_factory or default_body_factory
    body = factory(settings, ruleset, clock, bus, facts=knowledge.facts, latency=latency)
    pause = PauseController(
        ruleset,
        clock,
        body,
        preferred_variant=settings.run.preferred_pause_variant,
        pause_frame_validated=v20_validated(knowledge.facts),
        publish=bus.publish,
    )
    lock = BodyLock(body, publish=bus.publish)
    bind = getattr(body, "bind_lock", None)
    if callable(bind):
        bind(lock)
    audit = audit or PixelOnlyAudit()
    registry = build_skill_registry(policy=skill_policy)  # a learned policy (rsg.policy_rocket / policy_vpt) adds its task skills
    overrides = dict(stack_overrides or {})
    pure_arm = False
    max_unread = 0
    if arbiter in POLICY_ARBITERS and "arbiter_factory" not in overrides:
        # the Commander (rsg.commander): Sonnet / Opus programs over the gated skills; the segment
        # goal is the root of its objective stack and the segment IGT budget scales its call budgets
        from rsg.commander.config import load_config
        from rsg.commander.packet import GOAL_CHARS
        from rsg.commander.wiring import commander_factory

        goal = spec.goal.rationale or spec.title
        seg_items = [(p.items[0], p.count) for p in spec.exit_gate.predicates() if p.kind == "inventory_min" and len(p.items) == 1]
        # direct: the Commander's hybrid per-step mode (rsg/commander/direct.py); direct2: one persistent conversation (rsg/commander/direct2.py)
        step = {"granularity": "step"} if arbiter == "direct" else {"granularity": "direct2"} if arbiter == "direct2" else {}
        cfg = load_config(overrides={"segment_goal": f"{goal} (exit gate: {spec.exit_gate.describe()})"[:GOAL_CHARS], "segment_items": seg_items, "igt_budget_s": spec.igt_budget_s, **(commander or {}), **step})
        overrides["arbiter_factory"] = commander_factory(cfg, clients=commander_clients)
        pure_arm = cfg.control == "advisory" and not cfg.advisory.interlocks
        max_unread = cfg.full_read_max_unread
        overrides.setdefault("knowledge_mode", "none")
    km = overrides.pop("knowledge_mode", None) if arbiter in POLICY_ARBITERS else None
    cfg = StackConfig(
        arbiter_kind=arbiter,
        knowledge_mode=km or knowledge_mode or spec.knowledge_mode,  # type: ignore[arg-type]
        # the pure arm: the model decides when to give up; the IGT budget is the only end (live S2_portal 2026-10-09:
        # two attempts ended STALLED at ~480 s of a 600 s budget while the model was still casting)
        # the director's IGT budget (from the attempt's start) ends a segment, never the ruleset's run cap on the world's
        # IGT (live 2026-10-21 RSG-9: FULL_rsg_nether_gold, a 4 h budget, ended "IGT cap of 90 minutes reached" alive)
        supervisor=SupervisorConfig(executive=ExecutiveConfig(pause_for_decisions=spec.pause_decisions, respect_cap=False), **({"stall": StallConfig(max_level3_repeats=1000)} if pure_arm else {})),
        pump_mode="push",
        start_phase=spec.start_phase.value,
        **overrides,
    )
    stack = build_upper_stack(
        settings=settings,
        ruleset=ruleset,
        clock=clock,
        bus=bus,
        body=body,
        pause=pause,
        lock=lock,
        knowledge=knowledge,
        latency=latency,
        registry=registry,
        strategist=strategist,
        config=cfg,
        checks=(audit,),
        world_model_config=WorldModelConfig(full_read_max_unread=max_unread) if max_unread else None,
    )
    return LiveAgent(settings, ruleset, clock, bus, body, pause, lock, knowledge, latency, stack, audit, arbiter)


__all__ = ["POLICY_ARBITERS", "BodyFactory", "LiveAgent", "build_live_agent", "default_body_factory", "v20_validated"]
