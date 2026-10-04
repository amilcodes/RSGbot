"""The dragon bed test (M11 acceptance).

``endgame.perch_bed`` is offered only when the dragon is perched, crystals_alive == 0 and
an obsidian block is verified between player and pillow. It is removed in every other
case, including with a shield in hand.
"""

from typing import Any

import pytest

from rsg.core.events import EventBus, GateBlocked, MemorySink
from rsg.core.items import SlotReading
from rsg.core.knowledge import FactBase
from rsg.core.observation import HudState, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.units import Dimension
from rsg.gates import GatedOptionGenerator, GateRegistry
from rsg.gates import signals as S
from rsg.gates.testing import det, gate_view, make_spec, skill_registry

PERCH_BED = make_spec("endgame.perch_bed", tags=["uses_bed", "attack_dragon"], phases=["dragon"])
SET_RESPAWN = make_spec("survival.set_respawn", tags=["uses_bed"])
SKILLS = skill_registry(PERCH_BED, SET_RESPAWN)


@pytest.fixture(scope="module")
def facts() -> FactBase:
    return FactBase.load_core()


@pytest.fixture
def gen(facts):
    bus = EventBus("t")
    sink = MemorySink()
    bus.add_sink(sink)
    g = GatedOptionGenerator(GateRegistry(facts, bus=bus), bus)
    g.sink = sink  # type: ignore[attr-defined]
    return g


def good(**over: Any) -> dict[str, Any]:
    kw: dict[str, Any] = dict(
        dimension=Dimension.END,
        phase="dragon",
        extras={
            S.EXTRA_DRAGON: S.DragonState(mode=S.DragonMode.PERCHED, distance_blocks=5.0, perches_completed=1),
            S.EXTRA_CRYSTALS_ALIVE: 0,
            S.EXTRA_BED_COVER: S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=True),
        },
    )
    extras = dict(kw["extras"])
    extras.update(over.pop("extras", {}))
    kw["extras"] = {k: v for k, v in extras.items() if v is not None}
    kw.update(over)
    return kw


def offered(gen, **kw) -> list[str]:
    return gen.options(gate_view(**kw), None, SKILLS).offered_names()


def test_offered_when_perched_no_crystals_and_obsidian_verified(gen):
    os_ = gen.options(gate_view(**good()), None, SKILLS)
    assert "endgame.perch_bed" in os_.offered_names()
    bed = os_.decisions[[d.gate_id for d in os_.decisions].index("gate.bed.outside_overworld")]
    assert bed.active and "endgame.perch_bed" not in bed.removed and "verified" in bed.reason
    # every other bed use outside the Overworld stays removed
    assert "survival.set_respawn" not in os_.offered_names()
    assert ("survival.set_respawn", "gate.bed.outside_overworld") in os_.removed


def test_dict_payloads_are_accepted(gen):
    kw = good(
        extras={
            S.EXTRA_DRAGON: {"mode": "perched"},
            S.EXTRA_BED_COVER: {"block_id": "minecraft:obsidian", "between_player_and_pillow": True},
        }
    )
    assert "endgame.perch_bed" in offered(gen, **kw)


def test_perched_from_detector_tag_and_cleared_milestone(gen):
    kw = good(
        extras={S.EXTRA_DRAGON: None, S.EXTRA_CRYSTALS_ALIVE: None},
        detections=[det("entity.minecraft.ender_dragon", 6.0, tags=["perched"])],
        reached=[S.MS_CRYSTALS_CLEARED],
    )
    assert "endgame.perch_bed" in offered(gen, **kw)


