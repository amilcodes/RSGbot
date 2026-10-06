"""The skills with the Claude vision spotter in SimBody: spotter first, scripted finders as fallback.

SimBody has no pixels, so the frames are synthetic (:class:`SyntheticFrames`) and the "model"
is an oracle (:class:`FakeVisionClient` with a callback) that projects the simulator's true
block positions into each sent image with the view's facing from the image label. The skill
code path is the real one: a ring of captures, one paused spot call, pixel -> world direction
through the camera model, ``look_to``, and the F3 targeted block / fluid as the verification.
"""

from __future__ import annotations

import re
from typing import Any

import pytest

from rsg.bodies.sim.testkit import flat_world, place_player, set_block
from rsg.core.clock import PauseReason
from rsg.core.outcome import OutcomeStatus
from rsg.core.units import Facing, Vec3
from rsg.llm.base import LlmError, LlmRequest
from rsg.perception.detector.camera import CameraModel
from rsg.skills.overworld import GATHER, common
from rsg.skills.overworld.base import FieldSkill, field_spec
from rsg.skills.overworld.vision import best_heading, goal_for_ids, vision_explore_heading
from rsg.skills.portal import FIND_LAVA
from rsg.skills.portal import skills as portal_skills
from rsg.vision_advisor import SpotTarget, TargetClass, VisionAdvisor, VisionAdvisorConfig
from rsg.vision_advisor.testing import FakeVisionClient, SyntheticFrames

FOV = 70.0
LABEL = re.compile(r"facing yaw (-?\d+) .*?, pitch (-?\d+)")
TRUNK = (0, -9)  # x, z of the oak trunk: behind the player (who faces +z)


def tree_world() -> Any:
    w = flat_world(seed=11)
    x, z = TRUNK
    for y in range(70, 74):
        set_block(w, x, y, z, "minecraft:oak_log")
    for dx in range(-2, 3):
        for dz in range(-2, 3):
            for y in (73, 74):
                if not (dx == 0 and dz == 0 and y == 73):
                    set_block(w, x + dx, y, z + dz, "minecraft:oak_leaves")
    place_player(w, 0.5, 70.0, 0.5, yaw=0.0, pitch=0.0)
    return w


def oracle(world: Any, points: list[tuple[Vec3, str]], *, extra: list[dict[str, Any]] | None = None):
    """A deterministic 'model': every true point visible in a sent image becomes a target there."""

    def answer(req: LlmRequest) -> dict[str, Any]:
        p = world.player
        eye = Vec3(p.x, p.y + 1.62, p.z)
        targets: list[dict[str, Any]] = []
        for idx, img in enumerate(req.images):
            m = LABEL.search(img.label)
            if m is None:
                continue
            facing = Facing(float(m.group(1)), float(m.group(2)))
            cam = CameraModel(img.width, img.height, FOV)
            for pt, cls in points:
                proj = cam.project_point(eye, facing, pt)
                if proj is None or not (0 <= proj[0] < img.width and 0 <= proj[1] < img.height * 0.85):
                    continue
                targets.append({"cls": cls, "image": idx, "x": proj[0], "y": proj[1], "confidence": 0.9, "distance_blocks": round(proj[2], 1), "rationale": "seen"})
        for e in extra or []:
            targets.append(dict({"image": 0, "confidence": 0.8, "rationale": "x"}, **e))
        return {"scene": "test world", "targets": targets[:6]}

    return answer


def spotter(client: FakeVisionClient, **cfg: Any) -> VisionAdvisor:
    return VisionAdvisor(client, VisionAdvisorConfig(**cfg), frames=SyntheticFrames())


def forbid_scan(monkeypatch) -> list[Any]:
    calls: list[Any] = []

    async def no_scan(*a: Any, **k: Any) -> Any:
        calls.append(a)
        raise AssertionError("the crosshair scan ran although the spotter found the block")

    monkeypatch.setattr(common, "crosshair_scan", no_scan)
    return calls


