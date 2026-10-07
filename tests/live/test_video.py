"""Attempt video (rsg.live.video) with fake frames: live recording, timelapse, retention, the director hook."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from rsg.live import video as V

needs_ffmpeg = pytest.mark.skipif(V.ffmpeg_path() is None, reason="ffmpeg not installed")


class FakeFrames:
    """A body's ``last_frame``: a new frame object every ``every`` reads (repeats in between)."""

    def __init__(self, every: int = 1, size: tuple[int, int] = (1280, 720)) -> None:
        self.n = 0
        self.every = every
        self.size = size
        self.cur: Any = None

    def __call__(self) -> Any:
        if self.cur is None or self.n % self.every == 0:
            w, h = self.size
            px = np.zeros((h, w, 3), dtype=np.uint8)
            px[:, :, 1] = (self.n * 7) % 255
            px[h // 4 : h // 2, (self.n * 13) % w : (self.n * 13) % w + 40] = 255
            self.cur = SimpleNamespace(pixels=px)
        self.n += 1
        return self.cur


def _cfg(**kw: Any) -> V.VideoConfig:
    base: dict[str, Any] = dict(fps=40.0, chunk_frames=12, min_free_bytes=0, load_skip_ratio=0.0)
    base.update(kw)
    return V.VideoConfig(**base)


def test_video_flag_defaults_on_and_has_an_off_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("RSG_LIVE_VIDEO", raising=False)
    assert V.video_enabled() is True
    monkeypatch.setenv("RSG_LIVE_VIDEO", "0")
    assert V.video_enabled() is False
    assert V.video_enabled(True) is True  # an explicit option wins
    monkeypatch.setenv("RSG_LIVE_VIDEO", "off")
    assert V.video_enabled() is False


def test_fit_frame_letterboxes_and_caption_draws() -> None:
    out = V.fit_frame(np.full((100, 100, 3), 200, np.uint8), 960, 540)
    assert out.shape == (540, 960, 3)
    assert out[:, :100].max() == 0 and out[270, 480].max() == 200  # pillar bars, picture centred
    V.draw_caption(out, "IGT 12.0s | decision 3 | overworld.gather")
    assert out[-22:].max() == 255 and out[-22:, :, :].mean() < 60  # white text on a black strip


@needs_ffmpeg
def test_recorder_writes_an_mp4_and_deletes_the_jpegs(tmp_path: Path) -> None:
    frames = FakeFrames(every=2)
    n = {"i": 0}

    def caption() -> str:
        n["i"] += 1
        return f"IGT {n['i'] // 4}.0s | decision 1 | step"

    rec = V.VideoRecorder(tmp_path, frames, caption, _cfg())
    assert rec.start()
    time.sleep(1.5)
    out = rec.stop()
    assert out["ok"], out
    assert (tmp_path / "video.mp4").stat().st_size > 1000
    assert not (tmp_path / "video_frames").exists()  # JPEGs gone after a successful encode
    assert not list(tmp_path.glob("video_part*.mp4"))
    assert out["frames"] >= 20 and out["chunks"] >= 2
    assert out["duplicates"] >= 1  # a repeated frame with the same caption is a hard link, not new bytes
    assert json.loads((tmp_path / "video.json").read_text())["ok"] is True
    assert rec.stop() is out  # idempotent


def test_recorder_skips_below_the_free_disk_floor(tmp_path: Path) -> None:
    rec = V.VideoRecorder(tmp_path, FakeFrames(), None, _cfg(min_free_bytes=10**18))
    assert rec.start() is False
    assert "free" in (rec.skipped or "")
    out = rec.stop()
    assert out["ok"] is False and out["skipped"]
    assert not (tmp_path / "video_frames").exists()


def test_recorder_without_ffmpeg_skips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(V, "ffmpeg_path", lambda: None)
    rec = V.VideoRecorder(tmp_path, FakeFrames(), None, _cfg())
    assert rec.start() is False and rec.skipped == "ffmpeg not found"


@needs_ffmpeg
def test_recorder_stops_at_the_size_cap(tmp_path: Path) -> None:
    rec = V.VideoRecorder(tmp_path, FakeFrames(), None, _cfg(max_bytes=60_000, chunk_frames=1000))
    assert rec.start()
    time.sleep(1.0)
    out = rec.stop()
    assert out["stopped_early"] and "size cap" in out["stopped_early"]
    assert V.dir_bytes(tmp_path) < 200_000


@needs_ffmpeg
def test_recorder_survives_no_frames_and_a_raising_source(tmp_path: Path) -> None:
    calls = {"n": 0}

    def source() -> Any:
        calls["n"] += 1
        if calls["n"] % 3 == 0:
            raise RuntimeError("capture hiccup")
        return None

    rec = V.VideoRecorder(tmp_path, source, None, _cfg())
    assert rec.start()
    time.sleep(0.4)
    out = rec.stop()
    assert out["ok"] is False and out["frames"] == 0 and out["no_frame"] > 0 and out["errors"] > 0


def test_sampling_rate_is_fitted_to_the_expected_length(tmp_path: Path) -> None:
    rec = V.VideoRecorder(tmp_path, FakeFrames(), None, V.VideoConfig(fps=4.0, max_bytes=150 * V.MB, expected_s=3600.0))
    rec.started_at = time.monotonic() - 60.0
    rec.stats.frames_encoded = 240
    rec.stats.video_bytes = 240 * 40_000  # 40 KB a frame: 4 fps for an hour would be ~580 MB
    rec._adapt()
    fps = 1.0 / rec.interval
    assert 0.5 < fps < 1.2, fps
    assert rec.stats.fps_changes


def _fake_attempt(root: Path, name: str, *, n: int = 8, age_days: float = 0.0) -> Path:
    import cv2

    a = root / "S1_wood_to_stone" / name
    (a / "frames").mkdir(parents=True)
    t0 = time.time() - age_days * 86400 - 600
    for i in range(n):
        px = np.full((360 if i % 2 else 720, 640 if i % 2 else 1280, 3), 30 * i % 255, np.uint8)  # mixed full / half frames
        p = a / "frames" / f"{i:04d}_{'start_full' if i == 0 else 'periodic'}.png"
        cv2.imwrite(str(p), px)
        os.utime(p, (t0 + 10 * i, t0 + 10 * i))
    mono0 = 5000.0
    (a / "oracle.jsonl").write_text("".join(json.dumps({"wall": mono0 + 5 * k, "igt_used_s": 4.0 * k}) + "\n" for k in range(20)))
    rows = [{"t": mono0 + 12, "kind": "arbiter_decided"}, {"t": mono0 + 12.1, "kind": "skill_started", "skill": "overworld.gather"}, {"t": mono0 + 31, "kind": "arbiter_decided"}]
    (a / "decisions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    for f in ("summary.json", "spec.json"):
        (a / f).write_text("{}")
        os.utime(a / f, (t0 + 100, t0 + 100))
    return a


def test_timelapse_caption_reads_igt_decisions_and_step(tmp_path: Path) -> None:
    a = _fake_attempt(tmp_path, "20261007-010000-commander")
    frames = sorted((a / "frames").glob("*.png"))
    cap = V._captioner(a, frames)
    c0, c4 = cap(frames[0], 0), cap(frames[4], 4)
    assert "IGT 0s" in c0 and "dec 0" in c0 and "start_full" in c0
    assert "+0:40 wall" in c4 and "IGT 32s" in c4 and "dec 2" in c4 and "overworld.gather" in c4


@needs_ffmpeg
def test_timelapse_from_saved_pngs(tmp_path: Path) -> None:
    a = _fake_attempt(tmp_path, "20261007-010000-commander")
    r = V.timelapse_from_frames(a, fps=6)
    assert r["ok"] and r["frames"] == 8, r
    assert (a / "video.mp4").stat().st_size > 1000
    assert V.timelapse_from_frames(a)["detail"] == "exists"


@needs_ffmpeg
def test_prune_deletes_old_frames_and_keeps_video_logs_summaries(tmp_path: Path) -> None:
    old = _fake_attempt(tmp_path, "20261001-010000-commander", age_days=5)
    new = _fake_attempt(tmp_path, "20261007-010000-commander", age_days=0)
    dry = V.prune_frames([tmp_path], days=3, dry_run=True)
    assert [p["attempt"] for p in dry["pruned"]] == [str(old)] and (old / "frames").exists()
    rep = V.prune_frames([tmp_path], days=3)
    assert rep["freed_bytes"] > 0 and len(rep["videos_made"]) == 1
    assert not (old / "frames").exists() and (old / "video.mp4").exists()
    assert (old / "summary.json").exists() and (old / "oracle.jsonl").exists()
    assert (new / "frames").exists() and not (new / "video.mp4").exists()


def test_prune_keeps_frames_when_no_video_can_be_made(tmp_path: Path) -> None:
    old = _fake_attempt(tmp_path, "20261001-010000-commander", age_days=5)
    rep = V.prune_frames([tmp_path], days=3, make_video=False)
    assert rep["kept"] and not rep["pruned"] and (old / "frames").exists()


@needs_ffmpeg
async def test_director_records_the_attempt_video(tmp_path: Path) -> None:
    from tests.live.test_segment_harness import _igt_runs, _run_director, _spec

    import asyncio

    async def script(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            await asyncio.sleep(5.0)
            world.player["inventory"] = [{"slot": 0, "item": "minecraft:oak_log", "count": 1, "damage": 0, "max_damage": 0, "nbt": None}]
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    attempt, director, _ = await _run_director(tmp_path, _spec(), script=script, video=True)
    d = Path(attempt["evidence_dir"])
    v = attempt.get("video") or {}
    assert v.get("ok"), v
    assert (d / "video.mp4").exists() and not (d / "video_frames").exists()
    assert v["frames"] >= 3, (v, attempt["rta_s"], attempt["outcome"])
    assert "attempt video" in (tmp_path / "operator_log.md").read_text()
    assert "decision" in director._video_caption() and "IGT" in director._video_caption()


async def test_director_does_not_record_when_off(tmp_path: Path) -> None:
    from tests.live.test_segment_harness import _run_director, _spec

    attempt, _, _ = await _run_director(tmp_path, _spec(wall_budget_s=2.0))
    assert "video" not in attempt
    assert not (Path(attempt["evidence_dir"]) / "video.mp4").exists()


# --- adversarial review 2026-10-07 ----------------------------------------------------------------------------------


@needs_ffmpeg
def test_prune_deletes_only_pngs_and_keeps_other_files_in_frames(tmp_path: Path) -> None:
    old = _fake_attempt(tmp_path, "20261001-010000-commander", age_days=5)
    (old / "frames" / "labels.json").write_text("{}")
    (old / V.RAW_DIR / "c0003").mkdir(parents=True)
    (old / V.RAW_DIR / "c0003" / "000000.jpg").write_bytes(b"\xff\xd8")
    (old / V.RAW_DIR / "c0003" / "note.txt").write_text("keep")
    rep = V.prune_frames([tmp_path], days=3)
    assert rep["pruned"] and not list((old / "frames").glob("*.png"))
    assert (old / "frames" / "labels.json").exists() and (old / V.RAW_DIR / "c0003" / "note.txt").exists()
    assert not (old / V.RAW_DIR / "c0003" / "000000.jpg").exists()


def test_prune_never_touches_an_attempt_still_recording(tmp_path: Path) -> None:
    live = _fake_attempt(tmp_path, "20261007-090000-commander", age_days=5)
    (live / "summary.json").unlink()  # no summary yet: the attempt is running
    (live / V.RAW_DIR / "c0000").mkdir(parents=True)  # a chunk folder made just now
    rep = V.prune_frames([tmp_path], days=0, make_video=False)
    assert not rep["pruned"] and list((live / "frames").glob("*.png"))


@needs_ffmpeg
def test_free_disk_is_rechecked_on_a_clock_not_per_chunk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}

    def free(_p: Path) -> int:
        calls["n"] += 1
        return 100 * V.GB if calls["n"] == 1 else 1 * V.GB  # fine at start, then the disk fills

    monkeypatch.setattr(V, "free_bytes", free)
    rec = V.VideoRecorder(tmp_path, FakeFrames(), None, _cfg(min_free_bytes=5 * V.GB, chunk_frames=100_000, disk_check_s=0.1))
    assert rec.start()
    time.sleep(0.6)
    out = rec.stop()
    assert out["stopped_early"] and "free disk fell" in out["stopped_early"]
    assert out["ok"] and (tmp_path / V.VIDEO_NAME).exists()  # what was recorded before the floor is still encoded
