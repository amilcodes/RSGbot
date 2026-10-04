"""Food values come from facts; unknown inventories stay unknown; risky foods do not count."""

from __future__ import annotations

import pytest

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import Fact, FactBase
from rsg.core.ledger import InventoryLedger, WriterKey
from rsg.core.ruleset import RunMode
from rsg.knowledge.foods import FoodTable, food_budget_gap, food_points, inventory_counts, should_eat


@pytest.fixture(scope="module")
def foods(repo_facts) -> FoodTable:
    return FoodTable.from_facts(repo_facts)


def test_values_come_from_food_facts(foods, repo_facts):
    for item in foods.items():
        fid = foods.fact_id(item)
        assert fid is not None and fid.startswith("food.item.")
        v = repo_facts.value(fid).value
        assert foods.points(item) == pytest.approx(v["hunger"] + v["saturation"])
    assert foods.points("minecraft:cooked_beef") == pytest.approx(20.8)
    assert foods.points("bread") == pytest.approx(11.0)


def test_food_points_unknown_known_and_risky(foods):
    unknown = InventoryLedger(WriterKey("w"), RunMode.OFFLINE_SIM).snapshot()
    assert food_points(unknown, foods) is None
    assert food_points(None, foods) is None
    inv = {"minecraft:bread": 2, "minecraft:rotten_flesh": 10, "minecraft:stone": 5, ("minecraft:potion", "fire_resistance"): 1}
    assert food_points(inv, foods) == pytest.approx(22.0)
    assert food_points(inv, foods, include_risky=True) == pytest.approx(22.0 + 48.0)
    d = foods.detail(inv)
    assert d is not None and d.excluded_risky == {"minecraft:rotten_flesh": 10}
    assert d.fact_ids_used == ("food.item.bread", "food.reserved_items", "food.safe_items")
    assert food_points({}, foods) == 0.0  # read and empty is 0, unknown is None


def test_budget_gap_uses_the_hour_budget_fact(foods, repo_facts):
    assert food_budget_gap({"minecraft:cooked_beef": 12}, repo_facts, foods) == 0.0
    gap = food_budget_gap({"minecraft:bread": 10}, repo_facts, foods)
    assert gap == pytest.approx(repo_facts.num("food.hour_budget_points") - 110)
    assert food_budget_gap(None, repo_facts, foods) is None


def test_choose_to_eat(foods):
    held = {"minecraft:bread": 3, "minecraft:cooked_beef": 2, "minecraft:rotten_flesh": 5}
    assert foods.choose_to_eat(held, hunger=17) == "minecraft:bread"  # steak would overshoot the bar
    assert foods.choose_to_eat(held, hunger=10) == "minecraft:cooked_beef"
    assert foods.choose_to_eat(held, hunger=19, before_fight=True) == "minecraft:cooked_beef"
    assert foods.choose_to_eat({"minecraft:rotten_flesh": 5}, hunger=5) is None
    assert foods.choose_to_eat({"minecraft:rotten_flesh": 5}, hunger=5, allow_risky=True) == "minecraft:rotten_flesh"
    assert foods.choose_to_eat({"minecraft:stone": 1}, hunger=5) is None


def test_should_eat_follows_inv_e(repo_facts):
    assert should_eat(17, 15.0, repo_facts) is True
    assert should_eat(18, 15.0, repo_facts) is False
    assert should_eat(10, 20.0, repo_facts) is False
    assert should_eat(None, 10.0, repo_facts) is None


def test_inventory_counts_normalises_ids():
    assert inventory_counts({"bread": 2, ("minecraft:bread", None): 1, "minecraft:apple": 0}) == {"minecraft:bread": 3}


def test_no_food_facts_is_not_configured():
    with pytest.raises(NotConfigured):
        FoodTable.from_facts(FactBase.load_core())


# --- fail-closed safety classes ----------------------------------------------------------------------------------------


def _with_foods(repo_facts: FactBase, extra: dict[str, dict]) -> FoodTable:
    """The repo table plus synthetic imported foods (as the minecraft-data importer would add them)."""
    facts = [repo_facts.get(i) for i in repo_facts.ids()]
    for name, value in extra.items():
        facts.append(
            Fact(id=f"food.item.{name}", title=f"Food {name}", value=value, version="1.16.1", source_url="https://minecraft.wiki/w/Food", status="cited")
        )
    return FoodTable.from_facts(FactBase(facts))


