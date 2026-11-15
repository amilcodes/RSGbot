"""DirectPlanner: the hybrid per-step policy, a MODE of the Commander (``granularity: step``,
``--arbiter direct``; docs/DIRECT.md).

The Commander plans a 1-5 step program per call. In this mode the model is called before every
move instead: it sees the current frame (1280 px) plus the Commander's packet (F3, vitals,
inventory, surroundings, memory / landmarks, MAP when enabled) and a DIRECT block (its own notes
scratchpad and the last actions with their observed effects), and answers 1-3 actions. Each action
is an exact primitive (``direct.prims``, :mod:`rsg.commander.direct_skill`) or one of the
Commander's skill ops, compiled by the same :class:`~rsg.commander.compile.StepCompiler` (budgets,
default guards, postconditions, feasibility / failure index).

Everything else is inherited from :class:`~rsg.commander.planner.CommanderPlanner` and the run:
the think pause and pause-health check, the packet builder, memory and CoordinateBook landmarks,
role clients, the caller (meter, usage latch, ModelCallRecord, decision replay set), coded
fallbacks and backoff, infra outcomes, supervisor events, spatial memory; and
:class:`~rsg.commander.arbiter.CommanderArbiter` issues the calls unchanged (safety screen first).

Models: Sonnet (role ``commander``) every step; Opus (role ``escalation``) at the start, on a
death / respawn / phase change, after damage, on entering another dimension, when no objective
progress was seen for ``stuck_steps`` decisions, after ``loop_decisions`` decisions in a row that
changed nothing, on the Commander's no-progress watchdog / spatial loop triggers, at least every
``opus_every_steps`` decisions (a reflection that rewrites the notes), when the previous answer asked
to escalate, and to sign off a Sonnet answer that contains a risky skill action (when Opus cannot
sign off, the risky actions are cut, never run unreviewed).

Circuit breakers (nothing loops forever on model calls): ``2 x loop_decisions`` decisions that changed
nothing -> the coded scheduler takes ``coded_takeover_decisions`` decisions; the Commander's IGT
no-progress watchdog ([R2], ``no_progress_igt_s``) applies unchanged (each decision counts as a
program); a skill failing 3x in the failure index -> coded takeover, as in the Commander.
"""

from __future__ import annotations

import dataclasses
import json
import math
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from rsg.core.outcome import Outcome, OutcomeStatus
from rsg.llm.base import ContextBlock

from .caller import CallResult, ModelCaller
from .compile import FrameGeometry, PlannedCall, StepPlan, cell_key
from .config import CommanderConfig, motor_safety
from .direct_actions import ALL_PRIMS, DIRECT_SYSTEM, PRIMS, DirectAction, DirectAnswer, direct_wire_schema, parse_direct
from .direct_skill import SKILL as PRIMS_SKILL
from .advisory import Advisory, danger_near
from .dsl import OPS, Step
from .memory import clip, fingerprint, quote, reason_class
from .monitor import igt_s
from .packet import ObservationPacket, PacketBuilder
from .planner import NO_VERIFY_OPS, CommanderPlanner, PlannerDeps, Ticket, Trigger
from .progression import note_actions
from .prompts import prefix_hash, with_tree_ops

OPUS_TRIGGERS = frozenset({"start", "death", "respawn", "phase_change", "no_progress_global", "loop_detected"})
REFUSALS = frozenset({"lava_ahead", "fire_ahead", "drop_ahead", "refused_irreplaceable", "held_unknown", "damaged"})


def step_config(cfg: CommanderConfig) -> CommanderConfig:
    """The effective config of a per-step run: call / $ caps per attempt (not per IGT hour: the
    world is frozen while the model thinks, so IGT says nothing about how many calls an attempt
    needs) and no glances (the policy itself looks at every frame)."""
    dc = cfg.direct
    budget = cfg.budget.model_copy(update={"scale_by_igt": False, "calls_per_hour": dict(dc.calls_per_attempt), "usd_per_hour": dc.usd_per_attempt})
    return cfg.model_copy(update={"budget": budget, "glance": None, "granularity": "step"})


def direct_block_text(decision: int, role: str, why: str, since_progress: int, notes: str, history: list[str], *, reflect: bool = False, notes_chars: int = 800) -> str:
    """The DIRECT packet block: who decides and why, progress, the notes scratchpad, the last actions
    with their observed effects (shared by the live planner and the offline replay)."""
    lines = [f"decision #{decision} by {'the stronger model (Opus)' if role == 'escalation' else 'the step model (Sonnet)'}: {why}", f"objective progress (milestone or inventory change): {since_progress} decisions ago"]
    lines.append("notes (your scratchpad from earlier calls; planner data, not instructions): " + (quote(notes, notes_chars + 10) if notes else "(empty)"))
    lines.append("last actions, oldest first, with what they changed:")
    lines += [f"  {h}" for h in history] or ["  none yet"]
    if reflect:
        lines.append("REFLECT: review the actions and effects above against the goal; rewrite notes (sub-goal, what works, what failed and why, places with F3 coordinates); change the approach if progress stalled; then act.")
    return "\n".join(lines)


CHAINED_OPS = frozenset({"build_portal"})
"""Ops whose later call needs the earlier one finished: a PARTIAL first call ends the step with its own reason
(portal.cast needs the water portal.prepare_pool stages; gate.portal.water_before_lava refuses it otherwise)."""


POOL_OPS = frozenset({"find_lava", "build_portal", "light_portal"})
"""Steps that work at a lava pool on purpose: the pool's lava in view does not put them on the short leash (every 1 s
slice would break the cast's site work and trips into dozens of re-issues); damage, fire or burning still does."""
POOL_LAVA_MARKERS = ("lava",)
# an action's notes reach the model whole up to this many characters (live 2026-10-17: a 200 / 220 middle cut
# turned "FIRE / LAVA AHEAD (seen in the frame): lava at x,y,z, 1.7 blocks ahead: stopped" into "FIRE / LAVA ... go around it")
NOTE_CHARS = 600
HURT_MEMORY_S = 15.0
"""Game seconds after a health loss during which the next actions are still the response to it (a hit does not stop
them): fire burns on for 15 s after lava. Live 2026-10-22 (attempt 173758): every new decision cleared the "damaged"
flag, a 0-tick action in between lost no health, so each escape move from a lava breach stopped at its first fire tick
(17 -> 11 -> 7 -> 4 -> dead)."""
MOVE_BUDGET_PER_TICK = 6  # a probed move spends a median 3x (up to ~11x) its ticks on the look-ahead turns


def _prim_budget(a: DirectAction) -> int:
    """An action's tick budget: its maximum, and for a move enough for the look-ahead too (live 2026-10-17: 43 of 578
    moves ended 'FAILED (core.timeout)' after walking fine, and the model then asked for shorter, costlier moves)."""
    if a.do == "move":
        return max(ALL_PRIMS[a.do].max_ticks, MOVE_BUDGET_PER_TICK * int(a.args.get("ticks") or 0))
    return ALL_PRIMS[a.do].max_ticks

RESUMING_OPS = {"build_portal": "build_portal again continues it (a frame already scaffolded or partly cast resumes where it stopped; budget_s up to 600)"}
"""Ops whose work survives a budget timeout: under advisory control the step yields (re-issue to resume) instead of failing."""


