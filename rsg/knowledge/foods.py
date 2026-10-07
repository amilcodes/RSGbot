"""Food values and the food-point budget of the overworld exit gate.

Food points of an item are hunger + saturation (the research team's budget unit; the
overworld exit gate in ``phases.yaml`` asks for ``food_points_min: 245``, which is also the
core fact ``food.hour_budget_points``). Values come only from fact files
(``food.item.<name>``, written by the minecraft-data importer or the research-cited seed);
nothing here is a literal.

Safety classification fails closed (``data/facts/food_safety.yaml``):

* **safe** - listed in ``food.safe_items`` and without a ``food.effect.<name>`` fact: counted
  toward the budget and offered for routine eating;
* **reserved** - listed in ``food.reserved_items`` (golden apples): emergency heals, never
  counted and only chosen with ``allow_reserved`` (the ``reflex.retreat_and_eat`` path);
* **risky** - anything else: a food with a harmful ``food.effect`` (rotten flesh, spider eye,
  pufferfish ...) or a food the importer added that no reviewer classified. Excluded from
  the budget; eaten only with ``allow_risky`` and only when nothing safe is held, and never
  when its effect is marked ``never_eat`` (chorus fruit).

The HUD maxima come from ``player.max_hunger`` / ``player.max_health``. Unknown stays
explicit: an inventory that has not been read yields ``None``, never 0.
"""

from __future__ import annotations

import functools
from typing import Iterable, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.ledger import InventorySnapshot

from .schema import FoodEffectValue, FoodValue, ns

FOOD_PREFIX = "food.item."
FOOD_EFFECT_PREFIX = "food.effect."
SAFE_ITEMS_FACT = "food.safe_items"
RESERVED_ITEMS_FACT = "food.reserved_items"
HOUR_BUDGET_FACT = "food.hour_budget_points"
REGEN_MIN_HUNGER_FACT = "food.regen_min_hunger"
MAX_HUNGER_FACT = "player.max_hunger"
MAX_HEALTH_FACT = "player.max_health"
COMPONENT = "knowledge.foods"

FoodClass = Literal["safe", "reserved", "risky"]

InventoryLike = InventorySnapshot | Mapping[str, int] | Mapping[tuple[str, str | None], int]


def inventory_counts(inventory: InventoryLike | None) -> dict[str, int] | None:
    """Plain ``{item: count}`` (variant-less items only), or ``None`` when the inventory is unknown."""
    if inventory is None:
        return None
    if isinstance(inventory, InventorySnapshot):
        if not inventory.known:
            return None
        raw: Mapping[object, int] = inventory.counts()
    else:
        raw = inventory
    out: dict[str, int] = {}
    for key, n in raw.items():
        if isinstance(key, tuple):
            item, variant = key
            if variant is not None:
                continue
        else:
            item = str(key)
        if n > 0:
            out[ns(item)] = out.get(ns(item), 0) + int(n)
    return out


class FoodPoints(BaseModel):
    """Breakdown of the food budget held (hunger + saturation per unit times count)."""

    model_config = ConfigDict(frozen=True)

    total: float
    by_item: dict[str, float]
    excluded_risky: dict[str, int]  # harmful effect or unclassified (fail closed)
    fact_ids_used: tuple[str, ...]
    excluded_reserved: dict[str, int] = Field(default_factory=dict)  # golden apples: emergency heals


def _num_fact(facts: FactBase, fact_id: str) -> float:
    if fact_id not in facts:
        raise NotConfigured(COMPONENT, f"fact {fact_id} is missing; keep data/facts/player.yaml", config_key="paths.data_dir")
    return facts.num(fact_id)


def _item_list(facts: FactBase, fact_id: str) -> tuple[str, ...]:
    if fact_id not in facts:
        return ()
    return tuple(ns(str(x)) for x in facts.value(fact_id).value)  # type: ignore[union-attr]


