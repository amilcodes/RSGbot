"""rsg.live.bench: spot geometry, the oracle-only trial score, the dashboard, and one offline
trial end to end (the real stack on a PixelBody over the toy client, a FakePracticeServer oracle)."""

from __future__ import annotations

import asyncio
import json
import random
from pathlib import Path
from typing import Any

import pytest

from rsg.live.arena import OracleSample
from rsg.live.bench import (
    TASKS,
    BenchArena,
    Spot,
    TrialScorer,
    box_tiles,
    facing,
    flat_spots,
    get_task,
    line_of_sight,
    load_rows,
    render_dashboard,
    restore_commands,
    run_batch,
    spot_problem,
    standing_y,
    summarize,
    tree_spots,
    trunk_bases,
)

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")

G = "minecraft:grass_block"
D = "minecraft:dirt"
LOG = "minecraft:birch_log"
LEAF = "minecraft:birch_leaves"


def _ground(r: int = 12, y: int = 64, depth: int = 4) -> dict[tuple[int, int, int], str]:
    out: dict[tuple[int, int, int], str] = {}
    for x in range(-r, r + 1):
        for z in range(-r, r + 1):
            out[(x, y - 1, z)] = G
            for d in range(2, depth + 1):
                out[(x, y - d, z)] = D
    return out


def _tree(blocks: dict, base=(0, 64, 0), h: int = 5, leaves: bool = True) -> None:
    bx, by, bz = base
    for i in range(h):
        blocks[(bx, by + i, bz)] = LOG
    if leaves:
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                for dy in (h - 2, h - 1):
                    if (dx, dz) != (0, 0):
                        blocks[(bx + dx, by + dy, bz + dz)] = LEAF


def test_standing_and_safety():
    b = _ground()
    assert standing_y(b, 3, 3, 66, 60) == 64
    assert spot_problem(b, 3, 64, 3) is None
    b[(5, 63, 3)] = "minecraft:water"
    assert "fluid" in spot_problem(b, 3, 64, 3)
    b = _ground()
    for y in range(58, 64):  # a 6-deep pit beside the spot
        for d in (b.pop((4, y, 3), None),):
            pass
    assert "drop" in spot_problem(b, 3, 64, 3)
    b = _ground()
    b[(3, 64, 3)] = "minecraft:tall_grass"  # plants are walked through
    assert standing_y(b, 3, 3, 66, 60) == 64 and spot_problem(b, 3, 64, 3) is None
    b[(3, 63, 3)] = LEAF  # never stand on leaves
    assert spot_problem(b, 3, 64, 3) is not None


def test_trunks_need_ground_and_height():
    b = _ground()
    _tree(b)
    b[(6, 64, 6)] = LOG  # a lone log on the ground is no trunk
    assert trunk_bases(b) == [(0, 64, 0)]


def test_facing_follows_f3_conventions():
    assert facing((0, 0, 0), (0, 0, 5)) == (0.0, 0.0)  # south
    assert facing((0, 0, 0), (-5, 0, 0)) == (90.0, 0.0)  # west
    assert facing((0, 0, 0), (5, 0, 0))[0] == -90.0  # east
    assert facing((0, 0, 0), (0, -5, 5))[1] == 45.0  # down is positive


def test_tree_spots_respect_distance_and_sight():
    b = _ground()
    _tree(b)
    spots = tree_spots(b, (0, 64, 0), dmin=3, dmax=6, need_sight=True)
    assert spots
    for (x, y, z), yaw, pitch in spots:
        assert 3 <= (x * x + z * z) ** 0.5 <= 6 and y == 64
        assert line_of_sight(b, (x + 0.5, y + 1.62, z + 0.5), (0, 65, 0))
    wall = dict(b)
    for z in range(-12, 13):
        for y in (64, 65, 66):
            wall[(2, y, z)] = "minecraft:stone"  # a wall east of the trunk blocks the view from that side
    seen = {p for p, _, _ in tree_spots(wall, (0, 64, 0), dmin=3, dmax=6, need_sight=True)}
    assert seen and all(p[0] < 2 for p in seen)
    assert any(p[0] > 2 for p, _, _ in tree_spots(wall, (0, 64, 0), dmin=3, dmax=6, need_sight=False))


