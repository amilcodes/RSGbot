"""The harness: VALIDATION role only, NotConfigured paths, end-to-end runs, overlays, practice ingestion, CLI."""

import json
import os
from pathlib import Path

import pytest

from rsg.core.errors import NotConfigured, PrivilegedChannelForbidden, RulesetViolation
from rsg.core.events import EventBus, MemorySink, NotConfiguredEncountered
from rsg.core.knowledge import FactStatus
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier
from rsg.knowledge.facts import load_fact_base
from rsg.validation.driver import OfflineDriver
from rsg.validation.events import ValidationOverlayWritten, ValidationScenarioFinished, ValidationScenarioStarted
from rsg.validation.evidence import EvidenceStore
from rsg.validation.harness import ValidationHarness, build_validation_harness, require_validation_ruleset
from rsg.validation.overlays import OverlayWriter, read_overlays
from rsg.validation.server import ServerController, check_server_dir, read_properties, render_properties, rotation_updates
from rsg.validation.testing import FakeServer, connected_fake_driver, validator_tokens


def harness(tmp_settings, facts, driver, *tokens, write=True, subject=None):
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    bus = EventBus(run_id="t")
    sink = MemorySink()
    bus.add_sink(sink)
    writer = OverlayWriter(tmp_settings.paths.validation_results_dir, *tokens, facts=facts) if write else None
    h = ValidationHarness(settings=tmp_settings, ruleset=rs, bus=bus, driver=driver, facts=facts, overlays=writer, evidence=EvidenceStore(tmp_settings.paths.runs_dir / "validation"), subject=subject)
    return h, sink


@pytest.mark.parametrize(
    "ruleset",
    [
        Ruleset.ruleset_run(TimingTier.PAUSE),
        Ruleset.ruleset_run(TimingTier.REALTIME),
        Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT),
        Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER),
        Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER),
        Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR),
    ],
)
def test_harness_refuses_non_validation_rulesets(ruleset, tmp_settings, facts):
    with pytest.raises(RulesetViolation):
        require_validation_ruleset(ruleset)
    with pytest.raises(RulesetViolation):
        ValidationHarness(settings=tmp_settings, ruleset=ruleset, bus=EventBus(), driver=OfflineDriver(), facts=facts, overlays=None, evidence=EvidenceStore(tmp_settings.paths.runs_dir))
    with pytest.raises(RulesetViolation):
        build_validation_harness(tmp_settings, ruleset, EventBus(), driver=OfflineDriver(), facts=facts)


def test_ruleset_agents_cannot_hold_fact_write_or_rcon():
    rs = Ruleset.ruleset_run(TimingTier.PAUSE)
    for ch in (Channel.FACT_WRITE, Channel.RCON, Channel.COMMANDS):
        with pytest.raises(PrivilegedChannelForbidden):
            rs.require(ch)


def test_build_needs_server_jar_and_rcon_password(tmp_settings, tmp_path, facts):
    rs, tokens = validator_tokens()
    with pytest.raises(NotConfigured) as exc:
        build_validation_harness(tmp_settings, rs, EventBus(), *tokens, facts=facts, env={})
    assert "server_jar_path" in str(exc.value)
    jar = tmp_path / "server.jar"
    jar.write_bytes(b"not really a jar")
    tmp_settings.bridge.server_jar_path = jar
    with pytest.raises(NotConfigured) as exc:
        build_validation_harness(tmp_settings, rs, EventBus(), *tokens, facts=facts, env={})
    assert "RSG_RCON_PASSWORD" in str(exc.value)
    h = build_validation_harness(tmp_settings, rs, EventBus(), *tokens, facts=facts, env={"RSG_RCON_PASSWORD": "pw"})
    assert h.driver.name == "rcon_bridge" and h.overlays is not None


