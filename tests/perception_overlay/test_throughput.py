"""Throughput: every overlay channel on a 1280x720 frame (target ~10-15 ms per channel).

The asserted bound is deliberately generous (shared CI machines); the measured medians
are attached to the assertion message and recorded in docs/modules/perception_overlay.md.
"""

import time

import numpy as np
import pytest

from rsg.core.observation import Frame, SubtitleDirection
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Vec3
from rsg.perception.overlay import OverlayContext, build_overlay_sources
from rsg.perception.overlay.synth import F3Scene, render_boss_bar, render_chat, render_f3, render_pie, render_subtitles, scene
from rsg.perception.text import BitmapFont

TARGET_MS = 15.0
GENEROUS_BOUND_MS = 60.0


def _busy_frame(font: BitmapFont, scale: int) -> Frame:
    px = scene(1280, 720, seed=11, kind="noise")
    sc = F3Scene(Vec3(-12345.678, 63.0, 9876.5), targeted_block=(BlockPos(-12346, 62, 9876), "minecraft:stone"))
    render_f3(px, font, scale, sc.left_lines(), sc.right_lines())
    render_subtitles(px, font, scale, [("Creeper fizzes", SubtitleDirection.LEFT, 0.5), ("Magma blips", SubtitleDirection.RIGHT, 1.0)])
    render_chat(px, font, scale, ["Steve forgot to breathe", "Respawn anchor noted"])
    render_boss_bar(px, font, scale, "Sky Wyrm", 0.5)
    return Frame(1, px, 0.0, gui_scale=scale)


@pytest.mark.parametrize("scale", [2, 3])
def test_overlay_throughput_per_channel(ctx: OverlayContext, font: BitmapFont, scale: int) -> None:
    frame = _busy_frame(font, scale)
    pie_px = scene(1280, 720, seed=12, kind="dark")
    render_pie(pie_px, font, ("root", "tick", "level", "entities", "blockEntities"), [("minecraft:mob_spawner", 60.0, 2.0), ("minecraft:chest", 40.0, 1.3)])
    pie_frame = Frame(2, pie_px, 0.0, gui_scale=scale)
    medians: dict[str, float] = {}
    for src in build_overlay_sources(ctx):
        fr = pie_frame if src.source_id.endswith("pie") else frame
        reading = src.read_frame(fr, Stamp())  # warm-up (decoder tables)
        # at GUI scale 3 on 720p the long F3 lines cover the boss-bar name (as in the real client)
        if not src.source_id.endswith(("death", "bossbar")):
            assert reading.known, (src.source_id, reading.detail)
        times = []
        for _ in range(15):
            t0 = time.perf_counter()
            src.read_frame(fr, Stamp())
            times.append(time.perf_counter() - t0)
        medians[src.source_id] = float(np.median(times)) * 1000.0
    worst = max(medians.values())
    assert worst < GENEROUS_BOUND_MS, f"per-channel medians (ms): {medians}"
