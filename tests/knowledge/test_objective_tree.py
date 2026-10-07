"""The objective tree (docs/OBJECTIVE_TREE.md), pure module: instantiation from the shipped YAML, evidence
completion (parity with the ladder), routes and deadlines, deaths, held tools, stuck and code steering,
edit-op validation and rejection, rendering size."""

import dataclasses
import json
import random

import pytest

from rsg.commander.dsl import item_members
from rsg.core.knowledge import estimate_tokens, load_phase_table
from rsg.knowledge.objective_tree import STEER_AFTER, TREE_MAX_TOKENS, GraphStep, ObjectiveTree, TreeOp, milestone_items, milestone_target
from rsg.knowledge.progression import Ladder, LandmarkRef, Situation, default_progression, lint_tree_data

LADDER = Ladder(default_progression(), item_members)
PHASES = load_phase_table()
TABLE = LandmarkRef("crafting_table", -1984, 51, -1984 + 2107, "minecraft:overworld")
BEST = {"minecraft:birch_log": 3, "minecraft:birch_planks": 3, "minecraft:cobblestone": 22, "minecraft:stick": 2, "minecraft:wooden_pickaxe": 1}


def tree(**kw) -> ObjectiveTree:
    return ObjectiveTree(LADDER, PHASES, **kw)


def sit(inv=None, igt=891.0, **kw) -> Situation:
    base = dict(igt_s=igt, phase="overworld_kit", inventory=inv, pos=(-1982.5, 50.0, 123.5), dim="overworld", day_tick=16432, hunger=20, health=20.0)
    base.update(kw)
    return Situation(**base)


def table_sit(inv=BEST, igt=891.0, **kw) -> Situation:
    return sit(inv, igt, landmarks=(LandmarkRef("crafting_table", -1984, 51, 123, "minecraft:overworld"),), **kw)


def fail(t: ObjectiveTree, n: int, reason: str = "motor.screen_unreadable", igt0: float = 900.0, s=table_sit) -> None:
    for i in range(n):
        t.charge("FAILED", reason)
        t.tick(s(igt=igt0 + 5 * i))


# --- instantiation ---------------------------------------------------------------------------------------------------


def test_instantiates_from_the_shipped_yaml():
    t = tree()
    phases = t.root.children
    assert [p.id for p in phases] == ["overworld_kit", "portal", "nether_search", "pearls", "fortress", "exit_locate", "stronghold", "end_arrival", "dragon"]
    ms = t.milestone_nodes()
    assert len(ms) == 37 and [m.id for m in ms] == [m.id for m in LADDER.data.milestones]
    ors = [m for m in ms if m.kind == "OR"]
    assert sorted(m.id for m in ors) == ["cobblestone_3", "iron_ore", "lava_found", "pearls_12", "structure_bearing"]
    for m in ors:  # the default route is chosen by code
        assert m.chosen is not None and m.chosen.by == "code" and m.chosen.child in {c.id for c in m.children}
    for n in t.root.walk():  # every leaf has evidence
        if n.kind == "LEAF":
            assert n.done_when, n.id
    assert phases[0].do == ("budget 8-14m",)
    assert lint_tree_data(LADDER.data, PHASES) == []


def test_procedures_resolve_and_every_step_has_code_evidence():
    pf = LADDER.data
    for m in pf.milestones:
        for sp in m.splits:
            steps = pf.procedures[sp]
            assert 1 <= len(steps) <= 6
            assert steps[-1].done == "milestone" or steps[-1].done
            for st in steps[:-1]:
                assert st.done != "milestone" and all(w.model_dump(exclude_defaults=True) for w in st.done)


# --- evidence ----------------------------------------------------------------------------------------------------------

ITEMS = ["minecraft:oak_log", "minecraft:birch_planks", "minecraft:crafting_table", "minecraft:stick", "minecraft:wooden_pickaxe", "minecraft:stone_pickaxe", "minecraft:cobblestone", "minecraft:stone_axe", "minecraft:iron_ore", "minecraft:iron_ingot", "minecraft:furnace", "minecraft:bucket", "minecraft:water_bucket", "minecraft:flint", "minecraft:flint_and_steel", "minecraft:iron_pickaxe", "minecraft:shield", "minecraft:oak_boat", "minecraft:white_bed", "minecraft:golden_boots", "minecraft:ender_pearl", "minecraft:blaze_rod", "minecraft:ender_eye"]
LMS = ["crafting_table", "furnace", "lava", "water", "bed", "bastion", "fortress", "nether_portal", "stronghold_estimate", "portal_room"]
LEDGER = ["ow.logs", "ow.iron_8", "portal.lava_found", "portal.frame_cast", "portal.lit", "portal.respawn_set", "nether.portal_walled", "nether.bastion_bearing", "pearls.pearls_12", "fortress.rods_7", "exit.eyes_crafted", "exit.overworld_return", "exit.estimate", "stronghold.portal_room", "end.inside_ring", "dragon.killed"]


