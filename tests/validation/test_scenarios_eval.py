"""Pass criteria on synthetic runs (the shapes the RCON procedures and the rsg-practice mod write)."""

import numpy as np
import pytest

from rsg.validation.results import FactDecision, Sample, ScenarioRun
from rsg.validation.scenarios import get_scenario
from rsg.validation.scenarios.v02_shield_vs_blasts import source_family
from rsg.validation.scenarios.v07_crystal_melee import classify
from rsg.validation.scenarios.v16_guide_statements import fisher_exact_two_sided, sector_of
from rsg.validation.scenarios.v20_pause_frame import frame_motion, menu_score, pause_variant

V = FactDecision.VALIDATED
C = FactDecision.CONFLICTING
I = FactDecision.INCONCLUSIVE


def run(vid, samples, *, params=None, seed=None, driver_values=None, rid="r1", status="completed"):
    sc = get_scenario(vid)
    return ScenarioRun(
        run_id=rid, experiment=sc.experiment, validation_id=vid, fact_ids=sc.fact_ids, driver="synthetic", minecraft_version="1.16.1",
        started_at="2026-10-04T00:00:00Z", finished_at="2026-10-04T01:00:00Z", status=status,
        world={"seed": seed, "difficulty": "easy"}, params=params or {},
        samples=tuple(Sample(i=i, params=p, measured=m, outcome=o) for i, (p, m, o) in enumerate((*s, "ok")[:3] for s in samples)),
        driver_measured_values=driver_values or {},
    )


def decide(vid, runs, facts):
    return get_scenario(vid).evaluate(runs if isinstance(runs, list) else [runs], facts)


def test_runs_of_other_ids_and_failed_runs_are_ignored(facts):
    good = run("V17", [({"kill": k}, {"rods": 0}) for k in range(20)])
    other = run("V03", [({"projectile": "blaze_small_fireball", "difficulty": "easy"}, {"damage": 5.0})])
    aborted = run("V17", [({"kill": k}, {"rods": 1}) for k in range(20)], status="aborted", rid="r2")
    v = decide("V17", [good, other, aborted], facts)
    assert v.fact("blaze.snowball_kill_drops_rod").measured_value is False and v.run_ids == ("r1",)


def test_v01_rates_and_mixing(facts):
    casts = [({"kind": "cast", "cast": i}, {"completed": True, "seconds": 90.0, "lava_placements": 10, "water_placements": 4}) for i in range(50)]
    places = [({"kind": "placement", "cast": 0}, {"result": r}) for r in ["obsidian"] * 10 + ["cobblestone"]]
    v = decide("V01", run("V01", casts + places), facts)
    f = v.fact("portal.bucket_cast_order")
    assert f.decision is V and f.measured_value["lava_trips"] == 10 and f.measured_value["seconds"] == [90.0, 90.0]
    assert v.fact("fluid.mixing").decision is V and v.passed
    slow = casts[:-2] + [({"kind": "cast", "cast": 48}, {"completed": True, "seconds": 400.0}), ({"kind": "cast", "cast": 49}, {"completed": False, "seconds": None})]
    v2 = decide("V01", run("V01", slow + [({"kind": "placement"}, {"result": "diamond_block"})]), facts)
    # fluid.mixing has no conservative branch: a refutation is reported, never written as conflicting
    assert v2.fact("portal.bucket_cast_order").decision is C and v2.fact("fluid.mixing").decision is I and v2.passed is False
    assert v2.details["fluid_mixing_refuted"] == ["diamond_block"]
    # the mod's observer: cast samples only for finished casts, attempts from params.casts
    mod = run("V01", [({"kind": "cast", "cast": i}, {"seconds": 100.0}) for i in range(45)], params={"casts": 50})
    assert decide("V01", mod, facts).fact("portal.bucket_cast_order").decision is C


def blast(source, d, shield, cover, dmg, n=5, **extra):
    return [({"source": source, "distance": d, "shield": shield, "cover": cover, "subject": "player"}, {"damage": dmg, **extra}) for _ in range(n)]


