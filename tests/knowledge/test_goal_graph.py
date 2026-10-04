"""Goal graph: kit iron from facts, bed recipe, ordering, tools, exit gates, tags, unknowns."""

from __future__ import annotations

import pytest

from rsg.core.errors import NotConfigured
from rsg.core.evidence import Evidence
from rsg.core.knowledge import FactBase, PhaseId, load_phase_table
from rsg.core.ledger import InventoryLedger, WriterKey
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.knowledge.goal_graph import (
    PLAN_TOOL,
    GoalGraph,
    Plan,
    call_plan_tool,
    exit_gate_check,
    missing_for_exit_gate,
    plan,
)

KIT_IRON_ITEMS = ["minecraft:bucket", "minecraft:flint_and_steel", "minecraft:iron_pickaxe", "minecraft:shield"]
FULL_KIT = {
    "minecraft:bucket": 1,
    "minecraft:flint_and_steel": 1,
    "minecraft:iron_pickaxe": 1,
    "minecraft:shield": 1,
    "minecraft:stone_axe": 1,
    "minecraft:oak_boat": 1,
    "minecraft:white_bed": 1,
    "minecraft:cobblestone": 64,
    "minecraft:cooked_beef": 12,
}


@pytest.fixture(scope="module")
def table():
    return load_phase_table()


def _assert_ordered(p: Plan) -> None:
    """Every input and tool of a step is held at the start or produced by an earlier step."""
    available = set(p.have)
    for s in p.steps:
        missing = (set(s.inputs) | set(s.tools)) - available
        assert not missing, f"{s.describe()} needs {missing} before it is produced"
        available.add(s.item)


# --- acceptance ----------------------------------------------------------------------------------------------------


def test_kit_needs_exactly_the_kit_iron_fact(graph, repo_facts):
    p = graph.plan(KIT_IRON_ITEMS)
    assert p.total_consumed("minecraft:iron_ingot") == repo_facts.num("kit.iron_ingots") == 8
    assert p.raw_materials["minecraft:iron_ore"] == 8
    smelt = p.steps_of("smelt")
    assert [s.item for s in smelt] == ["minecraft:iron_ingot"] and smelt[0].runs == 8
    assert "kit.iron_ingots" not in p.fact_ids_used  # the plan derives it from recipes, it does not read it
    assert {"recipe.bucket", "recipe.shield", "recipe.iron_pickaxe", "recipe.flint_and_steel"} <= set(p.fact_ids_used)
    _assert_ordered(p)


def test_bed_is_three_wool_and_three_planks(graph):
    p = graph.plan({"minecraft:white_bed": 1})
    bed = next(s for s in p.steps if s.item == "minecraft:white_bed")
    assert bed.inputs == {"minecraft:white_wool": 3, "minecraft:oak_planks": 3}
    assert bed.station == "crafting_table" and "minecraft:crafting_table" in bed.tools
    assert p.raw_materials["minecraft:white_wool"] == 3
    _assert_ordered(p)


def test_tag_targets_resolve_to_route_defaults(graph):
    p = graph.plan({"tag:beds": 1, "tag:boats": 1})
    assert set(p.targets) == {"minecraft:white_bed", "minecraft:oak_boat"}
    assert graph.tag_members("tag:beds") and "minecraft:red_bed" in graph.tag_members("#minecraft:beds")


# --- planning behaviour ------------------------------------------------------------------------------------------


def test_tool_prerequisites_come_before_gathering(graph):
    p = graph.plan({"minecraft:iron_pickaxe": 1})
    order = [s.item for s in p.steps]
    assert order.index("minecraft:wooden_pickaxe") < order.index("minecraft:cobblestone") < order.index("minecraft:stone_pickaxe")
    assert order.index("minecraft:stone_pickaxe") < order.index("minecraft:iron_ore")
    iron_ore = next(s for s in p.steps if s.item == "minecraft:iron_ore")
    assert iron_ore.tools == ("minecraft:stone_pickaxe",) and iron_ore.fact_ids == ("acquire.iron_ore",)
    assert set(p.tools_built) >= {"minecraft:wooden_pickaxe", "minecraft:stone_pickaxe", "minecraft:crafting_table", "minecraft:furnace"}
    _assert_ordered(p)


