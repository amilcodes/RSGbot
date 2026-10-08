"""rsg.arbiter: the tactic arbiter (layer 3), one SkillCall at a time over the gated OptionSet.

    CodedScheduler   the fallback. Deterministic priority scheduler (forced > safety > directive > phase default).
                     Its screen (forced, safety, no fight below retreat, cool-down, idle) runs before
                     every other arbiter's choice as well.
    JevArbiter       TypeSafe hosted Jev (direct or via OpenRouter). Placeholder: NotConfigured until enabled.
    OpenJevArbiter   self-hosted DiffusionGemma-as-Jev. Placeholder: NotConfigured until enabled.
    RandomArbiter    seeded uniform choice over the offered options: the ablation baseline.
    LlmArbiter       any rsg.llm provider (Anthropic, OpenAI, Claude Code subscription) picks one gated option
                     per decision in the pause tier; coded screen first, coded scheduler as the fallback.

Every decision passes ``rsg.core.arbiter.validate_decision``; invalid answers are counted;
``Layer.ARBITER`` latency is recorded and ``ArbiterDecided`` is published. A Jev-style model
never sits at the motor base. ``build_arbiter`` is the runner's factory (core.registry.ARBITER_FACTORY).

**Status (2026-10-08, docs/ARCHITECTURE.md 0.2).** The live controllers are the Commander / Direct / Direct v2 policies
(``rsg.commander``), which plug into the same seam and reuse :mod:`.base` and :mod:`.coded` (the coded screen and the
fallback). ``LlmArbiter`` (+ :mod:`.text_state`, :mod:`.wire`) is the **legacy comparison arm** (``--arbiter llm``,
the ``scripted_llm`` arm of ``tests/integration``); the Jev / OpenJev / decision-model / random arbiters are parked
ablation slots. Kept, not extended: deletion is deferred until an arm passes a stage (docs/CLEANUP_PLAN.md D-2; the
blast radius is listed in docs/DEBT.md 2026-10-08 [cleanup]).

The names below are exported lazily (PEP 562): importing ``rsg.arbiter.coded`` or ``rsg.arbiter.base``
(as the Commander does) no longer loads the LLM picker, its HTTP wire client and the text-state renderer.
"""

from __future__ import annotations

import importlib
from typing import Any

_EXPORTS: dict[str, str] = {
    "COMBAT_TAGS": "coded",
    "DEFAULT_SAFETY_RULES": "coded",
    "HEALING_OR_SHELTER_SKILLS": "catalog",
    "MOTOR_BASE_NAMESPACES": "base",
    "QUESTION_INSTRUCTIONS": "text_state",
    "RULES_TEXT": "text_state",
    "ArbiterInvalidAnswer": "base",
    "ArbiterStats": "base",
    "ArbiterUnavailable": "base",
    "BaseArbiter": "base",
    "CallBuilder": "base",
    "CallPolicy": "base",
    "Cadence": "llm_arbiter",
    "ConsultOutcome": "llm_arbiter",
    "ChoiceAnswer": "wire",
    "ChoiceQuestion": "wire",
    "CodedScheduler": "coded",
    "CodedSchedulerConfig": "coded",
    "CodedTier": "coded",
    "DecisionClient": "wire",
    "DecisionModelArbiter": "decision_model",
    "DecisionModelConfig": "decision_model",
    "DecisionResult": "wire",
    "DecisionTransportError": "wire",
    "FailureCooldown": "base",
    "InvalidChoice": "wire",
    "JevArbiter": "jev",
    "LlmArbiter": "llm_arbiter",
    "LlmArbiterConfig": "llm_arbiter",
    "LlmArbiterDecision": "llm_arbiter",
    "MalformedResponse": "wire",
    "OpenJevArbiter": "openjev",
    "RandomArbiter": "random_arbiter",
    "RecentChoice": "base",
    "SafetyRule": "coded",
    "Screened": "coded",
    "TextState": "text_state",
    "TextStateConfig": "text_state",
    "TextStateRenderer": "text_state",
    "WireDialect": "wire",
    "arbiter_availability": "factory",
    "arbiter_kind": "factory",
    "build_arbiter": "factory",
    "build_request_body": "wire",
    "detect_dialect": "wire",
    "fresh_directive": "base",
    "healing_or_shelter_skills": "catalog",
    "is_llm_kind": "factory",
    "jev_availability": "jev",
    "llm_arbiter_availability": "llm_arbiter",
    "openjev_availability": "openjev",
    "parse_answer": "llm_arbiter",
    "parse_choice_answer": "wire",
    "register_llm_provider": "llm_arbiter",
    "resolve_endpoint": "wire",
    "resolve_llm_client": "llm_arbiter",
    "seed_from_run_id": "random_arbiter",
    "unregister_llm_provider": "llm_arbiter",
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    mod = _EXPORTS.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(f"{__name__}.{mod}"), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