async def test_gather_finds_the_tree_behind_the_player_with_the_spotter(make_harness, run_skill, monkeypatch):
    w = tree_world()
    h = await make_harness(w, inventory_mode="observed")
    x, z = TRUNK
    client = FakeVisionClient(oracle(w, [(Vec3(x + 0.5, 71.5, z + 1.0), "tree_trunk")]))
    forbid_scan(monkeypatch)
    adv = spotter(client)
    out = await run_skill(h, GATHER, {"item": "minecraft:oak_log", "count": 1}, vision_advisor=adv)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert client.calls >= 1 and len(client.requests[0].images) == 4  # one call, four views all round
    assert any("vision spot verified: minecraft:oak_log" in e.summary for e in out.evidence)
    assert h.clock.snapshot().pause_count >= 1  # Claude looked with the world paused


async def test_the_spotter_pauses_with_its_own_reason(make_harness, run_skill):
    w = tree_world()
    h = await make_harness(w, inventory_mode="observed")
    reasons: list[str] = []
    orig = h.pause.pause

    async def spy(reason: PauseReason) -> None:
        reasons.append(reason.value)
        await orig(reason)

    h.pause.pause = spy  # type: ignore[method-assign]
    x, z = TRUNK
    client = FakeVisionClient(oracle(w, [(Vec3(x + 0.5, 71.5, z + 1.0), "tree_trunk")]))
    await run_skill(h, GATHER, {"item": "minecraft:oak_log", "count": 1}, vision_advisor=spotter(client))
    assert "think_vision" in reasons


def spy_scripted(monkeypatch) -> list[str]:
    """Record the scripted finders that run (the detection sweep on SimBody, the crosshair scan without block detections)."""
    used: list[str] = []
    for name in ("crosshair_scan", "sweep"):
        real = getattr(common, name)

        async def spy(*a: Any, _real: Any = real, _name: str = name, **k: Any) -> Any:
            used.append(_name)
            return await _real(*a, **k)

        monkeypatch.setattr(common, name, spy)
    return used


async def test_a_failing_spotter_falls_back_to_the_scripted_finders(make_harness, run_skill, monkeypatch):
    w = tree_world()
    h = await make_harness(w, inventory_mode="observed")
    used = spy_scripted(monkeypatch)
    client = FakeVisionClient(LlmError("server error", provider="fake", status_code=500))
    out = await run_skill(h, GATHER, {"item": "minecraft:oak_log", "count": 1}, vision_advisor=spotter(client))
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert client.calls >= 1 and used  # asked, failed closed, a scripted finder found the tree
    assert not any("vision spot verified" in e.summary for e in out.evidence)


async def test_a_wrong_point_is_never_taken_for_a_block(make_harness, run_skill, monkeypatch):
    """A 'model' that points at empty sky: the F3 line never confirms a log, so the spotter
    returns no cell and the scripted finders decide."""
    w = tree_world()
    h = await make_harness(w, inventory_mode="observed")
    used = spy_scripted(monkeypatch)
    client = FakeVisionClient({"scene": "sky", "targets": [{"cls": "tree_trunk", "image": 0, "x": 384, "y": 20, "confidence": 0.95, "distance_blocks": 30, "rationale": "imagined"}]})
    out = await run_skill(h, GATHER, {"item": "minecraft:oak_log", "count": 1}, vision_advisor=spotter(client, max_calls_per_decision=1))
    assert out.status is OutcomeStatus.SUCCEEDED and used
    assert not any("vision spot verified" in e.summary for e in out.evidence)


# --- the search and the heading in isolation -------------------------------------------------------------------------------

found: dict[str, Any] = {}


async def _look(run, params) -> Any:  # noqa: ANN001
    found["cells"] = await common.look_for_block(run, ["minecraft:oak_log", "minecraft:birch_log"])
    found["heading"] = await vision_explore_heading(run, "trees")
    return run.succeeded("looked")


LOOK = FieldSkill(field_spec("test.vision_look", "look for logs", None, 2400, 2400), _look)


async def test_an_answered_none_skips_the_sweep_and_the_waypoint_gives_the_heading(make_harness, run_skill, monkeypatch):
    h = await make_harness(flat_world(seed=12))
    calls = forbid_scan(monkeypatch)
    client = FakeVisionClient({"scene": "flat stone", "targets": [{"cls": "waypoint", "image": 2, "x": 384, "y": 300, "confidence": 0.7, "distance_blocks": 20, "rationale": "a forest edge on the horizon"}]})
    found.clear()
    await run_skill(h, LOOK, {}, vision_advisor=spotter(client))
    assert found["cells"] == [] and not calls and client.calls == 1
    assert found["heading"] == pytest.approx(180.0, abs=1.0)  # view 2 of the ring started at yaw 0