def test_flat_spots():
    b = _ground()
    assert (0, 64, 0) in flat_spots(b, (0, 64, 0), radius=1)


def test_restore_commands_put_logs_back_bottom_up_with_state():
    before = {(0, 64, 0): LOG, (0, 65, 0): LOG, (1, 63, 0): G}
    states = {(0, 64, 0): {"axis": "y"}, (0, 65, 0): {"axis": "y"}}
    after = {(1, 63, 0): G, (2, 64, 0): "minecraft:crafting_table"}
    cmds = restore_commands(before, states, after, {})
    assert cmds == [
        "/setblock 0 64 0 minecraft:birch_log[axis=y]",
        "/setblock 2 64 0 minecraft:air",
        "/setblock 0 65 0 minecraft:birch_log[axis=y]",
    ]
    assert restore_commands(before, states, dict(before), dict(states)) == []


def _sample(t: float, y: float, *, ground=True, water=False, hp=20.0) -> OracleSample:
    return OracleSample(t, 100, False, {"pos": [0.0, y, 0.0], "on_ground": ground, "in_water": water, "in_lava": False, "fall_distance": 0.0, "health": hp, "air": 300})


def test_scorer_counts_falls_water_and_damage_only_while_active():
    sc = TrialScorer()
    sc.on_sample(_sample(0.0, 64))
    sc.on_event({"event": "damage", "data": {"target": {"is_player": True}, "source": "fall", "health_lost": 2.0}})
    assert sc.result()["falls"] == 0 and sc.result()["damage_total"] == 0  # setup (teleport) is not scored
    sc.active = True
    for i, (y, g) in enumerate([(64, True), (63, True), (62.5, False), (59, True), (58, True), (58, False)]):
        sc.on_sample(_sample(1.0 + i * 0.25, y, ground=g))
    sc.on_sample(_sample(3.0, 57.5, ground=False, water=True))
    sc.on_sample(_sample(3.25, 57.5, ground=False, water=True))
    sc.on_sample(_sample(3.5, 58, ground=True))
    sc.on_event({"event": "damage", "data": {"target": {"is_player": True}, "source": "drown", "health_lost": 1.0}})
    sc.on_event({"event": "damage", "data": {"target": {"is_player": False}, "source": "player", "health_lost": 5.0}})
    r = sc.result()
    assert r["falls"] == 1 and r["fall_heights"] == [4.0]  # 63 -> 59; one-block steps are not falls
    assert r["water_contacts"] == 1 and r["water_s"] == 0.25
    assert r["damage"] == {"drown": 1.0} and r["damage_total"] == 1.0


def test_dashboard_groups_by_version_executor_variant():
    rows = [
        {"task": "T1", "version": "v0", "executor": "scripted", "variant": "random", "vision": True, "success": True, "outcome": "passed", "igt_s": 40.0, "wall_s": 90, "falls": 0, "water_contacts": 0, "model_calls": 2},
        {"task": "T1", "version": "v0", "executor": "scripted", "variant": "random", "vision": True, "success": True, "outcome": "passed", "igt_s": 60.0, "wall_s": 110, "falls": 1, "water_contacts": 0, "model_calls": 4},
        {"task": "T1", "version": "v0", "executor": "scripted", "variant": "random", "vision": True, "success": False, "outcome": "timeout", "cause": "IGT budget", "igt_s": 120.0, "wall_s": 300, "falls": 0, "water_contacts": 2, "model_calls": 6},
        {"task": "T1", "version": "v1", "executor": "rocket", "variant": "facing", "vision": False, "success": True, "outcome": "passed", "igt_s": 10.0, "wall_s": 30},
    ]
    s = summarize(rows[:3])
    assert s["n"] == 3 and s["success"] == 2 and s["igt_median"] == 50.0 and s["falls"] == 1 and s["water"] == 2 and s["model_calls"] == 4.0
    md = render_dashboard(rows)
    assert "## T1 wood.one_log" in md
    assert "| v0 | scripted + coded | random | on | os / validation | 3 | 2/3 (67%) | 50.0 |" in md
    assert "| v1 | rocket + coded | facing | off | os / validation | 1 | 1/1 (100%) | 10.0 |" in md
    assert "timeout: IGT budget x1" in md


