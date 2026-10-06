"""Tick-stepped closed loop for VPT / STEVE-1 (rsg.policy_vpt.tick_loop), with fakes only."""

from __future__ import annotations

import asyncio
import math
from types import SimpleNamespace

import numpy as np
import pytest

from rsg.core.body import KeyState
from rsg.motor.policy.actions import PolicyAction
from rsg.policy_vpt.tick_loop import (
    ActionInjector,
    TickLoop,
    TickLoopConfig,
    cast_ray,
    count_items,
    input_settler,
    look_vector,
    oracle_detections,
)


def test_look_vector_follows_minecraft_convention() -> None:
    assert look_vector(0, 0) == pytest.approx((0, 0, 1))  # south = +z
    assert look_vector(90, 0) == pytest.approx((-1, 0, 0), abs=1e-9)  # west = -x
    assert look_vector(0, 90)[1] == pytest.approx(-1)  # positive pitch looks down


def test_cast_ray_hits_log_in_reach_and_misses_beyond() -> None:
    eye = (0.5, 65.62, 0.5)
    hit = cast_ray(eye, 0.0, 0.0, {(0, 65, 3): "minecraft:oak_log"})
    assert hit is not None and hit[0] == (0, 65, 3) and hit[1] == "minecraft:oak_log"
    assert hit[2] == pytest.approx(2.5)
    assert cast_ray(eye, 0.0, 0.0, {(0, 65, 6): "minecraft:oak_log"}) is None  # 5.5 > 4.5 reach
    # looking down at the ground block under the feet
    down = cast_ray(eye, 0.0, 89.0, {(0, 64, 0): "minecraft:grass_block"})
    assert down is not None and down[0] == (0, 64, 0)
    # tall grass in front is targeted before the log behind it
    first = cast_ray((0.5, 64.5, 0.5), 0.0, 0.0, {(0, 64, 1): "minecraft:grass", (0, 64, 2): "minecraft:oak_log"})
    assert first is not None and first[1] == "minecraft:grass"


def test_oracle_detections_offset_sign() -> None:
    player = {"eye_pos": [0.0, 65.62, 0.0], "yaw": 0.0, "pitch": 0.0}
    ents = [{"type": "minecraft:zombie", "pos": [3.0, 64.0, 3.0], "eye_height": 1.74}, {"type": "minecraft:item", "pos": [1, 64, 1]}]
    (d,) = oracle_detections(player, ents)
    assert d.cls == "entity.minecraft.zombie"
    assert d.yaw_offset_deg == pytest.approx(-45.0, abs=0.5)  # +x while facing south is on the LEFT (negative)
    assert d.distance_est == pytest.approx(math.dist((0, 65.62, 0), (3, 64 + 1.74 * 0.6, 3)), rel=1e-6)


class Sink:
    def __init__(self) -> None:
        self.ev: list[tuple] = []

    def key_down(self, k):
        self.ev.append(("kd", k))

    def key_up(self, k):
        self.ev.append(("ku", k))

    def mouse_down(self, b):
        self.ev.append(("md", b))

    def mouse_up(self, b):
        self.ev.append(("mu", b))

    def move_relative(self, dx, dy):
        self.ev.append(("look", dx, dy))


def test_injector_sends_diffs_hotbar_taps_and_carries_subcounts() -> None:
    s = Sink()
    inj = ActionInjector(s, counts_per_degree=6.667)
    inj.apply(PolicyAction(keys=KeyState(forward=True, attack=True), camera=(0.62, 0.0)))
    assert ("kd", "w") in s.ev and ("md", "mouse.left") in s.ev
    assert ("look", 4, 0) in s.ev  # 0.62 * 6.667 = 4.13
    s.ev.clear()
    inj.apply(PolicyAction(keys=KeyState(forward=True, attack=True)))
    assert s.ev == []  # held keys are not re-sent, no camera
    inj.apply(PolicyAction(keys=KeyState(attack=True), hotbar=2))
    assert ("ku", "w") in s.ev and ("kd", "3") in s.ev and ("ku", "3") in s.ev
    s.ev.clear()
    # sub-count carry: 0.1 deg * 6.667 = 0.67 counts -> 1, then -0.33 carried
    inj.apply(PolicyAction(keys=KeyState(attack=True), camera=(0.1, 0.0)))
    inj.apply(PolicyAction(keys=KeyState(attack=True), camera=(0.1, 0.0)))
    inj.apply(PolicyAction(keys=KeyState(attack=True), camera=(0.1, 0.0)))
    assert sum(e[1] for e in s.ev if e[0] == "look") == 2  # 2.0 counts over three ticks
    inj.release_all()
    assert ("mu", "mouse.left") in s.ev and inj.held == set()


