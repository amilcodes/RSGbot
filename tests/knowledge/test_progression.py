"""The progression ladder (rsg/knowledge/data/progression.yaml, rsg.knowledge.progression).

Data: loads, lint-clean (templates, rejected claims, card step indices, item and action names), ordered
by dependency, time targets consistent with the supervisor's deadlines, and the overworld exit gate
covered. Rendering: the NEXT block picks the right milestone and tactic from the situation, stays
inside its token budget, and the phase card is trimmed to the current milestone.
"""

import pytest

from rsg.commander.direct_actions import ACTION_NAMES
from rsg.commander.dsl import ITEM_GROUPS, item_members
from rsg.core.knowledge import estimate_tokens, load_phase_table
from rsg.knowledge import load_cards
from rsg.knowledge.goal_graph import GoalGraph
from rsg.knowledge.progression import NEXT_MAX_TOKENS, Ladder, LandmarkRef, ProgressionFile, Reliability, Situation, default_progression, lint_progression

PF = default_progression()
L = Ladder(PF, item_members)


@pytest.fixture(scope="module")
def deck():
    return load_cards()


def _known_items() -> set[str]:
    g = GoalGraph.default()
    out = set(g.by_result) | set(g.acquisition) | {r.source for rs in g.acquisition.values() for _f, r in rs}
    for members in g.tags.values():
        out |= set(members)
    return out | set(ITEM_GROUPS)


def test_ladder_loads_and_is_lint_clean(deck):
    cards = {p.value: deck.card(p) for p in deck.phases()}
    known = _known_items()
    probs = lint_progression(PF, cards=cards, item_ok=lambda i: i in known, skill_ok=lambda s: s in ACTION_NAMES)
    assert probs == []
    assert len(PF.milestones) >= 25 and {m.phase.value for m in PF.milestones} == {p.value for p in deck.phases()}


def test_ladder_rejects_out_of_order_requirements():
    data = PF.model_dump(mode="json")
    data["milestones"][0]["requires"] = ["crafting_table"]  # logs cannot require a later milestone
    with pytest.raises(ValueError, match="not an earlier milestone"):
        ProgressionFile.model_validate(data)


def test_time_targets_match_the_supervisor_deadlines():
    table = load_phase_table()
    ow = table.phase("overworld_kit")
    dl = {d.id: d.threshold for d in ow.deadlines}
    assert PF.milestone("iron_ore").target_s <= dl["ow.iron_deadline"] * 60  # iron in hand by IGT minute 8
    kit = [m for m in PF.milestones if m.phase.value == "overworld_kit"]
    assert max(m.target_s for m in kit) <= dl["ow.kit_deadline"] * 60  # kit by minute 12
    lo, hi = table.total_budget_minutes
    assert PF.milestones[-1].target_s <= hi * 60  # the whole ladder inside the safe-tier budget


def test_overworld_exit_gate_items_each_have_a_milestone():
    table = load_phase_table()
    covered = set()
    for m in PF.milestones:
        for w in m.done:
            covered |= {i.lstrip("#").removeprefix("minecraft:") for i in w.have}
    for it in table.phase("overworld_kit").exit_gate.items:
        name = it.item.removeprefix("minecraft:").removeprefix("tag:")
        assert name in covered, name  # tag:boats / tag:beds are the #boats / #beds groups


def _best_run_sit(**kw):
    """The best overnight FULL run at decision #76 (IGT 891 s): birch forest, 22 cobblestone, a wooden
    pickaxe, the table at -1984 51 123 (only in the model's notes then), no stone pickaxe yet."""
    base = dict(
        igt_s=891.0, phase="overworld_kit",
        inventory={"minecraft:andesite": 9, "minecraft:birch_log": 3, "minecraft:birch_planks": 3, "minecraft:coal": 7, "minecraft:cobblestone": 22, "minecraft:dirt": 7, "minecraft:granite": 3, "minecraft:stick": 2, "minecraft:wooden_pickaxe": 1},
        pos=(-1982.5, 50.0, 123.5), dim="overworld", day_tick=17816, hunger=20, health=20.0, sky_light=0,
        target="minecraft:crafting_table", biome="minecraft:tall_birch_forest",
        landmarks=(LandmarkRef("crafting_table", -1984, 51, 123, "minecraft:overworld"),),
    )
    base.update(kw)
    return Situation(**base)


