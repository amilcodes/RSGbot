"""``python -m rsg.live.launcher``: the Minecraft Launcher, for the RELAUNCH exception only
(docs/LIVE_RULES.md: the game has exited and the screen is unlocked; click Play on
"RSG Practice (Fabric)"; the mod's ``autoload_world`` then opens "New World"). The package home of
the lost ``ops/launcher.py``.

    status                        launcher pids / windows, whether the game is running, frontmost app,
                                  screen lock, operator pause (read only)
    open                          ``open -b com.mojang.minecraftlauncher`` (refused while the game runs,
                                  the screen is locked or the operator pause is on)
    capture [NAME]                the launcher WINDOW's image -> <paths.live_dir>/checks/launcher-NAME.png
                                  plus .json geometry (pixel -> screen point)
    click X Y [--capture-after NAME] [--settle S]
                                  one left click at launcher-window PIXEL (X, Y) of a capture. Refused unless:
                                  the screen is unlocked, the operator pause is off, the game is not running,
                                  the launcher is frontmost after activation and the topmost window at the
                                  point is the launcher's
    quit                          graceful quit of the launcher (NSRunningApplication.terminate)

Never types anything (no credentials, no text fields). If a capture shows a login, account, EULA /
terms, purchase or update prompt: stop and report, do not click. To quit the GAME use the oracle
(``python -m rsg.practice.oracle_cli call client.quit --mutate``), never a signal.

Window images and clicks need Screen Recording / Accessibility, which Terminal holds: the command
re-runs itself inside Terminal (``--here`` turns that off). Each action appends a ``[launcher]`` line
to the live operator log. Exit: 0 ok, 2 refused, 3 failed.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXIT_OK, EXIT_REFUSED, EXIT_FAILED = 0, 2, 3
LAUNCHER_BUNDLE = "com.mojang.minecraftlauncher"
GAME_MIN_HEIGHT_PT = 300.0

Rect = tuple[float, float, float, float]


@dataclass
class ClickState:
    screen_locked: bool | None
    operator_paused: bool
    game_running: bool
    launcher_window: Rect | None
    launcher_front: bool
    topmost_pid_at_point: int | None
    launcher_pids: tuple[int, ...]
    point: tuple[float, float]


def window_px_to_screen(bounds: Rect, scale: float, px: float, py: float) -> tuple[float, float]:
    """A pixel of a window image (origin top-left, ``scale`` px per point) -> global screen point."""
    s = scale if scale > 0 else 1.0
    return bounds[0] + px / s, bounds[1] + py / s


def click_refusal(s: ClickState) -> str | None:
    """Why a launcher click must not happen, or None (pure; every gate of the relaunch exception)."""
    if s.screen_locked is not False:
        return "the screen is locked (or its state is unknown); work offline"
    if s.operator_paused:
        return "the operator pause is on"
    if s.game_running:
        return "the game is running; the launcher is only driven to relaunch an exited game"
    if not s.launcher_pids or s.launcher_window is None:
        return "the launcher has no window"
    x, y, w, h = s.launcher_window
    px, py = s.point
    if not (x <= px < x + w and y <= py < y + h):
        return f"point {s.point} is outside the launcher window {s.launcher_window}"
    if not s.launcher_front:
        return "the launcher is not the frontmost app"
    if s.topmost_pid_at_point not in s.launcher_pids:
        return f"another window (pid {s.topmost_pid_at_point}) covers the point"
    return None


def game_running(windows: list[Any]) -> bool:
    """A Minecraft (java) normal-layer window of game size is on screen (pure over WindowInfo-likes)."""
    return any(w.owner_name.lower() == "java" and w.layer == 0 and w.bounds_pt[3] >= GAME_MIN_HEIGHT_PT for w in windows)


def topmost_pid_at(windows: list[Any], x: float, y: float) -> int | None:
    for w in windows:  # front to back
        if w.layer < 0 or w.owner_name in ("Window Server", "Dock") or w.bounds_pt[2] <= 1 or w.bounds_pt[3] <= 1:
            continue
        if w.layer > 0 and w.bounds_pt[1] < 40 and w.owner_name in ("SystemUIServer", "Control Center", "Spotlight"):
            continue  # menu bar extras
        bx, by, bw, bh = w.bounds_pt
        if bx <= x < bx + bw and by <= y < by + bh:
            return w.owner_pid
    return None


# -- OS side (Terminal job) ---------------------------------------------------------------------------------------
def _appkit() -> Any:  # pragma: no cover
    import AppKit

    return AppKit


def launcher_pids() -> tuple[int, ...]:  # pragma: no cover - AppKit
    apps = _appkit().NSRunningApplication.runningApplicationsWithBundleIdentifier_(LAUNCHER_BUNDLE) or []
    return tuple(int(a.processIdentifier()) for a in apps)


def _windows() -> list[Any]:  # pragma: no cover
    from rsg.shell.window import QuartzWindowLister

    return QuartzWindowLister().list_windows()


def launcher_window(windows: list[Any], pids: tuple[int, ...]) -> Any | None:
    for w in windows:
        if w.owner_pid in pids and w.layer == 0 and w.bounds_pt[2] > 100 and w.bounds_pt[3] > 100:
            return w
    return None


def _frontmost_pid() -> int | None:  # pragma: no cover
    ak = _appkit()
    ak.NSRunLoop.currentRunLoop().runUntilDate_(ak.NSDate.dateWithTimeIntervalSinceNow_(0.05))
    a = ak.NSWorkspace.sharedWorkspace().frontmostApplication()
    return None if a is None else int(a.processIdentifier())


def _paused() -> bool:
    try:
        from rsg.shell.operator_pause import OperatorPause

        return OperatorPause().is_paused()
    except Exception:  # noqa: BLE001
        return True


def _locked() -> bool | None:
    from .macos import screen_locked

    return screen_locked()


def _log(action: str, result: str) -> None:
    try:
        from .evidence import operator_log
        from .paths import live_paths

        operator_log(live_paths().operator_log, "launcher", action, result)
    except Exception:  # noqa: BLE001
        pass


def cmd_status(a: argparse.Namespace) -> dict[str, Any]:  # pragma: no cover
    wins = _windows()
    pids = launcher_pids()
    lw = launcher_window(wins, pids)
    return {"launcher_pids": list(pids), "launcher_window": None if lw is None else {"bounds_pt": list(lw.bounds_pt), "scale": lw.scale, "window_id": lw.window_id},
            "game_running": game_running(wins), "frontmost_pid": _frontmost_pid(), "screen_locked": _locked(), "operator_paused": _paused()}


def cmd_open(a: argparse.Namespace) -> dict[str, Any]:  # pragma: no cover
    locked, paused, running = _locked(), _paused(), game_running(_windows())
    why = "the screen is locked" if locked is not False else ("the operator pause is on" if paused else ("the game is running" if running else None))
    if why:
        return {"ok": False, "refused": why}
    r = subprocess.run(["open", "-b", LAUNCHER_BUNDLE], capture_output=True, text=True)
    time.sleep(a.wait)
    return {"open_rc": r.returncode, **cmd_status(a)}


def _capture(name: str | None) -> dict[str, Any]:  # pragma: no cover
    import cv2

    from .paths import live_paths
    from .window import grab_window

    lw = launcher_window(_windows(), launcher_pids())
    if lw is None:
        return {"ok": False, "error": "the launcher has no window"}
    img = grab_window(lw.window_id)
    scale = img.shape[1] / lw.bounds_pt[2] if lw.bounds_pt[2] else lw.scale
    d = live_paths().checks
    d.mkdir(parents=True, exist_ok=True)
    stem = f"launcher-{name or time.strftime('%Y%m%d-%H%M%S')}"
    cv2.imwrite(str(d / f"{stem}.png"), img)
    geo = {"bounds_pt": list(lw.bounds_pt), "scale": scale, "size_px": [int(img.shape[1]), int(img.shape[0])], "note": "pixel (px,py) -> screen (x + px/scale, y + py/scale)"}
    (d / f"{stem}.json").write_text(json.dumps(geo, indent=1))
    return {"saved": str(d / f"{stem}.png"), **geo}


def cmd_capture(a: argparse.Namespace) -> dict[str, Any]:  # pragma: no cover
    return _capture(a.name)


def _activate(pid: int, timeout_s: float = 3.0) -> bool:  # pragma: no cover
    ak = _appkit()
    app = ak.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    if app is None:
        return False
    app.activateWithOptions_(ak.NSApplicationActivateIgnoringOtherApps)
    end = time.time() + timeout_s
    while time.time() < end:
        if _frontmost_pid() == pid:
            return True
        time.sleep(0.1)
    return False


def _post_click(x: float, y: float) -> None:  # pragma: no cover - Quartz events (Accessibility)
    from rsg.shell.macos import quartz

    q = quartz("live.launcher")
    pt = q.CGPointMake(x, y)
    for kind in (q.kCGEventMouseMoved, q.kCGEventLeftMouseDown, q.kCGEventLeftMouseUp):
        ev = q.CGEventCreateMouseEvent(None, kind, pt, q.kCGMouseButtonLeft)
        q.CGEventPost(q.kCGHIDEventTap, ev)
        time.sleep(0.06)


def cmd_click(a: argparse.Namespace) -> dict[str, Any]:  # pragma: no cover
    pids = launcher_pids()
    wins = _windows()
    lw = launcher_window(wins, pids)
    locked, paused, running = _locked(), _paused(), game_running(wins)
    if getattr(a, "another_instance", False):
        # starting an ADDITIONAL practice instance (docs/LIVE_RULES.md 'Instances'): a running game is expected
        running = False
    front = False
    if lw is not None and locked is False and not paused and not running:
        front = _activate(lw.owner_pid)
        wins = _windows()
        lw = launcher_window(wins, pids)
    pt = window_px_to_screen(lw.bounds_pt, lw.scale, a.x, a.y) if lw is not None else (float("nan"), float("nan"))
    st = ClickState(locked, paused, running, None if lw is None else lw.bounds_pt, front, topmost_pid_at(wins, *pt), pids, pt)
    why = click_refusal(st)
    if why:
        return {"ok": False, "refused": why, "point": list(pt)}
    if _paused():  # re-check right before the event
        return {"ok": False, "refused": "the operator pause began", "point": list(pt)}
    _post_click(*pt)
    out: dict[str, Any] = {"clicked_screen_pt": list(pt), "window_px": [a.x, a.y]}
    if a.capture_after:
        time.sleep(a.settle)
        out["capture"] = _capture(a.capture_after)
    return out


def cmd_quit(a: argparse.Namespace) -> dict[str, Any]:  # pragma: no cover
    apps = _appkit().NSRunningApplication.runningApplicationsWithBundleIdentifier_(LAUNCHER_BUNDLE) or []
    sent = [bool(x.terminate()) for x in apps]
    t0 = time.time()
    while launcher_pids() and time.time() - t0 < a.timeout:
        time.sleep(0.5)
    return {"terminate_sent": sent, "remaining_pids": list(launcher_pids())}


CMDS = {"status": cmd_status, "open": cmd_open, "capture": cmd_capture, "click": cmd_click, "quit": cmd_quit}
NEEDS = {"status": ("screen_recording",), "open": ("screen_recording",), "capture": ("screen_recording",), "click": ("screen_recording", "accessibility"), "quit": ()}


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.launcher", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--here", action="store_true", help="never re-run inside Terminal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    p = sub.add_parser("open")
    p.add_argument("--wait", type=float, default=3.0)
    p = sub.add_parser("capture")
    p.add_argument("name", nargs="?")
    p = sub.add_parser("click")
    p.add_argument("x", type=float)
    p.add_argument("y", type=float)
    p.add_argument("--capture-after", dest="capture_after")
    p.add_argument("--settle", type=float, default=1.0)
    p.add_argument("--another-instance", dest="another_instance", action="store_true", help="allow the click while a practice game runs (starting an extra instance, e.g. Play on RSG Practice 2); the user must have asked for it")
    p = sub.add_parser("quit")
    p.add_argument("--timeout", type=float, default=20.0)
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = parser().parse_args(argv)
    from .terminal import needs_relay, relay

    if not a.here and NEEDS[a.cmd] and needs_relay(NEEDS[a.cmd]):
        return relay("rsg.live.launcher", ["--here", *argv], timeout_s=120.0)
    try:
        out = CMDS[a.cmd](a)
        rc = EXIT_REFUSED if out.get("refused") else (EXIT_FAILED if out.get("ok") is False else EXIT_OK)
        out.setdefault("ok", rc == EXIT_OK)
    except Exception as exc:  # noqa: BLE001
        out, rc = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, EXIT_FAILED
    if a.cmd != "status":
        _log(" ".join(argv)[:120], "ok" if out.get("ok") else str(out.get("refused") or out.get("error"))[:200])
    print(json.dumps(out, indent=1, default=str))
    return rc


__all__ = ["ClickState", "click_refusal", "game_running", "launcher_window", "main", "topmost_pid_at", "window_px_to_screen"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
