"""Prerequisite and recipe graph for route items, walked by code (never recalled by a model).

The graph is built entirely from facts:

* ``recipe.<stem>`` - derived 1.16.1 recipes (imported from the data pack),
* ``tag.items.<name>`` - item tags (``tag:beds`` / ``tag:boats`` in exit gates),
* ``acquire.<item>[.<variant>]`` - gather rules with tool prerequisites,
* ``fuel.*`` and the chance/yield facts the gather rules reference.

:meth:`GoalGraph.plan` turns targets and the current inventory into a :class:`Plan`: the raw
materials to gather (with expected source counts and the tools that must be held), the
craft and smelt steps in dependency order, the fuel, and the recipe-book entries to click.
:func:`missing_for_exit_gate` resolves a phase exit gate against an inventory snapshot.

The evidence for this carrier (safe-completion report, "Put knowledge in gates and tables"):
a goal graph walked by code reached 66.1% at diamond where an entity graph from the same
sources reached 0%, and a code-maintained dependency graph stays accurate where model
self-correction decays. Recipe choice is deterministic (inventory first, then the route
preferences below), so the same inputs always give the same plan.
"""

from __future__ import annotations

import functools
import math
from collections import Counter
from typing import Any, Iterable, Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import ExitGateItem, FactBase, PhaseSpec
from rsg.core.ledger import InventorySnapshot

from .foods import FoodTable, InventoryLike
from .schema import (
    GATE_TAG_PREFIX,
    TAG_PREFIX,
    AcquisitionValue,
    RecipeUnlock,
    RecipeValue,
    bare,
    gate_tag_to_item_tag,
    ns,
)

RECIPE_PREFIX = "recipe."
TAG_FACT_PREFIX = "tag.items."
ACQUIRE_PREFIX = "acquire."
COAL_FUEL_FACT = "fuel.coal_items_smelted"
WOOD_FUEL_FACT = "fuel.wood_items_smelted"
COALS_TAG = "#minecraft:coals"
LOG_BORROW_TAG = "minecraft:logs_that_burn"  # gather_rule: the only tag whose members borrow a sibling's chop rule
WOOD_FUEL_TAGS: tuple[str, ...] = ("#minecraft:planks", "#minecraft:logs_that_burn")
"""Held wooden fuel, in burn order: planks first (a log crafts into four planks of equal burn time)."""
RECIPE_BOOK_WIDGET_PREFIX = "recipe_book.recipe."  # widget ids published by rsg.perception.gui
COMPONENT = "knowledge.goal_graph"

DEFAULT_RECIPE_PREFERENCES: Mapping[str, tuple[str, ...]] = {
    # route policy (names, not numbers): which recipe to plan when the inventory decides nothing
    "minecraft:iron_ingot": ("iron_ingot",),  # smelt ore; nuggets / block only when already held
    "minecraft:gold_ingot": ("gold_ingot_from_nuggets", "gold_ingot_from_gold_block", "gold_ingot"),
    "minecraft:stick": ("stick",),
    "minecraft:charcoal": ("charcoal",),
}
"""Recipe stems to prefer per result when no recipe is satisfiable from the inventory."""

PREFER_GATHER: frozenset[str] = frozenset(
    {
        "minecraft:white_wool",  # sheep / shepherd chests, not 4 string each
        "minecraft:coal",  # coal ore, not a coal block
        "minecraft:gold_nugget",  # nether gold ore, not ingots
        "minecraft:iron_nugget",
    }
)
"""Items planned from their primary gather rule even though a recipe exists (unless the recipe is satisfiable now).

Cooked meats are deliberately absent: their only gather rules are the opportunistic
``acquire.cooked_*.burning_*`` variants (a mob that dies while burning), so the default
food plan is kill (raw meat) + smelt. Variant rules (``acquire.<item>.<variant>``) are
only used when an item has no recipe at all.
"""

DEFAULT_TAG_MEMBERS: Mapping[str, tuple[str, ...]] = {
    "minecraft:planks": ("minecraft:oak_planks",),
    "minecraft:logs": ("minecraft:oak_log",),
    "minecraft:logs_that_burn": ("minecraft:oak_log",),
    "minecraft:oak_logs": ("minecraft:oak_log",),
    "minecraft:stone_tool_materials": ("minecraft:cobblestone",),
    "minecraft:stone_crafting_materials": ("minecraft:cobblestone",),
    "minecraft:furnace_materials": ("minecraft:cobblestone",),
    "minecraft:coals": ("minecraft:coal",),
    "minecraft:wool": ("minecraft:white_wool",),
    "minecraft:beds": ("minecraft:white_bed",),
    "minecraft:boats": ("minecraft:oak_boat",),
    "minecraft:gold_ores": ("minecraft:gold_ore",),
}
"""Member to make when a tag ingredient must be produced and no member is held (cheapest/commonest)."""

GATHER_METHODS_WITH_SOURCE_COUNT = frozenset({"mine", "chop", "kill", "harvest", "fill"})

StepKind = Literal["gather", "craft", "smelt"]