def test_box_tiles_cover_the_box_in_listings_under_the_limit():
    lo, hi = (-18, 60, -18), (18, 69, 18)  # a 6-15-block tree spot's sample box: 37 x 10 x 37 = 13690 cells
    tiles = box_tiles(lo, hi)
    assert len(tiles) >= 4
    cells = 0
    for a, b in tiles:
        n = (b[0] - a[0] + 1) * (b[1] - a[1] + 1) * (b[2] - a[2] + 1)
        assert n <= 4096 and a[1:] == lo[1:] and b[1:] == hi[1:]
        cells += n
    assert cells == 37 * 10 * 37 and tiles[0][0][0] == -18 and tiles[-1][1][0] == 18
    assert box_tiles((0, 0, 0), (2, 2, 2)) == [((0, 0, 0), (2, 2, 2))]


def test_dashboard_labels_the_tree_distance_band():
    rows = [{"task": "T1", "version": "v1", "executor": "scripted", "variant": "random", "vision": True, "success": True, "outcome": "passed", "igt_s": 12.0, "wall_s": 30, "dist": [6.0, 15.0], "woods": ["oak", "birch"]}]
    assert "| v1 (trees 6-15 b, oak/birch) | scripted + coded | random | on | os / validation | 1 | 1/1 (100%) | 12.0 |" in render_dashboard(rows)


def test_task_catalogue():
    assert get_task("t1") is TASKS["T1"] and get_task("wood.one_log") is TASKS["T1"]
    spec = TASKS["T3"].spec("scripted", 2)
    assert spec.setup.variant == 2 and spec.declared_extra == {"hotbar.0": ("minecraft:oak_log", 3)}
    assert spec.goal.objectives[0]["target"] == "overworld.craft_kit"
    rk = TASKS["T1"].spec("rocket", 0).goal.objectives[0]
    assert rk["target"] == "policy_rocket.interact" and rk["params"]["interaction"] == "mine"
    from rsg.policy_rocket.skills import RocketInteractParams

    RocketInteractParams(**rk["params"])  # the rocket goal is a valid skill call
    with pytest.raises(ValueError):
        TASKS["T3"].goal("rocket")


# --- one offline trial, end to end ------------------------------------------------------------------------------------


async def test_one_trial_end_to_end_is_set_up_scored_and_restored(tmp_path: Path) -> None:
    await _one_trial(tmp_path)


async def test_one_background_training_trial_freezes_ticks_for_thinking(tmp_path: Path) -> None:
    """``--background --mode training``: TRAINING / TRAINER, the arena holds SYNC_STEPPING, think
    pauses freeze ticks (no pause menu), the body comes from the background-input factory (never
    activating the game window) and the row records input path and mode."""
    r, server = await _one_trial(tmp_path, mode="training", background=True)
    assert r["input_path"] == "mod" and r["mode"] == "training/trainer" and r["think_pause"] == "tick_freeze", r
    assert server.tick["frozen"] is False  # nothing left frozen after the attempt
    md = (tmp_path / "bench" / "dashboard.md").read_text()
    assert r["capture_path"] and f"| mod (frames {r['capture_path']}) / training (tick) |" in md
    summary = json.loads((Path(r["evidence_dir"]) / "summary.json").read_text())
    assert summary["think_pause"]["mode"] == "tick_freeze" and summary["mode"] == "training/trainer"


