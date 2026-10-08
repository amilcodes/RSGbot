"""The sentinel inside the Executive: intercept a frame's alarms, respond, freeze, note.

:meth:`SentinelHook.intercept` is called by ``Executive._alarms`` for every frame the
executive evaluates (the decision step inline, the frame-rate monitor while a call runs),
with the AlarmWatchdog's hits for that frame. It runs the pure :class:`DangerSentinel`
update and, when a threat fires, the response:

1. **release movement**: take a REFLEX-priority body lease. The BodyLock revokes the running
   skill's lease and releases every key at once; the call is cancelled (reported
   ``interrupted``: it counts neither toward loops nor forced attempts);
2. **first aid** (dangers only): the reflex table's skills for the threat, through the
   executive's own ``_run_skill_reflex`` (REFLEX lease, the same executor path as realtime
   reflexes). After it the newest frame is checked again: another danger (lava -> fire) gets
   its first aid too (``max_chain``), and a more severe danger seen *during* a first aid
   cancels it and goes first;
3. **freeze** (pause tier): the executive's alarm pause, so the next decision is made on the
   frozen post-first-aid frame;
4. **note**: one line (``DANGER <threat>: <what>; aid <skill> <result>``, or ``THINK ...`` for
   the need-for-thought triggers) as the supervisor's re-plan reason. The Commander shows a
   ``ReplanForced`` reason as its trigger text; the strategist gets it as an ALARM trigger.
   The last notes are also kept in ``context_extras["sentinel.notes"]``.

Ordering with the decision loop: a response started by the monitor runs as a task. Under
``RunnerExecutive`` it holds ``cycle_gate`` for steps 2-4 (FIFO: queued while the
interrupted cycle unwinds, so no decision and no think pause can start before the note is
posted and the world is frozen). A plain Executive waits for it at the top of ``step()``
(:meth:`settle`). While a response runs every alarm hit is held back (named in the note);
the watchdog re-raises anything still true after its refire window.

Adversarial review (2026-10-07, docs/DECISIONS.md "[sentinel] adversarial review"):

* **operator first**: while the operator holds the body (OPERATOR lease: kill switch, halt), the
  runner is halted, or the world is paused for the operator, a fired threat gets no release, no
  first aid, no freeze and no resume (the first aid's resume would undo an operator pause); it is
  recorded (``skipped: operator``) and re-armed;
* **most severe first**: a more severe danger seen before the queued first aid starts (while the
  interrupted call unwinds or the cycle gate is awaited) runs first; the less severe one is
  re-armed and answered by the chain re-check if it is still there;
* **quiet false alarms**: a chain whose every first aid said "no threat" posts its note to
  ``context_extras`` only (no freeze, no ReplanForced: no planner call to learn nothing);
* **flag-off parity under the rate limit**: a held non-sentinel alarm that pauses in this tier
  forces the note even over the freeze limit (without the sentinel it would have paused and
  re-planned itself).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Sequence

from rsg.core.bodylock import Priority
from rsg.core.clock import PauseReason
from rsg.core.errors import BodyLockLost
from rsg.core.outcome import OutcomeStatus
from rsg.core.ruleset import TimingTier
from rsg.core.worldview import WorldView

from ..events import ExecutiveError
from .config import SentinelConfig
from .events import SentinelFired, SentinelResponded
from .sentinel import DangerSentinel, Decision
from .signals import DANGER, OWNED_ALARMS, SEVERITY, Threat
from .table import FALSE_ALARM_REASONS, AidContext, candidates

__all__ = ["NOTES_EXTRA", "SentinelHook", "compose_note"]

log = logging.getLogger(__name__)

NOTES_EXTRA = "sentinel.notes"
"""``context_extras`` key: the most recent sentinel notes (newest last)."""

_SHORT = {"SUCCEEDED": "ok", "CANCELLED": "cancelled", "UNAVAILABLE": "unavailable", "UNVERIFIED": "unverified"}


@dataclass
class AidResult:
    decision: Decision
    runs: list[dict[str, Any]] = field(default_factory=list)  # {threat, skill, status, reason}
    skipped: list[str] = field(default_factory=list)
    ok: bool | None = None
    false_alarm: bool = False

    def text(self) -> str:
        if not self.decision.is_danger:
            return ""
        if self.false_alarm:
            return "aid: perception saw no threat"
        if not self.runs:
            why = self.skipped[0].split(": ", 1)[-1] if self.skipped else "no first aid"
            return f"keys released, no aid ({why})"
        last = self.runs[-1]
        skill = str(last["skill"]).split(".", 1)[-1]
        st = str(last["status"]).upper()
        why = str(last.get("reason") or st.lower()).split(".", 1)[-1]
        if why == "death":
            res = "died"
        elif st == "PARTIAL":
            res = f"partial {why}" if why != "ok" else "partial"
        else:
            res = _SHORT.get(st) or why
        return f"aid {skill} {res}"


def compose_note(results: Sequence[AidResult], *, froze: bool, withheld: int, max_chars: int) -> str:
    """One line, most important first: the threat and what was seen, the first aid and its result,
    the chained first aids; then, while they fit, "frozen", re-fire / withheld counts, other alarms.
    The most severe threat of the chain leads (an escalated fall before the lava back-off it cut short)."""
    results = sorted(results, key=lambda r: -SEVERITY[r.decision.threat])
    first = results[0]
    d = first.decision
    lead = f"{'DANGER' if d.threat in DANGER else 'THINK'} {d.threat.value}: "
    essential = [t for t in [first.text()] if t]
    for r in results[1:]:
        t = r.text()
        essential.append(f"then {r.decision.threat.value}" + (f" {t}" if t else ""))
    optional = []
    if froze:
        optional.append("frozen")
    if d.refire:
        optional.append(f"again x{d.refire + 1}")
    if withheld:
        optional.append(f"+{withheld} withheld")
    chained = {r.decision.threat.value for r in results}
    also = [a for a in dict.fromkeys(a for r in results for a in r.decision.also) if a not in chained]
    if also:
        optional.append("also " + ",".join(a.replace("alarm.hostile.", "").replace("alarm.", "") for a in also[:2]))
    ess = "; ".join(essential)
    room = max_chars - len(lead) - (len(ess) + 2 if ess else 0)
    room = max(room, 24)
    detail = d.detail if len(d.detail) <= room else d.detail[: room - 1].rstrip() + "~"
    line = lead + detail + (f"; {ess}" if ess else "")
    for o in optional:
        if len(line) + 2 + len(o) <= max_chars:
            line += f"; {o}"
    return line[:max_chars]


class SentinelHook:
    """One per Executive (``Executive.sentinel``); built only when the flag is on."""

    def __init__(self, executive: Any, config: SentinelConfig) -> None:
        self.ex = executive
        self.cfg = config
        self.core = DangerSentinel(config, risk=lambda: executive.supervisor.policy_in_force)
        self.notes: deque[str] = deque(maxlen=config.note_history)
        self.records: deque[dict[str, Any]] = deque(maxlen=64)
        self._task: asyncio.Task[None] | None = None
        self._busy: Threat | None = None
        self._escalation: Decision | None = None
        self._held: list[Any] = []  # AlarmHits held back while a response runs
        self._last_seq = -1
        extras = getattr(executive, "context_extras", None)
        if isinstance(extras, dict):
            extras[NOTES_EXTRA] = self.notes

    # -- state ----------------------------------------------------------------------------------------------------
    @property
    def busy(self) -> bool:
        return self._busy is not None

    def _running_skill(self) -> str | None:
        r = getattr(self.ex, "_running", None)
        if r is None or r.token.cancelled:
            return None
        return str(r.call.skill)

    def _publish(self, ev: Any) -> None:
        try:
            self.ex.bus.publish(ev)
        except Exception:  # noqa: BLE001 - logging never breaks a response
            log.exception("sentinel event publish failed")

    def _fired(self, d: Decision, *, running: str | None, chained: bool = False, escalated: bool = False) -> None:
        self._publish(
            SentinelFired(
                threat=d.threat.value,
                category="danger" if d.is_danger else "thought",
                detail=d.detail[:200],
                key=d.key,
                refire=d.refire,
                freeze=d.freeze,
                chained=chained,
                escalated=escalated,
                running_skill=running,
                also=list(d.also),
                consumed=list(d.consumed),
                view_seq=d.view_seq,
                tick=d.tick,
            )
        )

    # -- the executive's entry points ------------------------------------------------------------------------------------
    async def intercept(self, hits: Sequence[Any], view: WorldView, *, inline: bool) -> list[Any]:
        """The hits the executive should still handle itself (none while a response runs or fires)."""
        self._last_seq = max(self._last_seq, int(view.seq))
        if self._busy is not None:
            d, _rest = self.core.update(view, hits, running=None, thought=False, escalate_over=self._busy)
            self._held.extend(h for h in hits if h.alarm_id not in OWNED_ALARMS)  # owned ones are this response's business
            if d is not None and d.is_danger:
                prev = self._escalation
                if prev is not None and SEVERITY[prev.threat] >= SEVERITY[d.threat]:
                    self.core.rearm(d)  # a worse one is already queued: this one waits for the chain re-check
                    return []
                if prev is not None:
                    self.core.rearm(prev)
                self._escalation = d
                self._fired(d, running=None, escalated=True)
                rr = getattr(self.ex, "_reflex_run", None)
                if rr is not None and not rr.token.cancelled:
                    rr.token.cancel("sentinel.escalate")
            return []
        running = self._running_skill()
        d, rest = self.core.update(view, hits, running=running)
        if d is None:
            return list(rest)
        self._fired(d, running=running)
        why = self._operator_in_control()
        if why is not None:
            # the operator (or a halt) owns the game: no keys, no first aid, no resume, no freeze, no note
            self.core.rearm(d)
            self.records.append({"threat": d.threat.value, "tick": d.tick, "skipped": why})
            self._publish(SentinelResponded(threats=[d.threat.value], skipped=[f"operator: {why}"][:1], froze=False, note=None))
            return list(rest)
        self._busy = d.threat
        self._held = []  # hits that arrive while this response runs (named in its note)
        if inline:
            await self._respond(d, view, gate=None)
        else:
            gate = self._gate()
            # queue on the cycle gate NOW (FIFO): the interrupted cycle needs at least one abort poll to
            # unwind, so the response is first in line, ahead of the next cycle and any think pause
            gate_wait = asyncio.ensure_future(gate.acquire()) if gate is not None else None
            task = asyncio.create_task(self._respond(d, view, gate=gate, gate_wait=gate_wait), name=f"sentinel:{d.threat.value}")
            self._task = task
            self.ex._reflex_task = task  # the monitor keeps watching while it runs; Executive.run cancels it at the end
        return []

    def _gate(self) -> asyncio.Lock | None:
        """RunnerExecutive's cycle gate (held by every decision cycle and think pause), if any."""
        return self.ex.cycle_gate if hasattr(type(self.ex), "cycle_gate") else None

    def _operator_in_control(self) -> str | None:
        """Why the sentinel must not touch the game now (None: it may act)."""
        halted = getattr(self.ex, "halted", None)  # RunnerExecutive.halted (a property: a str once halted)
        if isinstance(halted, str) and halted:
            return f"run halted ({halted[:40]})"
        try:
            cur = self.ex.lock.current()
        except Exception:  # noqa: BLE001 - a lock without current(): nothing to defer to
            cur = None
        if cur is not None and cur.priority >= Priority.OPERATOR:
            return f"{cur.owner} holds the body"
        pause = getattr(self.ex, "pause", None)
        # core's PauseController exposes no public reason accessor (DEBT); read it defensively
        reason = getattr(pause, "reason", None) or getattr(pause, "_reason", None)
        if reason is PauseReason.OPERATOR and getattr(self.ex.clock, "paused", False):
            return "operator pause"
        return None

    async def settle(self) -> None:
        """Wait for a response in flight (plain Executive). Under RunnerExecutive the response holds
        ``cycle_gate`` instead (waiting here, inside the gate, would deadlock)."""
        if self._gate() is not None:
            return
        t = self._task
        if t is None or t.done():
            return
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
            await asyncio.wait_for(asyncio.shield(t), self.cfg.settle_timeout_s)

    # -- the response ----------------------------------------------------------------------------------------------
    async def _respond(self, d: Decision, view: WorldView, *, gate: asyncio.Lock | None, gate_wait: "asyncio.Future[Any] | None" = None) -> None:
        t0 = time.monotonic()
        rec: dict[str, Any] = {"threat": d.threat.value, "tick": d.tick}
        held_gate = False
        try:
            released_at = await self._release(d, wait_unwind=gate_wait is None)
            release_ms = (released_at - t0) * 1000.0
            if gate_wait is not None:
                await gate_wait  # the interrupted cycle has ended; nothing decides until this response is done
                held_gate = True
            await self._aid_freeze_note(d, view, t0, release_ms, rec)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - a broken response must not kill the loop
            self._publish(ExecutiveError(step=f"sentinel.{d.threat.value}", error=repr(exc)[:300]))
        finally:
            if gate_wait is not None and not held_gate:
                if gate_wait.done() and not gate_wait.cancelled() and gate_wait.exception() is None:
                    held_gate = True
                else:
                    gate_wait.cancel()
            if held_gate and gate is not None:
                gate.release()
            self._busy = None
            self._escalation = None
            self.records.append(rec)
            if self._task is asyncio.current_task():
                self._task = None

    async def _aid_freeze_note(self, d: Decision, view: WorldView, t0: float, release_ms: float, rec: dict[str, Any]) -> None:
        results: list[AidResult] = []
        froze = False
        note: str | None = None
        cur: Decision | None = d
        cur_view = view
        stood_down: str | None = None
        while cur is not None and len(results) < self.cfg.max_chain:
            esc = self._escalation
            if esc is not None and SEVERITY[esc.threat] > SEVERITY[cur.threat]:
                # a worse danger arrived before this first aid started (unwind / gate wait): it goes first
                self._escalation = None
                self.core.rearm(cur)
                results.append(AidResult(cur, skipped=[f"superseded: {esc.threat.value} first"]))
                cur, cur_view = esc, await self._fresh_view()
                continue
            stood_down = self._operator_in_control()
            if stood_down is not None:
                self.core.rearm(cur)
                results.append(AidResult(cur, skipped=[f"operator: {stood_down}"]))
                break
            self._busy = cur.threat
            res = await self._first_aid(cur, cur_view) if cur.is_danger else AidResult(cur)
            results.append(res)
            nxt, self._escalation = self._escalation, None
            if nxt is None and cur.is_danger and len(results) < self.cfg.max_chain:
                cur_view = await self._fresh_view()
                nxt, _ = self.core.update(cur_view, (), running=None, thought=False)
                if nxt is not None and not nxt.is_danger:
                    nxt = None
                if nxt is not None:
                    self._fired(nxt, running=None, chained=True)
            elif nxt is not None:
                cur_view = await self._fresh_view()
            cur = nxt
        first_aid_ms = (time.monotonic() - t0) * 1000.0
        held = list(self._held)
        # flag-off parity: a held alarm that would have paused and re-planned on its own forces the note
        parity = any(getattr(h, "is_pause", False) for h in held) and self.ex.tier is TimingTier.PAUSE
        freeze = any(r.decision.freeze for r in results) or parity
        superseded = [r for r in results if any(s.startswith("superseded") for s in r.skipped)]
        answered = [r for r in results if r not in superseded]
        quiet = self.cfg.quiet_false_alarms and not parity and bool(answered) and all(r.false_alarm for r in answered)
        if stood_down is not None:
            freeze, quiet = False, True  # the operator decides; nothing is frozen or resumed for them
        latest = await self._fresh_view() if results[-1].decision.is_danger else cur_view
        if freeze and not quiet and self.ex.tier is TimingTier.PAUSE:
            await self.ex._pause_for_alarm(latest)
            froze = bool(self.ex.clock.paused)
        self.ex._cancel_running("sentinel")
        if freeze or quiet:
            withheld = max(r.decision.withheld for r in results)
            if held:
                d2 = results[0].decision
                also = tuple(dict.fromkeys([*d2.also, *(h.alarm_id for h in held)]))[:4]
                results[0] = AidResult(dataclasses.replace(d2, also=also), results[0].runs, results[0].skipped, results[0].ok, results[0].false_alarm)
            note = compose_note(results, froze=froze, withheld=withheld, max_chars=self.cfg.note_max_chars)
            self.notes.append(note)
            if not quiet:
                self.core.note_freeze(d.tick)
                self.ex.supervisor.request_replan_now(note, "alarm")
        rec.update(note=note, froze=froze, quiet=quiet, held=[h.alarm_id for h in held])
        self._publish(
            SentinelResponded(
                threats=[r.decision.threat.value for r in results],
                aids=[run for r in results for run in r.runs],
                skipped=[s for r in results for s in r.skipped][:8],
                froze=froze,
                note=note,
                release_ms=round(release_ms, 2),
                first_aid_ms=round(first_aid_ms, 2),
                total_ms=round((time.monotonic() - t0) * 1000.0, 2),
                false_alarm=any(r.false_alarm for r in results),
                quiet=quiet,
                held=[h.alarm_id for h in held][:8],
            )
        )

    async def _release(self, d: Decision, *, wait_unwind: bool) -> float:
        """Keys up now: a REFLEX lease revokes the running call's lease (BodyLock releases every key).
        Returns the monotonic time the keys were released."""
        lock = self.ex.lock
        lease = None
        for attempt in range(2):
            try:
                lease = await lock.acquire(f"sentinel:{d.threat.value}", Priority.REFLEX, timeout=self.cfg.release_timeout_s)
                break
            except BodyLockLost:
                rr = getattr(self.ex, "_reflex_run", None)  # another reflex holds the body: the sentinel's answer replaces it
                if rr is not None and attempt == 0:
                    rr.token.cancel("sentinel")
                    rr.lease.active = False
                    rr.lease.revoked_by = "sentinel"
                    rr.lease.revoked.set()
                    rr.lease.release()
                    continue
                self._publish(ExecutiveError(step="sentinel.release", error="the body stayed held"))
                break
        if lease is not None:
            try:
                await lease.body.release_all()
            except Exception as exc:  # noqa: BLE001
                self._publish(ExecutiveError(step="sentinel.release_all", error=repr(exc)[:200]))
            finally:
                lease.release()
        released_at = time.monotonic()
        run = getattr(self.ex, "_running", None)
        self.ex._cancel_running("sentinel")
        if not wait_unwind:
            return released_at  # the cycle gate orders the first aid after the interrupted cycle
        # plain Executive: the interrupted call unwinds within one abort poll (run_skill_call, 50 ms); the
        # first aid starts after it, so the two never overlap (its lease is revoked: it cannot press anything)
        deadline = time.monotonic() + self.cfg.unwind_timeout_s
        while run is not None and getattr(self.ex, "_running", None) is run and time.monotonic() < deadline:
            await asyncio.sleep(0.005)
        return released_at

    async def _first_aid(self, d: Decision, view: WorldView) -> AidResult:
        res = AidResult(d)
        if getattr(self.ex, "advisory_control", False):
            # advisory control (docs/ADVISORY_CONTROL.md): the first aid is the policy's decision unless an enabled class C
            # interlock covers this threat; the keys are still released and the world frozen ("stop and think")
            allows = getattr(self.ex, "interlock_allows", None)
            ok = False
            try:
                ok = bool(allows(d.threat.value, view)) if allows is not None else False
            except Exception:  # noqa: BLE001 - an unreadable interlock never runs a first aid
                ok = False
            if not ok:
                res.skipped = ["advisory control: first aid left to the policy"]
                self.core.first_aid_result(d, None, tick=int(self.ex.views.latest().clock.igt_ticks))
                return res
        ctx = AidContext(view=view, tier_pause=self.ex.tier is TimingTier.PAUSE, lava_safe_blocks=self.cfg.lava_safe_blocks, signal=d.signal)
        cands, res.skipped = candidates(d.threat, ctx, lambda n: n in self.ex.skills)
        for skill, params in cands:
            out = await self.ex._run_skill_reflex(skill, params, f"sentinel.{d.threat.value}", view)
            if out is None:
                res.runs.append({"threat": d.threat.value, "skill": skill, "status": "not_run", "reason": "world could not be resumed or call invalid"})
                res.ok = False
                break
            res.runs.append({"threat": d.threat.value, "skill": skill, "status": out.status.value, "reason": out.reason})
            if out.reason == "core.death":
                res.ok = False
                break
            if out.status in (OutcomeStatus.SUCCEEDED, OutcomeStatus.PARTIAL):
                res.ok = True
                break
            if out.reason in FALSE_ALARM_REASONS:
                res.false_alarm = True
                res.ok = None
                break
            res.ok = False
            if out.status is OutcomeStatus.CANCELLED and self._escalation is not None:
                break  # a more severe danger took over
        self.core.first_aid_result(d, res.ok, false_alarm=res.false_alarm, tick=int(self.ex.views.latest().clock.igt_ticks))
        return res

    async def _fresh_view(self) -> WorldView:
        try:
            v = await self.ex.views.next_view(self._last_seq, timeout_s=self.cfg.fresh_view_timeout_s)
        except Exception:  # noqa: BLE001 - perception trouble: the newest view we have
            v = self.ex.views.latest()
        self._last_seq = max(self._last_seq, int(v.seq))
        return v

    def summary(self) -> dict[str, Any]:
        out = self.core.summary()
        out["notes"] = list(self.notes)[-5:]
        out["responses"] = len(self.records)
        return out
