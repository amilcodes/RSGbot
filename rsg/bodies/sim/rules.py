"""SimRules: every number the simulator uses, resolved from a FactBase.

Resolution order for a core fact id (``rules.value("creeper.fuse")``):

1. an explicit scenario/test override (``SimRules(facts, overrides={...})``);
2. ``FactBase.value(id)``: a validated overlay, else the conservative value of an
   untested/conflicting fact, else the cited value. When the conservative value is a
   *policy string* of a different type than the game value (for example
   ``boat.fall_immunity_exceptions`` -> ``"unsafe_at_any_untested_height"``) the world
   model cannot use it, so ``value()`` returns the cited ``value`` (for its *shape*) and
   records the id in :attr:`SimRules.policy_fallbacks`. Code that would grant the player a
   benefit from such a fact must ask :meth:`SimRules.harsh` first: for a safety-relevant
   fact that is neither validated nor overridden it is True (with the ``sim.conservatism``
   switch ``unvalidated_safety_policy: harsh``, the default), and the simulator then plays
   the harsh game behaviour (for example a boat never cancels fall damage) instead of the
   optimistic cited value. Such ids are listed in ``describe()["harsh_policies"]``.

Conservative formula budgeting (``sim.conservatism``): fall damage is
``max(fall.damage_formula, ceil(d - 3))`` (the game rounds up; see the core change request
in docs/modules/body_sim.md) unless ``fall_damage_ceil`` is switched off.

Simulator-only tables live in ``data/sim_facts.yaml`` under ``sim.*`` ids (same schema,
same lint). :func:`load_sim_facts` combines them with the core facts (and validation
overlays when given).

The rules object is immutable after construction; derived values are cached.
"""

import math
from functools import cached_property
from pathlib import Path
from typing import Any, Iterable, Mapping

from rsg.core.errors import FactNotFound
from rsg.core.knowledge import FactBase, FactStatus
from rsg.core.version import TICKS_PER_SECOND

from .formula import compile_formula

SIM_FACTS_PATH = Path(__file__).resolve().parent / "data" / "sim_facts.yaml"

__all__ = ["SIM_FACTS_PATH", "SimRules", "load_sim_facts"]


def load_sim_facts(
    extra_paths: Iterable[Path | str] = (), overlay_paths: Iterable[Path | str] = ()
) -> FactBase:
    """Core facts + the simulator tables (+ optional extra fact files and overlays)."""
    return FactBase.load_core([SIM_FACTS_PATH, *extra_paths], overlay_paths)


