"""Game numbers the calculators need that the frozen core fact base does not (yet) carry.

The module rule is "nothing hard-coded that a fact provides". Every number below is one
that NO core fact provides today. Each entry is keyed by the fact id we asked the core
owner to add (docs/modules/calculators.md, "Core change request"), and
:meth:`rsg.calculators.base.FactReader.pending` always prefers the fact base: as soon as a
fact with that id exists (core data, ``data/facts/`` from the knowledge importers, or a
validation overlay), the fact wins and the local default is no longer used. Every result
that used a local default says so in ``CalcResult.notes``.

``kind`` separates game mechanics (cited, version-pinned) from modelling assumptions
(numbers a researcher assumed, which a strategist should treat with suspicion).
"""

from dataclasses import dataclass
from typing import Literal

from rsg.core.knowledge import FactValue


@dataclass(frozen=True)
class PendingFact:
    """A local default for a fact id that is not in the core fact base yet."""

    id: str
    value: FactValue
    unit: str | None
    source_url: str
    kind: Literal["mechanic", "assumption"]
    note: str


PENDING_FACTS: dict[str, PendingFact] = {
    p.id: p
    for p in (
        PendingFact(
            id="recipe.gold_block_ingots",
            value=9,
            unit="ingots",
            source_url="https://minecraft.wiki/w/Block_of_Gold",
            kind="mechanic",
            note="A block of gold crafts into 9 gold ingots (1.16.1 recipe gold_ingot_from_gold_block).",
        ),
        PendingFact(
            id="recipe.blaze_powder_per_rod",
            value=2,
            unit="items",
            source_url="https://minecraft.wiki/w/Blaze_Powder",
            kind="mechanic",
            note="One blaze rod crafts into 2 blaze powder; one powder plus one pearl crafts one eye of ender.",
        ),
        PendingFact(
            id="end_portal.frame_count",
            value=12,
            unit="frames",
            source_url="https://minecraft.wiki/w/End_portal",
            kind="mechanic",
            note="An End portal has 12 frame blocks.",
        ),
        PendingFact(
            id="armor.damage_reduction",
            value="min(20, max(armor/5, armor - 4*damage/(toughness + 8)))/25",
            unit="fraction",
            source_url="https://minecraft.wiki/w/Armor",
            kind="mechanic",
            note="Fraction of damage removed by armor points and toughness (Java 1.16).",
        ),
        PendingFact(
            id="player.max_health",
            value=20,
            unit="hp",
            source_url="https://minecraft.wiki/w/Health",
            kind="mechanic",
            note="Player maximum health without effects.",
        ),
        PendingFact(
            id="nether.structure_placement_range_chunks",
            value=23,
            unit="chunks",
            source_url="https://minecraft.wiki/w/Bastion_Remnant",
            kind="mechanic",
            note="Nether structure starts lie in the north-west 23x23 chunks of each 27x27-chunk region (separation 4).",
        ),
        PendingFact(
            id="nether.bastion_basalt_fail_fraction",
            value=0.16,
            unit=None,
            source_url="https://minecraft.wiki/w/Basalt_Deltas",
            kind="assumption",
            note="Researchers' assumption from the basalt deltas volume share; not measured.",
        ),
        PendingFact(
            id="stronghold.biome_snap_chunks",
            value=7,
            unit="chunks",
            source_url="https://github.com/Ninjabrain1/Ninjabrain-Bot/blob/main/triangulation.pdf",
            kind="mechanic",
            note="Stronghold starts are moved up to 7 chunks per axis by the biome search (concept from the PDF; no code copied).",
        ),
        PendingFact(
            id="stronghold.second_ring_radius",
            value=[4352, 5888],
            unit="blocks",
            source_url="https://minecraft.wiki/w/Stronghold",
            kind="mechanic",
            note="Second-ring stronghold distance band from the origin (wiki envelope, biome snapping included).",
        ),
        PendingFact(
            id="stronghold.second_ring_count",
            value=6,
            unit="strongholds",
            source_url="https://minecraft.wiki/w/Stronghold",
            kind="mechanic",
            note="Strongholds in the second ring, evenly spaced in angle with an independent random phase.",
        ),
        PendingFact(
            id="dragon.strafe_probability",
            value="1 - ((floor(d^2/512) + 1)/(floor(d^2/512) + 2)) * ((c + 1)/(c + 2))",
            unit=None,
            source_url="https://mcsr.miraheze.org/wiki/Dragon_fight_mechanics",
            kind="mechanic",
            note="After a failed perch roll: strafe chance given player distance d to the fountain top and c crystals alive.",
        ),
    )
}
