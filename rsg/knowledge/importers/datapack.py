"""Shared data-pack import logic for the mcmeta and jar importers.

A 1.16.1 data pack (``data/minecraft/...``) is read through a :class:`DataPackReader`
(a directory checkout or a zip such as the client jar). This module turns it into derived
facts, never copying the raw JSON:

* recipes -> ``recipe.<stem>`` with ingredient counts, minimal grid, station and the
  recipe-book unlock trigger from ``advancements/recipes`` (only the transitive closure of
  :data:`ROUTE_IMPORT_ROOTS` is imported, so the file stays reviewable);
* item tags -> ``tag.items.<name>`` with nested tags resolved;
* loot tables -> ``loot.summary.<path>``: closed-form per-item P(at least one) and mean
  (luck 0), for :data:`ROUTE_LOOT_TABLES`.

Loot-table semantics follow 1.16.1: an integer uniform range draws uniformly from
``floor(min)..floor(max)`` inclusive, binomial draws ``n`` Bernoulli(p) trials, the
weighted entry choice is over entries whose conditions pass. Conditions other than
``random_chance`` (killed_by_player, ...) are assumed to pass and listed in
``unsupported``; nested tables and composite entries are listed and skipped.
"""

from __future__ import annotations

import json
import math
import zipfile
from pathlib import Path
from typing import Any, Iterable, Mapping, Protocol, Sequence

from rsg.core.knowledge import FactBase, FactStatus

from ..schema import (
    TAG_PREFIX,
    Ingredient,
    LootItemSummary,
    LootSummaryValue,
    RecipeUnlock,
    RecipeValue,
    bare,
    loot_fact_id,
    ns,
    recipe_fact_id,
    tag_fact_id,
)
from . import FactDraft, FactFileWriter, ImportReport, commit_import, provenance_block

DATA_ROOT = "data/minecraft"
RECIPES = "recipes"
ITEM_TAGS = "tags/items"
LOOT_TABLES = "loot_tables"
RECIPE_ADVANCEMENTS = "advancements/recipes"

MCMETA_URL = "https://github.com/misode/mcmeta/blob/1.16.1-data/data/minecraft"

ROUTE_IMPORT_ROOTS: tuple[str, ...] = (
    # Overworld kit (phases.yaml overworld exit gate) and the tools on the way to it
    "minecraft:bucket",
    "minecraft:flint_and_steel",
    "minecraft:iron_pickaxe",
    "minecraft:shield",
    "minecraft:stone_axe",
    "minecraft:stone_pickaxe",
    "minecraft:stone_shovel",
    "minecraft:wooden_pickaxe",
    "minecraft:iron_axe",
    "minecraft:iron_shovel",
    "minecraft:shears",
    "minecraft:crafting_table",
    "minecraft:furnace",
    "minecraft:chest",
    "minecraft:torch",
    "minecraft:oak_boat",
    "minecraft:white_bed",
    "minecraft:white_wool",
    # Nether / endgame
    "minecraft:golden_boots",
    "minecraft:blaze_powder",
    "minecraft:ender_eye",
    "minecraft:bow",
    "minecraft:arrow",
    # food
    "minecraft:bread",
    "minecraft:cooked_beef",
    "minecraft:cooked_porkchop",
    "minecraft:cooked_chicken",
    "minecraft:cooked_mutton",
    "minecraft:cooked_cod",
    "minecraft:cooked_salmon",
    "minecraft:cooked_rabbit",
    "minecraft:baked_potato",
    "minecraft:golden_apple",
    "minecraft:golden_carrot",
    "minecraft:mushroom_stew",
    "minecraft:dried_kelp",
)
"""Items whose recipe closure is imported (route kit, tools, eyes, food)."""

ROUTE_LOOT_TABLES: tuple[str, ...] = (
    "chests/buried_treasure",
    "chests/shipwreck_treasure",
    "chests/shipwreck_supply",
    "chests/shipwreck_map",
    "chests/village/village_weaponsmith",
    "chests/village/village_toolsmith",
    "chests/village/village_armorer",
    "chests/village/village_plains_house",
    "chests/village/village_shepherd",
    "chests/ruined_portal",
    "chests/desert_pyramid",
    "chests/simple_dungeon",
    "chests/abandoned_mineshaft",
    "chests/bastion_bridge",
    "chests/bastion_other",
    "chests/bastion_treasure",
    "chests/bastion_hoglin_stable",
    "chests/nether_bridge",
    "chests/stronghold_corridor",
    "chests/stronghold_crossing",
    "chests/stronghold_library",
    "gameplay/piglin_bartering",
    "entities/blaze",
    "entities/enderman",
)
"""Loot tables summarised for strategist snippets (the calculators read the full tables)."""

