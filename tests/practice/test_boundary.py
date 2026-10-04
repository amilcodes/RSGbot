"""The privileged boundary around rsg.practice (import refusal, static import graph, markers)."""

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from rsg.core.errors import PrivilegedImportForbidden
from rsg.core.guards import AGENT_SIDE_PACKAGES
from rsg.core.ruleset import ProcessRole, Ruleset, install_ruleset
from rsg.practice import refuse_in_ruleset_process
from rsg.practice.client import PracticeOracleClient
from rsg.practice.validation_driver import PracticeModDriver

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("role", [ProcessRole.AGENT, ProcessRole.EVALUATOR])
def test_refused_in_ruleset_processes(role):
    install_ruleset(Ruleset.ruleset_run(role=role))
    with pytest.raises(PrivilegedImportForbidden):
        refuse_in_ruleset_process()


def test_allowed_outside_ruleset_runs():
    refuse_in_ruleset_process()  # nothing installed
    from rsg.practice.testing import practice_rulesets

    for rs in practice_rulesets().values():
        from rsg.core import ruleset as _r

        _r._unsafe_reset_active_ruleset_for_tests()
        install_ruleset(rs)
        refuse_in_ruleset_process()


def _imports(path: Path) -> list[str]:
    out: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.append(node.module)
    return out


def test_no_agent_side_package_imports_rsg_practice():
    offenders = []
    for pkg in AGENT_SIDE_PACKAGES:
        d = ROOT / Path(*pkg.split("."))
        files = list(d.rglob("*.py")) if d.is_dir() else ([d.with_suffix(".py")] if d.with_suffix(".py").exists() else [])
        for f in files:
            for imp in _imports(f):
                if imp == "rsg.practice" or imp.startswith("rsg.practice."):
                    offenders.append(f"{f.relative_to(ROOT)} imports {imp}")
    assert offenders == []


def test_dependencies_point_one_way():
    """The packages this client adapts to never import it back."""
    offenders = []
    for pkg in ("rsg/eval", "rsg/validation", "rsg/training", "rsg/core"):
        for f in (ROOT / pkg).rglob("*.py"):
            if any(i == "rsg.practice" or i.startswith("rsg.practice.") for i in _imports(f)):
                offenders.append(str(f.relative_to(ROOT)))
    assert offenders == []


def test_core_modules_only_in_the_client_layer():
    """client / protocol / config / errors / detect depend on rsg.core alone (no ML, no other rsg package)."""
    for name in ("client.py", "protocol.py", "config.py", "errors.py", "detect.py", "events.py"):
        for imp in _imports(ROOT / "rsg" / "practice" / name):
            if imp.startswith("rsg."):
                assert imp.startswith("rsg.core") or imp.startswith("rsg.practice"), f"{name} imports {imp}"


def test_untested_markers():
    assert "FakePracticeServer" in getattr(PracticeOracleClient, "__rsg_untested__")
    assert getattr(PracticeModDriver, "__rsg_untested__")


@pytest.mark.subprocess_guard
def test_import_refused_in_a_ruleset_agent_child_process():
    code = (
        "from rsg.core.ruleset import Ruleset, install_ruleset\n"
        "install_ruleset(Ruleset.ruleset_run())\n"
        "try:\n"
        "    import rsg.practice\n"
        "except ImportError as e:\n"
        "    print('refused', type(e).__name__)\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(1)\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, cwd=ROOT, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "refused PrivilegedImportForbidden" in r.stdout