def fuzz_sit(rng: random.Random) -> Situation:
    inv = {i: rng.choice([0, 0, 1, 2, 3, 8, 14, 22, 64]) for i in rng.sample(ITEMS, rng.randint(0, 10))}
    lms = tuple(LandmarkRef(k, rng.uniform(-50, 50), 60, rng.uniform(-50, 50), None) for k in rng.sample(LMS, rng.randint(0, 3)))
    return Situation(igt_s=rng.uniform(0, 4000), phase=rng.choice(["overworld_kit", "portal", "nether_search", None]), inventory=inv, pos=(0.0, rng.uniform(5, 90), 0.0), dim=rng.choice(["overworld", "the_nether", "the_end"]), landmarks=lms, milestones=frozenset(rng.sample(LEDGER, rng.randint(0, 3))), food_points=rng.choice([None, 50.0, 300.0]))


def test_evidence_gives_the_ladders_done_set_over_fuzzed_situations():
    rng = random.Random(7)
    for _ in range(400):
        s = fuzz_sit(rng)
        t = tree()
        t.tick(s)
        assert t.done_milestones() == LADDER.done_set(s)


def test_done_is_sticky_and_implies_and_evidence_lines_name_the_reading():
    t = tree()
    t.tick(table_sit())
    d = t.done_milestones()
    assert {"logs", "crafting_table", "wooden_pickaxe", "cobblestone_3", "cobblestone_16"} <= d and "stone_pickaxe" not in d
    assert t.node("cobblestone_3").evidence.startswith("inv cobblestone 22>=3") and t.node("cobblestone_3").evidence_kind == "inv"
    assert t.node("crafting_table").evidence_kind == "landmark"
    ore = dict(BEST, **{"minecraft:stone_pickaxe": 1, "minecraft:iron_ore": 8})
    t.tick(table_sit(ore, igt=950))
    assert "iron_ore" in t.done_milestones()
    t.tick(table_sit(dict(BEST, **{"minecraft:stone_pickaxe": 1}), igt=960))  # ore in the furnace: still done
    assert "iron_ore" in t.done_milestones()
    assert t.active_ms != "iron_ore"


def test_unverified_landmarks_are_the_hooks_job_but_a_far_table_is_no_table():
    t = tree()
    far = sit({"minecraft:oak_log": 3}, landmarks=(LandmarkRef("crafting_table", 500, 60, 500, None),))
    t.tick(far)
    assert "crafting_table" in t.done_milestones()  # a placed table is the milestone (landmark), wherever it is
    assert t.active_ms == "wooden_pickaxe"


# --- deaths, held tools, phases -----------------------------------------------------------------------------------------


def test_death_reopens_only_inventory_evidence_and_puts_recovery_first():
    t = tree()
    kit = dict(BEST, **{"minecraft:stone_pickaxe": 1})
    t.tick(table_sit(kit, milestones=frozenset({"ow.logs"})))
    assert t.node("lava_found").chosen.child == "lava_found.surface_lava"
    t.apply_ops([TreeOp("choose", node="lava_found", alt="cave_lava", why="no surface lava here")], role="escalation")
    t.charge("FAILED", "overworld.no_source")
    fails_before = t.node(t.active_leaf).failed
    t.on_death(920.0, "lava")
    assert t.node(t.active_leaf).failed == fails_before + 1 if t.active_leaf != "death_recovery" else True
    t.tick(table_sit({}, igt=925.0, milestones=frozenset({"ow.logs"})))
    d = t.done_milestones()
    assert "crafting_table" in d and t.node("crafting_table").evidence_kind == "landmark"  # landmark evidence stays
    assert "logs" in d and t.node("logs").evidence_kind == "ledger"  # ledger evidence stays
    assert "wooden_pickaxe" not in d and "cobblestone_3" not in d and "stone_pickaxe" not in d
    assert t.active_leaf == "death_recovery" and t.active_path() == ["run", "death_recovery"]
    assert t.node("lava_found").chosen.child == "lava_found.cave_lava"  # what the attempt learned survives
    assert any("death:lava" in n.reasons for n in t.root.walk())
    txt = t.render(table_sit({}, igt=925.0))
    assert "path: run > death_recovery" in txt and "despawn" in txt
    t.tick(table_sit(kit, igt=990.0))  # the inventory came back
    assert t.recovery is None and t.active_leaf != "death_recovery"
    t2 = tree()
    t2.tick(table_sit(kit))
    t2.on_death(920.0)
    t2.tick(table_sit({}, igt=920.0 + 301))
    assert t2.recovery is None  # the 5:00 window passed


