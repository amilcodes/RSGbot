"""The critic for risky steps (docs/COMMANDER.md 9) and the glance (6.4).

Order: deterministic gates first (the compile-time dry run); the critic never reviews a step the
gates forbid. The critic can only approve, veto, or add one precondition step; it cannot loosen
any gate or invariant. When the critic's provider is down the fallback is "gates only, plus a
conservative veto of the first Nether / End entry without a confirmed respawn and a bank".
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from rsg.llm.base import ContextBlock, LlmImage

from .caller import ModelCaller
from .compile import StepPlan, inv_count
from .dsl import CRITIC_PRECONDITIONS, CRITIC_SCHEMA, GLANCE_SCHEMA, Step, load_json
from .memory import quote
from .prompts import CRITIC_SYSTEM, GLANCE_SYSTEM


@dataclass(frozen=True)
class CriticVerdict:
    verdict: str  # approve | veto | approve_with_precondition
    risk: str
    reason: str
    precondition: str | None = None
    source: str = "model"  # model | fallback


PRECONDITION_STEPS: dict[str, Step] = {
    "eat_first": Step(op="eat", args={}, why="critic: eat first", budget_s=20, on_fail="skip", inserted_by="critic:eat_first"),
    "set_respawn_first": Step(op="set_base", args={"respawn": True, "spare_kit": False}, why="critic: respawn first", budget_s=120, inserted_by="critic:set_respawn_first"),
    "bank_first": Step(op="bank", args={}, why="critic: bank first", budget_s=120, inserted_by="critic:bank_first"),
    "gold_boots_first": Step(op="gold_boots", args={}, why="critic: gold boots first", budget_s=120, inserted_by="critic:gold_boots_first"),
    "shelter_first": Step(op="shelter", args={"mode": "seal_and_eat"}, why="critic: shelter first", budget_s=120, inserted_by="critic:shelter_first"),
    "wait_for_day": Step(op="shelter", args={"mode": "sleep"}, why="critic: wait for day", budget_s=300, inserted_by="critic:wait_for_day"),
    "more_blocks_first": Step(op="gather", args={"item": "minecraft:cobblestone", "count": 32}, why="critic: more blocks first", budget_s=120, inserted_by="critic:more_blocks_first"),
}


def prechecks(view: Any) -> dict[str, Any]:
    """Deterministic facts the critic sees (and the fallback decides on)."""
    ms = set()
    try:
        ms = set(view.milestones.ids())
    except Exception:  # noqa: BLE001
        pass
    hud = view.hud.value_or_none() if getattr(view.hud, "known", False) else None
    blocks = sum((inv_count(view, i) or 0) for i in ("minecraft:cobblestone", "minecraft:netherrack", "minecraft:dirt", "minecraft:cobbled_deepslate"))
    respawn = "portal.respawn_set" in ms or "stronghold.respawn_set" in ms
    try:
        respawn = respawn or any(getattr(e.kind, "value", "") == "bed_spawn" for e in view.coords.entries)
    except Exception:  # noqa: BLE001
        pass
    return {
        "respawn_confirmed": respawn,
        "bank_sealed": any(m.endswith("objectives_banked") or m.endswith("spare_kit_chest") for m in ms),
        "gold_boots_on": "nether.gold_boots_on" in ms,
        "fire_resistance": bool(hud and hud.effects and any("fire_resistance" in e.effect for e in hud.effects)),
        "health": getattr(hud, "health", None),
        "food": getattr(hud, "hunger", None),
        "blocks_in_inventory": blocks,
    }


def fallback_verdict(plan: StepPlan, pre: dict[str, Any]) -> CriticVerdict:
    op = plan.step.op
    entering = op in ("enter_portal", "portal_room", "end_arrival")
    if entering and not (pre.get("respawn_confirmed") and pre.get("bank_sealed")):
        return CriticVerdict("veto", "high", "critic unavailable: no first Nether/End entry without a confirmed respawn and a bank", None, "fallback")
    return CriticVerdict("approve", "medium", "critic unavailable: gates only", None, "fallback")


class Critic:
    def __init__(self, caller: ModelCaller) -> None:
        self.caller = caller
        self.reviews = {"approve": 0, "veto": 0, "precondition": 0, "fallback": 0}

    async def review(self, plan: StepPlan, packet_blocks: list[ContextBlock], images: list[LlmImage], *, program_intent: str, gate_report: str, view: Any, opus: bool) -> CriticVerdict:
        pre = prechecks(view)
        text = "\n".join(
            [
                f"program intent (planner data): {quote(program_intent)}",
                f"step under review: {plan.step.short()} (why: {quote(plan.step.why, 120)}); compiles to {plan.describe()}",
                f"gate dry run: {gate_report}",
                "deterministic prechecks: " + json.dumps(pre, default=str),
            ]
        )
        blocks = [*packet_blocks, ContextBlock(name="REVIEW", text=text)]
        role = "critic_opus" if opus else "critic"
        res = await self.caller.call(role, CRITIC_SYSTEM, blocks, CRITIC_SCHEMA, images=tuple(images[:1]), schema_name="commander_critic", trigger=f"risky step {plan.step.op}", decision=lambda t: t or "")
        if not res.ok:
            self.reviews["fallback"] += 1
            return fallback_verdict(plan, pre)
        try:
            obj = load_json(res.text or "")
            v = str(obj.get("verdict"))
            if v not in ("approve", "veto", "approve_with_precondition"):
                raise ValueError(v)
            pc = obj.get("precondition")
            if v == "approve_with_precondition" and pc not in CRITIC_PRECONDITIONS:
                raise ValueError(f"precondition {pc!r}")
            verdict = CriticVerdict(v, str(obj.get("risk", "medium")), str(obj.get("reason", ""))[:160], pc if v == "approve_with_precondition" else None)
        except Exception:  # noqa: BLE001 - an unparseable verdict is the fallback, never a guess
            self.reviews["fallback"] += 1
            return fallback_verdict(plan, pre)
        self.reviews["precondition" if verdict.precondition else verdict.verdict] += 1
        return verdict


@dataclass(frozen=True)
class GlanceVerdict:
    verdict: str  # continue | abort | adjust | escalate
    reason: str
    hazard: str
    adjust_param: str | None = None
    adjust_value: float | None = None
    seen: str = ""


async def glance(caller: ModelCaller, text: str, image: LlmImage | None, *, trigger: str) -> GlanceVerdict | None:
    blocks = [ContextBlock(name="STEP", text=text)]
    res = await caller.call("glance", GLANCE_SYSTEM, blocks, GLANCE_SCHEMA, images=(image,) if image is not None else (), schema_name="commander_glance", trigger=trigger, decision=lambda t: t or "")
    if not res.ok:
        return None
    try:
        o = load_json(res.text or "")
        v = str(o.get("verdict"))
        if v not in ("continue", "abort", "adjust", "escalate"):
            return None
        av = o.get("adjust_value")
        return GlanceVerdict(v, str(o.get("reason", ""))[:120], str(o.get("hazard", "none")), o.get("adjust_param"), float(av) if isinstance(av, (int, float)) and not isinstance(av, bool) else None, str(o.get("seen", ""))[:80])
    except Exception:  # noqa: BLE001
        return None


__all__ = ["Critic", "CriticVerdict", "GlanceVerdict", "PRECONDITION_STEPS", "fallback_verdict", "glance", "prechecks"]
