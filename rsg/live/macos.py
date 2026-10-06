"""macOS helpers for live segments: permissions, locating and activating the practice game window.

Input goes only to the Minecraft java window. :func:`activate_game` brings exactly that window
to the front (NSRunningApplication, then the Accessibility frontmost/raise attributes) and
verifies it is the front window of the frontmost application; the PixelBody's focus guard then
re-checks before every input batch.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Any

from rsg.core.availability import untested

PRACTICE_TITLE_MARK = "RSG PRACTICE"


def permissions() -> dict[str, bool | None]:
    """Screen Recording and Accessibility for THIS process (side-effect-free probes)."""
    out: dict[str, bool | None] = {"screen_recording": None, "accessibility": None}
    try:
        import Quartz

        out["screen_recording"] = bool(Quartz.CGPreflightScreenCaptureAccess())
    except Exception:  # noqa: BLE001
        pass
    try:
        import ApplicationServices as AS

        out["accessibility"] = bool(AS.AXIsProcessTrusted())
    except Exception:  # noqa: BLE001
        pass
    return out


@dataclass(frozen=True)
class GameWin:
    window_id: int
    pid: int
    title: str


def _pump(seconds: float) -> None:
    import AppKit

    AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(seconds))


@untested("needs macOS window server access (Screen Recording) and the running practice client")
def find_game_window(title_regex: str = r"^Minecraft\*? 1\.16\.1", *, require_practice: bool = True, pid: int | None = None) -> GameWin:
    """Exactly one on-screen Minecraft 1.16.1 window. ``pid``: only that java process's windows (two
    practice instances have identical titles; the instance's pid is the process listening on its
    oracle port, :func:`rsg.practice.instances.listening_pid`)."""
    import Quartz

    rx = re.compile(title_regex)
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    found = []
    for d in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        title = str(d.get(Quartz.kCGWindowName, "") or "")
        owner = str(d.get(Quartz.kCGWindowOwnerName, "") or "")
        if int(d.get(Quartz.kCGWindowLayer, 0)) == 0 and owner.lower() == "java" and rx.search(title):
            found.append(GameWin(int(d.get(Quartz.kCGWindowNumber, 0)), int(d.get(Quartz.kCGWindowOwnerPID, 0)), title))
    found = select_game_windows(found, pid)
    if len(found) != 1:
        raise RuntimeError(f"expected exactly one Minecraft 1.16.1 window{'' if pid is None else f' of pid {pid}'}, found {len(found)}: {[w.title for w in found]}")
    w = found[0]
    if require_practice and PRACTICE_TITLE_MARK not in w.title:
        raise RuntimeError(f"the game window is not the practice instance (title {w.title!r}); live segments run only there")
    return w


def select_game_windows(found: list[GameWin], pid: int | None) -> list[GameWin]:
    """The candidate windows of process ``pid`` (all of them when ``pid`` is None)."""
    return list(found) if pid is None else [w for w in found if w.pid == int(pid)]


def is_front(win: GameWin) -> tuple[bool, str]:
    import AppKit
    import Quartz

    _pump(0.02)
    app = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
    pid = None if app is None else int(app.processIdentifier())
    if pid != win.pid:
        return False, f"frontmost app pid {pid} is not the game (pid {win.pid})"
    opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
    for d in Quartz.CGWindowListCopyWindowInfo(opts, Quartz.kCGNullWindowID) or []:
        if int(d.get(Quartz.kCGWindowOwnerPID, -1)) == win.pid and int(d.get(Quartz.kCGWindowLayer, 0)) == 0:
            wid = int(d.get(Quartz.kCGWindowNumber, 0))
            return (wid == win.window_id), ("ok" if wid == win.window_id else f"front window {wid} is not {win.window_id}")
    return False, "the game has no on-screen window"


@untested("needs macOS Accessibility and the running practice client")
def activate_game(win: GameWin, timeout_s: float = 3.0) -> dict[str, Any]:
    """Bring the game window to the front and verify (never touches any other application).

    Refused while the operator pause is on: bringing the game forward is what steals the
    operator's focus (rsg.shell.operator_pause)."""
    from rsg.shell.operator_pause import OperatorPause

    op = OperatorPause().read()
    if op.paused:
        return {"ok": False, "reason": f"operator pause is on ({op.reason}); the game is not brought to the front", "operator_paused": True}
    import AppKit
    import ApplicationServices as AS

    app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(win.pid)
    if app is None:
        return {"ok": False, "reason": f"no running app with pid {win.pid}"}
    end = time.time() + timeout_s
    step = 0
    tried: list[str] = []
    flag = OperatorPause()
    while True:
        if flag.is_paused():
            return {"ok": False, "reason": "operator pause began during activation", "tried": tried, "operator_paused": True}
        ok, why = is_front(win)
        if ok:
            return {"ok": True, "reason": "ok", "tried": tried}
        if time.time() > end:
            return {"ok": False, "reason": why, "tried": tried}
        if step == 0:
            tried.append("NSRunningApplication.activate")
            app.unhide()
            app.activateWithOptions_(AppKit.NSApplicationActivateIgnoringOtherApps | AppKit.NSApplicationActivateAllWindows)
        elif step == 3:
            tried.append("AXFrontmost+AXRaise")
            axapp = AS.AXUIElementCreateApplication(win.pid)
            AS.AXUIElementSetAttributeValue(axapp, "AXFrontmost", True)
            err, wins = AS.AXUIElementCopyAttributeValue(axapp, "AXWindows", None)
            for w in list(wins or []) if err == 0 else []:
                e2, t = AS.AXUIElementCopyAttributeValue(w, "AXTitle", None)
                if e2 == 0 and "Minecraft" in str(t or ""):
                    AS.AXUIElementPerformAction(w, "AXRaise")
                    AS.AXUIElementSetAttributeValue(w, "AXMain", True)
                    break
        step += 1
        _pump(0.15)


def screen_locked(*, run: Any = None) -> bool | None:
    """True while the macOS session's screen is locked (``CGSSessionScreenIsLocked`` in the IO
    registry root), False when not, None when it cannot be told. While locked no frame shows the
    game and no input reaches it (live micro-bench T1 2026-10-06: a lock mid-batch stalled one
    trial for six minutes and refused the next)."""
    import subprocess

    runner = run or subprocess.run
    try:
        out = runner(["/usr/sbin/ioreg", "-n", "Root", "-d1", "-a"], capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001 - unknown, never "unlocked"
        return None
    text = getattr(out, "stdout", "") or ""
    m = re.search(r"<key>CGSSessionScreenIsLocked</key>\s*<(true|false)/>", text)
    if m is None:
        return False if "<key>IOConsoleUsers</key>" in text else None
    return m.group(1) == "true"


__all__ = ["GameWin", "PRACTICE_TITLE_MARK", "activate_game", "find_game_window", "is_front", "permissions", "screen_locked", "select_game_windows"]
