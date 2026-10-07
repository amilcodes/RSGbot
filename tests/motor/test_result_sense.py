"""MotorResult -> Outcome mapping never upgrades a result; Snapshot never invents values."""

import pytest
from pydantic import ValidationError

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.items import SlotReading
from rsg.core.observation import F3Readout, HudState, ObsChannel, Observation, Reading
from rsg.core.outcome import Issuer, OutcomeStatus, SkillCall
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Facing, Vec3
from rsg.motor.result import MotorResult
from rsg.motor.sense import FOV_EXTRA_KEY, Snapshot, keep

CALL = SkillCall(skill="motor.test", tick_budget=10, issued_by=Issuer.TEST, stage_epoch=0)
ST = Stamp(tick=5, wall=1.0)


def ev(prov=Provenance.PIXEL_OVERLAY):
    return Evidence(kind=EvidenceKind.READING, provenance=prov, stamp=ST, source="t", summary="s")


def test_success_needs_observational_evidence():
    assert MotorResult.success([ev()]).to_outcome(CALL).status is OutcomeStatus.SUCCEEDED
    assert MotorResult.success([]).to_outcome(CALL).status is OutcomeStatus.UNVERIFIED
    derived = MotorResult.success([ev(Provenance.DEAD_RECKONED)])
    assert not derived.verified
    assert derived.to_outcome(CALL).status is OutcomeStatus.UNVERIFIED


def test_partial_failures_and_special_reasons():
    p = MotorResult.failure("motor.drop_ahead", "x", evidence=[ev()], partial=True).to_outcome(CALL)
    assert p.status is OutcomeStatus.PARTIAL and p.reason == "motor.drop_ahead"
    p2 = MotorResult.failure("motor.drop_ahead", "x", partial=True).to_outcome(CALL)
    assert p2.status is OutcomeStatus.FAILED  # partial without evidence is just a failure
    assert MotorResult.failure("core.cancelled").to_outcome(CALL).status is OutcomeStatus.CANCELLED
    assert MotorResult.failure("core.not_configured").to_outcome(CALL).status is OutcomeStatus.UNAVAILABLE
    f = MotorResult.failure("motor.cell_refilled", data={"retryable": True}).to_outcome(CALL)
    assert f.status is OutcomeStatus.FAILED and f.retryable


def test_sim_evidence_is_never_credited_in_a_ruleset_run():
    o = MotorResult.success([ev(Provenance.SIM)]).to_outcome(CALL)
    assert o.status is OutcomeStatus.SUCCEEDED
    assert o.credited_in(RunMode.OFFLINE_SIM)
    assert not o.credited_in(RunMode.RULESET_PAUSE)
    assert MotorResult.success([ev()]).to_outcome(CALL).credited_in(RunMode.RULESET_PAUSE)


def test_reason_codes_must_be_registered():
    with pytest.raises(ValidationError):
        MotorResult.failure("motor.no_such_reason")


def _obs(f3=None, hud=None, f3_status="ok", conf=1.0, extras=None):
    readings = {}
    if f3 is not None:
        readings[ObsChannel.F3] = Reading.ok(f3, provenance=Provenance.PIXEL_OVERLAY, stamp=ST, source="f3", confidence=conf)
    elif f3_status == "unknown":
        readings[ObsChannel.F3] = Reading.unknown(provenance=Provenance.PIXEL_OVERLAY, stamp=ST, source="f3")
    if hud is not None:
        readings[ObsChannel.HUD] = Reading.ok(hud, provenance=Provenance.PIXEL_HUD, stamp=ST, source="hud")
    return Observation(frame_id=None, stamp=ST, body_kind="pixel", readings=readings, extras=extras or {})


def test_snapshot_accessors_and_unknowns():
    f3 = F3Readout(xyz=Vec3(1.5, 64.0, -2.5), facing=Facing(10, 20), targeted_block=BlockPos(1, 63, -1), targeted_block_id="minecraft:stone")
    s = Snapshot(_obs(f3=f3))
    assert s.position == Vec3(1.5, 64.0, -2.5) and s.facing == Facing(10, 20)
    assert s.block == BlockPos(1, 64, -3)
    assert s.targeted_block == BlockPos(1, 63, -1) and s.targeted_block_id == "minecraft:stone"
    assert s.hud is None and s.health is None and s.hotbar is None and s.held_item() is None
    assert s.detections is None and s.hazards_of() == [] and s.fov() is None
    unknown = Snapshot(_obs(f3_status="unknown"))
    assert unknown.position is None and unknown.f3_evidence("x") is None


def test_confidence_floor_hides_low_confidence_readings():
    f3 = F3Readout(xyz=Vec3(0, 0, 0))
    assert Snapshot(_obs(f3=f3, conf=0.5), min_confidence=0.8).position is None
    assert Snapshot(_obs(f3=f3, conf=0.9), min_confidence=0.8).position is not None


def test_hotbar_counts_and_unknown_slots():
    hot = tuple([SlotReading.of("minecraft:cobblestone", 20), SlotReading.of("minecraft:cobblestone", 5)] + [SlotReading.empty()] * 7)
    s = Snapshot(_obs(hud=HudState(hotbar=hot, selected_slot=1)))
    assert s.hotbar_count("minecraft:cobblestone") == 25
    assert s.held_item() == "minecraft:cobblestone" and s.hotbar_index_of("minecraft:cobblestone") == 0
    hot2 = hot[:8] + (SlotReading.unknown(),)
    assert Snapshot(_obs(hud=HudState(hotbar=hot2, selected_slot=0))).hotbar_count("minecraft:cobblestone") is None


def test_evidence_keeps_the_readings_provenance():
    s = Snapshot(_obs(f3=F3Readout(xyz=Vec3(0, 64, 0)), hud=HudState(health=20.0)))
    e = s.f3_evidence("pos")
    assert e.provenance is Provenance.PIXEL_OVERLAY and e.source == "f3" and e.stamp == ST
    assert s.hud_evidence("hp").provenance is Provenance.PIXEL_HUD
    assert keep([e, None]) == [e]


def test_fov_extra():
    r = Reading.ok(30.0, provenance=Provenance.PIXEL_GUI, stamp=ST, source="settings")
    assert Snapshot(_obs(extras={FOV_EXTRA_KEY: r})).fov() == 30.0


def test_an_empty_targeted_fluid_is_no_fluid():
    """Live S1 2026-10-06: the 1.16.1 overlay prints 'Targeted Fluid: x, y, z minecraft:empty' for
    any block; read as a fluid it made every solid cell probe FLUID, so staircase steps were never
    cleared and stone around the feet was never found."""
    cell = BlockPos(-193, 63, 63)
    empty = F3Readout(xyz=Vec3(-192.5, 64.0, 65.5), targeted_block=cell, targeted_block_id="minecraft:grass_block", targeted_fluid=cell, targeted_fluid_id="minecraft:empty")
    assert Snapshot(_obs(f3=empty)).targeted_fluid is None
    water = empty.model_copy(update={"targeted_fluid_id": "minecraft:water"})
    assert Snapshot(_obs(f3=water)).targeted_fluid == (cell, "minecraft:water")