class PlanStep(BaseModel):
    """One step of a plan. Craft/smelt steps carry the recipe fact id and the recipe-book widget."""

    model_config = ConfigDict(frozen=True)

    kind: StepKind
    item: str
    count: int = Field(ge=1)  # units produced for the plan
    runs: int = Field(ge=1)  # recipe executions (craft/smelt) or units gathered
    recipe_id: str | None = None
    station: Literal["inventory", "crafting_table", "furnace"] | None = None
    inputs: dict[str, int] = Field(default_factory=dict)  # consumed, including fuel
    tools: tuple[str, ...] = ()  # held, not consumed (pickaxe, crafting table, furnace)
    method: str | None = None  # gather method
    source: str | None = None  # gather source block / mob / table
    sources_expected: int | None = None  # blocks / kills expected for ``count`` units (gather)
    fact_ids: tuple[str, ...] = ()
    recipe_book_entry: str | None = None  # widget id ``recipe_book.recipe.<item>``
    unlock: RecipeUnlock | None = None  # when the entry appears in the recipe book

    def describe(self) -> str:
        if self.kind == "gather":
            how = f"{self.method} {bare(self.source or '')}".strip()
            exp = f", ~{self.sources_expected} sources" if self.sources_expected is not None else ""
            tool = f" with {'/'.join(bare(t) for t in self.tools)}" if self.tools else ""
            return f"gather {self.count} {bare(self.item)} ({how}{tool}{exp})"
        ins = ", ".join(f"{n} {bare(i)}" for i, n in sorted(self.inputs.items()))
        where = {"inventory": "2x2 grid", "crafting_table": "crafting table", "furnace": "furnace"}.get(self.station or "", "")
        return f"{self.kind} {self.count} {bare(self.item)} x{self.runs} from {ins} [{where}]"


class Plan(BaseModel):
    """Everything needed to turn ``have`` into ``targets``."""

    model_config = ConfigDict(frozen=True)

    targets: dict[str, int]
    have: dict[str, int]
    steps: tuple[PlanStep, ...]
    raw_materials: dict[str, int]  # gathered units per item
    consumed: dict[str, int]  # total units used as ingredients, fuel or bucket fills (incl. from inventory)
    leftovers: dict[str, int]  # surplus produced by whole-batch recipes
    tools_built: tuple[str, ...]  # tools / stations produced only to enable gathering or crafting
    recipe_book_entries: tuple[str, ...]  # widget ids in click order
    smelt_items: int
    unresolved: tuple[str, ...]  # items with neither recipe nor gather rule
    fact_ids_used: tuple[str, ...]

    @property
    def complete(self) -> bool:
        """True when every leaf has a gather rule (nothing unresolved)."""
        return not self.unresolved

    def total_consumed(self, item: str) -> int:
        return self.consumed.get(ns(item), 0)

    def steps_of(self, kind: StepKind) -> list[PlanStep]:
        return [s for s in self.steps if s.kind == kind]

    def summary(self, max_steps: int = 40) -> str:
        """Compact text for the strategist (a few hundred tokens)."""
        lines = ["targets: " + ", ".join(f"{n} {bare(i)}" for i, n in sorted(self.targets.items()))]
        if self.raw_materials:
            lines.append("gather: " + ", ".join(f"{n} {bare(i)}" for i, n in sorted(self.raw_materials.items())))
        for i, s in enumerate(self.steps[:max_steps]):
            lines.append(f"{i + 1}. {s.describe()}")
        if len(self.steps) > max_steps:
            lines.append(f"... {len(self.steps) - max_steps} more steps")
        if self.unresolved:
            lines.append("unresolved (no recipe or gather rule): " + ", ".join(bare(u) for u in self.unresolved))
        return "\n".join(lines)


class _StepAcc:
    """Mutable accumulator for one merged step during planning."""

    __slots__ = ("kind", "item", "count", "runs", "recipe_id", "station", "inputs", "tools", "method", "source", "fact_ids", "unlock", "sources_expected")

    def __init__(self, kind: StepKind, item: str) -> None:
        self.kind = kind
        self.item = item
        self.count = 0
        self.runs = 0
        self.recipe_id: str | None = None
        self.station: str | None = None
        self.inputs: Counter[str] = Counter()
        self.tools: list[str] = []
        self.method: str | None = None
        self.source: str | None = None
        self.fact_ids: set[str] = set()
        self.unlock: RecipeUnlock | None = None
        self.sources_expected: int | None = None