SUPPORTED_RECIPE_TYPES = {
    "minecraft:crafting_shaped": "crafting_shaped",
    "minecraft:crafting_shapeless": "crafting_shapeless",
    "minecraft:smelting": "smelting",
}


class DataPackReader(Protocol):
    """Read access to ``data/minecraft/<subdir>/**.json`` of one 1.16.1 data pack."""

    def list(self, subdir: str) -> list[str]:
        """Relative paths (without ``.json``) of every JSON file under ``subdir``."""
        ...

    def read(self, subdir: str, rel: str) -> dict[str, Any]: ...

    def describe(self) -> str: ...


class DirectoryDataPack:
    """A checkout whose root holds ``data/minecraft/...`` (misode mcmeta ``1.16.1-data``)."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _base(self, subdir: str) -> Path:
        return self.root / DATA_ROOT / subdir

    def list(self, subdir: str) -> list[str]:
        base = self._base(subdir)
        if not base.is_dir():
            return []
        return sorted(p.relative_to(base).with_suffix("").as_posix() for p in base.rglob("*.json"))

    def read(self, subdir: str, rel: str) -> dict[str, Any]:
        return json.loads((self._base(subdir) / f"{rel}.json").read_text(encoding="utf-8"))

    def describe(self) -> str:
        return f"dir:{self.root}"


class ZipDataPack:
    """A zip (client jar) holding ``data/minecraft/...``. Read-only; nothing is extracted."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._zip = zipfile.ZipFile(self.path)
        self._names = self._zip.namelist()

    def list(self, subdir: str) -> list[str]:
        prefix = f"{DATA_ROOT}/{subdir}/"
        return sorted(n[len(prefix) : -len(".json")] for n in self._names if n.startswith(prefix) and n.endswith(".json"))

    def read(self, subdir: str, rel: str) -> dict[str, Any]:
        return json.loads(self._zip.read(f"{DATA_ROOT}/{subdir}/{rel}.json"))

    def describe(self) -> str:
        return f"zip:{self.path.name}"

    def close(self) -> None:
        self._zip.close()


# --- recipes ---------------------------------------------------------------------------------------------------------------


def _alternatives(spec: Any) -> tuple[str, ...]:
    """Ingredient JSON (``{"item"}``, ``{"tag"}`` or a list of those) -> sorted alternatives."""
    specs = spec if isinstance(spec, list) else [spec]
    out: set[str] = set()
    for s in specs:
        if not isinstance(s, dict):
            raise ValueError(f"unsupported ingredient {s!r}")
        if "item" in s:
            out.add(ns(s["item"]))
        elif "tag" in s:
            out.add(TAG_PREFIX + ns(s["tag"]))
        else:
            raise ValueError(f"unsupported ingredient {s!r}")
    return tuple(sorted(out))


def _aggregate(alts: Iterable[tuple[str, ...]]) -> tuple[Ingredient, ...]:
    counts: dict[tuple[str, ...], int] = {}
    for a in alts:
        counts[a] = counts.get(a, 0) + 1
    return tuple(Ingredient(any_of=a, count=n) for a, n in sorted(counts.items()))


def normalize_recipe(raw: Mapping[str, Any], unlock: RecipeUnlock | None = None) -> RecipeValue | None:
    """Derived counts for a shaped, shapeless or smelting recipe; None for other recipe types."""
    kind = SUPPORTED_RECIPE_TYPES.get(str(raw.get("type")))
    if kind is None:
        return None
    unlock = unlock or RecipeUnlock()
    group = raw.get("group") or None
    if kind == "crafting_shaped":
        pattern: list[str] = list(raw["pattern"])
        key: dict[str, Any] = raw["key"]
        alts = [_alternatives(key[ch]) for row in pattern for ch in row if ch != " "]
        width = max(len(row) for row in pattern)
        grid = 2 if (len(pattern) <= 2 and width <= 2) else 3
        result = raw["result"]
        return RecipeValue(
            kind=kind,
            result=result["item"],
            count=int(result.get("count", 1)),
            ingredients=_aggregate(alts),
            grid=grid,
            group=group,
            unlock=unlock,
        )
    if kind == "crafting_shapeless":
        alts = [_alternatives(i) for i in raw["ingredients"]]
        result = raw["result"]
        return RecipeValue(
            kind=kind,
            result=result["item"],
            count=int(result.get("count", 1)),
            ingredients=_aggregate(alts),
            grid=2 if len(alts) <= 4 else 3,
            group=group,
            unlock=unlock,
        )
    result = raw["result"]
    return RecipeValue(
        kind=kind,
        result=result if isinstance(result, str) else result["item"],
        count=1,
        ingredients=(Ingredient(any_of=_alternatives(raw["ingredient"]), count=1),),
        cooking_ticks=int(raw.get("cookingtime", 200)),
        group=group,
        unlock=unlock,
    )