def test_the_heading_avoids_near_hazards():
    def wp(yaw: float, c: float) -> SpotTarget:
        return SpotTarget(TargetClass.WAYPOINT, 0, 1.0, 1.0, c, world=Facing(yaw, 0.0))

    assert best_heading([wp(10.0, 0.9), wp(120.0, 0.6)], [(15.0, 6.0)]) == 120.0
    assert best_heading([wp(10.0, 0.9)], [(15.0, 40.0)]) == 10.0  # far hazard: fine
    assert best_heading([wp(10.0, 0.9)], [(15.0, None)]) is None


def test_goals_for_block_ids():
    assert goal_for_ids(["minecraft:oak_log", "minecraft:birch_log"]).classes == (TargetClass.TREE_TRUNK,)
    assert goal_for_ids(["minecraft:iron_ore"]).classes == (TargetClass.ORE,)
    assert goal_for_ids(["minecraft:chest"]) is None


# --- lava for the portal ----------------------------------------------------------------------------------------------------


async def test_find_lava_with_the_spotter(make_harness, run_skill, monkeypatch):
    h = await make_harness("lava_pool_portal_site", 1)
    w = h.world
    pool = w.scenario_meta["pool"]
    points = [(Vec3(x + 0.5, y + 0.85, z + 0.5), "lava") for x, y, z in pool]
    client = FakeVisionClient(oracle(w, points))
    swept: list[Any] = []
    real = portal_skills.sweep_for_lava

    async def spy(*a: Any, **k: Any) -> Any:
        swept.append(k)
        return await real(*a, **k)

    monkeypatch.setattr(portal_skills, "sweep_for_lava", spy)
    out = await run_skill(h, FIND_LAVA, {}, vision_advisor=spotter(client))
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert client.calls >= 1
    assert any("vision spot verified: minecraft:lava" in e.summary for e in out.evidence)
    # the first leg used the spotter's cells (any later hazard sweep only completes the pool)
    assert not swept or swept[0].get("span_deg") == 120.0 or len(swept) < 3


class TurnGrabPort:
    """A quick-view port over the simulator: one relative turn and one 'frame' per view, the F3 read
    afterwards (rsg.motor.sweep.quick_sweep). Live S1 2026-10-07: the closed-loop ring took ~1 s per
    view; the spotter's ring now goes through the port when the run has one."""

    def __init__(self, h: Any) -> None:
        self.h = h
        self.turns: list[tuple[float, float]] = []
        self.snaps: list[Any] = []

    async def view(self, dyaw: float, dpitch: float) -> Any:
        from types import SimpleNamespace

        from rsg.core.body import LookMode

        self.turns.append((round(dyaw, 1), round(dpitch, 1)))
        await self.h.body.look(dyaw, dpitch, LookMode.REL)
        obs = await self.h.body.capture()  # the frame of this view (the sim renders no pixels)
        self.snaps.append(obs)
        return SimpleNamespace(frame_id=obs.frame_id, obs=obs)

    async def read(self, frame: Any, channels: Any) -> Any:
        return frame.obs


async def test_the_spotter_ring_is_one_instant_sweep_when_the_run_has_a_quick_view_port(make_harness, run_skill, monkeypatch):
    w = tree_world()
    h = await make_harness(w, inventory_mode="observed")
    x, z = TRUNK
    client = FakeVisionClient(oracle(w, [(Vec3(x + 0.5, 71.5, z + 1.0), "tree_trunk")]))
    forbid_scan(monkeypatch)
    port = TurnGrabPort(h)
    out = await run_skill(h, GATHER, {"item": "minecraft:oak_log", "count": 1}, vision_advisor=spotter(client), quick_views=port)
    assert out.status is OutcomeStatus.SUCCEEDED, out.detail
    assert len(port.turns) >= 4 and port.turns[1:4] == [(90.0, 0.0)] * 3  # four views, 90 degrees apart
    assert len(client.requests[0].images) == 4