class GoalGraph:
    """Recipes, tags and gather rules from a :class:`FactBase`; plans by deterministic search."""

    def __init__(
        self,
        facts: FactBase,
        *,
        preferences: Mapping[str, Sequence[str]] = DEFAULT_RECIPE_PREFERENCES,
        prefer_gather: Iterable[str] = PREFER_GATHER,
        tag_defaults: Mapping[str, Sequence[str]] = DEFAULT_TAG_MEMBERS,
    ) -> None:
        self.facts = facts
        self.recipes: dict[str, RecipeValue] = {}
        for f in facts.by_prefix(RECIPE_PREFIX):
            self.recipes[f.id[len(RECIPE_PREFIX) :]] = RecipeValue.model_validate(facts.value(f.id).value)
        if not self.recipes:
            raise NotConfigured(
                COMPONENT,
                "no recipe.* facts loaded; keep data/facts/recipes.yaml or run "
                "`python -m rsg.knowledge.importers jar` (paths.client_jar_path) or `... mcmeta` (paths.mcmeta_dir)",
                config_key="paths.client_jar_path",
            )
        self.by_result: dict[str, list[str]] = {}
        for stem, r in sorted(self.recipes.items()):
            self.by_result.setdefault(r.result, []).append(stem)
        self.tags: dict[str, tuple[str, ...]] = {}
        for f in facts.by_prefix(TAG_FACT_PREFIX):
            self.tags[ns(f.id[len(TAG_FACT_PREFIX) :])] = tuple(ns(x) for x in facts.value(f.id).value)  # type: ignore[union-attr]
        self.acquisition: dict[str, list[tuple[str, AcquisitionValue]]] = {}
        self.primary_rule: dict[str, str] = {}  # item -> ``acquire.<item>`` (no variant suffix)
        for f in facts.by_prefix(ACQUIRE_PREFIX):
            rest = f.id[len(ACQUIRE_PREFIX) :]
            item = ns(rest.split(".", 1)[0])
            rule = AcquisitionValue.model_validate(facts.value(f.id).value)
            rules = self.acquisition.setdefault(item, [])
            if "." in rest:
                rules.append((f.id, rule))
            else:
                rules.insert(0, (f.id, rule))  # the primary rule first
                self.primary_rule[item] = f.id
        self.preferences = {ns(k): tuple(v) for k, v in preferences.items()}
        self.prefer_gather = frozenset(ns(i) for i in prefer_gather)
        self.tag_defaults = {ns(k): tuple(ns(x) for x in v) for k, v in tag_defaults.items()}

    @classmethod
    @functools.cache
    def default(cls) -> "GoalGraph":
        """Graph over the configured fact base (``Settings.load()``: rsg.yaml, RSG_CONFIG, RSG__ env), cached.

        Includes the validation overlays of ``paths.validation_results_dir``, so it agrees with
        the supervisor's FactBase. Pass an explicit graph when the settings differ.
        """
        from .facts import load_fact_base

        return cls(load_fact_base())

    # -- lookups -------------------------------------------------------------------------------------------
    def tag_members(self, tag: str) -> tuple[str, ...]:
        """Members of ``minecraft:beds`` / ``#minecraft:beds`` / ``tag:beds``; empty when unknown."""
        if tag.startswith(GATE_TAG_PREFIX):
            key = gate_tag_to_item_tag(tag) or ""
        else:
            key = ns(tag[1:] if tag.startswith(TAG_PREFIX) else tag)
        return self.tags.get(key, ())

    def expand(self, alternative: str) -> tuple[str, ...]:
        """An ingredient alternative or gate item as concrete item ids."""
        if alternative.startswith(TAG_PREFIX) or alternative.startswith(GATE_TAG_PREFIX):
            return self.tag_members(alternative)
        return (ns(alternative),)

    def recipes_for(self, item: str) -> list[tuple[str, RecipeValue]]:
        return [(s, self.recipes[s]) for s in self.by_result.get(ns(item), [])]

    def acquisition_for(self, item: str) -> list[tuple[str, AcquisitionValue]]:
        """Gather rules for ``item``: the primary rule (if any) first, then variant rules."""
        return list(self.acquisition.get(ns(item), []))

    def primary_acquisition(self, item: str) -> tuple[str, AcquisitionValue] | None:
        """The ``acquire.<item>`` rule without a variant suffix, or ``None``."""
        fid = self.primary_rule.get(ns(item))
        if fid is None:
            return None
        return next((r for r in self.acquisition[ns(item)] if r[0] == fid), None)

    def gather_rule(self, item: str) -> tuple[str, AcquisitionValue] | None:
        """The rule a gather skill uses for ``item``: its primary rule; else, for an Overworld log or wood
        block (the ``logs_that_burn`` tag), a sibling's self-sourced chop rule with the source swapped, so
        ``acquire.oak_log`` covers birch, spruce, jungle, acacia and dark oak logs (live 2026-10-07: 'no
        gather rule for minecraft:birch_log'). Nothing else borrows a rule: a tag such as ``piglin_loved``
        would hand golden boots or ingots gold_block's "mine with an iron pickaxe" rule, and Nether stems
        would get an Overworld-only rule (review 2026-10-07)."""
        r = self.primary_acquisition(item)
        if r is not None:
            return r
        it = ns(item)
        logs = self.tags.get(LOG_BORROW_TAG, ())
        if it not in logs:
            return None
        for sib in sorted(logs):
            sr = self.primary_acquisition(sib)
            if sr is not None and sr[1].source == sib and sr[1].method == "chop":
                return sr[0], sr[1].model_copy(update={"source": it})
        return None

    def describe_recipe(self, stem: str) -> str:
        r = self.recipes[stem]
        ins = " + ".join(
            f"{i.count} {'/'.join(('#' + bare(a)) if a.startswith(TAG_PREFIX) else bare(a) for a in i.any_of)}" for i in r.ingredients
        )
        where = {"inventory": "2x2 grid", "crafting_table": "crafting table", "furnace": "furnace"}[r.station]
        return f"{r.count} {bare(r.result)} <- {ins} [{where}]"

    def describe_item(self, item: str) -> str:
        """Every known way to obtain ``item`` (recipes and gather rules), one per line."""
        item = ns(item)
        lines = [f"{bare(item)}:"]
        lines += [f"  recipe {s}: {self.describe_recipe(s)}" for s, _ in self.recipes_for(item)]
        for fid, rule in self.acquisition_for(item):
            tool = f" with {'/'.join(bare(t) for t in rule.tool_any_of)}" if rule.tool_any_of else ""
            lines.append(f"  {rule.method} {bare(rule.source)}{tool} ({fid})")
        if len(lines) == 1:
            lines.append("  no recipe or gather rule known")
        return "\n".join(lines)

    def prerequisites(self, item: str) -> set[str]:
        """Every item the default plan for one ``item`` touches (ingredients, tools, raw materials)."""
        p = self.plan({item: 1})
        out: set[str] = set(p.raw_materials) | set(p.tools_built)
        for s in p.steps:
            out |= set(s.inputs) | set(s.tools) | {s.item}
        out.discard(ns(item))
        return out

    # -- planning --------------------------------------------------------------------------------------------
    def plan(self, targets: Mapping[str, int] | Iterable[str], have: InventoryLike | None = None) -> Plan:
        """Plan ``targets`` ({item: count} or item ids, tags resolved to defaults) from ``have``.

        An unknown inventory (``None`` or an unread snapshot) is planned as empty, which is
        conservative: the plan may over-gather but never assumes an item that was not read.
        """
        if isinstance(targets, Mapping):
            tgt = {ns(k): int(v) for k, v in targets.items() if int(v) > 0}
        else:
            tgt = {}
            for t in targets:
                tgt[ns(t)] = tgt.get(ns(t), 0) + 1
        start = _counts(have)
        return self._plan_from(tgt, start, Counter())

    def _plan_from(self, targets: Mapping[str, int], start: Counter[str], committed: Counter[str]) -> Plan:
        """Plan ``targets`` from ``start``; ``committed`` units are held but already spoken for.

        Committed units stay usable as tools (a held pickaxe still mines) but are never consumed
        as ingredients or counted toward a target (see :meth:`plan_for_exit_gate`).
        """
        free = Counter({k: v - committed.get(k, 0) for k, v in start.items() if v - committed.get(k, 0) > 0})
        resolved: dict[str, int] = {}
        for item, n in targets.items():
            concrete = self.resolve_target(item, start)
            resolved[concrete] = resolved.get(concrete, 0) + n
        return _Planner(self, start, free=free, committed=committed).run(resolved)

    def resolve_target(self, item: str, pool: Mapping[str, int] | None = None) -> str:
        """A concrete item for a target: tags (``tag:beds`` / ``#minecraft:beds``) become a member."""
        if item.startswith(GATE_TAG_PREFIX):
            tag = gate_tag_to_item_tag(item) or ""
        elif item.startswith(TAG_PREFIX):
            tag = ns(item[1:])
        else:
            return ns(item)
        return self.default_member(tag, self.tag_members(tag), pool or {})

    def default_member(self, tag: str, members: Sequence[str], pool: Mapping[str, int]) -> str:
        """Member to produce for a tag: held > route default > has a gather rule > has a recipe > name."""
        if not members:
            raise NotConfigured(COMPONENT, f"tag {tag} has no members in the fact base (re-run the data-pack importer)")
        held = [m for m in members if pool.get(m, 0) > 0]
        if held:
            return max(held, key=lambda m: (pool[m], m))
        for d in self.tag_defaults.get(ns(tag), ()):
            if d in members:
                return d
        ranked = sorted(members, key=lambda m: (m not in self.acquisition, m not in self.by_result, m))
        return ranked[0]

    # -- exit gates ----------------------------------------------------------------------------------------------
    def gate_candidates(self, gate_item: ExitGateItem) -> tuple[str, ...]:
        names = [gate_item.item, *gate_item.any_of]
        out: list[str] = []
        for n in names:
            for m in self.expand(n):
                if m not in out:
                    out.append(m)
        return tuple(out)

    def missing_for_exit_gate(
        self,
        phase_spec: PhaseSpec,
        inventory: InventoryLike | None,
        *,
        worn: Iterable[str] | None = None,
        following_eyes: bool = False,
    ) -> list[ExitGateItem]:
        """Unsatisfied exit-gate items, each with ``min`` set to the remaining shortfall.

        An unknown inventory returns every gate item at its full requirement (a gate is never
        passed on missing evidence). ``worn`` lists equipped items; a ``worn`` requirement with
        ``worn=None`` counts as missing.
        """
        counts = _variant_counts(inventory)
        worn_set = None if worn is None else {ns(w) for w in worn}
        missing: list[ExitGateItem] = []
        for gi in phase_spec.exit_gate.items:
            need = gi.min_if_following_eyes if (following_eyes and gi.min_if_following_eyes) else gi.min
            if counts is None:
                missing.append(gi.model_copy(update={"min": need, "min_if_following_eyes": None}))
                continue
            cands = self.gate_candidates(gi)
            if gi.worn:
                held = sum(1 for c in cands if worn_set is not None and c in worn_set)
            else:
                held = sum(counts.get((c, gi.variant), 0) for c in cands)
            if held < need:
                missing.append(gi.model_copy(update={"min": need - held, "min_if_following_eyes": None}))
        return missing

    def plan_for_exit_gate(
        self,
        phase_spec: PhaseSpec,
        inventory: InventoryLike | None,
        *,
        worn: Iterable[str] | None = None,
        following_eyes: bool = False,
    ) -> Plan:
        """Plan the missing gate items (tags resolved to their default member; food is not planned).

        Held units that count toward a gate item are *committed* to it before planning: they
        cannot also cover another target or be consumed as an ingredient (60 cobblestone held
        for a 64-cobblestone gate leaves 4 to gather, and a stone axe is not crafted from them).
        They stay usable as tools. A ``worn`` item that is held but not worn plans nothing
        (equipping is an action, not production). An unknown inventory plans every gate item
        in full from nothing.
        """
        counts = _variant_counts(inventory)
        if counts is None:
            full: dict[str, int] = {}
            for gi in phase_spec.exit_gate.items:
                need = gi.min_if_following_eyes if (following_eyes and gi.min_if_following_eyes) else gi.min
                full[gi.item] = full.get(gi.item, 0) + need
            return self.plan(full, None)
        start = _counts(inventory)
        committed: Counter[str] = Counter()
        worn_set = None if worn is None else {ns(w) for w in worn}
        targets: dict[str, int] = {}
        for gi in phase_spec.exit_gate.items:
            need = gi.min_if_following_eyes if (following_eyes and gi.min_if_following_eyes) else gi.min
            cands = self.gate_candidates(gi)
            if gi.worn:
                held = sum(1 for c in cands if worn_set is not None and c in worn_set)
            else:
                held = sum(counts.get((c, gi.variant), 0) for c in cands)
                if gi.variant is None:  # variant stacks are not in the plain pool
                    left = min(need, held)
                    for c in cands:
                        if left <= 0:
                            break
                        take = min(left, start.get(c, 0) - committed.get(c, 0))
                        if take > 0:
                            committed[c] += take
                            left -= take
            if held < need:
                targets[gi.item] = targets.get(gi.item, 0) + (need - held)
        return self._plan_from(targets, start, committed)