def test_a_held_tool_reopens_after_three_missed_reads_with_the_rebuild_flag():
    t = tree()
    kit = dict(BEST, **{"minecraft:stone_pickaxe": 1})
    t.tick(table_sit(kit))
    assert "stone_pickaxe" in t.done_milestones()
    for i in range(2):
        t.tick(table_sit(BEST, igt=900 + i))
        assert "stone_pickaxe" in t.done_milestones()
    t.tick(table_sit(BEST, igt=903))
    n = t.node("stone_pickaxe")
    assert n.status != "done" and "rebuild" in n.flags and t.active_ms == "stone_pickaxe"
    assert "lost kit, rebuild" in t.render(table_sit(BEST, igt=903))


def test_phases_before_the_supervisors_phase_are_done():
    t = tree()
    t.tick(sit({"minecraft:flint_and_steel": 1, "minecraft:water_bucket": 1}, phase="portal"))
    assert t.node("overworld_kit").status == "done" and t.node("overworld_kit").evidence_kind == "phase"
    assert t.node("portal").status == "active"


# --- routes and deadlines -------------------------------------------------------------------------------------------------


def test_deadline_switches_the_route_and_locks_the_old_one():
    t = tree()
    kit = dict(BEST, **{"minecraft:stone_pickaxe": 1})
    t.tick(table_sit(kit))
    assert t.node("iron_ore").chosen.child == "iron_ore.cave_walls"
    assert t.on_fallback("ow.staircase_y40_50", "ow.iron_deadline", 480.0) == "iron_ore.strip_mine"
    io = t.node("iron_ore")
    assert io.chosen.child == "iron_ore.strip_mine" and io.chosen.by == "deadline:ow.iron_deadline"
    r = t.apply_ops([TreeOp("choose", node="iron_ore", alt="cave_walls", why="cave right here")])
    assert not r[0].accepted and "switched away by deadline ow.iron_deadline" in r[0].reason
    assert any(row["kind"] == "tree_status" and row["by"] == "deadline:ow.iron_deadline" for row in t.rows)
    assert t.on_fallback("core.forced_replan", "ow.kit_deadline") is None  # no route names it
    # the cave-lava fallback through FallbackTriggered (no deadline id) too
    assert t.on_fallback("portal.cave_lava_y10") == "lava_found.cave_lava"


# --- stuck and code steering ---------------------------------------------------------------------------------------------


def test_stuck_after_three_same_reason_failures_then_code_steers_after_two_decisions():
    t = tree()
    t.tick(table_sit())
    assert t.active_ms == "stone_pickaxe" and t.active_leaf == "stone_pickaxe"
    fail(t, 3)
    n = t.node("stone_pickaxe")
    assert "stuck" in n.flags and t.want_opus() and t.want_opus() is None  # Opus once per episode
    txt = t.render(table_sit(igt=915))
    assert "STUCK stone_pickaxe (screen_unreadable x3)" in txt and "split stone_pickaxe place_table_craft | manual_grid" in txt
    fail(t, STEER_AFTER, igt0=920)  # the model did not steer for 2 decisions
    assert n.children and n.split_by == "code:place_table_craft"
    assert t.node("stone_pickaxe.s.place_table").status == "done"  # the table is right there (verified landmark)
    assert t.active_leaf == "stone_pickaxe.s.open_table"
    assert t.stats["code_steers"] == 1 and t.stats["longest_same_reason_streak"] <= 5


def test_a_twenty_call_failure_loop_is_capped_and_moves_on():
    """Last night one failing step ran about 20 times; unsteered, the tree caps a same-reason streak at 5."""
    t = tree()
    t.tick(table_sit())
    seen = set()
    for i in range(30):
        seen.add(t.active_ms)
        t.charge("FAILED", "motor.screen_unreadable")
        t.tick(table_sit(igt=900 + 5 * i))
    assert t.stats["longest_same_reason_streak"] <= 5
    assert seen - {"stone_pickaxe"}  # after the splits ran out, code blocked it and moved to a ready sibling
    assert t.node("stone_pickaxe").status in ("blocked", "pending", "active")


