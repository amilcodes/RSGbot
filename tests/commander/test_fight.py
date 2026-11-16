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
        self.pitch = 0.0  # the camera's pitch on the mob (positive: looking down)
        self.pos: Any = None  # the player's feet (F3), when the test gives one
        self.stuck = False  # walking in moves nothing (an edge, a fence)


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
        return SimpleNamespace(health=self.w.health, held_item=lambda: "minecraft:stone_sword", offhand=SimpleNamespace(stack=SimpleNamespace(item="minecraft:shield")), facing=SimpleNamespace(yaw=0.0, pitch=self.w.pitch),
                               position=self.w.pos)

    async def ensure_running(self) -> None:
        return None

    async def set_keys(self, keys: Any) -> None:
        self.held = keys
        if keys.attack and self.w.dist <= REACH:
            self.w.hits += 1
        self.w.keys.append(tuple(k for k in ("forward", "back", "use", "attack", "sneak", "jump") if getattr(keys, k, False)))

    async def wait(self, n: int) -> None:
        self.w.ticks += n
        if self.held is not None and self.held.forward and not self.w.stuck:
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


async def test_walking_in_at_a_mob_below_the_feet_is_crouched_and_at_a_level_one_is_not():
    """Live 2026-10-22: a fight walked toward a magma cube on the basalt below and off a crevice edge (24-block fall).
    Crouched, the player cannot step off an edge."""
    w = FakeWorld(6.0, dies_after_hits=3)
    w.pitch, w.pos = 40.0, SimpleNamespace(x=0.5, y=64.0, z=0.5)  # the mob well below the eye: its feet ~3.5 blocks under
    await _fight(w)
    walks = [k for k in w.keys if "forward" in k]
    assert walks and all("sneak" in k for k in walks), w.keys
    level = FakeWorld(6.0, dies_after_hits=3)
    level.pos = SimpleNamespace(x=0.5, y=64.0, z=0.5)
    await _fight(level)
    assert all("sneak" not in k for k in level.keys), level.keys


async def test_walking_in_at_an_archer_keeps_the_shield_up_and_a_walk_that_goes_nowhere_stops():
    """Live 2026-10-22 (attempt 193017): a skeleton ~5 blocks off shot the player 6 -> 2 while the fight walked in with
    the shield down (beyond SHIELD_NEAR) from a pillar top it could not step off."""
    w = FakeWorld(8.0, dies_after_hits=3)
    await _fight(w, mob="skeleton")
    walks = [k for k in w.keys if "forward" in k]
    assert walks and all("use" in k for k in walks), w.keys  # shield up all the way in
    stuck = FakeWorld(6.0, dies_after_hits=99)
    stuck.stuck, stuck.pos = True, SimpleNamespace(x=0.5, y=64.0, z=0.5)
    log = await _fight(stuck, cap=60, mob="zombie")
    n_fwd = sum(1 for k in stuck.keys if "forward" in k)
    assert 0 < n_fwd <= 4, stuck.keys  # gave the walk up after a few looks with no progress
    assert stuck.keys[-2] == ("use",) and "made no progress" in log.text(), (stuck.keys[-3:], log.text())  # [-1]: the release at the end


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


class _PosedMc(FakeMc):
    """FakeMc with an F3 pose (feet at the origin, facing yaw 0 / pitch 0): the world check needs one."""

    async def snap(self) -> Any:
        s = await super().snap()
        s.position = SimpleNamespace(x=0.0, y=64.0, z=0.0)
        return s


def _box_up(dist: float, aim_y: float) -> Track:
    """A mob-shaped box at ``dist`` blocks whose aim point (a third down) sits at row ``aim_y``."""
    import math

    hpx = 1.9 * H / (2.0 * dist * math.tan(math.radians(35.0)))
    top = aim_y - hpx / 3
    return Track((W / 2 - hpx / 4, top, W / 2 + hpx / 4, top + hpx), hpx * hpx / 2, 0.9)


