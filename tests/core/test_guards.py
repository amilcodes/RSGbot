"""Process guards are tested in child interpreters (audit hooks cannot be removed)."""

import json
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.subprocess_guard

CHILD = textwrap.dedent(
    """
    import json, sys
    sys.path.insert(0, {root!r})
    from rsg.core.ruleset import Ruleset, TimingTier, ProcessRole
    from rsg.core.guards import install_process_guards
    from rsg.core import ruleset as rmod

    out = {{}}
    rs = Ruleset.ruleset_run(TimingTier.PAUSE, role=ProcessRole.{role})
    installed = install_process_guards(rs, forbidden_roots=[{game!r}], allowed_files=[{jar!r}], agent_run_log_dir={runlog!r})
    out["installed"] = sorted(installed)

    def attempt(name, fn):
        try:
            fn()
            out[name] = "ok"
        except Exception as exc:
            out[name] = type(exc).__name__

    attempt("import_nbtlib", lambda: __import__("nbtlib"))
    attempt("import_state_body", lambda: __import__("rsg.bodies.state"))
    attempt("import_eval", lambda: __import__("rsg.eval.oracle"))
    attempt("import_training", lambda: __import__("rsg.training"))
    attempt("import_strategist", lambda: __import__("rsg.strategist"))
    attempt("open_level_dat", lambda: open({leveldat!r}, "rb").read())
    attempt("listdir_saves", lambda: __import__("os").listdir({saves!r}))
    attempt("open_jar", lambda: open({jar!r}, "rb").read(4))
    attempt("open_runlog", lambda: open({runlog_file!r}, "rb").read())
    attempt("reset_ruleset", lambda: rmod._unsafe_reset_active_ruleset_for_tests())
    attempt("import_numpy", lambda: __import__("numpy"))
    print(json.dumps(out))
    """
)


def _run_child(tmp_path: Path, role: str) -> dict:
    game = tmp_path / "minecraft"
    saves = game / "saves" / "World1"
    saves.mkdir(parents=True)
    (saves / "level.dat").write_bytes(b"\x0a\x00\x00\x00")
    jar_dir = game / "versions" / "1.16.1"
    jar_dir.mkdir(parents=True)
    jar = jar_dir / "1.16.1.jar"
    with zipfile.ZipFile(jar, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1"}))
    runlog = tmp_path / "runs" / "r1"
    runlog.mkdir(parents=True)
    (runlog / "events.jsonl").write_text("{}\n")
    root = str(Path(__file__).resolve().parents[2])
    code = CHILD.format(
        root=root,
        role=role,
        game=str(game),
        jar=str(jar),
        runlog=str(runlog),
        runlog_file=str(runlog / "events.jsonl"),
        leveldat=str(saves / "level.dat"),
        saves=str(game / "saves"),
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_agent_process_guards(tmp_path):
    out = _run_child(tmp_path, "AGENT")
    assert out["import_nbtlib"] == "PrivilegedImportForbidden"
    assert out["import_state_body"] == "PrivilegedImportForbidden"
    assert out["import_eval"] == "PrivilegedImportForbidden"
    assert out["import_training"] == "PrivilegedImportForbidden"
    assert out["open_level_dat"] == "PrivilegedFileAccessForbidden"
    assert out["listdir_saves"] == "PrivilegedFileAccessForbidden"
    assert out["open_jar"] == "ok"  # the client's own static assets stay readable
    assert out["reset_ruleset"] == "RulesetViolation"  # locked
    assert out["import_numpy"] == "ok"


def test_evaluator_process_cannot_reach_agent_internals_or_logs(tmp_path):
    out = _run_child(tmp_path, "EVALUATOR")
    assert out["import_strategist"] == "PrivilegedImportForbidden"
    assert out["open_runlog"] == "PrivilegedFileAccessForbidden"


def test_agent_guard_requires_game_dir():
    from rsg.core.errors import RulesetViolation
    from rsg.core.guards import install_process_guards
    from rsg.core.ruleset import Ruleset

    # In-process call is safe here: it raises before installing anything.
    with pytest.raises(RulesetViolation):
        install_process_guards(Ruleset.ruleset_run(), forbidden_roots=[])
