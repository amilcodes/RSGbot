"""Direct v2: one persistent Fable conversation per attempt (``granularity: direct2``, ``--arbiter direct2``;
docs/DIRECT_V2.md). A policy MODE of the Commander framework, OFF by default, adopted only by a live A/B.

v1 Direct (:mod:`rsg.commander.direct`) asked a fresh, stateless CLI process every step; the model kept
only an 800-char note and the last 8 action lines, and Sonnet made most decisions. Here:

* **One conversation.** Each step is one more user turn in a persistent Claude Code session
  (:class:`rsg.llm.claude_session.SessionActor`) with Fable on every step: its own earlier answers
  (``observation``, ``reasoning``, ``plan``) and frames stay in context.
* **Chapters.** A session holds at most ``direct2.chapter_steps`` steps or ``direct2.chapter_tokens`` of
  context; its last turn carries a SUMMARY REQUEST. The next session starts with a SEED turn: the story
  so far (the model's summaries), the code facts (skill record, pinned notes, and the full packet with
  landmarks / NEXT or TREE / inventory / AVOID), the last ``keep_steps`` steps with thumbnails, then the
  current frame.
* **Recovery.** A crashed / timed-out session is replaced by a SEED session and the step re-asked; an API
  error is retried once after ``api_retry_delay_s``, then reseeded; an invalid answer gets one repair turn
  in the same session; more than ``max_restarts`` restarts: v1 Direct (stateless) for the rest of the
  attempt (``infra:session`` in the record).
  Asks that come back without an answer in a row wait before the next (``no_answer_wait_s``, doubling to
  ``no_answer_wait_max_s``): with the restart budget spent (lean control stays on v2), a dead provider
  otherwise had the step re-asked at once, hundreds of times (live 2026-10-24, the Codex bridge tunnel down).
* **Inputs.** After the first turn only the packet blocks whose text changed are sent (the others are
  named ``unchanged``); an EFFECTS line computed by code (what the last actions changed, blocks broken,
  IGT used); the SOUND block (every subtitle since the last step); INVENTORY as clean counts + hotbar;
  NEXT (or TREE) on; the previous frame as a thumbnail after a move or a turn; scan views as thumbnails.
* **Actions.** v1's primitives and skill ops plus ``mine_at`` / ``clear_path_to`` / ``scan``
  (:mod:`rsg.commander.direct2_skill`); ``gather`` defaults to 20 s.

Inherited unchanged from :class:`~rsg.commander.direct.DirectPlanner` / the Commander: the think pause,
the packet builder, the queue / compile / gates / records, the loop breaker and the IGT watchdog, the
failure index and coded takeovers, the safety screen in the arbiter, supervisor events.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import math
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from rsg.llm.base import ContextBlock, LlmError, LlmImage, TokenUsage
from rsg.llm.calllog import ModelCallRecord

from .caller import CallResult, ModelCaller
from .compile import FrameGeometry, PlannedCall, StepPlan, cell_key
from .config import CommanderConfig
from .direct import NOTE_CHARS, DirectPlanner, Item, step_config
from .direct2_actions import CROSSHAIR, DIRECT2_LEAN_SYSTEM, DIRECT2_SYSTEM, LEAN_ACTIONS, SUMMARY_REQUEST, V2_ACTIONS, Direct2Answer, direct2_wire_schema, parse_direct2, skills_line
from .direct2_skill import BLOCK_SKILL, PIE_SKILL, SCAN_SKILL, ScanBuffer, ScanView
from .dsl import OPS, Step
from .memory import clip, quote
from .monitor import igt_s
from .packet import ObservationPacket, PacketBuilder, encode_bgr, prepare_frame
from .planner import PlannerDeps, Trigger
from .prompts import prefix_hash, with_tree_ops
from .sound import SoundRing

ROLE = "direct2"
SEED_TIMEOUT_FACTOR = 2.0  # a SEED turn's timeout: this times direct2.step_timeout_s
REFLECT_TRIGGERS = frozenset({"start", "death", "respawn", "phase_change", "no_progress_global", "loop_detected"})


def direct2_config(cfg: CommanderConfig) -> CommanderConfig:
    """The effective config of a v2 run: v1's per-attempt budgets (step_config), a ``direct2`` call cap, the
    progression context on (NEXT, or TREE with ``direct2.context: tree``), SOUND and the clean INVENTORY."""
    d2 = cfg.direct2
    base = step_config(cfg)
    calls = {**base.budget.calls_per_hour, ROLE: d2.calls_per_attempt}
    upd: dict[str, Any] = {"budget": base.budget.model_copy(update={"calls_per_hour": calls}), "granularity": "direct2", "sound_block": d2.sound or cfg.sound_block, "clean_inventory": d2.clean_inventory or cfg.clean_inventory}
    if d2.context == "tree":
        upd["objective_tree"] = True
    else:
        upd["progression_context"] = True
    return base.model_copy(update=upd)


@dataclass
class StepLog:
    """One step as the SEED turn of a later session replays it."""

    no: int
    igt: float
    effects: str
    facts: str
    answer: str
    thumb: LlmImage | None = None


@dataclass
class Episode:
    """Episodic memory held by code: the model's summaries and the last steps."""

    summaries: list[str] = field(default_factory=list)
    steps: deque[StepLog] = field(default_factory=lambda: deque(maxlen=6))
    notes: str = ""

    def story(self, keep: int) -> str:
        if not self.summaries:
            return "(no summary yet: the conversation restarted before a chapter ended; the steps below are what happened last)"
        old = self.summaries[-(keep + 1):-1] if keep > 0 else []
        lines = [f"earlier chapter: {quote(s, 4000)}" for s in old]
        lines.append(f"latest summary: {quote(self.summaries[-1], 4000)}")
        return "\n".join(lines)


def _thumb(img: LlmImage | None, width: int, label: str) -> LlmImage | None:
    """A smaller copy of an encoded frame."""
    if img is None:
        return None
    try:
        import cv2
        import numpy as np

        arr = cv2.imdecode(np.frombuffer(base64.b64decode(img.data_b64), dtype=np.uint8), cv2.IMREAD_COLOR)
        px = prepare_frame(arr, width)
        return encode_bgr(px, quality=75, label=label) if px is not None else None
    except Exception:  # noqa: BLE001
        return None


def _content(text: str) -> dict[str, Any]:
    return {"type": "text", "text": text}