def test_best_run_state_points_at_the_stone_pickaxe_with_the_table_location():
    t = L.render_next(_best_run_sit())
    assert "now: stone pickaxe" in t and "behind by 11:21" in t
    assert "(-1984 51 123, 2b away)" in t  # the table landmark, not the notes
    assert "craft items=stone_pickaxe:1" in t
    assert "then: stone axe" in t  # 22 cobblestone did not count as a stone pickaxe
    assert estimate_tokens(t) <= NEXT_MAX_TOKENS


def test_failing_skills_switch_the_tactic_and_are_listed():
    rel = {"craft": Reliability(0, 3, "motor.screen_unreadable"), "gather": Reliability(1, 2, "overworld.no_source")}
    t = L.render_next(_best_run_sit(), reliability=rel)
    assert "craft keeps failing: aim at the table (-1984 51 123" in t  # the alt line, not "craft items=..."
    assert "skill record: craft 0/3 ok (last fail motor.screen_unreadable); do not retry it unchanged" in t
    assert estimate_tokens(t) <= NEXT_MAX_TOKENS
    # one failure is not yet unreliable: the normal line stays
    t1 = L.render_next(_best_run_sit(), reliability={"craft": Reliability(1, 1, "x")})
    assert "craft items=stone_pickaxe:1" in t1 and "do not retry" not in t1


def _fresh(**kw):
    base = dict(igt_s=150.0, phase="overworld_kit", inventory={"minecraft:birch_planks": 5, "minecraft:stick": 2, "minecraft:wooden_pickaxe": 1}, pos=(10.5, 71.0, -3.5), dim="overworld", day_tick=3000, hunger=20, health=20.0, sky_light=15, target="minecraft:grass_block", biome="minecraft:birch_forest")
    base.update(kw)
    return Situation(**base)


def test_no_stone_in_view_digs_down_here_instead_of_wandering():
    t = L.render_next(_fresh())
    assert "now: first 3 cobblestone" in t
    assert "mine_down target_y_min=65 target_y_max=68" in t and "Do not wander" in t
    rel = {"mine_down": Reliability(0, 2, "core.timeout")}
    t2 = L.render_next(_fresh(), reliability=rel)
    # replay 2026-10-07 (S1b): a relative "look dpitch=60" was read as a level tunnel; the pitches are absolute now
    assert "hand staircase" in t2 and "pitch ~60" in t2 and "minus the F3 pitch" in t2


def test_both_crafting_routes_failing_stop_the_ping_pong():
    """Replay 2026-10-07 (F2 run, 24 failed crafts): craft's hint said craft_item and craft_item's said craft."""
    rel = {"craft": Reliability(0, 4, "motor.screen_unreadable"), "craft_item": Reliability(2, 9, "motor.screen_unreadable")}
    t = L.render_next(_best_run_sit(), reliability=rel)
    assert "craft and craft_item both keep failing" in t and "do not alternate them" in t
    assert "use the craft skill" not in t and "aim at the table, use it, craft_item" not in t
    assert "its usual alternative craft fails too" in t  # craft_item's own line (the craft line may be trimmed to fit)
    assert estimate_tokens(t) <= NEXT_MAX_TOKENS
    lines = L.skill_lines(rel)
    assert any("its usual alternative craft_item fails too" in s for s in lines)
    # only one route failing: the other is still offered
    t1 = L.render_next(_best_run_sit(), reliability={"craft": Reliability(0, 3, "x")})
    assert "craft keeps failing: aim at the table" in t1 and "both keep failing" not in t1


def test_forest_biome_points_at_the_trunks_when_the_detector_sees_nothing():
    """Replay 2026-10-07 (F2 point): trunks in the frame, detector off, NEXT said 'No trees seen: walk 30 blocks'."""
    sit = _fresh(inventory={}, igt_s=11.0, biome="minecraft:tall_birch_forest")
    t = L.render_next(sit)
    assert "Forest biome: trunks are a few blocks away" in t and "walk_bearing" not in t
    t2 = L.render_next(_fresh(inventory={}, igt_s=11.0, biome="minecraft:plains"))
    assert "check the frame yourself" in t2 and "walk_bearing about 30 blocks" in t2


def test_failing_build_portal_reads_its_reason():
    sit = Situation(igt_s=240.0, phase="portal", inventory={"minecraft:water_bucket": 1, "minecraft:flint_and_steel": 1, "minecraft:iron_pickaxe": 1}, pos=(-77.9, 69.0, -8.0), dim="overworld", landmarks=(LandmarkRef("lava_pool", -77, 66, -11, "minecraft:overworld"),), milestones=frozenset({"portal.lava_found"}))
    t = L.render_next(sit, reliability={"build_portal": Reliability(0, 3, "gate_blocked")})
    assert "build_portal keeps failing: act on its last reason" in t and "find_lava first" in t


