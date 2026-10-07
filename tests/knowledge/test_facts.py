"""load_fact_base: core + data/facts + overlays; the lint entry point; snippets."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from rsg.core.errors import FactLintError
from rsg.core.knowledge import FactBase, FactStatus
from rsg.knowledge.facts import (
    CORE_FACTS_PATH,
    fact_files,
    fact_snippet,
    facts_dir,
    lint_fact_files,
    lint_knowledge,
    load_fact_base,
    main,
)

REPO_FACTS = facts_dir()
GOOD = {"id": "test.value", "title": "A value", "value": 3, "version": "1.16.1", "source_url": "https://minecraft.wiki/w/Test", "status": "cited"}


def _write(path: Path, facts: list[dict], version: str = "1.16.1") -> Path:
    path.write_text(yaml.safe_dump({"version": version, "facts": facts}))
    return path


def test_repository_knowledge_is_lint_clean():
    rep = lint_knowledge()
    assert rep.ok, rep.render()
    assert rep.facts_checked > 100


def test_shipped_fact_files_are_pinned_sourced_and_statused():
    files = fact_files(REPO_FACTS)
    assert {f.name for f in files} >= {"recipes.yaml", "tags.yaml", "loot_summary.yaml", "foods.yaml", "food_effects.yaml", "acquisition.yaml"}
    for f in files:
        doc = yaml.safe_load(f.read_text())
        assert doc["version"] == "1.16.1"
        for fact in doc["facts"]:
            assert fact["source_url"].startswith("https://")
            assert fact["status"] in {s.value for s in FactStatus}


def test_load_combines_core_data_and_overlays(tmp_settings, repo_facts):
    shutil.copy(REPO_FACTS / "foods.yaml", tmp_settings.paths.data_dir / "facts" / "foods.yaml")
    fb = load_fact_base(tmp_settings)
    assert "food.item.bread" in fb and "kit.iron_ingots" in fb and "recipe.bucket" not in fb
    vr = Path(tmp_settings.paths.validation_results_dir)
    vr.mkdir(parents=True)
    (vr / "v03.yaml").write_text(
        yaml.safe_dump(
            {
                "results": [
                    {
                        "fact_id": "blaze.fireball_damage_easy",
                        "validation_id": "V03",
                        "status": "validated",
                        "measured_value": 5,
                        "evidence_refs": ["runs/validation/v03/log.jsonl"],
                        "date": "2026-10-10",
                        "scenario": "rsg.validation.scenarios.v03_projectile_damage",
                    }
                ]
            }
        )
    )
    fb2 = load_fact_base(tmp_settings)
    assert fb2.value("blaze.fireball_damage_easy").status is FactStatus.VALIDATED
    assert load_fact_base(tmp_settings, include_overlays=False).value("blaze.fireball_damage_easy").used_conservative
    # the repository data dir: everything loads together without duplicate ids
    assert set(repo_facts.ids()) >= set(FactBase.load([CORE_FACTS_PATH]).ids())


def test_load_refuses_duplicates_across_files_and_bad_overlays(tmp_settings):
    d = tmp_settings.paths.data_dir / "facts"
    _write(d / "a.yaml", [GOOD])
    _write(d / "b.yaml", [GOOD])
    with pytest.raises(FactLintError):
        load_fact_base(tmp_settings)
    (d / "b.yaml").unlink()
    _write(d / "c.yaml", [{**GOOD, "id": "kit.iron_ingots"}])  # collides with a core fact
    with pytest.raises(FactLintError):
        load_fact_base(tmp_settings)
    (d / "c.yaml").unlink()
    vr = Path(tmp_settings.paths.validation_results_dir)
    vr.mkdir(parents=True)
    (vr / "x.yaml").write_text(yaml.safe_dump({"results": [{"fact_id": "no.such", "validation_id": "V01", "status": "validated", "evidence_refs": ["e"], "date": "d", "scenario": "s"}]}))
    with pytest.raises(FactLintError):
        load_fact_base(tmp_settings)


def test_lint_fact_files_reports_every_problem(tmp_path):
    p = _write(
        tmp_path / "bad.yaml",
        [
            {**GOOD, "source_url": ""},
            {**GOOD, "id": "test.claim", "notes": "Shields stop it: detonate beds from behind a shield."},
            {**GOOD, "id": "test.rejected", "status": "rejected", "notes": "Recorded on purpose: 40 of 469."},
            {**GOOD, "id": "kit.iron_ingots"},
        ],
    )
    w = _write(tmp_path / "wrongver.yaml", [GOOD], version="1.17")
    rep = lint_fact_files([p, w], known_ids=["kit.iron_ingots"])
    text = "\n".join(rep.problems)
    assert "source_url" in text
    assert "test.claim prose matches rejected claims ['RC-S3']" in text
    assert "test.rejected" not in text  # a rejected fact may record the claim
    assert "duplicate fact id kit.iron_ingots" in text
    assert "wrongver.yaml: file version" in text


def test_fact_snippets_show_the_value_to_use(repo_facts):
    # the recorded data (no overlay): a conflicting fact shows its conservative value
    recorded = load_fact_base(include_overlays=False)
    s = fact_snippet(recorded, "blaze.fireball_damage_easy")
    assert "conservative" in s and "[conflicting]" in s
    # the shipped base: the V03 overlay (data/validation_results/, measured on a 1.16.1 world on
    # 2026-10-06) validates it, and the measured value is the one to use (DECISIONS 2026-10-07)
    s = fact_snippet(repo_facts, "blaze.fireball_damage_easy")
    assert "= 5.0 hp [validated]" in s and "conservative" not in s
    assert "(changes in 1.16.2)" in fact_snippet(repo_facts, "barter.pearl.weight")
    assert fact_snippet(repo_facts, "barter.pearl.weight_corrupted_40_of_469").startswith("- barter.pearl.weight_corrupted_40_of_469: REJECTED")


def test_cli_lint_and_show(capsys):
    assert main(["lint"]) == 0
    assert "PROBLEM" not in capsys.readouterr().out
    assert main(["show", "kit.iron_ingots"]) == 0
    assert "kit.iron_ingots = 8" in capsys.readouterr().out


def test_default_settings_honour_config_and_env(tmp_path, monkeypatch):
    """Without explicit settings the loaders use Settings.load() (rsg.yaml / RSG_CONFIG / RSG__ env), not Settings()."""
    from rsg.knowledge.facts import cards_dir, facts_dir, lessons_dir

    data = tmp_path / "data"
    (data / "facts").mkdir(parents=True)
    monkeypatch.setenv("RSG_CONFIG", str(tmp_path / "absent.yaml"))
    monkeypatch.setenv("RSG__PATHS__DATA_DIR", str(data))
    monkeypatch.setenv("RSG__PATHS__LESSONS_DIR", str(tmp_path / "lessons"))
    assert facts_dir() == data / "facts" and cards_dir() == data / "cards" and lessons_dir() == tmp_path / "lessons"
    fb = load_fact_base()
    assert not fb.by_prefix("recipe.")  # the configured (empty) data dir, not the repository default
