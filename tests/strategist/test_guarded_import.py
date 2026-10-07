"""The strategist and its clients import and build inside a guarded ruleset AGENT process."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.subprocess_guard
def test_strategist_builds_under_process_guards(tmp_path):
    game = tmp_path / "minecraft"
    game.mkdir()
    code = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        from rsg.core.config import Settings
        from rsg.core.guards import install_process_guards
        from rsg.core.ruleset import Ruleset, install_ruleset
        rs = install_ruleset(Ruleset.ruleset_run())
        install_process_guards(rs, forbidden_roots=[{str(game)!r}])
        from rsg.strategist import LlmStrategist, UnavailableStrategist, build_strategist
        api = Settings.model_validate({{"models": {{"strategist_provider": "anthropic"}}}})  # the default is claude_code (a real login): not used here
        s = build_strategist(api, rs, env={{}})
        assert isinstance(s, UnavailableStrategist), type(s)
        s = build_strategist(api, rs, env={{"ANTHROPIC_API_KEY": "k"}})
        assert isinstance(s, LlmStrategist) and "knowledge_plan" in s.toolbox.names
        forbidden = [m for m in sys.modules if m.startswith(("rsg.supervisor", "rsg.worldmodel", "rsg.runner", "rsg.bodies.", "rsg.eval", "rsg.knowledge.promote", "rsg.knowledge.importers"))]
        assert forbidden == [], forbidden
        print("ok")
        """
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr[-2000:]
    assert proc.stdout.strip().endswith("ok")
