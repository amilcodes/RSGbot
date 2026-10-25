"""Attempt video: what the operator watches after a live attempt (evidence, never agent behaviour).

* :class:`VideoRecorder` samples the body's latest captured frame (``frame.pixels``, BGR) at
  about 4 fps in a background thread, letterboxes it to 960x540, stamps a caption strip
  (IGT, decision number, current step) and writes JPEGs into ``<attempt>/video_frames/cNNNN``.
  Every ``chunk_frames`` frames a second thread encodes the chunk to H.264 (ffmpeg, niced) and
  deletes its JPEGs, so raw frames never pile up. At the end the chunks are joined into
  ``<attempt>/video.mp4`` (stream copy) and ``video.json`` records what happened.
  It never blocks the agent: frames are skipped when the machine is loaded or the sampler is
  late, recording stops cleanly on any error, and the disk rules below always win.
* Disk rules (the Mac's disk is nearly full): no recording below ``min_free_bytes`` free
  (5 GB, checked at start, every minute and at every chunk); at most ``max_bytes`` (600 MB) written per
  attempt: the sampling rate is lowered to fit the attempt's expected length once the first
  chunk measured the real bytes per frame, and recording stops at the cap. The output video
  always plays at ``fps`` (a lowered sampling rate plays as a faster timelapse; the caption's
  IGT stays truthful).
* :func:`timelapse_from_frames` makes ``video.mp4`` from an attempt's saved ``frames/*.png``
  (older attempts), captioned from ``oracle.jsonl`` / ``decisions.jsonl``.
* :func:`prune_frames` is the retention rule: attempts older than ``days`` (3) lose the PNGs in
  ``frames/`` (and leftover JPEGs in ``video_frames/``) once a ``video.mp4`` exists (made from the
  PNGs first when missing); every other file, the logs, summaries and the video stay.

CLI::

    python -m rsg.live.video timelapse <attempt_dir>... [--fps 6] [--force]
    python -m rsg.live.video prune [<root>...] [--days 3] [--dry-run] [--no-make-video]

``RSG_LIVE_VIDEO=0`` (or ``--no-video`` on the live CLIs) turns recording off.
"""

from __future__ import annotations

import json
import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

log = logging.getLogger(__name__)

DEFAULT_FFMPEG = "/opt/homebrew/bin/ffmpeg"
GB = 1024**3
MB = 1000**2
VIDEO_NAME = "video.mp4"
RAW_DIR = "video_frames"


def ffmpeg_path() -> str | None:
    """``RSG_FFMPEG``, else Homebrew's ffmpeg, else ``ffmpeg`` on PATH; None when absent."""
    cand = os.environ.get("RSG_FFMPEG") or DEFAULT_FFMPEG
    if Path(cand).is_file() and os.access(cand, os.X_OK):
        return cand
    return shutil.which("ffmpeg")


def video_enabled(flag: bool | None = None) -> bool:
    """``live.video``: ON by default (evidence, not agent behaviour). An explicit flag wins,
    else ``RSG_LIVE_VIDEO`` (0/false/off/no turns it off)."""
    if flag is not None:
        return bool(flag)
    return os.environ.get("RSG_LIVE_VIDEO", "1").strip().lower() not in ("0", "false", "off", "no")


def free_bytes(path: Path) -> int:
    p = Path(path)
    while not p.exists() and p != p.parent:
        p = p.parent
    return shutil.disk_usage(p).free