def test_a_mob_cannot_rise_or_cross_the_field_faster_than_it_moves():
    from rsg.commander.fight import implausible

    here = (0.0, 65.3, 2.5)
    assert implausible(here, (0.3, 65.5, 2.9), 2, 2.5, here) is None  # a step and a knockback
    assert implausible(here, (0.0, 68.2, 2.5), 2, 2.5, here)  # 3 blocks up in 2 ticks: the trees overhead
    assert implausible(here, (6.0, 65.3, 2.5), 2, 2.5, here)  # 6 blocks across in 2 ticks
    assert implausible(here, (0.0, 68.6, 2.5), 60, 2.5, here)  # slowly, but 3+ blocks above where it began


async def test_a_track_that_leaves_where_the_mob_can_be_hands_back():
    """Live 2026-10-19 pilot bench: the track moved onto the leaves overhead and the fight aimed at the sky."""
    w = FakeWorld(2.5, dies_after_hits=99)

    class Up(FakeTracker):  # from the zombie at eye level to something ~28 degrees up, 6 blocks out
        def update(self, rgb: np.ndarray) -> Track | None:
            return _box_up(6.0, 45.0)

    log = await run_fight(_PosedMc(w), FakeBody(w), Up(w), cap=400)
    assert log.end.startswith("gone (the track left where the mob can be"), log.text()


async def test_swings_that_never_hit_hand_back():
    """Every in-reach swing at a mob lands; four with no hurt flash and no knockback are hitting something else."""
    w = FakeWorld(2.0, dies_after_hits=99)
    log = await run_fight(_PosedMc(w), FakeBody(w), FakeTracker(w), cap=400)
    assert log.end.startswith("swinging without effect") and log.swings == 4, log.text()


class _F3Mc(FakeMc):
    """FakeMc whose snapshots carry an F3 read and F3's targeted entity (the cow under the crosshair from 2 blocks)."""

    def __init__(self, world: FakeWorld, entity_from: float = 2.0) -> None:
        super().__init__(world)
        self.entity_from = entity_from

    async def snap(self) -> Any:
        s = await super().snap()
        s.f3 = object()
        alive = self.w.hits < self.w.dies_after  # a dead mob leaves F3's targeted entity at once
        s.targeted_entity = "minecraft:cow" if alive and self.w.dist <= self.entity_from else None
        return s


async def test_with_f3_read_it_swings_only_with_an_entity_under_the_crosshair():
    """Live 2026-10-20 RSG-7: a cow fight swung at the grass. A cow is smaller than the box distance assumes: the box says
    'in reach' at 2.9 while the crosshair finds the cow only from 2.0; the fight steps in and swings then."""
    w = FakeWorld(2.8, dies_after_hits=3)
    log = await run_fight(_F3Mc(w, entity_from=2.0), FakeBody(w), FakeTracker(w), cap=400)
    assert log.end.startswith("gone") and log.swings == 3 and w.hits == 3, log.text()
    assert log.held >= 1 and "held back" in log.text()


async def test_no_swing_at_all_while_f3_shows_no_entity():
    w = FakeWorld(2.0, dies_after_hits=99)
    log = await run_fight(_F3Mc(w, entity_from=0.0), FakeBody(w), FakeTracker(w), cap=60)
    assert log.swings == 0 and w.hits == 0, log.text()


def test_a_known_mob_is_measured_at_its_real_size():
    """A cow (1.4 tall) whose box is as tall as a 1.9-block mob at 4 blocks is nearer: 4 * 1.4 / 1.9."""
    from rsg.commander.fight import MOB_DIMS, mob_kind

    t = _box_at(4.0)
    zombie = distance_blocks(t, H, 70.0)
    cw, ch = MOB_DIMS[mob_kind("minecraft:cow")]
    cow = distance_blocks(t, H, 70.0, mob_h=ch, mob_w=cw)
    assert abs(zombie - 4.0) < 0.05 and abs(cow - 4.0 * 1.4 / 1.9) < 0.05
    assert mob_kind("minecraft:blaze") == "blaze" and mob_kind("minecraft:boat") is None