def test_v02_shield_needs_controls_and_calculator(facts):
    from rsg.calculators.base import FactReader
    from rsg.calculators.explosion import explosion_breakdown, explosion_power

    r = FactReader(facts)
    bed2 = explosion_breakdown(r, explosion_power(r, "bed", None), 2.0, 1.0, "easy")["damage"]
    cr3 = explosion_breakdown(r, explosion_power(r, "end_crystal", None), 3.0, 1.0, "easy")["damage"]
    samples = blast("bed_nether", 2, False, "none", bed2) + blast("end_crystal", 3, False, "none", cr3) + blast("end_crystal", 3, True, "none", cr3)
    v = decide("V02", run("V02", samples), facts)
    assert v.details["calculator_agrees"] is True
    assert v.fact("shield.blocks_crystal_explosion").decision is V and v.fact("shield.blocks_crystal_explosion").measured_value is False
    assert v.fact("shield.blocks_bed_explosion").decision is I  # no shielded bed samples (RCON cannot make them)
    proxy = blast("bed_nether", 2, True, "none", 0.0)
    proxy = [({**p, "subject": "proxy"}, {"damage": 0.0, "easy_equivalent": 0.0, "shield_blocked": True}) for p, _ in proxy]
    v2 = decide("V02", run("V02", samples + proxy), facts)
    assert v2.fact("shield.blocks_bed_explosion").measured_value is True and v2.fact("shield.blocks_bed_explosion").agrees_with_recorded is False
    wrong = blast("bed_nether", 2, False, "none", bed2 + 5) + blast("end_crystal", 3, True, "none", cr3)
    v3 = decide("V02", run("V02", wrong + blast("end_crystal", 3, False, "none", cr3)), facts)
    assert v3.fact("shield.blocks_crystal_explosion").decision is C and v3.passed is False
    assert source_family("respawn_anchor_overworld") == "respawn_anchor"
    with pytest.raises(ValueError):
        source_family("tnt")


def test_v03_inconsistent_hits_conflict(facts):
    s = [({"projectile": "blaze_small_fireball", "difficulty": "easy"}, {"first_hit_damage": d}) for d in (3.5, 5, 5, 5, 3.5)]
    v = decide("V03", run("V03", s), facts)
    assert v.fact("blaze.fireball_damage_easy").decision is C
    assert v.fact("drowned.trident_damage_normal").decision is I and v.passed is False


def test_v04_fire_resistance(facts):
    fr = [({"kind": "volley", "fire_resistance": True}, {"damage": 0.0})] * 3
    ctl = [({"kind": "volley", "fire_resistance": False}, {"damage": 6.0})] * 3
    melee = [({"kind": "melee", "fire_resistance": True}, {"damage": 4.0})] * 3
    v = decide("V04", run("V04", fr + ctl + melee), facts)
    assert v.fact("fire_resistance.blocks_blaze_fireball").measured_value is True
    assert v.fact("fire_resistance.blocks_blaze_melee").measured_value is False and v.passed
    no_hits = [({"kind": "volley", "fire_resistance": False}, {"damage": 0.0})] * 3
    assert decide("V04", run("V04", fr + no_hits), facts).fact("fire_resistance.blocks_blaze_fireball").decision is I
    mixed = [({"kind": "volley", "fire_resistance": True}, {"damage": d}) for d in (0.0, 0.0, 5.0)]
    assert decide("V04", run("V04", mixed + ctl), facts).fact("fire_resistance.blocks_blaze_fireball").decision is C


def test_v05_breath_rate(facts):
    s = [({"cloud": "sitting_flaming"}, {"hp_per_s": r, "lifetime_ticks": 200, "radius_over_time": [{"tick": 0, "radius": 3.0}]}) for r in (5.8, 6.1, 6.0)]
    v = decide("V05", run("V05", s), facts)
    f = v.fact("dragon.breath_damage_per_second")
    # a safety budget: the worst perch, rounded up to half points -- never the mean
    assert f.decision is V and f.measured_value == 6.5 and v.passed is True
    s_mean_ok = [({"cloud": "sitting_flaming"}, {"hp_per_s": r, "lifetime_ticks": 200}) for r in (5.5, 6.0, 6.0)]
    f2 = decide("V05", run("V05", s_mean_ok), facts).fact("dragon.breath_damage_per_second")
    assert f2.measured_value == 6.0 and f2.agrees_with_recorded
    no_life = [({"cloud": "sitting_flaming"}, {"hp_per_s": r}) for r in (5.8, 6.1, 6.0)]
    assert decide("V05", run("V05", no_life), facts).passed is False  # the cloud's lifetime is part of the criterion
    spread_within_budget = [({"cloud": "sitting_flaming"}, {"hp_per_s": r}) for r in (1.0, 4.0, 6.0)]
    assert decide("V05", run("V05", spread_within_budget), facts).fact("dragon.breath_damage_per_second").decision is C
    over_budget = [({"cloud": "sitting_flaming"}, {"hp_per_s": r}) for r in (1.0, 6.0, 9.2)]
    f3 = decide("V05", run("V05", over_budget), facts).fact("dragon.breath_damage_per_second")
    assert f3.decision is V and f3.measured_value == 9.5  # above the 6 HP/s budget: the worst case replaces it


