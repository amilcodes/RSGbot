"""fight (rsg/commander/fight.py): the per-tick loop walks in with the shield up, swings when charged and in reach,
keeps the crosshair on the tracked mob, stops when the mob is gone, at low health, or at the cap."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import numpy as np

from rsg.commander.fight import REACH, Track, cooldown_ticks, distance_blocks, run_fight

W, H = 640, 360


def _box_at(dist: float) -> Track:
    """A 1.9-block mob at ``dist`` blocks, centred, on a 70-degree vertical FOV."""
    import math

    hpx = 1.9 * H / (2.0 * dist * math.tan(math.radians(35.0)))
    return Track((W / 2 - hpx / 4, H / 2 - hpx / 3, W / 2 + hpx / 4, H / 2 - hpx / 3 + hpx), hpx * hpx / 2, 0.9)


class FakeWorld:
    def __init__(self, dist: float, *, dies_after_hits: int = 3, hp: list[float] | None = None) -> None:
        self.dist = dist
        self.hits = 0
        self.dies_after = dies_after_hits
        self.keys: list[Any] = []
        self.ticks = 0
        self.turns = 0
        self.hp = list(hp or [])
        self.health = 20.0


class FakeTracker:
    def __init__(self, world: FakeWorld) -> None:
        self.w = world

    def start(self, rgb: np.ndarray, xy: tuple[float, float]) -> Track | None:
        return _box_at(self.w.dist)

    def update(self, rgb: np.ndarray) -> Track | None:
        return None if self.w.hits >= self.w.dies_after else _box_at(self.w.dist)


class FakeMc:
    def __init__(self, world: FakeWorld) -> None:
        self.w = world
        self.held: Any = None
        self.last = None

    async def snap(self) -> Any:
        if self.w.hp:
            self.w.health = self.w.hp.pop(0)
        return SimpleNamespace(health=self.w.health, held_item=lambda: "minecraft:stone_sword", offhand=SimpleNamespace(stack=SimpleNamespace(item="minecraft:shield")), facing=SimpleNamespace(yaw=0.0, pitch=0.0))

    async def ensure_running(self) -> None:
        return None

    async def set_keys(self, keys: Any) -> None:
        self.held = keys
        if keys.attack and self.w.dist <= REACH:
            self.w.hits += 1
        self.w.keys.append(tuple(k for k in ("forward", "back", "use", "attack") if getattr(keys, k)))

    async def wait(self, n: int) -> None:
        self.w.ticks += n
        if self.held is not None and self.held.forward:
            self.w.dist = max(1.8, self.w.dist - 0.2 * n)


class FakeBody:
    def __init__(self, world: FakeWorld) -> None:
        self.w = world
        self.last_frame = SimpleNamespace(pixels=np.zeros((H, W, 3), np.uint8), meta={"perception.fov_deg": 70.0})

    async def look(self, dyaw: float, dpitch: float, mode: Any) -> None:
        self.w.turns += 1


async def _fight(world: FakeWorld, **kw: Any):
    return await run_fight(FakeMc(world), FakeBody(world), FakeTracker(world), cap=kw.pop("cap", 300), **kw)


async def test_walks_in_with_the_shield_up_swings_when_charged_and_ends_when_the_mob_is_gone():
    w = FakeWorld(6.0, dies_after_hits=3)
    log = await _fight(w)
    assert log.end.startswith("gone") and log.swings == 3, log.text()
    assert ("forward", "use") in w.keys  # walked in, shield up
    swings = [i for i, k in enumerate(w.keys) if "attack" in k]
    # a stone sword recharges in 13 ticks: 2-tick shield steps fill the gaps between swings
    gaps = [sum(2 for k in w.keys[a + 1:b] if "attack" not in k) for a, b in zip(swings, swings[1:])]
    assert all(g >= cooldown_ticks("minecraft:stone_sword") - 1 for g in gaps), gaps


async def test_stops_at_low_health_and_never_walks_in_when_the_gate_says_no():
    w = FakeWorld(8.0, dies_after_hits=99, hp=[20, 20, 18, 12, 6, 5])
    log = await _fight(w, gate=lambda keys, d=None: "lava ahead")
    assert log.end.startswith("low health") and log.swings == 0
    assert all("forward" not in k for k in w.keys)
    assert "not walking in: lava ahead" in log.text()


async def test_the_cap_ends_a_fight_that_never_reaches_the_mob():
    w = FakeWorld(15.0, dies_after_hits=99)
    log = await _fight(w, cap=20, style="aggressive")
    assert log.end.startswith("tick cap") and log.ticks >= 20
    assert all("use" not in k for k in w.keys)  # aggressive: no shield


def test_distance_from_the_box_height_and_weapon_cooldowns():
    for d in (2.0, 5.0, 12.0):
        assert abs(distance_blocks(_box_at(d), H, 70.0) - d) < 0.05
    assert cooldown_ticks("minecraft:stone_sword") == 13 and cooldown_ticks("minecraft:iron_axe") == 25 and cooldown_ticks(None) == 5


def test_the_tracker_prompts_where_the_mob_is_on_any_frame_size():
    """Live 2026-10-18: the scale was read before the frame was resized to the tracker's width, so the first prompt
    landed in the top-left corner and the fight began with 'no mob under the crosshair'."""
    from rsg.commander.fight import SamTracker

    seen: list[tuple[float, float]] = []

    def seg(img: np.ndarray, xy: Any, box: Any = None) -> tuple[np.ndarray, float]:
        m = np.zeros(img.shape[:2], bool)
        x, y = (int(v) for v in (xy if xy is not None else ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)))
        seen.append((x / img.shape[1], y / img.shape[0]))
        m[max(0, y - 20):y + 40, max(0, x - 10):x + 10] = True  # a mob twice as tall as wide around the prompt
        return m, 0.9

    tr = SamTracker(segment=seg)
    t = tr.start(np.zeros((600, 1000, 3), np.uint8), (500.0, 300.0))
    assert t is not None and abs(seen[0][0] - 0.5) < 0.01 and abs(seen[0][1] - 0.5) < 0.01, seen
    assert abs((t.box[0] + t.box[2]) / 2 - 500) < 3  # back in the frame's own pixels
    assert tr.update(np.zeros((600, 1000, 3), np.uint8)) is not None


async def test_far_off_it_walks_in_shield_down_and_gives_up_on_a_mob_that_keeps_away():
    w = FakeWorld(9.0, dies_after_hits=99)

    class Kiting(FakeTracker):  # backs off as fast as the player walks in
        def update(self, rgb: np.ndarray) -> Track | None:
            self.w.dist = 9.0
            return _box_at(self.w.dist)

    log = await run_fight(FakeMc(w), FakeBody(w), Kiting(w), cap=400)
    assert log.end.startswith("cannot close in"), log.text()
    assert ("forward",) in w.keys and ("forward", "use") not in w.keys  # far off: shield down while walking in


async def test_a_track_that_jumps_far_away_is_not_chased():
    w = FakeWorld(4.0, dies_after_hits=99)

    class Jumpy(FakeTracker):
        n = 0

        def update(self, rgb: np.ndarray) -> Track | None:
            self.n += 1
            return _box_at(30.0 if self.n > 2 else 4.0)

    log = await run_fight(FakeMc(w), FakeBody(w), Jumpy(w), cap=400)
    assert log.end.startswith("gone (the track jumped"), log.text()


async def test_point_blank_it_keeps_swinging_when_the_mob_fills_the_view():
    """Live 2026-10-18: at 1.1 blocks the mask broke the size limits, the fight ended 'gone' with the zombie alive."""
    w = FakeWorld(2.0, dies_after_hits=3)

    class Blind(FakeTracker):  # the mob fills the view: never found again after the start
        def update(self, rgb: np.ndarray) -> Track | None:
            return None

    log = await run_fight(FakeMc(w), FakeBody(w), Blind(w), cap=400)
    assert w.hits >= 3 and log.swings >= 3, log.text()


def test_a_box_from_the_pilot_seeds_the_tracker_with_a_box_prompt():
    from rsg.commander.fight import SamTracker

    prompts: list[Any] = []

    def seg(img: np.ndarray, xy: Any, box: Any = None) -> tuple[np.ndarray, float]:
        prompts.append(box)
        m = np.zeros(img.shape[:2], bool)
        if box is not None:
            x0, y0, x1, y1 = (int(v) for v in box)
            m[y0 + 2:y1 - 2, x0 + 2:x1 - 2] = True
        return m, 0.9

    tr = SamTracker(segment=seg)
    t = tr.start(np.zeros((600, 1000, 3), np.uint8), (500.0, 300.0), (460.0, 200.0, 540.0, 400.0))
    assert prompts[0] is not None and t is not None and abs(t.height - 200) < 12


async def test_it_hands_back_when_hit_by_something_out_of_view():
    w = FakeWorld(6.0, dies_after_hits=99, hp=[20, 20, 20, 17, 17])

    class Gone(FakeTracker):  # the mob walks out of view, then something hits the player
        def update(self, rgb: np.ndarray) -> Track | None:
            return None

    log = await run_fight(FakeMc(w), FakeBody(w), Gone(w), cap=400)
    assert log.end.startswith("hit by something not in view"), log.text()