def test_count_items_counts_logs_only() -> None:
    p = {"inventory": [{"slot": 0, "item": "minecraft:birch_log", "count": 2}, {"slot": 1, "item": "minecraft:dirt", "count": 5}], "offhand": {"item": "minecraft:oak_log", "count": 1}}
    assert count_items(p, ("minecraft:*_log",)) == 3
    assert count_items(None, ("minecraft:*_log",)) == 0


class FakeWorld:
    """A frozen world: one log 2 blocks south of the player; attack held on it for 15 ticks breaks it."""

    def __init__(self, injector_sink: Sink) -> None:
        self.sink = injector_sink
        self.tick = 0
        self.yaw = 0.0
        self.mining = 0
        self.logs = 0
        self.steps = 0

    def held(self) -> set[str]:
        held: set[str] = set()
        for e in self.sink.ev:
            if e[0] in ("kd", "md"):
                held.add(e[1])
            elif e[0] in ("ku", "mu"):
                held.discard(e[1])
        return held

    def snapshot(self) -> dict:
        return {"player": {"pos": [0.5, 64.0, 0.5], "eye_pos": [0.5, 65.62, 0.5], "yaw": self.yaw, "pitch": 0.0, "health": 20.0, "dimension": "minecraft:overworld", "inventory": [{"slot": 0, "item": "minecraft:oak_log", "count": self.logs}] if self.logs else []}, "entities": {"entities": []}}

    async def step_observe(self, n, observe=None):
        self.steps += 1
        looks = [e for e in self.sink.ev if e[0] == "look"]
        self.yaw = sum(e[1] for e in looks) / 6.667
        on_log = abs(self.yaw) < 10
        if "mouse.left" in self.held() and on_log:
            self.mining += 1
            if self.mining >= 15:
                self.logs = 1
        return SimpleNamespace(snapshot=self.snapshot())

    async def blocks(self, eye, r):
        return {(0, 65, 2): "minecraft:oak_log", (0, 63, 0): "minecraft:grass_block"}


class ScriptedPolicy:
    def __init__(self, actions):
        self.actions = list(actions)
        self.i = 0

    async def decide(self, frame):
        a = self.actions[min(self.i, len(self.actions) - 1)]
        self.i += 1
        return SimpleNamespace(action=a, infer_ms=1.0)


def _loop(policy, world, sink, **cfg):
    async def settle() -> float:
        return 0.0

    return TickLoop(
        policy=policy,
        stepper=world,
        injector=ActionInjector(sink, 6.667),
        grab=lambda: np.zeros((36, 64, 3), np.uint8),
        blocks_around=world.blocks,
        settle=settle,
        cfg=TickLoopConfig(**cfg),
    )


def test_tick_loop_succeeds_when_policy_mines_the_log() -> None:
    sink = Sink()
    world = FakeWorld(sink)
    pol = ScriptedPolicy([PolicyAction(keys=KeyState(attack=True))])
    res = asyncio.run(_loop(pol, world, sink, max_ticks=100, strip_every=5).run())
    assert res.success and res.outcome == "success"
    assert res.first_item_tick == 15 and res.ticks == 15
    assert res.vetoes == {}
    assert res.attack_ticks == 15 and res.attack_on_allowed == 15
    assert len(res.strip) == 3
    assert ("mu", "mouse.left") in sink.ev  # released at the end
    s = res.summary()
    assert s["first_item_s"] == 0.75 and s["items"] == 1