class ExitGateCheck(BaseModel):
    """Exit-gate items plus the food budget, with unknown kept explicit.

    ``items_satisfied`` covers the item and food parts only. ``satisfied`` is the whole gate
    as far as this module can tell: it is ``None`` whenever the inventory is unknown **or**
    the gate has predicate conditions (``conditions_pending``), because only the supervisor
    evaluates those. It is never ``True`` on missing evidence.
    """

    model_config = ConfigDict(frozen=True)

    phase: str
    inventory_known: bool
    missing: tuple[ExitGateItem, ...]
    food_points: float | None
    food_points_min: int | None
    items_satisfied: bool | None  # item + food parts; None when the inventory is unknown
    conditions_pending: tuple[str, ...] = ()  # predicate names the supervisor must still evaluate
    satisfied: bool | None  # False if items fail; None if unknown or conditions pending; True only otherwise

    @property
    def food_ok(self) -> bool | None:
        if self.food_points_min is None:
            return True
        if self.food_points is None:
            return None
        return self.food_points >= self.food_points_min


def exit_gate_check(
    phase_spec: PhaseSpec,
    inventory: InventoryLike | None,
    *,
    graph: GoalGraph | None = None,
    foods: FoodTable | None = None,
    worn: Iterable[str] | None = None,
    following_eyes: bool = False,
) -> ExitGateCheck:
    """Item and food part of a phase exit gate; predicate conditions are left pending for the supervisor.

    ``satisfied`` is ``False`` as soon as an item or the food budget is short, ``None`` when
    the inventory is unknown or any condition is pending, and ``True`` only for a gate with
    no conditions whose items and food are all verified present.
    """
    g = graph or GoalGraph.default()
    known = _variant_counts(inventory) is not None
    missing = g.missing_for_exit_gate(phase_spec, inventory, worn=worn, following_eyes=following_eyes)
    fmin = phase_spec.exit_gate.food_points_min
    fp = None
    if fmin is not None:
        d = (foods or FoodTable.from_facts(g.facts)).detail(inventory)
        fp = None if d is None else d.total
    items_ok: bool | None
    if not known:
        items_ok = None
    else:
        food_ok = True if fmin is None else (fp is not None and fp >= fmin)
        items_ok = not missing and food_ok
    pending = tuple(c.name for c in phase_spec.exit_gate.conditions)
    satisfied: bool | None
    if items_ok is False:
        satisfied = False
    elif items_ok is None or pending:
        satisfied = None
    else:
        satisfied = True
    return ExitGateCheck(
        phase=phase_spec.id.value,
        inventory_known=known,
        missing=tuple(missing),
        food_points=fp,
        food_points_min=fmin,
        items_satisfied=items_ok,
        conditions_pending=pending,
        satisfied=satisfied,
    )


