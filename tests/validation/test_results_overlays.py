"""Runs, verdicts and fact overlays (FACT_WRITE, merge, lint, FactBase load)."""

import json
from pathlib import Path

import pytest
import yaml

from rsg.core.errors import CapabilityError, FactLintError
from rsg.core.knowledge import FactBase, FactStatus
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode
from rsg.knowledge.facts import CORE_FACTS_PATH, fact_files, facts_dir
from rsg.validation.overlays import OverlayWriter, lint_overlays, overlay_path, read_overlays, status_table
from rsg.validation.results import FactDecision, FactVerdict, Sample, ScenarioRun, utc_now_iso
from rsg.validation.testing import validator_tokens

ROOT = Path(__file__).resolve().parents[2]


def practice_doc(**over):
    doc = {
        "schema": "rsg-practice/validation-result@1",
        "run_id": "vr-1",
        "experiment": "v14_boat_fall",
        "validation_id": "V14",
        "fact_ids": ["boat.fall_immunity_exceptions"],
        "mode": "automatic",
        "operator": None,
        "minecraft_version": "1.16.1",
        "world": {"seed": 123, "difficulty": "easy", "level_name": "validation"},
        "params": {"height_min": 5, "height_max": 6},
        "started_at": "2026-10-04T18:02:12Z",
        "finished_at": "2026-10-04T18:09:40Z",
        "samples": [{"i": 0, "server_tick": 1, "wall_ms": 2, "params": {"height": 5}, "measured": {"damage": 0.0}, "outcome": "ok"}],
        "marks": [{"key": "done", "value": True}],
        "summary": {},
        "measured_values": {"boat.fall_immunity_exceptions": []},
        "verdict": "supports",
        "notes": None,
    }
    doc.update(over)
    return doc


def test_practice_result_conversion(tmp_path):
    p = tmp_path / "vr-1.json"
    p.write_text(json.dumps(practice_doc()))
    run = ScenarioRun.load(p)
    assert run.driver == "rsg_practice" and run.validation_id == "V14" and run.status == "completed"
    assert run.samples[0].p("height") == 5 and run.mark_values("done") == [True]
    assert run.driver_measured_values == {"boat.fall_immunity_exceptions": []} and run.driver_verdict == "supports"
    assert str(p) in run.evidence_refs and run.date == "2026-10-04"
    assert ScenarioRun.from_practice_result(practice_doc(verdict="aborted")).status == "aborted"
    with pytest.raises(ValueError):
        ScenarioRun.from_practice_result(practice_doc(minecraft_version="1.16.5"))
    with pytest.raises(ValueError):
        ScenarioRun.from_practice_result(practice_doc(schema="other"))


def test_run_json_roundtrip(tmp_path):
    run = ScenarioRun(run_id="r", experiment="v03_projectile_damage", validation_id="V03", fact_ids=("blaze.fireball_damage_easy",), driver="fake", minecraft_version="1.16.1", started_at=utc_now_iso(), samples=(Sample(i=0, params={"a": 1}, measured={"damage": 5.0}),))
    p = tmp_path / "run.json"
    p.write_text(run.to_json())
    back = ScenarioRun.load(p)
    assert back == run and json.loads(p.read_text())["schema"] == "rsg.validation/run@1"


def test_runs_must_state_a_verified_version(tmp_path):
    """No default version: a run of another version is refused on load and never evaluated."""
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ScenarioRun(run_id="r", experiment="v03_projectile_damage", validation_id="V03", fact_ids=(), driver="fake", started_at=utc_now_iso())
    other = ScenarioRun(run_id="r", experiment="v03_projectile_damage", validation_id="V03", fact_ids=(), driver="fake", minecraft_version="1.16.5", started_at=utc_now_iso())
    p = tmp_path / "run.json"
    p.write_text(other.to_json())
    with pytest.raises(ValueError):
        ScenarioRun.load(p)
    from rsg.validation.scenarios import get_scenario

    assert get_scenario("V03").own_runs([other]) == []
    with pytest.raises(ValueError):  # a practice document must state its version
        doc = practice_doc()
        del doc["minecraft_version"]
        ScenarioRun.from_practice_result(doc)
    assert ScenarioRun.from_practice_result(practice_doc()).minecraft_version == "1.16.1"


def test_inconclusive_writes_nothing():
    v = FactVerdict(fact_id="a.b", validation_id="V01", decision=FactDecision.INCONCLUSIVE, reason="r")
    with pytest.raises(ValueError):
        v.to_overlay(scenario="s", evidence_refs=["x"], date="2026-10-04")
    ok = FactVerdict(fact_id="a.b", validation_id="V01", decision=FactDecision.VALIDATED, measured_value=3, reason="r")
    with pytest.raises(ValueError):
        ok.to_overlay(scenario="s", evidence_refs=[], date="2026-10-04")


def _row(fid, vid, status="validated", value=None):
    return FactVerdict(fact_id=fid, validation_id=vid, decision=FactDecision(status), measured_value=value, reason="test").to_overlay(scenario=f"rsg.validation.scenarios.x", evidence_refs=["runs/x/run.json"], date="2026-10-04")