async def _one_trial(tmp_path: Path, *, mode: str = "validation", background: bool = False) -> Any:
    from rsg.core.config import PathsConfig, Settings
    from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
    from rsg.practice import PracticeOracleClient
    from rsg.practice.testing import FakePracticeServer, FakeWorld, default_player

    import importlib.util

    spec_ = importlib.util.spec_from_file_location("_seg_harness", Path(__file__).with_name("test_segment_harness.py"))
    seg = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(seg)  # type: ignore[union-attr]
    SCENARIO, _fake_body_factory = seg.SCENARIO, seg._fake_body_factory

    blocks = _ground(r=14)
    _tree(blocks, (0, 64, 0))
    player = default_player()
    player.update({"pos": [0.5, 64.0, 0.5], "on_ground": True, "inventory": [], "armor_slots": {"head": None, "chest": None, "legs": None, "feet": None}, "offhand": None})
    world = FakeWorld(player=player)
    world.blocks = [{"pos": list(p), "id": b, "state": {"axis": "y"} if b == LOG else {}, "category": None} for p, b in blocks.items()]
    rm, role = (RunMode.TRAINING, ProcessRole.TRAINER) if mode == "training" else (RunMode.VALIDATION, ProcessRole.VALIDATOR)
    rs = install_ruleset(Ruleset.for_mode(rm, role, tier=TimingTier.PAUSE, run_id="test-segment"))
    settings = Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration", runs_dir=tmp_path / "runs"))
    holder: dict[str, Any] = {}
    bg_made: list[Any] = []

    class _Bg:
        def __init__(self, ruleset: Any) -> None:
            bg_made.append(ruleset)
            self.body_factory = _fake_body_factory(holder)
            self.activate = lambda: {"ok": True, "reason": "background input: the game window is not activated"}
    async with FakePracticeServer(world=world, scenarios=[SCENARIO]) as server:

        def arena_factory(ruleset: Any, **kw: Any) -> BenchArena:
            toks = [ruleset.require(Channel.MINEFLAYER_STATE_FULL), ruleset.require(Channel.COMMANDS)]
            client = PracticeOracleClient(*toks, config=server.client_config(), env=server.env())
            if ruleset.allows(Channel.SYNC_STEPPING):
                from rsg.practice.training import grant_tick_control

                grant_tick_control(ruleset, client)  # as BenchArena.for_task: TrainingMode mints the token
            a = BenchArena(client, **kw)
            holder["arena"] = a
            return a

        async def script() -> None:
            await asyncio.sleep(2.5)
            for _ in range(200):
                await asyncio.sleep(0.05)
                world.world["igt_ticks"] += 1
                if world.world["igt_ticks"] % 40 == 0:
                    break
            for _ in range(200):  # the scorer starts with the trial (after the setup teleport)
                if "arena" in holder and holder["arena"].scorer.active:
                    break
                await asyncio.sleep(0.05)
                world.world["igt_ticks"] += 1
            server.publish_event("damage", {"target": {"is_player": True}, "source": "fall", "health_lost": 1.5})
            world.blocks = [b for b in world.blocks if tuple(b["pos"]) != (0, 64, 0)]  # the bottom log was chopped
            world.player["inventory"] = [{"slot": 0, "item": "minecraft:birch_log", "count": 1, "damage": 0, "max_damage": 0, "nbt": None}]
            while True:
                await asyncio.sleep(0.05)
                world.world["igt_ticks"] += 1

        bg = asyncio.create_task(script())
        try:
            rows = await run_batch(
                TASKS["T1"], n=1, executor="scripted", variant="facing", settings=settings, out=tmp_path / "bench", version="test", seed=3, anchors=(0,),
                arena_factory=arena_factory,
                options_kw={"calibrate": False, "halt_grace_s": 10.0, "frame_period_s": 1.0},
                director_kw={} if background else {"body_factory": _fake_body_factory(holder), "activate": lambda: {"ok": True}},
                mode=mode,
                background=background,
                background_factory=_Bg,
            )
        finally:
            bg.cancel()
    assert len(rows) == 1
    assert bool(bg_made) is background
    r = rows[0]
    assert r["outcome"] == "passed" and r["success"] is True, r
    assert r["damage"] == {"fall": 1.5}, (r.get("sampling"), r["igt_s"], r["wall_s"])
    spot = r["spot"]
    assert spot["target"] == [0, 64, 0] and 3 <= ((spot["pos"][0]) ** 2 + spot["pos"][2] ** 2) ** 0.5 <= 8
    cmds = server.commands
    assert any(c.startswith("/tp @p ") for c in cmds) and "/clear @p" in cmds
    assert "/setblock 0 64 0 minecraft:birch_log[axis=y]" in cmds  # the world was put back
    assert r["restore"]["restored"] >= 1
    out = tmp_path / "bench"
    assert load_rows(out / "results.jsonl")[0]["attempt_id"] == r["attempt_id"]
    assert "| test (trees 3-8 b) | scripted + claude picker | facing |" in (out / "dashboard.md").read_text() and r["arbiter"] == "llm" and r["dist"] == [3.0, 8.0]
    assert json.loads((Path(r["evidence_dir"]) / "bench.json").read_text())["task"] == "T1"
    return r, server