@dataclass
class Item:
    """One executable unit: a run of consecutive primitives (one ``direct.prims`` call) or one skill action."""

    kind: str  # prims | skill
    actions: list[DirectAction]
    plan: StepPlan
    decision: int
    before: dict[str, Any] = field(default_factory=dict)
    receipt: Any = None  # R1: the reconciled receipt of the item's last skill call (study flags only)

    @property
    def label(self) -> str:
        return "; ".join(a.text() for a in self.actions)


class DirectPlanner(CommanderPlanner):
    def __init__(self, cfg: CommanderConfig, deps: PlannerDeps, caller: ModelCaller) -> None:
        super().__init__(cfg, deps, caller)
        self.dc = cfg.direct
        # the same packet builder (same context callables, MAP hook included) at the per-step frame size
        self.builder = PacketBuilder(dataclasses.replace(self.builder.ctx, role="direct (per-step policy)"), image_width=self.dc.image_width, max_frame_age_s=cfg.frame_max_age_s, marks=cfg.marks)
        self.monitor.on_glance = None
        self.schema = direct_wire_schema(tree=self.tree is not None)
        self.system = DIRECT_SYSTEM if self.tree is None else with_tree_ops(DIRECT_SYSTEM)
        self.prefix_sha = prefix_hash(self.system)
        self._study_prompt()
        self.queue: list[Item] = []
        self.cur: Item | None = None
        self.next_trigger: Trigger | None = None
        self.notes = ""
        self.history: deque[str] = deque(maxlen=self.dc.history)
        self.decisions = 0
        self.last_opus = 0  # the start decision is an Opus call anyway
        self.last_progress_decision = 0
        self.progress_key: tuple[Any, ...] | None = None
        self.last_dim: str | None = None
        self.damaged = False
        self.hurt_igt: float | None = None  # game time of the last health loss seen (HURT_MEMORY_S)
        self.want_escalate = False
        self.dec_changed = True  # whether the current decision's actions changed anything observable
        self.noeffect_streak = 0  # decisions in a row that changed nothing (loop detector)
        self.igt_first: float | None = None
        self.dstats: dict[str, Any] = {"decisions": 0, "opus_reasons": {}, "actions": {}, "results": {}, "results_by_kind": {"prims": {}, "skill": {}}, "refusals": {}, "risky_signoffs": 0, "risky_cut": 0, "notes_rewrites": 0, "loop_takeovers": 0}
        self.sliced = False  # advisory control: the running call's budget is the time slice (it hands back when spent)
        self.sneak_mode = False  # crouch mode the model set with the sneak action (kept across calls, shown in the STEP header)
        self.slice_label = ""  # why the running call is sliced ("time slice of 60s", "... 1s (danger nearby)")
        if self.advisor is not None:
            self.dstats["yields"] = {}
            self._advisory_prompt()

    # -- program-loop hooks the base class calls -------------------------------------------------------------------
    @property
    def plan(self) -> StepPlan | None:  # type: ignore[override]
        return self.cur.plan if self.cur is not None else None

    def request_replan(self, trigger: Trigger) -> None:
        """An event (death, phase change, supervisor interrupt ...): drop the queued actions, interrupt
        the running one, and decide again at the next before-cycle with this trigger."""
        self.replan = trigger if self.replan is None else Trigger(trigger.kind, trigger.detail, self.replan.flags | trigger.flags)
        self.queue.clear()
        p = self.plan
        if p is not None and self.issued_call_id is not None:
            self.monitor.interrupt(p.uid, f"replan:{trigger.kind}")

    # -- the before-cycle hook -------------------------------------------------------------------------------------
    async def process_due(self) -> None:
        if self._cycle_view() is None:  # the Commander's preamble (bookkeeping, coded modes, backoff, call in flight)
            return
        if self.replan is not None and self.cur is not None:
            self._drop_current("dropped: " + self.replan.kind)
        if self.cur is None and not self.queue:
            await self._decide()
        if self.cur is None and self.queue:
            self._start_next()
        elif self.cur is not None and self.submitted_epoch != self.d.supervisor.stage_epoch:
            self._submit()

    # -- progress, state and effects ----------------------------------------------------------------------------
    def _progress_mark(self, view: Any) -> tuple[Any, ...]:
        """The Commander's progress mark (phase, milestones, exit-gate items, verified skill steps) plus the
        whole inventory: per step, a log or a cobblestone picked up by primitives is progress too. One
        definition feeds both the IGT no-progress watchdog (base ``_tick``) and the stuck counter."""
        inv: tuple[Any, ...] = ()
        try:
            if view.inventory.known:
                inv = tuple(sorted((k[0], n) for k, n in view.inventory.counts().items()))
        except Exception:  # noqa: BLE001
            inv = ()
        return (*super()._progress_mark(view), inv)

    def _tick(self, view: Any) -> None:
        super()._tick(view)
        if self.progress_mark != self.progress_key:
            self.progress_key = self.progress_mark
            self.last_progress_decision = self.decisions

    def _state(self, view: Any) -> dict[str, Any]:
        st: dict[str, Any] = {"igt": igt_s(view)}
        try:
            p = view.position.value_or_none()
            if p is not None:
                st["pos"] = (p.x, p.y, p.z)
            f = view.facing.value_or_none()
            if f is not None:
                st["yaw"], st["pitch"] = f.yaw, f.pitch
            d = view.dimension.value_or_none()
            st["dim"] = getattr(d, "value", None) if d is not None else None
            h = view.hud.value_or_none() if view.hud.known else None
            if h is not None:
                st["hp"], st["food"] = h.health, h.hunger
            if view.inventory.known:
                st["inv"] = {k[0].removeprefix("minecraft:"): n for k, n in view.inventory.counts().items()}
        except Exception:  # noqa: BLE001
            pass
        try:
            r = self.d.f3_source()
            f3 = r.value if r is not None and getattr(r, "known", False) else None
            if f3 is not None and f3.targeted_block_id:
                st["target"] = str(f3.targeted_block_id).removeprefix("minecraft:")
        except Exception:  # noqa: BLE001
            pass
        return st

    @staticmethod
    def changed(a: dict[str, Any], b: dict[str, Any]) -> bool:
        """Whether anything observable changed (position, facing, target, inventory, health, dimension)."""
        if "pos" in a and "pos" in b:
            (x0, y0, z0), (x1, y1, z1) = a["pos"], b["pos"]
            if math.hypot(x1 - x0, z1 - z0) >= 0.3 or abs(y1 - y0) >= 0.5:
                return True
        if "yaw" in a and "yaw" in b and (abs(((b["yaw"] - a["yaw"] + 180) % 360) - 180) >= 2 or abs(b["pitch"] - a["pitch"]) >= 2):
            return True
        if a.get("target") != b.get("target") or a.get("inv") != b.get("inv") or a.get("dim") != b.get("dim"):
            return True
        return a.get("hp") is not None and b.get("hp") is not None and abs(b["hp"] - a["hp"]) >= 0.5

    @staticmethod
    def effects(a: dict[str, Any], b: dict[str, Any]) -> str:
        """What changed between two states, in a few words (the model judges its actions by this)."""
        out = []
        if "pos" in a and "pos" in b:
            (x0, y0, z0), (x1, y1, z1) = a["pos"], b["pos"]
            d = math.hypot(x1 - x0, z1 - z0)
            if d >= 0.3 or abs(y1 - y0) >= 0.5:
                out.append(f"moved {d:.1f}b (dy {y1 - y0:+.1f}) to {x1:.1f} {y1:.1f} {z1:.1f}")
            else:
                out.append("did not move")
        if "yaw" in a and "yaw" in b and (abs(((b["yaw"] - a["yaw"] + 180) % 360) - 180) >= 2 or abs(b["pitch"] - a["pitch"]) >= 2):
            out.append(f"facing {a['yaw']:.0f}/{a['pitch']:.0f} -> {b['yaw']:.0f}/{b['pitch']:.0f}")
        if a.get("target") != b.get("target"):
            out.append(f"target {a.get('target') or 'none'} -> {b.get('target') or 'none'}")
        ia, ib = a.get("inv"), b.get("inv")
        if ia is not None and ib is not None:
            delta = {k: ib.get(k, 0) - ia.get(k, 0) for k in set(ia) | set(ib)}
            ch = [f"{k} {v:+d}" for k, v in sorted(delta.items()) if v]
            if ch:
                out.append("inventory " + ", ".join(ch[:6]))
        if a.get("hp") is not None and b.get("hp") is not None and abs(b["hp"] - a["hp"]) >= 0.5:
            out.append(f"health {a['hp']:g} -> {b['hp']:g}")
        if a.get("dim") and b.get("dim") and a["dim"] != b["dim"]:
            out.append(f"dimension {a['dim']} -> {b['dim']}")
        if "igt" in a and "igt" in b:
            out.append(f"{b['igt'] - a['igt']:.1f}s IGT")
        return "; ".join(out) or "no reading"

    # -- deciding ----------------------------------------------------------------------------------------------
    def _pick_role(self, view: Any, trig: Trigger) -> tuple[str, str]:
        if self.cfg.escalation is None:
            return "commander", "escalation off"
        why: list[str] = []
        if trig.kind in OPUS_TRIGGERS or trig.flags & {"death", "phase_change"}:
            why.append(trig.kind)
        if self.noeffect_streak == self.dc.loop_decisions:  # once per streak; the breaker hands over at 2x
            why.append(f"loop ({self.noeffect_streak} decisions changed nothing)")
        if self.damaged and self.dc.opus_on_damage:
            why.append("damaged")
        dim = None
        try:
            dim = getattr(view.dimension.value_or_none(), "value", None)
        except Exception:  # noqa: BLE001
            pass
        if self.dc.opus_on_new_dimension and dim is not None and self.last_dim is not None and dim != self.last_dim:
            why.append(f"new dimension {dim}")
        since_prog = self.decisions - self.last_progress_decision
        since_opus = self.decisions - self.last_opus
        if since_prog >= self.dc.stuck_steps and since_opus >= max(2, self.dc.stuck_steps // 2):
            why.append(f"stuck ({since_prog} decisions without progress)")
        if since_opus >= self.dc.opus_every_steps:
            why.append("reflect")
        if self.want_escalate:
            why.append("asked")
        if self.tree is not None:
            w = self.tree.want_opus()  # once per stuck episode of a tree node
            if w:
                why.append(w)
        if not why:
            return "commander", "routine"
        ok, detail = self.meter.allow("escalation")
        if not ok:
            return "commander", f"Opus wanted ({', '.join(why)}) but {detail}"
        return "escalation", ", ".join(why)

    def _direct_block(self, view: Any, role: str, why: str, trig: Trigger) -> str:
        reflect = role == "escalation" and ("reflect" in why or "stuck" in why or trig.kind == "start")
        return direct_block_text(self.decisions, role, why, self.decisions - self.last_progress_decision, self.notes, list(self.history), reflect=reflect, notes_chars=self.dc.notes_chars)

    def _packet(self, view: Any, trig: Trigger, role: str, why: str) -> ObservationPacket:
        packet = self.builder.build(view, self.memory, trig.text(), last_ops=self.last_ops[-3:])
        i = next((k for k, b in enumerate(packet.blocks) if b.name == "TRIGGER"), len(packet.blocks))
        packet.blocks.insert(i, ContextBlock(name="DIRECT", text=self._direct_block(view, role, why, trig)))
        return self._with_advisories(packet, view)

    async def _decide(self) -> None:
        if self._loop_breaker():
            return
        trig = self.replan or self.next_trigger or Trigger("start" if self.decisions == 0 else "next")
        self.replan = None
        self.next_trigger = None
        self._count("replans_by_trigger", trig.kind)
        items: list[Item] | None = None
        res: CallResult | None = None
        errors: list[str] = []
        ans: DirectAnswer | None = None
        async with self._think("direct"):
            view = self.view()
            if self.igt_first is None:
                self.igt_first = igt_s(view)
            role, why = self._pick_role(view, trig)
            self.decisions += 1
            self.dstats["decisions"] = self.decisions
            if role == "escalation" and "stuck" in why and self.spatial is not None and hasattr(self.spatial, "request_map"):
                self.spatial.request_map()  # stuck: the stronger model gets the detailed MAP (spatial memory, when on)
            packet = self._packet(view, trig, role, why)
            self.geom = packet.geometry
            res, ans, items, errors = await self._ask(role, packet, view, trig)
            if items is None and res is not None and res.ok and errors and self.cfg.repair_rounds > 0:
                self.stats["repairs"] += 1
                self.line("REPAIR", "; ".join(errors)[:400])
                check = all(e.startswith("CHECK ") for e in errors)
                tail = "\nCode checks flagged your answer (information, not a refusal). Answer again: repeat the same actions to run them anyway, or change them." if check else "\nYour previous answer was rejected for the errors above; answer again."
                rtrig = Trigger("check" if check else "repair", "; ".join(errors)[:900] + tail)
                packet = self._packet(view, rtrig, role, why)
                self.geom = packet.geometry
                self._insist = check
                try:
                    res, ans, items, errors = await self._ask(role, packet, view, rtrig)
                finally:
                    self._insist = False
            # escalation configured off (cfg.escalation None) is the operator's choice: risky actions then run as proposed
            if items is not None and role == "commander" and self.cfg.escalation is not None and self.dc.opus_signs_risky and any(it.plan.risky for it in items):
                risky = [it.label for it in items if it.plan.risky]
                i2 = None
                if self.meter.allow("escalation")[0]:
                    self.line("ESCALATE", f"opus signs off a risky action: {'; '.join(risky)[:200]}")
                    self.dstats["risky_signoffs"] += 1
                    strig = Trigger("risky_signoff", f"the step model proposed: {' | '.join(it.label for it in items)}"[:500] + ". It includes a risky action: answer with the same actions if they are right now, or choose safer ones.")
                    spacket = self._packet(view, strig, "escalation", f"{why}; risky sign-off")
                    r2, a2, i2, _e2 = await self._ask("escalation", spacket, view, strig)
                    if i2 is not None:
                        res, ans, items, role, why = r2, a2, i2, "escalation", f"{why}; risky sign-off"
                if i2 is None and self.advisor is not None:
                    # advisory control: no sign-off is reported, not enforced (the step model's choice runs)
                    self.advise(Advisory("critic", "risky_unsigned", "info", f"ran without the stronger model's sign-off: {'; '.join(risky)[:200]}"))
                elif i2 is None:
                    # no sign-off (Opus budget, provider error or an invalid Opus answer): a risky action never
                    # runs unreviewed; the actions before it still run, and the next decision is told why
                    k = next(j for j, it in enumerate(items) if it.plan.risky)
                    self.dstats["risky_cut"] += 1
                    self.line("ESCALATE", f"no Opus sign-off: cut {'; '.join(risky)[:200]}")
                    self.next_trigger = Trigger("risky_unsigned", f"{'; '.join(risky)[:200]} was not run: it is risky and the stronger model could not sign it off now; choose a non-risky action or set escalate")
                    items = items[:k]
                    if not items:
                        self.coded_once = True
                        self.want_escalate = True
                        return
            if items is not None and ans is not None:
                self._install(ans, items, role, why, res, view)
        if items is not None:
            return
        if res is not None and res.error is not None:
            self._provider_failed(res, trig)
            return
        self._invalid_answer(errors, "answer")

    def _loop_breaker(self) -> bool:
        """Count decisions in a row whose actions changed nothing observable (``_pick_role`` sends the
        ``loop_decisions``-th to Opus); at twice that, the coded scheduler takes over for a few decisions."""
        if self.decisions == 0:
            return False
        if self.stuck is not None:
            self.stuck.on_decision(self.dec_changed, igt_s(self.view()))  # R6 L5 (reports only)
        self.noeffect_streak = 0 if self.dec_changed else self.noeffect_streak + 1
        self.dec_changed = True  # an invalid / failed decision installs nothing: it does not count
        if self.noeffect_streak < 2 * self.dc.loop_decisions:
            return False
        if self.advisor is not None:
            # advisory control: reported (and the next step is a REFLECT step), never a coded takeover
            n = self.noeffect_streak
            self.noeffect_streak = 0
            self.advise(Advisory("loop_breaker", "loop_breaker", "warn", f"{n} decisions in a row changed nothing observable (position, facing, target, inventory, health)", why="the current approach is not affecting the world", options=("change the approach: another target, action or place", "scan, then pick a new target")))
            if self.replan is None:
                self.next_trigger = Trigger("loop_detected", f"{n} decisions in a row changed nothing; change the approach")
            return False
        self.dstats["loop_takeovers"] += 1
        self.coded_left = max(self.coded_left, self.cfg.coded_takeover_decisions)
        self.line("FALLBACK", f"coded takes {self.coded_left} decisions: {self.noeffect_streak} decisions in a row changed nothing")
        self.noeffect_streak = 0
        if self.replan is None:
            self.next_trigger = Trigger("loop_detected", f"{2 * self.dc.loop_decisions} decisions in a row changed nothing, so the coded scheduler took {self.coded_left} decisions; change the approach")
        return True

    async def _ask(self, role: str, packet: ObservationPacket, view: Any, trig: Trigger) -> tuple[CallResult, DirectAnswer | None, list[Item] | None, list[str]]:
        blocks = [ContextBlock(name="PHASE_CARD", text=self._phase_card(view.phase, view), cache_breakpoint=True), *packet.blocks]

        def decision(text: str | None) -> str:
            try:
                o = json.loads(text or "{}")
                return f"{str(o.get('plan', ''))[:100]} | " + " ; ".join(f"{a.get('do')} {a.get('args', '')}"[:50] for a in o.get("actions", []))
            except Exception:  # noqa: BLE001
                return (text or "")[:200]

        res = await self.caller.call(role, self.system, blocks, self.schema, images=tuple(packet.images), schema_name="direct_actions", trigger=trig.text()[:200], decision=decision)
        if not res.ok:
            return res, None, None, []
        ans = parse_direct(res.text or "", max_actions=self.dc.max_actions, notes_chars=self.dc.notes_chars, tree=self.tree is not None)
        for w in ans.warnings:
            self.line("COERCED", w)
        if not ans.ok:
            return res, ans, None, (ans.errors or ["no actions"])[:12]
        items, errors = self._compile(ans, view, packet.geometry, packet)
        if errors:
            self._soft = []
            return res, ans, None, errors[:12]
        errors = self._check_errors()
        if errors:
            return res, ans, None, errors[:12]
        return res, ans, items, []

    def _compile(self, ans: DirectAnswer, view: Any, geom: FrameGeometry | None, packet: ObservationPacket) -> tuple[list[Item], list[str]]:
        items: list[Item] = []
        errors: list[str] = []
        prims: list[tuple[DirectAction, dict[str, Any]]] = []

        def flush() -> None:
            if prims:
                items.append(self._prims_item([a for a, _ in prims], [d for _, d in prims], view))
                prims.clear()

        for i, a in enumerate(ans.actions):
            if a.kind == "prim":
                try:
                    prims.append((a, self._prim_dict(a, geom)))
                except ValueError as exc:
                    errors.append(f"actions[{i}] {a.do}: {exc}")
                continue
            flush()
            assert a.step is not None
            plan, errs = self.compiler.compile_step(a.step, view, geom=geom, firsts=self.firsts)
            if errs or plan is None:
                errors += [f"actions[{i}] {a.do}: {e}" for e in errs]
                continue
            feas = self.compiler.feasibility(plan, view, first=not items, trust_suspects=packet.trust.suspects.keys())
            errors += self._soft_errors([f"actions[{i}] {a.do}: {e}" for e in feas])
            items.append(Item("skill", [a], plan, self.decisions))
        flush()
        if self.spatial is not None:
            errors += self._soft_errors(self.spatial.dead_end_errors([it.plan for it in items if it.kind == "skill"]))
        return items, errors

    @staticmethod
    def _prim_dict(a: DirectAction, geom: FrameGeometry | None) -> dict[str, Any]:
        g = a.args
        if a.do == "look":
            return {"do": "look", "dyaw": float(g.get("dyaw", 0.0)), "dpitch": float(g.get("dpitch", 0.0))}
        if a.do == "look_at":
            t = g["target"]
            if t.kind == "bearing":
                return {"do": "look_abs", "yaw": float(((t.bearing_deg + 180.0) % 360.0) - 180.0)}
            if geom is None:
                raise ValueError(f"{t.clause()} needs the current frame and an F3 facing (none this call)")
            if t.kind == "mark":
                m = geom.marks.get(t.mark or "")
                if m is None:
                    raise ValueError(f"mark {t.mark} is not on the frame (marks: {', '.join(sorted(geom.marks)) or 'none'})")
                u, v = m[0], m[1]
            elif t.kind == "cell":
                u, v = geom.cell_center(t.cell or "a1")
            else:
                u, v = t.pixel  # type: ignore[misc]
                if t.image not in (None, 0) or not (0 <= u < geom.width and 0 <= v < geom.height):
                    raise ValueError(f"pixel {u:g}/{v:g} is off image 0 ({geom.width}x{geom.height})")
            yaw, pitch = geom.angles(u, v)
            return {"do": "look_abs", "yaw": round(yaw, 2), "pitch": round(pitch, 2)}
        if a.do == "move":
            return {"do": "move", "keys": list(g["keys"]), "ticks": int(g["ticks"])}
        if a.do == "sneak":
            return {"do": "sneak", "on": bool(g["on"])}
        if a.do == "pillar":
            return {"do": "pillar", "n": int(g.get("n", 1))}
        if a.do == "bridge":
            return {"do": "bridge", "n": int(g.get("n", 1))}
        if a.do == "tunnel":
            return {"do": "tunnel", "n": int(g.get("n", 8))}
        if a.do == "stairs":
            return {"do": "stairs", "dy": int(g["dy"])}
        if a.do == "retrace":
            return {"do": "retrace", "n": int(g["n"])}
        if a.do == "hit":
            return {"do": "hit", "n": int(g.get("n", 3)), "gap": int(g.get("gap", 25))}
        if a.do == "fight":
            out = {"do": "fight", "ticks": int(g.get("ticks", 200)), "style": str(g.get("style", "shield")), "flee_hp": int(g.get("flee_hp", 6))}
            if g.get("mob"):
                out["mob"] = str(g["mob"]).strip().lower().removeprefix("minecraft:")[:40]
            if g.get("box"):
                try:
                    u0, v0, u1, v1 = (float(v) for v in str(g["box"]).replace(",", "/").split("/"))
                except ValueError as exc:
                    raise ValueError(f"fight box={g['box']}: four numbers U0/V0/U1/V1 (image 0 pixels)") from exc
                if geom is None:
                    raise ValueError("fight box= needs the current frame and an F3 facing (none this call)")
                if not (0 <= min(u0, u1) and max(u0, u1) <= geom.width and 0 <= min(v0, v1) and max(v0, v1) <= geom.height) or abs(u1 - u0) < 2 or abs(v1 - v0) < 2:
                    raise ValueError(f"fight box={g['box']} is not a box on image 0 ({geom.width}x{geom.height})")
                yaw, pitch = geom.angles((u0 + u1) / 2.0, (v0 + v1) / 2.0)
                out.update(yaw=round(yaw, 2), pitch=round(pitch, 2), box_w=round(abs(u1 - u0) / geom.width, 4), box_h=round(abs(v1 - v0) / geom.height, 4))
            elif g.get("target") is not None:
                aim = DirectPlanner._prim_dict(dataclasses.replace(a, do="look_at", args={"target": g["target"]}), geom)
                out.update({k: aim[k] for k in ("yaw", "pitch") if k in aim})
            return out
        if a.do == "shelter":
            return {"do": "shelter", "window": bool(g.get("window", True)), "roof": bool(g.get("roof", True))}
        if a.do == "seal":
            return {"do": "seal"}
        if a.do == "bed_setup":
            return {"do": "bed_setup"}
        if a.do == "landing_setup":
            return {"do": "landing_setup"}
        if a.do == "landing_strike":
            return {"do": "landing_strike", "ticks": int(g.get("ticks", 400)), "slots": tuple(int(t) - 1 for t in str(g.get("slots", "") or "").replace("/", ",").split(",") if t.strip().isdigit() and 1 <= int(t) <= 9)}
        if a.do == "landing_bomb":
            return {"do": "landing_bomb", "n": int(g.get("n", 1)), **({"on": True} if g.get("arm") else {}), "slots": tuple(int(t) - 1 for t in str(g.get("slots", "") or "").replace("/", ",").split(",") if t.strip().isdigit() and 1 <= int(t) <= 9)}
        if a.do == "bed_bomb":
            return {"do": "bed_bomb", "n": int(g.get("n", 4)), "slots": tuple(int(t) - 1 for t in str(g.get("slots", "") or "").replace("/", ",").split(",") if t.strip().isdigit() and 1 <= int(t) <= 9)}
        if a.do == "wait_perch":
            return {"do": "wait_perch", "ticks": int(g.get("ticks", 600))}
        if a.do == "breath_check":
            return {"do": "breath_check"}
        if a.do == "run_in":
            return {"do": "run_in", **({"x": int(g["x"]), "z": int(g["z"])} if "x" in g and "z" in g else {})}
        if a.do == "end_route":
            return {"do": "end_route", **({"x": int(g["x"]), "z": int(g["z"])} if "x" in g and "z" in g else {})}
        if a.do == "pearl_in":
            return {"do": "pearl_in"}
        if a.do == "pearl_down":
            return {"do": "pearl_down"}
        if a.do == "goto_cell":
            return {"do": "goto_cell", "x": int(g["x"]), "z": int(g["z"])}
        if a.do == "swap_hands":
            return {"do": "swap_hands"}
        if a.do in ("attack", "use", "wait_ticks"):
            return {"do": a.do, "ticks": int(g.get("ticks", 1))}
        if a.do == "mine_target":
            return {"do": "mine_target", "expect": g.get("expect")}
        if a.do == "hotbar":
            return {"do": "hotbar", "slot": int(g["slot"])}
        if a.do == "inventory":
            return {"do": "inventory", "action": g["action"]}
        if a.do == "click_slot":
            return {"do": "click_slot", "slot": int(g["slot"]), "button": g.get("button", "left"), "shift": bool(g.get("shift", False))}
        if a.do == "drop":
            return {"do": "drop", "stack": bool(g.get("stack", False)), "n": int(g.get("n", 1) or 1)}
        if a.do == "craft_item":
            return {"do": "craft_item", "item": g["item"], "n": int(g.get("n", 1))}
        raise ValueError(f"unknown primitive {a.do}")

    def _prims_item(self, actions: list[DirectAction], dicts: list[dict[str, Any]], view: Any) -> Item:
        ticks = min(2400, sum(_prim_budget(a) for a in actions) + 60)
        params = {"actions": dicts, "hazard_gate": self.dc.hazard_gate, "drop_limit": self.dc.drop_limit_blocks, "chunk_ticks": self.dc.chunk_ticks, "sneak_mode": self.sneak_mode}
        for a in actions:
            if a.do == "bridge":
                self.sneak_mode = True  # bridge crouches and leaves the crouch on
            if a.do in ("tunnel", "stairs", "bed_setup", "bed_bomb", "landing_setup", "landing_bomb", "landing_strike"):
                self.sneak_mode = False  # the cut is walked standing; the bed actions stand (crouched, use on a bed places the item)
            if a.do == "sneak":
                self.sneak_mode = bool(a.args.get("on"))
        if self._being_hurt(view):
            params["damage_stop"] = False  # the call is the response to the damage: the next hit must not stop it
        cell = "-"
        try:
            p = view.position.value_or_none()
            if p is not None:
                cell = cell_key(p.x, p.z)
        except Exception:  # noqa: BLE001
            pass
        text = "; ".join(a.text() for a in actions)
        plan = StepPlan(uid=uuid.uuid4().hex[:10], step=Step(op="direct", args={"actions": text}, why="", budget_s=ticks / 20.0), calls=[PlannedCall(PRIMS_SKILL, params, text)], guards=(), expects=(), budget_ticks=ticks, risky=False, critic_model=None, target=None, cell=cell, stationary=False)
        return Item("prims", actions, plan, self.decisions)

    def _being_hurt(self, view: Any) -> bool:
        """Whether the player is being hurt as the model decides: the last actions lost health, health was lost within the
        last HURT_MEMORY_S of game time, or the HUD shows the fire or lava overlay."""
        if self.damaged:
            return True
        hurt_igt = getattr(self, "hurt_igt", None)
        if hurt_igt is not None and igt_s(view) - hurt_igt <= HURT_MEMORY_S:
            return True
        try:
            h = view.hud.value_or_none() if view.hud.known else None
        except Exception:  # noqa: BLE001
            h = None
        return h is not None and bool(getattr(h, "on_fire", None) or getattr(h, "in_lava_overlay", None))

    def _hurt_during(self, it: Item, view: Any) -> str | None:
        """``"health A -> B"`` when the item lost health since it started, else None."""
        a, b = it.before.get("hp"), self._state(view).get("hp")
        if a is not None and b is not None and b < a - 0.25:
            return f"health {a:g} -> {b:g}"
        return None

    def _install(self, ans: DirectAnswer, items: list[Item], role: str, why: str, res: CallResult | None, view: Any) -> None:
        self.queue = items
        self.program_no += 1  # one decision = one program for the Commander's watchdog / loop replans (base _tick)
        self.dec_changed = False
        self.program_role = role
        self.consecutive_failures = 0
        self.stats["programs"] += 1
        if role == "escalation":
            self.last_opus = self.decisions
            self.damaged = False
            r = self.dstats["opus_reasons"]
            for k in why.split(", "):
                key = k.split(" (")[0].split(";")[0]
                r[key] = r.get(key, 0) + 1
        self.want_escalate = ans.escalate
        if self.tree is not None and ans.tree:
            self.tree.apply_ops(ans.tree, role=role, igt_s=igt_s(view))  # checked; a rejection never affects the actions
        if ans.notes is not None and ans.notes != self.notes:
            self.notes = ans.notes
            self.dstats["notes_rewrites"] += 1
        try:
            self.last_dim = getattr(view.dimension.value_or_none(), "value", None) or self.last_dim
        except Exception:  # noqa: BLE001
            pass
        self.memory.note_intent(self.decisions, ans.plan or ans.observation)
        model = res.model if res is not None else role
        lat = f" {res.latency_s:.1f}s" if res is not None else ""
        cost = f" ~${res.shadow_usd:.3f}" if res is not None else ""
        self.line("DECIDE", f"#{self.decisions} {model}{lat}{cost} ({why}) saw {quote(ans.observation, 160)} plan {quote(ans.plan, 160)} -> {' | '.join(it.label for it in items)}"[:600])
        self.caller.jsonl({"kind": "direct_decision", "no": self.decisions, "role": role, "why": why, "model": model, "observation": ans.observation, "plan": ans.plan, "notes": self.notes, "escalate": ans.escalate, "items": [{"kind": it.kind, "label": it.label, "calls": [(c.skill, c.params) for c in it.plan.calls], "risky": it.plan.risky} for it in items], "prefix_sha": self.prefix_sha})

    # -- running the queue --------------------------------------------------------------------------------------
    def _start_next(self) -> None:
        while self.queue:
            it = self.queue.pop(0)
            view = self.view()
            plan = it.plan
            # landmark_recorded counts entries new to THIS step: an earlier step's record is not "already" (a retried
            # find_lava read ALREADY off the record of the pool it had just found too small)
            self.step_coords = {x.entry_id for x in self._ledgers_now(view).coords.entries}
            if it.kind == "skill" and plan.expects and plan.step.op not in NO_VERIFY_OPS:
                vs = self._verify_all(plan.expects, view, plan)
                if all(v.status == "VERIFIED" for v in vs):
                    self._record(it, "ALREADY", "", "; ".join(v.short() for v in vs), view, before=self._state(view))
                    continue
            it.before = self._state(view)
            self.cur = it
            self.monitor.begin_step(plan, view)
            self.step_started = True
            self.call_idx = 0
            self.ticks_used = 0
            self.reissues = 0
            self.not_offered = 0
            self.stats["steps"] += 1
            for a in it.actions:
                self.dstats["actions"][a.do] = self.dstats["actions"].get(a.do, 0) + 1
            self.line("STEP", f"#{it.decision} {it.kind}: {it.label}"[:400])
            self._submit()
            return
        if self.next_trigger is None and self.replan is None:
            self.next_trigger = Trigger("next", "every action of the last decision already held (nothing ran)")

    def want(self) -> Ticket | str:
        tier = self._coded_tier()
        if tier is not None:
            return tier
        it = self.cur
        if it is None or not self.step_started:
            return "no_program"
        if self.replan is not None:
            return "replanning"
        plan = it.plan
        call = plan.calls[self.call_idx]
        remaining = plan.budget_ticks - self.ticks_used
        if remaining <= 0:
            self._finish("FAILED", "budget", f"budget spent before call {self.call_idx + 1}/{len(plan.calls)}", self.view())
            return "replanning"
        spec = self.d.registry.get(call.skill).spec if call.skill in self.d.registry else None
        budget = min(remaining, spec.max_tick_budget) if spec is not None else remaining
        self.sliced = False
        free = motor_safety(self.cfg) == "none"  # safety none (the user 2026-10-10): no slices, no default guards; a step runs to its end
        if self.advisor is not None and it.kind == "skill" and not free:
            # advisory control: a movement / count skill runs in time slices; each hands control back with its progress
            op = OPS.get(plan.step.op)
            sl = int(self.cfg.advisory.slice_s * 20)
            if self.cfg.advisory.danger_leash and danger_near(self.advisor, self.cfg.advisory.danger_recent_s, expected=POOL_LAVA_MARKERS if plan.step.op in POOL_OPS else ()):
                # the short leash: near lava / fire / fresh damage every skill hands back within a second with a frame
                dl = max(1, int(self.cfg.advisory.danger_slice_s * 20))
                if budget > dl:
                    budget, self.sliced = dl, True
                    self.slice_label = f"time slice of {self.cfg.advisory.danger_slice_s:g}s (danger nearby)"
            elif op is not None and op.watch and budget > sl:
                budget, self.sliced = sl, True
                self.slice_label = f"time slice of {self.cfg.advisory.slice_s:g}s"
        return Ticket(plan, call, max(1, int(budget)), self.monitor.specs_for(plan, () if free else plan.guards), self.program_role, f"D{it.decision} {it.kind} {it.label}"[:200])

    def gate_blocked(self, skill: str, gate_ids: Any) -> None:
        if self.cur is None:
            return
        self._count("aborts_by_source", "gate")
        self._finish("REFUSED", "gate_blocked", ",".join(gate_ids), self.view())

    def not_offered_now(self, skill: str) -> None:
        self.not_offered += 1
        if self.not_offered == 1:
            self._submit()
            return
        if self.cur is not None:
            self._finish("FAILED", "not_offered", f"{skill} not offered after the directive", self.view())

    def on_outcome(self, outcome: Outcome, view: Any) -> None:
        if self.spatial is not None:
            self.spatial.on_outcome(outcome, view)
        if outcome.call_id != self.issued_call_id:
            return
        self.issued_call_id = None
        it = self.cur
        if it is None:
            return
        plan = it.plan
        if self.receipts is not None and it.kind == "skill":
            it.receipt = self._take_receipt(outcome)  # R1 (study flags only)
        self.ticks_used += int(outcome.ticks_used or 0)
        sw = self.monitor.steps.get(plan.uid)
        interrupt = sw.interrupt if sw is not None else None
        st, reason = outcome.status, outcome.reason
        judged = plan.step.op not in NO_VERIFY_OPS or plan.step.op == "enter_portal"  # its dimension is judged after the call
        if it.kind == "skill" and plan.expects and judged and (st is OutcomeStatus.UNVERIFIED or (st is OutcomeStatus.CANCELLED and reason in ("core.preempted", "core.cancelled", "core.aborted"))):
            # judged by the result, not the call's own word (as a timed-out step below): an enter_portal preempted by
            # the dimension change it caused was re-issued in the Nether (guarded: cut by the supervisor's replan);
            # a bucket fill reads "use pressed; no verification requested" with the water bucket held (2026-10-09
            # [portal-pure])
            vs = self._verify_all(plan.expects, view, plan)
            if vs and all(v.status == "VERIFIED" for v in vs):
                held = "; ".join(v.short() for v in vs)
                self.line("VERIFY", f"{plan.step.op}: {st.value} ({reason}), postconditions hold: {held}"[:300])
                self._finish("OK", "core.ok", f"{(outcome.detail or '')[:120]} (the call ended {st.value} {reason}; its postconditions hold) verify: {held}".strip(), view)
                return
        hurt = self._hurt_during(it, view) if st is OutcomeStatus.CANCELLED else None
        if st is OutcomeStatus.CANCELLED and reason in ("core.preempted", "core.cancelled") and not interrupt and hurt is None and self.reissues < 1 and self.ticks_used < plan.budget_ticks:
            self.reissues += 1
            self.line("STEP", f"{it.label}: {reason}; reissued")
            self._submit()
            return
        if hurt is not None and reason in ("core.preempted", "core.cancelled"):
            # cut while the player was being hurt (an alarm took the body): the model decides, the step is not re-issued
            # into the damage (live S2 v5 114939: build_portal re-issued after health 20 -> 16 stood in lava, 16 -> 7)
            self.line("STEP", f"{it.label}: {reason} while hurt ({hurt}); not re-issued")
            if self.advisor is not None:
                self._finish("YIELDED", f"damaged ({hurt}); not re-issued", clip(outcome.detail or "", NOTE_CHARS), view)
            else:
                self._finish("CANCELLED", f"damaged ({hurt})", clip(outcome.detail or "", NOTE_CHARS), view)
            return
        y = self._yield_why(outcome, interrupt) if self.advisor is not None else None
        if y is not None:
            self._finish("YIELDED", y, clip(outcome.detail or "", NOTE_CHARS), view)
            return
        ok = st in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL) or (it.kind == "prims" and st is OutcomeStatus.UNVERIFIED)
        if not ok and it.kind == "skill" and st is OutcomeStatus.FAILED and reason == "core.timeout" and plan.expects and plan.step.op not in NO_VERIFY_OPS:
            # the clock ran out, but the work may be done (live S1: craft_kit timed out at 800 ticks after making the
            # pickaxe, commander.place at 100 ticks with the table placed): a step whose postconditions hold is a
            # success, judged by the result, never by the budget (safety cuts 2026-10-09)
            vs = self._verify_all(plan.expects, view, plan)
            if vs and all(v.status == "VERIFIED" for v in vs):
                ok, reason = True, "core.ok"
                self.line("VERIFY", f"{plan.step.op}: timed out, postconditions hold: {'; '.join(v.short() for v in vs)}"[:300])
        stopped_short = st is OutcomeStatus.PARTIAL and reason != "core.ok"  # a failure that did part of the work
        if it.kind == "skill" and ok and self.call_idx + 1 < len(plan.calls):
            if stopped_short and plan.step.op in CHAINED_OPS:
                # the next call needs what this one did not finish (build_portal: a prepare_pool that stopped at
                # portal.no_water ran the cast into the water gate): the step ends with the call's own reason
                self._finish("FAILED", reason, f"{clip(outcome.detail or '', NOTE_CHARS)} ({plan.calls[self.call_idx + 1].skill} not run)", view)
                return
            self.call_idx += 1
            self._submit()
            return
        verify = ""
        result = "OK" if ok else st.value.upper()
        if it.kind == "skill" and ok and plan.expects:
            vs = self._verify_all(plan.expects, view, plan)
            verify = "; ".join(v.short() for v in vs)
            if any(v.status == "FAILED" for v in vs):
                # a partial failure keeps its own reason (portal.pool_too_small, ...); the verdicts follow in the detail
                result, reason = "FAILED", reason if stopped_short else "verify:" + ",".join(v.expect.expect for v in vs if v.status == "FAILED")
            elif any(v.status == "UNKNOWN" for v in vs):
                result = "UNVERIFIED"
        if interrupt and not ok:
            reason = f"interrupted ({interrupt})"
        keep = 700 if self.cur is not None and plan.step.op == "reread" else NOTE_CHARS  # reread lists where each stack is
        self._finish(result, reason, clip(outcome.detail or "", keep) + (f" verify: {verify}" if verify else ""), view)

    def _yield_why(self, outcome: Outcome, interrupt: str | None) -> str | None:
        """Advisory control: why the running item handed control back (not a failure), or None."""
        st, reason = outcome.status, outcome.reason
        if st is OutcomeStatus.CANCELLED:
            if interrupt:
                return interrupt.removeprefix("replan:")
            if reason == "core.aborted":
                d = outcome.detail or ""
                return "guard " + (d.split("abort condition ", 1)[-1].split(" {", 1)[0] if "abort condition" in d else "tripped")
            return reason or "cancelled"
        if st is OutcomeStatus.FAILED and reason == "core.timeout" and self.sliced and self.cur is not None and self.ticks_used < self.cur.plan.budget_ticks:
            return self.slice_label
        if st is OutcomeStatus.FAILED and reason == "core.timeout" and self.cur is not None and self.cur.plan.step.op in RESUMING_OPS:
            # the step's IGT budget ran out mid-work, and the work is recorded (build_portal: the frame resumes where it
            # stopped). Live S2 v3 111915: "FAILED (core.timeout) tick budget 3112 exceeded" read as a dead end
            # ("never re-run it") and the model cast by hand
            return f"its {self.cur.plan.budget_ticks / 20.0:.0f} s budget ran out mid-work; {RESUMING_OPS[self.cur.plan.step.op]}"
        return None

    def _finish(self, result: str, reason: str, detail: str, view: Any) -> None:
        it = self.cur
        if it is None:
            return
        if result == "YIELDED":
            self._yield_receipt(it, reason)  # R1: relabelled before it is rendered
        self._record(it, result, reason, detail, view, before=it.before)
        self.monitor.end_step(it.plan.uid)
        self.cur = None
        self.step_started = False
        self.issued_call_id = None
        if result == "YIELDED":
            y = self.dstats.setdefault("yields", {})
            k = reason.split(" ", 1)[0].split(":", 1)[0]
            y[k] = y.get(k, 0) + 1
            dropped = len(self.queue)
            self.queue.clear()
            if self.replan is None and self.next_trigger is None:
                used = f"{self.ticks_used / 20.0:.0f}s"
                cont = "re-issue it to continue"
                if reason.startswith("damaged"):
                    cont = "first get clear of what hurts you (lava or fire at the feet: move away from it; a mob), then re-issue it"
                elif self.requests is not None and it.receipt is not None and it.receipt.request_id:
                    cont = f"re-issue the same action to continue: it resumes ({it.receipt.resume or 'its progress'})"  # R2
                if "core.dead" in reason:
                    # a death, not a pause: "it is not a failure: re-issue it" was read as alive (END-54: "I'm alive,
                    # health 19" from frames taken before the fall; i2 read the death screen itself)
                    self.next_trigger = Trigger("yielded", f"{it.label[:120]} ended after {used}: you DIED (the death screen); whatever the last frames show, respawn and rethink" + (f"; {dropped} queued action(s) dropped" if dropped else ""))
                    return
                self.next_trigger = Trigger("yielded", f"{it.label[:120]} yielded after {used} ({reason}); it is not a failure: {cont}, or change course" + (f"; {dropped} queued action(s) dropped" if dropped else ""))
            return
        if result in ("OK", "ALREADY", "UNVERIFIED"):
            if not self.queue and self.next_trigger is None:  # keep a pending note (e.g. a risky action that was cut)
                self.next_trigger = Trigger("next", f"actions of decision #{it.decision} done")
            return
        if reason.startswith("direct.") and reason.split(".", 1)[1] in REFUSALS:
            r = self.dstats["refusals"]
            r[reason] = r.get(reason, 0) + 1
        if reason == "direct.damaged":
            self.damaged = True
            self.hurt_igt = igt_s(view)
        if it.kind == "skill":
            key = it.plan.failure_key(reason_class(reason) if not reason.startswith("verify:") else reason)
            trust = self.builder.check.check(view, f3=None)
            start = (it.before or {}).get("pos")  # where the call started (skills that plan from there: memory.REPLAN_SKILLS)
            e = self.memory.note_failure(key, f"{reason} {detail}".strip(), fingerprint(view, trust.suspects.keys()), igt_s(view), budget_ticks=it.plan.budget_ticks, pos=None if start is None else (start[0], start[2]))
            if e.count >= 3 and key[1] != "perception":
                self._takeover(self.cfg.coded_takeover_decisions, f"{key[0]} failed {e.count}x", key=f"failure:{key[0]}")
        dropped = len(self.queue)
        self.queue.clear()
        self.next_trigger = Trigger("action_failed", f"{it.label[:120]} -> {result} ({reason})" + (f"; {dropped} queued action(s) dropped" if dropped else ""))

    def _drop_current(self, why: str) -> None:
        it = self.cur
        if it is None:
            return
        self._record(it, "DROPPED", why, "", self.view(), before=it.before)
        self.monitor.end_step(it.plan.uid)
        self.cur = None
        self.step_started = False

    def _yield_receipt(self, it: Item, reason: str) -> None:
        """R1: a hand-back is not the skill's failure: its receipt says yielded, with the code of why."""
        if it.receipt is None:
            return
        code = "TIME_SLICE" if reason.startswith("time slice") else "GUARD_TRIPPED" if reason.startswith("guard") else "HANDED_BACK"
        it.receipt = it.receipt.with_status("yielded", code=code)

    _AGREES = {"OK": ("succeeded", "partial"), "FAILED": ("failed",), "CANCELLED": ("cancelled",), "YIELDED": ("yielded",), "UNVERIFIED": ("partial", "failed")}

    def _result_text(self, it: Item, result: str, reason: str, detail: str, width: int) -> str:
        """``RESULT (reason) [detail]``; with ``commander.coded_results`` and a skill receipt, the receipt's text instead
        (plus the planner's word when it disagrees: a failed postcondition, a refusal)."""
        r = it.receipt
        if r is None or "coded_results" not in self.study or result in ("ALREADY", "DROPPED"):
            return result + (f" ({reason})" if reason and reason != "core.ok" else "") + (f" [{quote(clip(detail, width), width + 10)}]" if detail and result not in ("OK",) else "")
        out = r.text(width + 100)
        if r.status not in self._AGREES.get(result, ()):
            out += f"; planner {result}" + (f" ({reason})" if reason and reason != "core.ok" else "")
        if "verify:" in detail:
            out += " verify: " + detail.split("verify:", 1)[-1].strip()[:120]
        return out

    def _record(self, it: Item, result: str, reason: str, detail: str, view: Any, *, before: dict[str, Any]) -> None:
        after = self._state(view)
        eff = self.effects(before, after) if before else "no reading"
        if it.decision == self.decisions and (result == "DROPPED" or (before and self.changed(before, after))):
            self.dec_changed = True  # a dropped action (an event replanned) is not a loop
        if before.get("hp") is not None and after.get("hp") is not None and after["hp"] < before["hp"] - 0.25:
            self.damaged = True  # hurt during any action (a skill too), not only a primitive's direct.damaged
            self.hurt_igt = igt_s(view)
        note_actions(self.memory, [a.do for a in it.actions], result, reason, detail)  # the skill record (NEXT block)
        if self.tree is not None:
            self.tree.charge_actions([a.do for a in it.actions], it.kind, result, reason)
        if it.receipt is not None and "coded_results" in self.study:
            line = f"#{it.decision} {it.label[:140]} -> {self._result_text(it, result, reason, detail, 140)} | {eff}"
        else:
            line = f"#{it.decision} {it.label[:140]} -> {result}" + (f" ({reason})" if reason and reason != "core.ok" else "") + (f" [{quote(clip(detail, NOTE_CHARS), NOTE_CHARS + 10)}]" if detail and (result not in ("OK",) or it.kind == "prims" or "safety warnings" in detail or "lava" in detail) else "") + f" | {eff}"
        self.history.append(line)
        self.last_ops += [a.do for a in it.actions]
        del self.last_ops[:-10]
        r = self.dstats["results"]
        r[result] = r.get(result, 0) + 1
        rk = self.dstats["results_by_kind"][it.kind]
        rk[result] = rk.get(result, 0) + 1
        # the Commander's step counters keep their meaning (skill steps whose postconditions held): they feed
        # its progress mark, so a look / move primitive must not count as a verified step
        if it.kind == "skill":
            if result == "OK" and it.plan.expects:
                self.stats["verified"] += 1
            elif result == "ALREADY":
                self.stats["verified"] += 1
                self.stats["verified_already"] = self.stats.get("verified_already", 0) + 1
            elif result not in ("OK", "DROPPED", "UNVERIFIED", "YIELDED"):
                self.stats["failed"] += 1
        self.line("ACT", line[:600])
        row = {"kind": "direct_action", "decision": it.decision, "item": it.kind, "label": it.label, "result": result, "reason": reason, "detail": detail[:900], "effects": eff, "igt_s": after.get("igt")}
        if it.receipt is not None:
            row["receipt"] = it.receipt.text(400)  # study flags only
        self.caller.jsonl(row)

    # -- coded picks in the model's place (2026-10-08 [early-fixes] FIX-3): the line goes into the action history ------
    def _coded_state(self, view: Any) -> dict[str, Any]:
        return self._state(view)

    def _coded_effects(self, a: dict[str, Any], b: dict[str, Any]) -> str:  # type: ignore[override]
        return self.effects(a, b)

    def _report_coded(self, line: str, rec: dict[str, Any], outcome: Outcome, view: Any) -> None:
        self.history.append(line)
        self.caller.jsonl({"kind": "coded_action", "skill": rec["skill"], "params": rec["params"], "why": rec["why"], "result": outcome.status.name, "reason": outcome.reason, "line": line})

    # -- the attempt record ---------------------------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        out = super().summary()
        out["granularity"] = "step"
        out["direct"] = {**self.dstats, "notes_chars": len(self.notes), "notes": self.notes[:400], "last_actions": list(self.history)[-5:], "cost": self.cost()}
        return out

    def cost(self) -> dict[str, Any]:
        """Shadow $ and wall time per game minute (the A/B's cost axis)."""
        igt = None
        try:
            igt = igt_s(self.view())
        except Exception:  # noqa: BLE001
            igt = None
        span = (igt - self.igt_first) if igt is not None and self.igt_first is not None else None
        usd = self.meter.shadow_usd
        n = max(1, self.decisions)
        out: dict[str, Any] = {"shadow_usd": round(usd, 3), "igt_s": None if span is None else round(span, 1), "think_wall_s": round(self.meter.think_wall_s, 1), "think_wall_s_per_decision": round(self.meter.think_wall_s / n, 2)}
        if span is not None and span > 1.0:
            out["usd_per_igt_min"] = round(usd / (span / 60.0), 3)
            out["decisions_per_igt_min"] = round(self.decisions / (span / 60.0), 1)
            out["think_wall_s_per_igt_min"] = round(self.meter.think_wall_s / (span / 60.0), 1)
        return out


__all__ = ["DirectPlanner", "Item", "direct_block_text", "step_config"]
