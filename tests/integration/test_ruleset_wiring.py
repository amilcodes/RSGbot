"""``run_agent`` for a ruleset run, in process, with the external pieces replaced by recording
fakes (the practice scan, the sentinel child, the process guards, the evaluator children, the
PixelBody and its self-test): what the runner itself must guarantee.

* Ctrl-C / task cancellation: the body is stopped, the sentinel removed, the evaluator given
  its stop file, attempt.json and ``run_ended`` written, then the cancellation re-raised.
* The practice mod's announcement seen mid-run halts the run at once (the body preempted at
  OPERATOR priority) and is recorded as a ruleset violation, not as a refused start.
* A ``RulesetViolation`` raised during play is a violation of the attempt (exit 1); one
  raised before the first cycle is a refused start (exit 2).
* The evaluator is mandatory for a ruleset run: not started, or exiting at once, refuses the
  start (NOT_CONFIGURED when it said so).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.observation import F3Readout, ObsChannel, Reading
from rsg.core.provenance import Provenance
from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest
from rsg.core.testing import RecordingActuator, ScriptedSource, make_composed_body
from rsg.core.units import Dimension, Vec3
from rsg.runner import wiring
from rsg.runner.executive import HALT_OWNER
from rsg.runner.wiring import EXIT_ENDED, EXIT_NOT_CONFIGURED, EXIT_REFUSED, PRACTICE_VIOLATION, RunOptions, exit_code_for, run_agent


class FakeSentinel:
    instances: list["FakeSentinel"] = []

    def __init__(self, game_dir: Path, run_id: str) -> None:
        self.game_dir = Path(game_dir)
        self.run_id = run_id
        self.created = False
        self.removed = False
        FakeSentinel.instances.append(self)

    def create(self) -> None:
        self.created = True

    def remove(self) -> bool:
        self.removed = True
        self.created = False
        return True


class FakeEvaluator:
    instances: list["FakeEvaluator"] = []
    start_ok = True
    early: Exception | None = None

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.started = False
        self.stopped = False
        self.process: Any = None
        self.error: str | None = None
        self.exit_code: int | None = None
        self.command = ["python", "-m", "rsg.eval", "during"]
        FakeEvaluator.instances.append(self)

    @classmethod
    def for_run(cls, run_id: str, tier: Any, run_dir: Path, **kw: Any) -> "FakeEvaluator":
        return cls(run_id)

    def start(self) -> bool:
        if not self.start_ok:
            self.error = "OSError('no python')"
            return False
        self.started = True
        self.process = object()
        return True

    def early_exit_error(self) -> Exception | None:
        return self.early

    def stop(self, timeout_s: float = 30.0) -> int | None:
        self.stopped = True
        self.exit_code = 0
        return 0

    def status_note(self) -> str:
        return ""


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """Patch the external pieces; returns a dict the tests configure and inspect."""
    FakeSentinel.instances = []
    FakeEvaluator.instances = []
    FakeEvaluator.start_ok = True
    FakeEvaluator.early = None
    game = tmp_path / "game"
    game.mkdir()
    state: dict[str, Any] = {"practice_after": None, "captures": 0, "bodies": [], "body_stops": 0}

    def f3(frame: Any, stamp: Any) -> Reading[Any]:
        state["captures"] += 1
        lines: tuple[str, ...] = ("Minecraft 1.16.1",)
        after = state["practice_after"]
        if after is not None and state["captures"] > after:
            lines = (*lines, "RSG PRACTICE (scenario mode)")
        return Reading.ok(F3Readout(xyz=Vec3(0.5, 64.0, 0.5), dimension=Dimension.OVERWORLD, raw_lines=lines), provenance=Provenance.PIXEL_OVERLAY, stamp=stamp, source="test.f3")

    async def build_body(kind, settings, ruleset, clock, bus, options, facts, latency):  # noqa: ANN001
        body, act = make_composed_body(clock=clock, actuator=RecordingActuator(), sources=[ScriptedSource(ObsChannel.F3, fn=f3)])
        orig_stop = body.stop

        async def stop() -> None:
            state["body_stops"] += 1
            await orig_stop()

        body.stop = stop  # type: ignore[method-assign]
        state["bodies"].append((body, act))
        return body

    async def no_selftest(*a: Any, **kw: Any) -> dict[str, Any]:
        return {"ok": True}

    monkeypatch.setattr(wiring, "practice_preflight", lambda settings, bus=None: None)
    monkeypatch.setattr(wiring, "client_settings_preflight", lambda settings, bus=None: None)
    monkeypatch.setattr(wiring, "require_game_dir", lambda settings: game)
    monkeypatch.setattr(wiring, "RulesetSentinel", FakeSentinel)
    monkeypatch.setattr(wiring, "install_guards", lambda rs, settings: {"locked": True, "fake": True})
    monkeypatch.setattr(wiring, "EvaluatorProcess", FakeEvaluator)
    monkeypatch.setattr(wiring, "run_postrun", lambda cmd, **kw: (0, "verified"))
    monkeypatch.setattr(wiring, "_build_body", build_body)
    monkeypatch.setattr(wiring, "_pixel_selftest", no_selftest)
    monkeypatch.setattr(wiring, "EVALUATOR_GRACE_S", 0.0)
    settings = Settings.load(
        env={
            "RSG__PATHS__RUNS_DIR": str(tmp_path / "runs"),
            "RSG__PATHS__LESSONS_DIR": str(tmp_path / "lessons"),
            "RSG__PATHS__MINECRAFT_DIR": str(game),
            "RSG__MODELS__STRATEGIST_PROVIDER": "none",
        }
    )
    state["settings"] = settings
    state["runs"] = tmp_path / "runs"
    return state


def _events(run: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (run / "events.jsonl").read_text().splitlines() if line.strip()]


async def test_cancellation_still_runs_the_whole_cleanup(rig):
    task = asyncio.create_task(run_agent(RunOptions(mode="ruleset", body="pixel", run_id="cancel-1"), rig["settings"]))
    run = rig["runs"] / "cancel-1"
    for _ in range(400):  # until the executive is deciding
        await asyncio.sleep(0.02)
        if (run / "events.jsonl").exists() and "option_set_offered" in (run / "events.jsonl").read_text():
            break
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert rig["body_stops"] == 1  # every key released by ComposedBody.stop
    body, act = rig["bodies"][0]
    assert act.names()[-1] == "release_all"
    (sentinel,) = FakeSentinel.instances
    assert sentinel.removed and not sentinel.created
    (ev,) = FakeEvaluator.instances
    assert ev.started and ev.stopped
    att = AttemptRecord.model_validate_json((run / "attempt.json").read_text())
    assert att.outcome is AttemptOutcome.ABORTED_OPERATOR and "cancelled" in att.notes
    kinds = [e["kind"] for e in _events(run)]
    assert kinds[-1] == "run_ended"


async def test_practice_announcement_mid_run_halts_and_is_a_violation(rig):
    rig["practice_after"] = 30
    res = await asyncio.wait_for(run_agent(RunOptions(mode="ruleset", body="pixel", run_id="practice-1", max_steps=500), rig["settings"]), timeout=120)
    assert res.outcome is AttemptOutcome.ABORTED_OPERATOR
    assert PRACTICE_VIOLATION in res.detail and not res.refused
    assert exit_code_for(res) == EXIT_ENDED
    assert res.stack is not None and res.stack.executive.halted is not None
    events = _events(res.run_dir)
    assert any(e["kind"] == "ruleset_violation_attempt" for e in events)
    assert any(e["kind"] == "body_lock_changed" and e.get("owner") == HALT_OWNER for e in events)
    assert FakeSentinel.instances[0].removed and FakeEvaluator.instances[0].stopped
    assert res.postrun == (0, "verified")


async def test_a_violation_during_play_is_not_a_refused_start(rig, monkeypatch):
    orig = wiring.build_upper_stack

    def build(**kw: Any) -> Any:
        st = orig(**kw)
        run = st.run

        async def run_then_trip(*, max_steps: int | None = None, monitor: bool = True) -> Any:
            await run(max_steps=3, monitor=monitor)
            raise RulesetViolation("fs guard: the agent opened the game directory")

        st.run = run_then_trip  # type: ignore[method-assign]
        return st

    monkeypatch.setattr(wiring, "build_upper_stack", build)
    res = await asyncio.wait_for(run_agent(RunOptions(mode="ruleset", body="pixel", run_id="trip-1"), rig["settings"]), timeout=120)
    assert not res.refused and res.detail.startswith("ruleset violation during the run")
    assert exit_code_for(res) == EXIT_ENDED
    assert FakeSentinel.instances[0].removed


async def test_evaluator_that_cannot_start_refuses_the_ruleset_start(rig):
    FakeEvaluator.start_ok = False
    res = await run_agent(RunOptions(mode="ruleset", body="pixel", run_id="noeval-1"), rig["settings"])
    assert res.refused and exit_code_for(res) == EXIT_REFUSED
    assert "evaluator could not be started" in res.detail
    assert rig["bodies"] == []  # refused before the body was built
    assert FakeSentinel.instances[0].removed
    att = AttemptRecord.model_validate_json((res.run_dir / "attempt.json").read_text())
    assert "evaluator" in att.notes


async def test_evaluator_reporting_not_configured_ends_not_configured(rig):
    FakeEvaluator.early = NotConfigured("eval.during", "set eval.state_output_path")
    res = await run_agent(RunOptions(mode="ruleset", body="pixel", run_id="noeval-2"), rig["settings"])
    assert res.outcome is AttemptOutcome.NOT_CONFIGURED and exit_code_for(res) == EXIT_NOT_CONFIGURED
    assert any(nc.startswith("eval.during") for nc in res.attempt.not_configured)


async def test_manifest_records_the_evaluator_and_the_gate_tag_gaps(rig):
    res = await asyncio.wait_for(run_agent(RunOptions(mode="ruleset", body="pixel", run_id="man-1", max_steps=2), rig["settings"]), timeout=120)
    man = RunManifest.model_validate_json((res.run_dir / "manifest.json").read_text())
    assert "evaluator: during-run child started" in man.notes
    assert "sprint" in man.notes and "gate tags the run's skills never declare" in man.notes


@pytest.mark.parametrize("opts", [dict(install_guards=False), dict(evaluator=False)])
async def test_ruleset_runs_always_install_guards_and_the_evaluator(rig, opts):
    with pytest.raises(RulesetViolation):
        await run_agent(RunOptions(mode="ruleset", body="pixel", run_id="opt-1", **opts), rig["settings"])
    assert not (rig["runs"] / "opt-1").exists()