def test_no_fact_write_token_means_no_overlays(tmp_settings, facts):
    rs, tokens = validator_tokens(Channel.RCON, Channel.COMMANDS)
    h = build_validation_harness(tmp_settings, rs, EventBus(), *tokens, driver=OfflineDriver(), facts=facts)
    assert h.overlays is None
    with pytest.raises(PrivilegedChannelForbidden):
        h.evaluate("V17", [])
    assert h.evaluate("V17", [], write=False).status == "evaluated"


async def test_end_to_end_v03_writes_overlays_that_the_fact_base_applies(tmp_settings, facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    for mob, dmg in (("blaze", 5.0), ("drowned", 8.0)):
        s.on_summon(mob, lambda srv, e, d=dmg: srv.after(10, lambda srv2: srv2.damage(d) if e in srv2.entities else None))
    drv, _ = await connected_fake_driver(s, *tokens)
    h, sink = harness(tmp_settings, facts, drv, *tokens)
    rep = await h.run("V03", params={"projectiles": ["blaze_small_fireball", "drowned_trident"], "timeout_ticks": 40})
    assert rep.status == "evaluated" and rep.overlay_path and rep.verdict.passed
    assert rep.decisions == {"blaze.fireball_damage_easy": "validated", "drowned.trident_damage_normal": "validated", "damage.projectiles_scaled_by_easy": "validated"}
    run_file = Path(tmp_settings.paths.runs_dir) / "validation" / "V03" / rep.run_ids[0]
    assert (run_file / "run.json").exists() and (run_file / "log.jsonl").read_text().count('"kind":"command"') > 50
    fb = load_fact_base(tmp_settings)
    lk = fb.value("drowned.trident_damage_normal")
    assert lk.status is FactStatus.VALIDATED and lk.value == 8.0 and not lk.used_conservative
    assert fb.value("damage.projectiles_scaled_by_easy").value is False
    row = read_overlays(tmp_settings.paths.validation_results_dir)["V03"][0]
    assert any(ref.endswith("run.json") for ref in row.evidence_refs) and rep.run_ids[0] in row.evidence_refs
    kinds = [type(e) for e in sink.events]
    assert ValidationScenarioStarted in kinds and ValidationScenarioFinished in kinds and ValidationOverlayWritten in kinds
    stored = h.evaluate_stored("V03", write=False)
    assert stored.decisions == rep.decisions


async def test_missing_capability_reports_not_configured(tmp_settings, facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    h, sink = harness(tmp_settings, facts, drv, *tokens)
    rep = await h.run("V20")
    assert rep.status == "not_configured" and "integrated_world" in rep.detail and rep.overlay_path is None
    assert sink.of(NotConfiguredEncountered)
    assert read_overlays(tmp_settings.paths.validation_results_dir) == {}
    reps = await h.run_all(["V09", "V10"])
    assert [r.status for r in reps] == ["not_configured", "not_configured"]


async def test_inconclusive_run_writes_nothing(tmp_settings, facts):
    _, tokens = validator_tokens()
    s = FakeServer()
    drv, _ = await connected_fake_driver(s, *tokens)
    h, _ = harness(tmp_settings, facts, drv, *tokens)
    rep = await h.run("V03", params={"projectiles": ["blaze_small_fireball"], "repeats": 1, "max_attempts": 1, "timeout_ticks": 4})
    assert rep.status == "evaluated" and set(rep.decisions.values()) == {"inconclusive"} and rep.overlay_path is None


def mod_boat_result(path: Path, unsafe=(12, 13, 49, 51)):
    doc = {
        "schema": "rsg-practice/validation-result@1", "run_id": "vr-20261004-v14", "experiment": "v14_boat_fall", "validation_id": "V14",
        "fact_ids": ["boat.fall_immunity_exceptions"], "mode": "automatic", "operator": None, "minecraft_version": "1.16.1", "mod_version": "0.1.0",
        "world": {"seed": 123, "difficulty": "easy", "level_name": "validation"}, "params": {"height_min": 5, "height_max": 60, "step": 1},
        "started_at": "2026-10-04T18:02:12Z", "finished_at": "2026-10-04T18:09:40Z", "start_server_tick": 12000,
        "samples": [{"i": i, "server_tick": 1, "wall_ms": 1, "params": {"height": h}, "measured": {"damage": 2.0 if h in unsafe else 0.0, "boat_broke": False}, "outcome": "ok"} for i, h in enumerate(range(5, 61))],
        "marks": [], "summary": {}, "measured_values": {"boat.fall_immunity_exceptions": list(unsafe)}, "verdict": "supports", "notes": None,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc))


def test_ingest_practice_results(tmp_settings, tmp_path, facts):
    _, tokens = validator_tokens()
    root = tmp_path / "gamedir" / "rsg-practice" / "validation_results"
    mod_boat_result(root / "V14" / "vr-1.json")
    (root / "V14" / "notes.json").write_text("{}")  # ignored: not a result document
    h, _ = harness(tmp_settings, facts, OfflineDriver(), *tokens)
    reps = h.ingest_practice_results(root)
    assert len(reps) == 1 and reps[0].decisions == {"boat.fall_immunity_exceptions": "validated"}
    fb = load_fact_base(tmp_settings)
    assert fb.value("boat.fall_immunity_exceptions").value == {"failing": [12, 13, 49, 51], "tested": [5, 60]}
    assert fb.effective_status("boat.fall_immunity_exceptions") is FactStatus.VALIDATED


def test_ingest_reports_bad_files_and_keeps_going(tmp_settings, tmp_path, facts):
    _, tokens = validator_tokens()
    root = tmp_path / "results"
    mod_boat_result(root / "V14" / "vr-1.json")
    good = json.loads((root / "V14" / "vr-1.json").read_text())
    for name, change in (("unknown-id", {"validation_id": "V99"}), ("no-run-id", {"run_id": None}), ("wrong-version", {"minecraft_version": "1.16.5"})):
        doc = {**good, **change}
        if doc["run_id"] is None:
            del doc["run_id"]
        (root / "V14" / f"{name}.json").write_text(json.dumps(doc))
    h, _ = harness(tmp_settings, facts, OfflineDriver(), *tokens, write=False)
    reps = h.ingest_practice_results(root, write=False)
    assert [r.status for r in reps].count("evaluated") == 1 and [r.status for r in reps].count("error") == 3
    assert all(r.run_files and r.detail for r in reps if r.status == "error")


def test_calibration_is_written_for_v09(tmp_settings, facts):
    _, tokens = validator_tokens()
    h, _ = harness(tmp_settings, facts, OfflineDriver(), *tokens)
    from rsg.validation.results import Sample, ScenarioRun

    samples = [Sample(i=i, params={"seed": i}, measured={"signal": 40 if i % 2 else 3, "present": bool(i % 2)}) for i in range(50)]
    run = ScenarioRun(run_id="r", experiment="v09_entity_counter", validation_id="V09", fact_ids=("bastion.entity_counter_threshold",), driver="x", minecraft_version="1.16.1", started_at="2026-10-04T00:00:00Z", samples=tuple(samples))
    rep = h.evaluate("V09", [run])
    assert rep.calibration_path and Path(tmp_settings.paths.calibration_dir).glob("bastion_entity_counter.*.json")
    data = json.loads(next(Path(tmp_settings.paths.calibration_dir).glob("bastion_entity_counter.*.json")).read_text())
    assert data["threshold"] in (4, 40) and data["validation_id"] == "V09"


def test_server_properties_helpers(tmp_path):
    text = "# comment\nlevel-name=world\nenable-rcon=false\nonline-mode=true\n"
    props = read_properties(text)
    assert props == {"level-name": "world", "enable-rcon": "false", "online-mode": "true"}
    out = render_properties(text, rotation_updates(42))
    assert "# comment" in out and "level-name=rsgv_42" in out and "level-seed=42" in out and "difficulty=easy" in out
    assert "rcon.password" not in out and "eula" not in out
    problems = check_server_dir(tmp_path, 25575)
    assert any("EULA" in p for p in problems)
    (tmp_path / "eula.txt").write_text("eula=true\n")
    (tmp_path / "server.properties").write_text(text)
    problems = check_server_dir(tmp_path, 25575)
    assert any("enable-rcon" in p for p in problems) and any("rcon.password" in p for p in problems) and any("online-mode" in p for p in problems)
    (tmp_path / "server.properties").write_text("enable-rcon=true\nrcon.password=x\nrcon.port=25575\nonline-mode=false\n")
    assert check_server_dir(tmp_path, 25575) == []


def test_server_controller_never_accepts_the_eula(tmp_settings, tmp_path):
    with pytest.raises(NotConfigured):
        ServerController(tmp_settings)
    jar = tmp_path / "server.jar"
    jar.write_bytes(b"x")
    d = tmp_path / "srv"
    d.mkdir()
    tmp_settings.bridge.server_jar_path, tmp_settings.bridge.server_dir = jar, d
    with pytest.raises(NotConfigured) as exc:
        ServerController(tmp_settings)
    assert "EULA" in str(exc.value) and not (d / "eula.txt").exists()
    (d / "eula.txt").write_text("eula=true\n")
    (d / "server.properties").write_text("enable-rcon=true\nrcon.password=x\nonline-mode=false\nlevel-name=world\n")
    c = ServerController(tmp_settings)
    assert c.set_world(7) == 7 and "level-name=rsgv_7" in (d / "server.properties").read_text() and c.level_name == "rsgv_7"


def test_cli_offline_commands(tmp_path, capsys):
    from rsg.validation.__main__ import main

    cfg = tmp_path / "rsg.yaml"
    cfg.write_text(f"paths:\n  runs_dir: {tmp_path / 'runs'}\n  validation_results_dir: {tmp_path / 'vr'}\n  calibration_dir: {tmp_path / 'cal'}\n")
    assert main(["--config", str(cfg), "list"]) == 0
    assert "V21 v21_loot_tables" in capsys.readouterr().out
    assert main(["--config", str(cfg), "plan", "V08"]) == 0
    assert json.loads(capsys.readouterr().out)["validation_id"] == "V08"
    assert main(["--config", str(cfg), "status"]) == 0 and "(conservative)" in capsys.readouterr().out
    assert main(["--config", str(cfg), "lint"]) == 0
    root = tmp_path / "mod"
    mod_boat_result(root / "V14" / "vr-1.json")
    assert main(["--config", str(cfg), "ingest", str(root)]) == 0
    out = capsys.readouterr().out
    assert "V14 evaluated" in out and not (tmp_path / "vr").exists()  # no --write, no overlay
    assert main(["--config", str(cfg), "ingest", str(root), "--write"]) == 0
    assert (tmp_path / "vr" / "V14.yaml").exists()
    assert main(["--config", str(cfg), "run", "V03"]) == 2
    assert "NOT CONFIGURED" in capsys.readouterr().out


@pytest.mark.untested_integration
@pytest.mark.skipif(not os.environ.get("RSG_TEST_VALIDATION_SERVER"), reason="needs a live local 1.16.1 server with RCON (RSG_TEST_VALIDATION_SERVER=host:port, RSG_RCON_PASSWORD)")
async def test_live_server_smoke():  # pragma: no cover - untested_integration
    from rsg.core.config import Settings
    from rsg.validation.rcon import RconClient
    from rsg.validation.rcon_driver import RconBridgeDriver

    host, port = os.environ["RSG_TEST_VALIDATION_SERVER"].split(":")
    _, tokens = validator_tokens()
    rcon = RconClient(*tokens, host=host, port=int(port), password=os.environ["RSG_RCON_PASSWORD"])
    drv = RconBridgeDriver(rcon, player=Settings().bridge.bot_username, server_jar=os.environ.get("RSG_TEST_SERVER_JAR"))
    info = await drv.start()
    assert info.seed is not None and await drv.game_time() > 0
    await drv.stop()