def test_task_notes_are_shown_under_the_task_table(tmp_path):
    from rsg.live.bench import write_dashboard

    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "T1.md").write_text("Root causes: FOV 70 vs 110.\n")
    (tmp_path / "results.jsonl").write_text(json.dumps({"task": "T1", "version": "v1", "executor": "scripted", "variant": "random", "vision": True, "success": True, "outcome": "passed", "igt_s": 12.0, "wall_s": 30}) + "\n")
    md = write_dashboard(tmp_path).read_text()
    assert md.index("| v1 | scripted") < md.index("Root causes: FOV 70 vs 110.")


def test_dashboard_input_label_shows_the_capture_path() -> None:
    """Background rows read frames from the mod (or the window image): the column says which."""
    from rsg.live.bench import input_mode_label

    assert input_mode_label({"input_path": "mod", "capture_path": "mod", "mode": "training/trainer", "think_pause": "tick_freeze"}) == "mod (frames mod) / training (tick)"
    assert input_mode_label({"input_path": "mod", "capture_path": "window", "mode": "validation/validator"}) == "mod (frames window) / validation"
    assert input_mode_label({}) == "os / validation"


# --- gait: the walk task W1 and the per-walk gait metrics (requests.md 14:58) ----------------------------------------


def test_walk_line_follows_steps_and_refuses_water_and_cliffs():
    from rsg.live.bench import walk_line

    b = _ground(r=30)
    for x in range(5, 9):  # a 1-high bank across the line
        for z in range(-2, 3):
            b[(x, 64, z)] = G
    w = walk_line(b, (0, 64, 0), (20, 0))
    assert w is not None and w["target"] == (20, 64, 0) and w["step_ups"] == 1 and w["step_downs"] == 1
    b[(12, 63, 1)] = "minecraft:water"  # water beside the line
    assert walk_line(b, (0, 64, 0), (20, 0)) is None
    del b[(12, 63, 1)]
    for x in range(14, 16):  # a 4-deep cut across the line
        for z in range(-2, 3):
            for y in range(60, 64):
                b.pop((x, y, z), None)
    assert walk_line(b, (0, 64, 0), (20, 0)) is None


def test_scorer_counts_oracle_step_ups_and_path():
    sc = TrialScorer()
    sc.active = True
    for i, (x, y, g) in enumerate([(0, 64, True), (1, 64, True), (2, 64.8, False), (2.5, 65, True), (3.5, 65, True), (4.5, 64, True)]):
        s = _sample(1.0 + i * 0.25, y, ground=g)
        s.player["pos"] = [x, y, 0.0]
        sc.on_sample(s)
    r = sc.result()
    assert r["oracle_step_ups"] == 1 and r["oracle_step_downs"] == 1 and r["oracle_path_blocks"] == 4.5


def test_walk_task_retargets_goal_and_gate_after_setup():
    t = get_task("W1")
    spec = t.spec("scripted", 0)
    s2 = t.retarget(spec, Spot((0, 64, 0), 10.0, 0.0, target=(20, 65, -3)))
    obj = s2.goal.objectives[0]
    assert obj["target"] == "overworld.walk_to" and obj["params"]["x"] == 20.5 and obj["params"]["z"] == -2.5
    p = s2.exit_gate.all_of[0]
    assert p.kind == "near" and p.pos == (20.5, 65.0, -2.5) and p.radius == 1.0
    assert get_task("T1").retarget(spec, Spot((0, 64, 0), 0.0, 0.0, target=(1, 64, 1))) is spec