def test_a_flyer_may_climb_and_leave_its_start_height():
    from rsg.commander.fight import implausible

    here = (0.0, 66.0, 3.0)
    assert implausible(here, (0.0, 70.5, 3.0), 10, 3.0, here)  # a walker 4.5 blocks up: not the mob
    assert implausible(here, (0.0, 70.5, 3.0), 10, 3.0, here, flyer=True) is None  # a blaze rising over the spawner


async def test_a_read_after_the_aim_turn_confirms_the_swing():
    """Live 2026-10-20 FortF-2: the swing decision used the read from before the step's aim turn; a bobbing blaze's thin
    hitbox was off that crosshair, and 47 swings were held back. The fight now reads again after aiming."""
    w = FakeWorld(2.0, dies_after_hits=3)

    class Bobbing(_F3Mc):
        n = 0

        async def snap(self) -> Any:
            s = await super().snap()
            Bobbing.n += 1
            if Bobbing.n % 2:  # the read before the turn: off the hitbox
                s.targeted_entity = None
            return s

    log = await run_fight(Bobbing(w, entity_from=3.0), FakeBody(w), FakeTracker(w), cap=400, mob="blaze")
    assert w.hits == 3 and log.confirmed >= 1, log.text()


async def test_f3_naming_the_mob_off_the_box_restarts_the_track_at_the_crosshair():
    """Live 2026-10-20 FortF-3: the box slid onto the fire drawn over a burning player's view while F3 still named the
    blaze under the crosshair; the track starts again from the crosshair."""
    w = FakeWorld(2.0, dies_after_hits=2)
    starts: list[Any] = []

    class Off(FakeTracker):
        def start(self, rgb: np.ndarray, xy: tuple[float, float], box: Any = None) -> Track | None:
            starts.append(xy)
            return _box_at(self.w.dist)

        def update(self, rgb: np.ndarray) -> Track | None:  # the box on something low in the view, off the crosshair
            if self.w.hits >= self.w.dies_after:
                return None
            return Track((W / 2 - 20, H - 60, W / 2 + 20, H - 2), 40 * 58, 0.9)

    log = await run_fight(_F3Mc(w, entity_from=3.0), FakeBody(w), Off(w), cap=200, mob="blaze")
    assert log.reanchored >= 1 and len(starts) >= 2 and starts[-1] == (W / 2.0, H / 2.0), log.text()


async def test_a_box_sliding_off_a_mob_f3_names_does_not_turn_the_crosshair_away():
    """Live 2026-10-23 RSG-9-r11: during the sword's cooldown the box slid onto a dark cave wall while F3 still named the
    zombie under the crosshair; the turn to the box took the crosshair 40 degrees off it and 8 swings were held back."""
    w = FakeWorld(2.0, dies_after_hits=3)
    turns: list[float] = []

    class Wall(FakeTracker):
        def start(self, rgb: np.ndarray, xy: tuple[float, float], box: Any = None) -> Track | None:
            return _box_at(self.w.dist)

        def update(self, rgb: np.ndarray) -> Track | None:  # the box on the wall at the view's left
            return None if self.w.hits >= self.w.dies_after else Track((20, 100, 120, 300), 100 * 200, 0.9)

    class Body(FakeBody):
        async def look(self, dyaw: float, dpitch: float, mode: Any) -> None:
            turns.append(dyaw)

    log = await run_fight(_F3Mc(w, entity_from=3.0), Body(w), Wall(w), cap=200, mob="zombie")
    assert w.hits == 3 and log.reanchored >= 1, log.text()
    assert all(abs(t) < 5.0 for t in turns), turns