def test_inventory_shortens_the_plan(graph):
    have = {"minecraft:iron_ingot": 8, "minecraft:stick": 4, "minecraft:oak_planks": 12, "minecraft:flint": 1, "minecraft:crafting_table": 1}
    p = graph.plan(KIT_IRON_ITEMS, have)
    assert p.raw_materials == {}
    assert p.steps_of("gather") == [] and p.steps_of("smelt") == []
    assert sorted(s.item for s in p.steps) == sorted(KIT_IRON_ITEMS)
    assert p.total_consumed("minecraft:iron_ingot") == 8
    _assert_ordered(p)


def test_held_items_satisfy_targets_and_unknown_inventory_plans_as_empty(graph):
    assert graph.plan({"minecraft:shield": 1}, {"minecraft:shield": 1}).steps == ()
    unknown = InventoryLedger(WriterKey("worldmodel"), RunMode.OFFLINE_SIM).snapshot()
    assert not unknown.known
    p = graph.plan({"minecraft:shield": 1}, unknown)
    assert p.have == {} and p.steps  # never assumes an unread inventory


def test_satisfiable_alternative_recipe_is_used(graph):
    p = graph.plan({"minecraft:iron_ingot": 1}, {"minecraft:iron_nugget": 9})
    assert any(s.recipe_id == "recipe.iron_ingot_from_nuggets" for s in p.steps)
    assert "minecraft:iron_ore" not in p.raw_materials


def test_held_wood_type_is_used_for_planks(graph):
    p = graph.plan({"minecraft:white_bed": 1}, {"minecraft:spruce_log": 2, "minecraft:white_wool": 3})
    assert p.raw_materials == {}
    assert any(s.item == "minecraft:spruce_planks" for s in p.steps)


def test_gold_boots_from_nether_gold_ore_with_expected_sources(graph, repo_facts):
    p = graph.plan({"minecraft:golden_boots": 1})
    nug = next(s for s in p.steps if s.item == "minecraft:gold_nugget")
    assert nug.count == 36 and nug.source == "minecraft:nether_gold_ore"
    assert nug.sources_expected == 9  # the playbook's "about nine ore" for four ingots


def test_eyes_use_chance_facts_for_expected_kills(graph, repo_facts):
    p = graph.plan({"minecraft:ender_eye": 14})
    rods = next(s for s in p.steps if s.item == "minecraft:blaze_rod")
    assert rods.count == 7
    assert rods.sources_expected == round(7 / repo_facts.num("blaze.rod_drop_chance"))
    pearls = next(s for s in p.steps if s.item == "minecraft:ender_pearl")
    assert pearls.method == "barter" and pearls.sources_expected is None  # barter odds belong to the calculator
    assert "blaze.rod_drop_chance" in p.fact_ids_used


def test_flint_uses_the_gravel_chance_fact(graph, repo_facts):
    p = graph.plan({"minecraft:flint": 2})
    flint = p.steps[0]
    assert flint.sources_expected == round(2 / repo_facts.num("gravel.flint_chance"))


def test_fuel_comes_from_facts(graph, repo_facts):
    p = graph.plan({"minecraft:iron_ingot": 16}, {"minecraft:iron_ore": 16, "minecraft:furnace": 1, "minecraft:coal": 5})
    smelt = p.steps_of("smelt")[0]
    assert smelt.inputs["minecraft:coal"] == 16 / repo_facts.num("fuel.coal_items_smelted") == 2
    wood = graph.plan({"minecraft:iron_ingot": 3}, {"minecraft:iron_ore": 3, "minecraft:furnace": 1, "minecraft:oak_planks": 10})
    used = wood.steps_of("smelt")[0].inputs["minecraft:oak_planks"]
    assert used == 3 / repo_facts.num("fuel.wood_items_smelted")  # conservative 1 item per plank until validated
    assert repo_facts.value("fuel.wood_items_smelted").used_conservative


def test_water_bucket_consumes_a_bucket(graph):
    p = graph.plan({"minecraft:water_bucket": 1}, {"minecraft:bucket": 1})
    assert len(p.steps) == 1 and p.steps[0].inputs == {"minecraft:bucket": 1} and p.steps[0].method == "fill"
    assert p.total_consumed("minecraft:bucket") == 1


def test_recipe_book_entries_and_unlocks(graph):
    p = graph.plan({"minecraft:oak_boat": 1})
    assert p.recipe_book_entries[-1] == "recipe_book.recipe.oak_boat"
    boat = next(s for s in p.steps if s.item == "minecraft:oak_boat")
    assert boat.unlock is not None and any("water" in o for o in boat.unlock.other)
    assert all(e.startswith("recipe_book.recipe.") for e in p.recipe_book_entries)
    assert not any(s.recipe_book_entry for s in p.steps if s.kind != "craft")