def test_attempt_budget_without_new_evidence_is_stuck_and_evidence_resets_it():
    t = tree()
    t.tick(table_sit())
    for i, r in enumerate(["a.x", "a.y", "a.z"]):
        t.charge("FAILED", r)
        t.tick(table_sit(igt=900 + i))
    assert "stuck" not in t.node("stone_pickaxe").flags
    t.charge("FAILED", "a.w")
    assert "stuck" in t.node("stone_pickaxe").flags  # 4 tries (the budget) with no evidence change
    t2 = tree()
    t2.tick(table_sit())
    fail(t2, 2)
    t2.tick(table_sit(dict(BEST, **{"minecraft:stick": 4}), igt=990))
    t2.tick(table_sit(dict(BEST, **{"minecraft:stick": 4, "minecraft:stone_pickaxe": 1}), igt=995))
    assert "stone_pickaxe" in t2.done_milestones()


def test_late_flag_and_blocked_auto_unblock():
    t = tree()
    t.tick(table_sit(igt=100))
    assert "late" not in t.node("stone_pickaxe").flags
    t.tick(table_sit(igt=280))
    assert "late" in t.node("stone_pickaxe").flags  # target 3:30 + 60 s
    n = t.node("furnace")
    n.status, n.blocked_igt, n.blocked_fp = "blocked", 280.0, ("a",)
    t.tick(table_sit(igt=300), fp=("a",))
    assert n.status == "blocked"
    t.tick(table_sit(igt=310), fp=("b",))
    assert n.status == "pending" and "situation changed" in n.evidence
    n.status, n.blocked_igt, n.blocked_fp = "blocked", 310.0, None
    t.tick(table_sit(igt=431))
    assert n.status == "pending"


# --- goal-graph expansion -----------------------------------------------------------------------------------------------------


