"""Detection of the rsg-practice mod (jar, markers, announcements) and the ruleset sentinel."""

import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from rsg.core.errors import RulesetViolation
from rsg.practice import detect
from rsg.practice.detect import (
    EXIT_CLEAN,
    EXIT_PRACTICE_FOUND,
    EXIT_USAGE,
    FindingKind,
    RulesetSentinel,
    Severity,
    f3_announces_practice,
    inspect_jar,
    require_certifiable_world,
    require_no_practice_mod,
    scan_announcements,
    scan_game_dir,
    scan_world,
    title_announces_practice,
)

ROOT = Path(__file__).resolve().parents[2]
BUILT_JAR = ROOT / "mods" / "rsg-practice" / "build" / "libs" / "rsg-practice-0.1.0.jar"


def make_jar(path: Path, mod_id: str | None, extra: dict[str, str] | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        if mod_id is not None:
            zf.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": mod_id, "version": "1.0"}))
        for name, data in (extra or {}).items():
            zf.writestr(name, data)
    return path


def kinds(scan) -> set[FindingKind]:
    return {f.kind for f in scan.findings}


def test_clean_instance(tmp_path):
    make_jar(tmp_path / "mods" / "sodium.jar", "sodium")
    make_jar(tmp_path / "mods" / "speedrunigt.jar", "speedrunigt", {"me/x/Igt.class": "x"})
    (tmp_path / "saves" / "World").mkdir(parents=True)
    scan = scan_game_dir(tmp_path)
    assert scan.clean and scan.findings == () and scan.jars_inspected == 2
    assert require_no_practice_mod(tmp_path).clean
    assert "no rsg-practice traces" in scan.refusal_message()


def test_mod_jar_by_id_and_by_contents(tmp_path):
    make_jar(tmp_path / "mods" / "rsg-practice-0.1.0.jar", "rsg-practice")
    make_jar(tmp_path / "mods" / "innocent.jar", "something-else", {"com/rsgagent/practice/core/RsgPracticeMod.class": "x"})
    make_jar(tmp_path / "mods" / "nested" / "res.jar", None, {"rsg_practice/scenarios.json": "{}"})
    scan = scan_game_dir(tmp_path)
    jars = [f for f in scan.findings if f.kind is FindingKind.MOD_JAR]
    assert len(jars) == 3 and all(f.severity is Severity.BLOCKING for f in jars)
    assert not scan.clean
    with pytest.raises(RulesetViolation) as ei:
        require_no_practice_mod(tmp_path)
    assert "rsg-practice-0.1.0.jar" in str(ei.value) and "Remove the jar" in str(ei.value)


def test_unreadable_jar_fails_closed_and_disabled_jar_warns(tmp_path):
    (tmp_path / "mods").mkdir()
    (tmp_path / "mods" / "broken.jar").write_bytes(b"not a zip")
    make_jar(tmp_path / "mods" / "rsg-practice.jar.disabled", "rsg-practice")
    (tmp_path / "mods" / "readme.txt").write_text("hi")
    scan = scan_game_dir(tmp_path)
    by_kind = {f.kind: f for f in scan.findings}
    assert by_kind[FindingKind.UNREADABLE_JAR].severity is Severity.BLOCKING
    assert by_kind[FindingKind.DISABLED_MOD_JAR].severity is Severity.WARNING
    assert scan.jars_inspected == 2


def test_markers_config_output_sentinel(tmp_path):
    (tmp_path / "rsg-practice.marker.json").write_text(json.dumps({"schema": "rsg-practice/marker@1", "mod_version": "0.1.0", "dev_mode": True}))
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "rsg-practice.json").write_text("{}")
    (tmp_path / "rsg-practice" / "labels").mkdir(parents=True)
    (tmp_path / "rsg-ruleset-run.lock").write_text("{}")
    world = tmp_path / "saves" / "Practice"
    (world / "data").mkdir(parents=True)
    (world / "data" / "rsg_practice.json").write_text(json.dumps({"schema": "rsg-practice/world-marker@1", "features_used": {"scenario": ["x"]}}))
    scan = scan_game_dir(tmp_path)
    sev = {f.kind: f.severity for f in scan.findings}
    assert sev == {
        FindingKind.GAME_MARKER: Severity.BLOCKING,
        FindingKind.MOD_CONFIG: Severity.WARNING,
        FindingKind.MOD_OUTPUT: Severity.WARNING,
        FindingKind.SENTINEL: Severity.INFO,
        FindingKind.WORLD_MARKER: Severity.WARNING,  # an old world: a ruleset run uses a new one
    }
    gm = next(f for f in scan.findings if f.kind is FindingKind.GAME_MARKER)
    assert "rsg-practice/marker@1" in gm.detail and "dev_mode=True" in gm.detail
    assert FindingKind.WORLD_MARKER not in kinds(scan_game_dir(tmp_path, include_worlds=False))
    # the same world is blocking when it is the one to certify
    (world / "level.dat").write_bytes(b"\x1f\x8b")
    ws = scan_world(world)
    assert not ws.clean and [f.kind for f in ws.blocking] == [FindingKind.WORLD_MARKER]
    assert "features_used=['scenario']" in ws.blocking[0].detail
    with pytest.raises(RulesetViolation):
        require_certifiable_world(world)
    fresh = tmp_path / "saves" / "Fresh"
    fresh.mkdir()
    (fresh / "level.dat").write_bytes(b"\x1f\x8b")
    assert require_certifiable_world(fresh).clean


