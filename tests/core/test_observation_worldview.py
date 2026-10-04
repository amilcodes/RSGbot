import pytest
from pydantic import ValidationError

from rsg.core.errors import PrivilegedChannelForbidden
from rsg.core.items import SlotReading
from rsg.core.observation import (
    CHANNEL_PAYLOAD,
    F3Readout,
    HudState,
    ObsChannel,
    Observation,
    Reading,
    ReadingStatus,
)
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view, ok
from rsg.core.units import Dimension, Vec3
from rsg.core.worldview import READING_FIELDS, WorldView


def test_reading_status_value_consistency():
    with pytest.raises(ValidationError):
        Reading[int](value=None, status=ReadingStatus.OK, confidence=1.0, provenance=Provenance.SIM, stamp=Stamp(), source="x")
    with pytest.raises(ValidationError):
        Reading[int](value=3, status=ReadingStatus.UNKNOWN, confidence=0.0, provenance=Provenance.SIM, stamp=Stamp(), source="x")
    r = Reading.unknown(provenance=Provenance.PIXEL_HUD, stamp=Stamp(), source="hud")
    assert not r.known and r.value_or_none() is None


def test_unknown_is_never_a_default_value():
    view = WorldView.unavailable(RunMode.RULESET_PAUSE)
    assert view.health() is None
    assert view.hunger() is None
    assert view.item_count("minecraft:ender_pearl") is None  # not 0
    assert view.in_dimension(Dimension.NETHER) is None
    assert view.inventory.known is False
    for name in READING_FIELDS:
        assert getattr(view, name).status is ReadingStatus.UNAVAILABLE


def test_worldview_refuses_privileged_fields_in_ruleset_modes():
    priv = Reading.ok(Vec3(0, 64, 0), provenance=Provenance.PRIVILEGED, stamp=Stamp(), source="teacher")
    for mode in (RunMode.RULESET_PAUSE, RunMode.RULESET_REALTIME, RunMode.REHEARSAL):
        with pytest.raises(PrivilegedChannelForbidden):
            WorldView.unavailable(mode).evolve(position=priv)
    state = Reading.ok(Vec3(0, 64, 0), provenance=Provenance.STATE_LOS, stamp=Stamp(), source="state")
    with pytest.raises(PrivilegedChannelForbidden):
        WorldView.unavailable(RunMode.RULESET_PAUSE).evolve(position=state)
    assert WorldView.unavailable(RunMode.REHEARSAL).evolve(position=state).position.known
    assert WorldView.unavailable(RunMode.TEACHER).evolve(position=priv).position.known
    with pytest.raises(PrivilegedChannelForbidden):
        WorldView.unavailable(RunMode.RULESET_PAUSE).evolve(extras={"teacher.label": priv})


def test_worldview_pixel_fields_and_helpers():
    hud = HudState(health=14.0, hunger=17, hotbar=tuple(SlotReading.empty() for _ in range(9)))
    view = make_view(
        RunMode.RULESET_PAUSE,
        hud=ok(hud, Provenance.PIXEL_HUD),
        dimension=ok(Dimension.NETHER, Provenance.PIXEL_OVERLAY),
        f3=ok(F3Readout(entities_loaded=140, mob_counts={"monster": 70, "creature": 40}), Provenance.PIXEL_OVERLAY),
    )
    assert view.health() == 14.0 and view.hunger() == 17
    assert view.in_dimension(Dimension.NETHER) is True
    assert view.f3.value.bastion_signal() == 30
    with pytest.raises(ValidationError):
        HudState(hotbar=(SlotReading.empty(),) * 3)


def test_extras_must_be_namespaced():
    with pytest.raises(ValidationError):
        make_view(extras={"Bearing": ok(1.0)})
    v = make_view(extras={"nether.bastion_bearing": ok(12.5)})
    assert v.extra("nether.bastion_bearing").value == 12.5


def test_observation_accessors_and_payload_table():
    obs = Observation(frame_id=None, stamp=Stamp(), body_kind="sim", readings={ObsChannel.HUD: ok(HudState(health=20.0))})
    assert obs.hud.value.health == 20.0
    assert obs.f3.status is ReadingStatus.UNAVAILABLE
    assert set(CHANNEL_PAYLOAD) == set(ObsChannel)


def test_slot_reading_distinguishes_unknown_from_empty():
    assert SlotReading.unknown().state.value == "unknown"
    with pytest.raises(ValidationError):
        SlotReading(state="stack")  # type: ignore[arg-type]