def test_overlay_writer_needs_fact_write(tmp_path, facts):
    with pytest.raises(CapabilityError):
        OverlayWriter(tmp_path, facts=facts)
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    with pytest.raises(CapabilityError):
        OverlayWriter(tmp_path, rs.require(Channel.RCON), facts=facts)


def test_write_merge_and_load_into_factbase(tmp_path, facts):
    _, tokens = validator_tokens()
    w = OverlayWriter(tmp_path, *tokens, facts=facts)
    p = w.write("V03", [_row("blaze.fireball_damage_easy", "V03", value=5), _row("drowned.trident_damage_normal", "V03", "conflicting", 9)])
    assert p == overlay_path(tmp_path, "V03") and p.read_text().startswith("# Validation overlay for V03")
    w.write("V03", [_row("blaze.fireball_damage_easy", "V03", value=3.5)])  # newer decision replaces; other row kept
    rows = {r.fact_id: r for r in read_overlays(tmp_path)["V03"]}
    assert rows["blaze.fireball_damage_easy"].measured_value == 3.5 and rows["drowned.trident_damage_normal"].status == "conflicting"
    fb = FactBase.load([CORE_FACTS_PATH, *fact_files(facts_dir())], [tmp_path])
    lk = fb.value("blaze.fireball_damage_easy")
    assert lk.status is FactStatus.VALIDATED and lk.value == 3.5 and not lk.used_conservative
    lk2 = fb.value("drowned.trident_damage_normal")
    assert lk2.status is FactStatus.CONFLICTING and lk2.used_conservative and lk2.value == 9
    assert lint_overlays(tmp_path, facts) == []
    table = {r.fact_id: r for r in status_table(fb, overlay_root=tmp_path)}
    assert table["blaze.fireball_damage_easy"].effective_status == "validated" and table["blaze.fireball_damage_easy"].overlay_value == 3.5
    assert w.write("V03", []) is None


def test_writer_refuses_conflicting_rows_without_a_conservative_branch(tmp_path, facts):
    """A conflicting overlay on a fact without a conservative value would leave the refuted value in force."""
    _, tokens = validator_tokens()
    w = OverlayWriter(tmp_path, *tokens, facts=facts)
    assert facts.get("golem.cannot_attack_above").conservative_value is None
    with pytest.raises(FactLintError) as exc:
        w.write("V13", [_row("golem.cannot_attack_above", "V13", "conflicting", 4)])
    assert "no conservative branch" in str(exc.value)
    with pytest.raises(FactLintError):
        w.write("V13", [_row("golem.cannot_attack_above", "V13", "validated", None)])
    p = w.write("V13", [_row("golem.cannot_attack_above", "V13", "validated", 4)])
    fb = FactBase.load([CORE_FACTS_PATH, *fact_files(facts_dir())], [tmp_path])
    assert p is not None and fb.value("golem.cannot_attack_above").value == 4


def test_writer_refuses_foreign_or_unknown_facts(tmp_path, facts):
    _, tokens = validator_tokens()
    w = OverlayWriter(tmp_path, *tokens, facts=facts)
    with pytest.raises(FactLintError):
        w.write("V03", [_row("golem.safe_pillar_height", "V03", value=4)])  # owned by V13
    with pytest.raises(FactLintError):
        w.write("V13", [_row("golem.safe_pillar_height", "V03", value=4)])  # row names another V-id
    assert not overlay_path(tmp_path, "V03").exists()


def test_lint_flags_bad_overlay_files(tmp_path, facts):
    (tmp_path / "V13.yaml").write_text(yaml.safe_dump({"version": "1.16.1", "results": [_row("golem.safe_pillar_height", "V03", value=4).model_dump(mode="json")]}))
    problems = lint_overlays(tmp_path, facts)
    assert any("decided by V13" in p for p in problems)
    (tmp_path / "V14.yaml").write_text(yaml.safe_dump({"version": "1.16.1", "results": [{"fact_id": "x"}]}))
    assert lint_overlays(tmp_path, facts)


def test_shipped_overlay_directory_is_clean(facts):
    """data/validation_results/ ships no fabricated overlay and lints clean.

    It held no rows until a real world ran; since 2026-10-06 it holds the overlays of the first
    1.16.1 validation runs (DECISIONS 2026-10-07 "validation overlays are validated facts"). Every
    row must come from the writer: a pinned version, a run record under runs/validation/<V>/
    (git-ignored, so it is checked only where it exists), and a run on a verified 1.16.1 world."""
    d = ROOT / "data" / "validation_results"
    assert d.is_dir()
    assert lint_overlays(d, facts) == []
    for vid, rows in read_overlays(d).items():
        header = yaml.safe_load((d / f"{vid}.yaml").read_text(encoding="utf-8"))
        assert header["version"] == "1.16.1" and header["validation_id"] == vid
        for row in rows:
            runs = [r for r in row.evidence_refs if r.startswith(f"runs/validation/{vid}/") and r.endswith("/run.json")]
            assert runs, (vid, row.fact_id)
            for ref in runs:
                path = ROOT / ref
                if path.exists():
                    run = json.loads(path.read_text(encoding="utf-8"))
                    assert run["minecraft_version"] == "1.16.1" and run.get("version_source"), (vid, ref)
                    assert run["status"] == "completed" and row.fact_id in run["fact_ids"], (vid, ref)
