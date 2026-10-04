"""The agent may use the knowledge base but never the importers or lesson promotion."""

from __future__ import annotations

import ast
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "rsg" / "knowledge"
OFFLINE = ("rsg.knowledge.importers", "rsg.knowledge.promote")


def test_agent_side_files_never_import_offline_modules():
    offenders = []
    for path in PKG.rglob("*.py"):
        rel = path.relative_to(ROOT).with_suffix("")
        mod = ".".join(rel.parts[:-1] if rel.name == "__init__" else rel.parts)
        if any(mod == o or mod.startswith(o + ".") for o in OFFLINE):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                if node.level:
                    base = "rsg.knowledge" + (f".{base}" if base else "")
                names = [base] + [f"{base}.{a.name}" for a in node.names]
            offenders += [f"{mod} -> {n}" for n in names if any(n == o or n.startswith(o + ".") for o in OFFLINE)]
    assert offenders == []


@pytest.mark.subprocess_guard
def test_guarded_agent_process_loads_knowledge_but_not_importers(tmp_path):
    game_dir = tmp_path / "minecraft"
    game_dir.mkdir()
    code = textwrap.dedent(
        f"""
        import sys
        sys.path.insert(0, {str(ROOT)!r})
        from rsg.core.ruleset import Ruleset, TimingTier, install_ruleset
        from rsg.core.guards import install_process_guards
        from rsg.core.errors import PrivilegedImportForbidden
        rs = Ruleset.ruleset_run(TimingTier.PAUSE)
        install_ruleset(rs)
        install_process_guards(rs, forbidden_roots=[{str(game_dir)!r}])
        import rsg.knowledge
        kb = rsg.knowledge.KnowledgeBase.load(ruleset=rs)
        assert kb.graph.plan({{"minecraft:bucket": 1}}).total_consumed("minecraft:iron_ingot") == 3
        for name in ("rsg.knowledge.importers", "rsg.knowledge.importers.jar", "rsg.knowledge.promote"):
            try:
                __import__(name)
            except PrivilegedImportForbidden:
                continue
            raise SystemExit("imported " + name)
        print("ok")
        """
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().endswith("ok")
