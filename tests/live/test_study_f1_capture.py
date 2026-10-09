"""F1 incident capture (commander.incident_capture, OFF): one judge-only block read at the first failure-class event."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

from rsg.live.incident import IncidentCapture, failure_class, from_attempt, incident_capture_on, player_slots


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def state_blocks(self, **args):
        self.calls.append(args)
        return {"blocks": [{"pos": [1, 69, 2], "id": "minecraft:oak_log", "state": {"axis": "y"}}, {"pos": [1, 70, 2], "id": "minecraft:oak_leaves"}], "truncated": False, "unloaded_chunks": 0}


class FakeEvidence:
    def __init__(self) -> None:
        self.rows: dict[str, list] = {}

    def append_jsonl(self, name, row):
        self.rows.setdefault(name, []).append(json.loads(json.dumps(row)))


FAIL = SimpleNamespace(kind="skill_finished", skill="overworld.gather", status="failed", reason="core.timeout")
OK = SimpleNamespace(kind="skill_finished", skill="overworld.gather", status="succeeded", reason="core.ok")
PREEMPTED = SimpleNamespace(kind="skill_finished", skill="overworld.gather", status="cancelled", reason="core.preempted")
SAMPLE = SimpleNamespace(igt_ticks=1234, player={"pos": [0.7, 70.0, 0.3], "yaw": 10.0, "pitch": 5.0, "health": 18.0, "food": 17,
                                                 "inventory": [{"slot": 0, "item": "minecraft:wooden_axe", "count": 1, "damage": 7, "max_damage": 59},
                                                               {"slot": 12, "item": "minecraft:oak_log", "count": 3, "damage": 0, "max_damage": 0}],
                                                 "armor_slots": {"head": None}, "offhand": None})


def test_flag_off_makes_no_block_read():
    async def go():
        cap, cl, ev = IncidentCapture(False), FakeClient(), FakeEvidence()
        cap.note(FAIL)
        cap.note_death()
        assert not cap.due and await cap.capture(cl, SAMPLE, ev) is None
        assert cl.calls == [] and ev.rows == {} and cap.reads == 0

    import asyncio

    asyncio.run(go())
    assert incident_capture_on(None) is False and incident_capture_on({"incident_capture": True}) is True


async def test_one_read_at_the_first_failure_class_event():
    cap, cl, ev = IncidentCapture(True), FakeClient(), FakeEvidence()
    cap.note(OK)
    cap.note(PREEMPTED)  # an alarm's preemption is not a failure of the skill
    assert not cap.due
    cap.note(FAIL)
    assert cap.due
    row = await cap.capture(cl, SAMPLE, ev)
    assert cl.calls == [{"min": [-8, 62, -8], "max": [8, 78, 8], "limit": 16384}]
    assert row["event"]["detail"] == "overworld.gather failed core.timeout" and row["center"] == [0, 70, 0]
    assert row["blocks"][0] == {"pos": [1, 69, 2], "id": "minecraft:oak_log", "state": {"axis": "y"}}
    assert row["slots"] == [{"slot": "hotbar.0", "item": "minecraft:wooden_axe", "count": 1, "damage": 7}, {"slot": "main.3", "item": "minecraft:oak_log", "count": 3, "damage": None}]
    assert ev.rows["incident_blocks.jsonl"] == [row]
    cap.note(FAIL)
    assert await cap.capture(cl, SAMPLE, ev) is None and len(cl.calls) == 1  # once per attempt


def test_failure_classes_and_slots():
    assert failure_class(SimpleNamespace(kind="alarm_raised", alarm_id="alarm.falling", detail="falling 8 blocks")) == "alarm.falling: falling 8 blocks"
    assert failure_class(SimpleNamespace(kind="skill_finished", status="cancelled", reason="core.aborted", skill="x"))
    assert failure_class(SimpleNamespace(kind="arbiter_decided")) is None
    assert player_slots({"inventory": [{"slot": 40, "item": "minecraft:stone", "count": 1}], "offhand": {"item": "minecraft:shield", "count": 1, "damage": 2, "max_damage": 336}}) == [
        {"slot": "offhand", "item": "minecraft:shield", "count": 1, "damage": 2}]


def _harness():
    path = Path(__file__).with_name("test_segment_harness.py")
    spec = importlib.util.spec_from_file_location("_seg_harness_for_f1", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


async def _die_attempt(tmp_path: Path, commander: dict | None):
    import asyncio

    H = _harness()

    async def script(world, server):
        while server.active_scenario is None:
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.5)
        world.player["health"] = 0.0

    attempt, director, holder = await H._run_director(tmp_path, H._spec(), script=script, commander=commander)
    return attempt, director, holder["server"]


async def test_director_flag_off_reads_no_blocks(tmp_path):
    attempt, director, server = await _die_attempt(tmp_path, None)
    assert attempt["outcome"] == "failed" and attempt["failure_cause"] == "death"
    assert director.incident.enabled is False and director.incident.reads == 0
    assert not [r for r in server.requests if r[1] == "state.blocks"]
    assert not (Path(attempt["evidence_dir"]) / "incident_blocks.jsonl").exists()


async def test_director_flag_on_captures_once_and_from_attempt_uses_it(tmp_path):
    attempt, director, server = await _die_attempt(tmp_path, {"incident_capture": True})
    assert attempt["outcome"] == "failed" and director.incident.reads == 1
    assert len([r for r in server.requests if r[1] == "state.blocks"]) == 1
    d = Path(attempt["evidence_dir"])
    rows = [json.loads(x) for x in (d / "incident_blocks.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["event"]["kind"] in ("death", "skill_finished", "alarm_raised", "stall_detected", "loop_detected")
    fx = from_attempt(d, at_wall=0.0, fixture_id="captured_death")
    assert fx.terrain.source == "capture" and fx.fidelity["terrain"] == "recorded"


def test_a_director_built_without_init_has_a_disabled_capture_hook():
    """Evaluate gate 2026-10-08 [study-early]: the F1 hook made SegmentDirector._watch read ``self.incident``, which a
    director built with ``__new__`` (test_fov_verify, test_keep_goal, test_frozen_watchdog) did not have
    (AttributeError). The class default is a disabled hook: flags off, no capture state and no block read."""
    from rsg.live.director import SegmentDirector

    d = SegmentDirector.__new__(SegmentDirector)
    d.incident.note_death()
    assert d.incident.enabled is False and d.incident.due is False and d.incident.pending is None and d.incident.reads == 0
