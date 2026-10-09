"""Background input for live segment attempts (``python -m rsg.live run SEGMENT --background``).

The agent keeps playing the practice instance while the operator uses the Mac for other work:

* input goes through the practice mod (:class:`~rsg.shell.mod_input.ModInputBackend`, its own
  oracle session holding ``INPUT_MOD``), never through the OS event stream, so Minecraft does
  not need to be the frontmost application;
* frames are the client's own framebuffer, read inside the game by the practice mod
  (:class:`~rsg.shell.mod_frames.ModFrameGrabber`, ``Channel.FRAME_MOD``) when the practice config
  has ``"frame_export": {"enabled": true}``: live while the window is fully covered. Without it,
  the game window's own image (:class:`~rsg.shell.window_capture.WindowImageGrabber`), which goes
  STALE while the window is fully covered (live finding 2026-10-06 16:25). Either way a covering
  application's pixels never reach perception or the models;
* the game window is NEVER activated: :meth:`BackgroundInput.activate` only checks that exactly
  one practice window exists (and, after the body started, re-engages the mod after an operator
  pause); it never calls ``activate_game``;
* with an explicit practice instance (``instance=``: ``--instance N`` / ``--game-dir``; two
  instances can run side by side) the OS window is not looked up at all: the body's window is a
  :class:`~rsg.shell.mod_window.ModGameWindow` (size and scale from the mod's frame header, the
  java pid from the process listening on the instance's oracle port), so a window on another
  desktop or a second identical window does not matter. The session heartbeat goes to the
  instance's own file (``agent_session.i<N>.json``); the operator pause flag stays shared;
* the operator pause hotkey (Ctrl+Alt+Shift+P) and the kill switch (Ctrl+Alt+Shift+K) work as
  always; the daemon does not auto-pause on the operator's own typing (heartbeat
  ``input_path: "mod"``); clicking into the game window or pressing a key in it suspends the mod
  and sets the operator pause (``user_input``) until the hotkey resumes;
* the attempt record says ``input_path: "mod"`` and ``capture_path`` (``"mod"`` or ``"window"``):
  these attempts are not OS-input evidence.

Requirements: the rsg-practice jar with remote input (``mods/rsg-practice/DESIGN.md`` "Remote
input") installed, ``"remote_input": {"enabled": true}`` in ``config/rsg-practice.json`` at game
start, vsync off, and a corner of the game window left visible on the current Space (a fully
covered or minimized window can be throttled by App Nap; the guard then stops input). For frames
while the window is fully covered: ``"frame_export": {"enabled": true}`` as well (PROTOCOL.md
section 15).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rsg.core.ruleset import Channel, Ruleset, RunMode

INPUT_PATH = "mod"


class BackgroundInput:
    """The background-input pieces of one live attempt: body factory and the no-activation activator."""

    def __init__(self, ruleset: Ruleset, *, game_dir: Path | None = None, config: Any = None, heartbeat_timeout_ms: int | None = None, client: Any = None, instance: Any = None) -> None:
        if ruleset.mode not in (RunMode.TRAINING, RunMode.VALIDATION):
            raise ValueError(f"background input is a TRAINING / VALIDATION feature, not {ruleset.mode.value}")
        from rsg.shell.mod_input import ModInputBackend

        self.instance = instance  # rsg.practice.instances.PracticeInstance: mod-described window, own heartbeat
        if client is None:
            from rsg.practice import PracticeClientConfig, PracticeOracleClient

            from .arena import PRACTICE_GAME_DIR

            if config is None and instance is not None:
                config = instance.client_config()
            cfg = config or PracticeClientConfig.from_settings(None, game_dir=game_dir or PRACTICE_GAME_DIR)
            client = PracticeOracleClient(ruleset.require(Channel.MINEFLAYER_STATE_FULL), ruleset.require(Channel.INPUT_MOD), config=cfg)
        self.client = client
        self.ruleset = ruleset
        self.frame_endpoint = self._frame_endpoint(client)
        self.capture_path = "mod" if self.frame_endpoint is not None else "window"
        self.backend = ModInputBackend(
            ruleset.require(Channel.INPUT_MOD),
            transport=client,
            **({} if heartbeat_timeout_ms is None else {"heartbeat_timeout_ms": heartbeat_timeout_ms}),
            on_operator_suspend=self._operator_took_over,
            close_transport=True,
        )
        self.started = False
        self.operator_takeovers: list[str] = []

    # -- frames --------------------------------------------------------------------------------------------
    def _frame_endpoint(self, client: Any) -> Any:
        """The mod's frame socket when this ruleset holds FRAME_MOD and the practice config enables
        frame export (read from the client's config: same game dir and token), else None."""
        import logging

        log = logging.getLogger(__name__)
        if not self.ruleset.allows(Channel.FRAME_MOD):
            return None
        cfg = getattr(client, "config", None)
        mod_config = getattr(cfg, "mod_config", None)
        mc = mod_config() if callable(mod_config) else None
        if mc is None or not getattr(mc, "frame_export_enabled", False):
            log.warning("background play: frame_export is not enabled in the practice config; frames come from the window image, which goes STALE while the window is fully covered")
            return None
        try:
            from rsg.shell.mod_frames import FrameEndpoint

            return FrameEndpoint(port=int(mc.frame_port), token=cfg.resolve_token(), enabled_in_config=True)
        except Exception as exc:  # noqa: BLE001 - fall back to the window image, loudly
            log.warning("background play: no frame-export endpoint (%s); using the window image", exc)
            return None

    def frame_grabber(self) -> Any:
        """A fresh ModFrameGrabber (its own frame-socket connection), or None for the window image."""
        if self.frame_endpoint is None:
            return None
        from rsg.shell.mod_frames import ModFrameGrabber

        return ModFrameGrabber.from_endpoint(self.ruleset.require(Channel.FRAME_MOD), endpoint=self.frame_endpoint)

    # -- body ----------------------------------------------------------------------------------------------
    def java_pid(self) -> int | None:
        """The instance's game process (listening on its oracle port), when an instance is set."""
        if self.instance is None:
            return None
        try:
            return self.instance.java_pid()
        except Exception:  # noqa: BLE001 - informational
            return None

    def game_window(self, settings: Any, ruleset: Ruleset, grabber: Any) -> Any:
        """The body's window. Legacy (no instance): None, the body looks the OS window up by title.
        With an instance and mod frames: a :class:`~rsg.shell.mod_window.ModGameWindow`. With an
        instance but window images: the OS window of the instance's java process only."""
        if self.instance is None:
            return None
        label = getattr(self.instance, "label", "")
        if grabber is not None and getattr(grabber, "capture_path", None) == "mod":
            from rsg.shell.mod_window import ModGameWindow, header_source

            return ModGameWindow(header_source(grabber), pid=self.java_pid, label=label)
        from rsg.shell.capture import game_window_from_settings

        win = game_window_from_settings(settings, ruleset=ruleset)
        win.finder.owner_pid = self.java_pid()
        return win

    def operator_gate(self) -> Any:
        """The operator gate of this session: the SHARED pause flag (every instance stops on it) and
        the instance's own heartbeat file. None (legacy): the body builds the default one."""
        if self.instance is None:
            return None
        from rsg.shell.operator_pause import OperatorGate, OperatorPause, SessionHeartbeat, heartbeat_path

        return OperatorGate(OperatorPause(), SessionHeartbeat(heartbeat_path(self.instance.n), input_path="mod", what=f"rsg.live {self.instance.label}"))

    def body_factory(self, settings: Any, ruleset: Ruleset, clock: Any, bus: Any, *, facts: Any, latency: Any) -> Any:
        from rsg.bodies.pixel import build_pixel_body

        grabber = self.frame_grabber()
        extra: dict[str, Any] = {}
        win = self.game_window(settings, ruleset, grabber)
        if win is not None:
            extra["window"] = win
        gate = self.operator_gate()
        if gate is not None:
            extra["operator_gate"] = gate
        body = build_pixel_body(settings, ruleset, clock, bus, facts=facts, latency=latency, backend=self.backend, input_path=INPUT_PATH, grabber=grabber, **extra)
        self.started = True
        return body

    # -- operator ------------------------------------------------------------------------------------------
    def _operator_took_over(self, reason: str) -> None:
        """The mod suspended because the operator focused or used the game window: set the operator
        pause (the coordinator freezes what it can; the hotkey resumes)."""
        from rsg.shell.operator_pause import OperatorPause

        self.operator_takeovers.append(reason)
        try:
            flag = OperatorPause()
            if not flag.is_paused():
                flag.set_paused("user_input", by="practice mod", detail=f"game window {reason.replace('operator_', '')}")
        except Exception:  # noqa: BLE001 - the mod already released every key; the guard blocks input
            pass

    def activate(self) -> Any:
        """Never brings the game forward. Before the body started: a dict (the window check). After:
        an awaitable that re-engages the mod after a suspension (the operator coordinator awaits it)."""
        from rsg.shell.operator_pause import OperatorPause

        op = OperatorPause().read()
        if op.paused:
            return {"ok": False, "reason": f"operator pause is on ({op.reason})", "operator_paused": True}
        if self.instance is not None:
            # the OS window is not needed (mod input, mod-described window): it may be on another
            # desktop, and a second instance has an identical title
            info = {"ok": True, "reason": "background input: the OS window is not looked up or activated", "instance": self.instance.n, "window": {"pid": self.java_pid(), "source": "mod" if self.frame_endpoint is not None else "window"}}
        else:
            try:
                from .macos import find_game_window

                win = find_game_window()
            except Exception as exc:  # noqa: BLE001
                return {"ok": False, "reason": f"no practice game window on this Space: {exc}"}
            info = {"ok": True, "reason": "background input: the game window is not activated", "window": {"id": win.window_id, "pid": win.pid, "title": win.title}}
        if not self.backend.engaged and self.backend.fault is None:
            # not started yet (the body's start engages the mod): never next to an OS-input session
            other = other_os_input_session()
            if other is not None:
                return {"ok": False, "reason": f"another agent session drives the game with OS input (pid {other.get('pid')}, {other.get('what')}); background input would fight it and turn off the operator daemon's auto-pause for it"}
            return info
        return self._reengage(info)

    async def _reengage(self, info: dict[str, Any]) -> dict[str, Any]:
        try:
            ok = await self.backend.reengage()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"re-engaging the practice mod failed: {type(exc).__name__}: {exc}"}
        if not ok:
            return {"ok": False, "reason": f"remote input stays off: {self.backend.fault}"}
        return info


def other_os_input_session(*, now: float | None = None) -> dict[str, Any] | None:
    """The live OS-input agent session of ANOTHER process (``agent_session.json``), or None.

    The session heartbeat is one shared file: a background session's beats (``input_path: "mod"``)
    would overwrite an OS-input session's and switch the daemon's auto-pause off for it, and both
    sessions would drive the same game. So a background attempt does not start next to one."""
    import os
    import time

    from rsg.shell.operator_pause import SESSION_MAX_AGE_S, SessionHeartbeat

    hb = SessionHeartbeat().read()
    if not hb or hb.get("input_path", "os") != "os":
        return None
    t, pid = hb.get("t"), hb.get("pid")
    if not isinstance(t, (int, float)) or (time.time() if now is None else now) - float(t) > SESSION_MAX_AGE_S:
        return None
    if not isinstance(pid, int) or pid == os.getpid():
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except OSError:
        pass  # exists (another user's process): treat as live
    return hb


__all__ = ["BackgroundInput", "INPUT_PATH", "other_os_input_session"]