def test_corrupt_marker_still_counts(tmp_path):
    (tmp_path / "rsg-practice.marker.json").write_text("{not json")
    scan = scan_game_dir(tmp_path)
    assert not scan.clean and "unparseable" in scan.blocking[0].detail


def test_announcements():
    assert title_announces_practice("Minecraft* 1.16.1 - Singleplayer | RSG PRACTICE")
    assert not title_announces_practice("Minecraft* 1.16.1 - Singleplayer")
    assert not title_announces_practice(None)
    lines = ["Minecraft 1.16.1 (1.16.1/vanilla)", "XYZ: 1 2 3", "", "RSG PRACTICE 0.1.0 [dev] oracle=1"]
    assert f3_announces_practice(lines) and not f3_announces_practice(lines[:3])
    scan = scan_announcements(window_titles=["Minecraft* 1.16.1 | RSG PRACTICE", "Terminal"], f3_lines=lines)
    assert {f.kind for f in scan.blocking} == {FindingKind.WINDOW_TITLE, FindingKind.F3_TAG}


def test_require_no_practice_mod_checks_announcements(tmp_path):
    with pytest.raises(RulesetViolation):
        require_no_practice_mod(tmp_path, window_titles=["Minecraft 1.16.1 | RSG PRACTICE"])


def test_sentinel_lifecycle(tmp_path):
    s = RulesetSentinel(tmp_path, "run-1")
    with s:
        doc = json.loads((tmp_path / "rsg-ruleset-run.lock").read_text())
        assert doc["run_id"] == "run-1" and doc["pid"] == os.getpid() and doc["schema"] == "rsg-agent/ruleset-sentinel@1"
        assert kinds(scan_game_dir(tmp_path)) == {FindingKind.SENTINEL}
        with pytest.raises(RulesetViolation):
            RulesetSentinel(tmp_path, "run-2").create()  # another run cannot take the instance
    assert not (tmp_path / "rsg-ruleset-run.lock").exists()
    assert RulesetSentinel(tmp_path, "never-created").remove() is False
    other = RulesetSentinel(tmp_path, "run-3")
    other.create()
    (tmp_path / "rsg-ruleset-run.lock").write_text(json.dumps({"run_id": "someone-else", "pid": 1}))
    assert other.remove() is False and (tmp_path / "rsg-ruleset-run.lock").exists()


def test_cli(tmp_path, capsys):
    assert detect.main(["--game-dir", str(tmp_path)]) == EXIT_CLEAN
    assert detect.main([]) == EXIT_USAGE
    assert detect.main(["--game-dir", str(tmp_path / "missing")]) == EXIT_USAGE
    make_jar(tmp_path / "mods" / "p.jar", "rsg-practice")
    capsys.readouterr()
    assert detect.main(["--game-dir", str(tmp_path), "--json"]) == EXIT_PRACTICE_FOUND
    out = json.loads(capsys.readouterr().out)
    assert out["clean"] is False and out["scans"][0]["findings"][0]["kind"] == "mod_jar"
    assert detect.main(["--title", "Minecraft | RSG PRACTICE"]) == EXIT_PRACTICE_FOUND
    world = tmp_path / "w"
    world.mkdir()
    assert detect.main(["--world", str(world)]) == EXIT_PRACTICE_FOUND  # no level.dat: not a world
    (world / "level.dat").write_bytes(b"\x1f\x8b")
    assert detect.main(["--world", str(world)]) == EXIT_CLEAN
    assert detect.main(["--world", str(tmp_path / "typo")]) == EXIT_USAGE  # a mistyped path certifies nothing