def test_v06_stance(facts):
    s = [({"how": "agent"}, {"dragon_hp_removed": 40.0, "player_hp_lost": 0.5, "obsidian_between": True})] * 5
    v = decide("V06", run("V06", s), facts)
    assert v.fact("dragon.bed_damage_perched").measured_value == 40.0 and v.fact("bed.damage_fully_blocked").measured_value == 1 and v.passed
    misses = s[:3] + [({"how": "agent"}, {"dragon_hp_removed": 0.0, "player_hp_lost": 0.0, "obsidian_between": True})] * 2
    # the misses count: mean 24 HP, not 40
    assert decide("V06", run("V06", misses), facts).fact("dragon.bed_damage_perched").measured_value == 24.0
    bad = [({"how": "agent"}, {"dragon_hp_removed": 40.0, "player_hp_lost": 9.2, "obsidian_between": True})] * 5
    f = decide("V06", run("V06", bad), facts).fact("bed.damage_fully_blocked")
    # no conservative branch: the measured worst case is recorded, never a conflicting row
    assert f.decision is V and f.measured_value == 9.5 and f.agrees_with_recorded is False
    unseen = [({"how": "agent"}, {"dragon_hp_removed": 40.0, "player_hp_lost": 0.0, "obsidian_between": None})] * 5
    assert decide("V06", run("V06", unseen), facts).fact("bed.damage_fully_blocked").decision is I


def test_v07_classes(facts):
    assert classify(30, 20) == "lethal" and classify(1.0, 20) == "one_damage" and classify(7, 20) == "other"
    s = [({"stance": "open"}, {"damage": 7.0})] * 3
    assert decide("V07", run("V07", s), facts).fact("end_crystal.melee_outcome").decision is C


def test_v09_threshold_selection(facts):
    rng = np.random.default_rng(5)
    s = [({"seed": i}, {"signal": int(rng.integers(28, 60)), "present": True}) for i in range(25)]
    s += [({"seed": 100 + i}, {"signal": int(rng.integers(0, 15)), "present": False}) for i in range(25)]
    v = decide("V09", run("V09", s), facts)
    f = v.fact("bastion.entity_counter_threshold")
    assert f.decision is V and 15 <= f.measured_value <= 28 and v.calibration["tpr"] >= 0.9
    noisy = [({"seed": i}, {"signal": int(rng.integers(0, 60)), "present": bool(i % 2)}) for i in range(60)]
    assert decide("V09", run("V09", noisy), facts).fact("bastion.entity_counter_threshold").decision is C


def test_v10_pie_chart(facts):
    pos = [({"distance": d, "render_distance": 8}, {"detected": True, "percent": 2.0}) for d in [8, 16, 24, 32, 48] * 4]
    neg = [({"distance": None, "render_distance": 8}, {"detected": False, "percent": None})] * 10
    v = decide("V10", run("V10", pos + neg), facts)
    assert v.fact("pie_chart.spawner_signal").decision is V and v.calibration is not None
    neg_bad = [({"distance": None, "render_distance": 8}, {"detected": True})] * 10
    f = decide("V10", run("V10", pos + neg_bad), facts).fact("pie_chart.spawner_signal")
    assert f.decision is C and f.measured_value == "tie_breaker_only"


def test_v11_mixed_offsets_conflict(facts):
    s = [({}, {"target_chunk_offset": [8, 8] if i % 2 else [4, 4], "horizontal_distance_at_throw": 50.0, "rose": True}) for i in range(20)]
    v = decide("V11", run("V11", s), facts)
    assert v.fact("eye.target_chunk_offset").decision is C and v.fact("eye.sink_distance_blocks").decision is I