def missing_for_exit_gate(
    phase_spec: PhaseSpec,
    inventory_snapshot: InventoryLike | None,
    *,
    graph: GoalGraph | None = None,
    worn: Iterable[str] | None = None,
    following_eyes: bool = False,
) -> list[ExitGateItem]:
    """Module-level form of :meth:`GoalGraph.missing_for_exit_gate` (default graph when none given)."""
    return (graph or GoalGraph.default()).missing_for_exit_gate(
        phase_spec, inventory_snapshot, worn=worn, following_eyes=following_eyes
    )


def plan(targets: Mapping[str, int] | Iterable[str], have: InventoryLike | None = None, *, graph: GoalGraph | None = None) -> Plan:
    """Module-level form of :meth:`GoalGraph.plan` (default graph when none given)."""
    return (graph or GoalGraph.default()).plan(targets, have)


# --- strategist tool ---------------------------------------------------------------------------------------------------

PLAN_TOOL: dict[str, Any] = {
    "name": "knowledge_plan",
    "description": (
        "Plan how to obtain Minecraft 1.16.1 items from the current inventory using the version-pinned "
        "recipe graph: returns raw materials to gather, craft/smelt steps in order and recipe-book entries."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "targets": {
                "type": "object",
                "description": "item id (e.g. minecraft:shield, or tag:beds) -> count",
                "additionalProperties": {"type": "integer", "minimum": 1},
            },
            "have": {
                "type": "object",
                "description": (
                    "optional hypothetical inventory (item id -> count). Omit it to plan from the verified "
                    "inventory the caller supplies; when that is unread the plan assumes an empty inventory. "
                    "The result's inventory_source says which was used."
                ),
                "additionalProperties": {"type": "integer", "minimum": 0},
            },
        },
        "required": ["targets"],
        "additionalProperties": False,
    },
}
"""JSON-schema tool description; the strategist module exposes it next to the calculators."""


INVENTORY_SOURCE_LEDGER = "ledger"
INVENTORY_SOURCE_ARGUMENT = "have_argument"
INVENTORY_SOURCE_UNKNOWN = "unknown_planned_as_empty"


