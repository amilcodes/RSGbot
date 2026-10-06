"""rsg.runner (M22): wiring, CLI back end, manifests, doctor and the offline campaign.

    wiring.run_agent(options, settings)       one attempt: ruleset -> guards -> body -> stack -> records
    stack.build_upper_stack(...)              world model, supervisor, gates, arbiter, strategist, executive
    perception.PerceptionPump                 every capture feeds the WorldModel (WorldViewProvider)
    extras.ExtrasHub                          skill trackers -> WorldView extras (until core has a hook)
    registry.build_skill_registry()           all skill modules; integration_problems() at start-up
    manifest                                  run directory, RunManifest, RULESET.md, AttemptRecord
    preflight                                 practice-mod scan, sentinel, guards, F3 announcement watch
    evaluator                                 the evaluator child processes (during / postrun)
    doctor.run_doctor(settings)               ENABLEMENT plus every module health check
    sim_campaign.run_campaign(config)         the offline SimBody campaign (``rsg sim-campaign``)

Importing this package imports no body, evaluator, validation, training or practice code:
those are reached lazily (``rsg.core.registry`` factories, child processes), so a ruleset
AGENT process can install its import guard after the runner is loaded.
"""

from .extras import ExtrasHub, build_skill_extras_hub
from .manifest import RunDirectory, build_attempt_record, build_manifest
from .perception import PerceptionPump
from .registry import IntegrationReport, build_skill_registry, integration_problems, referenced_names
from .stack import IntegrationRefused, StackConfig, UpperStack, build_motor_policy, build_upper_stack
from .wiring import RunOptions, RunResult, check_cli_body_policy, check_run_options, exit_code_for, resolve_ruleset, run_agent

__all__ = [
    "ExtrasHub",
    "IntegrationRefused",
    "IntegrationReport",
    "PerceptionPump",
    "RunDirectory",
    "RunOptions",
    "RunResult",
    "StackConfig",
    "UpperStack",
    "build_attempt_record",
    "build_manifest",
    "build_motor_policy",
    "build_skill_extras_hub",
    "build_skill_registry",
    "build_upper_stack",
    "check_cli_body_policy",
    "check_run_options",
    "exit_code_for",
    "integration_problems",
    "referenced_names",
    "resolve_ruleset",
    "run_agent",
]