@pytest.mark.parametrize(
    "kw,needle",
    [
        (dict(target="minecraft:andesite"), "NOT a tool material"),
        (dict(target="minecraft:stone"), "mine_target expect=minecraft:stone"),
        (dict(biome="minecraft:desert"), "sandstone, which never counts as stone"),
        (dict(seen=("cave",)), "Exposed stone in view"),
    ],
)
def test_first_stone_tactic_follows_the_situation(kw, needle):
    assert needle in L.render_next(_fresh(**kw))


def test_iron_tactics_follow_height_and_targets():
    inv = {"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1, "minecraft:cobblestone": 20, "minecraft:furnace": 1, "minecraft:oak_planks": 6, "minecraft:stick": 4}
    high = L.render_next(_fresh(inventory=inv, igt_s=300, pos=(0.0, 72.0, 0.0)))
    assert "now: 8 iron" in high and "practically never above Y 64" in high and "mine_down target_y_min=40" in high
    low = L.render_next(_fresh(inventory=inv, igt_s=300, pos=(0.0, 40.0, 0.0), target="minecraft:iron_ore"))
    assert "Crosshair on iron ore" in low
    late = L.render_next(_fresh(inventory=inv, igt_s=560, pos=(0.0, 40.0, 0.0)))
    assert "late: IGT minute 8 without iron" in late


def test_rules_dusk_night_and_hunger():
    assert "rule now: Dusk soon" in L.render_next(_fresh(day_tick=11000))
    night = L.render_next(_fresh(day_tick=14000, sky_light=15))
    assert "rule now: Night on the surface" in night
    assert "Night on the surface" not in L.render_next(_fresh(day_tick=14000, sky_light=0))  # underground
    assert "you cannot sprint" in L.render_next(_fresh(hunger=5))
    assert "Never place or use a bed in the Nether" in L.render_next(_fresh(phase="nether_search", dim="the_nether", inventory={"minecraft:white_bed": 1}))


def test_unknown_inventory_asks_for_a_reread_except_at_a_fresh_start():
    t = L.render_next(_fresh(inventory=None))
    assert "inventory unknown" in t and "now:" not in t
    start = L.render_next(_fresh(inventory=None, igt_s=5.0))  # RSG starts with nothing held
    assert "assumed empty (fresh world)" in start and "now: 3+ logs" in start
    assert "inventory unknown" in L.render_next(_fresh(inventory=None, igt_s=5.0), achieved=("logs",))


def test_done_is_sticky_and_implies_only_what_it_proves():
    # 22 cobblestone with only a wooden pickaxe: stone pickaxe NOT done
    assert "stone_pickaxe" not in L.done_set(_best_run_sit())
    # a wooden pickaxe proves the table and the logs (used up to make it)
    assert {"logs", "crafting_table"} <= L.done_set(_fresh())
    # 8 ore in the furnace leave the inventory: the achieved set keeps iron_ore done
    inv = {"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1, "minecraft:cobblestone": 20, "minecraft:iron_ore": 8}
    ach = L.done_set(_fresh(inventory=inv))
    assert "iron_ore" in ach
    smelting = _fresh(inventory={"minecraft:stone_pickaxe": 1, "minecraft:stone_axe": 1, "minecraft:cobblestone": 12}, landmarks=(LandmarkRef("furnace", 11, 71, -3, None),))
    assert "iron_ore" in L.done_set(smelting, ach) and "iron_ore" not in L.done_set(smelting)
    assert "now: 8 iron ingots" in L.render_next(smelting, achieved=ach)


def test_portal_and_nether_milestones_use_supervisor_milestones():
    sit = _fresh(phase="portal", inventory={"minecraft:water_bucket": 1, "minecraft:flint_and_steel": 1, "minecraft:iron_pickaxe": 1}, milestones=frozenset({"portal.lava_found"}), landmarks=(LandmarkRef("lava_pool", 40, 63, 10, "minecraft:overworld"),))
    t = L.render_next(sit)
    assert "now: obsidian frame cast" in t and "goto the lava (40 63 10" in t
    later = _fresh(phase="nether_search", dim="the_nether", inventory={"minecraft:cobblestone": 30}, milestones=frozenset({"portal.entered_nether"}))
    assert "now: arrival secured" in L.render_next(later)  # overworld leftovers (64 cobblestone ...) are skipped


def test_budget_holds_in_the_worst_case():
    rel = {k: Reliability(0, 5, "x" * 80) for k in ("craft", "gather", "mine_down", "smelt", "goto")}
    sit = _best_run_sit(day_tick=11000, hunger=5, health=6.0, heard=("creeper hisses",), sky_light=15)
    t = L.render_next(sit, reliability=rel)
    assert estimate_tokens(t) <= NEXT_MAX_TOKENS and "now: stone pickaxe" in t


def test_phase_card_is_trimmed_to_the_milestone(deck):
    card = deck.card("overworld_kit")
    m = L.current(_fresh())
    text = L.focused_card(card, m)
    assert "trimmed to the current milestone: first 3 cobblestone" in text
    assert card.steps[3] in text and card.steps[0] not in text and card.exit in text
    assert estimate_tokens(text) < estimate_tokens(card.render())
    assert L.focused_card(card, None) == card.render()
    assert L.focused_card(card, PF.milestone("enter_nether")) == card.render()  # another phase: the whole card


# --- adversarial review 2026-10-07: lost kit, far stations, segments, deaths ------------------------------------------


def test_lost_kit_in_a_later_phase_walks_back_to_what_is_missing():
    # a death in the portal phase (sticky progress cleared, the ledger has no portal milestone): rebuild from the logs
    t = L.render_next(_fresh(phase="portal", inventory={}, igt_s=800.0, since_death_s=20.0))
    assert "now: 3+ logs [logs, lost kit of overworld_kit, rebuild it]" in t
    assert "then: crafting table placed or held" in t and "a death recovery goes first" in t
    # the bucket lost in lava, everything before it achieved: the bucket comes next, not "fill the water bucket"
    ach = [m.id for m in PF.milestones if m.phase.value == "overworld_kit" and m.id != "bucket"]
    t2 = L.render_next(_fresh(phase="portal", inventory={"minecraft:iron_ingot": 3}, igt_s=800.0), achieved=ach)
    assert "now: bucket [bucket, lost kit of overworld_kit" in t2
    # a segment that starts mid-route (pearls, no earlier ledger milestones): the walk stops at the ledger-only
    # milestone (structure bearing) and the segment's own milestone stays current
    seg = _fresh(phase="pearls", dim="the_nether", inventory={"minecraft:gold_ingot": 40, "minecraft:golden_boots": 1})
    assert "now: 12 ender pearls" in L.render_next(seg)


def test_a_far_table_is_no_table():
    far = _best_run_sit(pos=(-1684.0, 64.0, 123.0), target=None)  # the table landmark is 300 blocks back
    t = L.render_next(far)
    assert "now: stone pickaxe" in t and "at the table (-1984" not in t
    assert "needs a table: 4 planks make one" in t


def test_fresh_world_assumption_only_in_the_first_phase():
    assert "assumed empty" in L.render_next(_fresh(inventory=None, igt_s=5.0))
    t = L.render_next(_fresh(inventory=None, igt_s=5.0, phase="portal"))
    assert "inventory unknown" in t and "assumed empty" not in t


def test_held_tools_are_marked():
    assert {m.id for m in PF.milestones if m.held} == {"stone_pickaxe", "iron_pickaxe"}
    assert not any("stone_pickaxe" in (m.implied or ()) for m in PF.milestones)  # nothing re-implies a lost pickaxe



def test_optional_milestones_are_never_the_current_step():
    """Shield, boat and bed are optional: NEXT / TREE go from flint and steel to lava and the portal (live FULL
    2026-10-09 attempt 014042 went for boat, bed and shield before any lava)."""
    lad = Ladder(default_progression())
    order = [m.id for m in lad.data.milestones]
    opt = {m.id for m in lad.data.milestones if m.optional}
    assert {"shield", "boat", "bed"} <= opt
    done = set(order[: order.index("flint_and_steel") + 1])
    sit = Situation(igt_s=700.0, phase="overworld_kit", inventory={"minecraft:flint_and_steel": 1, "minecraft:bucket": 1, "minecraft:iron_pickaxe": 1}, dim="overworld")
    ups = lad.upcoming(sit, done, n=6)
    assert ups and not (opt & {m.id for m in ups}), [m.id for m in ups]