UNSAFE_CASES: dict[str, dict[str, Any]] = {
    "dragon_flying": good(extras={S.EXTRA_DRAGON: S.DragonState(mode=S.DragonMode.FLYING)}),
    "dragon_unknown": good(extras={S.EXTRA_DRAGON: None}),
    "dragon_detected_tagged_flying": good(detections=[det("entity.minecraft.ender_dragon", 30.0, tags=["flying"])]),
    "hitbox_tagged_flying": good(detections=[det("hitbox.dragon.head", 30.0, tags=["hitbox_visible", "flying"])]),
    "untagged_detection_without_tracker_state": good(
        extras={S.EXTRA_DRAGON: None}, detections=[det("entity.minecraft.ender_dragon", 6.0, tags=["hitbox_visible"])]
    ),
    "dragon_dying": good(extras={S.EXTRA_DRAGON: S.DragonState(mode=S.DragonMode.DYING)}),
    "crystals_alive": good(extras={S.EXTRA_CRYSTALS_ALIVE: 2}),
    "crystals_unknown": good(extras={S.EXTRA_CRYSTALS_ALIVE: None}),
    "milestone_but_crystal_seen": good(
        extras={S.EXTRA_CRYSTALS_ALIVE: None},
        reached=[S.MS_CRYSTALS_CLEARED],
        detections=[det("entity.minecraft.end_crystal", 40.0)],
    ),
    "cover_is_cobblestone": good(extras={S.EXTRA_BED_COVER: S.BedCover(block_id="minecraft:cobblestone", between_player_and_pillow=True)}),
    "obsidian_not_between": good(extras={S.EXTRA_BED_COVER: S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=False)}),
    "no_cover_reading": good(extras={S.EXTRA_BED_COVER: None}),
    "shield_in_hand_no_cover": good(
        extras={S.EXTRA_BED_COVER: None},
        hud=HudState(health=20.0, offhand=SlotReading.of("minecraft:shield", 1)),
    ),
    "shield_named_as_cover": good(extras={S.EXTRA_BED_COVER: S.BedCover(block_id="minecraft:shield", between_player_and_pillow=True)}),
    "cover_assumed_by_skill": good(
        extras={
            S.EXTRA_BED_COVER: Reading.ok(
                S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=True),
                provenance=Provenance.ASSUMED,
                stamp=Stamp(),
                source="skill.predicted",
            )
        }
    ),
    "cover_low_confidence": good(
        extras={
            S.EXTRA_BED_COVER: Reading(
                value=S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=True),
                status=ReadingStatus.LOW_CONFIDENCE,
                confidence=0.5,
                provenance=Provenance.SIM,
                stamp=Stamp(),
                source="t",
            )
        }
    ),
    "cover_stale": good(
        extras={
            S.EXTRA_BED_COVER: Reading(
                value=S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=True),
                status=ReadingStatus.STALE,
                confidence=1.0,
                provenance=Provenance.SIM,
                stamp=Stamp(),
                source="t",
            )
        }
    ),
    "malformed_cover_payload": good(extras={S.EXTRA_BED_COVER: {"block": "minecraft:obsidian"}}),
    "in_the_nether": good(dimension=Dimension.NETHER),
    "dimension_unknown": good(dimension=Reading.unknown(provenance=Provenance.SIM, stamp=Stamp(), source="t")),
    "dragon_already_killed": good(reached=[S.MS_DRAGON_KILLED]),
}


@pytest.mark.parametrize("case", sorted(UNSAFE_CASES))
def test_removed_in_every_other_case(gen, case):
    names = offered(gen, **UNSAFE_CASES[case])
    assert "endgame.perch_bed" not in names, case


def test_ruleset_mode_needs_pixel_evidence_for_the_cover(facts):
    bus = EventBus("t")
    gen = GatedOptionGenerator(GateRegistry(facts), bus)
    px = Provenance.PIXEL_DETECTOR
    kw = good(mode=RunMode.RULESET_PAUSE, provenance=px)
    assert "endgame.perch_bed" in gen.options(gate_view(**kw), None, SKILLS).offered_names()
    # a cover the world model only dead-reckoned is not evidence
    dr = Reading.ok(
        S.BedCover(block_id="minecraft:obsidian", between_player_and_pillow=True),
        provenance=Provenance.DEAD_RECKONED,
        stamp=Stamp(),
        source="worldmodel",
    )
    kw2 = good(mode=RunMode.RULESET_PAUSE, provenance=px, extras={S.EXTRA_BED_COVER: dr})
    assert "endgame.perch_bed" not in gen.options(gate_view(**kw2), None, SKILLS).offered_names()


def test_bed_gate_blocks_are_logged_with_conservative_flag(gen):
    gen.options(gate_view(**good(extras={S.EXTRA_BED_COVER: None})), None, SKILLS)
    blocked = [e for e in gen.sink.of(GateBlocked) if e.gate_id == "gate.bed.outside_overworld"]
    assert blocked and "endgame.perch_bed" in blocked[0].removed
    # shield.blocks_bed_explosion is untested: the gate runs on its conservative value
    assert blocked[0].used_conservative_fact is True


def test_bed_use_in_the_overworld_is_not_gated(gen):
    names = gen.options(gate_view(dimension=Dimension.OVERWORLD, phase="overworld_kit"), None, SKILLS).offered_names()
    assert "survival.set_respawn" in names


def test_shield_reading_never_satisfies_the_exception_predicate(facts):
    reg = GateRegistry(facts)
    view = gate_view(**good(extras={S.EXTRA_BED_COVER: None}, hud=HudState(offhand=SlotReading.of("minecraft:shield", 1))))
    allowed, blockers = reg.allows(view, PERCH_BED)
    assert not allowed and "gate.bed.outside_overworld" in blockers
