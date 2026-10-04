"""Dead reckoning: drift bounds, decay, jump handling, facing and dimension holds."""

import math
import random

import pytest

from rsg.core.knowledge import Fact, FactBase, FactStatus
from rsg.core.observation import ObsChannel, ReadingStatus, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Vec3
from rsg.core.version import TICKS_PER_SECOND
from rsg.worldmodel import POSITION_UNCERTAINTY_EXTRA, VERTICAL_UNCERTAINTY_EXTRA, PositionJump, WorldModelConfig, resolve_speed_bound
from rsg.worldmodel.testing import f3, make_rig


def _speed_fact(fid: str, value: float) -> Fact:
    return Fact(id=fid, title="t", value=value, unit="blocks_per_s", version="1.16.1",
                source_url="https://example.org/x", status=FactStatus.CITED)


def test_speed_bound_comes_from_facts_with_margin():
    facts = FactBase.load_core()
    bound, used = resolve_speed_bound(facts, WorldModelConfig())
    v = facts.num("boat.water_speed")
    assert used == ("boat.water_speed",)
    assert bound == pytest.approx(v * 1.25 / TICKS_PER_SECOND)
    fb = FactBase([_speed_fact("movement.sprint_jump_speed", 7.1), _speed_fact("boat.water_speed", 8.0)])
    bound2, used2 = resolve_speed_bound(fb, WorldModelConfig(dr_speed_margin=1.0))
    assert set(used2) == {"movement.sprint_jump_speed", "boat.water_speed"}
    assert bound2 == pytest.approx(8.0 / TICKS_PER_SECOND)


def test_no_speed_fact_disables_dead_reckoning_fail_closed():
    rig = make_rig(facts=FactBase([]))
    v = rig.feed(0, f3=f3((1.0, 64.0, 1.0)))
    assert v.position.known
    v = rig.feed(1)
    assert v.position.status is ReadingStatus.UNKNOWN
    assert "no movement-speed fact" in (v.position.detail or "")
    assert rig.wm.diagnostics()["dead_reckoning_enabled"] is False


@pytest.mark.parametrize("seed", range(12))
def test_drift_bound_holds_for_random_paths_under_the_speed_bound(seed):
    rng = random.Random(seed)
    rig = make_rig()
    facts = FactBase.load_core()
    v_max = facts.num("boat.water_speed") / TICKS_PER_SECOND  # true speed never exceeds the fact
    pos = Vec3(rng.uniform(-500, 500), 64.0, rng.uniform(-500, 500))
    heading = rng.uniform(0, 2 * math.pi)
    speed = rng.uniform(0, v_max)
    tick = 0
    blackout_start = rng.randint(5, 40)
    blackout_len = rng.randint(1, 200)
    for tick in range(blackout_start + blackout_len):
        if rng.random() < 0.15:
            heading += rng.uniform(-math.pi, math.pi)
            speed = rng.choice([0.0, rng.uniform(0, v_max), v_max])
        pos = Vec3(pos.x + math.cos(heading) * speed, pos.y + rng.uniform(-0.3, 0.3), pos.z + math.sin(heading) * speed)
        if tick < blackout_start:
            view = rig.feed(tick, f3=f3(pos))
            assert view.position.provenance is Provenance.SIM
        else:
            view = rig.feed(tick)
            if not view.position.known:
                assert tick - blackout_start + 1 > 0
                continue
            assert view.position.provenance is Provenance.DEAD_RECKONED
            radius = view.extras[POSITION_UNCERTAINTY_EXTRA].value
            err = view.position.value.horizontal_distance(pos)
            assert err <= radius + 1e-6, (tick, err, radius)


def test_extrapolation_tracks_steady_motion_and_confidence_decays():
    rig = make_rig()
    step = 0.2  # blocks per tick along +x
    for t in range(10):
        rig.feed(t, f3=f3((t * step, 64.0, 0.0)))
    confs = []
    for t in range(10, 14):
        v = rig.feed(t)
        confs.append(v.position.confidence)
        assert v.position.value.x == pytest.approx(9 * step + (t - 9) * step, abs=1e-6)
    assert confs == sorted(confs, reverse=True)
    # beyond the extrapolation horizon the estimate stops moving
    v = rig.feed(9 + 30)
    assert v.position.value.x == pytest.approx(9 * step + 10 * step, abs=1e-6)


def test_dead_reckoning_expires_to_unknown():
    cfg = WorldModelConfig(strict=True, dr_max_ticks=40)
    rig = make_rig(config=cfg)
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)))
    assert rig.feed(40).position.known
    v = rig.feed(41)
    assert v.position.status is ReadingStatus.UNKNOWN and v.position.value is None
    v = rig.feed(42, f3=f3((3.0, 64.0, 0.0)))
    assert v.position.status is ReadingStatus.OK


def test_pause_does_not_grow_uncertainty():
    # IGT does not advance while paused: same tick -> same radius, no decay
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)))
    a = rig.feed(5)
    b = rig.feed(5)
    assert a.extras[POSITION_UNCERTAINTY_EXTRA].value == b.extras[POSITION_UNCERTAINTY_EXTRA].value
    assert a.position.confidence == b.position.confidence