def test_tick_loop_vetoes_attack_off_the_log_and_times_out() -> None:
    sink = Sink()
    world = FakeWorld(sink)
    # turn 30 deg away (the ray then hits nothing), keep attacking
    pol = ScriptedPolicy([PolicyAction(keys=KeyState(attack=True), camera=(10.0, 0.0))] * 3 + [PolicyAction(keys=KeyState(attack=True))])
    res = asyncio.run(_loop(pol, world, sink, max_ticks=40).run())
    assert not res.success and res.outcome == "timeout" and res.ticks == 40
    # the first decision is checked on the pre-turn view (log in the crosshair), later ones are vetoed
    assert res.vetoes["attack_no_target_block"] >= 37
    assert world.logs == 0


def test_tick_loop_reports_errors_and_releases_keys() -> None:
    sink = Sink()
    world = FakeWorld(sink)

    class Boom(ScriptedPolicy):
        async def decide(self, frame):
            if self.i == 3:
                raise RuntimeError("mps out of memory")
            return await super().decide(frame)

    pol = Boom([PolicyAction(keys=KeyState(forward=True))])
    res = asyncio.run(_loop(pol, world, sink, max_ticks=40).run())
    assert res.outcome == "error" and "mps out of memory" in (res.error or "")
    assert ("ku", "w") in sink.ev


def test_input_settler_waits_for_a_later_frame_with_nothing_queued() -> None:
    states = iter([{"queued": 2, "frame": 10}, {"queued": 1, "frame": 10}, {"queued": 0, "frame": 10}, {"queued": 0, "frame": 11}])

    async def status():
        return next(states)

    ms = asyncio.run(input_settler(status, timeout_s=1.0)())
    assert ms >= 0.0

    async def stuck():
        return {"queued": 3, "frame": 10, "phase": "suspended"}

    with pytest.raises(TimeoutError):
        asyncio.run(input_settler(stuck, timeout_s=0.05)())


def test_operator_pause_releases_keys_waits_and_resumes(monkeypatch) -> None:
    sink = Sink()
    world = FakeWorld(sink)
    pol = ScriptedPolicy([PolicyAction(keys=KeyState(forward=True))])
    flags = iter([False, False, True, True, False] + [False] * 100)
    resumed: list[int] = []

    async def no_sleep(_s):
        return None

    async def resume():
        resumed.append(world.steps)

    loop = _loop(pol, world, sink, max_ticks=5)
    loop.should_pause = lambda: next(flags)
    loop.resume = resume
    monkeypatch.setattr("rsg.policy_vpt.tick_loop.asyncio.sleep", no_sleep)
    res = asyncio.run(loop.run())
    assert res.ticks == 5 and resumed == [3]
    assert ("ku", "w") in sink.ev  # released for the pause, pressed again afterwards
    assert any("operator pause" in n for n in res.notes)


def test_stale_capture_is_detected_when_the_camera_turns_but_frames_do_not_change() -> None:
    # live 2026-10-06 16:22: a fully covered game window gave byte-identical CGWindowListCreateImage
    # frames while the game rendered at 58 fps and the camera turned; the policy acted blind
    sink = Sink()
    world = FakeWorld(sink)
    pol = ScriptedPolicy([PolicyAction(keys=KeyState(forward=True), camera=(1.61, 0.0))])
    res = asyncio.run(_loop(pol, world, sink, max_ticks=100).run())
    assert res.outcome == "stale_capture" and res.ticks == 10
    assert "identical" in (res.error or "")


def test_changing_frames_are_not_stale() -> None:
    sink = Sink()
    world = FakeWorld(sink)
    pol = ScriptedPolicy([PolicyAction(keys=KeyState(forward=True), camera=(1.61, 0.0))])
    loop = _loop(pol, world, sink, max_ticks=30)
    n = iter(range(10_000))
    loop.grab = lambda: np.full((36, 64, 3), next(n) % 256, np.uint8)
    res = asyncio.run(loop.run())
    assert res.outcome == "timeout" and res.ticks == 30
