"""The ``rsg`` command line: body policy, the ruleset declaration, passthroughs, import hygiene."""

import json
import subprocess
import sys

import pytest
from typer.testing import CliRunner

import rsg.cli as cli
from rsg.core.guards import AGENT_FORBIDDEN_MODULES
from rsg.runner.wiring import EXIT_REFUSED

runner = CliRunner()


def test_help_lists_every_command():
    res = runner.invoke(cli.app, ["--help"])
    assert res.exit_code == 0
    for cmd in ("run", "doctor", "ruleset", "selftest", "lessons", "eval", "sim-campaign"):
        assert cmd in res.output


@pytest.mark.parametrize("body", ["state", "sim", "hybrid"])
def test_ruleset_run_refuses_privileged_bodies(body):
    res = runner.invoke(cli.app, ["run", "--mode", "ruleset", "--body", body])
    assert res.exit_code == EXIT_REFUSED
    assert "refused" in res.output and body in res.output


def test_invalid_choices_are_refused():
    res = runner.invoke(cli.app, ["run", "--tier", "turbo"])
    assert res.exit_code == EXIT_REFUSED


def test_ruleset_prints_the_declaration_with_hashes():
    res = runner.invoke(cli.app, ["ruleset", "--tier", "pause"])
    assert res.exit_code == 0, res.output
    out = res.output
    assert out.startswith("# RSG-AI ruleset declaration")
    assert "Ruleset hash:" in out and "Source hash (frozen build):" in out and "Config hash:" in out
    assert "Timing tier: pause" in out and "IGT cap: 90 minutes" in out
    rt = runner.invoke(cli.app, ["ruleset", "--tier", "realtime"])
    assert "Timing tier: realtime" in rt.output and "IGT cap: 60 minutes" in rt.output


@pytest.mark.parametrize("command,module", [("lessons", "rsg.knowledge.promote"), ("eval", "rsg.eval")])
def test_lessons_and_eval_run_in_their_own_process(monkeypatch, command, module):
    seen = {}

    def fake_run(argv, *a, **kw):
        seen["argv"] = argv
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    res = runner.invoke(cli.app, [command, "list", "--status", "candidate"])
    assert res.exit_code == 0
    assert seen["argv"][:3] == [sys.executable, "-m", module]
    assert seen["argv"][3:] == ["list", "--status", "candidate"]


def test_cli_and_runner_import_no_privileged_module():
    """A ruleset AGENT process loads the CLI first; its import guard must still install."""
    code = (
        "import sys, json\n"
        "import rsg.cli, rsg.runner, rsg.runner.wiring, rsg.runner.doctor, rsg.runner.preflight, rsg.runner.evaluator, rsg.runner.selftest\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=True)
    mods = json.loads(out.stdout)
    bad = [m for m in mods if any(m == p or m.startswith(p + ".") for p in (*AGENT_FORBIDDEN_MODULES, "rsg.practice"))]
    assert bad == []


def test_python_dash_m_rsg_is_the_same_cli():
    out = subprocess.run([sys.executable, "-m", "rsg", "--help"], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0 and "sim-campaign" in out.stdout


@pytest.mark.parametrize(
    "argv,needle",
    [
        (["run", "--mode", "offline"], "pixel"),  # the default body is not allowed offline
        (["run", "--mode", "rehearsal", "--body", "sim"], "sim"),
        (["run", "--mode", "offline", "--body", "sim", "--run-id", "../x"], "run id"),
        (["run", "--mode", "offline", "--body", "sim", "--knowledge", "bogus"], "knowledge"),
        (["run", "--mode", "ruleset", "--no-evaluator"], "evaluator"),
    ],
)
def test_bad_run_options_are_refusals_not_tracebacks(argv, needle, tmp_path, monkeypatch):
    monkeypatch.setenv("RSG__PATHS__RUNS_DIR", str(tmp_path / "runs"))
    res = runner.invoke(cli.app, argv)
    assert res.exit_code == EXIT_REFUSED, (res.output, res.exception)
    assert res.exception is None or isinstance(res.exception, SystemExit)
    assert "refused" in res.output or "invalid" in res.output
    assert needle in res.output.lower()
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())  # no run started


def test_run_prints_the_post_run_verdict_and_unverified_exit(monkeypatch, tmp_path):
    from rsg.core.records import AttemptOutcome
    from rsg.runner import wiring
    from rsg.runner.wiring import EXIT_UNVERIFIED, RunResult

    class _Att:
        not_configured = ()

    async def fake_run_agent(opts, settings):
        return RunResult(run_id="r", run_dir=tmp_path, outcome=AttemptOutcome.COMPLETED, attempt=_Att(), manifest=None, postrun=(2, "unverifiable"))  # type: ignore[arg-type]

    monkeypatch.setattr(wiring, "run_agent", fake_run_agent)
    res = runner.invoke(cli.app, ["run", "--mode", "offline", "--body", "sim"])
    assert "post-run verdict: unverifiable (exit 2)" in res.output
    assert res.exit_code == EXIT_UNVERIFIED