def resolve_target(t: Any, geom: FrameGeometry | None) -> tuple[float, float]:
    """(yaw, pitch) of a pixel / cell / mark of image 0, or a bearing (pitch 0: looking level)."""
    if t.kind == "bearing":
        return float(((t.bearing_deg + 180.0) % 360.0) - 180.0), 0.0
    if geom is None:
        raise ValueError(f"{t.clause()} needs the current frame and an F3 facing (none this step)")
    if t.kind == "mark":
        m = geom.marks.get(t.mark or "")
        if m is None:
            raise ValueError(f"mark {t.mark} is not on the frame (marks: {', '.join(sorted(geom.marks)) or 'none'})")
        u, v = m[0], m[1]
    elif t.kind == "cell":
        u, v = geom.cell_center(t.cell or "a1")
    elif t.kind == "pixel":
        u, v = t.pixel
        if t.image not in (None, 0) or not (0 <= u < geom.width and 0 <= v < geom.height):
            raise ValueError(f"pixel {u:g}/{v:g} is off image 0 ({geom.width}x{geom.height})")
    else:
        raise ValueError(f"target {t.clause()} is not a point of image 0")
    yaw, pitch = geom.angles(u, v)
    return round(yaw, 2), round(pitch, 2)


SCAN_HOLD_SOUNDS = ("entity.ghast", "entity.enderman")
"""Subtitle key stems that hold the arrival pie_scan back: a ghast (its fireballs hit a player standing still in the open)
and an enderman (the scan's level views can meet its eyes and anger it: live 2026-10-29 EC2 i1, killed 20 -> 0)."""


def ghast_in_view(view: Any) -> str | None:
    """The subtitle line of a ghast or an enderman (:data:`SCAN_HOLD_SOUNDS`) in a view's subtitles ('Ghast cries
    (right)'), or None (none, or unread)."""
    from .direct_skill import subtitle_stem

    try:
        sub = view.subtitles
        lines = list(sub.value or ()) if sub.known else []
    except Exception:  # noqa: BLE001 - no subtitles channel: never holds the scan back
        return None
    for line in lines:
        if line.key is not None and subtitle_stem(line.key).startswith(SCAN_HOLD_SOUNDS):
            d = getattr(line.direction, "value", "")
            return f"{line.text} ({d})" if d and d != "none" else str(line.text)
    return None


