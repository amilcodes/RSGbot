"""CommanderPlanner: the program loop (docs/COMMANDER.md section 6).

``process_due()`` is the executive's before-cycle hook. Between decision cycles it:

1. syncs memory (CoordinateBook landmarks), checks the usage-limit latch, the budget, the global
   no-progress watchdog ([R2]) and whether a supervisor action that suspended the program made a
   material change;
2. when a (re)plan is due: inside a think pause (tick freeze in TRAINING, Esc / F3+Esc in the
   ruleset) builds the packet, picks Sonnet or Opus, asks for a program, validates and compiles it
   (with the feasibility pass), runs one repair round on validator errors, and falls back to the
   coded scheduler when that fails;
3. starts the current step: skips it when its postconditions already hold (idempotent steps), runs
   the critic for risky steps and a glance at step boundaries when the rule says so (both in the
   think pause), registers the step with the tick-rate monitor, and submits a Directive whose skill
   objective makes the gated option generator offer the step.

The arbiter (:mod:`rsg.commander.arbiter`) then issues the step's call with its guards as abort
conditions, and :meth:`CommanderPlanner.on_outcome` verifies postconditions from perception,
updates memory and the failure index, and advances or ends the program.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Sequence

from rsg.core.clock import PauseReason
from rsg.core.directive import Directive, ObjectiveSpec
from rsg.core.events import DeadlineExpired, Death, Event, FallbackTriggered, LoopDetected, PhaseChanged, ReplanForced, Respawned, StallDetected
from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.core.predicates import PredicateSpec
from rsg.core.version import TICKS_PER_SECOND
from rsg.llm.base import ContextBlock

from .advisory import ADVISORY_RULES, AWAY_SOURCES, Advisory, AdvisoryBus, at_objective, classify_reason
from .caller import CallResult, ModelCaller
from .compile import FrameGeometry, PlannedCall, StepCompiler, StepPlan, inv_count, promised_items
from .config import CommanderConfig
from .critic import PRECONDITION_STEPS, Critic, glance
from .dsl import DEFAULT_MIN_CONFIDENCE, OPS, SAFETY_OPS, Expect, Program, Step, format_args, item_members, parse_program, program_wire_schema, unavailable_ops
from .memory import CommanderMemory, StepRecord, fingerprint, quote, reason_class
from .meter import CommanderMeter
from .monitor import CommanderMonitor, PauseHealth, StepWatch, guard_holds, igt_s
from .packet import ObservationPacket, PacketBuilder, prepare_frame, encode_bgr
from .policy import EscalationPolicy
from .prompts import COMMANDER_SYSTEM, RECEIPT_RULES, phase_card_block, prefix_hash, with_tree_ops

log = logging.getLogger(__name__)

HAZARD_ABORTS = frozenset({"lava", "drop", "water"})
STALL_REPLAN_PREFIXES = ("stall level", "core.route_change: stall", "loop:")
"""Supervisor ``ReplanForced`` reasons from the anti-stall and the loop detector (``rsg/supervisor/supervisor.py``)."""
FAILURE_TRIGGERS = frozenset({"step_failed", "gate_blocked", "critic_veto", "glance_abort", "not_offered", "repair_failed", "no_progress_global", "death", "respawn", "supervisor_interrupt"})
NO_VERIFY_OPS = frozenset({"look_around", "reread", "wait", "enter_portal"})  # ops never skipped as "already holds"
OBJECTIVE_NEAR_B = 16.0
"""Blocks within which the landmark the current how-to line works at counts as 'right here' for loop / stall / repeat
advice (build_portal's frame sites lie up to about 12 b from the pool's edge)."""
ADJUSTABLE = {"goto": ("target_offset_yaw", "target_offset_blocks", "budget_extend"), "walk_bearing": ("target_offset_yaw", "target_offset_blocks", "budget_extend"), "gather": ("count", "budget_extend")}


@dataclass(frozen=True)
class Trigger:
    kind: str
    detail: str = ""
    flags: frozenset[str] = frozenset()

    def text(self) -> str:
        return f"{self.kind}" + (f"{{{self.detail}}}" if self.detail else "")


def format_args_short(params: dict[str, Any], width: int = 120) -> str:
    """``k=v`` text of a skill call's params (item ids without the namespace; None values left out; a list of actions
    as their ``do`` names), at most ``width`` characters."""
    out = []
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, dict):
            v = ",".join(f"{str(i).split(':', 1)[-1]}:{n}" for i, n in v.items())
        elif isinstance(v, (list, tuple)):
            v = "+".join(str(x.get("do", "?")) for x in v) if v and all(isinstance(x, dict) for x in v) else ",".join(map(str, v))
        elif isinstance(v, str):
            v = v.split(":", 1)[-1] if v.startswith("minecraft:") else v
        out.append(f"{k}={v}")
    text = " ".join(out)
    return text if len(text) <= width else text[: width - 3] + "..."


@dataclass
class Ticket:
    """What the arbiter issues now."""

    plan: StepPlan
    call: PlannedCall
    budget_ticks: int
    aborts: tuple[PredicateSpec, ...]
    model: str
    label: str


@dataclass
class Verdict:
    expect: Expect
    status: str  # VERIFIED | FAILED | UNKNOWN
    detail: str = ""

    def short(self) -> str:
        return f"{self.expect.clause()}: {self.status}" + (f" ({self.detail})" if self.detail else "")


@dataclass
class PlannerDeps:
    """Everything the planner touches in the run (the runner wires the real objects)."""

    registry: Any
    supervisor: Any
    world_model: Any
    executive: Any
    pause: Any
    clock: Any
    bus: Any
    coded: Any
    predicates: Any
    gates: Any = None
    knowledge: Any = None
    latch: Any = None
    f3_source: Callable[[], Any] = lambda: None
    frame_source: Callable[[], tuple[Any, float | None]] = lambda: (None, None)
    spotter: Callable[[], Any] = lambda: None
    vfov_deg: float = 70.0
    operator_paused: Callable[[], bool] = lambda: False  # the operator pause (pixel bodies): no decisions against a frozen game


class CommanderPlanner:
    def __init__(self, cfg: CommanderConfig, deps: PlannerDeps, caller: ModelCaller) -> None:
        from .packet import PacketContext, phase_items_from_table

        self.cfg = cfg
        self.d = deps
        self.caller = caller
        self.meter: CommanderMeter = caller.meter
        self.memory = CommanderMemory(goal=cfg.segment_goal)
        self.compiler = StepCompiler(
            deps.registry,
            self.memory,
            predicates=deps.predicates,
            gates=deps.gates,
            retreat_hp=lambda: float(getattr(deps.supervisor.policy_in_force, "retreat_health_hp", 10.0)),
            directive=deps.supervisor.directive,
        )
        self.monitor = CommanderMonitor(cfg.checkin, on_glance=self._on_glance if cfg.glance is not None and cfg.checkin.enabled else None)
        self.monitor.glance_budget_ok = lambda: self.meter.allow("glance")[0] and not (deps.latch is not None and deps.latch.tripped)
        self.monitor.register(deps.predicates)
        phases = getattr(deps.knowledge, "phases", None)
        self.builder = PacketBuilder(
            PacketContext(
                segment=cfg.segment_goal[:60],
                f3=deps.f3_source,
                frame=deps.frame_source,
                spotter=deps.spotter,
                offered=self._offered_names,
                min_confidence=self._min_confidence,
                phase_items=phase_items_from_table(phases),
                segment_items=tuple(cfg.segment_items),
                budget_line=self.meter.line,
                vfov_deg=deps.vfov_deg,
                igt_budget_s=cfg.igt_budget_s,
            ),
            image_width=cfg.image_width,
            max_frame_age_s=cfg.frame_max_age_s,
            marks=cfg.marks,
        )
        self.policy = EscalationPolicy(enabled=cfg.escalation is not None, phase_start=cfg.escalate_on_phase_start)
        self.critic = Critic(caller)
        self.pause_health = PauseHealth(max_leaks=cfg.pause_health.max_leaks)
        self.tree: Any = None  # the objective-tree hook (flag cfg.objective_tree), set below
        self.system = COMMANDER_SYSTEM
        self.schema = program_wire_schema(cfg.wire_form)
        self.prefix_sha = prefix_hash(COMMANDER_SYSTEM)
        # program state
        self.program: Program | None = None
        self.program_no = 0
        self.program_role = "commander"
        self.plans: list[StepPlan] = []
        self.idx = 0
        self.call_idx = 0
        self.step_started = False
        self.issued_call_id: str | None = None
        self.ticks_used = 0
        self.reissues = 0
        self.adjusts = 0
        self.reviewed: set[str] = set()
        self.vetoes: dict[str, int] = {}
        self.verify_pending: tuple[tuple[Expect, ...], StepPlan] | None = None
        self.step_coords: set[str] = set()
        self.submitted_epoch: int | None = None
        self.not_offered = 0
        self.geom: FrameGeometry | None = None
        # control state
        self.replan: Trigger | None = Trigger("start")
        self.mode = "commander"  # commander | coded_rest
        self.coded_once = False
        self.coded_left = 0
        self.backoff_left = 0
        self.consecutive_failures = 0
        self.infra: str | None = None
        self.fallback: str | None = None
        self.coded_calls: dict[str, dict[str, Any]] = {}  # call_id -> what a coded pick in the model's place ran (reported with its result)
        self.suspended_at: tuple[float, float, float, float | None, str | None] | None = None
        # guarded control: a stall / loop replan that arrived while the running call was making measured progress;
        # applied when the call ends (``stall_spare_progress_s``). (trigger, stall?) -- a stall one only if it still stands
        self.deferred_interrupt: tuple[Trigger, bool] | None = None
        self.firsts: dict[str, bool] = {}
        self.progress_mark: tuple[Any, ...] | None = None
        self.progress_igt = 0.0
        self.programs_since_progress = 0
        self.no_progress_fired = 0
        self.last_ops: list[str] = []
        self._in_think = False
        self._glance_tasks: set[asyncio.Task[Any]] = set()
        self.stats: dict[str, Any] = {
            "programs": 0, "steps": 0, "verified": 0, "failed": 0, "skipped": 0, "replans_by_trigger": {}, "glances": 0, "glance_verdicts": {},
            "aborts_by_source": {}, "critic": {"approve": 0, "veto": 0, "precondition": 0, "fallback": 0}, "repairs": 0, "invalid_programs": 0,
            "coded_decisions": 0, "commander_decisions": 0, "wire_form": cfg.wire_form, "guard_trips": [],
        }
        # perception-only spatial memory (flag cfg.spatial_memory, default off): rsg/commander/spatial_hook.py
        self.spatial: Any = None
        if getattr(cfg, "spatial_memory", False):
            from .spatial_hook import SpatialHook

            self.spatial = SpatialHook(cfg.spatial, spotter=deps.spotter, out_dir=lambda: self.caller.out_dir, line=self.line)
            self.spatial.objective_near = self._objective_here
            self.builder.ctx.map_text = self.spatial.map_text
        # the progression context (flag cfg.progression_context, default off): rsg/commander/progression.py, NEXT block,
        # auto-landmarks and the phase card trimmed to the current milestone (shared with the Direct policy)
        self.progression: Any = None
        if getattr(cfg, "objective_tree", False):
            # the objective tree (flag cfg.objective_tree, default off; docs/OBJECTIVE_TREE.md): wraps the progression hook,
            # a TREE block in NEXT's slot, the TREE OPS prompt section and the `tree` answer field (both policies)
            from rsg.knowledge.foods import food_points

            from .tree_hook import TreeHook

            foods = getattr(deps.knowledge, "foods", None)
            # the run's goal graph (the supervisor's FactBase), not GoalGraph.default() over the global settings (cleanup B-8)
            self.tree = TreeHook(food_points=lambda inv: food_points(inv, foods), graph=getattr(deps.knowledge, "graph", None), out_dir=lambda: self.caller.out_dir, jsonl=self.caller.jsonl, root_title=cfg.segment_goal, line=self.line)
            self.tree.deadlines = cfg.tree_deadlines
            self.progression = self.tree
            self.builder.ctx.next_text = self.tree.next_text
            self.builder.ctx.next_name = "TREE"
            self.system = with_tree_ops(COMMANDER_SYSTEM)
            self.schema = program_wire_schema(cfg.wire_form, tree=True)
            self.prefix_sha = prefix_hash(self.system)
        elif getattr(cfg, "progression_context", False):
            from rsg.knowledge.foods import food_points

            from .progression import ProgressionHook

            foods = getattr(deps.knowledge, "foods", None)
            self.progression = ProgressionHook(food_points=lambda inv: food_points(inv, foods))
            self.builder.ctx.next_text = self.progression.next_text
        bus = deps.bus
        if bus is not None:
            for et in (PhaseChanged, Death, Respawned, ReplanForced, LoopDetected, StallDetected):
                bus.subscribe(self._on_event, et)
            if self.tree is not None:
                for et in (DeadlineExpired, FallbackTriggered, PhaseChanged):
                    bus.subscribe(self.tree.on_event, et)
        # advisory control (flag cfg.control, default "guarded"; docs/ADVISORY_CONTROL.md, rsg/commander/advisory.py): the
        # mechanisms below report to the model as ADVISORIES instead of overriding it; actions yield instead of being cut
        self.advisor: AdvisoryBus | None = None
        self._insist = False  # inside the CHECK round: soft feasibility findings do not block this answer
        self._soft: list[str] = []  # soft findings of the last compile (advisory mode)
        self.critic_objected: dict[str, str] = {}  # step key -> the critic's objection (advisory: re-issuing it runs it)
        self._sentinel_seen: tuple[tuple[int, str], float] | None = None  # SUBSYSTEMS: (the last note seen, IGT first seen)
        if getattr(cfg, "control", "guarded") == "advisory":
            self.advisor = AdvisoryBus(cfg.advisory, now=self._igt_now, on_urgent=self._on_urgent, record=self.caller.jsonl)
            self.compiler.allow_reflex = True
            if bus is not None:
                bus.subscribe(self._on_fallback_event, FallbackTriggered)
            self._advisory_prompt()
        # the early-game study (docs/STUDY_EARLY_GAME.md; every flag OFF by default: then all of this is inert)
        self.study: frozenset[str] = cfg.study_flags()
        self.receipts: Any = None  # R1 ReceiptSink (rsg/skills/receipt.py), installed in ctx.extras by the wiring
        self.last_receipt: Any = None  # the reconciled receipt of the last outcome of the running step / item
        self._verify_receipt: Any = None  # the receipt of a step waiting for its verify re-read
        self.requests: Any = None  # R2 RequestStore (rsg/skills/request.py), installed in ctx.extras by the wiring
        if self.study:
            from rsg.skills.receipt import ReceiptSink

            self.receipts = ReceiptSink()
        if "resumable_skills" in self.study:
            from rsg.skills.request import RequestStore, ResumeSettings

            self.requests = RequestStore(ResumeSettings(**cfg.resume.model_dump()))
        self.stuck: Any = None  # R6 StuckLayers (rsg/commander/stuck.py): reports named layers, never acts
        self._stuck_codes: list[str] = []  # codes raised while the current call ran (into its receipt)
        if "layered_stuck" in self.study:
            from .stuck import StuckLayers

            self.stuck = StuckLayers(cfg.stuck, emit=self._on_stuck)
            self.monitor.stuck = self.stuck
        if "progress_stop" in self.study:
            # R3: gather / mine_down stop on progress inside the skill; their count guard is only a hang net
            self.compiler.progress_stop = True
            self.compiler.hang_net_s = cfg.progress.hang_net_s
        self._study_prompt()

    # -- advisory control -----------------------------------------------------------------------------------------
    def _igt_now(self) -> float:
        v = self.view()
        return igt_s(v) if v is not None else 0.0

    def _advisory_prompt(self) -> None:
        """Append the ADVISORY CONTROL section to the system prompt (idempotent; the subclasses call it after they
        set their own prompt)."""
        if self.advisor is None or ADVISORY_RULES[:60] in self.system:
            return
        self.system = self.system + "\n\n" + ADVISORY_RULES
        self.prefix_sha = prefix_hash(self.system)

    def _route_guide_prompt(self) -> None:
        """Append the ROUTE GUIDE (``commander.route_guide``; idempotent; the subclasses call it after they set their prompt)."""
        if not self.cfg.route_guide:
            return
        from rsg.knowledge.progression import route_guide_text

        text = route_guide_text()
        if text[:60] in self.system:
            return
        self.system = self.system + "\n\n" + text
        self.prefix_sha = prefix_hash(self.system)

    def _study_prompt(self) -> None:
        """Append the study's prompt sections that are on (idempotent; the subclasses call it after they set their own
        prompt). Nothing with the flags off."""
        text = self.system
        if "progress_stop" in self.study:
            # R3: the ops reference names the hang net, and Direct v2's gather default budget is the op's maximum
            text = text.replace("default guards no_progress(20s,1b)", f"default guards no_progress({self.cfg.progress.hang_net_s:g}s,1b) (a hang net only: it stops by itself on progress)")
            text = text.replace("gather's default budget here is 20 s (budget_s= up to its max).", f"gather's default budget here is its maximum ({OPS['gather'].budget[1]:g} s): it stops on progress (count met, {self.cfg.progress.fruitless_max} fruitless routes in a row, a break budget), not on a clock.")
        if "coded_results" in self.study and RECEIPT_RULES[:40] not in text:
            text = text + "\n\n" + RECEIPT_RULES
        if text != self.system:
            self.system = text
            self.prefix_sha = prefix_hash(self.system)

    def _take_receipt(self, outcome: Outcome) -> Any:
        """R1: the skill's receipt for this outcome (reconciled with it), or one made from the outcome; logged as a
        ``{"kind": "receipt"}`` row of commander.jsonl. None with every study flag off."""
        if self.receipts is None:
            return None
        from rsg.skills.receipt import Receipt

        r = self.receipts.take(outcome.call_id)
        r = r.reconcile(outcome) if r is not None else Receipt.from_outcome(outcome)
        if self.stuck is not None:
            import dataclasses

            v = self.view()
            plan = getattr(self, "plan", None)
            op = getattr(getattr(plan, "step", None), "op", "") if not callable(plan) else ""
            self.stuck.on_receipt(r, op=op or r.skill, igt_s=igt_s(v) if v is not None else None)
            if self._stuck_codes:
                r = dataclasses.replace(r, stuck=tuple(dict.fromkeys((*r.stuck, *self._stuck_codes))))
                self._stuck_codes = []
        self.last_receipt = r
        self.caller.jsonl(r.row())
        return r

    def _on_stuck(self, rep: Any) -> None:
        """R6: a layer fired. Logged always; in advisory control posted as the layer's one advisory; in guarded control
        it only rides on the next receipt (nothing acts on it)."""
        self.caller.jsonl(rep.row())
        self.line("STUCK", rep.text()[:300])
        self._stuck_codes.append(rep.code)
        if self.advisor is not None:
            sev = "warn" if rep.layer != "L5" or (self.stuck is not None and self.stuck.l5_count <= 1) else "info"
            ev = ", ".join(f"{k} {v}" for k, v in list(rep.numbers.items())[:4])
            self.advise(Advisory(f"stuck:{rep.layer}", f"stuck:{rep.layer}", sev, f"{rep.code}: {rep.what}"[:300], why=f"layered stuck detection, layer {rep.layer}", options=rep.options, evidence=ev[:200]))

    def _receipt_text(self, width: int = 240) -> str:
        r = self.last_receipt
        if "coded_results" not in self.study or r is None or (r.code == "OK" and not r.measures):
            return ""  # an OK without numbers says nothing the outcome word does not
        return r.text(width)

    def advise(self, adv: Advisory) -> bool:
        """Post an advisory (advisory control only); True when it is new or escalated. A detector's advice to go
        somewhere else is worded for the objective's target when it is right here (:func:`advisory.at_objective`)."""
        if self.advisor is None:
            return False
        if adv.source in AWAY_SOURCES:
            here = self._objective_here()
            if here is not None:
                adv = at_objective(adv, *here)
        if self.stuck is not None and not adv.source.startswith("stuck:"):
            from .stuck import layer_of_advisory

            layer = layer_of_advisory(adv.source, adv.key, adv.what)
            if layer is not None:
                # R6: the old detectors' findings are keyed to their layer: one line per layer, not four overlapping
                adv.source, adv.key = f"stuck:{layer} {adv.source}", f"stuck:{layer}"
        fresh = self.advisor.post(adv)
        if fresh:
            self.line("ADVISE", f"[{adv.severity}] {adv.source}: {adv.what}"[:300] + (f" (code did: {adv.acted})" if adv.acted else ""))
        return fresh

    def _objective_here(self) -> tuple[str, str, float] | None:
        """(landmark id, kind, blocks away) of the landmark the current how-to line works at, when it lies within
        :data:`OBJECTIVE_NEAR_B` blocks (the progression / tree hook's ``objective_landmark``); else None."""
        hook = self.progression
        if hook is None or not hasattr(hook, "objective_landmark"):
            return None
        try:
            v = self.view()
            p = v.position.value_or_none() if v is not None and v.position.known else None
            if p is None:
                return None
            lm = hook.objective_landmark(self.memory, (p.x, p.z), OBJECTIVE_NEAR_B)
            return None if lm is None else (lm.lid, lm.kind, math.hypot(lm.x - p.x, lm.z - p.z))
        except Exception:  # noqa: BLE001 - advice wording only: never break a cycle
            return None

    def resolve_advice(self, key: str) -> None:
        """Resolve a detector's advisory by its own key. With ``layered_stuck`` the old detectors' advisories live under
        their layer key (:meth:`advise`), so the layer's line is resolved too: the progress that clears the watchdog
        clears ``stuck:L5``."""
        if self.advisor is None:
            return
        self.advisor.resolve(key)
        if self.stuck is not None:
            from .stuck import layer_of_advisory

            layer = layer_of_advisory(key, key)
            if layer is not None:
                self.advisor.resolve(f"stuck:{layer}")

    def _on_urgent(self, adv: Advisory) -> None:
        """An advisory at or above ``advisory.yield_severity``: the running action hands control back (YIELDED, not
        failed) and the model decides next with the advisory in front of it. Nothing is substituted for its choice."""
        if self.mode != "commander" or self.infra is not None or self._in_think:
            return  # inside a decision the model is about to see the block anyway
        if self.plan is None and self.issued_call_id is None and not getattr(self, "queue", None):
            return  # nothing running or queued: the next decision shows it
        self.request_replan(Trigger("advisory", f"[{adv.severity}] {adv.source}: {adv.what}"[:400]))

    def _takeover(self, n: int, why: str, *, source: str = "failure_index", key: str | None = None) -> None:
        """A circuit breaker that hands decisions to the coded scheduler (guarded) or reports to the model (advisory)."""
        if self.advisor is None:
            self.coded_left = max(self.coded_left, n)
            self.line("FALLBACK", f"coded takes {self.coded_left} decisions: {why}")
            return
        self.advise(Advisory(source, key or f"{source}:{why[:40]}", "warn", why, why="in guarded control the coded scheduler would take over here", options=("change the approach: another target, tool, place or skill", "do not repeat the same call unchanged")))

    # -- coded picks in the model's place: reported with their result (2026-10-08 [early-fixes] FIX-3) ----------------
    def note_coded_issued(self, call: Any, want: str, rationale: str, view: Any) -> None:
        """The arbiter issued ``call`` from the coded scheduler in the model's place (``want``: why)."""
        self.coded_calls[call.call_id] = {"skill": call.skill, "params": dict(call.params), "why": want, "rationale": rationale, "before": self._coded_state(view)}
        for k in list(self.coded_calls)[:-8]:
            del self.coded_calls[k]

    def note_coded_outcome(self, outcome: Outcome, view: Any) -> None:
        """A coded pick's outcome: one line the model reads in its next packet (pre-existing gap: in guarded control the
        model never heard what the coded scheduler ran for it, e.g. a 500 s exit-gate kit that wore out the pickaxe)."""
        rec = self.coded_calls.pop(outcome.call_id, None)
        if rec is None:
            return
        args = format_args_short(rec["params"])
        res = outcome.status.name + (f" ({outcome.reason})" if outcome.reason and outcome.reason != "core.ok" else "")
        detail = str(getattr(outcome, "detail", "") or "")
        eff = self._coded_effects(rec["before"], self._coded_state(view))
        why = str(rec["why"]).split(":", 1)[0]
        line = f"CODED in your place ({why}): {rec['skill']} {args} -> {res}" + (f" [{quote(detail, 160)}]" if detail and outcome.status is not OutcomeStatus.SUCCEEDED else "") + f" | {eff}"
        bound = rec["rationale"].split("covering for the model", 1)
        if len(bound) == 2 and ":" in bound[1]:
            line += f" | bounded: {bound[1].split(':', 1)[1].strip()[:160]}"
        self.stats["coded_reports"] = self.stats.get("coded_reports", 0) + 1
        self.line("CODED", line[:600])
        self._report_coded(line[:500], rec, outcome, view)

    def _report_coded(self, line: str, rec: dict[str, Any], outcome: Outcome, view: Any) -> None:
        """Commander: a step record in the MEMORY block's step log (the Direct policies override)."""
        st = rec["before"]
        used = max(0.0, igt_s(view) - float(st.get("igt", igt_s(view))))
        self.memory.log_step(StepRecord(self.program_no, self.idx, "CODED", f"{rec['skill']} {format_args_short(rec['params'])}"[:80], outcome.status.name, outcome.reason[:60] if outcome.reason != "core.ok" else "", used, "", line.split(" | ", 1)[-1][:200]))

    def _coded_state(self, view: Any) -> dict[str, Any]:
        """IGT and held counts (the verified inventory, else the hotbar) for a coded call's effects."""
        st: dict[str, Any] = {"igt": igt_s(view)}
        inv: dict[str, int] = {}
        try:
            if view.inventory.known:
                for (item, _v), n in view.inventory.counts().items():
                    inv[item] = inv.get(item, 0) + n
            else:
                hud = view.hud.value_or_none() if view.hud.known else None
                for s in getattr(hud, "hotbar", ()) or ():
                    if s.stack is not None:
                        inv[s.stack.item] = inv.get(s.stack.item, 0) + s.stack.count
        except Exception:  # noqa: BLE001 - a report must never break the cycle
            pass
        st["inv"] = inv
        return st

    @staticmethod
    def _coded_effects(a: dict[str, Any], b: dict[str, Any]) -> str:
        ia, ib = a.get("inv") or {}, b.get("inv") or {}
        d = {k.split(":", 1)[-1]: ib.get(k, 0) - ia.get(k, 0) for k in sorted(set(ia) | set(ib)) if ib.get(k, 0) != ia.get(k, 0)}
        inv = ("inventory " + ", ".join(f"{k} {v:+d}" for k, v in d.items())) if d else "inventory unchanged"
        return f"{inv}; {max(0.0, float(b.get('igt', 0.0)) - float(a.get('igt', 0.0))):.1f}s IGT"

    def advisories_block(self, view: Any) -> ContextBlock | None:
        if self.advisor is None:
            return None
        return ContextBlock(name="ADVISORIES", text=self.advisor.block_text(self._subsystems(view)))

    def _with_advisories(self, packet: ObservationPacket, view: Any) -> ObservationPacket:
        """The ADVISORIES block, just before TRIGGER (advisory control only)."""
        b = self.advisories_block(view)
        if b is not None:
            i = next((k for k, x in enumerate(packet.blocks) if x.name == "TRIGGER"), len(packet.blocks))
            packet.blocks.insert(i, b)
        return packet

    def _subsystems(self, view: Any) -> str:
        """One line: what each subsystem currently thinks."""
        bits: list[str] = []
        try:
            hz = view.hazards.value_or_none() if view is not None and view.hazards.known else None
            near = sorted((h for h in hz or () if h.distance_est is not None), key=lambda h: h.distance_est)[:2]
            bits.append("hazards: " + (", ".join(f"{getattr(h.kind, 'value', h.kind)} {h.distance_est:.1f}b" for h in near) or "none seen"))
        except Exception:  # noqa: BLE001
            bits.append("hazards: unknown")
        now = igt_s(view) if view is not None else 0.0
        sen = getattr(self.d.executive, "sentinel", None)
        if sen is not None:
            # the sentinel's last note with its age; after advisory.expiry_s it is old news ("quiet for"): a stale
            # "DANGER lava_ahead" (poppies) was quoted for the rest of an attempt (DEBT 22:30 [advisory-replay-opus])
            notes = list(getattr(sen, "notes", ()) or ())
            if not notes:
                bits.append("sentinel: quiet")
            else:
                mark = (len(notes), notes[-1])
                if self._sentinel_seen is None or self._sentinel_seen[0] != mark:
                    self._sentinel_seen = (mark, now)
                age = max(0.0, now - self._sentinel_seen[1])
                if age > float(self.cfg.advisory.expiry_s):
                    bits.append(f"sentinel: quiet for {age:.0f}s")
                else:
                    bits.append(f"sentinel ({age:.0f}s ago): " + quote(notes[-1], 80))
        bits.append(f"progress watchdog: last objective progress {max(0.0, now - self.progress_igt):.0f}s ago (reports at {self.cfg.no_progress_igt_s:.0f}s)")
        if self.spatial is not None:
            bits.append(f"spatial: {self.spatial.loop_replans} loop warnings")
        rows = [f"{n} {r.ok}/{r.ok + r.failed}" for n, r in sorted(self.memory.skills.items(), key=lambda t: -t[1].failed)[:3] if r.failed]
        bits.append("skill record: " + ("; ".join(rows) if rows else "no failures"))
        crit = self.stats.get("critic", {})
        if any(crit.values()):
            bits.append(f"critic: {crit.get('approve', 0)} approve / {crit.get('veto', 0)} object")
        return " | ".join(bits)

    def _advise_event(self, ev: Event) -> None:
        if isinstance(ev, ReplanForced):
            adv = classify_reason(str(getattr(ev, "reason", "")))
        elif isinstance(ev, StallDetected):
            lvl = int(getattr(ev, "level", 1))
            adv = Advisory("supervisor.stall", "stall", "info" if lvl <= 1 else "warn", f"level {lvl}: no ledger progress for {getattr(ev, 'seconds_without_progress', 0):.0f}s in {getattr(ev, 'phase', '?')}", why="the phase's stall window passed without ledger progress", options=("change the approach or the place",))
        else:  # LoopDetected
            adv = Advisory("supervisor.loop", "loop", "warn", f"{getattr(ev, 'skill', '')} failed {getattr(ev, 'failures', '?')}x: {str(getattr(ev, 'detail', ''))[:200]}", why="the same call keeps failing", options=("do not repeat it unchanged", "change target, tool or place"))
        self.advise(adv)

    def _on_fallback_event(self, ev: Event) -> None:
        try:
            fid = str(getattr(ev, "fallback_id", ""))
            self.advise(Advisory("supervisor.clock", f"fallback:{fid}", "warn", f"{fid}: {str(getattr(ev, 'reason', ''))[:220]}", why="a milestone deadline of the phase table expired (in guarded control its skill is forced only when it can run)", options=("its skill is offered as an option; take it, or keep your plan if it is on pace",)))
        except Exception:  # noqa: BLE001 - an event handler never breaks the bus
            log.exception("advisory fallback handler failed")

    def advise_options(self, view: Any, options: Any, screened: Any) -> None:
        """The coded safety screen's view of this cycle, as advisories (CommanderArbiter, advisory control): every
        forced option (supervisor fallbacks, invariant actions, alarm reflexes, situational reflexes) and the safety
        rule that would fire. Nothing is chosen for the model."""
        if self.advisor is None:
            return
        floor = 50.0
        pending = {}
        try:
            for a in self.d.supervisor.actions.pending():
                pending.setdefault(a.skill, a)
        except Exception:  # noqa: BLE001
            pending = {}
        from .advisory import ALARM_OPTIONS, options_for_skill

        for o in getattr(options, "offered", ()):
            if o.score is None or o.score < floor:
                continue
            a = pending.get(o.skill)
            if a is not None:
                src = getattr(a.source, "value", str(a.source))
                key = f"{src}:{a.source_id}" if src != "alarm" else f"alarm:{a.source_id}"
                sev = "high" if src in ("alarm", "death") or bool(getattr(a, "preempt", False)) else "warn"
                opts = ALARM_OPTIONS.get(a.source_id, ()) + options_for_skill(o.skill) if src == "alarm" else options_for_skill(o.skill)
                self.advise(Advisory(src if src != "fallback" else "supervisor.clock", key, sev, f"{a.source_id} recommends {o.skill}: {a.reason}"[:300], why="in guarded control this would be forced over your choice", options=tuple(dict.fromkeys(opts))[:3]))
            else:
                hud = None
                try:
                    hud = view.hud.value_or_none()
                except Exception:  # noqa: BLE001
                    pass
                ev = f"health {getattr(hud, 'health', '?')}, air {getattr(hud, 'air', '?')}, food {getattr(hud, 'hunger', '?')}" if hud is not None else ""
                self.advise(Advisory("situation", f"situation:{o.skill}", "high", f"the reading calls for {o.skill} (score {o.score:g})", why="a situational reflex (in guarded control the coded screen runs it)", options=options_for_skill(o.skill), evidence=ev))
        d = getattr(screened, "draft", None)
        tier = getattr(d, "tier", None) if d is not None else None
        if d is not None and str(tier) == "safety" and d.call is not None:
            rule = str(d.rationale or "").split(":", 1)[0]
            sev = {"on_fire": "high", "creeper_near": "high", "hostile_attack": "warn", "low_health": "warn", "hungry": "info"}.get(rule, "warn")
            self.advise(Advisory("safety_screen", f"safety:{rule}", sev, f"safety rule {d.rationale}: would pick {d.call.skill}"[:300], why="the coded safety screen's rule holds on this view", options=options_for_skill(d.call.skill)))

    def interlock_allows_sentinel(self, threat: str, view: Any) -> bool:
        """The executive's sentinel hook asks before a first aid (advisory control): only an enabled class C interlock
        lets it run; either way the model hears about it."""
        if self.advisor is None:
            return True
        from .advisory import interlock_for_threat

        il = interlock_for_threat(self.cfg.advisory, threat)
        if il is None:
            return False
        st = self.advisor.stats["interlocks"]
        st[il.name] = st.get(il.name, 0) + 1
        self.advise(Advisory("interlock", f"interlock:{il.name}", "high", f"{il.name}: {il.summary}", acted=f"the sentinel ran its first aid for {threat}", why="a class C last-resort interlock (flag advisory.interlocks)"))
        return True

    def _soft_errors(self, errs: Sequence[str]) -> list[str]:
        """Advisory control: split feasibility findings into hard ones (returned) and soft ones (kept in ``_soft``;
        reported in a CHECK turn, run when the model repeats them). Gates stay hard."""
        if self.advisor is None or not self.cfg.advisory.check_turns:
            return list(errs)
        hard = []
        for e in errs:
            body = e.split(": ", 1)[1] if ": " in e and e.split(": ", 1)[0].startswith(("actions[", "steps[", "plan[")) else e
            if body.startswith(("precondition:", "avoid:")):
                self._soft.append(e)
            else:
                hard.append(e)
        return hard

    def _check_errors(self) -> list[str]:
        """The CHECK findings that block this answer (none in the CHECK round itself: the model repeated them)."""
        soft, self._soft = self._soft, []
        if not soft:
            return []
        if self._insist:
            assert self.advisor is not None
            self.advisor.stats["insisted"] += 1
            self.advise(Advisory("check", f"check:{soft[0][:40]}", "info", "ran despite: " + "; ".join(soft)[:260], why="you repeated the actions after the CHECK"))
            return []
        assert self.advisor is not None
        self.advisor.stats["checks"] += 1
        return ["CHECK " + e for e in soft]

    # -- small helpers ------------------------------------------------------------------------------------------
    def view(self) -> Any:
        return self.d.world_model.latest()

    def line(self, tag: str, text: str) -> None:
        self.caller.line(tag, text)

    def _min_confidence(self) -> float:
        try:
            return float(self.d.supervisor.policy_in_force.min_perception_confidence)
        except Exception:  # noqa: BLE001 - no supervisor (replay, tests): the core default
            return DEFAULT_MIN_CONFIDENCE

    def _offered_names(self) -> list[str]:
        os_ = getattr(self.d.executive, "last_option_set", None)
        ex = self.d.executive
        if (os_ is None or os_.stage_epoch != self.d.supervisor.stage_epoch) and hasattr(ex, "_generate"):
            try:
                os_ = ex._generate(self.view(), ())  # the option set the next decision would see
            except Exception:  # noqa: BLE001
                os_ = None
        if os_ is None:
            return []
        try:
            return [o.skill for o in os_.offered if not o.skill.startswith(("motor.", "reflex."))]
        except Exception:  # noqa: BLE001
            return []

    def _count(self, key: str, sub: str) -> None:
        d = self.stats[key]
        d[sub] = d.get(sub, 0) + 1

    @property
    def plan(self) -> StepPlan | None:
        return self.plans[self.idx] if self.program is not None and 0 <= self.idx < len(self.plans) else None

    def request_replan(self, trigger: Trigger) -> None:
        """Ask for a new program at the next before-cycle (the current step is interrupted)."""
        self.replan = trigger if self.replan is None else Trigger(trigger.kind, trigger.detail, self.replan.flags | trigger.flags)
        p = self.plan
        if p is not None and self.issued_call_id is not None:
            self.monitor.interrupt(p.uid, f"replan:{trigger.kind}")

    def _on_event(self, ev: Event) -> None:
        try:
            if isinstance(ev, PhaseChanged):
                self._end_program("phase_change")
                self.policy.opus_verified_in_phase = False
                self.request_replan(Trigger("phase_change", f"{ev.old} -> {ev.new}", frozenset({"phase_change"})))
            elif isinstance(ev, Death):
                if self.requests is not None:
                    self.requests.close_all("death")  # R2: nothing an open request learned still holds
                if self.spatial is not None:
                    self.spatial.on_death(str(getattr(ev, "cause", "") or ""))
                if self.tree is not None:
                    v = self.view()
                    self.tree.on_death(None if v is None else igt_s(v), str(getattr(ev, "cause", "") or ""))
                elif self.progression is not None:  # a fast respawn can fall between two packets: clear sticky progress here too
                    v = self.view()
                    self.progression.on_death(None if v is None else igt_s(v))
                self._end_program("death")
                self.request_replan(Trigger("death", str(getattr(ev, "cause", ""))[:80], frozenset({"death"})))
            elif isinstance(ev, Respawned):
                if self.requests is not None:
                    self.requests.close_all("respawn")
                self.request_replan(Trigger("respawn", "", frozenset({"death"})))
            elif isinstance(ev, ReplanForced):
                reason = str(getattr(ev, "reason", ""))
                if not reason.startswith("no option to run"):  # our own NO_OPTION cycles are handled here
                    if self.advisor is not None:
                        self._advise_event(ev)  # advisory control: reported; yields the running action only when severe enough
                    elif reason.startswith(STALL_REPLAN_PREFIXES):
                        self._stall_interrupt(Trigger("supervisor_interrupt", f"replan forced: {reason[:120]}"), stall=not reason.startswith("loop:"))
                    else:
                        self.request_replan(Trigger("supervisor_interrupt", f"replan forced: {reason[:120]}"))
            elif isinstance(ev, (LoopDetected, StallDetected)):
                if self.advisor is not None:
                    self._advise_event(ev)
                else:
                    self._stall_interrupt(Trigger("supervisor_interrupt", f"{ev.kind}: {str(getattr(ev, 'skill', '') or getattr(ev, 'detail', ''))[:120]}"), stall=isinstance(ev, StallDetected))
        except Exception:  # noqa: BLE001 - an event handler never breaks the bus
            log.exception("commander event handler failed")

    def running_progress(self, call_id: str | None = None) -> str | None:
        """Guarded control: what the running call (ours: ``call_id`` must be the issued one) measurably achieved in the
        last ``stall_spare_progress_s`` IGT seconds, or None (also when the window is 0). The executive asks before a
        supervisor loop cancel; :meth:`_stall_interrupt` before a stall / loop replan."""
        w = float(getattr(self.cfg, "stall_spare_progress_s", 0.0) or 0.0)
        if w <= 0 or self.issued_call_id is None or (call_id is not None and call_id != self.issued_call_id) or self.plan is None:
            return None
        v = self.view()
        return None if v is None else self.monitor.recent_progress(v, w)

    def _stall_interrupt(self, trigger: Trigger, *, stall: bool) -> None:
        """Guarded control: a stall / loop replan interrupts the running call only when it made no measured progress
        (a block broken, an item gained, >= 3 b moved) in the last ``stall_spare_progress_s``; otherwise it waits for the
        call to end (:meth:`_cycle_view`), and a stall one is dropped if ledger progress cleared the stall meanwhile."""
        why = self.running_progress()
        if why is None:
            self.request_replan(trigger)
            return
        self.deferred_interrupt = (trigger, stall and (self.deferred_interrupt is None or self.deferred_interrupt[1]))
        spared = self.stats.setdefault("stall_spared", {})  # only present once something was spared (summaries unchanged otherwise)
        k = "stall" if stall else "loop"
        spared[k] = spared.get(k, 0) + 1
        self.line("STALL", f"running call kept ({why} in the last {self.cfg.stall_spare_progress_s:g}s); after it: {trigger.detail[:160]}")

    def _stall_stands(self) -> bool:
        try:
            return int(self.d.supervisor.stall.expiries) > 0
        except Exception:  # noqa: BLE001 - no supervisor (replay, tests): keep the replan
            return True

    # -- the think pause -----------------------------------------------------------------------------------------
    @contextlib.asynccontextmanager
    async def _think(self, where: str) -> AsyncIterator[None]:
        if self._in_think:
            yield
            return
        ex = self.d.executive
        cm = ex.think_between_cycles(PauseReason.THINK_ARBITER) if hasattr(ex, "think_between_cycles") else self.d.pause.think(PauseReason.THINK_ARBITER)
        t0 = time.monotonic()
        self._in_think = True
        try:
            async with cm:
                yield
        finally:
            self._in_think = False
            self.meter.add_think(time.monotonic() - t0)
        if self.cfg.pause_health.enabled and not getattr(ex, "_alarm_paused", False):
            ok = await self.pause_health.after_think(self.d.pause, self.d.clock, where=where)
            if self.pause_health.events and self.pause_health.events[-1].startswith("PAUSE_LEAK"):
                self.line("PAUSE", f"{self.pause_health.events[-1]} (leaks {self.pause_health.leaks}); glances off for the rest of the attempt")
                self.monitor.on_glance = None
            if not ok:
                self._infra("pause_leak", f"{self.pause_health.leaks} think pauses did not resume")

    def _infra(self, kind: str, detail: str) -> None:
        if self.infra is not None:
            return
        self.infra = kind
        self.mode = "coded_rest"
        self.line("FALLBACK", f"infra:{kind}: {detail}")
        try:
            from rsg.core.records import AttemptOutcome

            self.d.supervisor.set_terminal(AttemptOutcome.NOT_CONFIGURED, f"infra:{kind}: {detail}"[:500])
        except Exception:  # noqa: BLE001
            log.exception("could not end the attempt for infra:%s", kind)

    # -- per-cycle bookkeeping -------------------------------------------------------------------------------------
    def _tick(self, view: Any) -> None:
        now = igt_s(view)
        try:
            self.memory.sync_coords(view.coords.entries, now)
        except Exception:  # noqa: BLE001
            pass
        if self.progression is not None:
            self.progression.observe(view, self._f3_value(), self.memory)  # auto-landmarks every cycle (never raises)
        dim = None
        try:
            d = view.dimension.value_or_none()
            dim = getattr(d, "value", None)
        except Exception:  # noqa: BLE001
            pass
        if dim == "minecraft:the_nether":
            self.firsts["nether"] = True
        elif dim == "minecraft:the_end":
            self.firsts["end"] = True
        latch = self.d.latch
        if latch is not None and latch.tripped and self.mode != "coded_rest":
            if self.cfg.end_on_usage_limit:
                self._infra("usage_limit", f"{latch.role}: {latch.detail}"[:200])
            else:
                self.mode = "coded_rest"
                self.fallback = "usage_limit"
                self.line("FALLBACK", f"coded: usage limit (role {latch.role})")
        if self.meter.level() >= 1.0 and self.mode != "coded_rest":
            if self.advisor is not None:
                # advisory control: the cap is infrastructure (class D) and stays; coded play in the model's place does not
                self._infra("budget", f"shadow budget spent: {self.meter.line()}"[:200])
            else:
                self.mode = "coded_rest"
                self.fallback = "budget_exhausted"
                self.line("FALLBACK", f"coded for the rest of the attempt: {self.meter.line()}")
        # [R2] global no-progress watchdog: milestones + exit-gate have/need
        mark = self._progress_mark(view)
        if self.stuck is not None:
            from .stuck import sample_of

            if mark != self.progress_mark:
                self.stuck.on_progress(now)
            self.stuck.observe(sample_of(view))  # L4 / L5 every cycle
        if mark != self.progress_mark:
            self.progress_mark = mark
            self.progress_igt = now
            self.programs_since_progress = 0
            self.resolve_advice("watchdog")
        elif self.program_no > 0 and self.mode == "commander" and (self.programs_since_progress >= self.cfg.no_progress_programs or now - self.progress_igt >= self.cfg.no_progress_igt_s):
            self.no_progress_fired += 1
            self.programs_since_progress = 0
            span = now - self.progress_igt
            self.progress_igt = now
            detail = "; ".join(self.memory.last_intents(3))
            if self.advisor is not None:
                # advisory control: reported (it yields the running action), never a coded takeover
                self.advise(Advisory("watchdog", "watchdog", "warn", f"no milestone / exit-gate progress for {span:.0f}s IGT ({self.no_progress_fired}x this attempt)", why="the goal is not getting closer", options=("change the approach, place or target", "check NEXT / TREE for the current milestone"), evidence=f"last intents: {detail}"[:200]))
            else:
                if self.no_progress_fired >= 2:
                    self.coded_left = self.cfg.coded_takeover_decisions
                    self.no_progress_fired = 0
                    self.line("FALLBACK", f"coded takes {self.coded_left} decisions: no objective progress twice")
                self.request_replan(Trigger("no_progress_global", f"no milestone / exit-gate progress; last intents {detail}"[:400], frozenset({"no_progress_global"})))
        if self.spatial is not None:
            warn = self.spatial.on_cycle(view, since_progress_s=now - self.progress_igt)
            if warn is not None:
                self.line("LOOP", warn.detail[:300])
                if self.program_no > 0 and self.mode == "commander":
                    self.spatial.loop_replans += 1
                    if self.advisor is not None:
                        self.advise(Advisory("spatial", "spatial:loop", "warn", warn.detail[:300], why="the spatial memory sees the path circling or stuck in one area", options=("go somewhere new (MAP frontier)", "change the target")))
                    else:
                        self.request_replan(Trigger("loop_detected", warn.detail[:400], frozenset({"no_progress_global", "loop"})))
        # a supervisor action suspended the program: resume unless something material changed
        if self.suspended_at is not None and self.issued_call_id is None:
            x, y, z, hp, dim0 = self.suspended_at
            self.suspended_at = None
            pos = view.position.value_or_none() if view.position.known else None
            hud = view.hud.value_or_none() if view.hud.known else None
            retreat = float(getattr(self.d.supervisor.policy_in_force, "retreat_health_hp", 10.0))
            moved = pos is not None and math.hypot(pos.x - x, pos.z - z) > 8.0
            hurt = hud is not None and hud.health is not None and hud.health < retreat
            if moved or hurt or (dim is not None and dim0 is not None and dim != dim0):
                self.request_replan(Trigger("supervisor_interrupt", "moved > 8 blocks" if moved else "health below retreat" if hurt else "dimension changed"))

    def _progress_mark(self, view: Any) -> tuple[Any, ...]:
        try:
            ms = tuple(sorted(view.milestones.ids()))
        except Exception:  # noqa: BLE001
            ms = ()
        have = 0
        try:
            # the segment's exit-gate items when set (S1: stone tools), else the phase gate (live 2026-10-07: the
            # Overworld phase gate has no stone tools, so S1 progress never registered)
            for item, n in (tuple(self.builder.ctx.segment_items) or self.builder.ctx.phase_items(view.phase)):
                c = inv_count(view, item)
                have += min(c or 0, n)
        except Exception:  # noqa: BLE001
            pass
        # a step whose postconditions verified from perception is progress too (logs -> planks -> table -> pickaxe)
        return (view.phase, ms, have, self.stats.get("verified", 0) - self.stats.get("verified_already", 0))

    def note_suspended(self, view: Any) -> None:
        if self.plan is None:
            return
        pos = view.position.value_or_none() if view.position.known else None
        hud = view.hud.value_or_none() if view.hud.known else None
        dim = None
        try:
            dim = getattr(view.dimension.value_or_none(), "value", None)
        except Exception:  # noqa: BLE001
            pass
        if pos is not None:
            self.suspended_at = (pos.x, pos.y, pos.z, getattr(hud, "health", None), dim)

    # -- the before-cycle hook -----------------------------------------------------------------------------------
    def _cycle_view(self) -> Any | None:
        """The before-cycle preamble shared with the per-step policy (rsg/commander/direct.py): stop on a
        halted / ended attempt, per-cycle bookkeeping (:meth:`_tick`), coded modes, backoff, a call in
        flight. Returns the view when the planner may decide or submit this cycle, else None."""
        ex = self.d.executive
        if getattr(ex, "halted", None) or self.d.supervisor.terminal is not None:
            if self.spatial is not None:
                self.spatial.stop()
            return None
        if self.d.operator_paused():
            return None  # the operator pause froze the world: no model calls until it is cleared (the next cycle decides)
        if self.spatial is not None:
            self.spatial.ensure_watcher(self.d.world_model)
        view = self.view()
        if view.phase is None:
            return None  # the supervisor has not started yet (first cycle): plan once the phase is known
        self._tick(view)
        if self.mode == "coded_rest" or self.infra is not None:
            return None
        if self.coded_left > 0 or self.coded_once:
            return None
        if self.backoff_left > 0:
            self.backoff_left -= 1
            self.coded_once = True
            return None
        if self.issued_call_id is not None:
            return None
        if self.deferred_interrupt is not None:
            trig, stall = self.deferred_interrupt
            self.deferred_interrupt = None
            if not stall or self._stall_stands():
                self.request_replan(trig)
        return view

    async def process_due(self) -> None:
        if self._cycle_view() is None:
            return
        if self.replan is not None or self.program is None:
            await self._plan()
            if self.program is None:
                return
        if not self.step_started:
            await self._start_step()
        elif self.submitted_epoch != self.d.supervisor.stage_epoch:
            self._submit()

    # -- planning ------------------------------------------------------------------------------------------------
    def _f3_value(self) -> Any:
        try:
            r = self.d.f3_source()
            return r.value if r is not None and getattr(r, "known", False) else None
        except Exception:  # noqa: BLE001
            return None

    def _phase_card(self, phase: str | None, view: Any = None) -> str:
        cards = getattr(self.d.knowledge, "cards", None)
        card = None
        try:
            if cards is not None and phase is not None and phase in cards:
                card = cards.card(phase)
        except Exception:  # noqa: BLE001
            card = None
        if card is not None and view is not None and self.progression is not None:
            try:
                # trimmed to the current milestone: the cached block changes only when the milestone does
                return phase_card_block(self.progression.phase_card(card, view, self._f3_value(), self.memory))
            except Exception:  # noqa: BLE001 - fall back to the whole card
                pass
        return phase_card_block(card)

    def _trigger_text(self, trig: Trigger, why_model: str) -> str:
        lines = [trig.text(), f"model choice: {why_model}"]
        if trig.kind == "loop_detected":
            lines.append("LOOP: the MAP shows you going round in the same small area. Change the strategy (escalation: strategy_change with a new route or sub-goal); walk a MAP frontier bearing or pick a different target; do not plan into the loop area or a dead-end cell.")
        if trig.kind == "no_progress_global":
            lines.append("No objective progress across the last programs: change the strategy or the failure key (different skill / target / route).")
        return "\n".join(lines)

    async def _plan(self) -> None:
        trig = self.replan or Trigger("start")
        self._count("replans_by_trigger", trig.kind)
        flags = set(trig.flags)
        if self.cfg.escalate_on_failure and trig.kind in FAILURE_TRIGGERS:
            flags.add("failure")
        try:
            dim = getattr(self.view().dimension.value_or_none(), "value", None)
        except Exception:  # noqa: BLE001
            dim = None
        if dim is not None and dim in self.cfg.opus_dimensions:
            flags.add("opus_dimension")
        if self.tree is not None and self.tree.want_opus():
            flags.add("repeat_failure")  # a stuck tree node: Opus once per stuck episode
        choice = self.policy.pick(trig.kind, flags=frozenset(flags), budget_level=self.meter.level())
        role = choice.role
        if role == "escalation" and not self.meter.allow("escalation")[0]:
            role = "commander"
        result: tuple[Program, list[StepPlan]] | None = None
        errors: list[str] = []
        res: CallResult | None = None
        async with self._think("plan"):
            view = self.view()
            packet = self._with_advisories(self.builder.build(view, self.memory, self._trigger_text(trig, f"{role} ({choice.reason})"), last_ops=self.last_ops[-3:]), view)
            self.geom = packet.geometry
            res, result, errors = await self._ask(role, packet, view, trig)
            if result is None and res is not None and res.ok and errors and self.cfg.repair_rounds > 0:
                self.stats["repairs"] += 1
                self.line("REPAIR", "; ".join(errors)[:400])
                check = all(e.startswith("CHECK ") for e in errors)
                rtrig = Trigger("check" if check else "repair", "; ".join(errors)[:900])
                tail = "\nCode checks flagged the program above (information, not a refusal). Answer again: repeat the same program to run it anyway, or change it." if check else "\nYour previous program was rejected for the errors above; answer again with a corrected program."
                packet = self._with_advisories(self.builder.build(view, self.memory, rtrig.text() + tail, last_ops=self.last_ops[-3:]), view)
                self.geom = packet.geometry
                self._insist = check
                try:
                    res, result, errors = await self._ask(role, packet, view, rtrig)
                finally:
                    self._insist = False
            if result is not None and role == "commander" and self.cfg.escalation is not None:
                prog = result[0]
                if (prog.escalate or prog.confidence < 0.5) and self.meter.allow("escalation")[0]:
                    flag = "model_asked" if prog.escalate else "low_confidence"
                    self.line("ESCALATE", f"opus: Sonnet program {'asked to escalate' if prog.escalate else f'confidence {prog.confidence:.2f}'}")
                    r2, result2, _e2 = await self._ask("escalation", packet, view, Trigger(flag, "", frozenset({flag})))
                    if result2 is not None:
                        res, result, role = r2, result2, "escalation"
            if result is not None:
                self._install(result[0], result[1], role, res)
                await self._start_step()
        if result is not None:
            return
        if res is not None and res.error is not None:
            self._provider_failed(res, trig)
        else:
            self._invalid_answer(errors, "program")

    def _invalid_answer(self, errors: Sequence[str], what: str) -> None:
        """An answer still invalid after the repair round: the coded scheduler picks this cycle, the next
        decision gets the errors; repeated invalid answers back off like provider errors (each costs 2 calls)."""
        self.stats["invalid_programs"] += 1
        self.replan = Trigger("repair_failed", "; ".join(errors)[:600])
        if self.advisor is not None:
            # advisory control: no coded pick; the model is asked again with the errors. Repeated invalid answers still
            # back off (a circuit breaker, class D): the coded scheduler picks during the backoff cycles, and each pick
            # is reported to the model as an "infra" advisory (CommanderArbiter._decide)
            self.line("REASK", f"invalid {what} after repair; asked again next cycle ({'; '.join(errors)[:200]})")
        else:
            self.coded_once = True
            self.line("FALLBACK", f"coded pick this cycle: invalid {what} after repair ({'; '.join(errors)[:200]})")
        self.consecutive_failures += 1
        if self.consecutive_failures >= self.cfg.backoff_after_failures:
            self.backoff_left = self.cfg.backoff_cycles
            self.consecutive_failures = 0
            self.line("FALLBACK", f"coded for {self.backoff_left} cycles after repeated invalid {what}s")

    def _provider_failed(self, res: CallResult, trig: Trigger) -> None:
        if res.error == "usage_limit":
            if self.cfg.end_on_usage_limit:
                self._infra("usage_limit", res.detail[:200])
            else:
                self.mode, self.fallback = "coded_rest", "usage_limit"
            return
        if res.error == "budget":
            if self.advisor is not None:
                self._infra("budget", res.detail[:200])  # advisory control: the cap ends the attempt (class D); no coded play
                return
            self.mode, self.fallback = "coded_rest", "budget_exhausted"
            self.line("FALLBACK", f"coded for the rest of the attempt: {res.detail}")
            return
        if res.error == "not_configured":
            self.mode, self.fallback = "coded_rest", "not_configured"
            self.line("FALLBACK", f"coded for the rest of the attempt: {res.detail[:200]}")
            return
        self.consecutive_failures += 1
        self.coded_once = True
        self.replan = trig
        if self.consecutive_failures >= self.cfg.backoff_after_failures:
            self.backoff_left = self.cfg.backoff_cycles
            self.consecutive_failures = 0
            self.line("FALLBACK", f"coded for {self.backoff_left} cycles after repeated {res.error}")
        else:
            self.line("FALLBACK", f"coded pick this cycle: {res.error} ({res.detail[:120]})")

    async def _ask(self, role: str, packet: ObservationPacket, view: Any, trig: Trigger) -> tuple[CallResult, tuple[Program, list[StepPlan]] | None, list[str]]:
        blocks = [ContextBlock(name="PHASE_CARD", text=self._phase_card(view.phase, view), cache_breakpoint=True), *packet.blocks]

        def decision(text: str | None) -> str:
            try:
                o = json.loads(text or "{}")
                return f"{o.get('intent', '')[:120]} | " + " ; ".join(f"{s.get('op')} {s.get('args', '')}"[:60] for s in o.get("steps", []))
            except Exception:  # noqa: BLE001
                return (text or "")[:200]

        res = await self.caller.call(role, self.system, blocks, self.schema, images=tuple(packet.images), schema_name="commander_program", trigger=trig.text()[:200], decision=decision)
        if not res.ok:
            return res, None, []
        pr = parse_program(res.text or "", form=self.cfg.wire_form, max_steps=self.cfg.max_steps, tree=self.tree is not None)
        if not pr.ok or pr.program is None:
            return res, None, pr.errors[:12]
        for w in pr.warnings:
            self.line("COERCED", w)
        prog = pr.program
        errors: list[str] = []
        plans: list[StepPlan] = []
        strat = self.memory.strategy.get(str(view.phase))
        names = {n for n, _d in strat.subgoals} if strat is not None and role != "escalation" else set()
        if role == "escalation" and prog.strategy_change and prog.strategy is not None:
            names = {n for n, _d in prog.strategy.subgoals}
        total = 0.0
        gone = unavailable_ops(view, self._min_confidence())
        for i, st in enumerate(prog.steps):
            if st.op in gone and OPS[st.op].optional:
                # an optional step that cannot work here: skipped at compile time, no call and no repair
                self.line("SKIP", f"steps[{i}] {st.op}: unavailable ({gone[st.op]})")
                continue
            plan, errs = self.compiler.compile_step(st, view, geom=packet.geometry, firsts=self.firsts)
            if errs or plan is None:
                errors += [f"steps[{i}] {st.op}: {e}" for e in errs]
                continue
            total += st.budget_s
            feas = self.compiler.feasibility(plan, view, promised=promised_items(plans), first=(i == 0), trust_suspects=packet.trust.suspects.keys())
            errors += self._soft_errors([f"steps[{i}] {st.op}: {e}" for e in feas])
            if names and st.op not in SAFETY_OPS and st.serves not in names and not (self.tree is not None and self.tree.valid_node(st.serves)):
                if role == "escalation" or OPS[st.op].optional:
                    # Opus's own new plan of record, or an optional information step: note it, no repair call
                    # (live S1 2026-10-07: Opus's spawn_survey served no sub-goal of the strategy it wrote -> a repair round)
                    self.line("COERCED", f"steps[{i}] {st.op}: serves {st.serves!r} is not a sub-goal ({', '.join(sorted(names))}); accepted")
                else:
                    errors.append(f"steps[{i}] {st.op}: serves must name a strategy sub-goal ({', '.join(sorted(names))})")
            plans.append(plan)
        if not plans and not errors and prog.steps:
            errors.append("every step is unavailable here: " + ", ".join(sorted({st.op for st in prog.steps})) + " (see UNAVAILABLE)")
        if total > self.cfg.program_max_igt_s * max(1, len(prog.steps)) and total > 3600:
            errors.append(f"program budget {total:.0f}s is too large")
        if self.spatial is not None:
            errors += self._soft_errors(self.spatial.dead_end_errors(plans))
        if errors:
            self._soft = []
            return res, None, errors[:12]
        errors = self._check_errors()
        if errors:
            return res, None, errors[:12]
        return res, (prog, plans), []

    def _install(self, prog: Program, plans: list[StepPlan], role: str, res: CallResult | None) -> None:
        view = self.view()
        self.program, self.plans, self.idx = prog, plans, 0
        self.program_no += 1
        self.program_role = role
        self.step_started = False
        self.replan = None
        self.consecutive_failures = 0
        self.reviewed.clear()
        self.verify_pending = None
        self.stats["programs"] += 1
        self.memory.note_intent(self.program_no, prog.intent)
        if self.tree is not None and prog.tree:
            self.tree.apply_ops(prog.tree, role=role, igt_s=igt_s(view))  # checked; a rejection never affects the program
        phase = str(view.phase)
        if prog.strategy_change and prog.strategy is not None:
            if role == "escalation":
                self.memory.strategy[phase] = prog.strategy
                self.line("STRATEGY", f"{phase}: route {prog.strategy.route}; sub-goals {', '.join(n for n, _ in prog.strategy.subgoals)}")
            else:
                self.line("STRATEGY", "ignored: only an escalation (Opus) call writes the plan of record")
        for lm in prog.landmarks:
            try:
                r = self.compiler.resolve(lm.target, view, self.geom)
                dim = getattr(view.dimension.value_or_none(), "value", None) if view.dimension.known else None
                self.memory.add_landmark(lm.name, lm.kind, r.x, r.y, r.z, dim, radius=8.0 if lm.target.kind in ("mark", "cell", "spot", "bearing", "pixel") else 2.0, source="proposal", igt_s=igt_s(view))
            except Exception:  # noqa: BLE001 - an unresolvable landmark proposal is dropped
                continue
        model = res.model if res is not None else role
        cost = f" ~${res.shadow_usd:.3f}" if res is not None else ""
        lat = f" {res.latency_s:.1f}s" if res is not None else ""
        self.line("PLAN", f"P{self.program_no} {model}{lat}{cost} conf={prog.confidence:.2f} {quote(prog.intent)}")
        for i, p in enumerate(plans):
            self.line("PLAN", f"  {i + 1}) {p.describe()} [{p.step.budget_s:.0f}s]" + (" RISKY" if p.risky else ""))
        self.caller.jsonl({"kind": "program", "no": self.program_no, "role": role, "model": model, "intent": prog.intent, "confidence": prog.confidence, "steps": [{"op": p.step.op, "args": format_args(p.step.op, p.step.args), "calls": [(c.skill, c.params) for c in p.calls], "guards": [g.clause() for g in p.guards], "expect": [e.clause() for e in p.expects], "risky": p.risky} for p in plans], "prefix_sha": self.prefix_sha})

    # -- steps -------------------------------------------------------------------------------------------------
    def _verify_all(self, expects: Sequence[Expect], view: Any, plan: StepPlan) -> list[Verdict]:
        view = self._ledgers_now(view)
        return [self._verify(e, view, plan) for e in expects]

    def _ledgers_now(self, view: Any) -> Any:
        """``view`` with the ledgers as they stand now (``WorldModel.current_ledgers``): an outcome's view predates the
        milestones the supervisor credits for it and can predate the coordinates the skill proposed, so a cast frame
        verified ``milestone(portal.frame_cast): FAILED`` and a recorded pool ``landmark_recorded: FAILED (0 new
        entries)`` (2026-10-09 [portal-pure])."""
        fn = getattr(self.d.world_model, "current_ledgers", None)
        if view is None or not callable(fn):
            return view
        try:
            return fn(view)
        except Exception:  # noqa: BLE001 - verification falls back to the view it was handed
            return view

    def _verify(self, e: Expect, view: Any, plan: StepPlan) -> Verdict:
        k = e.expect
        try:
            if k == "has_item":
                c = inv_count(view, e.item or "")
                if c is None:
                    return Verdict(e, "UNKNOWN", "inventory unverified")
                return Verdict(e, "VERIFIED" if c >= (e.n or 1) else "FAILED", f"have {c}")
            if k in ("near", "y_between"):
                if not view.position.known or view.position.value is None:
                    return Verdict(e, "UNKNOWN", "no F3 position")
                pos = view.position.value
                if k == "y_between":
                    ok = (-64 if e.lo is None else e.lo) <= pos.y <= (320 if e.hi is None else e.hi)
                    return Verdict(e, "VERIFIED" if ok else "FAILED", f"y {pos.y:.1f}")
                t = e.target
                tx = tz = None
                if t is not None and t.kind == "xyz" and t.xyz is not None:
                    tx, tz = t.xyz[0], t.xyz[2]
                elif t is not None and t.kind == "landmark":
                    lm = self.memory.landmark(t.landmark or "")
                    if lm is not None:
                        tx, tz = lm.x, lm.z
                elif plan.target is not None:
                    tx, tz = plan.target.x, plan.target.z
                if tx is None or tz is None:
                    return Verdict(e, "UNKNOWN", "target position unknown")
                d = math.hypot(pos.x - tx, pos.z - tz)
                return Verdict(e, "VERIFIED" if d <= (e.blocks or 3.0) else "FAILED", f"{d:.1f}b")
            if k == "dimension":
                if not view.dimension.known or view.dimension.value is None:
                    return Verdict(e, "UNKNOWN", "no F3 dimension")
                dv = getattr(view.dimension.value, "value", str(view.dimension.value))
                return Verdict(e, "VERIFIED" if dv == e.dimension else "FAILED", dv)
            if k == "targeting":
                r = self.d.f3_source()
                f3 = r.value if r is not None and getattr(r, "known", False) else None
                if f3 is None:
                    return Verdict(e, "UNKNOWN", "no F3 read")
                bid = f3.targeted_block_id
                return Verdict(e, "VERIFIED" if bid in set(item_members(e.block or "")) else "FAILED", str(bid))
            if k == "milestone":
                return Verdict(e, "VERIFIED" if view.milestones.reached(e.milestone or "") else "FAILED")
            if k == "landmark_recorded":
                new = [x for x in view.coords.entries if x.entry_id not in self.step_coords]
                want = (e.kind or "any").lower()
                hit = [x for x in new if want in ("any", "") or want in getattr(x.kind, "value", str(x.kind))]
                return Verdict(e, "VERIFIED" if hit else "FAILED", f"{len(new)} new entries")
            if k == "fields_ok":
                tr = self.builder.check.check(view, f3=None)
                bad = []
                for f in e.fields or ():
                    if f == "inventory" and not view.inventory.known:
                        bad.append("inventory unknown")
                    if f == "vitals" and ("air" in tr.suspects or "hud" in tr.suspects or not view.hud.known):
                        bad.append("vitals suspect")
                    if f == "f3" and ({"position", "position.y", "dimension"} & set(tr.suspects) or not view.position.known):
                        bad.append("f3 suspect")
                return Verdict(e, "FAILED" if bad else "VERIFIED", ", ".join(bad))
        except Exception as exc:  # noqa: BLE001
            return Verdict(e, "UNKNOWN", f"check raised {type(exc).__name__}")
        return Verdict(e, "UNKNOWN", "no check")

    async def _start_step(self) -> None:
        while self.program is not None and not self.step_started:
            plan = self.plan
            if plan is None:
                self._program_done()
                return
            view = self.view()
            self.step_coords = {x.entry_id for x in self._ledgers_now(view).coords.entries}  # new to THIS step
            # idempotent steps: postconditions that already hold need no execution
            if plan.expects and plan.step.op not in NO_VERIFY_OPS:
                vs = self._verify_all(plan.expects, view, plan)
                if all(v.status == "VERIFIED" for v in vs):
                    self.line("SKIP", f"{self.idx + 1}/{len(self.plans)} {plan.step.op}: already holds ({'; '.join(v.short() for v in vs)})")
                    self._record_step(plan, "VERIFIED", "already", 0.0, vs)
                    self.idx += 1
                    if self.idx >= len(self.plans):
                        self._program_done()
                        return
                    continue
            if plan.risky and plan.uid not in self.reviewed and self.cfg.critic_cfg.enabled:
                self.reviewed.add(plan.uid)
                async with self._think("critic"):
                    verdict = await self._review(plan)
                if verdict is None:
                    return  # vetoed: replan due
                if verdict == "inserted":
                    continue
            if self.idx > 0 and self.cfg.checkin.step_boundary and self.cfg.glance is not None and self.monitor.on_glance is not None and (plan.risky or (plan.step.args.get("target") is not None and getattr(plan.step.args.get("target"), "kind", "") in ("mark", "cell", "pixel", "spot"))):
                async with self._think("boundary glance"):
                    stop = await self._boundary_glance(plan)
                if stop:
                    return
            view = self.view()
            self.monitor.begin_step(plan, view)
            self.step_coords = {x.entry_id for x in self._ledgers_now(view).coords.entries}
            self.step_started = True
            self.call_idx = 0
            self.ticks_used = 0
            self.reissues = 0
            self.last_receipt = None
            self.adjusts = 0
            self.not_offered = 0
            self.stats["steps"] += 1
            self.line("STEP", f"{self.idx + 1}/{len(self.plans)} {plan.step.op} -> {plan.calls[0].skill} {format_args(plan.step.op, plan.step.args)}")
            self._submit()
            return

    async def _review(self, plan: StepPlan) -> str | None:
        view = self.view()
        packet = self.builder.build(view, self.memory, f"critic review of step {self.idx + 1}", last_ops=self.last_ops[-3:])
        feas = self.compiler.feasibility(plan, view, first=True, trigger_changed=True)
        gate_report = "allowed" if not [f for f in feas if f.startswith("gate:")] else "; ".join(feas)
        if feas and any(f.startswith("gate:") for f in feas):
            self._end_step_failed(plan, "gate_blocked", "; ".join(feas)[:200], trigger=Trigger("gate_blocked", "; ".join(feas)[:200]))
            return None
        opus = plan.critic_model == "opus"
        v = await self.critic.review(plan, packet.blocks, packet.images, program_intent=self.program.intent if self.program else "", gate_report=gate_report, view=view, opus=opus)
        key = "precondition" if v.precondition else v.verdict if v.source == "model" else "fallback"
        self.stats["critic"][key] = self.stats["critic"].get(key, 0) + 1
        self.line("CRITIC", f"{'opus' if opus else 'sonnet'} {plan.step.op}: {v.verdict} (risk {v.risk}, {v.source}) {quote(v.reason, 160)}")
        if v.verdict == "veto" and self.advisor is not None:
            # advisory control: the critic's objection is reported and the program re-asked once; the same step issued
            # again after the objection runs (the model heard the critic and insisted)
            k = f"{plan.step.op} {format_args(plan.step.op, plan.step.args)}"
            if k in self.critic_objected:
                self.advise(Advisory("critic", f"critic:{k[:60]}", "info", f"you re-issued {k[:80]} after the critic's objection ({quote(self.critic_objected[k], 100)}): it runs", why="the controller decided"))
                return "approved"
            self.critic_objected[k] = v.reason
            self.memory.critic_notes.append(f"{plan.step.op}: {quote(v.reason, 160)}")
            self._end_program("critic_objection")
            self.advise(Advisory("critic", f"critic:{k[:60]}", "high", f"the critic objects to {k[:100]}: {v.reason}"[:300], why=f"risk {v.risk}", options=("re-issue the same step to run it anyway", "choose a safer step first")))
            if self.replan is None:
                self.request_replan(Trigger("critic_objection", v.reason[:160]))
            return None
        if v.verdict == "veto":
            self.memory.critic_notes.append(f"{plan.step.op}: {quote(v.reason, 160)}")
            n = self.vetoes[plan.step.op] = self.vetoes.get(plan.step.op, 0) + 1
            flags = frozenset({"critic_vetoes"}) if n >= self.cfg.critic_cfg.max_vetoes_before_escalation else frozenset()
            if self.program_role == "escalation" and v.source == "model" and opus:
                self.coded_left = max(self.coded_left, 1)
                self.line("FALLBACK", "coded: an Opus program was vetoed by the Opus critic")
            self._end_step_failed(plan, "critic_veto", v.reason, trigger=Trigger("critic_veto", v.reason[:160], flags))
            return None
        if v.precondition and v.precondition in PRECONDITION_STEPS:
            pre_step = PRECONDITION_STEPS[v.precondition]
            pp, errs = self.compiler.compile_step(pre_step, view, geom=self.geom, firsts=self.firsts)
            if pp is not None:
                self.plans.insert(self.idx, pp)
                self.reviewed.add(pp.uid)  # an inserted precondition is not reviewed again unless risky itself
                if pp.risky:
                    self.reviewed.discard(pp.uid)
                self.line("CRITIC", f"inserted precondition {v.precondition} before {plan.step.op}")
                return "inserted"
            self.line("CRITIC", f"precondition {v.precondition} could not compile ({'; '.join(errs)[:120]}); step runs as approved")
        return "approved"

    def _glance_text(self, plan: StepPlan, sw: StepWatch | None, reasons: Sequence[str], view: Any) -> str:
        hud = view.hud.value_or_none() if view.hud.known else None
        pos = view.position.value_or_none() if view.position.known else None
        lines = [
            f"step {self.idx + 1}/{len(self.plans)}: {plan.step.short()} (why {quote(plan.step.why, 100)})",
            f"expect: {', '.join(e.clause() for e in plan.expects) or 'none'}; budget {plan.step.budget_s:.0f}s, used {(igt_s(view) - sw.start_s) if sw else 0:.0f}s",
            f"position: {f'{pos.x:.1f} {pos.y:.1f} {pos.z:.1f}' if pos else 'unknown'}; target: {plan.target.source + f' ({plan.target.x:.0f}, {plan.target.z:.0f})' if plan.target else 'none'}",
            f"vitals: health {getattr(hud, 'health', 'unknown')}, food {getattr(hud, 'hunger', 'unknown')}",
            f"why you are asked: {', '.join(reasons) or 'step boundary'}",
        ]
        if view.detections.known:
            ds = sorted(view.detections.value or (), key=lambda d: d.distance_est or 99)[:5]
            lines.append("seen: " + (", ".join(f"{d.cls.split('.')[-1]} {d.distance_est or '?'}b" for d in ds) or "nothing"))
        return "\n".join(lines)

    def _glance_image(self) -> Any:
        frame, age = self.d.frame_source()
        if frame is None or (age is not None and age > self.cfg.frame_max_age_s):
            return None
        px = prepare_frame(frame, self.cfg.checkin.image_width)
        return None if px is None else encode_bgr(px, label=f"the current frame ({px.shape[1]}x{px.shape[0]})")

    async def _boundary_glance(self, plan: StepPlan) -> bool:
        view = self.view()
        self.stats["glances"] += 1
        v = await glance(self.caller, self._glance_text(plan, None, ["step boundary"], view), self._glance_image(), trigger=f"boundary {plan.step.op}")
        if v is None:
            self.line("CHECK", f"boundary {plan.step.op}: no verdict (glance unavailable)")
            return False
        self._count("glance_verdicts", v.verdict)
        self.line("CHECK", f"boundary {plan.step.op}: {v.verdict} ({v.hazard}) {quote(v.reason, 120)}")
        if self.advisor is not None:
            if v.verdict in ("abort", "escalate"):
                self.advise(Advisory("glance", f"glance:{plan.step.op}", "high" if v.verdict == "abort" else "warn", f"before {plan.step.op}: {v.verdict} ({v.hazard}) {v.reason}"[:300], why="a quick look at the frame at the step boundary", options=(f"run {plan.step.op} as planned", "re-plan")))
            if self.replan is not None:
                self._end_program("glance_advisory")
                return True
            return False
        effective =self.cfg.checkin.authority == "full" or (v.verdict == "abort" and v.hazard in HAZARD_ABORTS)
        if v.verdict in ("abort", "escalate") and effective:
            flags = frozenset({"glance_escalate"}) if v.verdict == "escalate" else frozenset()
            self._count("aborts_by_source", "glance")
            self._end_program("glance_abort")
            self.request_replan(Trigger("glance_abort", v.reason[:160], flags))
            return True
        return False

    def _on_glance(self, sw: StepWatch, reasons: list[str], view: Any) -> None:
        plan = self.plan
        if plan is None or plan.uid != sw.uid:
            sw.glance_inflight = False
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            sw.glance_inflight = False
            return
        t = loop.create_task(self._mid_glance(sw, plan, reasons, view), name="commander.glance")
        self._glance_tasks.add(t)
        t.add_done_callback(self._glance_tasks.discard)

    async def _mid_glance(self, sw: StepWatch, plan: StepPlan, reasons: list[str], view: Any) -> None:
        try:
            self.stats["glances"] += 1
            v = await glance(self.caller, self._glance_text(plan, sw, reasons, view), self._glance_image(), trigger=", ".join(reasons)[:120])
            if v is None:
                return
            self._count("glance_verdicts", v.verdict)
            self.line("CHECK", f"{plan.step.op}: {v.verdict} ({v.hazard}) {quote(v.reason, 120)} [{', '.join(reasons)}]")
            if self.advisor is not None:
                # advisory control: the glance reports; an abort / escalate yields the step (the model decides)
                if v.verdict in ("abort", "escalate", "adjust"):
                    self.advise(Advisory("glance", f"glance:{plan.uid}", "high" if v.verdict == "abort" else "warn" if v.verdict == "escalate" else "info", f"during {plan.step.op}: {v.verdict} ({v.hazard}) {v.reason}"[:300], why="a quick look at the frame mid-step", options=((f"adjust {v.adjust_param}={v.adjust_value}",) if v.verdict == "adjust" and v.adjust_param else ())))
                return
            full = self.cfg.checkin.authority == "full"
            if v.verdict == "abort" and (full or v.hazard in HAZARD_ABORTS):
                self.monitor.interrupt(sw.uid, f"glance_abort:{v.reason[:120]}")
            elif v.verdict == "escalate" and full:
                self.monitor.interrupt(sw.uid, f"glance_escalate:{v.reason[:120]}")
            elif v.verdict == "adjust" and full and v.adjust_param in ADJUSTABLE.get(plan.step.op, ()) and v.adjust_value is not None:
                self.monitor.interrupt(sw.uid, f"adjust:{v.adjust_param}={v.adjust_value}")
        except Exception:  # noqa: BLE001
            log.exception("mid-step glance failed")
        finally:
            sw.glance_inflight = False

    def _submit(self) -> None:
        plan = self.plan
        if plan is None or self.call_idx >= len(plan.calls):
            return
        call = plan.calls[self.call_idx]
        sup = self.d.supervisor
        d = Directive(
            model_id=f"commander:{self.program_role}",
            based_on_stage_epoch=sup.stage_epoch,
            stage=sup.phase.value,
            objectives=(ObjectiveSpec(kind="skill", target=call.skill, params=dict(call.params), priority=10),),
            rationale=(self.program.intent if self.program else "")[:800],
        )
        try:
            verdict = sup.directives.submit(d)
            ok = bool(getattr(verdict, "accepted", True))
        except Exception as exc:  # noqa: BLE001
            ok = False
            verdict = exc
        self.submitted_epoch = sup.stage_epoch
        if not ok:
            self.line("DIRECTIVE", f"dropped for {call.skill}: {getattr(verdict, 'reason', verdict)}"[:200])

    # -- the arbiter's side ------------------------------------------------------------------------------------
    def _coded_tier(self) -> str | None:
        """Why the coded scheduler decides this cycle (consuming a takeover / one-off), or None
        (shared with the per-step policy)."""
        if self.mode == "coded_rest":
            return f"coded_rest:{self.fallback or self.infra or 'fallback'}"
        if self.coded_left > 0:
            self.coded_left -= 1
            return "coded_takeover"
        if self.coded_once:
            self.coded_once = False
            return "coded_once"
        return None

    def want(self) -> Ticket | str:
        """The call to issue now, or why the coded scheduler decides this cycle."""
        tier = self._coded_tier()
        if tier is not None:
            return tier
        plan = self.plan
        if plan is None or not self.step_started:
            return "no_program"
        if self.replan is not None:
            return "replanning"
        call = plan.calls[self.call_idx]
        remaining = plan.budget_ticks - self.ticks_used
        if remaining <= 0:
            # the step's IGT budget is gone before its last call ran: fail it and replan (returning
            # a coded tier here left the program stuck on this step, coded deciding forever)
            self._count("aborts_by_source", "budget")
            self._end_step_failed(plan, "budget", f"step budget spent before call {self.call_idx + 1}/{len(plan.calls)}", trigger=Trigger("step_failed", f"op {plan.step.op}, reason budget (spent before call {self.call_idx + 1}/{len(plan.calls)})"))
            return "replanning"
        spec = self.d.registry.get(call.skill).spec if call.skill in self.d.registry else None
        budget = min(remaining, spec.max_tick_budget) if spec is not None else remaining
        guards = (*plan.guards, *(self.program.replan_if if self.program else ()))
        aborts = self.monitor.specs_for(plan, guards)
        return Ticket(plan, call, max(1, int(budget)), aborts, self.program_role, f"P{self.program_no}.{self.idx + 1}/{len(self.plans)} {plan.step.op}")

    def on_issued(self, call_id: str) -> None:
        self.issued_call_id = call_id
        self.stats["commander_decisions"] += 1

    def gate_blocked(self, skill: str, gate_ids: Sequence[str]) -> None:
        plan = self.plan
        if plan is None:
            return
        self._count("aborts_by_source", "gate")
        self._end_step_failed(plan, "gate_blocked", ",".join(gate_ids), trigger=Trigger("gate_blocked", f"{skill}: {','.join(gate_ids)}"))

    def not_offered_now(self, skill: str) -> None:
        self.not_offered += 1
        if self.not_offered == 1:
            self._submit()
            return
        plan = self.plan
        if plan is not None:
            self._end_step_failed(plan, "not_offered", f"{skill} not offered after the directive", trigger=Trigger("not_offered", skill))

    # -- outcomes ------------------------------------------------------------------------------------------------
    def on_outcome(self, outcome: Outcome, view: Any) -> None:
        if self.spatial is not None:
            self.spatial.on_outcome(outcome, view)
        if outcome.call_id != self.issued_call_id:
            return
        self.issued_call_id = None
        plan = self.plan
        if plan is None:
            return
        self._take_receipt(outcome)  # study flags only (R1)
        self.ticks_used += int(outcome.ticks_used or 0)
        sw = self.monitor.steps.get(plan.uid)
        interrupt = sw.interrupt if sw is not None else None
        st, reason = outcome.status, outcome.reason
        guard_hit = None
        done = False
        if st is OutcomeStatus.CANCELLED and reason == "core.aborted" and not interrupt:
            for g in (*plan.guards, *(self.program.replan_if if self.program else ())):
                if guard_holds(self.d.predicates, g, plan, view) or (sw is not None and sw.trips and sw.trips[-1]["guard"] == g.guard):
                    guard_hit = g
                    done = g.effect == "done"
                    break
            if guard_hit is not None:
                trip = sw.trips[-1] if sw is not None and sw.trips else {}
                self.stats["guard_trips"].append({"step": plan.step.op, "guard": guard_hit.clause(), "reading": trip.get("reading"), "suspect": trip.get("suspect")})
        if interrupt and interrupt.startswith("adjust:") and self.adjusts < 1:
            self.adjusts += 1
            self._apply_adjust(plan, interrupt[7:])
            if sw is not None:
                sw.interrupt = None
            return
        if st is OutcomeStatus.CANCELLED and reason in ("core.preempted", "core.cancelled") and not interrupt and self.reissues < 2 and self.ticks_used < plan.budget_ticks:
            self.reissues += 1
            self.line("STEP", f"{plan.step.op}: {reason}; reissued ({self.reissues})")
            self._submit()
            return
        success = st in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) or done
        if success and self.call_idx + 1 < len(plan.calls):
            self.call_idx += 1
            self._submit()
            return
        self.last_ops.append(plan.step.op)
        # postconditions, verified from perception
        expects = plan.expects
        if self.verify_pending is not None and plan.step.inserted_by == "verify:reread":
            expects, target_plan = self.verify_pending
            self.verify_pending = None
            vs = self._verify_all(expects, view, target_plan)
            vs = [v if v.status != "UNKNOWN" else Verdict(v.expect, "FAILED", "unknown after a re-read") for v in vs]
            if self._verify_receipt is not None:
                self.last_receipt, self._verify_receipt = self._verify_receipt, None  # the verified step's receipt, not the re-read's
            ok = all(v.status == "VERIFIED" for v in vs)
            self.line("VERIFY", f"after re-read: {'; '.join(v.short() for v in vs)}")
            self.monitor.end_step(plan.uid)
            self._record_step(plan, "VERIFIED" if st in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) else st.value.upper(), reason, self.ticks_used / TICKS_PER_SECOND, [])
            if ok:
                self.idx += 1
                self.step_started = False
                self._after_verified(target_plan, view)
            else:
                unknown = any("unknown" in v.detail for v in vs)
                self._fail(target_plan, "verify.unknown" if unknown else "verify", vs, view, perception=unknown)
            return
        vs = self._verify_all(expects, view, plan) if expects else []
        if interrupt:
            src = interrupt.split(":", 1)[0]
            self._count("aborts_by_source", src)
            self.line("ABORT", f"{src} step {self.idx + 1}/{len(self.plans)} {plan.step.op}: {interrupt[len(src) + 1:][:160]}")
            self.monitor.end_step(plan.uid)
            self._record_step(plan, "CANCELLED", interrupt[:80], self.ticks_used / TICKS_PER_SECOND, vs)
            flags = frozenset({"glance_escalate"}) if src == "glance_escalate" else frozenset()
            if src.startswith("replan"):
                self._end_program(src)
                return
            self._end_step_failed(plan, src, interrupt, trigger=Trigger(src if src != "glance_escalate" else "glance_abort", interrupt[len(src) + 1:][:160], flags), recorded=True)
            return
        if guard_hit is not None and not done:
            self._count("aborts_by_source", "guard")
            self.line("ABORT", f"guard {guard_hit.clause()} step {self.idx + 1}/{len(self.plans)} {plan.step.op}")
        if vs and all(v.status == "VERIFIED" for v in vs) and st is not OutcomeStatus.UNAVAILABLE:
            verified = True
        elif not vs:
            verified = success
        else:
            verified = False
        if not verified and vs and not any(v.status == "FAILED" for v in vs) and any(v.status == "UNKNOWN" for v in vs) and (success or guard_hit is None):
            # [R4] one re-read, then judge (UNKNOWN after it counts as FAILED, reason class perception)
            rr = Step(op="reread", args={"fields": ("inventory", "f3")}, why="verify: re-read unknown postconditions", budget_s=4, on_fail="skip", inserted_by="verify:reread")
            pp, _errs = self.compiler.compile_step(rr, view, firsts=self.firsts)
            if pp is not None:
                self.verify_pending = (tuple(v.expect for v in vs if v.status != "VERIFIED"), plan)
                self._verify_receipt = self.last_receipt
                self.line("VERIFY", f"{plan.step.op}: {'; '.join(v.short() for v in vs)} -> one re-read")
                self.monitor.end_step(plan.uid)
                self.plans.insert(self.idx + 1, pp)
                self.idx += 1
                self.step_started = False
                return
        self.monitor.end_step(plan.uid)
        if vs:
            self.line("VERIFY", f"{plan.step.op}: {'; '.join(v.short() for v in vs)}")
        if verified:
            self._record_step(plan, "VERIFIED", reason if not done else f"done-guard {guard_hit.clause() if guard_hit else ''}", self.ticks_used / TICKS_PER_SECOND, vs)
            self.idx += 1
            self.step_started = False
            self._after_verified(plan, view)
            return
        rc_reason = reason
        if guard_hit is not None:
            rc_reason = f"guard:{guard_hit.guard}"
        elif st in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
            failed = [v for v in vs if v.status == "FAILED"]
            rc_reason = f"verify:{failed[0].expect.expect}" if failed else "verify"
        self._record_step(plan, st.value.upper() if not success else "FAILED", rc_reason, self.ticks_used / TICKS_PER_SECOND, vs, note=outcome.detail[:120])
        self._fail(plan, rc_reason, vs, view, perception=reason_class(rc_reason) == "perception", recorded=True, detail=outcome.detail)

    def _apply_adjust(self, plan: StepPlan, spec: str) -> None:
        try:
            param, value = spec.split("=", 1)
            v = float(value)
        except ValueError:
            return
        call = plan.calls[self.call_idx]
        p = dict(call.params)
        if param == "count" and "count" in p:
            p["count"] = max(1, min(64, int(v)))
        elif param == "budget_extend":
            plan.budget_ticks = int(plan.budget_ticks * min(1.5, 1.0 + max(0.0, v) / max(1.0, plan.step.budget_s)))
        elif param in ("target_offset_yaw", "target_offset_blocks") and "x" in p and "z" in p:
            pos = self.view().position.value_or_none() if self.view().position.known else None
            if pos is not None:
                dx, dz = p["x"] - pos.x, p["z"] - pos.z
                d = math.hypot(dx, dz)
                ang = math.atan2(-dx, dz)
                if param == "target_offset_yaw":
                    ang += math.radians(max(-45.0, min(45.0, v)))
                else:
                    d = max(1.0, d + max(-8.0, min(8.0, v)))
                p["x"], p["z"] = pos.x - math.sin(ang) * d, pos.z + math.cos(ang) * d
        call.params = p
        self.line("CHECK", f"adjust {param}={v:g} applied to {call.skill}; reissued")
        self._submit()

    def _record_step(self, plan: StepPlan, outcome: str, reason: str, igt_used: float, vs: Sequence[Verdict], note: str = "") -> None:
        self.memory.note_skill(plan.step.op, outcome, reason)
        if self.tree is not None:
            self.tree.charge_step(plan.step.serves, outcome, reason)
        rtext = self._receipt_text()
        self.last_receipt = None
        self.memory.log_step(StepRecord(self.program_no, self.idx, plan.step.op, format_args(plan.step.op, plan.step.args)[:80], outcome, reason[:60], igt_used, "; ".join(v.short() for v in vs)[:160], note, rtext))
        self.caller.jsonl({"kind": "step", "program": self.program_no, "index": self.idx, "op": plan.step.op, "outcome": outcome, "reason": reason, "igt_used_s": round(igt_used, 1), "verify": [v.short() for v in vs]})
        if outcome == "VERIFIED":
            self.stats["verified"] += 1
            if reason == "already":
                self.stats["verified_already"] = self.stats.get("verified_already", 0) + 1
        elif outcome == "SKIPPED":
            self.stats["skipped"] += 1
        else:
            self.stats["failed"] += 1

    def _after_verified(self, plan: StepPlan, view: Any) -> None:
        if self.idx >= len(self.plans):
            self._program_done()

    def _fail(self, plan: StepPlan, rc_reason: str, vs: Sequence[Verdict], view: Any, *, perception: bool = False, recorded: bool = False, detail: str = "") -> None:
        cls = "perception" if perception else reason_class(rc_reason) if not rc_reason.startswith(("guard:", "verify:")) else rc_reason
        key = plan.failure_key(cls)
        trust = self.builder.check.check(view, f3=None)
        e = self.memory.note_failure(key, f"{rc_reason} {detail}".strip(), fingerprint(view, trust.suspects.keys()), igt_s(view), budget_ticks=plan.budget_ticks)
        if self.spatial is not None:
            self.spatial.on_failure(view, key)
        if e.count >= 3 and cls != "perception":
            self._takeover(self.cfg.coded_takeover_decisions, f"{key[0]} failed {e.count}x ({cls})", key=f"failure:{key[0]}")
        if plan.step.on_fail == "skip":
            if not recorded:
                self._record_step(plan, "SKIPPED", rc_reason, self.ticks_used / TICKS_PER_SECOND, vs)
            self.line("SKIP", f"{plan.step.op} failed ({rc_reason}); optional, skipped")
            self.idx += 1
            self.step_started = False
            if self.idx >= len(self.plans):
                self._program_done()
            return
        flags: set[str] = set()
        ints = list(self.memory.intents)
        if len(ints) >= 2 and ints[-2][2] == "failed":  # the 2nd consecutive failed program -> Opus
            flags.add("repeat_failure")
        vtext = "; ".join(v.short() for v in vs if v.status != "VERIFIED")
        self._end_program("failed")
        self.request_replan(Trigger("step_failed", f"op {plan.step.op}, reason {rc_reason}" + (f", detail {quote(detail, 100)}" if detail else "") + (f", verify {vtext}" if vtext else ""), frozenset(flags)))

    def _end_step_failed(self, plan: StepPlan, reason: str, detail: str, *, trigger: Trigger, recorded: bool = False) -> None:
        if not recorded:
            self._record_step(plan, "FAILED", reason, self.ticks_used / TICKS_PER_SECOND, [], note=detail[:120])
        self.monitor.end_step(plan.uid)
        view = self.view()
        key = plan.failure_key(reason)
        e = self.memory.note_failure(key, detail, fingerprint(view), igt_s(view), budget_ticks=plan.budget_ticks)
        if e is not None and e.count >= 3:
            # the same failure as _fail: a step the gates / critic keep refusing must not loop replans
            self._takeover(self.cfg.coded_takeover_decisions, f"{key[0]} failed {e.count}x ({reason})", key=f"failure:{key[0]}")
        self._end_program("failed")
        self.request_replan(trigger)

    def _program_done(self) -> None:
        self.line("DONE", f"P{self.program_no} verified ({len(self.plans)} steps)")
        if self.program_role == "escalation":
            self.policy.opus_verified_in_phase = True
        self._end_program("verified")
        self.request_replan(Trigger("program_done", f"P{self.program_no} verified"))

    def _end_program(self, outcome: str) -> None:
        if self.program is None:
            return
        self.memory.close_intent(self.program_no, outcome)
        self.programs_since_progress += 1
        p = self.plan
        if p is not None:
            self.monitor.end_step(p.uid)
        self.program, self.plans, self.idx = None, [], 0
        self.step_started = False
        self.verify_pending = None

    # -- the attempt record --------------------------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        out = dict(self.stats)
        out["guard_trips"] = out["guard_trips"][-20:]
        out.update(self.meter.summary())
        out["fallback"] = self.fallback
        out["infra"] = self.infra
        out["pause_leaks"] = self.pause_health.leaks
        out["pause_checks"] = self.pause_health.checks
        out["prefix_sha"] = self.prefix_sha
        out["mode"] = self.mode
        out["landmarks"] = len(self.memory.landmarks)
        out["avoid"] = self.memory.avoid_lines()
        if self.spatial is not None:
            out["spatial"] = self.spatial.finish()  # writes spatial.json + spatial.png into the attempt evidence
        if self.progression is not None:
            out["progression"] = self.progression.summary()
        if self.advisor is not None:
            out["control"] = "advisory"
            out["advisory"] = self.advisor.summary()
        return out


__all__ = ["CommanderPlanner", "PlannerDeps", "Ticket", "Trigger", "Verdict"]