async def test_a_box_restarted_on_a_piece_of_a_mob_f3_names_does_not_end_the_fight():
    """Live 2026-10-23 RSG-9-r11 attempt 015521: at point-blank the box restarted at the crosshair was a piece of the
    zombie measured ~13 blocks off; the jump check ended the fight 'gone' after one swing with the zombie on the player."""
    w = FakeWorld(2.0, dies_after_hits=3)

    class Piece(FakeTracker):
        starts = 0

        def start(self, rgb: np.ndarray, xy: tuple[float, float], box: Any = None) -> Track | None:
            # the first box is the whole zombie at 2 blocks; the ones restarted at the crosshair are head-sized
            Piece.starts += 1
            return _box_at(self.w.dist) if Piece.starts == 1 else Track((W / 2 - 25, H / 2 - 25, W / 2 + 25, H / 2 + 25), 50 * 50, 0.9)

        def update(self, rgb: np.ndarray) -> Track | None:  # then off on the wall at the view's left
            return None if self.w.hits >= self.w.dies_after else Track((20, 100, 120, 300), 100 * 200, 0.9)

    log = await run_fight(_F3Mc(w, entity_from=3.0), FakeBody(w), Piece(w), cap=200, mob="zombie")
    assert w.hits == 3, log.text()
    assert "left where the mob can be" not in (log.end or "") and "out of reach" not in (log.end or ""), log.text()


async def test_hit_in_melee_range_without_a_swing_it_steps_back():
    w = FakeWorld(2.2, dies_after_hits=99, hp=[20, 20, 16, 16, 16, 16])
    log = await run_fight(_F3Mc(w, entity_from=0.0), FakeBody(w), FakeTracker(w), cap=12)
    assert ("back",) in w.keys or ("back", "use") in w.keys, (w.keys, log.text())


async def test_a_mob_behind_a_fence_hands_back_saying_so():
    """Live 2026-10-20 FortF-4: a blaze hovered behind the spawner balcony's fence; F3's ray hit the fence first, so no
    entity, and the fight held 45 swings for 100 ticks without saying why."""
    w = FakeWorld(2.8, dies_after_hits=99)

    class Fenced(_F3Mc):
        async def wait(self, n: int) -> None:  # the fence stops the walk in
            self.w.ticks += n

        async def snap(self) -> Any:
            s = await super().snap()
            s.position = SimpleNamespace(x=0.0, y=64.0, z=0.0)
            s.targeted_block = SimpleNamespace(x=0, y=65, z=1)  # a fence 1 block ahead at eye height
            s.targeted_block_id = "minecraft:nether_brick_fence"
            return s

    log = await run_fight(Fenced(w, entity_from=0.0), FakeBody(w), FakeTracker(w), cap=400, mob="blaze")
    assert log.end.startswith("held back") and "nether_brick_fence" in log.end and log.ticks < 200, log.text()


def test_a_plant_in_reach_under_the_crosshair_is_named_and_a_far_one_or_a_block_is_not():
    """Live 2026-10-23 FULL_rsg_village: two hits at a cow refused, the crosshair on tall grass in front of it."""
    from rsg.commander.fight import plant_in_way

    pos = SimpleNamespace(x=0.5, y=64.0, z=0.5)

    def s(bid: str, z: int) -> Any:
        return SimpleNamespace(targeted_block_id=bid, targeted_block=SimpleNamespace(x=0, y=64, z=z), position=pos)

    assert plant_in_way(s("minecraft:tall_grass", 2)) == "tall_grass"
    assert plant_in_way(s("minecraft:red_tulip", 1)) == "red_tulip"
    assert plant_in_way(s("minecraft:grass_block", 2)) is None
    assert plant_in_way(s("minecraft:grass", 9)) is None  # beyond the 4.5-block reach