def _same_kind(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return True
    num = (int, float)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if isinstance(a, num) and isinstance(b, num):
        return True
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return True
    return type(a) is type(b)


class SimRules:
    """Resolved simulator constants. Construct once per world."""

    def __init__(self, facts: FactBase | None = None, overrides: Mapping[str, Any] | None = None) -> None:
        self.facts = facts if facts is not None else load_sim_facts()
        if "sim.player" not in self.facts:
            raise FactNotFound("SimRules needs the sim.* tables: build the FactBase with load_sim_facts()")
        self.overrides: dict[str, Any] = dict(overrides or {})
        self.policy_fallbacks: set[str] = set()
        self.conservative_used: set[str] = set()
        self.harsh_policies: set[str] = set()
        self.tps = TICKS_PER_SECOND

    # -- raw access -------------------------------------------------------------------------------------------------
    def value(self, fact_id: str) -> Any:
        """Game value for a fact id (override > FactBase.value with the policy-string rule)."""
        if fact_id in self.overrides:
            return self.overrides[fact_id]
        look = self.facts.value(fact_id)
        if look.used_conservative:
            raw = self.facts.get(fact_id).value
            if raw is not None and not _same_kind(look.value, raw):
                self.policy_fallbacks.add(fact_id)
                return raw
            self.conservative_used.add(fact_id)
        return look.value

    def harsh(self, fact_id: str) -> bool:
        """True when the simulator must play the harsh behaviour for ``fact_id``: a
        safety-relevant fact that is untested/conflicting (not validated) and not overridden,
        while ``sim.conservatism.unvalidated_safety_policy`` is ``harsh``."""
        if fact_id in self.overrides:
            return False
        if str(self.conservatism.get("unvalidated_safety_policy", "harsh")) != "harsh":
            return False
        f = self.facts.get(fact_id)
        if not f.safety_relevant or not self.facts.effective_status(fact_id).needs_conservative:
            return False
        self.harsh_policies.add(fact_id)
        return True

    def num(self, fact_id: str) -> float:
        v = self.value(fact_id)
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError(f"fact {fact_id} is not numeric: {v!r}")
        return float(v)

    def table(self, name: str) -> Any:
        """A ``sim.<name>`` table (dict or list)."""
        return self.value(f"sim.{name}")

    def status(self, fact_id: str) -> FactStatus:
        return self.facts.effective_status(fact_id)

    def ticks(self, seconds: float) -> int:
        return int(round(seconds * self.tps))

    # -- formulas ---------------------------------------------------------------------------------------------------
    FALL_EPSILON = 1e-6  # float slack: a drop of exactly 3.0 blocks accumulates 3.0000001

    def fall_damage(self, distance: float, multiplier: float = 1.0) -> float:
        """Fall damage for ``distance`` blocks (never negative): the fact formula times the
        landing block's ``multiplier``, budgeted up to the game's ``ceil((d - 3) x
        multiplier)`` while ``sim.conservatism.fall_damage_ceil`` (the default)."""
        if distance <= 0 or multiplier <= 0:
            return 0.0
        dmg = compile_formula(str(self.value("fall.damage_formula")))(d=distance) * multiplier
        if bool(self.conservatism.get("fall_damage_ceil", True)):
            dmg = max(dmg, float(math.ceil((distance - 3.0) * multiplier - self.FALL_EPSILON)))
        return max(0.0, dmg)

    def easy_scale(self, damage: float) -> float:
        """Easy-difficulty scaling of a Normal mob/explosion damage value (fact rule)."""
        if damage <= 0:
            return 0.0
        return compile_formula(str(self.value("difficulty.easy_mob_damage_rule")))(D=damage)

    def explosion_raw(self, power: float, distance: float, exposure: float) -> float:
        """Normal-difficulty explosion damage (fact formula); 0 beyond 2 x power."""
        if distance >= 2.0 * power:
            return 0.0
        return compile_formula(str(self.value("explosion.formula")))(P=power, d=distance, exposure=exposure)

    def perch_probability(self, crystals_alive: int) -> float:
        return compile_formula(str(self.value("dragon.perch_probability")))(c=float(crystals_alive))

    def armor_reduce(self, damage: float, armor: float, toughness: float = 0.0) -> float:
        if armor <= 0 or damage <= 0:
            return damage
        return compile_formula(self.combat["armor_formula"])(damage=damage, armor=armor, toughness=toughness)

    def cooldown_multiplier(self, ticks_since_swing: float, attack_speed: float) -> float:
        period = self.tps / attack_speed
        return compile_formula(self.combat["cooldown_formula"])(t=ticks_since_swing, T=period)

    def bow_power(self, charge_ticks: float) -> float:
        return compile_formula(self.projectiles["bow_power_formula"])(t=charge_ticks)

    def mob_reach(self, mob_width: float, target_width: float) -> float:
        return compile_formula(self.combat["melee_reach_formula"])(w=mob_width, tw=target_width)

    # -- cached tables ----------------------------------------------------------------------------------------------
    @cached_property
    def conservatism(self) -> dict[str, Any]:
        return dict(self.table("conservatism"))

    @cached_property
    def mining(self) -> dict[str, Any]:
        return dict(self.table("mining"))

    @cached_property
    def perception(self) -> dict[str, Any]:
        return dict(self.table("perception"))

    @cached_property
    def player(self) -> dict[str, Any]:
        return dict(self.table("player"))

    @cached_property
    def hunger(self) -> dict[str, Any]:
        return dict(self.table("hunger"))

    @cached_property
    def combat(self) -> dict[str, Any]:
        return dict(self.table("combat"))

    @cached_property
    def projectiles(self) -> dict[str, Any]:
        return dict(self.table("projectiles"))

    @cached_property
    def mobs(self) -> dict[str, dict[str, Any]]:
        return {k: dict(v) for k, v in self.table("mobs").items()}

    @cached_property
    def mob_motion(self) -> dict[str, Any]:
        return dict(self.table("mob_motion"))

    @cached_property
    def foods(self) -> dict[str, tuple[int, float]]:
        return {k: (int(v[0]), float(v[1])) for k, v in self.table("foods").items()}

    @cached_property
    def effects(self) -> dict[str, Any]:
        return dict(self.table("effects"))

    @cached_property
    def dragon(self) -> dict[str, Any]:
        return dict(self.table("dragon"))

    @cached_property
    def daycycle(self) -> dict[str, Any]:
        return dict(self.table("daycycle"))

    @cached_property
    def spawning(self) -> dict[str, Any]:
        return dict(self.table("spawning"))

    @cached_property
    def explosion(self) -> dict[str, Any]:
        return dict(self.table("explosion"))

    @cached_property
    def fluids(self) -> dict[str, Any]:
        return dict(self.table("fluids"))

    @cached_property
    def sound(self) -> dict[str, Any]:
        return dict(self.table("sound"))

    @cached_property
    def eye(self) -> dict[str, Any]:
        return dict(self.table("eye"))

    # -- resolved core facts (named for readability; each reads the fact) ------------------------------------------
    @cached_property
    def creeper_fuse_ticks(self) -> int:
        return self.ticks(float(self.value("creeper.fuse")["fuse_s"]))

    @cached_property
    def creeper_trigger_blocks(self) -> float:
        return float(self.value("creeper.fuse")["trigger_blocks"])

    @cached_property
    def creeper_cancel_blocks(self) -> float:
        return float(self.value("creeper.fuse")["cancel_blocks"])

    @cached_property
    def explosion_powers(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.value("explosion.power").items()}

    @cached_property
    def lava_contact(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.value("lava.contact").items()}

    @cached_property
    def item_despawn_ticks(self) -> int:
        return int(self.num("items.despawn_ticks_loaded"))

    @cached_property
    def easy_unreduced(self) -> frozenset[str]:
        return frozenset(str(x) for x in self.value("difficulty.easy_does_not_reduce"))

    @cached_property
    def shield_raise_ticks(self) -> int:
        if "shield.raise_delay_s" in self.facts:
            return self.ticks(self.num("shield.raise_delay_s"))
        return int(self.player["shield_raise_ticks"])

    @cached_property
    def sleep_window_start(self) -> int:
        return int(self.num("daycycle.sleep_window_start_tick"))

    @cached_property
    def first_outdoor_spawn_tick(self) -> int:
        return int(self.num("daycycle.first_outdoor_spawn_tick"))

    @cached_property
    def refusal_box(self) -> tuple[float, float]:
        h, v = self.value("bed.monster_refusal_box")
        return float(h), float(v)

    @cached_property
    def sleep_ticks(self) -> int:
        return self.ticks(self.num("bed.sleep_seconds"))

    @cached_property
    def smelt_ticks(self) -> int:
        return self.ticks(self.num("smelting.seconds_per_item"))

    @cached_property
    def barter_entries(self) -> list[tuple[str, int, int, int]]:
        """``(entry, weight, min, max)`` from the 1.16.1 table, in table order."""
        table = self.value("barter.table_1_16_1")
        return [(k, int(v[0]), int(v[1]), int(v[2])) for k, v in table.items()]

    @cached_property
    def barter_examine_ticks(self) -> int:
        return self.ticks(self.num("barter.examine_seconds"))

    @cached_property
    def blaze_cycle(self) -> dict[str, int]:
        c = self.value("blaze.attack_cycle")
        return {
            "charge": self.ticks(float(c["charge_s"])),
            "fireballs": int(c["fireballs"]),
            "spacing": self.ticks(float(c["spacing_s"])),
            "rest": self.ticks(float(c["rest_s"])),
        }

    @cached_property
    def spawner_cycle(self) -> dict[str, int]:
        c = self.value("spawner.cycle")
        return {
            "min": self.ticks(float(c["min_s"])),
            "max": self.ticks(float(c["max_s"])),
            "max_spawns": int(c["max_spawns"]),
            "nearby_cap": int(c["nearby_cap"]),
        }

    @cached_property
    def enderman_provoke(self) -> tuple[int, float]:
        v = self.value("enderman.provoke_look")
        return self.ticks(float(v["seconds"])), float(v["range_blocks"])

    @cached_property
    def end_platform(self) -> tuple[tuple[float, float, float], str]:
        v = self.value("end.platform")
        c = v["center"]
        return (float(c[0]), float(c[1]), float(c[2])), str(v["facing"])

    @cached_property
    def end_pillars(self) -> dict[str, Any]:
        return dict(self.value("end.pillars"))

    @cached_property
    def dragon_crystal_heal(self) -> tuple[float, float]:
        v = self.value("dragon.crystal_heal")
        return float(v["hp_per_half_second"]), float(v["range_blocks"])

    @cached_property
    def dragon_contact_easy(self) -> dict[str, float]:
        return {k: float(v) for k, v in self.value("dragon.contact_damage_easy").items()}

    @cached_property
    def eye_target_offset(self) -> tuple[int, int]:
        v = self.value("eye.target_chunk_offset")
        return int(v[0]), int(v[1])

    @cached_property
    def bastion_gold(self) -> dict[str, Any]:
        return dict(self.value("bastion.gold_blocks"))

    @cached_property
    def stronghold_band(self) -> tuple[float, float]:
        lo, hi = self.value("stronghold.first_ring_radius")
        return float(lo), float(hi)

    @cached_property
    def stronghold_offsets(self) -> dict[str, tuple[int, int]]:
        v = self.value("stronghold.staircase_chunk_offset")
        return {k: (int(p[0]), int(p[1])) for k, p in v.items()}

    @cached_property
    def boat_fall_exceptions(self) -> tuple[int, ...] | None:
        """Fall heights at which a boat does NOT cancel fall damage; ``None`` = the boat never
        cancels fall damage (the harsh reading of the untested policy string)."""
        if self.harsh("boat.fall_immunity_exceptions"):
            return None
        v = self.value("boat.fall_immunity_exceptions")
        return tuple(int(x) for x in v) if isinstance(v, (list, tuple)) else None

    def boat_cancels_fall(self, distance: float) -> bool:
        ex = self.boat_fall_exceptions
        return ex is not None and math.floor(distance) not in ex

    def dragon_bed_damage_perched(self) -> float | None:
        """Bed-explosion damage to a perched dragon to apply instead of the explosion formula,
        or None for the formula: the conservative 0 while the fact is untested (``harsh``),
        the measured value once validated or overridden."""
        fid = "dragon.bed_damage_perched"
        if fid in self.overrides:
            v = self.overrides[fid]
            return None if v is None else float(v)
        look = self.facts.value(fid)
        if look.status.value == "validated":
            return None if look.value is None else float(look.value)
        if self.harsh(fid):
            self.conservative_used.add(fid)
            return float(look.value) if look.value is not None else 0.0
        return None

    def describe(self) -> dict[str, Any]:
        """What the rules resolved specially (for scenario reports)."""
        return {
            "overrides": sorted(self.overrides),
            "conservative_used": sorted(self.conservative_used),
            "policy_fallbacks": sorted(self.policy_fallbacks),
            "harsh_policies": sorted(self.harsh_policies),
        }
