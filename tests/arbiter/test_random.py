"""RandomArbiter: seeded, reproducible, uniform, offered-only (the ablation baseline)."""

import random
from collections import Counter

from rsg.arbiter import RandomArbiter, seed_from_run_id
from rsg.arbiter.testing import arbiter_view, offer, option_set
from rsg.core.arbiter import ArbiterKind, ArbiterStatus

NAMES = ["overworld.mine_iron", "overworld.chop_tree", "overworld.loot_chest", "survival.eat", "overworld.wait"]


def _sets(seed: int, n: int):
    rng = random.Random(seed)
    return [option_set(*[offer(x, rng.uniform(0, 3)) for x in rng.sample(NAMES, rng.randint(1, len(NAMES)))]) for _ in range(n)]


async def _run(arb: RandomArbiter, sets) -> list[str | None]:
    return [(await arb.choose(arbiter_view(seq=i + 1), None, s)).chosen for i, s in enumerate(sets)]


async def test_same_seed_same_choices_different_seed_differs():
    sets = _sets(1, 200)
    a = await _run(RandomArbiter(42), sets)
    b = await _run(RandomArbiter(42), sets)
    c = await _run(RandomArbiter(43), sets)
    assert a == b
    assert a != c


async def test_only_offered_and_roughly_uniform():
    arb = RandomArbiter(5)
    os_ = option_set(*[offer(n, float(i)) for i, n in enumerate(NAMES)])
    counts: Counter[str] = Counter()
    n = 5000
    for i in range(n):
        d = await arb.choose(arbiter_view(seq=i + 1), None, os_)
        assert d.status is ArbiterStatus.OK and os_.contains(d.chosen)
        counts[d.chosen] += 1
    expected = n / len(NAMES)
    chi2 = sum((counts[k] - expected) ** 2 / expected for k in NAMES)
    assert chi2 < 20.5  # chi-square, 4 dof, p ~ 0.0004: ignores the scores entirely
    assert set(counts) == set(NAMES)


async def test_forced_options_are_respected_by_default_but_can_be_ablated():
    os_ = option_set(offer("overworld.mine_iron", 1.0), offer("survival.bank_or_retrieve", 100.0))
    arb = RandomArbiter(1)
    for i in range(20):
        assert (await arb.choose(arbiter_view(seq=i + 1), None, os_)).chosen == "survival.bank_or_retrieve"
    pure = RandomArbiter(1, respect_forced=False)
    seen = {(await pure.choose(arbiter_view(seq=i + 1), None, os_)).chosen for i in range(40)}
    assert seen == {"overworld.mine_iron", "survival.bank_or_retrieve"}


async def test_probabilities_and_rationale_record_the_draw():
    arb = RandomArbiter(9)
    d = await arb.choose(arbiter_view(), None, option_set(offer("overworld.mine_iron"), offer("overworld.chop_tree")))
    assert d.arbiter is ArbiterKind.RANDOM
    assert d.probabilities == {"overworld.mine_iron": 0.5, "overworld.chop_tree": 0.5}
    assert "seed=9" in d.rationale and arb.draws == 1


async def test_shares_call_building_with_coded():
    d = await RandomArbiter(3).choose(arbiter_view(health=20.0), None, option_set(offer("overworld.mine_iron")))
    assert {a.name for a in d.call.abort_conditions} == {"core.health_below", "core.dead"}


async def test_empty_set_and_seed_derivation():
    assert (await RandomArbiter(0).choose(arbiter_view(), None, option_set())).status is ArbiterStatus.NO_OPTION
    assert seed_from_run_id("run-1") == seed_from_run_id("run-1") != seed_from_run_id("run-2")
    assert 0 <= seed_from_run_id("x") < 2**63
    assert RandomArbiter(11).availability().detail == "seed=11"


async def test_coded_safety_first_by_default_and_ablatable():
    fire = option_set(offer("overworld.mine_iron", 3.0), offer("reflex.extinguish", 0.5), offer("overworld.chop_tree", 1.0))
    arb = RandomArbiter(2)
    for i in range(20):
        d = await arb.choose(arbiter_view(on_fire=True, seq=i + 1), None, fire)
        assert d.chosen == "reflex.extinguish" and d.rationale.startswith("tier=safety")
    assert arb.draws == 0
    fights = option_set(offer("nether.attack_piglin", 1.0, tags=("attack_piglin",)), offer("nether.loot_chest", 1.0))
    seen = {(await arb.choose(arbiter_view(health=6.0, seq=i + 1), None, fights)).chosen for i in range(30)}
    assert seen == {"nether.loot_chest"}
    only_fight = option_set(offer("nether.attack_piglin", 1.0, tags=("attack_piglin",)))
    assert (await arb.choose(arbiter_view(health=6.0), None, only_fight)).status is ArbiterStatus.NO_OPTION
    raw = RandomArbiter(2, respect_safety=False)
    seen = {(await raw.choose(arbiter_view(health=6.0, seq=i + 1), None, fights)).chosen for i in range(40)}
    assert seen == {"nether.attack_piglin", "nether.loot_chest"}


async def test_safety_screen_keeps_idle_and_cooled_options_uniform():
    arb = RandomArbiter(4)
    os_ = option_set(offer("overworld.wait", 1.0), offer("overworld.mine_iron", 1.0))
    seen = {(await arb.choose(arbiter_view(seq=i + 1), None, os_)).chosen for i in range(40)}
    assert seen == {"overworld.wait", "overworld.mine_iron"}