def parse_recipe_unlocks(reader: DataPackReader) -> dict[str, RecipeUnlock]:
    """Recipe id (``minecraft:oak_boat``) -> unlock trigger, from ``advancements/recipes/**``."""
    out: dict[str, RecipeUnlock] = {}
    for rel in reader.list(RECIPE_ADVANCEMENTS):
        adv = reader.read(RECIPE_ADVANCEMENTS, rel)
        recipes = [ns(r) for r in (adv.get("rewards") or {}).get("recipes", [])]
        if not recipes:
            continue
        items: set[str] = set()
        other: set[str] = set()
        for crit in (adv.get("criteria") or {}).values():
            trig = str(crit.get("trigger", ""))
            cond = crit.get("conditions") or {}
            if trig == "minecraft:recipe_unlocked":
                continue
            if trig == "minecraft:inventory_changed":
                for pred in cond.get("items", []) or []:
                    if "item" in pred:
                        items.add(ns(pred["item"]))
                    elif "tag" in pred:
                        items.add(TAG_PREFIX + ns(pred["tag"]))
                    elif "items" in pred:
                        items.update(ns(i) for i in pred["items"])
                continue
            detail = cond.get("block") or cond.get("item") or ""
            other.add(f"{trig} {detail}".strip())
        for r in recipes:
            prev = out.get(r)
            merged_items = set(prev.items_any_of) | items if prev else items
            merged_other = set(prev.other) | other if prev else other
            out[r] = RecipeUnlock(items_any_of=tuple(sorted(merged_items)), other=tuple(sorted(merged_other)))
    return out


def resolve_item_tags(reader: DataPackReader) -> dict[str, tuple[str, ...]]:
    """``minecraft:<tag>`` -> sorted member items, nested ``#tags`` resolved (cycles refused)."""
    raw: dict[str, list[str]] = {}
    for rel in reader.list(ITEM_TAGS):
        doc = reader.read(ITEM_TAGS, rel)
        raw[ns(rel)] = [str(v if isinstance(v, str) else v.get("id")) for v in doc.get("values", [])]
    resolved: dict[str, tuple[str, ...]] = {}

    def walk(tag: str, stack: tuple[str, ...]) -> tuple[str, ...]:
        if tag in resolved:
            return resolved[tag]
        if tag in stack:
            raise ValueError(f"cyclic item tag {' -> '.join((*stack, tag))}")
        members: set[str] = set()
        for v in raw.get(tag, []):
            if v.startswith(TAG_PREFIX):
                members.update(walk(ns(v[1:]), (*stack, tag)))
            else:
                members.add(ns(v))
        resolved[tag] = tuple(sorted(members))
        return resolved[tag]

    for t in raw:
        walk(t, ())
    return resolved


def recipe_closure(
    recipes: Mapping[str, RecipeValue], tags: Mapping[str, Sequence[str]], roots: Iterable[str]
) -> set[str]:
    """Recipe stems needed to make ``roots`` (every alternative recipe and ingredient, transitively)."""
    by_result: dict[str, list[str]] = {}
    for stem, r in recipes.items():
        by_result.setdefault(r.result, []).append(stem)
    seen_items: set[str] = set()
    chosen: set[str] = set()
    todo = [ns(r) for r in roots]
    while todo:
        item = todo.pop()
        if item in seen_items:
            continue
        seen_items.add(item)
        for stem in by_result.get(item, []):
            chosen.add(stem)
            for ing in recipes[stem].ingredients:
                for alt in ing.any_of:
                    if alt.startswith(TAG_PREFIX):
                        todo.extend(tags.get(alt[1:], ()))
                    else:
                        todo.append(alt)
    return chosen


