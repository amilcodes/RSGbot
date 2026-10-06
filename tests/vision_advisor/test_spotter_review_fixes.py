"""Review fixes of the vision spotter.

* The skill picker's SPOTTER block gives a target's screen position only while the spotter's view
  is still the body's newest frame; after the camera turned (aiming at targets) only the absolute
  look direction is given, so the picker never maps a stale pixel onto its current image.
* A ring with a heading missing is not "all round": an empty answer must not skip the scripted sweep.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from rsg.core.units import Facing, Vec3
from rsg.vision_advisor import SpotGoal, SpotResult, SpotStatus, TargetClass, VisionAdvisor, VisionAdvisorConfig, VisionFrame
from rsg.vision_advisor.frames import LastFrameProvider
from rsg.vision_advisor.testing import FakeVisionClient, spot_answer, synthetic_frame

TREES = SpotGoal("find trees", (TargetClass.TREE_TRUNK,))


def _view(fid: int) -> VisionFrame:
    return VisionFrame(frame_id=fid, bgr=synthetic_frame(1280, 800), facing=Facing(0.0, 0.0), fov_deg=70.0)


async def test_target_pixels_are_dropped_once_the_body_has_a_newer_frame() -> None:
    newest = {"id": 7}
    frames = LastFrameProvider(lambda: SimpleNamespace(frame_id=newest["id"], pixels=None, meta={}))
    adv = VisionAdvisor(FakeVisionClient(spot_answer([{"cls": "tree_trunk", "x": 700, "y": 230}])), VisionAdvisorConfig(), frames=frames)
    await adv.spot(TREES, _view(7))
    t = adv.latest_targets()
    assert len(t) == 1 and t[0]["x"] == pytest.approx(700 / 768)
    newest["id"] = 8  # the camera turned (aimed at the target): a new frame
    t = adv.latest_targets()
    assert len(t) == 1 and "x" not in t[0] and "look yaw" in t[0]["label"]


async def test_a_partial_ring_never_skips_the_scripted_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    from rsg.skills.overworld import vision as V

    adv = VisionAdvisor(FakeVisionClient(spot_answer([])), VisionAdvisorConfig())

    async def ring(run: Any, a: Any, *, pitch: float, views: int = 4) -> list[Any]:
        return [(None, _view(i)) for i in range(views - 1)]  # one heading could not be captured

    async def think(run: Any, a: Any, goal: Any, views: Any) -> SpotResult:
        return SpotResult(SpotStatus.OK, (), "plains", 0, tuple(v.frame_id for v in views))

    async def feet() -> tuple[Any, Vec3]:
        return None, Vec3(0.0, 64.0, 0.0)

    monkeypatch.setattr(V, "advisor_of", lambda run: adv)
    monkeypatch.setattr(V, "capture_ring", ring)
    monkeypatch.setattr(V, "think_spot", think)
    run = SimpleNamespace(feet=feet, note=lambda *_: None, trace=lambda *_: None, ctx=SimpleNamespace(call=SimpleNamespace(call_id="c1")))
    out = await V.vision_find_blocks(run, ["minecraft:oak_log"])  # type: ignore[arg-type]
    assert out is not None and out.saw_none and not out.trust_negative