def test_item_milestone_expands_into_goal_graph_steps_without_duplicating_milestones():
    from rsg.commander.tree_hook import TreeHook

    hook = TreeHook()
    t = hook.tree
    inv = dict(BEST, **{"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1, "minecraft:iron_ore": 8, "minecraft:furnace": 1, "minecraft:cobblestone": 30})
    t.tick(table_sit(inv, igt=500))
    assert t.active_ms == "iron_ingots"
    kids = [c.id for c in t.node("iron_ingots").children]
    assert kids and all(k.startswith("iron_ingots.g.") for k in kids)
    assert "iron_ingots.g.smelt_iron_ingot" in kids
    assert not any(k.endswith(("gather_iron_ore", "craft_furnace", "craft_stone_pickaxe")) for k in kids)  # other milestones' targets
    smelt = t.node("iron_ingots.g.smelt_iron_ingot")
    assert all(r in kids for r in smelt.requires)
    # a step the plan stops needing is done from the inventory
    first = t.active_leaf
    t.tick(table_sit(dict(inv, **{"minecraft:coal": 4}), igt=520))
    if first.endswith("gather_coal"):
        assert t.node(first).status == "done" and t.node(first).evidence_kind == "goal_graph"
    # a one-step plan does not expand (the stone pickaxe at decision #76: the placed table counts as held)
    t3 = TreeHook().tree
    t3.tick(table_sit())
    assert t3.active_leaf == "stone_pickaxe" and not t3.node("stone_pickaxe").children


def test_milestone_items_and_targets():
    m = LADDER.by_id
    assert milestone_items(m["stone_pickaxe"], item_members)[0] == "minecraft:stone_pickaxe"
    assert milestone_items(m["iron_ingots"], item_members) == ("minecraft:iron_ingot",)
    assert milestone_target(m["iron_ingots"], sit({"minecraft:iron_ingot": 3}), LADDER) == {"minecraft:iron_ingot": 5}
    assert milestone_target(m["stone_pickaxe"], sit({}), LADDER) == {"minecraft:stone_pickaxe": 1}
    assert milestone_target(m["portal_lit"], sit({}), LADDER) == {}


# --- model ops ---------------------------------------------------------------------------------------------------------------


def started(**kw) -> ObjectiveTree:
    t = tree(**kw)
    t.tick(table_sit())
    return t


def test_choose_validation():
    t = started()
    rs = t.apply_ops([TreeOp("choose", node="stone_pickaxe", alt="x"), TreeOp("choose", node="lava_found", alt="lava_pool"), TreeOp("choose", node="lava_found", alt="cave_lava", why="caves close by")])
    assert [r.accepted for r in rs] == [False, False, True]
    assert "not an OR node" in rs[0].reason and "not a route" in rs[1].reason
    c = t.node("lava_found").chosen
    assert c.child == "lava_found.cave_lava" and c.by == "model" and c.why == "caves close by"
    t.igt += 61
    r = t.apply_ops([TreeOp("choose", node="lava_found", alt="lava_found.cave_lava")])[0]
    assert not r.accepted and "already the route" in r.reason


def test_abandon_validation():
    t = started()
    rs = t.apply_ops([TreeOp("abandon", node="stone_pickaxe", why="this keeps failing badly"), TreeOp("abandon", node="overworld_kit", why="this keeps failing badly"), TreeOp("abandon", node="iron_ore.cave_walls", why="short")])
    assert not any(r.accepted for r in rs)
    assert "never on a milestone" in rs[0].reason and "never on a milestone" in rs[1].reason and "10 characters" in rs[2].reason
    r = t.apply_ops([TreeOp("abandon", node="iron_ore.cave_walls", why="no caves anywhere near spawn")])[0]
    assert not r.accepted and "2+" in r.reason  # no tries yet
    r = t.apply_ops([TreeOp("abandon", node="iron_ore.cave_walls", why="no caves anywhere near spawn")], role="escalation")[0]
    assert r.accepted and t.node("iron_ore.cave_walls").status == "abandoned" and t.node("iron_ore").chosen.child == "iron_ore.strip_mine"
    t.igt += 61
    r = t.apply_ops([TreeOp("abandon", node="iron_ore.strip_mine", why="no iron at this depth either")], role="escalation")[0]
    assert not r.accepted and "last live route" in r.reason
    # a goal-graph step is never abandoned
    t.by_id["x.g.gather_coal"] = dataclasses.replace(t.node("stone_pickaxe"), id="x.g.gather_coal", template="goal_graph:gather:coal", children=[])
    t.igt += 61
    r = t.apply_ops([TreeOp("abandon", node="x.g.gather_coal", why="coal is far away from here")], role="escalation")[0]
    assert not r.accepted and "goal-graph step" in r.reason


def test_split_validation_and_abandoning_a_split():
    t = started()
    rs = t.apply_ops([TreeOp("split", node="stone_pickaxe", template="strip_mine"), TreeOp("split", node="nope", template="manual_grid")])
    assert "not in stone_pickaxe's splits" in rs[0].reason and "no node" in rs[1].reason
    r = t.apply_ops([TreeOp("split", node="stone_pickaxe", template="manual_grid", why="grid unreadable")])[0]
    assert r.accepted and [c.id for c in t.node("stone_pickaxe").children] == ["stone_pickaxe.s.open_table", "stone_pickaxe.s.fill_grid"]
    t.tick(table_sit(igt=900))
    assert t.active_leaf == "stone_pickaxe.s.open_table"
    t.igt += 61
    r = t.apply_ops([TreeOp("split", node="stone_pickaxe.s.open_table", template="place_table_craft")])[0]
    assert r.accepted  # depth 1 -> its steps at depth 2
    t.igt += 61
    r = t.apply_ops([TreeOp("split", node="stone_pickaxe.s.open_table.s.place_table", template="manual_grid")])[0]
    assert not r.accepted and ("at most 2 levels" in r.reason or "cannot be split" in r.reason)
    # abandon the inner split: its parent is a leaf again and the procedure counts as tried
    t.igt += 61
    t.tick(table_sit(igt=t.igt))
    leaf = t.active_leaf
    assert leaf == "stone_pickaxe.s.open_table.s.open_table"  # its place_table step is done (the table is there)
    t.charge("FAILED", "motor.screen_unreadable")
    t.charge("FAILED", "motor.screen_unreadable")
    r = t.apply_ops([TreeOp("abandon", node=leaf, why="the screen never reads the grid")])[0]
    assert r.accepted, r.reason
    p = t.node("stone_pickaxe.s.open_table")
    assert not p.children and "place_table_craft" in p.tried


def test_order_validation_changes_selection_but_never_against_a_dependency():
    t = started()
    rs = t.apply_ops([TreeOp("order", parent="overworld_kit", first=("iron_ore",), why="x"), TreeOp("order", parent="stone_pickaxe", first=("a",))])
    assert "not ready (needs stone_pickaxe)" in rs[0].reason and "no ordered children" in rs[1].reason
    r = t.apply_ops([TreeOp("order", parent="overworld_kit", first=("flint", "furnace"), why="smelt while stuck")])[0]
    assert r.accepted
    t.tick(table_sit(igt=900))
    assert t.active_ms == "flint"


def test_note_and_expand_validation():
    t = started()
    rs = t.apply_ops([TreeOp("note", node="stone_pickaxe", text="table at -1984 51 123"), TreeOp("note", node="stone_pickaxe", text="x" * 121), TreeOp("note", node="stone_pickaxe", text="grid showed planks only")])
    assert [r.accepted for r in rs] == [False, True, False]  # a long note is cut at 120 chars, not rejected (replay 2026-10-07)
    assert "landmarks are recorded by code from F3" in rs[0].reason and "cut to 120" in rs[1].reason and "1 note per node" in rs[2].reason
    assert t.node("stone_pickaxe").notes == ["x" * 120]
    t = started()
    rs = t.apply_ops([TreeOp("note", node="stone_pickaxe", text="word " * 40)])
    assert rs[0].accepted and len(t.node("stone_pickaxe").notes[0]) <= 120 and not t.node("stone_pickaxe").notes[0].endswith(" ")
    r = t.apply_ops([TreeOp("note", node="stone_pickaxe", text="a"), TreeOp("note", node="stone_pickaxe", text="b")])
    assert [x.accepted for x in r] == [True, False] and "1 note per node" in r[1].reason
    for k in "cd":
        t.apply_ops([TreeOp("note", node="stone_pickaxe", text=k)])
    assert t.node("stone_pickaxe").notes == ["a", "c", "d"]  # newest 3
    r = t.apply_ops([TreeOp("expand", node="overworld_kit"), TreeOp("expand", node="portal")])
    assert [x.accepted for x in r] == [True, False]
    txt = t.render(table_sit())
    assert "subtree overworld_kit (expanded once):" in txt and estimate_tokens(txt.split("subtree", 1)[1]) <= 600
    assert "subtree" not in t.render(table_sit())


def test_at_most_three_ops_and_rate_limits_and_rejections_show_on_the_next_block():
    t = started()
    rs = t.apply_ops([TreeOp("note", node="logs", text=str(i)) for i in "abcd"])
    assert [r.accepted for r in rs] == [True, False, False, False]  # one note per node per answer, at most 3 ops
    assert "1 note per node" in rs[1].reason and "at most 3 ops" in rs[3].reason
    t = started()
    t.apply_ops([TreeOp("choose", node="lava_found", alt="cave_lava")])
    r = t.apply_ops([TreeOp("choose", node="lava_found", alt="surface_lava")])[0]
    assert not r.accepted and "per node per 60s" in r.reason
    t.igt += 61
    assert t.apply_ops([TreeOp("choose", node="lava_found", alt="surface_lava")])[0].accepted
    t = started()
    nodes = ["lava_found", "iron_ore", "structure_bearing", "pearls_12"]
    alts = ["cave_lava", "strip_mine", "fortress_first", "warped_forest"]
    for nd, a in zip(nodes, alts):
        assert t.apply_ops([TreeOp("choose", node=nd, alt=a)])[0].accepted
    assert t.apply_ops([TreeOp("order", parent="overworld_kit", first=("flint",))])[0].accepted
    assert t.apply_ops([TreeOp("split", node="stone_pickaxe", template="manual_grid")])[0].accepted  # the 6th
    t.igt += 61  # past the per-node limit, inside the 5-minute window
    r = t.apply_ops([TreeOp("choose", node="lava_found", alt="surface_lava")])[0]
    assert not r.accepted and "structural ops per 5 IGT minutes" in r.reason
    txt = t.render(table_sit())
    assert "ops: choose lava_found surface_lava rejected: rate" in txt
    assert t.stats["ops_rejected"] == 1 and t.stats["ops_accepted"] == 6
    assert any(row["kind"] == "tree_op" and not row["accepted"] for row in t.rows)


def test_the_model_can_never_set_a_status():
    t = started()
    before = {n.id: n.status for n in t.root.walk()}
    rs = t.apply_ops([TreeOp("done", node="stone_pickaxe"), TreeOp("set", node="stone_pickaxe")])
    assert not any(r.accepted for r in rs) and all("unknown op" in r.reason for r in rs)
    assert {n.id: n.status for n in t.root.walk()} == before


# --- rendering ---------------------------------------------------------------------------------------------------------------


def test_render_fits_the_budget_across_fuzzed_trees_and_keeps_the_path():
    rng = random.Random(11)
    for k in range(2000):
        t = tree()
        s = fuzz_sit(rng)
        s = dataclasses.replace(s, phase=rng.choice(["overworld_kit", "portal", None]), day_tick=rng.choice([None, 11000, 15000]), health=rng.choice([20.0, 5.0]), heard=rng.choice([(), ("creeper hisses",)]))
        t.tick(s)
        for _ in range(rng.randint(0, 6)):
            t.charge("FAILED", rng.choice(["motor.screen_unreadable", "overworld.no_source", "core.timeout"]))
            s = dataclasses.replace(s, igt_s=s.igt_s + 5)
            t.tick(s)
        if rng.random() < 0.3:
            t.apply_ops([TreeOp("note", node=t.active_ms or "logs", text="n" * rng.randint(1, 120)), TreeOp("choose", node="lava_found", alt="cave_lava")])
        if rng.random() < 0.1:
            t.on_death(s.igt_s, "lava")
            t.tick(s)
        rel = {"craft": __import__("rsg.knowledge.progression", fromlist=["Reliability"]).Reliability(0, rng.randint(0, 5), "motor.screen_unreadable" * 3)}
        txt = t.render(s, rel)
        assert estimate_tokens(txt) <= TREE_MAX_TOKENS, (k, txt)
        if t.active_leaf is not None:
            assert "\npath: run" in txt


def test_rendered_block_at_decision_76_names_the_stuck_step_and_its_options():
    t = started()
    fail(t, 3)
    txt = t.render(table_sit(igt=915))
    assert txt.startswith("TREE (code-kept") and "path: run > overworld_kit 5/19" in txt and "stone_pickaxe [by 3:30, behind" in txt
    assert "furnace pending, ready" in txt and "next: stone_axe (by 4:40); iron_ore (by 8:00; cave_walls* | strip_mine, deadline ow.iron_deadline -> strip_mine)" in txt
    assert estimate_tokens(txt) <= TREE_MAX_TOKENS


# --- persistence and replay --------------------------------------------------------------------------------------------------


def test_json_md_rows_and_replay_from_rows():
    t = started(sources={"progression.yaml": "abc"})
    t.apply_ops([TreeOp("choose", node="lava_found", alt="cave_lava", why="c"), TreeOp("note", node="stone_pickaxe", text="grid unreadable")])
    t.on_fallback("ow.staircase_y40_50", "ow.iron_deadline")
    fail(t, 3)
    d = t.to_json()
    json.dumps(d)
    assert d["sources_sha256"] == {"progression.yaml": "abc"} and d["active_leaf"] == "stone_pickaxe" and d["root"]["id"] == "run"
    md = t.to_md()
    assert "**stone_pickaxe**" in md and "route cave_lava by model" in md and 'note: "grid unreadable"' in md
    rows = t.drain_rows()
    kinds = {r["kind"] for r in rows}
    assert kinds == {"tree_status", "tree_op"} and not t.rows
    t2 = started()
    assert t2.apply_rows(rows) >= 3
    assert t2.node("lava_found").chosen.child == "lava_found.cave_lava" and t2.node("stone_pickaxe").notes == ["grid unreadable"]
    assert t2.node("iron_ore").chosen.child == "iron_ore.strip_mine"


# --- tuning from the three-arm offline replay (DECISIONS 2026-10-07 [tree] replay) -------------------------------------

KIT = {"minecraft:bucket": 1, "minecraft:water_bucket": 1, "minecraft:flint_and_steel": 1, "minecraft:iron_pickaxe": 1, "minecraft:cobblestone": 64}


def portal_sit(igt=160.0, **kw) -> Situation:
    return sit(KIT, igt, phase="portal", pos=(-78.0, 69.0, -6.0), day_tick=3200, **kw)


def test_a_surface_pool_route_is_never_split_into_a_hand_staircase():
    """S2 replay: code split lava_found.surface_lava into a hand staircase beside a pool in view (4 of 5 runs)."""
    t = tree()
    t.tick(portal_sit())
    assert t.active_ms == "lava_found" and t.node("lava_found").chosen.child == "lava_found.surface_lava"
    assert t.splits_for(t.node("lava_found.surface_lava")) == [] and t.splits_for(t.node("lava_found.cave_lava")) == ["hand_staircase"]
    fail(t, 3, "motor.lava_ahead", igt0=170, s=portal_sit)
    txt = t.render(portal_sit(igt=190))
    assert "STUCK lava_found.surface_lava" in txt and "split" not in txt.split("STUCK", 1)[1].split("\n")[0] and "choose lava_found cave_lava" in txt
    fail(t, STEER_AFTER, "motor.lava_ahead", igt0=200, s=portal_sit)
    assert t.node("lava_found").chosen.child == "lava_found.cave_lava" and not t.node("lava_found.surface_lava").children
    t2 = tree()
    t2.apply_ops([TreeOp("split", node="lava_found.surface_lava", template="hand_staircase")])
    assert not t2.node("lava_found.surface_lava").children


def test_how_keeps_the_situations_tactic_under_a_split_step():
    """F22 / F27 replay: under an aim_and_mine split the block showed only 'look_at the block in the frame' and the
    model wandered for exposed stone; the milestone's dig-here tactic now comes first, then the step."""
    t = tree()
    s = lambda igt=200.0: sit({"minecraft:wooden_pickaxe": 1, "minecraft:stick": 2}, igt, pos=(-1973.0, 67.0, 88.0), landmarks=(LandmarkRef("crafting_table", -1971, 67, 92, "minecraft:overworld"),))  # noqa: E731
    t.tick(s())
    assert t.active_ms == "cobblestone_3"
    t.apply_ops([TreeOp("split", node="cobblestone_3.dig_here", template="aim_and_mine")], role="escalation")
    t.tick(s(205))
    assert t.active_leaf == "cobblestone_3.dig_here.s.aim"
    how = [l for l in t.render(s(206)).split("\n") if l.startswith("  how:")]
    assert len(how) >= 2 and "right here" in how[0] and how[-1].startswith("  how: look_at the block")


def test_order_unblocks_a_ready_sibling_code_blocked_and_relative_ids_resolve():
    t = tree()
    t.tick(table_sit())
    for i in range(30):  # splits run out; code blocks the stone pickaxe and moves on
        t.charge("FAILED", "motor.screen_unreadable")
        t.tick(table_sit(igt=900 + 5 * i))
        if t.node("stone_pickaxe").status == "blocked":
            break
    assert t.node("stone_pickaxe").status == "blocked" and t.active_ms != "stone_pickaxe"
    t.igt += 120
    r = t.apply_ops([TreeOp("order", parent="overworld_kit", first=("stone_pickaxe",))])[0]
    assert r.accepted and t.node("stone_pickaxe").status == "pending"
    t.tick(table_sit(igt=t.igt + 1))
    assert t.active_ms == "stone_pickaxe"
    t3 = tree()
    t3.tick(table_sit())
    t3.apply_ops([TreeOp("split", node="stone_pickaxe", template="place_table_craft")], role="escalation")
    t3.tick(table_sit(igt=905))
    r = t3.apply_ops([TreeOp("note", node=".s.open_table", text="grid shows planks only")])[0]
    assert r.accepted and t3.node("stone_pickaxe.s.open_table").notes == ["grid shows planks only"]


# --- adversarial review 2026-10-07 [tree] ---------------------------------------------------------------------------------


def test_a_no_op_order_does_not_clear_stuck_so_code_still_steers():
    """Re-ordering the active milestone first changed nothing but cleared STUCK: 36 same-reason failures, 0 code steers."""
    t = tree()
    t.tick(table_sit())
    fail(t, 3)
    assert "stuck" in t.node("stone_pickaxe").flags
    r = t.apply_ops([TreeOp("order", parent="overworld_kit", first=("stone_pickaxe",), why="keep going")])[0]
    assert not r.accepted and "already first" in r.reason and "stuck" in t.node("stone_pickaxe").flags
    fail(t, STEER_AFTER, igt0=920)
    assert t.stats["code_steers"] == 1 and t.node("stone_pickaxe").split_by == "code:place_table_craft"


def test_routes_do_not_flip_flop_without_new_evidence():
    """Code and choose ops switched surface_lava <-> cave_lava forever (a 30-failure streak); now a route stuck twice
    with no new evidence is not switched back to and the milestone blocks."""
    t = tree()
    t.tick(portal_sit())
    igt, switches, prev = 170.0, 0, "surface_lava"
    for _ in range(40):
        t.charge("FAILED", "motor.lava_ahead")
        igt += 5
        t.tick(portal_sit(igt=igt))
        c = t.node("lava_found").chosen.child.split(".")[-1]
        switches += c != prev
        prev = c
        if t.node("lava_found").status == "blocked":
            break
    assert t.node("lava_found").status == "blocked" and switches <= 4
    t2 = tree()
    t2.tick(portal_sit())
    igt, acc = 170.0, []
    for k in range(6):
        fail(t2, 3, "motor.lava_ahead", igt0=igt, s=portal_sit)
        igt += 75
        t2.igt = igt
        acc.append(t2.apply_ops([TreeOp("choose", node="lava_found", alt=("cave_lava", "surface_lava")[k % 2], why="w")])[0])
    assert any("stuck 2 times" in r.reason for r in acc if not r.accepted)


def test_a_deadline_unblocks_its_milestone():
    t = tree()
    t.tick(portal_sit())
    ln = t.node("lava_found")
    ln.status, ln.blocked_igt = "blocked", 170.0
    assert t.on_fallback("portal.cave_lava_y10", "portal.surface_lava", 175.0) == "lava_found.cave_lava"
    t.tick(portal_sit(igt=176))
    assert ln.status == "active" and t.active_leaf.startswith("lava_found.cave_lava")