def test_v12_throughput_both_shapes(facts):
    sessions = [({"kind": "session", "piglins": 3}, {"ingots_spent": 40, "seconds": 120.0, "pearls": 5, "piglins_served": 3}) for _ in range(3)]
    f = decide("V12", run("V12", sessions), facts).fact("booth.barter_throughput")
    assert f.decision is V and f.measured_value == {"piglins": [3, 3], "minutes_per_100_ingots": {"3": 5.0}}
    mod_runs = [run("V12", [({"barter": i}, {"pearls": 1, "seconds_since_first_throw": i * 2.0}) for i in range(40)], params={"piglins": 5}, rid=f"m{k}") for k in range(3)]
    f2 = decide("V12", mod_runs, facts).fact("booth.barter_throughput")
    assert f2.decision is V and f2.measured_value["piglins"] == [5, 5]
    assert decide("V12", run("V12", sessions[:2]), facts).fact("booth.barter_throughput").decision is I


def test_v13_no_safe_height(facts):
    s = [({"height": h}, {"hits_taken": 1, "player_hits_landed": 2}) for h in (3, 4) for _ in range(5)]
    v = decide("V13", run("V13", s), facts)
    # nothing bounds the hits: the safe-height fact turns conflicting, the reach fact cannot be recorded safely
    assert v.fact("golem.safe_pillar_height").decision is C and v.fact("golem.cannot_attack_above").decision is I
    bounded = s + [({"height": 5}, {"hits_taken": 0, "player_hits_landed": 3}) for _ in range(5)]
    v2 = decide("V13", run("V13", bounded), facts)
    f = v2.fact("golem.cannot_attack_above")
    assert f.decision is V and f.measured_value == 5 and f.agrees_with_recorded is False
    assert v2.fact("golem.safe_pillar_height").measured_value == 5


def test_v14_incomplete_table(facts):
    s = [({"height": h}, {"damage": 0.0}) for h in range(5, 60)]
    v = decide("V14", run("V14", s, params={"height_min": 5, "height_max": 60}), facts)
    assert v.fact("boat.fall_immunity_exceptions").decision is I and v.details["missing"] == [60]


