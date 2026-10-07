"""Gate policy: playbook geometry stated in the gate catalog rules, and the evidence levels.

Game numbers (anger radius, enderman height, golem pillar height, bed cover block ...)
come from the :class:`~rsg.core.knowledge.FactBase`. Thresholds the strategist may tune
come from the :class:`~rsg.core.directive.RiskPolicy` in force (edge margin, lava
margin, voluntary drop, confidence floor). What is left are a few geometric parameters
that the catalog states in its rule text and the fact base does not carry yet; they live
here, bounded so that they can only be made stricter. ``docs/modules/gates.md`` asks for
them to become facts (core change request).

Evidence levels used by every predicate (asymmetric on purpose):

* **danger** - any value-carrying reading (OK, LOW_CONFIDENCE or STALE) counts as
  evidence that a hazard is present. A gate is never switched off by doubt.
* **confident** - status OK, confidence at or above the risk policy's
  ``min_perception_confidence`` and provenance other than ASSUMED. Needed to conclude
  that a hazard is ABSENT (gate inactive).
* **verified** - confident, and the provenance is either observational evidence in the
  view's run mode (``rsg.core.ruleset.evidence_allowed``) or one of the derived
  provenances the signal contract accepts for that particular extras key
  (:data:`rsg.gates.signals.DERIVED_EVIDENCE_BY_KEY`: e.g. a LEDGER bunker geometry or a
  CALCULATED crystal count). ASSUMED and DEAD_RECKONED never verify. Needed for the
  positive safety conditions that switch a gate off or let an exception apply (obsidian
  cover, perched dragon, gold armour worn, 2-high roofed cell ...).
"""

from typing import Any, TypeVar, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from rsg.core.observation import Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode, evidence_allowed

from .signals import coerce_payload

T = TypeVar("T")


class GatePolicy(BaseModel):
    """Catalog-rule geometry not (yet) in the fact base. Bounds only allow stricter values."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dragon_jump_guard_blocks: float = Field(20.0, ge=20.0, le=64.0)
    """gate.dragon.never_jump_near: 'jumps within 20 blocks of the dragon'."""

    bunker_doorway_max_width_blocks: int = Field(1, ge=1, le=1)
    """gate.blaze.doorway_only: 'doorway 1 wide, 2 high'. The height check uses fact wither_skeleton.height."""

    block_reach_fact_id: str = "player.block_reach_blocks"
    """Fact consulted for gate.portal.scaffold_not_wood's 'within reach'; absent from the core facts today."""

    block_reach_fallback_blocks: float = Field(6.0, ge=5.0, le=8.0)
    """Used while ``block_reach_fact_id`` is missing: a conservative bound above the survival block reach."""

    lava_front_half_angle_deg: float = Field(45.0, ge=0.0, le=45.0)
    """gate.lava.no_fight_with_lava_behind: lava strictly within this yaw offset of the crosshair is
    'in front'; everything else (sides, which knockback can reach since it is not exactly opposite
    the crosshair, and unknown bearings) counts as behind."""

    bunker_spawner_min_distance_blocks: float = Field(1.0, ge=1.0, le=2.0)
    bunker_spawner_max_distance_blocks: float = Field(2.0, ge=1.0, le=2.0)
    """gate.blaze.doorway_only: 'doorway ... 1-2 blocks from the spawner' (BlazeBunker.spawner_distance_blocks)."""

    boat_drop_tested_min_blocks: float = Field(5.0, ge=5.0, le=60.0)
    boat_drop_tested_max_blocks: float = Field(60.0, ge=5.0, le=60.0)
    """gate.boat.untested_drop: the height range V14 drops through ('from 5 to 60 blocks in 1-block
    steps', validation_facts.yaml). Heights outside it are untested whatever the overlay says. A
    validation overlay may narrow it further with ``measured_value: {failing: [...], tested: [lo, hi]}``."""

    boat_drop_height_tolerance_blocks: float = Field(0.1, ge=0.0, le=0.25)
    """A planned boat drop must be within this of a whole block height (V14 tests whole heights only)."""

    @model_validator(mode="after")
    def _ranges(self) -> Self:
        if self.bunker_spawner_min_distance_blocks > self.bunker_spawner_max_distance_blocks:
            raise ValueError("bunker spawner distance range is empty")
        if self.boat_drop_tested_min_blocks > self.boat_drop_tested_max_blocks:
            raise ValueError("boat drop tested range is empty")
        return self


# --- reading evidence levels ------------------------------------------------------------------------------


def danger_value(reading: Reading[Any] | None) -> Any | None:
    """Any value the reading carries (OK, LOW_CONFIDENCE or STALE); ``None`` when it carries none."""
    if reading is None or not reading.known:
        return None
    return reading.value


def confident_value(reading: Reading[Any] | None, floor: float) -> Any | None:
    """The value when fresh (OK), at or above ``floor`` and not merely ASSUMED; else ``None``."""
    if reading is None or not reading.known:
        return None
    if reading.status is not ReadingStatus.OK or reading.confidence < floor:
        return None
    if reading.provenance is Provenance.ASSUMED:
        return None
    return reading.value


_NEVER_VERIFIES: frozenset[Provenance] = frozenset({Provenance.ASSUMED, Provenance.DEAD_RECKONED})


def verified_value(
    reading: Reading[Any] | None,
    floor: float,
    mode: RunMode,
    accepted_derived: frozenset[Provenance] = frozenset(),
) -> Any | None:
    """The value when confident AND its provenance is observational evidence in ``mode``
    (or one of ``accepted_derived``; ASSUMED and DEAD_RECKONED are never accepted)."""
    v = confident_value(reading, floor)
    if v is None or reading is None:
        return None
    prov = reading.provenance
    if evidence_allowed(mode, prov):
        return v
    if prov in accepted_derived and prov not in _NEVER_VERIFIES:
        return v
    return None


def payload(value: Any, model: Any) -> Any | None:
    """Coerce an extras payload to its model (``None`` when absent or malformed)."""
    return coerce_payload(value, model)


LAVA_LIGHT_REFUTE_MAX = 4
"""F3 block light at the player's cell at or below this refutes a PIXEL lava sighting within the lava
margin. Lava emits light 15, one level less per block of air path; lava the camera can see within the
margin (a horizontal gap of 2, up to 4 below or 3 above) is at most ~9 blocks of air path from the
player's cell, so the block light there is at least 6. Live S1 2026-10-07 (attempt 162022): "lava 0.6
blocks away" on a mountain slope with F3 "Client Light: 15 (15 sky, 0 block)": a rose bush (fixed in
the detector); the alarm, the ledge-guard reflex and the walker all stopped on it."""


def light_refutes_pixel_lava(f3: Any) -> bool:
    """The F3 reading's block light (``light_block``) says no lava is within the lava margin, so a
    pixel-only lava sighting there is a false positive. Unknown light refutes nothing; the F3
    targeted-fluid line (the crosshair on lava) is never refuted by it."""
    b = getattr(f3, "light_block", None) if f3 is not None else None
    return isinstance(b, int) and not isinstance(b, bool) and 0 <= b <= LAVA_LIGHT_REFUTE_MAX

