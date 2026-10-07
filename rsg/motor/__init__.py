"""rsg.motor (M10): verified primitives (Track A), alarm reflexes, realtime policy runtime (Track B).

Track A, the pause-tier motor layer: slow primitives that act through the leased body and
verify every outcome from what perception reports afterwards (F3 position, facing and
targeted block, hotbar and HUD, screen slots, detections, hazards):

    from rsg.motor import Motor
    m = Motor(ctx)                                   # ctx: rsg.core.skill.SkillContext
    await m.aim.look_to(Facing(-90, 10), tol_deg=0.5)       # move-pause-check
    await m.aim.align_on_eye()                                # FOV 30 eye alignment
    await m.blocks.break_target(BlockPos(4, 63, -2))         # never underfoot / overhead
    await m.blocks.place_on(BlockFace(pos, Face.UP), "minecraft:cobblestone")
    await m.move.walk_to((120.5, -40.5)); await m.move.staircase_down(40)
    await m.move.pillar_up(4, "minecraft:dirt"); await m.move.sneak_bridge("west", 10, item)
    await m.move.tunnel("north", 30)                          # 2-wide trench
    await m.items.eat(); await m.items.throw("minecraft:ender_eye")
    await m.gui.read_full_inventory(); await m.gui.craft("minecraft:bucket")
    await m.gui.smelt("minecraft:iron_ore", 8, "minecraft:coal", 1)
    await m.look.sweep(entities_rendered, step_deg=5)         # entity-counter sweep
    await m.settings.set_fov(30)

Each returns a :class:`MotorResult`; ``result.to_outcome(ctx.call)`` gives the core Outcome
(SUCCEEDED only with observational evidence). The same primitives are registered as
``motor.*`` skills, and the eight ``reflex.*`` skills of the alarm table live in
:mod:`rsg.motor.reflexes`. Track B (``rsg.motor.policy``) runs a learned 20 Hz policy in
1-2 tick chunks; the VPT-style policy is a placeholder until weights and torch exist.
"""

from __future__ import annotations

from rsg.core.skill import SkillRegistry

from . import reasons  # noqa: F401  (registers the motor., reflex. and policy. reason codes)
from .context import MotorAbort, MotorConfig, MotorContext, run_primitive
from .facts import MOTOR_FACTS_PATH, MotorFacts, ScreenLayout, load_motor_facts
from .geometry import BlockFace, Face, Heading
from .policy import PolicySkill, ScriptedPolicy, VisuomotorPolicy, VptPolicy, build_policy
from .primitives import Motor
from .primitives.aim import bastion_signal, entities_rendered, pie_slice
from .reflexes import ALARM_REFLEXES, REFLEX_NAMES, REFLEXES, get_reflex, reflex_for_alarm, register_reflexes
from .result import MotorResult
from .sense import FOV_EXTRA_KEY, Snapshot
from .skills import MOTOR_SKILL_NAMES, MOTOR_SKILLS, MotorSkill, register_motor_skills, safe_idle
from .stepping import Stepper


def register(registry: SkillRegistry, *, policy: VisuomotorPolicy | None = None) -> list[str]:
    """Register every ``motor.*`` and ``reflex.*`` skill (and ``motor.policy_run`` when a policy is given,
    unless it says ``task_skills_only``, plus the policy's ``task_skills()`` when it has them)."""
    names = register_motor_skills(registry)
    names += register_reflexes(registry)
    if policy is not None:
        if not getattr(policy, "task_skills_only", False):
            skill = PolicySkill(policy)
            registry.register(skill)
            names.append(skill.spec.name)
        task_skills = getattr(policy, "task_skills", None)  # experimental learned tasks (rsg.policy_vpt), e.g. policy.chop_tree
        if callable(task_skills):
            for extra in task_skills():
                registry.register(extra)
                names.append(extra.spec.name)
    return names


__all__ = [
    "ALARM_REFLEXES",
    "BlockFace",
    "FOV_EXTRA_KEY",
    "Face",
    "Heading",
    "MOTOR_FACTS_PATH",
    "MOTOR_SKILLS",
    "MOTOR_SKILL_NAMES",
    "Motor",
    "MotorAbort",
    "MotorConfig",
    "MotorContext",
    "MotorFacts",
    "MotorResult",
    "MotorSkill",
    "PolicySkill",
    "REFLEXES",
    "REFLEX_NAMES",
    "ScreenLayout",
    "ScriptedPolicy",
    "Snapshot",
    "Stepper",
    "VisuomotorPolicy",
    "VptPolicy",
    "bastion_signal",
    "build_policy",
    "entities_rendered",
    "get_reflex",
    "load_motor_facts",
    "pie_slice",
    "reflex_for_alarm",
    "register",
    "register_motor_skills",
    "register_reflexes",
    "run_primitive",
    "safe_idle",
]
