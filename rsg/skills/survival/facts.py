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

import math
from typing import Any

from rsg.core.errors import FactNotFound, NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.units import seconds_to_ticks
from rsg.core.version import TICKS_PER_SECOND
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

        Untested, the fact resolves to the policy ``require_respawn_message`` (True here); the V08
        overlay validates it (``true``), so with overlays loaded this is False. The skills read the
        message in every case, so this only changes the reported basis.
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

    # -- threats ---------------------------------------------------------------------------------------
    def num_or(self, fact_id: str, default: float) -> float:
        """A numeric fact, or ``default`` when the fact base does not carry it (planning knobs only)."""
        if not self.has(fact_id):
            return default
        v = self.motor.value(fact_id)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else default

    def flag(self, fact_id: str, default: bool) -> bool:
        """A boolean fact (its conservative value until validated), else ``default``."""
        if not self.has(fact_id):
            return default
        v = self.motor.value(fact_id)
        return v if isinstance(v, bool) else default

    def field(self, fact_id: str, key: str, default: float) -> float:
        """One numeric field of a dict-valued fact (``skeleton.ranged`` -> ``range_blocks``)."""
        if not self.has(fact_id):
            return default
        v = self.motor.value(fact_id)
        x = v.get(key) if isinstance(v, dict) else None
        if isinstance(x, (list, tuple)) and x:
            x = max(x)
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else default

    @property
    def subtitle_display_s(self) -> float:
        """Seconds a subtitle line stays on screen (fact ``subtitles.display_s``, conservative 3)."""
        return self.num_or("subtitles.display_s", 3.0)

    def is_night(self, day_time: int | None) -> bool | None:
        """Surface monsters may be about (first outdoor spawn to the end of the night facts)."""
        if day_time is None or not self.has(FIRST_SPAWN_FACT):
            return None
        t = int(day_time) % 24000
        return int(self.num(FIRST_SPAWN_FACT)) <= t < int(self.num_or("daycycle.surface_spawn_end_tick", 24000.0))

    @property
    def pillar_safe_height(self) -> int:
        """Blocks under the feet that melee mobs cannot reach (conflicting fact: conservative 3)."""
        return max(2, int(round(self.num_or("pillar.melee_safe_height_blocks", 3.0))))

    @property
    def piglin_anger_s(self) -> float:
        return self.num_or("piglin.anger_s", 30.0)

    @property
    def zombified_piglin_forgive_max_s(self) -> float:
        if not self.has("zombified_piglin.forgive_s"):
            return 55.0
        v = self.motor.value("zombified_piglin.forgive_s")
        return float(max(v)) if isinstance(v, (list, tuple)) and v else 55.0

    @property
    def axe_use_passes_to_offhand(self) -> bool:
        """Holding use with an axe raises the offhand shield (untested: conservative True, see the fact's notes)."""
        return self.flag("axe.use_passes_to_offhand", True)

    @property
    def no_attack_while_blocking(self) -> bool:
        """Attacking needs the shield lowered first (untested: conservative True)."""
        return self.flag("shield.no_attack_while_blocking", True)

    def axe_damage(self, axe: str | None) -> float:
        name = (axe or "minecraft:stone_axe").split(":", 1)[-1].replace("_axe", "")
        return self.num_or(f"axe.{name}.damage", self.num_or("axe.stone.damage", 9.0))

    def axe_cooldown_ticks(self, axe: str | None) -> int:
        """Full-charge cooldown of ``axe`` (the stone axe's, the longer wait, when unknown)."""
        name = (axe or "minecraft:stone_axe").split(":", 1)[-1].replace("_axe", "")
        s = self.num_or(f"axe.{name}.cooldown_s", self.num_or("axe.stone.cooldown_s", 1.25))
        return int(math.ceil(s * TICKS_PER_SECOND - 1e-9))

    def mob_health(self, mob_class: str) -> float | None:
        """Full health of a mob class from the facts (the large size of a cube); None when unknown."""
        if mob_class == "silverfish":
            return self.num_or("silverfish.health", math.nan) if self.has("silverfish.health") else None
        if mob_class in ("spider", "hoglin") and self.has(f"{mob_class}.stats"):
            return self.field(f"{mob_class}.stats", "health", math.nan)
        if mob_class == "magma_cube" and self.has("magma_cube.stats"):
            v = self.motor.value("magma_cube.stats")
            h = v.get("health", {}) if isinstance(v, dict) else {}
            return float(h["large"]) if isinstance(h, dict) and isinstance(h.get("large"), (int, float)) else None
        if self.has("mob.health"):
            v = self.motor.value("mob.health")
            if isinstance(v, dict):
                x = v.get(mob_class, v.get(f"{mob_class}_large"))
                if isinstance(x, (int, float)) and not isinstance(x, bool):
                    return float(x)
        return None

    @property
    def corner_hits(self) -> bool:
        """MC-2310 corner hits are assumed unless the fact is validated false."""
        return not self.has(CORNER_HITS_FACT) or self.value(CORNER_HITS_FACT) is not False
