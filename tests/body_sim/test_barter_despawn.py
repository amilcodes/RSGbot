"""Barter frequencies (1.16.1 table), the admire loop, and loaded-time item despawn."""

import collections
import math

import pytest

from rsg.bodies.sim.inventory import SimStack
from rsg.bodies.sim.mobs import barter_stack
from rsg.bodies.sim.testkit import flat_world, place_player, run_until, wear
from rsg.core.units import Dimension

OW, NE = Dimension.OVERWORLD, Dimension.NETHER


def test_barter_draw_frequencies_match_the_table():
    w = flat_world(1)
    n = 40000
    counts: collections.Counter[str] = collections.Counter()
    sizes: dict[str, list[int]] = collections.defaultdict(list)
    for _ in range(n):
        st = w.barter_draw()
        key = st.item + (f":{st.variant}" if st.variant else "")
        counts[key] += 1
        sizes[key].append(st.count)
    total = sum(wt for _, wt, _, _ in w.rules.barter_entries)
    for name, wt, lo, hi in w.rules.barter_entries:
        st = barter_stack(name, lo)
        key = st.item + (f":{st.variant}" if st.variant else "")
        p = wt / total
        sd = math.sqrt(p * (1 - p) / n)
        assert abs(counts[key] / n - p) < 4.5 * sd + 1e-9, (name, counts[key] / n, p)
        assert min(sizes[key]) == lo and max(sizes[key]) == hi
    pearl = w.rules.value("barter.pearl.weight") / w.rules.num("barter.total_weight")
    assert counts["minecraft:ender_pearl"] / n == pytest.approx(pearl, abs=0.005)


def test_piglin_admires_for_the_fact_time_then_throws_loot_toward_the_player():
    w = flat_world(2, dim=NE, half=30)
    wear(w, "minecraft:golden_boots")
    pg = w.spawn_mob("piglin", NE, (0.5, 70, 5.5), persistent=True)
    w.drop_item(NE, (0.5, 70.2, 4.8), SimStack("minecraft:gold_ingot", 3), pickup_delay=0)
    run_until(w, lambda: bool(w.events("piglin_took_gold")), 200)
    took = w.tick
    run_until(w, lambda: bool(w.events("barter")), 400)
    assert w.tick - took == w.rules.barter_examine_ticks + 1 or w.tick - took == w.rules.barter_examine_ticks
    assert pg.admiring == 0
    run_until(w, lambda: len(w.events("barter")) >= 3, 1000)
    assert len(w.events("piglin_took_gold")) == 3 and len(w.events("barter")) == 3  # one ingot at a time


def test_items_despawn_after_the_fact_loaded_ticks():
    w = flat_world(3)
    e = w.drop_item(OW, (3.5, 70.2, 3.5), SimStack("minecraft:cobblestone", 5), pickup_delay=10**9)
    n = w.rules.item_despawn_ticks
    w.run(n - 1)
    assert not e.removed
    w.run(2)
    assert e.removed and w.events("item_despawned")


def test_nether_item_timers_freeze_while_the_player_is_in_the_overworld():
    w = flat_world(4, dim=NE)
    e = w.drop_item(NE, (3.5, 70.2, 3.5), SimStack("minecraft:ender_pearl", 4), pickup_delay=10**9)
    w.run(1000)
    assert e.loaded_age == 1000
    place_player(w, 0.5, 200.0, 0.5, dim=OW)
    w.player.on_ground = False
    w.player.dim = OW
    w.player.y = float(w.store(OW).surface_y(0, 0))
    w.run(3000)
    assert e.loaded_age == 1000 and not e.removed
    assert w.rules.value("nether.frozen_while_player_in_overworld") is True


def test_overworld_spawn_chunks_keep_ageing_when_the_player_is_far_away():
    w = flat_world(5)
    sx, _, sz = w.world_spawn
    e1 = w.drop_item(OW, (sx + 2.5, 70.2, sz + 2.5), SimStack("minecraft:dirt", 1), pickup_delay=10**9)
    far_x = sx + 4000
    e2 = w.drop_item(OW, (far_x + 20.5, 120.0, sz + 0.5), SimStack("minecraft:dirt", 1), pickup_delay=10**9)
    place_player(w, sx + 2000, 300.0, sz)
    w.player.on_ground = False
    w.run(50)
    assert e1.loaded_age >= 50 and e2.loaded_age == 0


def test_death_drops_wait_for_pickup_and_respawn_restores_vitals():
    w = flat_world(6)
    from rsg.bodies.sim.damage import DamageKind
    from rsg.bodies.sim.testkit import give

    give(w, ("minecraft:ender_pearl", 10), ("minecraft:blaze_rod", 3))
    w.player.hunger = 5
    w.kill_player(DamageKind.MELEE, source="zombie")
    assert not w.player.alive and w.player.screen_special == "death"
    w.run(20, stop_on_death=False)
    on_ground = sum(e.stack.count for e in w.entities.values() if getattr(e, "kind", "") == "item" and e.stack.item == "minecraft:ender_pearl" and not e.removed)
    assert on_ground == 10
    w.respawn()
    p = w.player
    assert p.alive and p.health == 20 and p.hunger == 20 and p.saturation == w.rules.hunger["start_saturation"]
    assert p.inventory.is_empty()