def call_plan_tool(graph: GoalGraph, args: Mapping[str, Any], *, inventory: InventoryLike | None = None) -> dict[str, Any]:
    """Execute :data:`PLAN_TOOL` (validated arguments) and return a JSON-able result.

    ``inventory`` is the verified ledger snapshot the strategist module passes (an
    :class:`InventorySnapshot` or plain counts read from the ledger). Precedence: an explicit
    ``have`` argument (a hypothetical; reported as ``have_argument``, never as verified), else
    ``inventory`` when it is known (``ledger``), else an empty inventory reported as
    ``unknown_planned_as_empty``. The plan never claims a verified inventory it did not get.
    """
    targets = args.get("targets")
    if not isinstance(targets, Mapping) or not targets:
        raise ValueError("knowledge_plan needs a non-empty 'targets' object")
    have = args.get("have")
    if have is not None and not isinstance(have, Mapping):
        raise ValueError("'have' must be an object of item -> count")
    plan_have: InventoryLike | None
    if have is not None:
        plan_have, source = {str(k): int(v) for k, v in have.items()}, INVENTORY_SOURCE_ARGUMENT
    elif inventory is not None and _variant_counts(inventory) is not None:
        plan_have, source = inventory, INVENTORY_SOURCE_LEDGER
    else:
        plan_have, source = None, INVENTORY_SOURCE_UNKNOWN
    p = graph.plan({str(k): int(v) for k, v in targets.items()}, plan_have)
    return {
        "summary": p.summary(),
        "raw_materials": p.raw_materials,
        "recipe_book_entries": list(p.recipe_book_entries),
        "unresolved": list(p.unresolved),
        "fact_ids_used": list(p.fact_ids_used),
        "inventory_source": source,
    }


# --- internals ---------------------------------------------------------------------------------------------------------------


def _variant_counts(inventory: InventoryLike | None) -> dict[tuple[str, str | None], int] | None:
    if inventory is None:
        return None
    if isinstance(inventory, InventorySnapshot):
        if not inventory.known:
            return None
        raw: Mapping[Any, int] = inventory.counts()
    else:
        raw = inventory
    out: dict[tuple[str, str | None], int] = {}
    for key, n in raw.items():
        item, variant = (key if isinstance(key, tuple) else (key, None))
        k = (ns(str(item)), variant)
        out[k] = out.get(k, 0) + int(n)
    return out


def _counts(inventory: InventoryLike | None) -> Counter[str]:
    vc = _variant_counts(inventory) or {}
    c: Counter[str] = Counter()
    for (item, variant), n in vc.items():
        if variant is None and n > 0:
            c[item] += n
    return c