def test_v16_statements(facts):
    rooms = [({"kind": "stronghold"}, {"bfs_hops": h}) for h in [6] * 20 + [7] * 20 + [9] * 8 + [12] * 2]
    forts = [({"kind": "fortress"}, {"bearing_deg": (i * 45.0 + 10) % 360 - 180}) for i in range(104)]
    ends = [({"kind": "path_end", "fight": i // 3}, {"crystals_alive": 0, "perched": i % 3 == 0, "player_distance": float(i % 50)}) for i in range(90)]
    v = decide("V16", run("V16", rooms + forts + ends), facts)
    f = v.fact("stronghold.portal_room_distance")
    assert f.decision is V and f.measured_value["never_within"] == 5 and f.measured_value["exactly_6_pct"] == 40.0
    assert v.fact("nether.fortress_generation_direction_independent").decision is V
    assert v.fact("dragon.perch_probability").decision is V and v.details["card_lint_hits"] == []
    east_west = [({"kind": "fortress"}, {"bearing_deg": 0.0 if i % 2 else 180.0}) for i in range(104)]
    f = decide("V16", run("V16", east_west), facts).fact("nether.fortress_generation_direction_independent")
    assert f.decision is V and f.measured_value is False  # no conservative branch: "direction matters" is recorded
    # samples never raise the recorded room bound; they lower it when they contradict it
    far = [({"kind": "stronghold"}, {"bfs_hops": h}) for h in [9] * 50]
    assert decide("V16", run("V16", far), facts).fact("stronghold.portal_room_distance").measured_value["never_within"] == 5
    near = [({"kind": "stronghold"}, {"bfs_hops": h}) for h in [4] + [12] * 49]
    m = decide("V16", run("V16", near), facts).fact("stronghold.portal_room_distance").measured_value
    assert m["never_within"] == 3 and m["within_10_pct_min"] == 2.0
    # path ends that depart from 1/(3 + c) but fit 1/(k + c) record the fitted formula
    rich = [({"kind": "path_end", "fight": i // 2}, {"crystals_alive": c, "perched": j < (60 if c == 0 else 30)}) for c in (0, 2) for i, j in enumerate(range(100))]
    pf = decide("V16", run("V16", rich), facts)
    perch = pf.fact("dragon.perch_probability")
    assert perch.decision is V and perch.measured_value != "1/(3 + c)" and pf.details["perch_fit"]["k"] < 3
    exits_only = [({"kind": "dragon_phase"}, {"from": "HoldingPattern", "to": "LandingApproach"})] * 30
    assert decide("V16", run("V16", exits_only), facts).fact("dragon.perch_probability").decision is I
    assert sector_of(-1.0) == 7 and sector_of(359.9) == 7 and sector_of(0.0) == 0
    assert fisher_exact_two_sided(5, 5, 5, 5) == pytest.approx(1.0) and fisher_exact_two_sided(0, 0, 0, 0) is None


def test_v18_water_trap(facts):
    s = [({"build": i}, {"caught": True}) for i in range(3)]
    assert decide("V18", run("V18", s), facts).fact("dragon.water_trap_works").measured_value is True
    mixed = [({"build": i}, {"caught": i == 0}) for i in range(3)]
    assert decide("V18", run("V18", mixed), facts).fact("dragon.water_trap_works").decision is C
    mod = run("V18", [({"interval_ticks": 5}, {"phase": "x"})], driver_values={"dragon.water_trap_works": {"caught": 0, "not_caught": 3}})
    assert decide("V18", mod, facts).fact("dragon.water_trap_works").measured_value is False


def test_v19_band_outside_records_conflicts(facts):
    s = [({"ring": 1, "world": i}, {"distance": 900.0 if i == 0 else 2000.0}) for i in range(200)]
    f = decide("V19", run("V19", s), facts).fact("stronghold.first_ring_radius")
    # outside every candidate: the validated band is wider than anything recorded (never narrower)
    assert f.decision is V and f.measured_value == [900 - 16, 2816] and f.agrees_with_recorded is False
    wide = [({"ring": 1, "world": i}, {"distance": 1285.0 + i * (2810.0 - 1285.0) / 199}) for i in range(200)]
    assert decide("V19", run("V19", wide), facts).fact("stronghold.first_ring_radius").measured_value == [1280, 2816]
    inner = [({"ring": 1, "world": i}, {"distance": 1500.0 + i * 5}) for i in range(200)]  # envelope 1500-2495
    assert decide("V19", run("V19", inner), facts).fact("stronghold.first_ring_radius").measured_value == [1408, 2688]


def test_v20_pauses(facts):
    esc = [({"variant": "esc_menu", "pause": i}, {"world_time_advanced": 0, "frame_motion": 0.0, "menu_present": True}) for i in range(50)]
    f3 = [({"variant": "f3_esc", "pause": i}, {"world_time_advanced": 0, "frame_motion": 0.1, "menu_present": False}) for i in range(50)]
    v = decide("V20", run("V20", esc + f3), facts)
    assert v.fact("game.menu_freezes_world").measured_value is True and v.fact("validation.pause_frame_f3esc").measured_value is True and v.passed
    f3_menu = [({"variant": "f3_esc"}, {"world_time_advanced": 0, "menu_present": True}) for _ in range(50)]
    f = decide("V20", run("V20", esc + f3_menu), facts).fact("validation.pause_frame_f3esc")
    assert f.decision is V and f.measured_value is False
    # the mod's pause_freeze samples carry the world half only: the frame half stays undecided
    mod = [({"pause": i}, {"world_time_advanced": 0, "max_mover_displacement": 0.0, "marks": [{"key": "variant", "value": "f3+esc"}]}) for i in range(50)]
    assert pause_variant(Sample(i=0, params={"pause": 0}, measured=mod[0][1])) == "f3_esc"
    assert decide("V20", run("V20", mod), facts).fact("validation.pause_frame_f3esc").decision is I


def test_frame_analysis_on_synthetic_frames():
    rng = np.random.default_rng(0)
    still = rng.integers(0, 255, (72, 128, 3), dtype=np.uint8)
    moved = still.copy()
    moved[60:70, 100:120] = 255 - moved[60:70, 100:120]  # an entity moved outside the F3 text areas
    text = still.copy()
    text[5:20, 5:40] = 0  # F3 text changed (masked)
    assert frame_motion([still, still.copy()]) == 0.0
    assert frame_motion([still, text]) == 0.0
    assert frame_motion([still, moved]) > 1.0
    darker = (still * 0.5).astype(np.uint8)
    assert menu_score(still, darker) < 0.6 and menu_score(still, still) == pytest.approx(1.0)
    with pytest.raises(ValueError):
        frame_motion([still])
