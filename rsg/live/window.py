"""``python -m rsg.live.window``: the game window's metadata and a capture check (read only; never
activates, raises or sends input). The package home of the lost ``ops/macwin.py`` read side.

    perms                         Screen Recording / Accessibility of this process, Terminal job or not
    info                          game windows (title, practice mark, bounds, scale, on screen), how much of
                                  the game window other windows cover, the frontmost app, screen lock
    capture [--out FILE] [--twice S]
                                  the game WINDOW's own image (never the screen) -> PNG under
                                  <paths.live_dir>/checks/ + size, brightness, black fraction; ``--twice``
                                  grabs again after S seconds and reports whether the image changed
                                  (a fully covered window's image goes stale, rsg.shell.window_capture)

Window titles and window images need Screen Recording, which Terminal holds on this Mac: without it
the command re-runs itself inside Terminal (``--here`` turns that off). Mod frames need no grant:
``python -m rsg.shell.mod_frames status|grab``. Output: one JSON object; exit 0 ok, 3 no game window,
4 no permission.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

EXIT_OK, EXIT_NO_WINDOW, EXIT_NO_PERMISSION = 0, 3, 4
IGNORED_OWNERS = frozenset({"Window Server", "Dock", "SystemUIServer", "Control Center", "Spotlight", "Notification Center"})

Rect = tuple[float, float, float, float]


def covered_fraction(target: Rect, above: Iterable[Rect], *, samples: int = 48) -> float:
    """Fraction of ``target`` covered by the union of ``above`` (grid sampled; pure)."""
    x, y, w, h = target
    if w <= 0 or h <= 0:
        return 1.0
    rects = [r for r in above if r[2] > 0 and r[3] > 0]
    if not rects:
        return 0.0
    xs = x + (np.arange(samples) + 0.5) * w / samples
    ys = y + (np.arange(samples) + 0.5) * h / samples
    gx, gy = np.meshgrid(xs, ys)
    cov = np.zeros_like(gx, dtype=bool)
    for rx, ry, rw, rh in rects:
        cov |= (gx >= rx) & (gx < rx + rw) & (gy >= ry) & (gy < ry + rh)
    return round(float(cov.mean()), 3)


def game_report(windows: Sequence[Any], title_regex: str, practice_mark: str = "RSG PRACTICE") -> dict[str, Any]:
    """Game windows among ``windows`` (front to back, WindowInfo-like) and the share covered (pure)."""
    rx = re.compile(title_regex)
    games = []
    for i, w in enumerate(windows):
        if w.layer != 0 or w.owner_name.lower() != "java" or not rx.search(w.title or ""):
            continue
        above = [o.bounds_pt for o in windows[:i] if o.layer >= 0 and o.owner_name not in IGNORED_OWNERS and o.owner_pid != w.owner_pid and o.bounds_pt[2] > 1 and o.bounds_pt[3] > 1]
        games.append({
            "window_id": w.window_id, "pid": w.owner_pid, "title": w.title, "practice": practice_mark in (w.title or ""),
            "bounds_pt": list(w.bounds_pt), "scale": w.scale, "on_screen": w.on_screen, "front_index": i,
            "covered_fraction": covered_fraction(w.bounds_pt, above),
        })
    java_untitled = sum(1 for w in windows if w.owner_name.lower() == "java" and w.layer == 0 and not w.title)
    return {"game_windows": games, "count": len(games), "java_windows_without_title": java_untitled}


def image_stats(img: np.ndarray) -> dict[str, Any]:
    """Size, mean brightness, the near-black share and a content hash of a BGR image (pure)."""
    gray = img[..., :3].mean(axis=2)
    return {
        "size_px": [int(img.shape[1]), int(img.shape[0])],
        "mean": round(float(gray.mean()), 1),
        "std": round(float(gray.std()), 1),
        "black_fraction": round(float((gray < 8).mean()), 3),
        "sha1": hashlib.sha1(np.ascontiguousarray(img).tobytes()).hexdigest()[:16],
    }


def _frontmost() -> dict[str, Any]:  # pragma: no cover - AppKit
    try:
        import AppKit

        AppKit.NSRunLoop.currentRunLoop().runUntilDate_(AppKit.NSDate.dateWithTimeIntervalSinceNow_(0.02))
        a = AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        return {"pid": None if a is None else int(a.processIdentifier()), "name": None if a is None else str(a.localizedName() or "")}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"{type(exc).__name__}: {exc}"}


def _list_windows() -> list[Any]:  # pragma: no cover - window server
    from rsg.shell.window import QuartzWindowLister

    return QuartzWindowLister().list_windows()


def _title_regex() -> str:
    from .profile import live_settings

    return live_settings().input.window_title_regex


def cmd_info(a: argparse.Namespace) -> tuple[dict[str, Any], int]:  # pragma: no cover - window server
    from .macos import screen_locked

    rep = game_report(_list_windows(), _title_regex())
    rep.update({"frontmost": _frontmost(), "screen_locked": screen_locked()})
    return rep, (EXIT_OK if rep["count"] else EXIT_NO_WINDOW)


def grab_window(window_id: int) -> np.ndarray:  # pragma: no cover - window server
    from rsg.shell.macos import quartz
    from rsg.shell.window_capture import cgimage_to_bgr

    q = quartz("live.window")
    opts = int(q.kCGWindowImageBoundsIgnoreFraming) | int(q.kCGWindowImageBestResolution)
    img = q.CGWindowListCreateImage(q.CGRectNull, q.kCGWindowListOptionIncludingWindow, window_id, opts)
    if img is None or int(q.CGImageGetWidth(img)) == 0:
        raise RuntimeError(f"the window server returned no image for window {window_id} (minimized or on another Space?)")
    return cgimage_to_bgr(q, img)


def cmd_capture(a: argparse.Namespace) -> tuple[dict[str, Any], int]:  # pragma: no cover - window server
    import cv2

    rep = game_report(_list_windows(), _title_regex())
    if rep["count"] != 1:
        return {"error": f"expected one game window, found {rep['count']}", **rep}, EXIT_NO_WINDOW
    g = rep["game_windows"][0]
    img = grab_window(g["window_id"])
    out = Path(a.out) if a.out else _checks_dir() / f"window-{time.strftime('%Y%m%d-%H%M%S')}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), img)
    res: dict[str, Any] = {"window": g, "saved": str(out), "first": image_stats(img)}
    if a.twice:
        time.sleep(a.twice)
        res["second"] = image_stats(grab_window(g["window_id"]))
        res["changed"] = res["second"]["sha1"] != res["first"]["sha1"]
    return res, EXIT_OK


def _checks_dir() -> Path:
    from .paths import live_paths

    return live_paths().checks


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.window", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--here", action="store_true", help="never re-run inside Terminal")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("perms")
    sub.add_parser("info")
    c = sub.add_parser("capture")
    c.add_argument("--out", default=None)
    c.add_argument("--twice", type=float, default=0.0, help="grab again after S seconds; report whether the image changed")
    return ap


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    a = parser().parse_args(argv)
    from .macos import permissions
    from .terminal import in_terminal, needs_relay, relay

    if a.cmd == "perms":
        print(json.dumps({**permissions(), "in_terminal": in_terminal()}, indent=1))
        return EXIT_OK
    if not a.here and needs_relay(("screen_recording",)):
        return relay("rsg.live.window", ["--here", *argv], timeout_s=60.0)
    try:
        out, rc = (cmd_info if a.cmd == "info" else cmd_capture)(a)
    except Exception as exc:  # noqa: BLE001
        out, rc = {"error": f"{type(exc).__name__}: {exc}"}, EXIT_NO_PERMISSION
    print(json.dumps(out, indent=1, default=str))
    return rc


__all__ = ["covered_fraction", "game_report", "image_stats", "main"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