def test_imported_poisonous_and_unreviewed_foods_never_count(repo_facts):
    table = _with_foods(
        repo_facts,
        {
            "spider_eye": {"hunger": 2, "saturation": 3.2},
            "chorus_fruit": {"hunger": 4, "saturation": 2.4},
            "pufferfish": {"hunger": 1, "saturation": 0.2},
            "melon_slice": {"hunger": 2, "saturation": 1.2},  # harmless, but nobody reviewed it: fail closed
        },
    )
    assert table.classify("minecraft:spider_eye") == "risky" and table.effect("spider_eye") is not None
    assert table.classify("minecraft:melon_slice") == "risky"  # unclassified
    assert table.classify("minecraft:bread") == "safe"
    inv = {"minecraft:spider_eye": 10, "minecraft:chorus_fruit": 10, "minecraft:melon_slice": 10, "minecraft:bread": 1}
    assert food_points(inv, table) == pytest.approx(11.0)
    d = table.detail(inv, include_risky=True)
    assert d is not None and "minecraft:chorus_fruit" in d.excluded_risky  # never_eat never counts
    # spider eye has more saturation than bread's fitting alternatives, yet only safe food is chosen
    assert table.choose_to_eat({"minecraft:spider_eye": 3, "minecraft:bread": 1}, hunger=12) == "minecraft:bread"
    assert table.choose_to_eat({"minecraft:spider_eye": 3, "minecraft:chorus_fruit": 3}, hunger=12) is None
    assert table.choose_to_eat({"minecraft:chorus_fruit": 3}, hunger=2, allow_risky=True) is None
    assert table.choose_to_eat({"minecraft:spider_eye": 3, "minecraft:chorus_fruit": 3}, hunger=2, allow_risky=True) == "minecraft:spider_eye"


def test_shipped_food_effects_cover_the_known_poisonous_foods(repo_facts):
    for name in ("rotten_flesh", "chicken", "spider_eye", "poisonous_potato", "pufferfish", "suspicious_stew", "chorus_fruit"):
        assert f"food.effect.{name}" in repo_facts
    assert repo_facts.value("food.effect.chorus_fruit").value["never_eat"] is True


def test_golden_apples_are_reserved_for_emergencies(foods):
    assert foods.classify("minecraft:golden_apple") == "reserved" and not foods.is_risky("minecraft:golden_apple")
    d = foods.detail({"minecraft:golden_apple": 30, "minecraft:bread": 1})
    assert d is not None and d.total == pytest.approx(11.0) and d.excluded_reserved == {"minecraft:golden_apple": 30}
    held = {"minecraft:golden_apple": 2, "minecraft:bread": 3}
    assert foods.choose_to_eat(held, hunger=10) == "minecraft:bread"  # 9.6 saturation would otherwise win
    assert foods.choose_to_eat({"minecraft:golden_apple": 2}, hunger=10) is None
    assert foods.choose_to_eat(held, hunger=20, allow_reserved=True) == "minecraft:golden_apple"


def test_hud_maxima_come_from_facts(repo_facts, foods):
    assert foods.max_hunger == repo_facts.num("player.max_hunger") == 20
    assert should_eat(10, repo_facts.num("player.max_health") - 0.5, repo_facts) is True
    no_player = FactBase([repo_facts.get(i) for i in repo_facts.ids() if not i.startswith("player.")])
    with pytest.raises(NotConfigured):
        FoodTable.from_facts(no_player)
    with pytest.raises(NotConfigured):
        should_eat(10, 10.0, no_player)


def test_missing_safety_list_fails_closed(repo_facts):
    bare = FactBase([repo_facts.get(i) for i in repo_facts.ids() if i not in ("food.safe_items", "food.reserved_items")])
    table = FoodTable.from_facts(bare)
    assert food_points({"minecraft:cooked_beef": 12}, table) == 0.0
    assert table.choose_to_eat({"minecraft:cooked_beef": 1}, hunger=5) is None