def test_gait_metrics_come_from_gait_report_events_and_reach_the_dashboard(tmp_path):
    from rsg.core.events import GaitReport
    from rsg.live.bench import gait_from_events, summarize_gait

    ev = tmp_path / "ev"
    ev.mkdir()
    m1 = {"sneak_toggles": 1, "jumps": 2, "step_jumps": 2, "stops": 0, "glances": 0, "probe_tracks": 3, "stalls": 0, "ticks": 100, "sneak_ticks": 10, "blocks": 20.0}
    m2 = {**m1, "jumps": 0, "step_jumps": 0, "sneak_toggles": 0, "ticks": 40, "blocks": 4.0}
    with (ev / "events.jsonl").open("w") as fh:
        for ok, m in ((True, m1), (False, m2)):
            fh.write(json.dumps(GaitReport(ok=ok, reason="core.ok" if ok else "motor.blocked", metrics=m).to_record()) + "\n")
        fh.write(json.dumps({"kind": "skill_finished", "skill": "x"}) + "\n")
    g = gait_from_events(ev)
    assert g["walks"] == 2 and g["walks_ok"] == 1 and g["reasons"] == ["motor.blocked"]
    assert g["blocks"] == 24.0 and g["ticks"] == 140 and g["bps_igt"] == round(24.0 / 7.0, 2) and g["jumps_per_10"] == round(20 / 24, 2)
    assert gait_from_events(tmp_path) is None
    row = {"task": "W1", "version": "v", "executor": "scripted", "variant": "random", "outcome": "passed", "success": True, "igt_s": 7.0, "wall_s": 9.0,
           "gait": {**g, "jumps_not_steps": 0}, "motor_fast_path": {"fast_ms": {"p50": 11.0}}, "input_path": "mod", "capture_path": "mod", "mode": "training/trainer"}
    sg = summarize_gait([row])
    assert sg["bps_igt"] == g["bps_igt"] and sg["step_jumps"] == 2 and sg["fast_ms_p50"] == 11.0
    md = render_dashboard([row])
    assert "| jumps onto confirmed steps |" in md and "| 2/2 |" in md


def test_dashboard_executor_names_the_skill_picker():
    from rsg.live.bench import executor_label

    base = {"task": "T1", "version": "v9", "executor": "scripted", "variant": "random", "vision": True, "success": True, "outcome": "passed", "igt_s": 12.0, "wall_s": 30}
    assert executor_label({**base, "arbiter": "llm"}) == "scripted + claude picker"
    assert executor_label({**base, "arbiter": "coded"}) == "scripted + coded"
    assert executor_label(base) == "scripted + coded"  # rows from before the field ran the coded scheduler
    md = render_dashboard([{**base, "arbiter": "llm"}, {**base, "arbiter": "coded"}])
    assert "| v9 | scripted + claude picker | random |" in md and "| v9 | scripted + coded | random |" in md  # two groups


def test_bench_parser_defaults_to_the_claude_picker():
    from rsg.live.bench import parser

    assert parser().parse_args(["run", "T1"]).arbiter == "llm"
    assert parser().parse_args(["run", "T1", "--arbiter", "coded"]).arbiter == "coded"


def test_realtime_tier_rows_are_labelled_and_allow_the_claude_models_to_run():
    from rsg.core.config import Settings
    from rsg.live.bench import input_mode_label, parser, realtime_settings
    from rsg.vision_advisor.advisor import VisionAdvisorConfig

    s = realtime_settings(Settings())
    assert s.models.llm_arbiter.allow_realtime and s.vision.allow_realtime
    assert VisionAdvisorConfig.from_settings(s).allow_realtime
    assert not VisionAdvisorConfig.from_settings(Settings()).allow_realtime
    row = {"input_path": "mod", "capture_path": "mod", "mode": "training/trainer", "think_pause": "none", "tier": "realtime"}
    assert input_mode_label(row) == "mod (frames mod) / training realtime (no think pauses)"
    assert input_mode_label({**row, "tier": "pause", "think_pause": "tick_freeze"}) == "mod (frames mod) / training (tick)"
    assert parser().parse_args(["run", "T1"]).tier == "pause"
    assert parser().parse_args(["run", "T1", "--tier", "realtime"]).tier == "realtime"


def test_an_interrupted_trial_ends_the_batch():
    from rsg.live.bench import BATCH_STOP_OUTCOMES

    assert "aborted" in BATCH_STOP_OUTCOMES and "refused" in BATCH_STOP_OUTCOMES
    assert "timeout" not in BATCH_STOP_OUTCOMES and "failed" not in BATCH_STOP_OUTCOMES


def test_the_wall_budget_can_be_capped_per_batch():
    from rsg.live.bench import parser

    assert parser().parse_args(["run", "T2"]).wall_budget is None
    assert parser().parse_args(["run", "T2", "--wall-budget", "420"]).wall_budget == 420.0
    spec = TASKS["T2"].spec("scripted", 0)
    assert spec.wall_budget_s == max(180.0, 240.0 * 5 + 60.0)
    assert spec.model_copy(update={"wall_budget_s": 420.0}).wall_budget_s == 420.0
