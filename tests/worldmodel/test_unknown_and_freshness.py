"""Unknown is never a default; per-channel freshness marks readings STALE, then drops them."""

from rsg.core.observation import HudState, ObsChannel, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.worldview import READING_FIELDS
from rsg.worldmodel import ChannelFreshness, FreshnessTracker, WorldModelConfig
from rsg.worldmodel.testing import hud, make_rig, stamp_at


def test_initial_view_is_explicitly_unavailable():
    rig = make_rig()
    v = rig.wm.latest()
    assert v.seq == 0
    for name in READING_FIELDS:
        assert getattr(v, name).value is None
    assert v.health() is None and v.hunger() is None
    assert v.inventory.known is False
    assert v.item_count("minecraft:ender_pearl") is None


def test_empty_observation_gives_unknowns_not_defaults():
    rig = make_rig()
    v = rig.feed(0)
    assert v.position.status is ReadingStatus.UNKNOWN and v.position.value is None
    assert v.dimension.value is None and v.facing.value is None
    assert v.health() is None
    assert v.item_count("minecraft:cobblestone") is None
    d = rig.wm.digest(v)
    assert d["position"]["xyz"] is None
    assert d["vitals"]["health"] is None
    assert d["inventory"]["items"] is None


def test_hud_is_carried_then_stale_then_dropped():
    rig = make_rig()
    rig.feed(0, hud=hud(health=15.0))
    v = rig.feed(5, unknown=[ObsChannel.HUD])  # within fresh_ticks (10)
    assert v.hud.status is ReadingStatus.OK and v.health() == 15.0
    assert v.hud.stamp.tick == 0  # original stamp: the age stays visible
    v = rig.feed(20, unknown=[ObsChannel.HUD])  # stale window (10..40]
    assert v.hud.status is ReadingStatus.STALE
    assert v.hud.confidence < 1.0
    assert v.health() == 15.0  # still a value, flagged stale
    assert v.health(min_confidence=0.9) is None
    v = rig.feed(41, unknown=[ObsChannel.HUD])
    assert v.hud.status is ReadingStatus.UNKNOWN and v.health() is None


def test_death_channel_is_never_carried_over():
    rig = make_rig()
    from rsg.worldmodel.testing import death

    rig.feed(0, death=death(dead=False))
    v = rig.feed(1)
    assert v.death.status is ReadingStatus.UNAVAILABLE


def test_old_reading_from_a_source_is_marked_stale():
    tracker = FreshnessTracker(WorldModelConfig(freshness={ObsChannel.HUD: ChannelFreshness(fresh_ticks=2, expire_ticks=5)}))
    old = Reading.ok(HudState(health=4.0), provenance=Provenance.SIM, stamp=stamp_at(0), source="t")
    out = tracker.fuse("hud", ObsChannel.HUD, old, stamp_at(4))
    assert out.status is ReadingStatus.STALE and out.value.health == 4.0
    # a stale reading is never re-held as good
    out2 = tracker.fuse("hud", ObsChannel.HUD, Reading.unknown(provenance=Provenance.SIM, stamp=stamp_at(5), source="t"), stamp_at(5))
    assert out2.status is ReadingStatus.UNKNOWN


def test_stale_status_from_source_passes_through():
    tracker = FreshnessTracker(WorldModelConfig())
    r = Reading(value=HudState(health=3.0), status=ReadingStatus.STALE, confidence=0.4, provenance=Provenance.SIM, stamp=stamp_at(0), source="t")
    assert tracker.fuse("hud", ObsChannel.HUD, r, stamp_at(0)) is r