# --- loot tables --------------------------------------------------------------------------------------------------------------

Dist = list[tuple[int, float]]


def _int_dist(spec: Any) -> Dist:
    """1.16.1 number provider (constant / uniform / binomial) as an integer distribution."""
    if isinstance(spec, (int, float)):
        return [(int(math.floor(spec)), 1.0)]
    if isinstance(spec, dict):
        typ = spec.get("type", "minecraft:uniform")
        if typ in ("minecraft:uniform", "uniform"):
            lo, hi = int(math.floor(spec["min"])), int(math.floor(spec["max"]))
            if hi < lo:
                lo, hi = hi, lo
            n = hi - lo + 1
            return [(v, 1.0 / n) for v in range(lo, hi + 1)]
        if typ in ("minecraft:binomial", "binomial"):
            n, p = int(spec["n"]), float(spec["p"])
            return [(k, math.comb(n, k) * p**k * (1 - p) ** (n - k)) for k in range(n + 1)]
        if typ in ("minecraft:constant", "constant"):
            return [(int(math.floor(spec["value"])), 1.0)]
    raise ValueError(f"unsupported number provider {spec!r}")


def _mean(d: Dist) -> float:
    return sum(v * p for v, p in d)


def _chance(conditions: Iterable[Mapping[str, Any]], unsupported: set[str]) -> float:
    c = 1.0
    for cond in conditions or ():
        name = str(cond.get("condition", ""))
        if name in ("minecraft:random_chance", "random_chance"):
            c *= float(cond["chance"])
        else:
            unsupported.add(f"condition {name} (assumed true)")
    return c


def _entry_key(entry: Mapping[str, Any]) -> str:
    item = ns(str(entry["name"]))
    for fn in entry.get("functions", []) or []:
        if str(fn.get("function")) in ("minecraft:set_nbt", "set_nbt"):
            tag = str(fn.get("tag", ""))
            marker = 'Potion:"'
            if marker in tag:
                potion = tag.split(marker, 1)[1].split('"', 1)[0]
                return f"{item}[{bare(potion)}]"
    return item


def summarize_loot_table(table: str, raw: Mapping[str, Any]) -> LootSummaryValue:
    """Exact P(at least one) and mean per item, under the 1.16.1 semantics in the module docstring."""
    unsupported: set[str] = set()
    p_none: dict[str, float] = {}
    mean: dict[str, float] = {}
    pools = list(raw.get("pools", []) or [])
    for pool in pools:
        rolls = _int_dist(pool.get("rolls", 1))
        if pool.get("bonus_rolls"):
            unsupported.add("bonus_rolls (luck 0)")
        pool_chance = _chance(pool.get("conditions", ()), unsupported)
        weights: list[tuple[str | None, float, float, float]] = []  # key, weight, P(count>=1), E[count]
        for entry in pool.get("entries", []) or []:
            etype = str(entry.get("type", "minecraft:item"))
            entry_chance = _chance(entry.get("conditions", ()), unsupported)
            if entry_chance != 1.0:
                unsupported.add("entry random_chance (approximated by weight scaling)")
            w = float(entry.get("weight", 1)) * entry_chance
            if etype in ("minecraft:empty", "empty"):
                weights.append((None, w, 0.0, 0.0))
                continue
            if etype not in ("minecraft:item", "item"):
                unsupported.add(f"entry {etype} (skipped)")
                weights.append((None, w, 0.0, 0.0))
                continue
            count: Dist = [(1, 1.0)]
            for fn in entry.get("functions", []) or []:
                fname = str(fn.get("function"))
                if fname in ("minecraft:set_count", "set_count"):
                    count = _int_dist(fn["count"])
                elif fname in ("minecraft:looting_enchant", "looting_enchant"):
                    unsupported.add("looting_enchant (no looting)")
                elif fname in ("minecraft:limit_count", "limit_count"):
                    unsupported.add("limit_count (ignored)")
            p_pos = sum(p for v, p in count if v >= 1)
            e = sum(max(v, 0) * p for v, p in count)
            weights.append((_entry_key(entry), w, p_pos, e))
        total = sum(w for _, w, _, _ in weights)
        if total <= 0:
            continue
        per_roll_q: dict[str, float] = {}
        per_roll_mean: dict[str, float] = {}
        for key, w, p_pos, e in weights:
            if key is None:
                continue
            per_roll_q[key] = per_roll_q.get(key, 0.0) + (w / total) * p_pos
            per_roll_mean[key] = per_roll_mean.get(key, 0.0) + (w / total) * e
        e_rolls = _mean(rolls)
        for key, q in per_roll_q.items():
            none_given_pool = sum(p * (1.0 - q) ** r for r, p in rolls)
            none = (1.0 - pool_chance) + pool_chance * none_given_pool
            p_none[key] = p_none.get(key, 1.0) * none
            mean[key] = mean.get(key, 0.0) + pool_chance * e_rolls * per_roll_mean[key]
    items = {
        k: LootItemSummary(p_any=round(min(1.0, max(0.0, 1.0 - p_none[k])), 6), mean=round(mean[k], 6))
        for k in sorted(p_none)
    }
    return LootSummaryValue(table=table, pools=len(pools), items=items, unsupported=tuple(sorted(unsupported)))


