"""Operator pause coordination for a run that drives a PixelBody (live segments and the runner).

:class:`OperatorPauseCoordinator` watches the operator pause flag (``rsg.shell.operator_pause``)
for the whole run and owns the transitions; the InputController and the PixelBody's captures
only wait on the gate.

Pause (flag set; the gate is latched first, so nothing slips through):

1. ``auto_resume_unexpected`` is switched off (the pause screen it is about to show is not to be
   resumed behind the operator's back) and every held key and button is released.
2. The world is frozen, best first:

   * the practice oracle's tick freeze (``freezer``), only when the run's role holds
     ``SYNC_STEPPING`` (TRAINING; the live segment harness runs as VALIDATION / VALIDATOR, which
     does not: the reason is logged once);
   * otherwise the in-game pause, ONLY while the game is still frontmost (the focus check):
     Escape at once when the latest screen reading is the in-game view (before the operator
     switches apps), then the agent's ``PauseController.pause(OPERATOR)`` (pixel confirmation,
     clock and pause accounting); a world the agent itself paused (think pause) is left alone;
   * otherwise nothing can be pressed (the game is not in front): input stays blocked and the
     world runs on unless the client pauses itself on focus loss (``pauseOnLostFocus``).

Resume (flag cleared): the game is brought to the front (``activate``; never while paused) or,
without an activator (ruleset runs), the coordinator waits until the focus check passes; the
freeze is undone (tick unfreeze, or the PauseController / pause screen the coordinator
pressed is resumed); the mouse is re-primed (``relock_pending``) and a fresh capture is taken
BEFORE the gate opens, then the run continues. If the flag is set again meanwhile, the pause
simply continues.

Every transition is logged through ``log(action, result)`` (the operator log) and recorded in
:attr:`OperatorPauseCoordinator.intervals`.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Awaitable, Callable, Protocol

from rsg.core.clock import PauseReason, PauseVariant
from rsg.core.observation import ScreenType

from .view import PAUSE_SCREENS

log = logging.getLogger(__name__)


class WorldFreezer(Protocol):
    def available(self) -> tuple[bool, str]: ...

    async def freeze(self) -> Any: ...

    async def unfreeze(self) -> Any: ...


@dataclass
class OperatorInterval:
    reason: str | None
    started: float  # epoch seconds
    mode: str = ""
    ended: float | None = None
    resume: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def duration_s(self) -> float | None:
        return None if self.ended is None else self.ended - self.started

    def as_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["duration_s"] = None if self.duration_s is None else round(self.duration_s, 2)
        return d


class OperatorPauseCoordinator:
    """See the module docstring. ``activate()`` may be sync or async and returns a dict with ``ok``."""

    def __init__(
        self,
        body: Any,
        gate: Any,
        *,
        agent_pause: Any = None,
        activate: Callable[[], Any] | None = None,
        freezer: WorldFreezer | None = None,
        log_fn: Callable[[str, str], Any] | None = None,
        resume_unowned: bool = False,
        poll_s: float = 0.05,
        retry_s: float = 0.5,
        screen_max_age_s: float = 0.5,
        resume_timeout_s: float | None = None,
        what: str = "rsg run",
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        now: Callable[[], float] = time.time,
    ) -> None:
        self.body = body
        self.gate = gate
        self.agent_pause = agent_pause
        self.activate = activate
        self.freezer = freezer
        self._log_fn = log_fn
        self.resume_unowned = resume_unowned
        self.poll_s = poll_s
        self.retry_s = retry_s
        self.screen_max_age_s = screen_max_age_s
        self.resume_timeout_s = resume_timeout_s
        self.what = what
        self._sleep = sleep
        self._now = now
        self.intervals: list[OperatorInterval] = []
        self.current: OperatorInterval | None = None
        self.freeze_unavailable: str | None = None
        self._pressed = False  # Escape pressed by the coordinator (pause screen to resume)
        self._owned = False  # the agent's PauseController paused with reason OPERATOR by the coordinator
        self._saved_auto: bool | None = None
        self._task: asyncio.Task[Any] | None = None
        self._waiting_logged = False

    # -- state --------------------------------------------------------------------------------------------
    @property
    def paused(self) -> bool:
        return self.current is not None

    def paused_s(self) -> float:
        total = sum(iv.duration_s or 0.0 for iv in self.intervals)
        if self.current is not None:
            total += self._now() - self.current.started
        return total

    def record(self) -> dict[str, Any]:
        return {
            "count": len(self.intervals) + (1 if self.current is not None else 0),
            "paused_s": round(self.paused_s(), 2),
            "tick_freeze": self.freeze_unavailable or "available",
            "intervals": [iv.as_dict() for iv in self.intervals + ([self.current] if self.current is not None else [])],
        }

    def _log(self, action: str, result: str = "") -> None:
        log.info("operator pause: %s %s", action, result)
        if self._log_fn is not None:
            try:
                self._log_fn(action, result)
            except Exception:  # noqa: BLE001 - logging never breaks the pause
                log.exception("operator log failed")

    @property
    def _controller(self) -> Any:
        return self.body.controller

    def _agent_paused(self) -> bool:
        return bool(getattr(self.agent_pause, "paused", False))

    # -- task -------------------------------------------------------------------------------------------------
    def start(self) -> asyncio.Task[Any]:
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self.run(), name="operator.pause")
        return self._task

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        if self._saved_auto is not None and hasattr(self.body, "auto_resume_unexpected"):
            self.body.auto_resume_unexpected = False  # the run is ending; never resume behind the operator
        if self.current is not None and not self.gate.flag_paused():
            self.gate.unlatch()

    async def run(self) -> None:
        while True:
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - the watcher must keep running
                log.exception("operator pause step failed")
            await self._sleep(self.poll_s)

    async def step(self) -> None:
        """One poll: heartbeat, then enter or leave the pause."""
        self.gate.beat(self.what)
        state = self.gate.flag_state()
        if state.paused and self.current is None:
            await self._enter(state)
        elif not state.paused and self.current is not None:
            await self._leave()

    async def wait_resumed(self) -> float:
        """Block while the flag is set (an attempt does not START while paused). Returns seconds waited."""
        t0 = self._now()
        logged = False
        while self.gate.flag_paused():
            if not logged:
                st = self.gate.flag_state()
                self._log("waiting: operator pause is on", f"reason={st.reason}; nothing starts until it is cleared")
                logged = True
            await self._sleep(max(self.poll_s, 0.2))
        if logged:
            self._log("operator pause cleared; starting", f"waited {self._now() - t0:.1f}s")
        return self._now() - t0

    # -- pause ------------------------------------------------------------------------------------------------
    async def _enter(self, state: Any) -> None:
        self.gate.latch(f"operator pause ({state.reason})")
        iv = OperatorInterval(reason=state.reason, started=self._now())
        self.current = iv
        self._pressed = self._owned = False
        self._waiting_logged = False
        if hasattr(self.body, "auto_resume_unexpected"):
            self._saved_auto = bool(self.body.auto_resume_unexpected)
            self.body.auto_resume_unexpected = False
        released = self._controller.release_all("operator pause", batch="operator.pause")
        try:
            iv.mode = await self._freeze()
        except Exception as exc:  # noqa: BLE001 - input stays blocked whatever happened
            iv.mode = f"none: freezing failed ({type(exc).__name__}: {exc})"
            log.exception("operator pause: freezing the world failed")
        self._log(f"operator pause ({state.reason})", f"world: {iv.mode}; released {released}")

    async def _freeze(self) -> str:
        if self.freezer is not None:
            ok, why = self.freezer.available()
            if ok:
                try:
                    await self.freezer.freeze()
                    return "tick_freeze"
                except Exception as exc:  # noqa: BLE001 - fall back to the in-game pause
                    self.current.notes.append(f"tick freeze failed: {type(exc).__name__}: {exc}")  # type: ignore[union-attr]
            elif self.freeze_unavailable is None:
                self.freeze_unavailable = why
                self._log("oracle tick freeze not used", why)
        if self._agent_paused():
            return "already paused (the agent's PauseController)"
        st = self._controller.focus_status()
        if not st.ok:
            return f"none: the game is not frontmost ({st.reason}); input stays blocked, the world is not paused"
        view = getattr(self.body, "view", None)
        cached = view.fresh_screen(self.screen_max_age_s) if view is not None else None
        screen = cached.screen if cached is not None else None
        if screen in PAUSE_SCREENS:
            return f"already paused ({screen.value})"
        actuator = self.body.actuator
        variant = getattr(self.agent_pause, "variant", None) or PauseVariant.ESC_MENU
        with self.gate.exempt("operator pause: in-game pause"):
            if screen is ScreenType.IN_GAME:
                # at once, while the game is still in front (the operator is about to switch apps)
                await actuator.pause_keys.press_pause(variant)
                if view is not None:
                    view.request_pause(variant)
                    view.screen_wall = None
                self._pressed = True
            if self.agent_pause is not None:
                try:
                    await self.agent_pause.pause(PauseReason.OPERATOR)  # sees the pause screen: no second press
                    self._owned = True
                    return f"in-game pause ({variant.value}, PauseController)"
                except Exception as exc:  # noqa: BLE001 - not confirmed (focus lost meanwhile, frame unreadable)
                    self.current.notes.append(f"PauseController.pause: {type(exc).__name__}: {exc}")  # type: ignore[union-attr]
            elif not self._pressed:
                r = await actuator.pause(variant)
                self._pressed = bool(getattr(r, "ok", False))
        if self._pressed:
            return f"in-game pause ({variant.value}, unconfirmed)"
        return "none: the in-game pause could not be pressed"

    # -- resume ----------------------------------------------------------------------------------------------
    async def _front(self) -> bool:
        """Bring the game to the front (or wait for the operator to); False when paused again.

        With ``resume_timeout_s`` set, gives up after that long (the game is gone): the gate then
        opens and the next input fails its focus check, so the run reports the problem itself."""
        t0 = self._now()
        while True:
            if self.gate.flag_paused():
                return False
            if getattr(self._controller, "killed", False):
                return True  # the kill switch fired: never bring the game forward again (no input follows anyway)
            if self.resume_timeout_s is not None and self._now() - t0 > self.resume_timeout_s:
                self._log("resume: the game window could not be brought back", f"after {self.resume_timeout_s:.0f}s; continuing (input will fail the focus check)")
                return True
            why = ""
            if self.activate is not None:
                try:
                    res = self.activate()
                    if inspect.isawaitable(res):
                        res = await res
                    if isinstance(res, dict) and not res.get("ok", True):
                        why = str(res.get("reason"))
                except Exception as exc:  # noqa: BLE001
                    why = f"{type(exc).__name__}: {exc}"
            st = self._controller.focus_status()
            if st.ok:
                return True
            if not self._waiting_logged:
                self._waiting_logged = True
                self._log("resume waits for the game window to be frontmost", why or st.reason)
            await self._sleep(self.retry_s)

    async def _leave(self) -> None:
        iv = self.current
        assert iv is not None
        if not await self._front():
            return  # paused again before the game came back: the pause goes on
        notes: list[str] = []
        again = False
        try:
            # while_flagged=False: a pause that begins during this sequence closes the gate again and
            # the next input / capture aborts it (OperatorPaused), so nothing acts behind the operator
            with self.gate.exempt("operator resume", while_flagged=False):
                if iv.mode == "tick_freeze" and self.freezer is not None:
                    await self.freezer.unfreeze()
                    notes.append("tick unfrozen")
                if self._owned and self._agent_paused():
                    await self.agent_pause.resume()
                    notes.append("PauseController resumed")
                elif not self._agent_paused() and (self._pressed or self.resume_unowned):
                    obs = await self.body.observe()
                    scr = obs.screen.value_or_none() if hasattr(obs, "screen") else None
                    if scr is not None and scr.screen in PAUSE_SCREENS:
                        r = await self.body.actuator.resume()
                        notes.append(f"pause screen resumed: {getattr(r, 'ok', None)} {getattr(r, 'reason', '') or ''}".strip())
                self.body.actuator.relock_pending = True  # the client swallows the first motion after a re-lock
                await self.body.capture()  # a fresh frame before anything acts
                notes.append("re-captured")
        except Exception as exc:  # noqa: BLE001 - the run goes on; the next action reports what is wrong
            if self.gate.flag_paused():
                # paused again during the resume sequence: the same pause goes on (freeze again; the
                # latch stays, the interval stays open, auto-resume stays off)
                again = True
                iv.notes.append(f"paused again while resuming ({type(exc).__name__}); done before: {', '.join(notes) or 'nothing'}")
                self._owned = self._owned and self._agent_paused()
                try:
                    iv.mode = await self._freeze()
                except Exception as exc2:  # noqa: BLE001 - input stays blocked whatever happened
                    iv.mode = f"none: freezing failed ({type(exc2).__name__}: {exc2})"
                self._log("operator pause continues (paused again while resuming)", f"world: {iv.mode}")
            else:
                notes.append(f"resume step failed: {type(exc).__name__}: {exc}")
                log.exception("operator resume failed")
        finally:
            if not again:
                if self._saved_auto is not None and hasattr(self.body, "auto_resume_unexpected"):
                    self.body.auto_resume_unexpected = self._saved_auto
                self._saved_auto = None
                self._pressed = self._owned = False
                iv.ended = self._now()
                iv.resume = "; ".join(notes)
                self.intervals.append(iv)
                self.current = None
                self.gate.unlatch()
        if again:
            return
        self._log("operator resume", f"after {iv.duration_s:.1f}s: {iv.resume}")


def maybe_coordinator(body: Any, **kw: Any) -> OperatorPauseCoordinator | None:
    """A coordinator when the body's input controller has an operator gate (None otherwise)."""
    gate = getattr(getattr(body, "controller", None), "operator_gate", None)
    if gate is None:
        return None
    return OperatorPauseCoordinator(body, gate, **kw)


__all__ = ["OperatorInterval", "OperatorPauseCoordinator", "WorldFreezer", "maybe_coordinator"]