class FoodTable:
    """Read-only view of the food facts in a :class:`FactBase` (see the module docstring for classes)."""

    def __init__(
        self,
        foods: Mapping[str, FoodValue],
        effects: Mapping[str, FoodEffectValue],
        fact_ids: Mapping[str, str],
        *,
        max_hunger: int,
        safe_items: Iterable[str] = (),
        reserved_items: Iterable[str] = (),
        classification_fact_ids: Iterable[str] = (),
    ) -> None:
        if not foods:
            raise NotConfigured(
                COMPONENT,
                "no food.item.* facts loaded; keep data/facts/foods.yaml or run "
                "`python -m rsg.knowledge.importers minecraft_data` with paths.mc_data_dir set",
                config_key="paths.mc_data_dir",
            )
        self._foods = dict(foods)
        self._effects = dict(effects)
        self._fact_ids = dict(fact_ids)
        self.max_hunger = int(max_hunger)
        self._safe = frozenset(ns(i) for i in safe_items)
        self._reserved = frozenset(ns(i) for i in reserved_items)
        self._class_fact_ids = tuple(classification_fact_ids)

    @classmethod
    def from_facts(cls, facts: FactBase) -> "FoodTable":
        foods: dict[str, FoodValue] = {}
        effects: dict[str, FoodEffectValue] = {}
        ids: dict[str, str] = {}
        for f in facts.by_prefix(FOOD_PREFIX):
            item = ns(f.id[len(FOOD_PREFIX) :])
            foods[item] = FoodValue.model_validate(facts.value(f.id).value)
            ids[item] = f.id
        for f in facts.by_prefix(FOOD_EFFECT_PREFIX):
            effects[ns(f.id[len(FOOD_EFFECT_PREFIX) :])] = FoodEffectValue.model_validate(facts.value(f.id).value)
        return cls(
            foods,
            effects,
            ids,
            max_hunger=int(_num_fact(facts, MAX_HUNGER_FACT)),
            safe_items=_item_list(facts, SAFE_ITEMS_FACT),
            reserved_items=_item_list(facts, RESERVED_ITEMS_FACT),
            classification_fact_ids=tuple(i for i in (SAFE_ITEMS_FACT, RESERVED_ITEMS_FACT) if i in facts),
        )

    @classmethod
    @functools.cache
    def default(cls) -> "FoodTable":
        """Table over the configured fact base (``Settings.load()``, overlays included), cached."""
        from .facts import load_fact_base

        return cls.from_facts(load_fact_base())

    # -- lookups ---------------------------------------------------------------------------------------
    def items(self) -> list[str]:
        return sorted(self._foods)

    def __contains__(self, item: str) -> bool:
        return ns(item) in self._foods

    def value(self, item: str) -> FoodValue | None:
        return self._foods.get(ns(item))

    def points(self, item: str) -> float | None:
        v = self.value(item)
        return None if v is None else v.food_points

    def effect(self, item: str) -> FoodEffectValue | None:
        return self._effects.get(ns(item))

    def classify(self, item: str) -> FoodClass:
        """``safe`` / ``reserved`` / ``risky`` (unclassified foods are risky: fail closed)."""
        i = ns(item)
        if i in self._reserved:
            return "reserved"
        if i in self._safe and i not in self._effects:
            return "safe"
        return "risky"

    def is_risky(self, item: str) -> bool:
        """True for a harmful effect or a food no reviewer classified as safe (reserved is not risky)."""
        return self.classify(item) == "risky"

    def is_reserved(self, item: str) -> bool:
        return self.classify(item) == "reserved"

    def never_eat(self, item: str) -> bool:
        e = self.effect(item)
        return e is not None and e.never_eat

    def fact_id(self, item: str) -> str | None:
        return self._fact_ids.get(ns(item))

    # -- budgets ---------------------------------------------------------------------------------------
    def detail(self, inventory: InventoryLike | None, *, include_risky: bool = False) -> FoodPoints | None:
        """Food points held. Risky foods count only with ``include_risky``; reserved foods never count."""
        counts = inventory_counts(inventory)
        if counts is None:
            return None
        by_item: dict[str, float] = {}
        excluded: dict[str, int] = {}
        reserved: dict[str, int] = {}
        used: set[str] = set()
        for item, n in sorted(counts.items()):
            v = self._foods.get(item)
            if v is None:
                continue
            cls_ = self.classify(item)
            if cls_ == "reserved":
                reserved[item] = n
                continue
            if cls_ == "risky" and (not include_risky or self.never_eat(item)):
                excluded[item] = n
                continue
            by_item[item] = round(v.food_points * n, 4)
            used.add(self._fact_ids[item])
        if by_item or excluded or reserved:
            used.update(self._class_fact_ids)
        return FoodPoints(
            total=round(sum(by_item.values()), 4),
            by_item=by_item,
            excluded_risky=excluded,
            excluded_reserved=reserved,
            fact_ids_used=tuple(sorted(used)),
        )

    def choose_to_eat(
        self,
        available: Iterable[str] | Mapping[str, int],
        hunger: int,
        *,
        before_fight: bool = False,
        allow_risky: bool = False,
        allow_reserved: bool = False,
    ) -> str | None:
        """Which held food to eat next (``survival.eat``).

        ``allow_reserved`` is the emergency-heal path (``reflex.retreat_and_eat``): a held
        reserved food (golden apple: absorption + regeneration, edible at full hunger) is
        chosen first. Otherwise only safe foods: before a fight the highest saturation, else
        the highest saturation among foods that fit in the empty part of the hunger bar
        (``player.max_hunger``), else the smallest overshoot. Risky foods only with
        ``allow_risky`` and only when no safe food is held; ``never_eat`` foods never.
        """
        held = [ns(i) for i, n in (available.items() if isinstance(available, Mapping) else ((i, 1) for i in available)) if n > 0]
        foods = [i for i in held if i in self._foods]
        if allow_reserved:
            reserved = [i for i in foods if self.classify(i) == "reserved"]
            if reserved:
                return max(reserved, key=lambda i: (self._foods[i].saturation, self._foods[i].hunger, i))
        safe = [i for i in foods if self.classify(i) == "safe"]
        risky = [i for i in foods if self.classify(i) == "risky" and not self.never_eat(i)]
        pool = safe or (risky if allow_risky else [])
        if not pool:
            return None
        if before_fight:
            return max(pool, key=lambda i: (self._foods[i].saturation, self._foods[i].hunger, i))
        room = max(0, self.max_hunger - int(hunger))
        fitting = [i for i in pool if self._foods[i].hunger <= room]
        if fitting:
            return max(fitting, key=lambda i: (self._foods[i].saturation, self._foods[i].hunger, i))
        return min(pool, key=lambda i: (self._foods[i].hunger - room, -self._foods[i].saturation, i))