# --- the import ---------------------------------------------------------------------------------------------------------------


def _recipe_title(stem: str, r: RecipeValue) -> str:
    station = {"inventory": "2x2 grid", "crafting_table": "crafting table", "furnace": "furnace"}[r.station]
    return f"Recipe {stem}: {r.count} x {bare(r.result)} ({station})"


def import_datapack(
    reader: DataPackReader,
    writer: FactFileWriter,
    *,
    importer: str,
    source_sha256: str | None = None,
    roots: Sequence[str] = ROUTE_IMPORT_ROOTS,
    loot_tables: Sequence[str] = ROUTE_LOOT_TABLES,
    core_facts: FactBase | None = None,
    accept_mismatches: bool = False,
) -> ImportReport:
    """Write ``recipes.yaml``, ``tags.yaml`` and ``loot_summary.yaml`` from one data pack, all or nothing.

    All three files are built and linted first; the core-fact cross-checks run next; only then
    are the files written together. Mismatches raise :class:`ImportMismatch` (nothing written)
    unless ``accept_mismatches``.
    """
    report = ImportReport(importer=importer, source=reader.describe(), source_sha256=source_sha256)
    prov = provenance_block(importer, reader.describe(), sha256=source_sha256)
    header_note = (
        "Generated by rsg.knowledge.importers ({imp}); do not edit by hand. Re-run the importer instead.\n"
        "Derived numbers only (docs/LICENSING.md): no raw data-pack JSON is stored."
    ).format(imp=importer)

    # tags --------------------------------------------------------------------------------------------
    tags = resolve_item_tags(reader)
    tag_drafts = [
        FactDraft(
            id=tag_fact_id(t),
            title=f"Item tag {t} (members, nested tags resolved)",
            value=list(members),
            source_url=f"{MCMETA_URL}/tags/items/{bare(t)}.json",
            status=FactStatus.CALCULATED,
        )
        for t, members in sorted(tags.items())
    ]
    staged = [writer.stage("tags.yaml", tag_drafts, header="Item tags of the 1.16.1 data pack.\n" + header_note, provenance=prov)]

    # recipes -----------------------------------------------------------------------------------------
    unlocks = parse_recipe_unlocks(reader)
    recipes: dict[str, RecipeValue] = {}
    for stem in reader.list(RECIPES):
        raw = reader.read(RECIPES, stem)
        try:
            value = normalize_recipe(raw, unlocks.get(ns(stem)))
        except (KeyError, ValueError) as exc:
            report.skipped.append(f"recipe {stem}: {exc}")
            continue
        if value is not None:
            recipes[stem] = value
    keep = recipe_closure(recipes, tags, roots)
    recipe_drafts = [
        FactDraft(
            id=recipe_fact_id(stem),
            title=_recipe_title(stem, recipes[stem]),
            value=recipes[stem].model_dump(mode="json"),
            source_url=f"{MCMETA_URL}/recipes/{stem}.json",
            status=FactStatus.CALCULATED,
        )
        for stem in sorted(keep)
    ]
    missing_roots = [r for r in roots if not any(recipes[s].result == ns(r) for s in keep)]
    report.skipped += [f"root {r}: no supported recipe in the pack" for r in missing_roots]
    staged.append(
        writer.stage("recipes.yaml", recipe_drafts, header="Route recipe closure of the 1.16.1 data pack.\n" + header_note, provenance=prov)
    )

    # loot summaries ------------------------------------------------------------------------------------
    available = set(reader.list(LOOT_TABLES))
    loot_drafts: list[FactDraft] = []
    summaries: dict[str, LootSummaryValue] = {}
    for table in loot_tables:
        if table not in available:
            report.skipped.append(f"loot table {table}: not in the pack")
            continue
        s = summarize_loot_table(table, reader.read(LOOT_TABLES, table))
        summaries[table] = s
        loot_drafts.append(
            FactDraft(
                id=loot_fact_id(table),
                title=f"Loot summary {table}: P(at least one) and mean per item",
                value=s.model_dump(mode="json"),
                source_url=f"{MCMETA_URL}/loot_tables/{table}.json",
                status=FactStatus.CALCULATED,
                notes="Closed form, luck 0, no looting." + (f" Ignored: {', '.join(s.unsupported)}." if s.unsupported else ""),
            )
        )
    staged.append(
        writer.stage("loot_summary.yaml", loot_drafts, header="Per-item loot summaries of route tables.\n" + header_note, provenance=prov)
    )
    report.cross_checks += cross_check_datapack(summaries, recipes, core_facts or FactBase.load_core())
    return commit_import(report, writer, staged, accept_mismatches=accept_mismatches)