def test_unresolved_items_are_explicit(graph):
    p = graph.plan({"minecraft:diamond": 1})
    assert p.unresolved == ("minecraft:diamond",) and not p.complete
    assert "unresolved" in p.summary()


def test_plans_are_deterministic(graph):
    a = graph.plan(FULL_KIT)
    b = graph.plan(dict(reversed(list(FULL_KIT.items()))))
    assert a == b


def test_prerequisites_and_descriptions(graph):
    pre = graph.prerequisites("minecraft:iron_pickaxe")
    assert {"minecraft:stone_pickaxe", "minecraft:iron_ore", "minecraft:stick", "minecraft:crafting_table"} <= pre
    text = graph.describe_item("minecraft:iron_ingot")
    assert "recipe iron_ingot" in text and "iron_ore" in text
    assert "3 iron_ingot" in graph.describe_recipe("bucket")
    assert "no recipe" in graph.describe_item("minecraft:bedrock")


def test_plan_tool_schema_and_call(graph):
    assert PLAN_TOOL["name"] == "knowledge_plan" and PLAN_TOOL["input_schema"]["required"] == ["targets"]
    out = call_plan_tool(graph, {"targets": {"tag:beds": 1}, "have": {"minecraft:white_wool": 3}})
    assert "white_bed" in out["summary"] and out["unresolved"] == []
    assert out["inventory_source"] == "have_argument"  # a hypothetical, never reported as verified
    with pytest.raises(ValueError):
        call_plan_tool(graph, {"targets": {}})
    assert plan({"minecraft:stick": 4}, graph=graph).steps[-1].item == "minecraft:stick"


def test_graph_without_recipe_facts_is_not_configured():
    with pytest.raises(NotConfigured):
        GoalGraph(FactBase.load_core())


def test_cycles_in_recipes_terminate():
    from rsg.core.knowledge import Fact

    def recipe(fid: str, result: str, ing: str) -> Fact:
        return Fact(
            id=fid,
            title="t",
            value={"kind": "crafting_shapeless", "result": result, "count": 1, "ingredients": [{"any_of": [ing], "count": 1}], "grid": 2},
            version="1.16.1",
            source_url="https://example.org/r",
            status="calculated",
        )

    g = GoalGraph(FactBase([recipe("recipe.a", "minecraft:a", "minecraft:b"), recipe("recipe.b", "minecraft:b", "minecraft:a")]))
    p = g.plan({"minecraft:a": 1})
    assert p.unresolved  # the loop is cut and reported, never followed forever


# --- exit gates ------------------------------------------------------------------------------------------------------


def _snapshot(counts: dict[str, int]):
    key = WriterKey("worldmodel")
    led = InventoryLedger(key, RunMode.OFFLINE_SIM)
    ev = [Evidence(kind="inventory_read", provenance=Provenance.SIM, stamp=Stamp(tick=1, wall=0.05), source="test", summary="full inventory read")]
    led.commit_full({(k, None): v for k, v in counts.items()}, ev, key=key, stamp=Stamp(tick=1, wall=0.05))
    return led.snapshot()


def test_overworld_gate_missing_items(graph, table):
    ow = table.phase(PhaseId.OVERWORLD_KIT)
    assert missing_for_exit_gate(ow, _snapshot(FULL_KIT), graph=graph) == []
    partial = dict(FULL_KIT, **{"minecraft:cobblestone": 40})
    del partial["minecraft:shield"]
    missing = {m.item: m.min for m in missing_for_exit_gate(ow, _snapshot(partial), graph=graph)}
    assert missing == {"minecraft:shield": 1, "minecraft:cobblestone": 24}


def test_gate_alternatives_and_tags(graph, table):
    ow = table.phase(PhaseId.OVERWORLD_KIT)
    inv = dict(FULL_KIT)
    for k in ("minecraft:bucket", "minecraft:oak_boat", "minecraft:white_bed", "minecraft:stone_axe"):
        del inv[k]
    inv.update({"minecraft:water_bucket": 1, "minecraft:spruce_boat": 1, "minecraft:red_bed": 2, "minecraft:iron_axe": 1})
    assert graph.missing_for_exit_gate(ow, inv) == []


