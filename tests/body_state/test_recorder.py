"""Teacher episode recording in the M21 episode format, over a full (privileged) FakeBridge session."""

import asyncio

import numpy as np
import pytest

from rsg.core.body import KeyState, MouseButton
from rsg.core.observation import Frame
from rsg.core.ruleset import Channel
from rsg.bodies.state.recorder import EPISODE_SCHEMA, TeacherRecorder, read_teacher_episode, teacher_state
from rsg.bodies.state.testing import connected_state_body

W, H = 1280, 720  # the session camera of Settings(); mirror frames must match it


class FrameStub:
    def __init__(self) -> None:
        self.n = 0

    async def grab(self) -> Frame:
        self.n += 1
        return Frame(frame_id=self.n, pixels=np.full((H, W, 3), self.n % 255, dtype=np.uint8), wall=float(self.n))


async def _recorded_episode(tmp_path):
    h = await connected_state_body(teacher=True)
    rec = TeacherRecorder(h.ruleset.require(Channel.TEACHER_LABELS), root=tmp_path, episode_id="ep1", geometry=h.parts.geometry)
    rec.attach(h.parts.client, h.parts.actuator)
    rec.begin_segment("gui")
    await h.body.look(90.0, 0.0)
    await h.body.move(KeyState(forward=True, sprint=True), 4)
    await h.body.look(0.0, 89.0)
    await h.body.attack(8)
    await h.body.select_slot(1)
    await h.body.open_inventory()
    await h.body.gui_click(36, MouseButton.LEFT, False)
    await h.body.close_screen()
    rec.end_segment("gui")
    stop = asyncio.Event()
    frames = FrameStub()
    pump = asyncio.create_task(rec.pump_frames(frames, stop, period_s=0.001))
    await asyncio.sleep(0.01)
    stop.set()
    await pump
    await h.body.wait_ticks(2)  # the next snapshots attach the kept frame
    rec.close(outcome="test")
    return h, rec


async def test_records_m21_layout_actions_camera_cursor_and_teacher_state(tmp_path):
    h, rec = await _recorded_episode(tmp_path)
    ep = read_teacher_episode(tmp_path / "ep1")
    m = ep.manifest
    assert m["schema"] == EPISODE_SCHEMA and m["complete"] and m["n_steps"] == len(ep.steps)
    assert m["source"] == "teacher_los" and m["run_mode"] == "teacher" and m["teacher"]["los_restricted"]
    assert m["camera"] == {"width": W, "height": H, "vfov_deg": 110.0, "gui_scale": 2}  # the profile default FOV (Quake Pro)
    assert "/spectate" in m["notes"]
    assert [s["index"] for s in ep.steps] == list(range(len(ep.steps)))
    assert all(s["executed"] == s["target"] and s["executed_by"] == "teacher" for s in ep.steps)
    names = [a["name"] for a in ep.actions]
    assert names[:8] == ["look", "move", "look", "attack", "select_slot", "open_inventory", "gui_click", "close_screen"]
    moving = [s for s in ep.steps if s["executed"]["keys"]["forward"]]
    assert len(moving) >= 3 and all(s["executed"]["keys"]["sprint"] for s in moving)
    digging = [s for s in ep.steps if s["executed"]["keys"]["attack"]]
    assert len(digging) >= 7, "a timed attack shows the held button on every step it lasts"
    assert sum(s["executed"]["camera"][0] for s in ep.steps) == pytest.approx(-180.0)  # F3 yaw 180 -> 90 -> 0
    assert sum(s["executed"]["camera"][1] for s in ep.steps) == pytest.approx(89.0)
    assert any(s["executed"]["hotbar"] == 1 for s in ep.steps)
    assert any(s["executed"]["inventory"] for s in ep.steps)
    gui = [s for s in ep.steps if s["executed"]["cursor_px"] is not None]
    assert gui and any(s["cursor_path"] for s in gui)
    assert m["segments"] and m["segments"][0]["tag"] == "gui"
    # privileged teacher state is kept apart, with the ids the LOS filter let through
    assert ep.teacher and ep.labels == []
    first = ep.teacher[0]["state"]
    assert first["provenance"] == "privileged" and not first["los_filtered"]
    assert any(e["type_id"] == "minecraft:zombie" for e in first["entities"])
    assert 2 not in first["extras"]["rsg.state.los_entity_ids"]  # the zombie is hidden from the student
    framed = [s for s in ep.steps if s["frame"] is not None]
    assert framed and (tmp_path / "ep1" / framed[0]["frame"]["file"]).is_file()
    assert ep.recording["outcome"] == "test" and ep.recording["counts"]["actions"] == len(ep.actions)
    assert h.parts.actuator.observers == []


async def test_episode_round_trips_through_the_m21_reader(tmp_path):
    episodes = pytest.importorskip("rsg.training.episodes")
    await _recorded_episode(tmp_path)
    reader = episodes.EpisodeReader(tmp_path / "ep1")
    assert reader.validate() == []
    steps = reader.steps()
    assert len(steps) == reader.manifest.n_steps > 0
    assert reader.manifest.source.value == "teacher_los"
    states = reader.teacher_states()
    assert states and next(iter(states.values())).provenance.value == "privileged"
    samples = list(reader.student_samples(history=2))
    assert len(samples) == len(steps)
    assert not hasattr(samples[0], "teacher")  # the student loader never opens teacher.jsonl
    framed = [s for s in steps if s.frame is not None]
    assert framed and reader.frame(framed[0], verify=True).shape == (H, W, 3)


async def test_an_unclosed_episode_has_no_manifest_and_is_refused(tmp_path):
    h = await connected_state_body(teacher=True)
    rec = TeacherRecorder(h.ruleset.require(Channel.TEACHER_LABELS), root=tmp_path, episode_id="cut")
    rec.attach(h.parts.client)
    await h.body.wait_ticks(3)
    with pytest.raises(ValueError):
        read_teacher_episode(rec.dir)


async def test_label_and_frame_subsampling_and_wrong_size_frames(tmp_path):
    h = await connected_state_body(teacher=True)
    rec = TeacherRecorder(h.ruleset.require(Channel.TEACHER_LABELS), root=tmp_path, label_every=3, frame_every=2)
    rec.attach(h.parts.client)
    kept = []
    for i in range(4):
        kept.append(rec.record_frame(Frame(frame_id=i, pixels=np.zeros((H, W, 3), np.uint8), wall=0.0)))
        await h.body.wait_ticks(1)
    rec.record_frame(Frame(frame_id=99, pixels=np.zeros((4, 4, 3), np.uint8), wall=0.0))
    await h.body.wait_ticks(6)
    rec.close()
    ep = read_teacher_episode(rec.dir)
    assert kept == [True, False, True, False]
    assert len(ep.teacher) == pytest.approx(len(ep.steps) / 3, abs=1)
    assert [s["frame"]["frame_id"] for s in ep.steps if s["frame"]] == [0, 2]
    assert ep.recording["counts"]["frames_wrong_size"] == 1


async def test_los_session_teacher_state_is_state_los_and_filtered():
    h = await connected_state_body()
    state = teacher_state(h.parts.client.latest)
    assert state["provenance"] == "state_los" and state["los_filtered"]
    assert {e["type_id"] for e in state["entities"]} == {"minecraft:cow"}


def test_reader_rejects_other_formats(tmp_path):
    (tmp_path / "manifest.json").write_text('{"schema": "other@1", "episode_id": "x"}')
    with pytest.raises(ValueError):
        read_teacher_episode(tmp_path)
