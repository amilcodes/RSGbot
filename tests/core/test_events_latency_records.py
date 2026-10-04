import json

import pytest

from rsg.core.clock import TimingSummary
from rsg.core.errors import RulesetViolation
from rsg.core.events import (
    EVENT_TYPES,
    EventBus,
    JsonlSink,
    LatencyAlarm,
    MemorySink,
    MilestoneReached,
    OptionSetOffered,
    event_from_record,
)
from rsg.core.latency import MAX_ACTION_CHUNK_TICKS, Layer, LatencyMonitor
from rsg.core.records import AttemptOutcome, AttemptRecord, canonical_hash, source_tree_hash
from rsg.core.registry import check_body_allowed
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier


def test_event_bus_sinks_and_round_trip(tmp_path):
    bus = EventBus(run_id="r1")
    mem = MemorySink()
    bus.add_sink(mem)
    bus.add_sink(JsonlSink(tmp_path / "events.jsonl"))
    seen = []
    bus.subscribe(seen.append, MilestoneReached)
    bus.publish(MilestoneReached(milestone_id="portal.lit", phase="portal", evidence_count=2))
    bus.publish(OptionSetOffered(view_seq=3, stage_epoch=1, offered=["survival.eat"], removed=[("x.y", "gate.z")]))
    assert len(mem.events) == 2 and len(seen) == 1
    assert mem.events[0].seq == 1 and mem.events[1].run_id == "r1"
    bus.close()
    lines = (tmp_path / "events.jsonl").read_text().strip().splitlines()
    back = event_from_record(json.loads(lines[1]))
    assert isinstance(back, OptionSetOffered) and back.removed == [("x.y", "gate.z")]
    assert {"run_started", "skill_finished", "pause_started", "directive_dropped", "death"} <= set(EVENT_TYPES)


async def test_async_handlers_are_scheduled():
    bus = EventBus()
    got = []

    async def handler(ev):
        got.append(ev.kind)

    bus.subscribe(handler)
    bus.publish(MilestoneReached(milestone_id="a.b", phase="portal", evidence_count=1))
    await bus.drain()
    assert got == ["milestone_reached"]


def test_latency_alarm_on_motor_over_200ms():
    bus = EventBus()
    mem = MemorySink()
    bus.add_sink(mem)
    mon = LatencyMonitor(publish=bus.publish)
    assert not mon.record(Layer.MOTOR_E2E, 90)
    assert mon.record(Layer.MOTOR_E2E, 250)
    assert mem.of(LatencyAlarm)[0].budget_ms == 200
    assert mon.percentile(Layer.MOTOR_E2E, 50) in (90, 250)
    assert sum(mon.histogram(Layer.MOTOR_E2E).values()) == 2
    assert mon.budgets.get(Layer.ARBITER).target_ms == 250
    assert mon.budgets.get(Layer.PERCEPTION).cadence_hz == (20.0, 20.0)
    assert MAX_ACTION_CHUNK_TICKS == 2


def test_source_tree_hash_changes_with_content(tmp_path):
    (tmp_path / "rsg").mkdir()
    f = tmp_path / "rsg" / "a.py"
    f.write_text("x = 1\n")
    h1 = source_tree_hash(tmp_path, include=("rsg",))
    assert h1 == source_tree_hash(tmp_path, include=("rsg",))
    f.write_text("x = 2\n")
    assert source_tree_hash(tmp_path, include=("rsg",)) != h1
    assert canonical_hash({"b": 1, "a": 2}) == canonical_hash({"a": 2, "b": 1})


def test_attempt_record_schema():
    timing = TimingSummary(
        igt_seconds=3600,
        igt_source="speedrunigt_record",
        rta_seconds=5400,
        pause_count=400,
        paused_seconds=1800,
        paused_by_reason={"think_strategist": 1500.0},
        retime_applies=False,
        retimed_igt_seconds=3600,
        igt_cap_minutes=90,
        over_cap=False,
    )
    rec = AttemptRecord(
        run_id="r1",
        regime="no_reset",
        timing_tier="pause",
        outcome=AttemptOutcome.COMPLETED,
        terminal_phase="dragon",
        timing=timing,
        source_hash="abc",
    )
    assert rec.seed is None  # the agent never knows the seed; the evaluator fills it post-run
    assert rec.resets == 0


def test_cli_body_policy_refuses_state_body_in_ruleset_runs():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE)
    check_body_allowed("pixel", rs)
    for kind in ("state", "sim", "hybrid"):
        with pytest.raises(RulesetViolation):
            check_body_allowed(kind, rs)
    check_body_allowed("state", Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT))
    check_body_allowed("sim", Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.TEST))
