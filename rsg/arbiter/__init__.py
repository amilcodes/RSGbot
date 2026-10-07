"""rsg.arbiter: the tactic arbiter (layer 3), one SkillCall at a time over the gated OptionSet.

    CodedScheduler   DEFAULT. Deterministic priority scheduler (forced > safety > directive > phase default).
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
"""

from .base import (
    MOTOR_BASE_NAMESPACES,
    ArbiterInvalidAnswer,
    ArbiterStats,
    ArbiterUnavailable,
    BaseArbiter,
    CallBuilder,
    CallPolicy,
    FailureCooldown,
    RecentChoice,
    fresh_directive,
)
from .catalog import HEALING_OR_SHELTER_SKILLS, healing_or_shelter_skills
from .coded import COMBAT_TAGS, DEFAULT_SAFETY_RULES, CodedScheduler, CodedSchedulerConfig, CodedTier, SafetyRule, Screened
from .decision_model import DecisionModelArbiter, DecisionModelConfig
from .factory import arbiter_availability, arbiter_kind, build_arbiter, is_llm_kind
from .jev import JevArbiter, jev_availability
from .llm_arbiter import (
    Cadence,
    ConsultOutcome,
    LlmArbiter,
    LlmArbiterConfig,
    LlmArbiterDecision,
    llm_arbiter_availability,
    parse_answer,
    register_llm_provider,
    resolve_llm_client,
    unregister_llm_provider,
)
from .openjev import OpenJevArbiter, openjev_availability
from .random_arbiter import RandomArbiter, seed_from_run_id
from .text_state import QUESTION_INSTRUCTIONS, RULES_TEXT, TextState, TextStateConfig, TextStateRenderer
from .wire import (
    ChoiceAnswer,
    ChoiceQuestion,
    DecisionClient,
    DecisionResult,
    DecisionTransportError,
    InvalidChoice,
    MalformedResponse,
    WireDialect,
    build_request_body,
    detect_dialect,
    parse_choice_answer,
    resolve_endpoint,
)

__all__ = [
    "COMBAT_TAGS",
    "DEFAULT_SAFETY_RULES",
    "HEALING_OR_SHELTER_SKILLS",
    "MOTOR_BASE_NAMESPACES",
    "QUESTION_INSTRUCTIONS",
    "RULES_TEXT",
    "ArbiterInvalidAnswer",
    "ArbiterStats",
    "ArbiterUnavailable",
    "BaseArbiter",
    "CallBuilder",
    "CallPolicy",
    "Cadence",
    "ConsultOutcome",
    "ChoiceAnswer",
    "ChoiceQuestion",
    "CodedScheduler",
    "CodedSchedulerConfig",
    "CodedTier",
    "DecisionClient",
    "DecisionModelArbiter",
    "DecisionModelConfig",
    "DecisionResult",
    "DecisionTransportError",
    "FailureCooldown",
    "InvalidChoice",
    "JevArbiter",
    "LlmArbiter",
    "LlmArbiterConfig",
    "LlmArbiterDecision",
    "MalformedResponse",
    "OpenJevArbiter",
    "RandomArbiter",
    "RecentChoice",
    "SafetyRule",
    "Screened",
    "TextState",
    "TextStateConfig",
    "TextStateRenderer",
    "WireDialect",
    "arbiter_availability",
    "arbiter_kind",
    "build_arbiter",
    "build_request_body",
    "detect_dialect",
    "fresh_directive",
    "healing_or_shelter_skills",
    "is_llm_kind",
    "jev_availability",
    "llm_arbiter_availability",
    "openjev_availability",
    "parse_answer",
    "parse_choice_answer",
    "register_llm_provider",
    "resolve_endpoint",
    "resolve_llm_client",
    "seed_from_run_id",
    "unregister_llm_provider",
]