def held_counts(hotbar: Iterable[object] | None, inventory: InventorySnapshot | None) -> tuple[dict[str, int], bool]:
    """Items held, from the HUD hotbar slots (``SlotReading``) and a known inventory ledger, and
    whether the result is complete (the ledger is known; the hotbar alone says nothing about the
    main inventory). The same union the motor ``eat`` primitive chooses from."""
    out: dict[str, int] = {}
    slots = list(hotbar or ())
    for sl in slots:
        stack = getattr(sl, "stack", None)
        if stack is not None:
            out[stack.item] = out.get(stack.item, 0) + int(stack.count)
    known = bool(inventory is not None and inventory.known)
    if known:
        assert inventory is not None
        for (item, variant), n in inventory.counts().items():
            if variant is None and n > 0:
                out[item] = max(out.get(item, 0), n)
    return out, known


def food_held(hotbar: Iterable[object] | None, inventory: InventorySnapshot | None, table: FoodTable, hunger: int, *, allow_reserved: bool = False) -> bool | None:
    """Whether ``survival.eat`` has anything to eat: True when the hotbar or the inventory ledger shows
    a food :meth:`FoodTable.choose_to_eat` would pick; False only when the inventory ledger is known and
    shows none (the hotbar alone cannot rule out food in the main inventory); None otherwise."""
    held, complete = held_counts(hotbar, inventory)
    if table.choose_to_eat(held, hunger, allow_reserved=allow_reserved) is not None:
        return True
    return False if complete else None


def food_points(inventory: InventoryLike | None, table: FoodTable | None = None, *, include_risky: bool = False) -> float | None:
    """Food points held (hunger + saturation summed over every food stack); ``None`` if unknown.

    Risky foods (a ``food.effect.*`` or not in ``food.safe_items``) are excluded unless
    ``include_risky``, and reserved foods (golden apples) always: the exit gate must not be
    passed on rotten flesh, spider eyes or emergency heals.
    """
    d = (table or FoodTable.default()).detail(inventory, include_risky=include_risky)
    return None if d is None else d.total


def food_budget_gap(inventory: InventoryLike | None, facts: FactBase, table: FoodTable | None = None, *, minimum: float | None = None) -> float | None:
    """Points still missing for the budget (``minimum`` or the ``food.hour_budget_points`` fact); 0 when met."""
    held = food_points(inventory, table or FoodTable.from_facts(facts))
    if held is None:
        return None
    need = float(minimum) if minimum is not None else facts.num(HOUR_BUDGET_FACT)
    return max(0.0, round(need - held, 4))


def should_eat(hunger: int | None, health: float | None, facts: FactBase) -> bool | None:
    """INV-E: eat when hunger is below the regeneration threshold and health is not full.

    ``None`` when either reading is unknown (the caller decides how to treat unknown).
    """
    if hunger is None or health is None:
        return None
    return hunger < facts.num(REGEN_MIN_HUNGER_FACT) and health < _num_fact(facts, MAX_HEALTH_FACT)
