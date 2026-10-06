"""Acceptance test 1: with every external dependency unconfigured the run ends NOT_CONFIGURED,
credits no milestone and says what to set (``NotConfiguredEncountered``).

Three depths:

* ``rsg run`` in a child process with nothing configured at all (no game directory: the
  guards cannot even be installed);
* ``rsg run`` in a child process with only the game directory: the practice scan, the
  sentinel, the process guards, the manifest and the evaluator child all run, then the
  PixelBody cannot be built (no OS permissions / client jar / window);
* the full upper stack in-process over a body whose every perception channel and every input
  raise ``NotConfigured`` (what PixelBody's sources and actuator do without the jar, weights
  and permissions), with the Anthropic strategist and the Jev arbiter selected but unconfigured.
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody
from rsg.core.bodylock import BodyLock
from rsg.core.clock import GameClock, PauseController, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus, MemorySink, MilestoneReached, NotConfiguredEncountered
from rsg.core.latency import LatencyMonitor
from rsg.core.observation import ObsChannel, Reading
from rsg.core.provenance import Provenance
from rsg.core.records import AttemptOutcome, AttemptRecord, RunManifest
from rsg.core.ruleset import Ruleset, TimingTier
from rsg.knowledge import KnowledgeBase
from rsg.runner.stack import StackConfig, build_upper_stack
from rsg.supervisor import ExecutiveConfig, SupervisorConfig


def _env(tmp: Path, **extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("RSG") and k not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "TYPESAFE_API_KEY")}
    env.update(
        {
            "RSG_CONFIG": str(tmp / "absent.yaml"),
            "RSG__PATHS__RUNS_DIR": str(tmp / "runs"),
            "RSG__PATHS__LESSONS_DIR": str(tmp / "lessons"),
            "RSG__PATHS__CALIBRATION_DIR": str(tmp / "calibration"),
            "RSG__PATHS__EVAL_SINK_DIR": str(tmp / "sink"),
        }
    )
    env.update(extra)
    return env


def _events(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def test_ruleset_run_with_nothing_configured(tmp_path):
    r = subprocess.run([sys.executable, "-m", "rsg", "run", "--mode", "ruleset", "--body", "pixel", "--run-id", "nc-1"], env=_env(tmp_path), capture_output=True, text=True, timeout=300)
    assert r.returncode == 4, r.stdout + r.stderr
    run = tmp_path / "runs" / "nc-1"
    att = AttemptRecord.model_validate_json((run / "attempt.json").read_text())
    assert att.outcome is AttemptOutcome.NOT_CONFIGURED
    assert att.splits == () and att.deaths == () and att.seed is None
    assert any(nc.startswith("guards.game_dir") for nc in att.not_configured)
    kinds = [e["kind"] for e in _events(run / "events.jsonl")]
    assert "not_configured" in kinds and kinds[-1] == "run_ended" and "milestone_reached" not in kinds


def test_ruleset_run_with_only_the_game_directory(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    r = subprocess.run(
        [sys.executable, "-m", "rsg", "run", "--mode", "ruleset", "--body", "pixel", "--run-id", "nc-2"],
        env=_env(tmp_path, RSG__PATHS__MINECRAFT_DIR=str(game)),
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert r.returncode == 4, r.stdout + r.stderr
    run = tmp_path / "runs" / "nc-2"
    att = AttemptRecord.model_validate_json((run / "attempt.json").read_text())
    assert att.outcome is AttemptOutcome.NOT_CONFIGURED and att.splits == ()
    assert att.not_configured  # the body says which permission / jar / window is missing
    man = RunManifest.model_validate_json((run / "manifest.json").read_text())
    assert man.guards["locked"] is True and str(game) in man.guards["fs_guard_roots"]
    assert "rsg.bodies.state" in man.guards["import_guard"]
    assert man.ruleset_hash and man.source_hash and man.config_hash
    assert "Ruleset hash:" in (run / "RULESET.md").read_text()
    assert not (game / "rsg-ruleset-run.lock").exists()  # the sentinel was removed after the run
    kinds = [e["kind"] for e in _events(run / "events.jsonl")]
    assert kinds[0] == "run_started" and "not_configured" in kinds and "milestone_reached" not in kinds


# --- the full upper stack, in process ----------------------------------------------------------------------------


class _Unconfigured:
    """An observation source whose dependency (jar, weights, permissions) is missing."""

    def __init__(self, channel: ObsChannel) -> None:
        self.channel = channel
        self.provenance = Provenance.PIXEL_OVERLAY
        self.source_id = f"unconfigured.{channel.value}"

    async def read(self, frame: Any, stamp: Any) -> Reading[Any]:
        raise NotConfigured("assets.client_jar", "set paths.client_jar_path", config_key="paths.client_jar_path")


class _UnconfiguredActuator:
    """Every input raises NotConfigured (no Accessibility permission / no game window)."""

    def __getattr__(self, name: str) -> Any:
        async def refuse(*a: Any, **kw: Any) -> Any:
            raise NotConfigured("shell.os_permissions", "grant Accessibility and Screen Recording", config_key=None)

        return refuse

    async def query_paused(self) -> bool | None:
        return None


async def test_full_stack_with_every_dependency_unconfigured(tmp_path):
    settings = Settings.load(
        env={
            "RSG__PATHS__LESSONS_DIR": str(tmp_path / "lessons"),
            "RSG__MODELS__ARBITER": "jev",
            "RSG__MODELS__STRATEGIST_PROVIDER": "anthropic",
        }
    )
    ruleset = Ruleset.ruleset_run(TimingTier.PAUSE, run_id="nc-stack")
    bus = EventBus(run_id="nc-stack")
    sink = MemorySink()
    bus.add_sink(sink)
    clock = GameClock()
    channels = [c for c in ObsChannel if c is not ObsChannel.AUDIO]
    caps = BodyCapabilities(kind=BodyKind.PIXEL, channels=frozenset(channels), has_frames=False, can_pause=True, pause_variants=frozenset({PauseVariant.ESC_MENU}))
    body = ComposedBody(kind=BodyKind.PIXEL, capabilities=caps, actuator=_UnconfiguredActuator(), sources=[_Unconfigured(c) for c in channels], clock=clock)
    clock.start()
    pause = PauseController(ruleset, clock, body, publish=bus.publish)
    kb = KnowledgeBase.load(settings, ruleset=ruleset)
    cfg = StackConfig(
        supervisor=SupervisorConfig(executive=ExecutiveConfig(idle_sleep_s=0.0, view_timeout_s=0.0, monitor_poll_s=0.005, not_configured_after=5)),
        pump_mode="pull",
        record_lessons=False,
    )
    stack = build_upper_stack(settings=settings, ruleset=ruleset, clock=clock, bus=bus, body=body, pause=pause, lock=BodyLock(body, publish=bus.publish), knowledge=kb, latency=LatencyMonitor(), config=cfg)
    result = await stack.run(max_steps=400)
    assert result.outcome is AttemptOutcome.NOT_CONFIGURED, result
    assert stack.supervisor.milestones.snapshot().records == ()
    assert not sink.of(MilestoneReached)
    components = {e.component for e in sink.of(NotConfiguredEncountered)}
    assert "strategist.anthropic" in components  # the strategist answers UNAVAILABLE, never a canned plan
    assert "arbiter.jev" in components  # the coded scheduler decided instead
    assert stack.arbiter is stack.coded
    view = stack.world_model.latest()
    assert view.position.value_or_none() is None and not view.inventory.known  # unknown stays unknown
