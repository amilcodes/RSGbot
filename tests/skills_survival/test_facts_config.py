"""Game numbers come from the fact base (conservative values included); tuning comes from the config."""

import pytest

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase, FactStatus
from rsg.skills.survival import CONFIG_EXTRA_KEY, SurvivalConfig, SurvivalFacts


def test_facts_resolve_through_the_fact_base(full_facts):
    f = SurvivalFacts(full_facts)
    assert f.despawn_ticks == 6000
    assert f.nether_frozen_in_overworld is True
    assert f.sleep_window_start == 12542  # conflicting fact: the conservative (later) tick for "can I sleep yet"
    assert f.first_outdoor_spawn == 13000
    assert f.sleep_ticks == 100 and f.refusal_box == (8.0, 5.0)
    assert f.regen_min_hunger == 18 and f.max_hunger == 20 and f.max_health == 20.0
    # bed.daytime_click_sets_spawn: V08 validated it (true: a daytime click set the spawn and the
    # player respawned at the bed in 5 worlds), so the message is no longer what the respawn point
    # rests on. The skills still read it (it only changes the reported basis).
    if full_facts.effective_status("bed.daytime_click_sets_spawn") is FactStatus.VALIDATED:
        assert full_facts.value("bed.daytime_click_sets_spawn").value is True
        assert f.respawn_needs_message is False
    else:
        assert f.respawn_needs_message is True
    assert SurvivalFacts(FactBase.load_core()).respawn_needs_message is True  # untested (no overlay): read the message
    assert f.lava_destroys_items and f.void_deletes_items and f.corner_hits
    assert f.speed_bps("walk") == pytest.approx(4.317) and f.block_reach > 4.0
    assert "items.despawn_ticks_loaded" in f.used_ids


def test_a_missing_fact_is_not_configured():
    f = SurvivalFacts(FactBase.load_core())
    with pytest.raises(NotConfigured) as e:
        _ = f.max_hunger  # player.max_hunger lives in the knowledge module's fact files
    assert "player.max_hunger" in str(e.value)
    with pytest.raises(TypeError):
        f.num("bed.daytime_click_sets_spawn")


def test_config_from_extras():
    assert SurvivalConfig.from_extras({}) == SurvivalConfig()
    c = SurvivalConfig(near_respawn_blocks=6.0)
    assert SurvivalConfig.from_extras({CONFIG_EXTRA_KEY: c}) is c
    assert SurvivalConfig.from_extras({CONFIG_EXTRA_KEY: {"keep_fire_resistance": 2}}).keep_fire_resistance == 2
    with pytest.raises(Exception):
        SurvivalConfig(cover_hold_s=0.5)  # MODULES: behind the wall for at least 1 s
    with pytest.raises(Exception):
        SurvivalConfig(no_such_field=1)
    assert SurvivalConfig().shelter_interior_half_width == 1  # the 3x3 interior INV-F asks for