def test_jump_is_held_as_candidate_until_confirmed():
    rig = make_rig()
    for t in range(5):
        rig.feed(t, f3=f3((0.0, 64.0, 0.0)))
    v = rig.feed(5, f3=f3((100.0, 64.0, 0.0)))  # pearl or misread
    assert v.position.status is ReadingStatus.LOW_CONFIDENCE
    assert v.position.value.x == 100.0
    jumps = rig.events(PositionJump)
    assert len(jumps) == 1 and jumps[0].confirmed is False
    v = rig.feed(6, f3=f3((100.2, 64.0, 0.0)))
    assert v.position.status is ReadingStatus.OK and v.position.value.x == 100.2
    assert rig.events(PositionJump)[-1].confirmed is True
    # dead reckoning now anchors on the new place
    v = rig.feed(8)
    assert v.position.value.horizontal_distance(Vec3(100.2, 64, 0)) < 1.0


def test_misread_jump_is_discarded_when_the_next_fix_agrees_with_the_anchor():
    rig = make_rig()
    for t in range(5):
        rig.feed(t, f3=f3((0.0, 64.0, 0.0)))
    rig.feed(5, f3=f3((-900.0, 64.0, 0.0)))
    v = rig.feed(6, f3=f3((0.1, 64.0, 0.0)))
    assert v.position.status is ReadingStatus.OK and v.position.value.x == 0.1
    v = rig.feed(7)
    assert abs(v.position.value.x) < 1.0


def test_block_only_fix_has_intrinsic_uncertainty():
    rig = make_rig()
    v = rig.feed(0, f3=f3((10.7, 64.0, -3.2), block_only=True))
    assert v.position.value == Vec3(10.5, 64.0, -3.5)
    assert v.position.confidence < 1.0
    assert v.extras[POSITION_UNCERTAINTY_EXTRA].value == pytest.approx(math.sqrt(0.5), abs=1e-3)


def test_facing_decays_and_dimension_is_held_until_a_loading_screen():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), Dimension.NETHER, yaw=90.0, pitch=10.0))
    v = rig.feed(40)
    assert v.facing.provenance is Provenance.DEAD_RECKONED
    assert v.facing.value.yaw == 90.0
    assert v.facing.confidence == pytest.approx(0.5, abs=1e-6)
    assert v.dimension.value is Dimension.NETHER and v.dimension.provenance is Provenance.DEAD_RECKONED
    v = rig.feed(41, screen=ScreenState(screen=ScreenType.LOADING))
    assert v.dimension.status is ReadingStatus.UNKNOWN
    v = rig.feed(42, f3=f3((0.0, 64.0, 0.0), Dimension.OVERWORLD))
    assert v.dimension.value is Dimension.OVERWORLD and v.dimension.status is ReadingStatus.OK


def test_fix_without_dimension_line_uses_held_dimension():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), Dimension.NETHER))
    v = rig.feed(1, f3=f3((0.3, 64.0, 0.0), None))
    assert v.position.status is ReadingStatus.OK
    assert v.dimension.value is Dimension.NETHER


def test_unknown_f3_reading_is_not_a_fix():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)))
    v = rig.feed(3, unknown=[ObsChannel.F3])
    assert v.position.provenance is Provenance.DEAD_RECKONED


def test_dead_reckoning_holds_y_after_a_jump_between_fixes():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)))
    rig.feed(1, f3=f3((0.2, 64.4, 0.0)))  # jumping
    v = rig.feed(11)
    assert v.position.value.y == 64.4  # held, not extrapolated 4 blocks up
    assert v.position.value.x == pytest.approx(0.2 + 10 * 0.2, abs=1e-6)  # horizontal still extrapolated


def test_vertical_uncertainty_is_unbounded_while_falling_and_bounded_with_a_fall_fact():
    rig = make_rig()
    for t in range(4):
        rig.feed(t, f3=f3((0.0, 80.0 - 1.5 * t, 0.0)))  # a boat drop / fall
    v = rig.feed(5)
    assert v.extras[VERTICAL_UNCERTAINTY_EXTRA].status is ReadingStatus.UNKNOWN
    assert v.position.status is ReadingStatus.LOW_CONFIDENCE and "y unbounded" in v.position.detail
    # standing still: bounded within the extrapolation horizon, unbounded past it
    still = make_rig()
    for t in range(4):
        still.feed(t, f3=f3((0.0, 64.0, 0.0)))
    v = still.feed(8)
    assert v.extras[VERTICAL_UNCERTAINTY_EXTRA].value == 0.0 and v.position.status is ReadingStatus.OK
    v = still.feed(3 + 11)
    assert v.extras[VERTICAL_UNCERTAINTY_EXTRA].status is ReadingStatus.UNKNOWN
    # with a fall-speed fact the bound is r_fix + v_fall * dt
    core = FactBase.load_core()
    facts = FactBase([*(core.get(i) for i in core.ids()), _speed_fact("movement.terminal_fall_speed", 78.4)])
    fall = make_rig(facts=facts)
    for t in range(4):
        fall.feed(t, f3=f3((0.0, 80.0 - 1.5 * t, 0.0)))
    v = fall.feed(5)
    assert v.extras[VERTICAL_UNCERTAINTY_EXTRA].value == pytest.approx(78.4 / TICKS_PER_SECOND * 2, abs=1e-3)
    assert fall.wm.diagnostics()["vertical_speed_fact_ids"] == ["movement.terminal_fall_speed"]


def test_held_dimension_goes_stale_and_decays_without_f3():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), Dimension.NETHER))
    v = rig.feed(60)
    assert v.dimension.status is ReadingStatus.OK
    v1 = rig.feed(61)
    assert v1.dimension.status is ReadingStatus.STALE and v1.dimension.value is Dimension.NETHER
    v2 = rig.feed(661)
    assert v2.dimension.confidence == pytest.approx(v1.dimension.confidence * 0.5, rel=0.01)
    v3 = rig.feed(6001)
    assert v3.dimension.status is ReadingStatus.UNKNOWN
