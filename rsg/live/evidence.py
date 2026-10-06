"""Evidence for live segment attempts: one folder per attempt, ``results.json``, the operator log.

Layout under the evidence root (``--out``; default ``<paths.live_dir>/attempts``, rsg.live.paths)::

    <root>/results.json                        machine-readable: every attempt of every segment
    <root>/<segment>/<attempt_id>/
        spec.json          the SegmentSpec
        setup.json         the arena's setup record (privileged; never seen by the agent)
        oracle.jsonl       ground-truth samples (privileged) taken by the director
        events.jsonl       the agent's EventBus (everything the stack published)
        decisions.jsonl    one line per decision cycle: options offered, the arbiter's pick, the outcome
        frames/*.png       frames the PixelBody captured (periodic, per skill outcome, final)
        video.mp4          4 fps H.264 recording of the attempt with an IGT / decision / step caption (rsg.live.video;
                           live.video ON by default, RSG_LIVE_VIDEO=0 or --no-video turns it off); video.json its record.
                           frames/ is pruned after 3 days (the video, logs and summaries stay)
        run.log            Python logging of the attempt
        audit.json         the pixel-only audit
        summary.json       the attempt result (also appended to results.json)
"""

from __future__ import annotations

import fcntl
import json
import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger(__name__)


def jsonable(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if hasattr(v, "model_dump"):
        try:
            return v.model_dump(mode="json")
        except Exception:  # noqa: BLE001
            return str(v)
    if isinstance(v, dict):
        return {str(k): jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set, frozenset)):
        return [jsonable(x) for x in v]
    if hasattr(v, "value") and isinstance(getattr(v, "value"), (str, int)):
        return v.value
    if isinstance(v, Path):
        return str(v)
    return str(v)


@dataclass
class AttemptEvidence:
    root: Path
    segment: str
    attempt_id: str
    dir: Path = field(init=False)
    frames_saved: int = 0
    max_frames: int = 400
    _handler: logging.Handler | None = None

    def __post_init__(self) -> None:
        self.dir = self.root / self.segment / self.attempt_id
        (self.dir / "frames").mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.dir / name

    def write_json(self, name: str, obj: Any) -> Path:
        p = self.path(name)
        p.write_text(json.dumps(jsonable(obj), indent=1, default=str), encoding="utf-8")
        return p

    def append_jsonl(self, name: str, obj: Any) -> None:
        with open(self.path(name), "a", encoding="utf-8") as f:
            f.write(json.dumps(jsonable(obj), default=str) + "\n")

    def save_frame(self, frame: Any, name: str, *, scale: float = 0.5) -> str | None:
        """Save a captured frame (BGR pixels) as PNG, downscaled; None when not saved."""
        if frame is None or self.frames_saved >= self.max_frames:
            return None
        try:
            import cv2

            px = frame.pixels
            if scale != 1.0:
                px = cv2.resize(px, (int(px.shape[1] * scale), int(px.shape[0] * scale)), interpolation=cv2.INTER_AREA)
            p = self.path("frames") / f"{self.frames_saved:04d}_{name}.png"
            cv2.imwrite(str(p), px)
            self.frames_saved += 1
            return str(p)
        except Exception as exc:  # noqa: BLE001 - evidence must never break the attempt
            log.warning("frame not saved: %r", exc)
            return None

    def start_logging(self, level: int = logging.INFO) -> None:
        h = logging.FileHandler(self.path("run.log"), encoding="utf-8")
        h.setLevel(level)
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        logging.getLogger().addHandler(h)
        if logging.getLogger().level > level or logging.getLogger().level == logging.NOTSET:
            logging.getLogger().setLevel(level)
        self._handler = h

    def stop_logging(self) -> None:
        if self._handler is not None:
            logging.getLogger().removeHandler(self._handler)
            self._handler.close()
            self._handler = None


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    lock = path.with_suffix(path.suffix + ".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "w") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def load_results(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {"schema": "rsg-live/segment-results@1", "segments": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        bad = path.with_suffix(f".corrupt-{int(time.time())}.json")
        path.rename(bad)
        log.error("results file was unreadable; moved to %s", bad)
        return {"schema": "rsg-live/segment-results@1", "segments": {}}


def record_attempt(path: Path, segment: str, attempt: dict[str, Any], *, title: str = "") -> dict[str, Any]:
    """Append one attempt to ``results.json`` (atomic replace under a file lock); returns the
    segment's entry with its pass statistics."""
    with _locked(path):
        data = load_results(path)
        seg = data.setdefault("segments", {}).setdefault(segment, {"title": title, "attempts": []})
        if title:
            seg["title"] = title
        seg["attempts"].append(jsonable(attempt))
        by_arbiter: dict[str, dict[str, int]] = {}
        for a in seg["attempts"]:
            k = a.get("arbiter", "?")
            row = by_arbiter.setdefault(k, {"attempts": 0, "passed": 0})
            row["attempts"] += 1
            row["passed"] += 1 if a.get("outcome") == "passed" else 0
        seg["summary"] = {"attempts": len(seg["attempts"]), "passed": sum(r["passed"] for r in by_arbiter.values()), "by_arbiter": by_arbiter, "last_outcome": attempt.get("outcome")}
        data["updated"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1, default=str), encoding="utf-8")
        tmp.replace(path)
        return seg


def operator_log(path: Path | None, who: str, action: str, result: str = "") -> None:
    """Append one line to the operator log (``- <ts> [who] action -> result``)."""
    if path is None:
        return
    line = f"- {time.strftime('%Y-%m-%d %H:%M:%S')} [{who}] {action}"
    if result:
        line += f" -> {result}"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line.replace("\n", " ") + "\n")
    except OSError as exc:
        log.warning("operator log not written: %r", exc)


__all__ = ["AttemptEvidence", "jsonable", "load_results", "operator_log", "record_attempt"]