def test_unknown_inventory_never_passes_a_gate(graph, table):
    ow = table.phase(PhaseId.OVERWORLD_KIT)
    unknown = InventoryLedger(WriterKey("w"), RunMode.OFFLINE_SIM).snapshot()
    missing = graph.missing_for_exit_gate(ow, unknown)
    assert len(missing) == len(ow.exit_gate.items)
    chk = exit_gate_check(ow, unknown, graph=graph)
    assert chk.satisfied is None and not chk.inventory_known and chk.food_points is None and chk.food_ok is None
    assert chk.items_satisfied is None


def test_worn_and_following_eyes(graph, table):
    ns_ = table.phase(PhaseId.NETHER_SEARCH)
    held = {"minecraft:golden_boots": 1}
    assert [m.item for m in graph.missing_for_exit_gate(ns_, held)] == ["minecraft:golden_boots"]  # worn unknown
    assert graph.missing_for_exit_gate(ns_, held, worn=["minecraft:golden_boots"]) == []
    assert graph.missing_for_exit_gate(ns_, {}, worn=["minecraft:golden_helmet"]) == []  # any_of piece
    pearls = table.phase(PhaseId.PEARLS)
    assert graph.missing_for_exit_gate(pearls, {"minecraft:ender_pearl": 14}) == []
    m = graph.missing_for_exit_gate(pearls, {"minecraft:ender_pearl": 14}, following_eyes=True)
    assert [(x.item, x.min) for x in m] == [("minecraft:ender_pearl", 2)]


def test_exit_gate_check_includes_food(graph, table, repo_facts):
    ow = table.phase(PhaseId.OVERWORLD_KIT)
    ok = exit_gate_check(ow, FULL_KIT, graph=graph)
    assert ok.food_points == pytest.approx(12 * 20.8) and ok.satisfied is True
    hungry = dict(FULL_KIT, **{"minecraft:cooked_beef": 2})
    chk = exit_gate_check(ow, hungry, graph=graph)
    assert chk.missing == () and chk.food_ok is False and chk.satisfied is False
    assert ow.exit_gate.food_points_min == repo_facts.num("food.hour_budget_points")


def test_plan_for_exit_gate_targets_the_shortfall(graph, table):
    ow = table.phase(PhaseId.OVERWORLD_KIT)
    inv = dict(FULL_KIT)
    del inv["minecraft:white_bed"]
    inv["minecraft:cobblestone"] = 60
    p = graph.plan_for_exit_gate(ow, inv)
    assert p.targets == {"minecraft:cobblestone": 4, "minecraft:white_bed": 1}
    # the 60 held cobblestone are committed to the gate: the 4 missing are gathered, not double-counted
    assert p.raw_materials["minecraft:cobblestone"] == 4
    assert any(s.kind == "craft" and s.item == "minecraft:white_bed" for s in p.steps)
    assert "minecraft:iron_pickaxe" not in p.tools_built  # committed units still work as tools


def test_plan_for_exit_gate_pearl_shortfall_is_planned(graph, table):
    pearls = table.phase(PhaseId.PEARLS)
    p = graph.plan_for_exit_gate(pearls, {"minecraft:ender_pearl": 10})
    assert p.targets == {"minecraft:ender_pearl": 4} and p.raw_materials == {"minecraft:ender_pearl": 4}
    p16 = graph.plan_for_exit_gate(pearls, {"minecraft:ender_pearl": 10}, following_eyes=True)
    assert p16.raw_materials == {"minecraft:ender_pearl": 6}
    assert graph.plan_for_exit_gate(pearls, {"minecraft:ender_pearl": 14}).steps == ()


def test_plan_for_exit_gate_commits_mixed_alternatives_and_worn_items(graph, table):
    ow = table.phase(PhaseId.OVERWORLD_KIT)
    inv = dict(FULL_KIT)
    del inv["minecraft:stone_axe"]
    inv["minecraft:cobblestone"] = 64  # all committed to the cobblestone gate item
    p = graph.plan_for_exit_gate(ow, inv)
    assert p.targets == {"minecraft:stone_axe": 1}
    assert p.raw_materials.get("minecraft:cobblestone") == 3  # the axe's cobblestone is gathered, not taken from the 64
    ns_ = table.phase(PhaseId.NETHER_SEARCH)
    held_not_worn = graph.plan_for_exit_gate(ns_, {"minecraft:golden_boots": 1}, worn=[])
    assert held_not_worn.raw_materials == {} and not held_not_worn.steps_of("craft")  # equip, do not craft
    unknown = graph.plan_for_exit_gate(ow, None)
    assert unknown.targets["minecraft:cobblestone"] == 64 and unknown.have == {}