async def test_a_held_swing_breaks_a_plant_in_front_of_the_mob_first():
    w = FakeWorld(2.0, dies_after_hits=2)

    class Grassy(_F3Mc):
        grass = True

        async def snap(self) -> Any:
            s = await super().snap()
            s.position = SimpleNamespace(x=0.5, y=64.0, z=0.5)
            if Grassy.grass:  # tall grass between the player and the cow: F3 names the grass, no entity
                s.targeted_entity = None
                s.targeted_block_id = "minecraft:tall_grass"
                s.targeted_block = SimpleNamespace(x=0, y=64, z=1)
            return s

        async def set_keys(self, keys: Any) -> None:
            if keys.attack and Grassy.grass:
                Grassy.grass = False  # the click broke the grass, the cow is not hit by it
                self.w.keys.append(("attack",))
                return
            await super().set_keys(keys)

    log = await run_fight(Grassy(w, entity_from=3.0), FakeBody(w), FakeTracker(w), cap=300, mob="cow")
    assert log.plants == 1 and w.hits == 2, log.text()


async def test_hit_while_f3_names_nothing_under_the_box_ends_the_fight():
    """Live 2026-10-23 FULL_rsg_village i2: in a pit the box settled on the wall; the camera stayed on stone (F3: no
    entity) for ~56 ticks, shield up, while the zombie hit the player from the side, 12 -> 4. The fight hands back after
    two such hits."""
    w = FakeWorld(2.5, dies_after_hits=99)

    class Bitten(_F3Mc):
        async def snap(self) -> Any:
            s = await super().snap()
            s.health = 20.0 - 2.0 * (self.w.ticks // 20)  # a zombie's hit every second
            return s

    class Wall(FakeTracker):
        def update(self, rgb: np.ndarray) -> Track | None:  # the box on the wall, out of reach by its size
            return _box_at(5.0)

    log = await run_fight(Bitten(w, entity_from=0.0), FakeBody(w), Wall(w), cap=400, mob="zombie")
    assert "F3 named no entity" in log.end and log.hp1 is not None and log.hp1 >= 16, log.text()


async def test_a_skeletons_arrows_from_beyond_reach_do_not_end_the_fight():
    """The exception: a ranged mob's box far off names no entity (F3's reach is 3 blocks) while its arrows hit."""
    w = FakeWorld(8.0, dies_after_hits=99)

    class Shot(_F3Mc):
        async def snap(self) -> Any:
            s = await super().snap()
            s.health = 20.0 - 2.0 * (self.w.ticks // 20)
            return s

    class Far(FakeTracker):
        def update(self, rgb: np.ndarray) -> Track | None:
            return _box_at(8.0)

    log = await run_fight(Shot(w, entity_from=0.0), FakeBody(w), Far(w), cap=80, mob="skeleton")
    assert "F3 named no entity" not in (log.end or ""), log.text()


class _Turns(FakeBody):
    def __init__(self, world: FakeWorld) -> None:
        super().__init__(world)
        self.pitches: list[float] = []

    async def look(self, dyaw: float, dpitch: float, mode: Any) -> None:
        self.pitches.append(dpitch)


async def test_a_box_cut_by_the_views_top_does_not_pull_the_camera_up():
    """Live 2026-10-23 RSGX-23: the zombie's red hurt flash moved the box onto the orange acacia roof beside it; the box,
    cut by the view's top, was aimed 'a third down', above the crosshair, and the camera climbed to -50 step by step."""
    w = FakeWorld(2.0, dies_after_hits=99)

    class Roof(FakeTracker):
        def update(self, rgb: np.ndarray) -> Track | None:
            return Track((200, 0, 600, 300), 400 * 300, 0.9)

    body = _Turns(w)
    await run_fight(_F3Mc(w, entity_from=0.0), body, Roof(w), cap=40, mob="zombie")
    assert body.pitches and all(abs(p) < 0.5 for p in body.pitches), body.pitches


async def test_with_f3_naming_nothing_the_aim_at_a_ground_mob_stops_at_the_up_limit():
    from rsg.commander.fight import WALKER_UP_DEG

    w = FakeWorld(2.0, dies_after_hits=99)
    w.pitch = -(WALKER_UP_DEG - 3.0)  # the camera already 37 degrees up

    class High(FakeTracker):
        def update(self, rgb: np.ndarray) -> Track | None:  # a box well above the crosshair, not on any edge
            return Track((300, 10, 380, 170), 80 * 160, 0.9)

    body = _Turns(w)
    await run_fight(_F3Mc(w, entity_from=0.0), body, High(w), cap=20, mob="zombie")
    assert body.pitches and all(p >= -3.01 for p in body.pitches), body.pitches

    # a flyer is followed up
    w2 = FakeWorld(2.0, dies_after_hits=99)
    w2.pitch = w.pitch
    body2 = _Turns(w2)
    await run_fight(_F3Mc(w2, entity_from=0.0), body2, High(w2), cap=20, mob="blaze")
    assert any(p < -5.0 for p in body2.pitches), body2.pitches


async def test_a_spider_lost_off_the_views_bottom_is_followed_down_once():
    """Live 2026-10-23 RSGX-23: in a dark mineshaft a spider ran under the view to the feet; the box drifted onto cobwebs
    and 8 swings were held back twice while it bit from below (dead). A track lost at the bottom edge turns down once."""
    w = FakeWorld(1.5, dies_after_hits=99)
    n = {"updates": 0}

    class Under(FakeTracker):
        def update(self, rgb: np.ndarray) -> Track | None:
            n["updates"] += 1
            return Track((280, 250, 380, 360), 100 * 110, 0.9) if n["updates"] == 1 else None  # low, at the bottom: then gone

    body = _Turns(w)
    log = await run_fight(_F3Mc(w, entity_from=0.0), body, Under(w), cap=60, mob="spider")
    assert log.followed == 1 and any(p > 20.0 for p in body.pitches), (log.text(), body.pitches)
    assert "toward the edge" in log.text()


def test_a_box_reaching_past_the_middle_is_not_followed_off_the_edge():
    from rsg.commander.fight import off_edge_point

    assert off_edge_point((220, 120, 420, 360), W, H, "zombie") is None  # a zombie at point-blank, legs cut by the bottom
    assert off_edge_point((0, 100, 200, 300), W, H, "zombie") == (0.0, 200.0)  # wholly left, at the left edge
    assert off_edge_point((300, 0, 340, 100), W, H, "zombie") is None  # a walker does not leave by the top
    assert off_edge_point((300, 0, 340, 100), W, H, "spider") == (320.0, 0.0)


async def test_a_box_too_near_for_f3_walks_in_to_a_far_animal_instead_of_giving_up():
    """Live 2026-11-15 i2 (FULL_rsg_village, 5 h with no food): a chicken ~10 blocks off; the tracker's box spread onto the
    grass around it and measured it 0.5-0.9 blocks away. The fight thought it was in reach, held a swing on every look
    (F3 named no entity), backed off instead of walking in, and handed back after 8 looks (14-16 ticks), each time. F3
    naming nothing means nothing is in reach: walk in on the aim, and count held swings only while the walk gets nowhere."""
    w = FakeWorld(8.0, dies_after_hits=1)
    w.pos = SimpleNamespace(x=0.5, y=64.0, z=0.5)

    class TooNear(FakeTracker):
        def start(self, rgb: np.ndarray, xy: tuple[float, float]) -> Track | None:
            return _box_at(0.8)

        def update(self, rgb: np.ndarray) -> Track | None:
            return None if self.w.hits >= self.w.dies_after else _box_at(0.8)

    class Walking(_F3Mc):
        async def wait(self, n: int) -> None:
            before = self.w.dist
            await super().wait(n)
            if self.w.pos is not None and self.w.dist < before:
                self.w.pos = SimpleNamespace(x=self.w.pos.x, y=self.w.pos.y, z=self.w.pos.z + (before - self.w.dist))

    log = await run_fight(Walking(w, entity_from=2.8), FakeBody(w), TooNear(w), cap=300, mob="chicken", style="aggressive")
    assert sum(1 for k in w.keys if "forward" in k) >= 5, (w.keys, log.text())
    assert not any("back" in k for k in w.keys[:10]), w.keys
    assert w.hits == 1 and log.end.startswith("gone"), log.text()


async def test_held_swings_still_end_a_fight_whose_walk_in_gets_nowhere():
    """The hand-back stays for a box on something else with no way closer (live 2026-10-23 RSGX-23: the box on a roof)."""
    w = FakeWorld(8.0, dies_after_hits=99)
    w.stuck, w.pos = True, SimpleNamespace(x=0.5, y=64.0, z=0.5)

    class TooNear(FakeTracker):
        def start(self, rgb: np.ndarray, xy: tuple[float, float]) -> Track | None:
            return _box_at(0.8)

        def update(self, rgb: np.ndarray) -> Track | None:
            return _box_at(0.8)

    log = await run_fight(_F3Mc(w, entity_from=2.8), FakeBody(w), TooNear(w), cap=300, mob="zombie")
    assert w.hits == 0 and ("held back" in log.end or "made no progress" in log.text()), log.text()
    assert log.ticks < 300, log.text()


async def test_a_walk_in_that_stops_at_a_one_block_rise_jumps_onto_it():
    """Live 2026-11-16 i2 (Sol): a cow on a grassy ledge one block up; the walk in held forward only, made no progress,
    and the fight ended 'cannot close in (stays ~3 blocks away)' after one hit. A walk in that stops jumps the next look
    (a plain move hops one-block steps itself); only a walk that gets nowhere jumping too gives up."""
    w = FakeWorld(6.0, dies_after_hits=2)
    w.pos = SimpleNamespace(x=0.5, y=64.0, z=0.5)

    class Ledge(FakeMc):
        async def wait(self, n: int) -> None:
            self.w.ticks += n
            if self.held is not None and self.held.forward and getattr(self.held, "jump", False):
                before = self.w.dist
                self.w.dist = max(1.8, self.w.dist - 0.2 * n)
                self.w.pos = SimpleNamespace(x=self.w.pos.x, y=self.w.pos.y, z=self.w.pos.z + (before - self.w.dist))

    log = await run_fight(Ledge(w), FakeBody(w), FakeTracker(w), cap=300, style="aggressive")  # (the fake's box is a 1.9-block mob)
    assert any("forward" in k for k in w.keys) and w.hits == 2 and log.end.startswith("gone"), (w.keys[:12], log.text())


def test_a_small_animal_in_the_pilots_box_is_tracked_not_the_tree_beside_it():
    """Live 2026-11-16 i2 (Sol): fight box= around a sheep ~10 blocks off beside an oak trunk. The box prompt's mask
    (the sheep, 4% of the frame tall) failed the mob-size floor, the point prompts at the crosshair found the trunk,
    and the largest candidate won: the fight walked into the tree for 92 ticks with 46 swings held back. With the
    pilot's box, the candidate that matches it wins, and the size floor follows the box."""
    from rsg.commander.fight import SamTracker

    W_, H_ = 1000, 600
    sheep = (480, 290, 520, 314)  # 40x24: a sheep about 10 blocks off (4% of the frame tall)
    trunk = (530, 60, 600, 320)  # the oak's trunk right beside it

    def seg(img: np.ndarray, xy: Any, box: Any = None) -> tuple[np.ndarray, float]:
        m = np.zeros(img.shape[:2], bool)
        sx, sy = img.shape[1] / W_, img.shape[0] / H_
        r = sheep if box is not None else trunk  # the box prompt finds the sheep; points near it find the trunk
        m[int(r[1] * sy):int(r[3] * sy), int(r[0] * sx):int(r[2] * sx)] = True
        return m, 0.9

    tr = SamTracker(segment=seg)
    t = tr.start(np.zeros((H_, W_, 3), np.uint8), (500.0, 300.0), (478.0, 286.0, 522.0, 316.0))
    assert t is not None, "no track"
    cx = (t.box[0] + t.box[2]) / 2
    assert abs(cx - 500) < 8 and t.height < 40, t.box
