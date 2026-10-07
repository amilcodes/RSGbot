"""``python -m rsg.live.perc FRAME.png [...]``: run the pixel readers (F3 overlay, HUD, screen, chat ...)
on saved frames, offline (no game, no permission). The package home of the lost ``ops/perc.py``.

    python -m rsg.live.perc FRAME [FRAME ...] [--only f3,hud,screen] [--resize auto|off] [--json]

The sources are built from the live practice profile (:func:`rsg.live.profile.live_settings`: GUI
scale 3, the 2992x1800 framebuffer, the user's 1.16.1 jar). Frames must be full-size content frames
(``python -m rsg.shell.mod_frames grab`` or a window capture without the title bar); attempt evidence
frames are saved at half size, so ``--resize auto`` (default) scales a frame whose size differs from
the profile back to it with nearest-neighbour and says so (small text may then misread).
Output: per frame, per channel: status, confidence, value, detail, and ms.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from typing import Any, Sequence

import numpy as np


def jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    if hasattr(v, "model_dump"):
        try:
            return v.model_dump(mode="json")
        except Exception:  # noqa: BLE001
            return str(v)
    if isinstance(v, (list, tuple)):
        return [jsonable(x) for x in v]
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if hasattr(v, "value") and isinstance(v.value, (str, int)):
        return v.value
    return str(v)


def fit(px: np.ndarray, size: tuple[int, int] | None, mode: str) -> tuple[np.ndarray, str | None]:
    """Resize ``px`` to ``size`` (w, h) when ``mode`` is auto and the sizes differ (nearest; pure)."""
    if mode != "auto" or size is None or (px.shape[1], px.shape[0]) == size:
        return px, None
    import cv2

    note = f"resized {px.shape[1]}x{px.shape[0]} -> {size[0]}x{size[1]} (nearest); small text may misread"
    return cv2.resize(px, size, interpolation=cv2.INTER_NEAREST), note


def build_sources(settings: Any) -> dict[str, Any]:  # pragma: no cover - needs the user's jar
    from rsg.core.knowledge import FactBase
    from rsg.perception.hud.factory import hud_gui_sources_from_settings
    from rsg.perception.overlay.factory import overlay_sources_from_settings

    facts = FactBase.load_core()
    srcs = [*overlay_sources_from_settings(settings, facts=facts), *hud_gui_sources_from_settings(settings, facts=facts)]
    return {s.source_id: s for s in srcs}


def read_frame(sources: dict[str, Any], px: np.ndarray, *, only: Sequence[str] = (), frame_id: int = 1) -> dict[str, Any]:
    """Every source whose channel name contains one of ``only`` (all when empty) over one BGR frame."""
    from rsg.core.observation import Frame
    from rsg.core.stamp import Stamp

    t = time.monotonic()
    frame = Frame(frame_id=frame_id, pixels=px, wall=t)
    st = Stamp(wall=t, frame_id=frame_id)
    out: dict[str, Any] = {}
    ms: dict[str, float] = {}
    for src in sources.values():
        ch = str(getattr(src.channel, "value", src.channel))
        if only and not any(o in ch for o in only):
            continue
        t0 = time.perf_counter()
        try:
            r = src.read_frame(frame, st)
            if asyncio.iscoroutine(r):
                r = asyncio.run(r)
            out[ch] = {"status": jsonable(getattr(r, "status", None)), "confidence": getattr(r, "confidence", None), "value": jsonable(getattr(r, "value", None)), "detail": jsonable(getattr(r, "detail", None))}
        except Exception as exc:  # noqa: BLE001
            out[ch] = {"error": f"{type(exc).__name__}: {exc}"}
        ms[ch] = round((time.perf_counter() - t0) * 1000, 1)
    out["ms"] = ms
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsg.live.perc", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("frames", nargs="+")
    ap.add_argument("--only", default="", help="comma list of channel substrings, e.g. f3,hud,screen")
    ap.add_argument("--resize", choices=["auto", "off"], default="auto")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    import cv2

    from .profile import live_settings

    settings = live_settings(a.config)
    size = (int(settings.client.window_width), int(settings.client.window_height))
    t0 = time.perf_counter()
    sources = build_sources(settings)
    build_ms = round((time.perf_counter() - t0) * 1000)
    only = [o.strip() for o in a.only.split(",") if o.strip()]
    res = []
    for i, path in enumerate(a.frames, 1):
        px = cv2.imread(path)
        if px is None:
            res.append({"path": path, "error": "unreadable"})
            continue
        px, note = fit(px, size, a.resize)
        row = {"path": path, **({"note": note} if note else {}), **read_frame(sources, px, only=only, frame_id=i)}
        res.append(row)
    print(json.dumps({"build_ms": build_ms, "profile_size_px": list(size), "frames": res}, indent=1, default=str))
    return 0


__all__ = ["fit", "jsonable", "main", "read_frame"]

if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