def test_exit_gate_check_leaves_conditions_to_the_supervisor(graph, table):
    portal = table.phase(PhaseId.PORTAL)
    chk = exit_gate_check(portal, {}, graph=graph)
    assert chk.items_satisfied is True and chk.missing == ()
    assert chk.conditions_pending and "supervisor.portal_lit" in chk.conditions_pending
    assert chk.satisfied is None  # never True on unevaluated conditions
    ns_ = table.phase(PhaseId.NETHER_SEARCH)
    worn = exit_gate_check(ns_, {"minecraft:golden_boots": 1}, graph=graph, worn=["minecraft:golden_boots"])
    assert worn.items_satisfied is True and worn.conditions_pending == ("supervisor.structure_bearing_known",)
    assert worn.satisfied is None
    bare = exit_gate_check(ns_, {}, graph=graph, worn=[])
    assert bare.items_satisfied is False and bare.satisfied is False  # a failed item part is a definite no


def test_plan_tool_uses_the_ledger_inventory(graph):
    snap = _snapshot({"minecraft:white_wool": 3, "minecraft:oak_planks": 3, "minecraft:crafting_table": 1})
    out = call_plan_tool(graph, {"targets": {"tag:beds": 1}}, inventory=snap)
    assert out["inventory_source"] == "ledger" and out["raw_materials"] == {}
    unread = InventoryLedger(WriterKey("w"), RunMode.OFFLINE_SIM).snapshot()
    out2 = call_plan_tool(graph, {"targets": {"tag:beds": 1}}, inventory=unread)
    assert out2["inventory_source"] == "unknown_planned_as_empty" and out2["raw_materials"]
    out3 = call_plan_tool(graph, {"targets": {"tag:beds": 1}})
    assert out3["inventory_source"] == "unknown_planned_as_empty"
    assert "verified" in PLAN_TOOL["input_schema"]["properties"]["have"]["description"]


# --- regressions: fuel, cooked food, leftovers ---------------------------------------------------------------------------


def test_held_logs_fuel_the_furnace(graph, repo_facts):
    p = graph.plan({"minecraft:iron_ingot": 3}, {"minecraft:oak_log": 5, "minecraft:furnace": 1, "minecraft:stone_pickaxe": 1})
    assert p.complete, p.summary()
    smelt = p.steps_of("smelt")
    assert len(smelt) == 1 and "minecraft:oak_log" in smelt[0].inputs and "minecraft:charcoal" not in p.raw_materials
    assert "fuel.wood_items_smelted" in p.fact_ids_used
    per_log = repo_facts.num("fuel.wood_items_smelted")  # conservative value while untested
    assert smelt[0].inputs["minecraft:oak_log"] == -(-3 // per_log)


def test_fuel_never_smelts_its_own_fuel(graph):
    # nothing to burn: coal is gathered (a gather step), never charcoal fuelled by charcoal
    p = graph.plan({"minecraft:iron_ingot": 3}, {"minecraft:furnace": 1, "minecraft:stone_pickaxe": 1})
    assert p.complete and p.raw_materials.get("minecraft:coal") == 1
    assert not any(s.item == "minecraft:charcoal" for s in p.steps)
    # charcoal itself can still be planned: its smelt is fuelled by wood or coal, not by charcoal
    c = graph.plan({"minecraft:charcoal": 2}, {"minecraft:oak_log": 4, "minecraft:furnace": 1})
    assert c.complete, c.summary()
    assert all("minecraft:charcoal" not in s.inputs for s in c.steps)


def test_cooked_meat_is_killed_raw_and_smelted(graph):
    p = graph.plan({"minecraft:cooked_beef": 12})
    assert p.complete
    smelt = [s for s in p.steps_of("smelt") if s.item == "minecraft:cooked_beef"]
    assert smelt and smelt[0].inputs.get("minecraft:beef") == 12
    assert p.raw_materials.get("minecraft:beef") == 12 and "minecraft:cooked_beef" not in p.raw_materials
    assert not any("burning" in f for f in p.fact_ids_used)


def test_leftovers_survive_partial_held_stock(graph):
    held = {"minecraft:oak_planks": 4, "minecraft:iron_ingot": 1, "minecraft:crafting_table": 1}
    p = graph.plan({"minecraft:shield": 1}, held)
    assert p.raw_materials.get("minecraft:oak_log") == 1
    assert p.leftovers == {"minecraft:oak_planks": 2}
    assert graph.plan({"minecraft:shield": 1}, {"minecraft:iron_ingot": 1, "minecraft:crafting_table": 1}).leftovers == {"minecraft:oak_planks": 2}