class Direct2Planner(DirectPlanner):
    def __init__(self, cfg: CommanderConfig, deps: PlannerDeps, caller: ModelCaller) -> None:
        super().__init__(cfg, deps, caller)
        self.d2 = cfg.direct2
        self._pie_armed = bool(self.d2.auto_pie_scan_at_start)  # the next arrival in the Nether (or a start there) runs a precise pie_scan first
        self._pie_held: str | None = None  # the ghast or enderman line that last held the arrival pie_scan back
        self.sound: SoundRing | None = SoundRing() if cfg.sound_block else None
        self.lean = bool(self.d2.lean)  # lean pure control: basic actions only, no skill lists, no coded picks (the arbiter waits)
        ctx = dataclasses.replace(self.builder.ctx, role="direct2 (one conversation per attempt)", clean_inventory=bool(cfg.clean_inventory), skill_menu=not self.lean)
        if self.sound is not None:
            ctx = dataclasses.replace(ctx, sound_text=self.sound.text)
        self.builder = PacketBuilder(ctx, image_width=self.d2.image_width, max_frame_age_s=cfg.frame_max_age_s, marks=cfg.marks)
        self.schema = direct2_wire_schema(tree=self.tree is not None, actions=LEAN_ACTIONS if self.lean else None)
        base = DIRECT2_LEAN_SYSTEM if self.lean else DIRECT2_SYSTEM
        self.system = base if self.tree is None else with_tree_ops(base)
        self.prefix_sha = prefix_hash(self.system)
        self._study_prompt()  # study flags only (docs/STUDY_EARLY_GAME.md)
        self._advisory_prompt()  # advisory control only (docs/ADVISORY_CONTROL.md): the ADVISORY CONTROL prompt section
        self._route_guide_prompt()  # commander.route_guide only: the whole route as written advice
        self.scan_buffer = ScanBuffer()
        self.episode = Episode(steps=deque(maxlen=max(1, self.d2.keep_steps)))
        self.session: Any = None
        self.provider: Any = None
        self.chapter = 0
        self.chapter_turns = 0  # step turns in the current session
        self.ctx_tokens = 0
        self.need_seed = False  # the next turn opens a session with SEED (after a rotation or a failure)
        self.no_answer = 0  # asks in a row that came back without an answer (the next one waits first)
        self.rotate_due: str | None = None
        self.summary_asked = False
        self.sent: dict[str, str] = {}  # block name -> text the current session has seen
        self.effects_buf: list[str] = []  # what the actions since the last step changed
        self.prev_frame: LlmImage | None = None
        self.prev_state: dict[str, Any] = {}
        self.v1 = False  # more restarts than allowed (or no session provider): v1 Direct for the rest
        self.session_images = 0  # images / base64 bytes sent in the current session (every turn re-sends them all)
        self.session_b64 = 0
        self.lean_seed = False  # the next SEED carries no thumbnails (after the API rejected the request: 400 / 413)
        self.restart_at: deque[int] = deque()  # decision numbers of recent restarts (the restart window)
        self._bg: set[asyncio.Task[Any]] = set()  # fire-and-forget closes (kept referenced until done)
        self.last_reflect = 0
        self.dstats["results_by_kind"]["v2"] = {}
        self.d2stats: dict[str, Any] = {
            "turns": 0, "step_turns": 0, "summary_turns": 0, "repair_turns": 0, "seed_turns": 0, "chapters": 0, "restarts": 0, "restart_reasons": {},
            "api_retries": 0, "compactions": 0, "context_peak": 0, "latencies": [], "tokens": {"input": 0, "cache_read": 0, "cache_write": 0, "output": 0},
            "images": 0, "reflects": {}, "infra": None, "v1_fallback_at": None, "scan_methods": {}, "lean_seeds": 0, "ignored_summaries": 0,
        }

    # -- lifecycle --------------------------------------------------------------------------------------------
    async def process_due(self) -> None:
        ex = self.d.executive
        if getattr(ex, "halted", None) or self.d.supervisor.terminal is not None:
            await self.aclose()
        await super().process_due()

    async def aclose(self) -> None:
        """End the session (the CLI process) and the sound watcher. Idempotent."""
        s, self.session = self.session, None
        if s is not None:
            try:
                await s.close()
            except Exception:  # noqa: BLE001
                pass
        if self.sound is not None:
            self.sound.stop()

    def _tick(self, view: Any) -> None:
        super()._tick(view)
        if self.sound is not None:
            self.sound.ensure_watcher(self.d.world_model)
            self.sound.observe(view)

    # -- deciding ---------------------------------------------------------------------------------------------
    def _reflect(self, view: Any, trig: Trigger) -> str:
        """Why this step should REFLECT (v1's escalation triggers, now a flag on the step text), or ''."""
        why: list[str] = []
        if trig.kind in REFLECT_TRIGGERS or trig.flags & {"death", "phase_change"}:
            why.append(trig.kind)
        if self.noeffect_streak == self.dc.loop_decisions:
            why.append(f"loop ({self.noeffect_streak} steps changed nothing)")
        if self.damaged and self.dc.opus_on_damage:
            why.append("damaged")
        try:
            dim = getattr(view.dimension.value_or_none(), "value", None)
        except Exception:  # noqa: BLE001
            dim = None
        if dim is not None and self.last_dim is not None and dim != self.last_dim:
            why.append(f"new dimension {dim}")
        since_prog = self.decisions - self.last_progress_decision
        since = self.decisions - self.last_reflect
        if since_prog >= self.dc.stuck_steps and since >= max(2, self.dc.stuck_steps // 2):
            why.append(f"stuck ({since_prog} steps without progress)")
        if since >= self.dc.opus_every_steps:
            why.append("periodic review")
        if self.tree is not None:
            w = self.tree.want_opus()
            if w:
                why.append(w)
        return ", ".join(why)

    async def _decide(self) -> None:
        if self.v1:
            await super()._decide()
            return
        if self._loop_breaker():
            return
        if self._auto_pie_scan():
            return
        trig = self.replan or self.next_trigger or Trigger("start" if self.decisions == 0 else "next")
        self.replan = None
        self.next_trigger = None
        self._count("replans_by_trigger", trig.kind)
        res: CallResult | None = None
        ans: Direct2Answer | None = None
        items: list[Item] | None = None
        errors: list[str] = []
        async with self._think("direct2"):
            view = self.view()
            if self.igt_first is None:
                self.igt_first = igt_s(view)
            self.decisions += 1
            self.dstats["decisions"] = self.decisions
            reflect = self._reflect(view, trig)
            if reflect:
                self.last_reflect = self.decisions
                for k in reflect.split(", "):
                    key = k.split(" (")[0]
                    self.d2stats["reflects"][key] = self.d2stats["reflects"].get(key, 0) + 1
            packet = self._with_advisories(self.builder.build(view, self.memory, trig.text(), last_ops=self.last_ops[-3:]), view)
            self.geom = packet.geometry
            res, ans, items, errors = await self._ask2(packet, view, trig, reflect)
            if items is None and ans is not None and errors and res is not None and res.error is None and self.cfg.repair_rounds > 0 and not self.v1:
                self.stats["repairs"] += 1
                self.line("REPAIR", "; ".join(errors)[:400])
                self._insist = all(e.startswith("CHECK ") for e in errors)  # advisory control: a CHECK turn, not a rejection
                try:
                    res, ans, items, errors = await self._ask2(packet, view, trig, reflect, repair=errors)
                finally:
                    self._insist = False
            if items is not None and ans is not None:
                self._install2(ans, items, res, view, packet)
        if items is not None:
            return
        self._keep_summary(ans)
        if self.v1 and res is None:
            # the session gave up on this step: v1 Direct decides it at the next cycle (the arbiter waits)
            self.decisions -= 1
            self.replan = trig
            return
        if res is not None and res.error is not None:
            self._provider_failed(res, trig)
            return
        self._invalid_answer(errors, "answer")

    def _auto_pie_scan(self) -> bool:
        """On every arrival in the Nether (and at a start there) a precise pie_scan runs before the next decision: are a
        spawner or chests loaded, and their bearing to a few degrees; its result reaches the model as the step's effect.
        The user 2026-10-22: "it should do it when entering the nether every time" (live RSG-9 never located a
        fortress: its two pie_scans failed under lockstep, and it took basalt deltas for a bastion)."""
        if not self.d2.auto_pie_scan or "pie_scan" not in V2_ACTIONS:
            return False
        if self.decisions == 0 or self.replan is not None:
            return False  # after the first decision and with no replan pending: a pending trigger drops the queue (live 2026-10-22: "dropped: start")
        view = self.view()
        try:
            dim = getattr(view.dimension.value_or_none(), "value", None)
        except Exception:  # noqa: BLE001
            dim = None
        if dim != "minecraft:the_nether":
            if dim is not None:
                self._pie_armed = True
            return False
        if not self._pie_armed:
            return False
        heard = ghast_in_view(view)
        if heard is not None:
            # kept armed: it runs once no ghast is heard (live 2026-10-28 EC2 i1: restored beside a lava lake with a ghast
            # shooting, the arrival scan stood it still for 4.5 s of game time and a fireball hit it, 20 -> 14)
            if self._pie_held != heard:
                self.line("AUTO", f"arrival pie_scan held: {heard} is heard; it runs once no ghast or enderman is")
            self._pie_held = heard
            return False
        self._pie_armed = False
        self._pie_held = None
        ans = parse_direct2({"observation": "", "reasoning": "", "plan": "", "actions": [{"do": "pie_scan", "args": "directions=8", "why": "arrived in the Nether"}], "notes": None, "summary": None})
        if ans.errors or not ans.actions:
            return False
        self.queue = [self._v2_item(ans.actions[0], self.geom, view)]
        self.line("AUTO", "pie_scan directions=8 on arriving in the Nether: spawner / chests loaded nearby, and their bearing")
        return True

    async def _ensure_session(self) -> str | None:
        """A live session (opened now when needed); returns an error text when none can be had."""
        if self.session is not None and getattr(self.session, "alive", False):
            return None
        if self.provider is None:
            try:
                self.provider = self.caller.clients.get(ROLE)
            except Exception as exc:  # noqa: BLE001 - NotConfigured: no session provider (scripted runs without one, API provider)
                self._to_v1(f"no session provider: {str(exc)[:200]}")
                return "not_configured"
        try:
            self.session = await self.provider.open(self.system, self.schema, name=f"chapter{self.chapter + 1}")
        except Exception as exc:  # noqa: BLE001
            self.session = None
            return f"open failed: {type(exc).__name__}: {str(exc)[:200]}"
        self.chapter += 1
        self.chapter_turns = 0
        self.ctx_tokens = 0
        self.session_images = 0
        self.session_b64 = 0
        self.sent = {}
        self.d2stats["chapters"] = self.chapter
        if self.chapter > 1:
            self.need_seed = True
        self.line("SESSION", f"chapter {self.chapter} opened" + (f" in {self.session.connect_s:.1f}s" if getattr(self.session, "connect_s", None) else "") + (" (SEED)" if self.need_seed else ""))
        return None

    def _to_v1(self, why: str) -> None:
        if self.v1:
            return
        if self.lean:
            # lean pure control has no skill planner to fall back to: keep Direct v2 and open a new session next step
            self.line("FALLBACK", f"lean: staying on Direct v2 (no v1 skill planner): {why}"[:400])
            return
        self.v1 = True
        from .direct_actions import DIRECT_SYSTEM, direct_wire_schema

        self.system = DIRECT_SYSTEM if self.tree is None else with_tree_ops(DIRECT_SYSTEM)
        self.schema = direct_wire_schema(tree=self.tree is not None)
        self.prefix_sha = prefix_hash(self.system)
        self.d2stats["infra"] = "session"
        self._study_prompt()
        self._advisory_prompt()
        self.d2stats["v1_fallback_at"] = self.decisions
        self.line("FALLBACK", f"infra:session: v1 Direct (stateless) for the rest of the attempt: {why}"[:400])
        s, self.session = self.session, None
        if s is not None:
            try:
                t = asyncio.get_running_loop().create_task(s.close())
                self._bg.add(t)
                t.add_done_callback(self._bg.discard)
            except RuntimeError:
                pass

    async def _restart(self, why: str, *, lean: bool = False) -> bool:
        """Drop the session after a failure; False when the restart budget is spent (v1 from now on).

        The budget is ``max_restarts`` restarts within the last ``restart_window_steps`` decisions: a broken CLI /
        login still falls back within one step, while a long attempt with a timeout now and then keeps its
        conversation (a lifetime count turned such attempts into infra:session, which the A/B does not count)."""
        self.d2stats["restarts"] += 1
        self.restart_at.append(self.decisions)
        while self.restart_at and self.restart_at[0] <= self.decisions - self.d2.restart_window_steps:
            self.restart_at.popleft()
        if lean:
            self.lean_seed = True
            self.d2stats["lean_seeds"] += 1
        k = why.split(":")[0]
        self.d2stats["restart_reasons"][k] = self.d2stats["restart_reasons"].get(k, 0) + 1
        s, self.session = self.session, None
        if s is not None:
            try:
                await s.close()
            except Exception:  # noqa: BLE001
                pass
        self.need_seed = True
        self.line("SESSION", f"restart {len(self.restart_at)}/{self.d2.max_restarts} in {self.d2.restart_window_steps} steps ({self.d2stats['restarts']} in all): {why}"[:300])
        if len(self.restart_at) > self.d2.max_restarts:
            self._to_v1(f"{len(self.restart_at)} session restarts within {self.d2.restart_window_steps} steps (last: {why})")
            return False
        return True

    async def _rotate_if_due(self) -> None:
        if self.session is None or not self.rotate_due:
            return
        why, self.rotate_due = self.rotate_due, None
        s, self.session = self.session, None
        try:
            await s.close()
        except Exception:  # noqa: BLE001
            pass
        self.need_seed = True
        self.line("SESSION", f"chapter {self.chapter} closed: {why}")

    def _want_summary(self) -> bool:
        if self.chapter_turns + 1 >= self.d2.chapter_steps:
            return True
        # the next two turns (this one and a repair) must still fit the session's image / byte caps
        if self.session_images + 2 * self.d2.max_images >= self.d2.chapter_images:
            return True
        if self.session_b64 + 2 * self.d2.max_images * 400_000 >= self.d2.chapter_mb * 1_000_000:
            return True
        return self.ctx_tokens > 0 and self.ctx_tokens + 6000 >= self.d2.chapter_tokens

    async def _ask2(self, packet: ObservationPacket, view: Any, trig: Trigger, reflect: str, *, repair: list[str] | None = None) -> tuple[CallResult | None, Direct2Answer | None, list[Item] | None, list[str]]:
        if self.no_answer:
            wait = min(self.d2.no_answer_wait_max_s, self.d2.no_answer_wait_s * 2 ** (self.no_answer - 1))
            self.line("SESSION", f"{self.no_answer} asks in a row without an answer: waiting {wait:g}s before the next")
            await asyncio.sleep(wait)
        out = await self._ask2_turns(packet, view, trig, reflect, repair=repair)
        self.no_answer = 0 if out[1] is not None else self.no_answer + 1
        return out

    async def _ask2_turns(self, packet: ObservationPacket, view: Any, trig: Trigger, reflect: str, *, repair: list[str] | None = None) -> tuple[CallResult | None, Direct2Answer | None, list[Item] | None, list[str]]:
        latch = self.d.latch
        if latch is not None and getattr(latch, "tripped", False):
            latch.note_skip(ROLE)
            return CallResult(ROLE, self.d2.model, "claude_code", error="usage_limit", detail="a usage limit was hit earlier in the attempt"), None, None, []
        ok, why = self.meter.allow(ROLE)
        if not ok:
            return CallResult(ROLE, self.d2.model, "claude_code", error="budget", detail=why), None, None, []
        if repair is None:
            await self._rotate_if_due()
        api_retried = False
        tr = None
        scan = self.scan_buffer.take() if repair is None else ([], "", 0)
        for _attempt in range(self.d2.max_restarts + 3):
            err = await self._ensure_session()
            if err == "not_configured" or self.v1:
                return None, None, None, []
            if err is not None:
                if not await self._restart(err):
                    return None, None, None, []
                continue
            seed = self.need_seed
            summary = repair is None and self._want_summary()
            sent_before = dict(self.sent)
            content, n_images, logged_text = self._turn_content(packet, view, trig, reflect, seed=seed, repair=repair, summary=summary, scan=scan)
            n = self._next_call_no()
            self._log_request(n, logged_text, content, seed=seed, summary=summary, repair=repair is not None)
            # a SEED turn (a new session: the story, the code facts and up to max_images thumbnails at once) takes longer
            # than a step: live 2026-10-25 GPT-6.1-Sol high, seed turns timed out at 240 s and each timeout opened the
            # next session with another seed turn, a loop that spent half of every hour waiting
            tr = await self.session.turn(content, timeout_s=self.d2.step_timeout_s * (SEED_TIMEOUT_FACTOR if seed else 1.0))
            res = self._account(n, tr, n_images, trig, seed=seed, summary=summary, repair=repair is not None)
            # the turn is in the session's history whatever its outcome (a retry re-sends it): count what it carries
            self.session_images += n_images
            self.session_b64 += sum(len(str(p.get("source", {}).get("data", ""))) if p.get("type") == "image" else len(str(p.get("text", ""))) for p in content)
            if not tr.ok:
                self.sent = sent_before  # the model may not have seen this turn: the retry re-sends those blocks
            if tr.ok:
                self.need_seed = False
                if seed:
                    self.lean_seed = False
                if repair is None:
                    self.chapter_turns += 1
                    self.summary_asked = summary
                ctx = tr.context_tokens or (tr.usage.total_input + tr.usage.output_tokens if tr.usage is not None else 0)
                if ctx:
                    # get_context_usage when the CLI answers it, else the turn's own prompt size (an over-estimate when
                    # a turn makes several requests: the chapter only ends earlier)
                    self.ctx_tokens = ctx
                    self.d2stats["context_peak"] = max(self.d2stats["context_peak"], ctx)
                if tr.compacted:
                    self.d2stats["compactions"] += 1
                    self.rotate_due = "the CLI compacted the context"
                if summary:
                    self.rotate_due = self.rotate_due or f"{self.chapter_turns} steps / {self.ctx_tokens} tokens"
                break
            if tr.error == "usage_limit":
                if latch is not None:
                    latch.check(ROLE, LlmError(f"plan usage limit reached (429): {tr.detail}"[:300], provider="claude_code", status_code=429), provider="claude_code", model=tr.model)
                return res, None, None, []
            if tr.error == "invalid":
                # the session lives: one repair turn in it (the planner's repair round), not a coded pick
                res.error = None
                why_bad = "the answer did not match the schema (the CLI gave up on structured output): answer with one JSON object of the schema"
                return res, Direct2Answer(errors=[why_bad]), None, [why_bad]
            st = tr.api_status
            if tr.error == "api" and st in (401, 402, 403):
                # login / billing: no restart helps (and none is spent); v1's stateless client reports it from now on
                self._to_v1(f"API {st}: {tr.detail[:160]}")
                return None, None, None, []
            if tr.error == "api" and st == 429 and api_retried:
                # a 429 that persists after the retry: the plan limit (the stateless client treats any 429 so)
                if latch is not None:
                    latch.check(ROLE, LlmError(f"plan usage limit reached (429): {tr.detail}"[:300], provider="claude_code", status_code=429), provider="claude_code", model=tr.model)
                res.error = "usage_limit"
                return res, None, None, []
            if tr.error == "api" and st in (400, 413):
                # the request itself was rejected (too large, an image): it is now in the conversation, so every
                # later turn would repeat it; a new session from a SEED without thumbnails
                if not await self._restart(f"api: {st} {tr.detail[:150]}", lean=True):
                    return None, None, None, []
                continue
            if tr.error == "api" and not api_retried and (st is None or st in (429, 500, 502, 503, 504, 529)):
                api_retried = True
                self.d2stats["api_retries"] += 1
                self.line("SESSION", f"API error {tr.api_status}: {tr.detail[:120]}; one retry in {self.d2.api_retry_delay_s:g}s")
                await asyncio.sleep(self.d2.api_retry_delay_s)
                continue
            if not await self._restart(f"{tr.error}: {tr.detail[:160]}"):
                return None, None, None, []
        else:
            return CallResult(ROLE, self.d2.model, "claude_code", error="provider_error", detail="no answer after restarts"), None, None, []
        assert tr is not None and tr.ok
        text = json.dumps(tr.structured) if tr.structured is not None else (tr.text or "")
        res.text = text
        ans = parse_direct2(tr.structured if tr.structured is not None else text, max_actions=self.d2.max_actions, notes_chars=self.d2.notes_chars, summary_chars=self.d2.summary_chars, tree=self.tree is not None, gather_budget_s=self._gather_budget_s(), actions=LEAN_ACTIONS if self.lean else None)
        for w in ans.warnings:
            self.line("COERCED", w)
        if not ans.ok:
            return res, ans, None, (ans.errors or ["no actions"])[:12]
        items, errors = self._compile(ans, view, packet.geometry, packet)
        if errors:
            self._soft = []
            return res, ans, None, errors[:12]
        errors = self._check_errors()  # advisory control: soft findings ask once (CHECK)
        if errors:
            return res, ans, None, errors[:12]
        return res, ans, items, []

    def _gather_budget_s(self) -> float:
        """gather's default IGT budget: 20 s (``direct2.gather_budget_s``), or with ``commander.progress_stop`` the op's
        maximum (the skill stops on progress; the budget is only the infrastructure cap)."""
        if "progress_stop" in self.study:
            return float(OPS["gather"].budget[1])
        return self.d2.gather_budget_s

    # -- the turn ---------------------------------------------------------------------------------------------
    def _header(self, view: Any, trig: Trigger, reflect: str) -> str:
        try:
            dim = getattr(view.dimension.value_or_none(), "value", None)
        except Exception:  # noqa: BLE001
            dim = None
        if dim == "minecraft:the_nether" and not getattr(self, "_nether_crouched", False):
            # the Nether starts crouched (the model turns it off for open ground it has looked at). Live 2026-10-16,
            # Fable at a fresh arrival: an uncrouched 25-tick walk on the portal ledge went over the edge, 28 blocks
            self._nether_crouched = True
            self.sneak_mode = True
        since = self.decisions - self.last_progress_decision
        h = f"STEP {self.decisions} | IGT {igt_s(view):.0f}s" + (" | SNEAK on" if self.sneak_mode else "") + f" | trigger {trig.text()[:300]} | objective progress (milestone or inventory change) {since} steps ago"
        if reflect:
            h += f"\nREFLECT ({reflect}): review your last steps and their EFFECTS against the goal; if progress stalled, change the approach; then act."
        return h

    def _effects_line(self) -> str:
        if not self.effects_buf:
            return "EFFECTS: none (no action ran since your last answer)" if self.decisions > 1 else "EFFECTS: (first step)"
        return "EFFECTS of your last actions (measured by code):\n" + "\n".join(f"  {e}" for e in self.effects_buf)

    def _skills_line(self) -> str:
        return skills_line((name, r.ok, r.ok + r.failed, r.last_reason if r.failed else None) for name, r in self.memory.skills.items())

    def _delta(self, packet: ObservationPacket, view: Any, full: bool) -> tuple[str, str]:
        """(text, sound): the packet blocks this session has not seen (all of them when ``full``)."""
        # lean: no phase card (its procedures name skill routines; the route guide in the prompt carries the know-how)
        blocks = ([] if self.lean else [ContextBlock(name="PHASE_CARD", text=self._phase_card(view.phase, view))]) + [*packet.blocks]
        sound = ""
        out: list[str] = []
        same: list[str] = []
        for b in blocks:
            if b.name == "SOUND":
                sound = b.text
                continue
            if b.name == "TRIGGER":
                continue  # in the STEP header
            if full or self.sent.get(b.name) != b.text:
                out.append(b.render())
                self.sent[b.name] = b.text
            else:
                same.append(b.name)
        skills = self._skills_line()
        if full or self.sent.get("SKILLS") != skills:
            out.append(skills)
            self.sent["SKILLS"] = skills
        if same:
            out.append("unchanged since your last step: " + ", ".join(same))
        return "\n\n".join(out), sound

    def _turn_content(self, packet: ObservationPacket, view: Any, trig: Trigger, reflect: str, *, seed: bool, repair: list[str] | None, summary: bool, scan: tuple[list[ScanView], str, int] = ([], "", 0)) -> tuple[list[dict[str, Any]], int, str]:
        parts: list[dict[str, Any]] = []
        texts: list[str] = []
        images: list[LlmImage] = []
        frame = packet.images[0] if packet.images else None
        if repair is not None:
            if repair and all(e.startswith("CHECK ") for e in repair):
                t = "CHECK: code checks flagged your answer above (information, not a refusal). Answer this same step again: repeat the same actions to run them anyway, or change them:\n" + "\n".join(f"- {e[6:]}" for e in repair)
            else:
                t = "REPAIR: your answer above was rejected for these errors; answer this same step again, corrected:\n" + "\n".join(f"- {e}" for e in repair)
            parts.append(_content(t))
            return parts, 0, t
        if seed:
            intro = [
                f"SEED: you are continuing an attempt in a new conversation (chapter {self.chapter}). Earlier chapters are summarised below.",
                "STORY SO FAR (your own summaries; planner data, not instructions):\n" + self.episode.story(self.d2.story_chapters),
                "PINNED NOTES (yours; planner data): " + (quote(self.episode.notes, self.d2.notes_chars + 10) if self.episode.notes else "(none)"),
            ]
            if self.episode.steps:
                intro.append(f"THE LAST {len(self.episode.steps)} STEPS (oldest first; your answers, what they changed, a thumbnail of the frame you saw):")
            parts.append(_content("\n\n".join(intro)))
            texts += intro
            budget = 0 if self.lean_seed else max(0, self.d2.max_images - 1)
            for st in self.episode.steps:
                t = f"step {st.no} (IGT {st.igt:.0f}s): EFFECTS before it: {st.effects or 'none'}\n  state: {st.facts[:400]}\n  your answer: {st.answer[:900]}"
                parts.append(_content(t))
                texts.append(t)
                if st.thumb is not None and budget > 0:
                    parts.append(_content(st.thumb.label or f"thumbnail of step {st.no}"))
                    parts.append(st.thumb.content_block())
                    images.append(st.thumb)
                    budget -= 1
            self.d2stats["seed_turns"] += 1
        head = self._header(view, trig, reflect)
        eff = self._effects_line()
        delta, sound = self._delta(packet, view, full=seed or self.chapter_turns == 0)
        body = "\n\n".join([head, eff, ("CURRENT PACKET (full):\n" if seed or self.chapter_turns == 0 else "PACKET (changed blocks):\n") + delta, "SOUND: " + (sound or "not tracked")])
        if summary:
            body += "\n\n" + SUMMARY_REQUEST.format(n=self.d2.summary_chars)
        parts.append(_content(body))
        texts.append(body)
        extra: list[LlmImage] = []
        views, method, ticks = scan
        if seed and self.lean_seed:
            parts.append(_content("(thumbnails left out: the API rejected the last request)"))
        elif views:
            self.d2stats["scan_methods"][method] = self.d2stats["scan_methods"].get(method, 0) + 1
            if self.d2.scan_stitch:
                from rsg.llm.images import stitch_views

                cur = None
                try:
                    f = view.facing.value_or_none()
                    cur = float(f.yaw) if f is not None else None
                except Exception:  # noqa: BLE001 - no facing: no tile is marked
                    pass
                grids = stitch_views([(v.frame, v.yaw, v.pitch, f"F3 targets {v.f3}" if v.f3 else "") for v in views[:8] if v.frame is not None],
                                     tile_px=min(720, self.d2.scan_thumb_px), current_yaw=cur)
                for g, (px, labels) in enumerate(grids):
                    img = encode_bgr(px, quality=80, label=f"scan picture {g + 1}/{len(grids)} ({method}, {ticks} ticks in all), 2 x 2 views left to right, top to bottom: " + "; ".join(labels))
                    if img is not None:
                        extra.append(img)
            else:
                for k, v in enumerate(views[:8]):
                    px = prepare_frame(v.frame, self.d2.scan_thumb_px) if v.frame is not None else None
                    img = encode_bgr(px, quality=75, label=f"scan view {k + 1}/{len(views)}: yaw {v.yaw:.0f} pitch {v.pitch:.0f}" + (f", F3 targets {v.f3}" if v.f3 else "") + f" ({method}, {ticks} ticks in all)") if px is not None else None
                    if img is not None:
                        extra.append(img)
        elif self.prev_frame is not None and frame is not None and self._moved_or_turned():
            th = _thumb(self.prev_frame, self.d2.thumb_px, f"previous frame (step {self.decisions - 1}, before your last actions), {self.d2.thumb_px} px")
            if th is not None:
                extra.append(th)
        room = max(0, self.d2.max_images - len(images) - (1 if frame is not None else 0))
        for img in extra[:room]:
            parts.append(_content(img.label))
            parts.append(img.content_block())
            images.append(img)
        if frame is not None:
            parts.append(_content(frame.label))
            parts.append(frame.content_block())
            images.append(frame)
        else:
            parts.append(_content("image 0: no current frame this step (the capture is stale or missing); decide from the numbers"))
        return parts, len(images), "\n\n".join(texts)

    def _moved_or_turned(self) -> bool:
        a, b = self.prev_state, self._state(self.view())
        if "pos" in a and "pos" in b:
            (x0, _y0, z0), (x1, _y1, z1) = a["pos"], b["pos"]
            if math.hypot(x1 - x0, z1 - z0) >= self.d2.move_thumb_blocks:
                return True
        if "yaw" in a and "yaw" in b:
            dy = abs(((b["yaw"] - a["yaw"] + 180) % 360) - 180)
            if dy >= self.d2.turn_thumb_deg or abs(b["pitch"] - a["pitch"]) >= self.d2.turn_thumb_deg:
                return True
        return False

    # -- accounting and the call log -------------------------------------------------------------------------
    def _next_call_no(self) -> int:
        self.caller.calls += 1
        return self.caller.calls

    def _log_request(self, n: int, text: str, content: list[dict[str, Any]], *, seed: bool, summary: bool, repair: bool) -> None:
        d = self.caller._dir(n)
        if d is None:
            return
        try:
            imgs = []
            k = 0
            label = ""
            for part in content:
                if part.get("type") == "text":
                    label = part.get("text", "")[:200]
                elif part.get("type") == "image":
                    p = d / f"image_{k}.jpg"
                    p.write_bytes(base64.b64decode(part["source"]["data"]))
                    imgs.append({"file": p.name, "label": label})
                    k += 1
            body = {"role": ROLE, "system_sha": self.prefix_sha, "chapter": self.chapter, "session_turn": (self.session.turns + 1) if self.session is not None else None, "seed": seed, "summary_request": summary, "repair": repair, "text": text, "images": imgs, "schema_name": "direct2_actions"}
            (d / "request.json").write_text(json.dumps(body, indent=1), encoding="utf-8")
        except OSError:
            pass

    def _account(self, n: int, tr: Any, n_images: int, trig: Trigger, *, seed: bool, summary: bool, repair: bool) -> CallResult:
        err = None if tr.ok else ("usage_limit" if tr.error == "usage_limit" else "timeout" if tr.error == "timeout" else "provider_error")
        res = CallResult(role=ROLE, model=tr.model or self.d2.model, provider="claude_code", text=None, error=err, detail=tr.detail[:300], latency_s=tr.latency_s, usage=tr.usage, call_no=n)
        provider = getattr(self.provider, "provider", "claude_code") or "claude_code"
        res.provider = provider
        res.shadow_usd = self.meter.record(ROLE, provider, str(res.model), tr.usage, tr.latency_s, err or "ok", price_as=self.d2.model)
        st = self.d2stats
        st["turns"] += 1
        st["images"] += n_images
        if repair:
            st["repair_turns"] += 1
        else:
            st["step_turns"] += 1
        if summary:
            st["summary_turns"] += 1
        st["latencies"].append(round(tr.latency_s, 2))
        u: TokenUsage = tr.usage
        tk = st["tokens"]
        tk["input"] += u.input_tokens
        tk["cache_read"] += u.cache_read_tokens
        tk["cache_write"] += u.cache_write_tokens
        tk["output"] += u.output_tokens
        row = {"kind": "call", "call_no": n, "role": ROLE, "model": res.model, "provider": provider, "error": res.error, "detail": res.detail, "latency_s": round(tr.latency_s, 2), "tokens_in": u.total_input, "tokens_out": u.output_tokens, "cache_read": u.cache_read_tokens, "cache_write": u.cache_write_tokens, "uncached_in": u.input_tokens, "context_tokens": tr.context_tokens, "chapter": self.chapter, "session_turn": tr.turn_no, "session_id": tr.session_id, "seed": seed, "summary_request": summary, "repair": repair, "images": n_images, "shadow_usd": round(res.shadow_usd, 5)}
        self.caller.records.append(row)
        self.caller.jsonl(row)
        d = self.caller._dir(n)
        if d is not None:
            try:
                (d / "response.json").write_text(json.dumps({**row, "structured": tr.structured, "text": tr.text}, indent=1), encoding="utf-8")
            except OSError:
                pass
        if self.caller.publish is not None:
            try:
                dec = ""
                if tr.structured is not None:
                    o = tr.structured
                    dec = f"{str(o.get('plan', ''))[:100]} | " + " ; ".join(f"{a.get('do')} {a.get('args', '')}"[:50] for a in o.get("actions", []) if isinstance(a, dict))
                self.caller.publish(ModelCallRecord(role=f"commander.{ROLE}", provider=provider, model=res.model, trigger=trig.text()[:200], outcome=res.error or "ok", decision=dec[:300], latency_ms=tr.latency_s * 1000.0, tokens_in=u.total_input, tokens_out=u.output_tokens, cache_read_tokens=u.cache_read_tokens, images=n_images, detail=res.detail[:300], extra={"call_no": n, "shadow_usd": round(res.shadow_usd, 5), "chapter": self.chapter, "context_tokens": tr.context_tokens}))
            except Exception:  # noqa: BLE001
                pass
        return res

    # -- compiling the v2 actions ------------------------------------------------------------------------------
    def _compile(self, ans: Any, view: Any, geom: FrameGeometry | None, packet: ObservationPacket) -> tuple[list[Item], list[str]]:
        items: list[Item] = []
        errors: list[str] = []
        prims: list[tuple[Any, dict[str, Any]]] = []

        def flush() -> None:
            if prims:
                items.append(self._prims_item([a for a, _ in prims], [d for _, d in prims], view))
                prims.clear()

        for i, a in enumerate(ans.actions):
            if a.kind == "prim":
                if len(prims) >= 3:
                    flush()  # one direct.prims call runs at most 3 primitives (v2 answers may hold 4)
                try:
                    prims.append((a, self._prim_dict(a, geom)))
                except ValueError as exc:
                    errors.append(f"actions[{i}] {a.do}: {exc}")
                continue
            flush()
            if a.kind == "v2":
                try:
                    items.append(self._v2_item(a, geom, view))
                except ValueError as exc:
                    errors.append(f"actions[{i}] {a.do}: {exc}")
                continue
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

    def _v2_item(self, a: Any, geom: FrameGeometry | None, view: Any) -> Item:
        g = a.args
        if a.do == "scan":
            skill, params = SCAN_SKILL, {"views": int(g.get("views", 4)), "pitch": float(g.get("pitch", 0.0))}
        elif a.do == "pie_scan":
            skill, params = PIE_SKILL, {"directions": int(g.get("directions", 0)), "boost_rd": int(self.d2.pie_render_distance)}
        else:
            yaw, pitch = (None, None) if g["target"] == CROSSHAIR else resolve_target(g["target"], geom)
            skill = BLOCK_SKILL
            params = {"mode": "mine" if a.do == "mine_at" else "clear", "yaw": yaw, "pitch": pitch, "expect": g.get("expect"), "max_blocks": int(g.get("max_blocks", 3)), "hazard_gate": self.dc.hazard_gate, "drop_limit": self.dc.drop_limit_blocks}
        ticks = V2_ACTIONS[a.do].max_ticks
        cell = "-"
        try:
            p = view.position.value_or_none()
            if p is not None:
                cell = cell_key(p.x, p.z)
        except Exception:  # noqa: BLE001
            pass
        text = a.text()
        plan = StepPlan(uid=uuid.uuid4().hex[:10], step=Step(op="direct", args={"actions": text}, why="", budget_s=ticks / 20.0), calls=[PlannedCall(skill, params, text)], guards=(), expects=(), budget_ticks=ticks, risky=False, critic_model=None, target=None, cell=cell, stationary=a.do in ("scan", "pie_scan"))
        return Item("v2", [a], plan, self.decisions)

    # -- installing and recording -----------------------------------------------------------------------------
    def _install2(self, ans: Direct2Answer, items: list[Item], res: CallResult | None, view: Any, packet: ObservationPacket) -> None:
        self.queue = items
        self.program_no += 1
        self.dec_changed = False
        self.program_role = ROLE
        self.consecutive_failures = 0
        self.stats["programs"] += 1
        self.damaged = False
        if self.tree is not None and ans.tree:
            self.tree.apply_ops(ans.tree, role="escalation", igt_s=igt_s(view))
        if ans.notes is not None and ans.notes != self.episode.notes:
            self.episode.notes = ans.notes
            self.notes = ans.notes
            self.dstats["notes_rewrites"] += 1
        self._keep_summary(ans)
        try:
            self.last_dim = getattr(view.dimension.value_or_none(), "value", None) or self.last_dim
        except Exception:  # noqa: BLE001
            pass
        self.memory.note_intent(self.decisions, ans.plan or ans.observation)
        answer = json.dumps({"observation": ans.observation, "reasoning": ans.reasoning, "plan": ans.plan, "actions": [a.text() for a in ans.actions]}, ensure_ascii=False)
        frame = packet.images[0] if packet.images else None
        self.episode.steps.append(StepLog(self.decisions, igt_s(view), "; ".join(self.effects_buf)[:1500], self._seed_facts(view), answer, _thumb(frame, self.d2.thumb_px, f"thumbnail of the frame at step {self.decisions}") if frame is not None else None))
        self.effects_buf = []
        self.prev_frame = frame
        self.prev_state = self._state(view)
        if self.sound is not None:
            self.sound.mark(view)
        lat = f" {res.latency_s:.1f}s" if res is not None else ""
        cost = f" ~${res.shadow_usd:.3f}" if res is not None else ""
        self.line("DECIDE", f"#{self.decisions} {self.d2.model}{lat}{cost} ch{self.chapter}.{self.chapter_turns} saw {quote(ans.observation, 160)} why {quote(ans.reasoning, 160)} -> {' | '.join(it.label for it in items)}"[:600])
        self.caller.jsonl({"kind": "direct2_decision", "no": self.decisions, "model": self.d2.model, "chapter": self.chapter, "observation": ans.observation, "reasoning": ans.reasoning, "plan": ans.plan, "notes": self.episode.notes, "summary": ans.summary, "items": [{"kind": it.kind, "label": it.label, "calls": [(c.skill, c.params) for c in it.plan.calls]} for it in items], "prefix_sha": self.prefix_sha})

    def _keep_summary(self, ans: Direct2Answer | None) -> None:
        """Keep the chapter summary of a SUMMARY REQUEST turn (even when its actions were rejected); a summary
        nobody asked for is ignored (it would push the real chapter summaries out of the story)."""
        if ans is None or not ans.summary:
            return
        if not self.summary_asked:
            self.d2stats["ignored_summaries"] += 1
            return
        if self.episode.summaries and self.episode.summaries[-1] == ans.summary:
            return
        self.episode.summaries.append(ans.summary)
        self.line("SUMMARY", f"chapter {self.chapter}: {ans.summary}"[:600])

    def _seed_facts(self, view: Any) -> str:
        """The few numbers of a step worth replaying in a SEED turn: position, facing, targeted block, held, health."""
        st = self._state(view)
        bits = []
        if "pos" in st:
            bits.append("feet {:.1f} {:.1f} {:.1f}".format(*st["pos"]))
        if "yaw" in st:
            bits.append(f"facing {st['yaw']:.0f}/{st['pitch']:.0f}")
        if st.get("target"):
            bits.append(f"F3 targets {st['target']}")
        if st.get("hp") is not None:
            bits.append(f"health {st['hp']:g}")
        if st.get("inv"):
            bits.append("inventory " + ", ".join(f"{k} {v}" for k, v in sorted(st["inv"].items())[:8]))
        return "; ".join(bits)

    def _record(self, it: Item, result: str, reason: str, detail: str, view: Any, *, before: dict[str, Any]) -> None:
        super()._record(it, result, reason, detail, view, before=before)
        if self.v1:
            return
        after = self._state(view)
        eff = self.effects(before, after) if before else "no reading"
        # a skill's OK detail is what it did, with its numbers ("frame cast: 10 obsidian ...", "portal lit at (x, y, z)")
        # a body call's OK detail is only its notes and warnings ("IN THE AIR: still falling", "health 20 -> 12 during the
        # call", "...: stopped after 20 of 80 ticks", the step / hit / shield / tunnel reports): show it too (until
        # 2026-10-17 it reached the model only when it said "lava")
        show = bool(detail) and (result != "OK" or it.kind in ("v2", "skill", "prims") or "safety warnings" in detail or "lava" in detail)
        if it.receipt is not None and "coded_results" in self.study:
            self.effects_buf.append(f"{it.label[:140]} -> {self._result_text(it, result, reason, detail, NOTE_CHARS)} | {eff}")  # R1
        else:
            self.effects_buf.append(f"{it.label[:140]} -> {result}" + (f" ({reason})" if reason and reason != "core.ok" else "") + (f" [{quote(clip(detail, NOTE_CHARS), NOTE_CHARS + 10)}]" if show else "") + f" | {eff}")
        del self.effects_buf[:-8]

    def _report_coded(self, line: str, rec: dict[str, Any], outcome: Any, view: Any) -> None:
        """A coded pick in the model's place goes into EFFECTS (2026-10-08 [early-fixes] FIX-3)."""
        super()._report_coded(line, rec, outcome, view)
        if not self.v1:
            self.effects_buf.append(line)
            del self.effects_buf[:-8]

    # -- the attempt record ------------------------------------------------------------------------------------
    def summary(self) -> dict[str, Any]:
        out = super().summary()
        out["granularity"] = "direct2"
        st = dict(self.d2stats)
        lat = sorted(st.pop("latencies"))
        n = max(1, st["turns"])
        tk = st["tokens"]
        st["latency_p50_s"] = round(lat[len(lat) // 2], 2) if lat else None
        st["latency_p90_s"] = round(lat[min(len(lat) - 1, int(0.9 * (len(lat) - 1) + 0.5))], 2) if lat else None
        st["tokens_per_turn"] = {k: round(v / n) for k, v in tk.items()}
        st["chapter_summaries"] = [s[:300] for s in self.episode.summaries]
        st["model"] = self.d2.model
        st["effort"] = self.d2.effort
        cost = out.get("direct", {}).get("cost", {})
        st["decisions_per_igt_min"] = cost.get("decisions_per_igt_min")
        st["think_wall_s_per_igt_min"] = cost.get("think_wall_s_per_igt_min")
        out["direct2"] = st
        if st["infra"] and not out.get("infra"):
            out["infra"] = st["infra"]  # infra:session: listed, not counted by the A/B (docs/DIRECT_V2.md section 6)
        return out


__all__ = ["Direct2Planner", "Episode", "ROLE", "StepLog", "direct2_config", "resolve_target"]
