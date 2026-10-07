"""The coded scheduler does not answer hunger with ``survival.eat`` when nothing edible is held
(C2, 2026-10-07: a fresh spawn with no food; the hungry rule picked survival.eat 9 times)."""

from rsg.arbiter import CodedScheduler, CodedTier
from rsg.arbiter.testing import arbiter_view, directive, offer, option_set
from rsg.core.directive import ObjectiveSpec, RiskPolicyUpdate
from rsg.core.ledger import InventoryItem, InventorySnapshot
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.knowledge.facts import load_fact_base

FACTS = load_fact_base()


def _view(*items: tuple[str, int], known: bool = True, hunger: int = 15):
    inv = InventorySnapshot(items=tuple(InventoryItem(item=i, count=n, verified_at=Stamp(tick=0, wall=0.0), provenance=Provenance.PIXEL_GUI) for i, n in items), known=known)
    return arbiter_view(hunger=hunger).evolve(inventory=inv)


def _tier(d) -> str:
    return d.rationale.split(";")[0].removeprefix("tier=")


GOAL = directive(objectives=[ObjectiveSpec(kind="skill", target="overworld.gather")])
OFFER = option_set(offer("overworld.gather", 1.0), offer("survival.eat", 0.5))


async def test_hungry_with_no_food_held_goes_on_with_the_objective():
    d = await CodedScheduler(facts=FACTS).choose(_view(("minecraft:oak_log", 3)), GOAL, OFFER)
    assert d.chosen == "overworld.gather" and _tier(d) == CodedTier.OBJECTIVE


async def test_hungry_with_food_held_still_eats():
    d = await CodedScheduler(facts=FACTS).choose(_view(("minecraft:bread", 2)), GOAL, OFFER)
    assert d.chosen == "survival.eat" and _tier(d) == CodedTier.SAFETY


async def test_an_unknown_inventory_still_eats():
    """Unknown is not "no food": the hotbar alone cannot rule out food in the main inventory."""
    d = await CodedScheduler(facts=FACTS).choose(_view(known=False), GOAL, OFFER)
    assert d.chosen == "survival.eat" and _tier(d) == CodedTier.SAFETY


async def test_no_pre_fight_swap_to_eat_without_food():
    os_ = option_set(offer("survival.fight_threat", 3.0, tags=("melee",)), offer("survival.eat", 0.5))
    risk = directive(risk=RiskPolicyUpdate(pre_fight_min_hunger=20))
    d = await CodedScheduler(facts=FACTS).choose(_view(hunger=19), risk, os_)
    assert d.chosen == "survival.fight_threat"
