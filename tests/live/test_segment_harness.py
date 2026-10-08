"""Offline tests of the live segment harness (rsg.live).

The end-to-end tests run the REAL upper stack (rsg.runner.stack: WorldModel, supervisor, gates,
coded scheduler, every registered skill, motor) on a PixelBody over the toy client
(rsg.bodies.pixel.testing.FakeClient), with a FakePracticeServer as the oracle. No window
server, no OS input, no live game.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from rsg.core.clock import GameClock
from rsg.core.config import PathsConfig, Settings
from rsg.core.errors import ContractViolation
from rsg.core.events import EventBus
from rsg.core.knowledge import PhaseId
from rsg.core.observation import ObsChannel, Observation, Reading
from rsg.core.provenance import Provenance
from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.core.stamp import Stamp
from rsg.live.arena import OracleSample, PracticeArena, score_gate
from rsg.live.audit import PixelOnlyAudit
from rsg.live.director import DirectorOptions, SegmentDirector
from rsg.live.evidence import load_results, record_attempt
from rsg.live.spec import ExitGate, GatePredicate, ScenarioSetup, SegmentGoal, SegmentSpec, declared_inventory, get_segment, kit_player_slot, load_kit

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


# --- spec ------------------------------------------------------------------------------------------------------


def test_kit_slots_map_to_player_slots() -> None:
    assert kit_player_slot("main.0") == "main.9"
    assert kit_player_slot("main.26") == "main.35"
    assert kit_player_slot("hotbar.3") == "hotbar.3"
    kit = load_kit("overworld_exit")
    assert kit["offhand"] == ("minecraft:shield", 1)
    assert kit["main.10"] == ("minecraft:oak_log", 8)


def test_declared_inventory_follows_the_scenario_kit() -> None:
    spec = get_segment("smoke.chop_tree")
    assert declared_inventory(spec) == {}  # spawn.structureless: kit "none" -> known empty inventory
    other = spec.model_copy(update={"declared_kit": "portal_cast", "declared_extra": {"hotbar.8": ("minecraft:bread", 3)}})
    inv = declared_inventory(other)
    assert inv is not None and inv["hotbar.0"] == ("minecraft:bucket", 1) and inv["hotbar.8"] == ("minecraft:bread", 3)
    assert declared_inventory(spec.model_copy(update={"declared_kit": None})) is None


def test_gate_predicates_need_their_argument() -> None:
    with pytest.raises(ValueError):
        GatePredicate(kind="inventory_min")
    with pytest.raises(ValueError):
        GatePredicate(kind="near")


def _sample(**player: Any) -> OracleSample:
    base = {"health": 20.0, "dimension": "minecraft:overworld", "pos": [0.0, 64.0, 0.0], "inventory": [], "armor_slots": {}, "offhand": None, "cursor": None}
    base.update(player)
    return OracleSample(0.0, 100, False, base, {"outcome": None, "stats": {"deaths": 0}})


def test_score_gate_inventory_groups_and_death() -> None:
    gate = ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("#logs",), count=2),))
    assert not score_gate(gate, _sample()).passed
    s = _sample(inventory=[{"slot": 0, "item": "minecraft:birch_log", "count": 1}, {"slot": 5, "item": "minecraft:oak_log", "count": 1}])
    v = score_gate(gate, s)
    assert v.passed and v.predicates[0].observed == {"minecraft:birch_log": 1, "minecraft:oak_log": 1}
    dead = _sample(health=0.0, inventory=[{"slot": 0, "item": "minecraft:oak_log", "count": 5}])
    assert not score_gate(gate, dead).passed
    assert not score_gate(gate, OracleSample(0.0, None, None, None, error="down")).passed


def test_score_gate_dimension_near_and_offhand() -> None:
    gate = ExitGate(
        all_of=(
            GatePredicate(kind="dimension", dimension="minecraft:the_nether"),
            GatePredicate(kind="near", pos=(10.0, 70.0, 10.0), radius=2.0),
            GatePredicate(kind="inventory_min", items=("minecraft:shield",)),
        )
    )
    s = _sample(dimension="minecraft:the_nether", pos=[11.0, 70.0, 10.5], offhand={"item": "minecraft:shield", "count": 1})
    assert score_gate(gate, s).passed
    s2 = _sample(dimension="minecraft:the_nether", pos=[14.0, 70.0, 10.5], offhand={"item": "minecraft:shield", "count": 1})
    assert not score_gate(gate, s2).passed


# --- audit and the declared kit ----------------------------------------------------------------------------------


def _obs(prov: Provenance) -> Observation:
    st = Stamp(wall=1.0, frame_id=1)
    r = Reading.unknown(provenance=prov, stamp=st, source="test") if hasattr(Reading, "unknown") else Reading.unavailable(provenance=prov, stamp=st, source="test")
    return Observation(frame_id=1, stamp=st, body_kind="pixel", readings={ObsChannel.F3: r})


def test_pixel_only_audit_flags_privileged_readings() -> None:
    hits: list[str] = []
    audit = PixelOnlyAudit(on_violation=hits.append)
    audit(_obs(Provenance.PIXEL_OVERLAY))
    assert audit.ok and audit.observations == 1
    audit(_obs(Provenance.PRIVILEGED))
    audit(_obs(Provenance.STATE_LOS))
    assert not audit.ok and len(audit.violations) == 2 and len(hits) == 1  # the callback fires once
    assert audit.report()["provenances"]["privileged"] == 1


def _world_model(mode: RunMode, role: ProcessRole) -> Any:
    from rsg.knowledge.facts import load_fact_base
    from rsg.worldmodel import WorldModel

    rs = Ruleset.for_mode(mode, role) if not mode.is_ruleset else Ruleset.ruleset_run()
    clock = GameClock()
    clock.start()
    return WorldModel(rs, clock, EventBus(run_id="t"), load_fact_base())


def test_declared_inventory_is_refused_in_a_ruleset_run() -> None:
    wm = _world_model(RunMode.RULESET_PAUSE, ProcessRole.AGENT)
    with pytest.raises(ContractViolation):
        wm.seed_declared_inventory({"hotbar.0": ("minecraft:oak_log", 3)}, source="test")


def test_declared_inventory_establishes_the_ledger_in_validation() -> None:
    wm = _world_model(RunMode.VALIDATION, ProcessRole.VALIDATOR)
    assert not wm.latest().inventory.known
    view = wm.seed_declared_inventory({"hotbar.0": ("minecraft:oak_log", 3), "main.9": ("minecraft:oak_log", 2), "offhand": ("minecraft:shield", 1)}, source="segment.declared_kit:test")
    assert view.inventory.known
    assert view.inventory.count("minecraft:oak_log") == 5 and view.inventory.count("minecraft:shield") == 1
    empty = _world_model(RunMode.VALIDATION, ProcessRole.VALIDATOR).seed_declared_inventory({}, source="segment.declared_kit:none")
    assert empty.inventory.known and empty.inventory.count("minecraft:oak_log") == 0
    with pytest.raises(ValueError):
        wm.seed_declared_inventory({"hotbar.9": ("minecraft:dirt", 1)}, source="test")


# --- results.json ---------------------------------------------------------------------------------------------


def test_results_file_accumulates_attempts(tmp_path: Path) -> None:
    p = tmp_path / "results.json"
    record_attempt(p, "seg.a", {"attempt_id": "1", "arbiter": "coded", "outcome": "failed"}, title="A")
    seg = record_attempt(p, "seg.a", {"attempt_id": "2", "arbiter": "coded", "outcome": "passed"})
    record_attempt(p, "seg.a", {"attempt_id": "3", "arbiter": "llm", "outcome": "passed"})
    data = load_results(p)
    s = data["segments"]["seg.a"]
    assert [a["attempt_id"] for a in s["attempts"]] == ["1", "2", "3"]
    assert s["summary"]["by_arbiter"] == {"coded": {"attempts": 2, "passed": 1}, "llm": {"attempts": 1, "passed": 1}}
    assert seg["title"] == "A"


# --- end to end over the fake client -----------------------------------------------------------------------------


SCENARIO = {"id": "spawn.structureless", "phase": "overworld_kit", "title": "fresh spawn", "procedure": "spawn_variant", "dimension": "minecraft:overworld", "kit": "none", "variants": 8, "params": {}, "implemented": True, "time_limit_s": 900}


def _spec(**kw: Any) -> SegmentSpec:
    base = dict(
        id="test.chop",
        title="test segment",
        setup=ScenarioSetup(scenario="spawn.structureless", post_commands=("/time set 1000",), settle_s=0.0),
        start_phase=PhaseId.OVERWORLD_KIT,
        goal=SegmentGoal(objectives=({"kind": "skill", "target": "overworld.gather", "params": {"item": "minecraft:oak_log", "count": 1}, "priority": 8},)),
        exit_gate=ExitGate(all_of=(GatePredicate(kind="inventory_min", items=("#logs",), count=1),)),
        igt_budget_s=60.0,
        wall_budget_s=12.0,
    )
    base.update(kw)
    return SegmentSpec(**base)


def _fake_body_factory(holder: dict[str, Any], *, no_kill_switch: bool = False):
    from rsg.bodies.pixel import build_pixel_body
    from rsg.bodies.pixel.testing import FAST_FREEZE, FAST_TUNING, FakeClient, gain_for, shared_kit
    from rsg.shell.fakes import CallableGrabber, ManualHotkeyListener, StaticFocusProbe, StaticWindowLister, game_window

    def factory(settings: Settings, ruleset: Ruleset, clock: GameClock, bus: EventBus, *, facts: Any, latency: Any) -> Any:
        kit = shared_kit()
        cl = FakeClient(kit)
        win = game_window(content_px=cl.size)
        focus = StaticFocusProbe()
        focus.focus(win)
        holder["client"] = cl
        body = build_pixel_body(
            settings, ruleset, clock, bus,
            sources=kit.sources(), backend=cl.backend, lister=StaticWindowLister([win]), focus_probe=focus,
            grabber=CallableGrabber(cl.render), hotkey_listener=ManualHotkeyListener(), latency=latency,
            machine_id="test-machine", facts=facts, freeze_tuning=FAST_FREEZE, tuning=FAST_TUNING, aim_gain=gain_for(),
        )
        if no_kill_switch:
            body.kill_switch = None
        return body

    return factory


async def _run_director(
    tmp_path: Path, spec: SegmentSpec, *, script: Any = None, no_kill_switch: bool = False, strategist: Any = None, models: dict[str, Any] | None = None,
    client: dict[str, Any] | None = None, holder: dict[str, Any] | None = None, **opt: Any
) -> tuple[dict[str, Any], Any, dict[str, Any]]:
    from rsg.practice.testing import FakePracticeServer, FakeWorld, default_player

    player = default_player()
    player.update({"inventory": [], "armor_slots": {"head": None, "chest": None, "legs": None, "feet": None}, "offhand": None})
    world = FakeWorld(player=player)
    holder = {} if holder is None else holder
    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, tier=TimingTier.PAUSE, run_id="test-segment"))
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration", runs_dir=tmp_path / "runs"))
    if models:
        settings = settings.model_copy(update={"models": settings.models.model_copy(update=models)})
    if client:
        settings = settings.model_copy(update={"client": settings.client.model_copy(update=client)})
    async with FakePracticeServer(world=world, scenarios=[SCENARIO]) as server:
        from rsg.core.ruleset import Channel
        from rsg.practice import PracticeOracleClient

        client = PracticeOracleClient(rs.require(Channel.MINEFLAYER_STATE_FULL), rs.require(Channel.COMMANDS), config=server.client_config(), env=server.env())
        arena = PracticeArena(client)
        # the fake client and the fake oracle world are independent (their F3 and player state disagree):
        # the per-profile calibration gate is exercised on its own (test_calibration_gate_refuses_an_attempt)
        opt.setdefault("calibrate", False)
        options = DirectorOptions(out_root=tmp_path / "segments", operator_log=tmp_path / "operator_log.md", sample_period_s=0.2, frame_period_s=1.0, halt_grace_s=10.0, **opt)
        director = SegmentDirector(
            spec, settings, rs, arena=arena, options=options, body_factory=_fake_body_factory(holder, no_kill_switch=no_kill_switch), activate=lambda: {"ok": True}, strategist=strategist
        )
        bg = asyncio.create_task(script(world, server)) if script is not None else None
        try:
            attempt = await director.run()
        finally:
            if bg is not None:
                bg.cancel()
        holder["server"] = server
        holder["director"] = director
    return attempt, director, holder


async def _igt_runs(world: Any, server: Any, *, per_s: int = 20) -> None:
    while True:
        await asyncio.sleep(0.05)
        world.world["igt_ticks"] += per_s // 20 or 1


async def test_attempt_passes_when_the_oracle_sees_the_log(tmp_path: Path) -> None:
    async def script(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            await asyncio.sleep(2.5)
            world.player["inventory"] = [{"slot": 0, "item": "minecraft:oak_log", "count": 1, "damage": 0, "max_damage": 0, "nbt": None}]
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    attempt, director, holder = await _run_director(tmp_path, _spec(), script=script)
    assert attempt["outcome"] == "passed", attempt
    assert attempt["exit_gate"]["watch"]["passed"] is True
    # the real stack ran: decisions were made, the goal directive was accepted, the audit stayed clean
    assert attempt["decisions"] >= 1 and attempt["executive_steps"] >= 1
    assert attempt["directives"]["submitted"] >= 1 and attempt["directives"]["verdicts"][0].startswith("accepted")
    assert attempt["audit"]["ok"] and attempt["audit"]["observations"] > 0
    assert attempt["audit"]["declared"] == ["inventory: 0 slots (scenario)"]
    assert attempt["supervisor"]["phase"] == "overworld_kit"
    assert attempt["igt_s"] is not None and attempt["igt_s"] > 0
    # setup went through the oracle; the scenario was stopped at the end; the game left paused
    server = holder["server"]
    assert "/time set 1000" in server.commands
    assert server.last_scenario is not None and server.last_scenario["outcome"] == "aborted"
    assert holder["client"].screen == "pause_menu"
    assert not holder["client"].keys_down
    # evidence
    d = Path(attempt["evidence_dir"])
    for name in ("spec.json", "setup.json", "oracle.jsonl", "events.jsonl", "decisions.jsonl", "summary.json", "audit.json", "run.log"):
        assert (d / name).exists(), name
    assert list((d / "frames").glob("*.png"))
    kinds = {json.loads(line)["kind"] for line in (d / "decisions.jsonl").read_text().splitlines()}
    assert {"option_set_offered", "arbiter_decided"} <= kinds
    res = load_results(tmp_path / "segments" / "results.json")
    assert res["segments"]["test.chop"]["summary"]["passed"] == 1
    log = (tmp_path / "operator_log.md").read_text()
    assert "attempt" in log and "passed" in log


async def test_attempt_times_out_on_the_igt_budget(tmp_path: Path) -> None:
    async def script(world: Any, server: Any) -> None:
        while True:
            await asyncio.sleep(0.05)
            world.world["igt_ticks"] += 20  # 1 s of IGT per 50 ms

    attempt, _, holder = await _run_director(tmp_path, _spec(igt_budget_s=30.0, wall_budget_s=30.0), script=script)
    assert attempt["outcome"] == "timeout", attempt
    assert attempt["igt_s"] >= 30.0
    assert "IGT budget" in attempt["failure_cause"]
    assert not holder["client"].keys_down


async def test_attempt_fails_on_death(tmp_path: Path) -> None:
    async def script(world: Any, server: Any) -> None:
        while server.active_scenario is None:  # die after setup (a loaded host can take > 1.5 s to get there)
            await asyncio.sleep(0.05)
        await asyncio.sleep(1.5)
        world.player["health"] = 0.0

    attempt, _, _ = await _run_director(tmp_path, _spec(), script=script)
    assert attempt["outcome"] == "failed" and attempt["failure_cause"] == "death" and attempt["deaths"] == 1


async def test_wall_budget_and_fix_note(tmp_path: Path) -> None:
    attempt, _, _ = await _run_director(tmp_path, _spec(wall_budget_s=3.0), fix_note="test fix")
    assert attempt["outcome"] == "wall_timeout" and attempt["fix_applied"] == "test fix"


async def test_attempt_refused_without_a_kill_switch(tmp_path: Path) -> None:
    attempt, _, holder = await _run_director(tmp_path, _spec(), no_kill_switch=True)
    assert attempt["outcome"] == "refused" and "kill switch" in attempt["failure_cause"]
    assert holder["server"].last_scenario is None and holder["server"].active_scenario is None  # nothing was set up


def test_cli_lists_segments() -> None:
    from typer.testing import CliRunner

    from rsg.cli import app

    r = CliRunner().invoke(app, ["segment", "list"])
    assert r.exit_code == 0 and "smoke.chop_tree" in r.output


async def test_director_opens_a_closed_f3_overlay(tmp_path: Path) -> None:
    async def script(world: Any, server: Any) -> None:
        await asyncio.sleep(1.5)
        world.player["inventory"] = [{"slot": 0, "item": "minecraft:oak_log", "count": 1}]

    from rsg.bodies.pixel import testing as pt

    orig = pt.FakeClient.__post_init__

    def closed_f3(self: Any) -> None:
        orig(self)
        self.f3 = False

    pt.FakeClient.__post_init__ = closed_f3  # type: ignore[method-assign]
    try:
        attempt, _, holder = await _run_director(tmp_path, _spec(), script=script)
    finally:
        pt.FakeClient.__post_init__ = orig  # type: ignore[method-assign]
    assert holder["client"].f3 is True
    assert attempt["outcome"] == "passed", attempt
    assert "pressed F3" in (tmp_path / "operator_log.md").read_text()


# --- Claude at the top level (offline fakes: no real model is ever called) ----------------------------------------------


def test_cli_defaults_put_claude_at_the_top_level() -> None:
    from rsg.live.__main__ import apply_model_flags, parser

    a = parser().parse_args(["run", "S1_wood_to_stone"])
    # the Commander is the CLI default (DECISIONS 2026-10-08 00:50 [cleanup]); llm stays a named comparison arm
    assert a.arbiter == "commander" and parser().parse_args(["run", "S1_wood_to_stone", "--arbiter", "llm"]).arbiter == "llm"
    assert a.knowledge is None and a.strategist_provider is None and a.vision is None
    s = apply_model_flags(Settings(), a)
    assert s.models.arbiter == "llm" and s.models.strategist_provider == "claude_code" and s.vision.enabled
    b = parser().parse_args(["run", "S1_wood_to_stone", "--arbiter", "coded", "--knowledge", "none", "--vision", "off", "--picker-model", "claude-opus-5-5", "--strategist-model", "claude-fable-5-1"])
    s2 = apply_model_flags(Settings(), b)
    assert b.arbiter == "coded" and not s2.vision.enabled and not s2.models.llm_arbiter.include_frame
    assert s2.models.llm_arbiter.model == "claude-opus-5-5" and s2.models.claude_code_model == "claude-fable-5-1"
    from rsg.live.director import DirectorOptions

    assert DirectorOptions(out_root=Path("x")).arbiter == "llm"
    import inspect

    from rsg.cli import segment_run

    assert inspect.signature(segment_run).parameters["arbiter"].default.default == "commander"


def test_reasoning_log_writes_model_calls_and_a_readable_decisions_md(tmp_path: Path) -> None:
    from rsg.core.events import ArbiterDecided, PhaseChanged, SkillFinished, SkillStarted
    from rsg.live.reasoning import ReasoningLog
    from rsg.llm.calllog import ModelCallRecord
    from rsg.llm.limits import UsageLimitReached

    t = iter([0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0])
    rl = ReasoningLog(tmp_path, clock=lambda: next(t))
    rl.header("S1 attempt x", ["strategist: claude_code claude-opus-5-5"])
    rl(ModelCallRecord(role="strategist", model="claude-opus-5-5", trigger="startup", outcome="ok", decision="directive stage overworld_kit; prefer overworld.gather", rationale="Logs first: the birch grove is 10 blocks north.", latency_ms=41200.0, tokens_in=5200, tokens_out=640))
    rl(ModelCallRecord(role="arbiter", model="claude-sonnet-5-5", trigger="every", outcome="accepted", decision="overworld.gather -> issued overworld.gather (coded overworld.craft_kit)", rationale="the tree is in view", latency_ms=6100.0, tokens_in=3100, tokens_out=40, images=1))
    rl(ArbiterDecided(arbiter="coded", chosen="survival.eat", call_id="c", latency_ms=1.0, status="ok"))
    rl(SkillStarted(call_id="c", skill="overworld.gather", params={"item": "minecraft:birch_log"}, issued_by="arbiter", tick_budget=600))
    rl(SkillFinished(call_id="c", skill="overworld.gather", status="succeeded", reason="", ticks_used=300))
    rl(PhaseChanged(old="overworld_kit", new="nether_entry", stage_epoch=3))
    rl(UsageLimitReached(role="arbiter", model="claude-sonnet-5-5", detail="plan usage limit reached (429)"))
    md = (tmp_path / "decisions.md").read_text()
    assert md.startswith("# S1 attempt x") and "THINK [startup] claude-opus-5-5 41.2s in 5.2k out 640 -> ok" in md
    assert "> Logs first: the birch grove is 10 blocks north." in md and "PICK [every] claude-sonnet-5-5 6.1s" in md and ", 1 img" in md
    assert "PICK [coded] survival.eat" in md and "RUN overworld.gather" in md and "END overworld.gather: succeeded" in md
    assert "**PHASE** overworld_kit -> nether_entry" in md and "**USAGE LIMIT** hit by arbiter" in md
    rows = [json.loads(x) for x in (tmp_path / "model_calls.jsonl").read_text().splitlines()]
    assert [r["role"] for r in rows] == ["strategist", "arbiter"] and rows[0]["rationale"].startswith("Logs first")
    summ = rl.summary()
    assert summ["by_role"]["strategist"]["calls"] == 1 and summ["by_role"]["arbiter"]["outcomes"] == {"accepted": 1}
    assert summ["usage_limit"]["role"] == "arbiter"


async def test_an_attempt_with_claude_roles_logs_every_model_call(tmp_path: Path) -> None:
    """The default live configuration with the providers swapped for offline fakes: the LLM picker
    (a registered fake provider) decides, the strategist (a scripted client) thinks between cycles,
    and the attempt directory gets model_calls.jsonl and decisions.md with both roles' reasoning."""
    from rsg.arbiter import register_llm_provider, unregister_llm_provider
    from rsg.arbiter.testing import FakeLlmProvider
    from rsg.llm.testing import ScriptedLlmClient, ScriptedReply
    from rsg.strategist import LlmStrategist

    picker = FakeLlmProvider(responder=lambda req: {"choice": "a0", "rationale": "the first offered option fits the goal"})
    register_llm_provider("fake_claude", lambda settings, ruleset, *, env, model, effort: picker, replace=True)
    answer = json.dumps({"stage": "overworld_kit", "objectives": [], "risk_policy": None, "deadline_adjustments": [], "preferred_skills": [], "option_bias": [], "lesson_notes": [], "rationale": "Logs first, then the table."})
    strat = LlmStrategist(ScriptedLlmClient([ScriptedReply(text=answer)], model="claude-opus-5-5"))

    async def script(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            await asyncio.sleep(4.0)
            world.player["inventory"] = [{"slot": 0, "item": "minecraft:oak_log", "count": 1, "damage": 0, "max_damage": 0, "nbt": None}]
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    try:
        llm = Settings().models.llm_arbiter.model_copy(update={"provider": "fake_claude"})
        attempt, director, _ = await _run_director(tmp_path, _spec(wall_budget_s=20.0), script=script, strategist=strat, models={"llm_arbiter": llm})
    finally:
        unregister_llm_provider("fake_claude")
    assert attempt["arbiter"] == "llm" and attempt["knowledge_mode"] == "phase_cards"
    assert attempt["models"]["arbiter"]["built"] == "llm" and attempt["models"]["arbiter"]["provider"] == "fake"
    assert attempt["usage_limit"] is None
    roles = attempt["model_calls"]["by_role"]
    assert roles.get("strategist", {}).get("calls", 0) >= 1, attempt["model_calls"]
    d = Path(attempt["evidence_dir"])
    md = (d / "decisions.md").read_text()
    assert "skill picker: requested llm, built llm" in md and "THINK [" in md and "> Logs first, then the table." in md
    rows = [json.loads(x) for x in (d / "model_calls.jsonl").read_text().splitlines()]
    assert {"strategist"} <= {r["role"] for r in rows}
    if picker.calls:
        assert "PICK [" in md and any(r["role"] == "arbiter" and r["rationale"] for r in rows)


async def test_calibration_gate_refuses_an_attempt(tmp_path: Path) -> None:
    """Before the first attempt the active client profile's calibration is checked; with no records
    for the profile it is measured, and an F3 parse that disagrees with the oracle (here: the fake
    client and the fake world are unrelated) refuses the attempt instead of playing on it."""
    attempt, director, _ = await _run_director(tmp_path, _spec(), calibrate=True)
    assert attempt["outcome"] == "refused" and "calibration for client profile" in attempt["failure_cause"]
    assert "disagrees with the oracle" in attempt["failure_cause"]


async def test_attempt_refused_when_the_frame_is_not_the_profile_size(tmp_path: Path) -> None:
    """Live A/B 2026-10-07 (20261007-155613-direct): the window had been enlarged to 2992x1800 px while
    the profile declared 1708x960, and the attempt played on wrong GUI geometry. Now it never starts."""
    attempt, _, holder = await _run_director(tmp_path, _spec(), client={"window_width": 1708, "window_height": 960})
    assert attempt["outcome"] == "refused", attempt
    assert "frame size changed" in attempt["failure_cause"] and "1280x720" in attempt["failure_cause"] and "1708x960" in attempt["failure_cause"]
    assert holder["server"].last_scenario is None  # nothing was set up


async def test_attempt_ends_invalid_when_the_window_is_resized_mid_attempt(tmp_path: Path) -> None:
    """Live A/B 2026-10-07 (20261007-154250-commander): the operator resized the game window during the
    attempt; the rest of it ran on frames of another size. The watcher now ends it as invalid."""
    holder: dict[str, Any] = {}

    async def script(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            while server.active_scenario is None:
                await asyncio.sleep(0.05)
            await asyncio.sleep(1.0)
            holder["client"].size = (1600, 900)
            holder["client"]._base = None  # re-render the background at the new size
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    attempt, _, _ = await _run_director(tmp_path, _spec(wall_budget_s=20.0), script=script, holder=holder)
    assert attempt["outcome"] == "invalid", attempt
    assert "frame size changed" in attempt["failure_cause"] and "1600x900" in attempt["failure_cause"]