def fingerprint_problems(reader: DataPackReader, core: FactBase) -> list[str]:
    """Version fingerprint of a 1.16.1 data pack (for a checkout without ``version.json``).

    1.16.1: the piglin barter table's total weight equals ``barter.total_weight`` (1.16.2
    changed the table) and there is no ``entities/piglin_brute`` loot table (added in 1.16.2).
    An empty list means the pack looks like 1.16.1; a missing barter table cannot be
    fingerprinted and is reported as a problem.
    """
    problems: list[str] = []
    tables = set(reader.list(LOOT_TABLES))
    if "entities/piglin_brute" in tables:
        problems.append("entities/piglin_brute loot table present (added after 1.16.1)")
    if "gameplay/piglin_bartering" not in tables:
        problems.append("no gameplay/piglin_bartering loot table to fingerprint")
    elif "barter.total_weight" in core:
        raw = reader.read(LOOT_TABLES, "gameplay/piglin_bartering")
        total = sum(float(e.get("weight", 1)) for pool in raw.get("pools", []) or [] for e in pool.get("entries", []) or [])
        if abs(total - core.num("barter.total_weight")) > 1e-9:
            problems.append(f"barter table total weight {total:g} != 1.16.1 core barter.total_weight {core.num('barter.total_weight'):g}")
    return problems


def cross_check_datapack(
    summaries: Mapping[str, LootSummaryValue], recipes: Mapping[str, RecipeValue], core: FactBase
) -> list[str]:
    """Compare imported numbers with the core facts; mismatches are reported, never auto-fixed."""
    out: list[str] = []
    barter = summaries.get("gameplay/piglin_bartering")
    if barter is not None and "minecraft:ender_pearl" in barter.items and "barter.pearl.weight" in core:
        lo, hi = core.value("barter.pearl.count_range").value  # type: ignore[misc]
        expected = core.num("barter.pearl.weight") / core.num("barter.total_weight") * (lo + hi) / 2.0
        got = barter.items["minecraft:ender_pearl"].mean
        if abs(got - expected) > 1e-6:
            out.append(f"pearls per barter {got:.6f} != core facts {expected:.6f}")
    for table, item, fact in (
        ("entities/blaze", "minecraft:blaze_rod", "blaze.rod_drop_chance"),
        ("entities/enderman", "minecraft:ender_pearl", "enderman.pearl_drop_chance"),
    ):
        s = summaries.get(table)
        if s is not None and item in s.items and fact in core:
            if abs(s.items[item].p_any - core.num(fact)) > 1e-6:
                out.append(f"{table} {item} P={s.items[item].p_any:.4f} != core {fact}={core.num(fact)}")
    if "kit.iron_ingots" in core:
        iron = 0
        for stem in ("bucket", "flint_and_steel", "iron_pickaxe", "shield"):
            r = recipes.get(stem)
            if r is None:
                out.append(f"recipe {stem} missing for the kit.iron_ingots cross-check")
                continue
            iron += sum(i.count for i in r.ingredients if "minecraft:iron_ingot" in i.any_of)
        if iron and iron != int(core.num("kit.iron_ingots")):
            out.append(f"kit iron from recipes {iron} != core kit.iron_ingots {core.num('kit.iron_ingots')}")
    return out
