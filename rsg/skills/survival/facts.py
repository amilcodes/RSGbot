"""Game numbers the survival skills use, read from the run's fact base (never literals).

:class:`SurvivalFacts` resolves through :class:`~rsg.motor.facts.MotorFacts` (the run's
FactBase first, then the motor table for player geometry and speeds), so validation
overlays and conservative values apply: ``daycycle.sleep_window_start_tick`` resolves to its
conservative (later) tick for "can I sleep yet" until V08 is validated, and
``bed.daytime_click_sets_spawn`` resolves to the policy "require the respawn message".

Every accessor raises :class:`~rsg.core.errors.FactNotFound` (a ``KeyError``) when the fact
is missing; callers that can degrade (an unknown despawn time) catch it and fail closed.
"""

from __future__ import annotations

from typing import Any

from rsg.core.errors import FactNotFound, NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.units import seconds_to_ticks
from rsg.motor.facts import MotorFacts

DESPAWN_FACT = "items.despawn_ticks_loaded"
NETHER_FREEZE_FACT = "nether.frozen_while_player_in_overworld"
SLEEP_WINDOW_FACT = "daycycle.sleep_window_start_tick"
FIRST_SPAWN_FACT = "daycycle.first_outdoor_spawn_tick"
SLEEP_SECONDS_FACT = "bed.sleep_seconds"
REFUSAL_BOX_FACT = "bed.monster_refusal_box"
DAYTIME_CLICK_FACT = "bed.daytime_click_sets_spawn"
REGEN_MIN_HUNGER_FACT = "food.regen_min_hunger"
MAX_HUNGER_FACT = "player.max_hunger"
MAX_HEALTH_FACT = "player.max_health"
LAVA_DESTROYS_FACT = "lava.destroys_items"
VOID_DELETES_FACT = "void.deletes_player_and_items"
CORNER_HITS_FACT = "bug.mc2310_corner_hits"
GHAST_PROOF_FACT = "ghast.min_unbreakable_blast_resistance"
BLOCK_FACT_PREFIX = "block."
COMPONENT = "skills_survival.facts"


class SurvivalFacts:
    """Typed accessors over the facts the survival skills need."""

    def __init__(self, facts: FactBase | None, motor_facts: MotorFacts | None = None) -> None:
        self.facts = facts
        self.motor = motor_facts or MotorFacts(facts)

    # -- generic ---------------------------------------------------------------------------------
    def value(self, fact_id: str) -> Any:
        """The fact's value to use; a missing fact is an unconfigured fact base (``NotConfigured``)."""
        try:
            return self.motor.value(fact_id)
        except FactNotFound as exc:
            raise NotConfigured(
                COMPONENT,
                f"fact {fact_id} is not in the run's fact base: load the knowledge fact files (<paths.data_dir>/facts)",
                config_key="paths.data_dir",
            ) from exc

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id} is not numeric")
        return float(v)

    def has(self, fact_id: str) -> bool:
        return self.motor.has(fact_id)

    @property
    def used_ids(self) -> set[str]:
        return self.motor.used_ids

    # -- items and death ---------------------------------------------------------------------------
    @property
    def despawn_ticks(self) -> int:
        """Loaded ticks before a dropped item despawns (6,000 in 1.16.1)."""
        return int(self.num(DESPAWN_FACT))

    @property
    def nether_frozen_in_overworld(self) -> bool:
        """Nether item timers stop while the player is in the Overworld (missing fact: not frozen)."""
        return self.has(NETHER_FREEZE_FACT) and self.value(NETHER_FREEZE_FACT) is True

    @property
    def lava_destroys_items(self) -> bool:
        return not self.has(LAVA_DESTROYS_FACT) or self.value(LAVA_DESTROYS_FACT) is not False

    @property
    def void_deletes_items(self) -> bool:
        return not self.has(VOID_DELETES_FACT) or self.value(VOID_DELETES_FACT) is not False

    # -- day cycle and beds -------------------------------------------------------------------------
    @property
    def sleep_window_start(self) -> int:
        """Day-time tick from which sleeping is attempted (the conservative, later tick)."""
        return int(self.num(SLEEP_WINDOW_FACT))

    @property
    def first_outdoor_spawn(self) -> int:
        return int(self.num(FIRST_SPAWN_FACT))

    @property
    def sleep_ticks(self) -> int:
        return seconds_to_ticks(self.num(SLEEP_SECONDS_FACT))

    @property
    def refusal_box(self) -> tuple[float, float]:
        """(horizontal, vertical) half-extents of the monster box that refuses sleep."""
        v = self.value(REFUSAL_BOX_FACT)
        return float(v[0]), float(v[1])

    @property
    def respawn_needs_message(self) -> bool:
        """True unless a validated overlay says a daytime click sets the spawn without fail.

        Today the fact is untested and resolves to the policy ``require_respawn_message``; the
        skills read the message in every case, so this only changes the reported basis.
        """
        return self.value(DAYTIME_CLICK_FACT) is not True

    # -- food ---------------------------------------------------------------------------------------
    @property
    def regen_min_hunger(self) -> int:
        return int(self.num(REGEN_MIN_HUNGER_FACT))

    @property
    def max_hunger(self) -> int:
        return int(self.num(MAX_HUNGER_FACT))

    @property
    def max_health(self) -> float:
        return float(self.num(MAX_HEALTH_FACT))

    # -- movement -------------------------------------------------------------------------------------
    def speed_bps(self, gait: str = "walk") -> float:
        return self.motor.speed_bps(gait)

    @property
    def block_reach(self) -> float:
        return self.motor.block_reach

    # -- blocks ---------------------------------------------------------------------------------------
    def blast_resistance(self, block: str) -> float | None:
        """A block's blast resistance from its ``block.<name>`` fact (the knowledge importer's
        minecraft-data table); None when the fact base does not carry it."""
        fid = BLOCK_FACT_PREFIX + block.split(":", 1)[-1]
        if not self.has(fid):
            return None
        v = self.motor.value(fid)
        r = v.get("blast_resistance") if isinstance(v, dict) else getattr(v, "blast_resistance", None)
        return float(r) if isinstance(r, (int, float)) and not isinstance(r, bool) else None

    def ghast_proof(self, block: str, fallback: tuple[str, ...] = ()) -> bool:
        """Does ``block`` survive ghast fireballs (blast resistance at least the fact
        ``ghast.min_unbreakable_blast_resistance``)? Without the block's own fact the agent's
        ``fallback`` list decides; without the threshold fact nothing counts (fail closed)."""
        if not self.has(GHAST_PROOF_FACT):
            return False
        r = self.blast_resistance(block)
        if r is not None:
            return r >= self.num(GHAST_PROOF_FACT)
        return block in fallback

    @property
    def corner_hits(self) -> bool:
        """MC-2310 corner hits are assumed unless the fact is validated false."""
        return not self.has(CORNER_HITS_FACT) or self.value(CORNER_HITS_FACT) is not False