def dir_bytes(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


# -- frames ------------------------------------------------------------------------------------------------
def fit_frame(px: Any, width: int, height: int) -> Any:
    """Letterbox ``px`` (HxWx3 BGR, or HxW grey / HxWx4) into ``width`` x ``height``."""
    import cv2
    import numpy as np

    if px.ndim == 2:
        px = cv2.cvtColor(px, cv2.COLOR_GRAY2BGR)
    elif px.shape[2] == 4:
        px = cv2.cvtColor(px, cv2.COLOR_BGRA2BGR)
    h, w = px.shape[:2]
    if (w, h) == (width, height):
        return px.copy()
    s = min(width / w, height / h)
    nw, nh = max(1, int(round(w * s))), max(1, int(round(h * s)))
    small = cv2.resize(px, (nw, nh), interpolation=cv2.INTER_AREA if s < 1 else cv2.INTER_LINEAR)
    if (nw, nh) == (width, height):
        return small
    out = np.zeros((height, width, 3), dtype=np.uint8)
    x0, y0 = (width - nw) // 2, (height - nh) // 2
    out[y0 : y0 + nh, x0 : x0 + nw] = small
    return out


def draw_caption(img: Any, text: str, *, strip_px: int = 22) -> Any:
    """A black strip along the bottom with ``text`` in white (in place; returns ``img``)."""
    import cv2

    if not text:
        return img
    h, w = img.shape[:2]
    img[h - strip_px : h, :] = 0
    cv2.putText(img, text[:150], (6, h - 7), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (255, 255, 255), 1, cv2.LINE_AA)
    return img


def _ffmpeg_x264(ffmpeg: str, crf: int, fps: float) -> list[str]:
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p", "-r", f"{fps:g}", "-movflags", "+faststart"]


def _niced(cmd: list[str]) -> list[str]:
    """Run ffmpeg at a lower priority than the agent (``nice -n 10`` when available)."""
    nice = "/usr/bin/nice" if Path("/usr/bin/nice").exists() else shutil.which("nice")
    return [nice, "-n", "10", *cmd] if nice else cmd


def encode_jpeg_dir(src: Path, out: Path, *, fps: float, crf: int = 26, ffmpeg: str | None = None, timeout_s: float = 600.0) -> tuple[bool, str]:
    """``src/%06d.jpg`` -> H.264 ``out``; (ok, detail)."""
    ff = ffmpeg or ffmpeg_path()
    if ff is None:
        return False, "ffmpeg not found"
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-framerate", f"{fps:g}", "-i", str(src / "%06d.jpg"), *_ffmpeg_x264(ff, crf, fps), str(tmp)]
    try:
        r = subprocess.run(_niced(cmd), capture_output=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        tmp.unlink(missing_ok=True)
        return False, f"ffmpeg failed: {exc!r}"[:300]
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False, f"ffmpeg exit {r.returncode}: {r.stderr.decode(errors='replace')[-300:]}"
    tmp.replace(out)
    return True, ""


def concat_videos(parts: Sequence[Path], out: Path, *, ffmpeg: str | None = None, timeout_s: float = 300.0) -> tuple[bool, str]:
    """Join same-codec MP4 chunks without re-encoding; (ok, detail)."""
    if not parts:
        return False, "no chunks"
    if len(parts) == 1:
        shutil.move(str(parts[0]), str(out))
        return True, ""
    ff = ffmpeg or ffmpeg_path()
    if ff is None:
        return False, "ffmpeg not found"
    lst = out.with_name("video_concat.txt")
    lst.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    tmp = out.with_name(out.stem + ".part" + out.suffix)
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(tmp)]
    try:
        r = subprocess.run(_niced(cmd), capture_output=True, timeout=timeout_s)
        ok = r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0
        detail = "" if ok else f"ffmpeg concat exit {r.returncode}: {r.stderr.decode(errors='replace')[-300:]}"
    except (OSError, subprocess.TimeoutExpired) as exc:
        ok, detail = False, f"ffmpeg concat failed: {exc!r}"[:300]
    lst.unlink(missing_ok=True)
    if not ok:
        tmp.unlink(missing_ok=True)
        return False, detail
    tmp.replace(out)
    for p in parts:
        p.unlink(missing_ok=True)
    return True, ""


# -- live recording ----------------------------------------------------------------------------------------
@dataclass
class VideoConfig:
    fps: float = 4.0
    width: int = 960
    height: int = 540
    jpeg_quality: int = 80
    crf: int = 26
    chunk_frames: int = 240  # ~60 s of 4 fps: raw JPEGs on disk stay under ~25 MB
    # per attempt: encoded chunks + JPEGs not yet encoded. 600 MB: a lockstep attempt runs many wall hours (live 2026-10-25
    # EC2 i2: 150 MB was spent after ~7 h of a 9.5 h attempt and the last 2.6 h went unrecorded); RSG_LIVE_VIDEO_MAX_MB sets it
    max_bytes: int = field(default_factory=lambda: int(float(os.environ.get("RSG_LIVE_VIDEO_MAX_MB", "600")) * MB))
    min_free_bytes: int = 5 * GB  # no recording below this much free disk
    disk_check_s: float = 60.0  # free disk re-checked this often (wall), whatever the sampling rate
    min_fps: float = 0.25
    load_skip_ratio: float = 3.0  # 1-min load average per CPU above this: sample at most 1 fps (the live game alone keeps it ~1.5)
    expected_s: float | None = None  # the attempt's wall budget: the sampling rate is fitted to it
    ffmpeg: str | None = None
    encode_timeout_s: float = 600.0


@dataclass
class _Stats:
    written: int = 0
    duplicates: int = 0
    skipped_late: int = 0
    skipped_load: int = 0
    no_frame: int = 0
    errors: int = 0
    chunks_encoded: int = 0
    chunk_failures: list[str] = field(default_factory=list)
    video_bytes: int = 0  # encoded chunks
    raw_bytes: int = 0  # JPEGs not yet encoded (deleted after each chunk encode)
    frames_encoded: int = 0
    stopped: str | None = None
    fps_changes: list[tuple[float, float]] = field(default_factory=list)


class VideoRecorder:
    """Background recorder of one attempt (see the module docstring)."""

    def __init__(self, out_dir: Path, frame_source: Callable[[], Any], caption: Callable[[], str] | None = None, cfg: VideoConfig | None = None) -> None:
        self.out_dir = Path(out_dir)
        self.frame_source = frame_source
        self.caption = caption
        self.cfg = cfg or VideoConfig()
        self.raw = self.out_dir / RAW_DIR
        self.stats = _Stats()
        self.interval = 1.0 / max(self.cfg.fps, 1e-3)
        self.started_at: float | None = None
        self.skipped: str | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._q: "queue.Queue[tuple[int, Path, int, int] | None]" = queue.Queue()
        self._sampler: threading.Thread | None = None
        self._encoder: threading.Thread | None = None
        self._chunk = 0
        self._chunk_n = 0
        self._chunk_dir: Path | None = None
        self._chunk_bytes = 0
        self._parts: dict[int, Path] = {}
        self._last_id: int | None = None
        self._last_caption: str | None = None
        self._last_path: Path | None = None
        self._ffmpeg = self.cfg.ffmpeg or ffmpeg_path()
        self._result: dict[str, Any] | None = None

    # -- lifecycle --
    def start(self) -> bool:
        """Start recording; False (with ``self.skipped`` set) when ffmpeg or disk space is missing."""
        if self._ffmpeg is None:
            self.skipped = "ffmpeg not found"
        else:
            try:
                free = free_bytes(self.out_dir)
            except OSError as exc:
                free, self.skipped = 0, f"free space unreadable: {exc!r}"
            if self.skipped is None and free < self.cfg.min_free_bytes:
                self.skipped = f"only {free / GB:.1f} GB free (< {self.cfg.min_free_bytes / GB:.0f} GB): not recording"
        if self.skipped is not None:
            log.warning("attempt video skipped: %s", self.skipped)
            return False
        self.raw.mkdir(parents=True, exist_ok=True)
        self.started_at = time.monotonic()
        self._new_chunk()
        self._sampler = threading.Thread(target=self._sample_loop, name="rsg.video.sampler", daemon=True)
        self._encoder = threading.Thread(target=self._encode_loop, name="rsg.video.encoder", daemon=True)
        self._encoder.start()
        self._sampler.start()
        return True

    def stop(self, timeout_s: float = 180.0) -> dict[str, Any]:
        """Stop sampling, encode what is left, join the chunks into ``video.mp4``; the record
        (also written as ``video.json``). Safe to call more than once and without ``start``."""
        if self._result is not None:
            return self._result
        if self.skipped is not None or self._sampler is None:
            self._result = self._record(ok=False, detail=self.skipped or "not started")
            self._write_json(self._result)
            return self._result
        self._stop.set()
        self._sampler.join(timeout=10.0)
        with self._lock:
            if self._chunk_n > 0 and self._chunk_dir is not None:
                self._q.put((self._chunk, self._chunk_dir, self._chunk_n, self._chunk_bytes))
            elif self._chunk_dir is not None:
                shutil.rmtree(self._chunk_dir, ignore_errors=True)
            self._chunk_dir = None
        self._q.put(None)
        assert self._encoder is not None
        self._encoder.join(timeout=timeout_s)
        if self._encoder.is_alive():
            self._result = self._record(ok=False, detail=f"encoder still running after {timeout_s:.0f}s; JPEGs kept in {RAW_DIR}/")
            self._write_json(self._result)
            return self._result
        parts = [self._parts[k] for k in sorted(self._parts)]
        out = self.out_dir / VIDEO_NAME
        if not parts:
            ok, detail = False, "no frames recorded" if self.stats.written == 0 else "; ".join(self.stats.chunk_failures)[:400]
        else:
            ok, detail = concat_videos(parts, out, ffmpeg=self._ffmpeg)
        if ok and not self.stats.chunk_failures:
            shutil.rmtree(self.raw, ignore_errors=True)  # JPEGs only after a successful encode
        elif self.raw.exists() and not any(self.raw.iterdir()):
            self.raw.rmdir()
        self._result = self._record(ok=ok, detail=detail, path=out if ok else None)
        self._write_json(self._result)
        return self._result

    # -- sampling --
    def _new_chunk(self) -> None:
        self._chunk_dir = self.raw / f"c{self._chunk:04d}"
        self._chunk_dir.mkdir(parents=True, exist_ok=True)
        self._chunk_n = 0
        self._chunk_bytes = 0
        self._last_path = None

    def bytes_used(self) -> int:
        return self.stats.video_bytes + self.stats.raw_bytes

    def _sample_loop(self) -> None:
        import cv2

        due = time.monotonic()
        cpus = os.cpu_count() or 1
        last_write = 0.0
        last_disk = due  # start() checked the disk just now
        while not self._stop.is_set():
            wait = due - time.monotonic()
            if wait > 0 and self._stop.wait(wait):
                break
            now = time.monotonic()
            if now - due > self.interval:  # late (GC, a loaded machine): drop the missed ticks
                self.stats.skipped_late += int((now - due) / self.interval)
                due = now
            due += self.interval
            try:
                if self.cfg.load_skip_ratio > 0 and now - last_write < 1.0 and os.getloadavg()[0] / cpus > self.cfg.load_skip_ratio:
                    self.stats.skipped_load += 1
                    continue
                if self.bytes_used() >= self.cfg.max_bytes * 0.97:
                    self.stats.stopped = f"size cap {self.cfg.max_bytes / MB:.0f} MB reached"
                    break
                if now - last_disk >= self.cfg.disk_check_s:
                    # on a clock, not per chunk: at a fitted 0.25 fps a 240-frame chunk takes 16 minutes
                    last_disk = now
                    try:
                        free = free_bytes(self.out_dir)
                    except OSError:
                        free = 0
                    if free < self.cfg.min_free_bytes:
                        self.stats.stopped = f"free disk fell to {free / GB:.1f} GB"
                        with self._lock:
                            if self._chunk_dir is not None and self._chunk_n > 0:
                                self._q.put((self._chunk, self._chunk_dir, self._chunk_n, self._chunk_bytes))
                                self._chunk += 1
                            elif self._chunk_dir is not None:
                                shutil.rmtree(self._chunk_dir, ignore_errors=True)
                            self._chunk_dir = None
                        break
                frame = self.frame_source()
                px = getattr(frame, "pixels", None) if frame is not None else None
                if px is None:
                    self.stats.no_frame += 1
                    continue
                text = self.caption() if self.caption is not None else ""
                with self._lock:
                    if self._chunk_dir is None:
                        break
                    dst = self._chunk_dir / f"{self._chunk_n:06d}.jpg"
                    if id(frame) == self._last_id and text == self._last_caption and self._last_path is not None:
                        try:
                            os.link(self._last_path, dst)  # the same frame again: no new bytes
                            self.stats.duplicates += 1
                            wrote = 0
                        except OSError:
                            wrote = -1
                    else:
                        wrote = -1
                    if wrote < 0:
                        img = draw_caption(fit_frame(px, self.cfg.width, self.cfg.height), text)
                        ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, int(self.cfg.jpeg_quality)])
                        if not ok:
                            self.stats.errors += 1
                            continue
                        dst.write_bytes(buf.tobytes())
                        wrote = len(buf)
                    self._last_id, self._last_caption, self._last_path = id(frame), text, dst
                    self._chunk_n += 1
                    self._chunk_bytes += wrote
                    self.stats.raw_bytes += wrote
                    self.stats.written += 1
                    last_write = now
                    if self._chunk_n >= self.cfg.chunk_frames:
                        self._q.put((self._chunk, self._chunk_dir, self._chunk_n, self._chunk_bytes))
                        self._chunk += 1
                        try:
                            free = free_bytes(self.out_dir)
                        except OSError:
                            free = 0
                        last_disk = now
                        if free < self.cfg.min_free_bytes:
                            self.stats.stopped = f"free disk fell to {free / GB:.1f} GB"
                            self._chunk_dir = None
                            break
                        self._new_chunk()
            except Exception as exc:  # noqa: BLE001 - the video must never break the attempt
                self.stats.errors += 1
                if self.stats.errors >= 20:
                    self.stats.stopped = f"too many errors: {exc!r}"[:200]
                    break

    # -- encoding --
    def _encode_loop(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                return
            idx, d, n, raw = item  # raw: the bytes the sampler wrote (hard-linked duplicates count 0, as in raw_bytes)
            out = self.out_dir / f"video_part{idx:04d}.mp4"
            ok, detail = encode_jpeg_dir(d, out, fps=self.cfg.fps, crf=self.cfg.crf, ffmpeg=self._ffmpeg, timeout_s=self.cfg.encode_timeout_s)
            if ok:
                shutil.rmtree(d, ignore_errors=True)
                with self._lock:
                    self._parts[idx] = out
                    self.stats.chunks_encoded += 1
                    self.stats.frames_encoded += n
                    self.stats.video_bytes += out.stat().st_size
                    self.stats.raw_bytes = max(0, self.stats.raw_bytes - raw)
                self._adapt()
            else:
                self.stats.chunk_failures.append(f"chunk {idx}: {detail}")
                log.warning("attempt video chunk %d not encoded: %s", idx, detail)

    def _adapt(self) -> None:
        """Fit the sampling rate to the bytes left and the time left (when the attempt's
        expected length is known), else slow down as the cap gets close."""
        st, cfg = self.stats, self.cfg
        if st.frames_encoded <= 0 or self.started_at is None:
            return
        per_frame = max(st.video_bytes / st.frames_encoded, 1.0)
        left = cfg.max_bytes * 0.9 - self.bytes_used()
        fps = cfg.fps
        if cfg.expected_s:
            remaining_s = max(cfg.expected_s - (time.monotonic() - self.started_at), 30.0)
            fps = left / per_frame / remaining_s if left > 0 else cfg.min_fps
        else:
            used = self.bytes_used() / cfg.max_bytes
            fps = cfg.fps if used < 0.5 else cfg.fps / 2 if used < 0.75 else cfg.fps / 4
        fps = min(cfg.fps, max(cfg.min_fps, fps))
        new = 1.0 / fps
        if abs(new - self.interval) / self.interval > 0.05:
            self.interval = new
            st.fps_changes.append((round(time.monotonic() - self.started_at, 1), round(fps, 3)))

    # -- record --
    def _record(self, *, ok: bool, detail: str, path: Path | None = None) -> dict[str, Any]:
        st = self.stats
        return {
            "ok": ok,
            "detail": detail,
            "path": str(path) if path else None,
            "bytes": path.stat().st_size if path and path.exists() else 0,
            "fps_out": self.cfg.fps,
            "frames": st.written,
            "duplicates": st.duplicates,
            "skipped_late": st.skipped_late,
            "skipped_load": st.skipped_load,
            "no_frame": st.no_frame,
            "errors": st.errors,
            "chunks": st.chunks_encoded,
            "chunk_failures": st.chunk_failures,
            "stopped_early": st.stopped,
            "fps_changes": st.fps_changes,
            "skipped": self.skipped,
            "source": "live",
        }

    def _write_json(self, rec: dict[str, Any]) -> None:
        try:
            (self.out_dir / "video.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
        except OSError:
            pass


# -- timelapse from saved PNGs -----------------------------------------------------------------------------
def _jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            pass
    return rows


def _captioner(attempt: Path, frames: list[Path]) -> Callable[[Path, int], str]:
    """Caption a saved frame from the attempt's own logs: the frame's mtime is aligned with the
    monotonic clock of ``oracle.jsonl`` / ``decisions.jsonl`` at the first frame (saved right
    after the first oracle sample)."""
    oracle = [r for r in _jsonl(attempt / "oracle.jsonl") if isinstance(r.get("wall"), (int, float))]
    dec = [r for r in _jsonl(attempt / "decisions.jsonl") if isinstance(r.get("t"), (int, float))]
    mono0 = oracle[0]["wall"] if oracle else (dec[0]["t"] if dec else None)
    try:
        m0 = frames[0].stat().st_mtime
    except (OSError, IndexError):
        m0 = None
    name = f"{attempt.parent.name} {attempt.name}"

    def cap(p: Path, i: int) -> str:
        tag = p.stem.split("_", 1)[1] if "_" in p.stem else p.stem
        parts = [name]
        if m0 is not None:
            try:
                dt = p.stat().st_mtime - m0
            except OSError:
                dt = 0.0
            parts.append(f"+{int(dt // 60)}:{int(dt % 60):02d} wall")
            if mono0 is not None:
                t = mono0 + dt
                igt = None
                for r in oracle:
                    if r["wall"] > t + 0.5:
                        break
                    if r.get("igt_used_s") is not None:
                        igt = r["igt_used_s"]
                n_dec = sum(1 for r in dec if r.get("kind") == "arbiter_decided" and r["t"] <= t)
                step = next((r.get("skill") for r in reversed(dec) if r.get("kind") == "skill_started" and r["t"] <= t), None)
                if igt is not None:
                    parts.append(f"IGT {igt:.0f}s")
                parts.append(f"dec {n_dec}")
                if step:
                    parts.append(str(step))
        parts.append(tag)
        return "  |  ".join(parts)

    return cap


def timelapse_from_frames(attempt: Path, *, fps: float = 6.0, width: int = 960, height: int = 540, crf: int = 26, force: bool = False, ffmpeg: str | None = None, min_free_bytes: int = 5 * GB) -> dict[str, Any]:
    """``<attempt>/video.mp4`` from ``<attempt>/frames/*.png`` (raw BGR piped to ffmpeg)."""
    import cv2

    attempt = Path(attempt)
    out = attempt / VIDEO_NAME
    frames = sorted((attempt / "frames").glob("*.png"))
    if out.exists() and not force:
        return {"attempt": str(attempt), "ok": True, "path": str(out), "bytes": out.stat().st_size, "detail": "exists"}
    if not frames:
        return {"attempt": str(attempt), "ok": False, "detail": "no frames"}
    ff = ffmpeg or ffmpeg_path()
    if ff is None:
        return {"attempt": str(attempt), "ok": False, "detail": "ffmpeg not found"}
    if free_bytes(attempt) < min_free_bytes:
        return {"attempt": str(attempt), "ok": False, "detail": "under the free-disk floor"}
    cap = _captioner(attempt, frames)
    tmp = attempt / "video.part.mp4"
    cmd = [ff, "-hide_banner", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{width}x{height}", "-framerate", f"{fps:g}", "-i", "-", *_ffmpeg_x264(ff, crf, fps), str(tmp)]
    n = 0
    try:
        proc = subprocess.Popen(_niced(cmd), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        assert proc.stdin is not None
        for i, p in enumerate(frames):
            px = cv2.imread(str(p), cv2.IMREAD_COLOR)
            if px is None:
                continue
            img = draw_caption(fit_frame(px, width, height), cap(p, i))
            proc.stdin.write(img.tobytes())
            n += 1
        proc.stdin.close()
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        rc = proc.wait(timeout=300)
    except (OSError, subprocess.TimeoutExpired, BrokenPipeError) as exc:
        tmp.unlink(missing_ok=True)
        return {"attempt": str(attempt), "ok": False, "detail": f"ffmpeg failed: {exc!r}"[:300]}
    if rc != 0 or not tmp.exists() or n == 0:
        tmp.unlink(missing_ok=True)
        return {"attempt": str(attempt), "ok": False, "detail": f"ffmpeg exit {rc}: {err[-300:]}"}
    tmp.replace(out)
    rec = {"attempt": str(attempt), "ok": True, "path": str(out), "bytes": out.stat().st_size, "frames": n, "fps_out": fps, "source": "timelapse_png", "detail": ""}
    try:
        (attempt / "video.json").write_text(json.dumps(rec, indent=1), encoding="utf-8")
    except OSError:
        pass
    return rec


# -- retention ---------------------------------------------------------------------------------------------
def attempt_dirs(roots: Iterable[Path]) -> list[Path]:
    """Attempt folders (a ``frames/`` or ``video_frames/`` folder beside ``spec.json`` or ``summary.json``)."""
    found: set[Path] = set()
    for root in roots:
        root = Path(root)
        if not root.exists():
            continue
        for name in ("frames", RAW_DIR):
            for d in root.rglob(name):
                a = d.parent
                if d.is_dir() and ((a / "spec.json").exists() or (a / "summary.json").exists()):
                    found.add(a)
    return sorted(found)


def _age_s(attempt: Path, now: float) -> float:
    """A finished attempt's age is its ``summary.json``'s. One without a summary may still be recording:
    its age is the newest of the folder and its frame folders (a chunk folder appears every minute), so
    it is never old while it records, even at ``--days 0``."""
    summary = attempt / "summary.json"
    refs = [summary] if summary.exists() else [attempt, attempt / "frames", attempt / RAW_DIR]
    try:
        latest = max(r.stat().st_mtime for r in refs if r.exists())
    except (OSError, ValueError):
        return 0.0
    return now - latest


def _delete_images(folder: Path, patterns: Sequence[str]) -> None:
    """Delete only the image files matching ``patterns`` under ``folder`` (recursively), then any
    folder left empty; anything else (a json sidecar, a label file) stays with its folder."""
    if not folder.is_dir():
        return
    for pat in patterns:
        for f in folder.rglob(pat):
            if f.is_file() and not f.is_symlink():
                f.unlink(missing_ok=True)
    for d in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True) + [folder]:
        try:
            d.rmdir()  # only when empty
        except OSError:
            pass


def prune_frames(roots: Iterable[Path], *, days: float = 3.0, dry_run: bool = False, make_video: bool = True, now: float | None = None) -> dict[str, Any]:
    """Delete ``frames/`` (PNG) and leftover ``video_frames/`` of attempts older than ``days``,
    keeping ``video.mp4``, logs and summaries. An attempt with no ``video.mp4`` gets one from
    its PNGs first (``make_video``); when that is impossible its frames are KEPT (reported)."""
    now = time.time() if now is None else now
    rep: dict[str, Any] = {"days": days, "dry_run": dry_run, "pruned": [], "kept": [], "videos_made": [], "freed_bytes": 0}
    for a in attempt_dirs(roots):
        if _age_s(a, now) < days * 86400:
            continue
        frames, raw = a / "frames", a / RAW_DIR
        size = sum(f.stat().st_size for f in frames.glob("*.png")) if frames.exists() else 0
        size += sum(f.stat().st_size for f in raw.rglob("*.jpg")) if raw.exists() else 0
        has_pngs = frames.exists() and any(frames.glob("*.png"))
        if not (a / VIDEO_NAME).exists() and has_pngs:
            if dry_run:
                rep["videos_made"].append({"attempt": str(a), "dry_run": True})
            elif not make_video:
                rep["kept"].append({"attempt": str(a), "why": "no video.mp4"})
                continue
            else:
                r = timelapse_from_frames(a)
                if not r.get("ok"):
                    rep["kept"].append({"attempt": str(a), "why": f"timelapse failed: {r.get('detail')}"})
                    continue
                rep["videos_made"].append(r)
        rep["pruned"].append({"attempt": str(a), "bytes": size})
        rep["freed_bytes"] += size
        if not dry_run:
            _delete_images(frames, ("*.png",))  # PNG frames only; other files in frames/ stay
            _delete_images(raw, ("*.jpg",))
            for stale in a.glob("video*.part.mp4"):
                stale.unlink(missing_ok=True)
    return rep


def prune_in_background(roots: Iterable[Path], *, days: float = 3.0) -> threading.Thread | None:
    """The automatic retention rule (the director runs it after every attempt): a low-priority
    daemon thread; never raises."""
    roots = [Path(r) for r in roots]

    def run() -> None:
        try:
            rep = prune_frames(roots, days=days)
            if rep["pruned"] or rep["kept"]:
                log.info("frame retention: pruned %d attempt(s), freed %.1f MB, kept %d", len(rep["pruned"]), rep["freed_bytes"] / MB, len(rep["kept"]))
        except Exception:  # noqa: BLE001
            log.exception("frame retention failed")

    try:
        t = threading.Thread(target=run, name="rsg.video.prune", daemon=True)
        t.start()
        return t
    except RuntimeError:
        return None


# -- CLI ---------------------------------------------------------------------------------------------------
def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m rsg.live.video", description="attempt videos and frame retention")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("timelapse", help="video.mp4 from an attempt's frames/*.png")
    t.add_argument("attempts", nargs="+")
    t.add_argument("--fps", type=float, default=6.0)
    t.add_argument("--force", action="store_true")
    p = sub.add_parser("prune", help="delete raw frame folders of old attempts (video.mp4, logs, summaries kept)")
    p.add_argument("roots", nargs="*", help="default: <runs_dir>")
    p.add_argument("--days", type=float, default=3.0)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-make-video", action="store_true", help="keep the frames of attempts with no video.mp4 instead of making one")
    a = ap.parse_args(argv)
    if a.cmd == "timelapse":
        out = [timelapse_from_frames(Path(x), fps=a.fps, force=a.force) for x in a.attempts]
        print(json.dumps(out, indent=1))
        return 0 if all(r.get("ok") for r in out) else 1
    roots = [Path(r) for r in a.roots]
    if not roots:
        from rsg.core.config import Settings

        roots = [Settings.load().paths.runs_dir]
    before = free_bytes(roots[0])
    rep = prune_frames(roots, days=a.days, dry_run=a.dry_run, make_video=not a.no_make_video)
    rep["free_before_gb"] = round(before / GB, 2)
    rep["free_after_gb"] = round(free_bytes(roots[0]) / GB, 2)
    rep["freed_mb"] = round(rep["freed_bytes"] / MB, 1)
    print(json.dumps(rep, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["VideoConfig", "VideoRecorder", "attempt_dirs", "ffmpeg_path", "prune_frames", "prune_in_background", "timelapse_from_frames", "video_enabled"]
