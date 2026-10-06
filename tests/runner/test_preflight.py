"""Ruleset preflight: the practice-mod scan and sentinel (child processes), the F3 watch."""

import json
import subprocess
import zipfile
from pathlib import Path

import pytest

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.events import EventBus, MemorySink, RulesetViolationAttempt
from rsg.core.observation import F3Readout, ObsChannel, Observation, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.runner.preflight import (
    PRACTICE_ANNOUNCE_TAG,
    PracticeAnnouncementWatch,
    RulesetSentinel,
    certify_world,
    forbidden_roots,
    practice_preflight,
    require_game_dir,
)

GAME_MARKER = "rsg-practice.marker.json"
SENTINEL = "rsg-ruleset-run.lock"


def settings_for(game: Path | None, tmp: Path) -> Settings:
    env = {"RSG__PATHS__RUNS_DIR": str(tmp / "runs"), "RSG__PATHS__EVAL_SINK_DIR": str(tmp / "sink")}
    if game is not None:
        env["RSG__PATHS__MINECRAFT_DIR"] = str(game)
    return Settings.load(env=env)


def test_game_dir_is_required(tmp_path):
    with pytest.raises(NotConfigured) as ei:
        require_game_dir(settings_for(None, tmp_path))
    assert ei.value.component == "guards.game_dir"
    with pytest.raises(NotConfigured):
        practice_preflight(settings_for(None, tmp_path))


def test_clean_game_dir_passes_the_child_scan(tmp_path):
    game = tmp_path / "game"
    (game / "mods").mkdir(parents=True)
    res = practice_preflight(settings_for(game, tmp_path))
    assert res.clean and res.exit_code == 0
    assert res.report["clean"] is True


def test_marker_file_refuses_the_run(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    (game / GAME_MARKER).write_text(json.dumps({"schema": "x"}))
    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    with pytest.raises(RulesetViolation) as ei:
        practice_preflight(settings_for(game, tmp_path), bus=bus)
    assert "game_marker" in str(ei.value)
    assert sink.of(RulesetViolationAttempt)


def test_mod_jar_is_found_even_renamed(tmp_path):
    game = tmp_path / "game"
    mods = game / "mods"
    mods.mkdir(parents=True)
    with zipfile.ZipFile(mods / "innocent.jar", "w") as zf:
        zf.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": "rsg-practice", "version": "0.1.0"}))
    with pytest.raises(RulesetViolation) as ei:
        practice_preflight(settings_for(game, tmp_path))
    assert "mod_jar" in str(ei.value)


def test_window_title_announcement_refuses(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    with pytest.raises(RulesetViolation):
        practice_preflight(settings_for(game, tmp_path), window_titles=["Minecraft* 1.16.1 - Singleplayer | RSG PRACTICE"])


@pytest.mark.parametrize("code,needle", [(2, "bad game directory"), (5, "exit code 5")])
def test_scan_failures_refuse(tmp_path, code, needle):
    game = tmp_path / "game"
    game.mkdir()

    def fake(cmd, **kw):
        assert cmd[1:3] == ["-m", "rsg.practice.detect"]
        return subprocess.CompletedProcess(cmd, code, stdout="", stderr="boom")

    with pytest.raises(RulesetViolation) as ei:
        practice_preflight(settings_for(game, tmp_path), run=fake)
    assert needle in str(ei.value)


def test_sentinel_lock_created_and_removed_by_child_processes(tmp_path):
    game = tmp_path / "game"
    game.mkdir()
    s = RulesetSentinel(game, "run-7")
    s.create()
    doc = json.loads((game / SENTINEL).read_text())
    assert doc["run_id"] == "run-7"
    with pytest.raises(RulesetViolation):
        RulesetSentinel(game, "run-8").create()  # another run owns the instance
    assert s.remove() is True
    assert not (game / SENTINEL).exists()
    assert s.remove() is False


def test_world_certification(tmp_path):
    world = tmp_path / "w"
    (world / "data").mkdir(parents=True)
    (world / "level.dat").write_bytes(b"\0")
    assert certify_world(world).clean
    (world / "data" / "rsg_practice.json").write_text("{}")
    with pytest.raises(RulesetViolation):
        certify_world(world)


def test_forbidden_roots_include_the_game_dir_and_the_eval_sink(tmp_path):
    game = tmp_path / "game"
    roots = forbidden_roots(settings_for(game, tmp_path))
    assert game in roots and tmp_path / "sink" in roots


def _obs(lines: tuple[str, ...]) -> Observation:
    st = Stamp(tick=1, wall=0.05)
    return Observation(frame_id=1, stamp=st, body_kind="pixel", readings={ObsChannel.F3: Reading.ok(F3Readout(raw_lines=lines), provenance=Provenance.PIXEL_OVERLAY, stamp=st, source="t")})


def test_f3_announcement_stops_the_run_once():
    bus = EventBus()
    sink = MemorySink()
    bus.add_sink(sink)
    stopped: list[str] = []
    watch = PracticeAnnouncementWatch(bus, stopped.append)
    watch(_obs(("Minecraft 1.16.1 (1.16.1/vanilla)", "XYZ: 1 / 2 / 3")))
    assert not stopped
    watch(_obs(("Minecraft 1.16.1", f"{PRACTICE_ANNOUNCE_TAG} 0.1.0 dev_mode")))
    watch(_obs((f"{PRACTICE_ANNOUNCE_TAG} 0.1.0",)))
    assert len(stopped) == 1 and "practice mod" in stopped[0]
    assert len(sink.of(RulesetViolationAttempt)) == 1


def test_announce_tag_matches_the_practice_protocol():
    from rsg.practice.protocol import ANNOUNCE_TAG

    assert PRACTICE_ANNOUNCE_TAG == ANNOUNCE_TAG


@pytest.mark.parametrize("exc", [subprocess.TimeoutExpired(["python"], 30.0), FileNotFoundError("no python")])
def test_sentinel_child_failure_refuses_the_start(tmp_path, exc):
    def run(*a, **kw):
        raise exc

    s = RulesetSentinel(tmp_path, "r1", run=run)
    with pytest.raises(RulesetViolation) as ei:
        s.create()
    assert "sentinel could not be created" in str(ei.value)
    assert s.created is False and s.remove() is False