def test_cli_runs_in_a_child_process(tmp_path):
    """The ruleset runner scans in a child process so the agent never imports rsg.practice."""
    make_jar(tmp_path / "mods" / "p.jar", "rsg-practice")
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-m", "rsg.practice.detect", "--game-dir", str(tmp_path)], capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
    assert r.returncode == EXIT_PRACTICE_FOUND, r.stderr
    assert "rsg-practice mod is present" in r.stdout


@pytest.mark.skipif(not BUILT_JAR.exists(), reason="mods/rsg-practice has not been built")
def test_detects_the_real_built_jar():
    hit, why = inspect_jar(BUILT_JAR)
    assert hit is True and "rsg-practice" in why


def test_publish_scan(tmp_path):
    from rsg.core.events import EventBus, MemorySink
    from rsg.practice.detect import publish_scan
    from rsg.practice.events import PracticeModDetected

    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    assert publish_scan(scan_game_dir(tmp_path), bus.publish) is None
    make_jar(tmp_path / "mods" / "p.jar", "rsg-practice")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "rsg-practice.json").write_text("{}")
    ev = publish_scan(scan_game_dir(tmp_path), bus.publish)
    assert isinstance(ev, PracticeModDetected)
    got = sink.of(PracticeModDetected)[0]
    assert got.blocking[0].startswith("mod_jar:") and got.warnings[0].startswith("mod_config:")


def test_world_certification_fails_closed(tmp_path):
    missing = scan_world(tmp_path / "nope")
    assert not missing.clean and missing.blocking[0].kind is FindingKind.WORLD_MISSING
    assert "mod is present" not in missing.refusal_message()
    with pytest.raises(RulesetViolation):
        require_certifiable_world(tmp_path / "nope")
    (tmp_path / "file").write_text("x")
    assert not scan_world(tmp_path / "file").clean
    empty = tmp_path / "empty"
    empty.mkdir()
    assert [f.kind for f in scan_world(empty).blocking] == [FindingKind.WORLD_MISSING]


def _nest(path: Path, inner_name: str, inner: bytes, mod_id: str = "bundle") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("fabric.mod.json", json.dumps({"schemaVersion": 1, "id": mod_id, "version": "1.0"}))
        zf.writestr(f"META-INF/jars/{inner_name}", inner)
    return path


def test_nested_jar_in_jar_is_found(tmp_path):
    inner = make_jar(tmp_path / "inner.jar", None, {"com/rsgagent/practice/RsgPractice.class": "x"}).read_bytes()
    outer = _nest(tmp_path / "mods" / "innocent.jar", "hidden.jar", inner)
    hit, why = inspect_jar(outer)
    assert hit is True and "nested" in why and "hidden.jar" in why
    assert kinds(scan_game_dir(tmp_path)) == {FindingKind.MOD_JAR}
    # two levels deep is still found
    deeper = _nest(tmp_path / "deep.jar", "middle.jar", outer.read_bytes())
    assert inspect_jar(deeper)[0] is True
    # a clean bundle stays clean; a corrupt nested jar blocks (fail closed)
    clean_inner = make_jar(tmp_path / "lib.jar", "somelib").read_bytes()
    assert inspect_jar(_nest(tmp_path / "ok.jar", "lib.jar", clean_inner))[0] is False
    assert inspect_jar(_nest(tmp_path / "bad.jar", "broken.jar", b"not a zip"))[0] is None
    # beyond the depth bound the jar is unreadable, never assumed clean
    three = _nest(tmp_path / "three.jar", "deep.jar", deeper.read_bytes())
    assert inspect_jar(three)[0] is None and "depth" in inspect_jar(three)[1]


@pytest.mark.skipif(not BUILT_JAR.exists(), reason="mods/rsg-practice has not been built")
def test_the_real_jar_bundled_inside_another_jar(tmp_path):
    outer = _nest(tmp_path / "mods" / "bundle.jar", "rsg-practice-0.1.0.jar", BUILT_JAR.read_bytes())
    hit, why = inspect_jar(outer)
    assert hit is True and "rsg-practice" in why