class _Planner:
    """One planning pass. Deterministic: ties break on names."""

    def __init__(self, graph: GoalGraph, start: Counter[str], *, free: Counter[str] | None = None, committed: Counter[str] | None = None) -> None:
        self.g = graph
        self.have = Counter(start)
        self.pool: Counter[str] = Counter(start if free is None else free)
        # target / committed units taken out of the pool (still held: usable as tools, never consumed)
        self.reserved: Counter[str] = Counter(committed or {})
        self.produced: Counter[str] = Counter()  # units crafted, smelted or gathered by the plan
        self.consumed: Counter[str] = Counter()
        self.raw: Counter[str] = Counter()
        self.steps: dict[tuple[str, str], _StepAcc] = {}
        self.order: list[tuple[str, str]] = []
        self.tools_built: list[str] = []
        self.unresolved: set[str] = set()
        self.facts_used: set[str] = set()
        self.stack: list[str] = []
        self.smelt_capacity = 0.0
        self.smelt_items = 0

    # -- entry -------------------------------------------------------------------------------------------
    def run(self, targets: Mapping[str, int]) -> Plan:
        for item, n in sorted(targets.items()):
            self.need(item, n, ingredient=False)
        steps = self._ordered_steps()
        # surplus of whole-batch recipes: produced units still in the pool (held stock is used first)
        leftovers = {
            i: min(n, self.produced[i])
            for i, n in sorted(self.pool.items())
            if min(n, self.produced[i]) > 0 and i not in self.tools_built
        }
        book = tuple(dict.fromkeys(s.recipe_book_entry for s in steps if s.recipe_book_entry))
        return Plan(
            targets=dict(sorted(targets.items())),
            have=dict(sorted((k, v) for k, v in self.have.items() if v > 0)),
            steps=tuple(steps),
            raw_materials=dict(sorted(self.raw.items())),
            consumed=dict(sorted((k, v) for k, v in self.consumed.items() if v > 0)),
            leftovers=leftovers,
            tools_built=tuple(self.tools_built),
            recipe_book_entries=book,
            smelt_items=self.smelt_items,
            unresolved=tuple(sorted(self.unresolved)),
            fact_ids_used=tuple(sorted(self.facts_used)),
        )

    # -- demand ---------------------------------------------------------------------------------------------
    def need(self, item: str, qty: int, *, ingredient: bool) -> None:
        if qty <= 0:
            return
        take = min(self.pool[item], qty)
        self.pool[item] -= take
        rest = qty - take
        if rest:
            self.produce(item, rest)
            self.pool[item] -= rest
        if ingredient:
            self.consumed[item] += qty
        else:
            self.reserved[item] += qty

    def need_any(self, alternatives: Sequence[str], qty: int, *, make: str | None = None) -> Counter[str]:
        """Consume ``qty`` units matching any alternative (tags expanded; mixing allowed), producing the rest.

        ``make`` overrides which member is produced for the remainder. Returns the units
        consumed per concrete item (the step's direct inputs).
        """
        direct: Counter[str] = Counter()
        members: list[str] = []
        for a in alternatives:
            for m in self.g.expand(a):
                if m not in members:
                    members.append(m)
        remaining = qty
        for m in sorted(members, key=lambda x: (-self.pool[x], x)):
            if remaining == 0:
                break
            take = min(self.pool[m], remaining)
            if take:
                self.pool[m] -= take
                self.consumed[m] += take
                direct[m] += take
                remaining -= take
        if remaining:
            target = make or self._member_to_make(alternatives, members)
            self.need(target, remaining, ingredient=True)
            direct[target] += remaining
        return direct

    def held(self, item: str) -> bool:
        return self.pool[item] + self.reserved[item] > 0

    def ensure_tool(self, any_of: Sequence[str]) -> str | None:
        if not any_of:
            return None
        for t in any_of:
            if self.held(t):
                return t
        tool = any_of[0]
        if tool in self.stack:  # a tool needed to make itself: give up on this branch
            self.unresolved.add(tool)
            return None
        self.produce(tool, 1)
        self.tools_built.append(tool)
        return tool

    # -- production -------------------------------------------------------------------------------------------
    def produce(self, item: str, qty: int) -> None:
        if item in self.stack:
            self._unresolved_leaf(item, qty)
            return
        recipes = [(s, r) for s, r in self.g.recipes_for(item) if not self._cyclic(r)]
        rules = self.g.acquisition_for(item)
        primary = self.g.primary_acquisition(item)
        satisfiable = [(s, r) for s, r in recipes if self._satisfiable(r, math.ceil(qty / r.count))]
        if satisfiable:
            stem, recipe = min(satisfiable, key=lambda sr: self._recipe_rank(item, sr[0]))
            self.craft(item, stem, recipe, qty)
        elif primary is not None and item in self.g.prefer_gather:
            self.gather(item, qty, *primary)
        elif rules and not recipes:  # variant rules only stand in when nothing can be crafted
            self.gather(item, qty, *rules[0])
        elif recipes:
            stem, recipe = min(recipes, key=lambda sr: self._recipe_rank(item, sr[0]))
            self.craft(item, stem, recipe, qty)
        else:
            self._unresolved_leaf(item, qty)

    def craft(self, item: str, stem: str, recipe: RecipeValue, qty: int) -> None:
        runs = math.ceil(qty / recipe.count)
        fid = f"{RECIPE_PREFIX}{stem}"
        self.facts_used.add(fid)
        self.stack.append(item)
        try:
            tools: list[str] = []
            if recipe.station == "crafting_table":
                t = self.ensure_tool(("minecraft:crafting_table",))
                tools += [t] if t else []
            elif recipe.station == "furnace":
                t = self.ensure_tool(("minecraft:furnace",))
                tools += [t] if t else []
            used: Counter[str] = Counter()
            for ing in recipe.ingredients:
                used += self.need_any(ing.any_of, ing.count * runs)
            if recipe.kind == "smelting":
                used += self._fuel(runs)
                self.smelt_items += runs
        finally:
            self.stack.pop()
        self.pool[item] += runs * recipe.count
        self.produced[item] += runs * recipe.count
        kind: StepKind = "smelt" if recipe.kind == "smelting" else "craft"
        acc = self._step(kind, item, stem)
        acc.count += runs * recipe.count
        acc.runs += runs
        acc.recipe_id = fid
        acc.station = recipe.station
        acc.inputs.update(used)
        acc.tools = sorted(set(acc.tools) | set(tools))
        acc.fact_ids.add(fid)
        acc.unlock = recipe.unlock

    def gather(self, item: str, qty: int, rule_id: str, rule: AcquisitionValue) -> None:
        self.facts_used.add(rule_id)
        self.stack.append(item)
        try:
            tool = self.ensure_tool(rule.tool_any_of)
            used: Counter[str] = Counter()
            for c_item, n in sorted(rule.consumes.items()):
                self.need(c_item, n * qty, ingredient=True)
                used[c_item] += n * qty
        finally:
            self.stack.pop()
        expected = self._sources_expected(rule, qty)
        self.pool[item] += qty
        self.produced[item] += qty
        self.raw[item] += qty
        acc = self._step("gather", item, rule_id)
        acc.count += qty
        acc.runs += qty
        acc.method = rule.method
        acc.source = rule.source
        acc.inputs.update(used)
        if tool:
            acc.tools = sorted(set(acc.tools) | {tool})
        acc.fact_ids.add(rule_id)
        if expected is not None:
            acc.sources_expected = (acc.sources_expected or 0) + expected

    def _sources_expected(self, rule: AcquisitionValue, qty: int) -> int | None:
        if rule.method not in GATHER_METHODS_WITH_SOURCE_COUNT:
            return None
        per_source = rule.mean_yield
        if rule.yield_fact:
            lo, hi = self.g.facts.value(rule.yield_fact).value  # type: ignore[misc]
            per_source = (float(lo) + float(hi)) / 2.0
            self.facts_used.add(rule.yield_fact)
        if rule.chance_fact:
            per_source *= self.g.facts.num(rule.chance_fact)
            self.facts_used.add(rule.chance_fact)
        if per_source <= 0:
            return None
        return math.ceil(qty / per_source - 1e-9)

    def _fuel(self, runs: int) -> Counter[str]:
        """Allocate furnace fuel for ``runs`` smelts: held coal, then held wood (planks, then logs), else coal.

        Fuel never comes from a smelting recipe or from an item being produced further up the
        stack (charcoal fuelled by charcoal would be a cycle); the fallback is the tag's
        gatherable member (coal ore), which is a plain gather step.
        """
        if self.smelt_capacity >= runs:
            self.smelt_capacity -= runs
            return Counter()
        coal_rate = self.g.facts.num(COAL_FUEL_FACT) if COAL_FUEL_FACT in self.g.facts else None
        wood_rate = self.g.facts.num(WOOD_FUEL_FACT) if WOOD_FUEL_FACT in self.g.facts else None
        if coal_rate is None:
            self._unresolved_leaf("minecraft:coal", 1)
            return Counter()
        self.facts_used.add(COAL_FUEL_FACT)
        coal_alts: tuple[str, ...] = (COALS_TAG,) if self.g.tag_members(COALS_TAG) else ("minecraft:coal",)
        coal_members = [m for a in coal_alts for m in self.g.expand(a)]
        used: Counter[str] = Counter()

        def deficit() -> float:
            return runs - self.smelt_capacity

        held_coal = sum(self.pool[m] for m in coal_members)
        if held_coal > 0:
            units = min(held_coal, math.ceil(deficit() / coal_rate - 1e-9))
            used += self.need_any(coal_alts, units)
            self.smelt_capacity += units * coal_rate
        if deficit() > 1e-9 and wood_rate is not None and wood_rate > 0:
            for tag in WOOD_FUEL_TAGS:
                for m in sorted(self.g.expand(tag), key=lambda x: (-self.pool[x], x)):
                    if deficit() <= 1e-9:
                        break
                    take = min(self.pool[m], math.ceil(deficit() / wood_rate - 1e-9))
                    if take > 0:
                        self.facts_used.add(WOOD_FUEL_FACT)
                        self.pool[m] -= take
                        self.consumed[m] += take
                        used[m] += take
                        self.smelt_capacity += take * wood_rate
        if deficit() > 1e-9:
            units = math.ceil(deficit() / coal_rate - 1e-9)
            used += self.need_any(coal_alts, units, make=self._fuel_member(coal_members))
            self.smelt_capacity += units * coal_rate
        self.smelt_capacity -= runs
        return used

    def _fuel_member(self, members: Sequence[str]) -> str:
        """Coal-like member to produce as fuel: gatherable, not on the stack, not only smelted."""
        ok = [
            m
            for m in members
            if m not in self.stack
            and (self.g.primary_acquisition(m) is not None or any(r.kind != "smelting" for _, r in self.g.recipes_for(m)))
        ]
        if not ok:
            return "minecraft:coal"
        return self.g.default_member(COALS_TAG[1:], ok, self.pool)

    # -- helpers ---------------------------------------------------------------------------------------------------
    def _step(self, kind: StepKind, item: str, key: str) -> _StepAcc:
        k = (kind, key)
        if k not in self.steps:
            self.steps[k] = _StepAcc(kind, item)
            self.order.append(k)
        return self.steps[k]

    def _unresolved_leaf(self, item: str, qty: int) -> None:
        self.unresolved.add(item)
        self.raw[item] += qty
        self.pool[item] += qty

    def _cyclic(self, recipe: RecipeValue) -> bool:
        """A recipe is cyclic here when one of its ingredients can only be met by items on the stack."""
        for ing in recipe.ingredients:
            members = [m for a in ing.any_of for m in self.g.expand(a)]
            if members and all(m in self.stack and self.pool[m] == 0 for m in members):
                return True
        return False

    def _satisfiable(self, recipe: RecipeValue, runs: int) -> bool:
        for ing in recipe.ingredients:
            members = {m for a in ing.any_of for m in self.g.expand(a)}
            if sum(self.pool[m] for m in members) < ing.count * runs:
                return False
        return True

    def _recipe_rank(self, item: str, stem: str) -> tuple[int, int, str]:
        prefs = self.g.preferences.get(item, ())
        pref_rank = prefs.index(stem) if stem in prefs else len(prefs)
        canonical = 0 if stem == bare(item) else 1
        return (pref_rank, canonical, stem)

    def _member_to_make(self, alternatives: Sequence[str], members: Sequence[str]) -> str:
        if len(alternatives) == 1 and alternatives[0].startswith(TAG_PREFIX):
            tag = ns(alternatives[0][1:])
            # a member whose recipe is satisfiable from what is held beats the route default
            ready = [m for m in members for _, r in self.g.recipes_for(m) if self._satisfiable(r, 1)]
            if ready:
                return sorted(ready)[0]
            return self.g.default_member(tag, members, self.pool)
        ready = [m for m in members for _, r in self.g.recipes_for(m) if self._satisfiable(r, 1)]
        if ready:
            return sorted(ready)[0]
        with_rule = [m for m in members if m in self.g.acquisition or m in self.g.by_result]
        return (with_rule or list(members))[0]

    def _ordered_steps(self) -> list[PlanStep]:
        accs = [self.steps[k] for k in self.order]
        producers: dict[str, list[int]] = {}
        for idx, a in enumerate(accs):
            producers.setdefault(a.item, []).append(idx)
        deps: list[set[int]] = []
        for idx, a in enumerate(accs):
            d: set[int] = set()
            for needed in list(a.inputs) + list(a.tools):
                d |= {p for p in producers.get(needed, []) if p != idx}
            deps.append(d)
        done: list[int] = []
        placed: set[int] = set()
        while len(done) < len(accs):
            progressed = False
            for idx in range(len(accs)):
                if idx in placed or not deps[idx] <= placed:
                    continue
                done.append(idx)
                placed.add(idx)
                progressed = True
                break
            if not progressed:  # dependency cycle (cannot happen with acyclic choices): keep plan order
                done += [i for i in range(len(accs)) if i not in placed]
                break
        out: list[PlanStep] = []
        for idx in done:
            a = accs[idx]
            entry = None
            if a.kind == "craft":
                entry = f"{RECIPE_BOOK_WIDGET_PREFIX}{bare(a.item)}"
            out.append(
                PlanStep(
                    kind=a.kind,
                    item=a.item,
                    count=max(1, a.count),
                    runs=max(1, a.runs),
                    recipe_id=a.recipe_id,
                    station=a.station,  # type: ignore[arg-type]
                    inputs=dict(sorted(a.inputs.items())),
                    tools=tuple(a.tools),
                    method=a.method,
                    source=a.source,
                    sources_expected=a.sources_expected,
                    fact_ids=tuple(sorted(a.fact_ids)),
                    recipe_book_entry=entry,
                    unlock=a.unlock if a.kind != "gather" else None,
                )
            )
        return out
