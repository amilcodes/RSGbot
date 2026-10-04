"""Chest-loot simulation over 1.16.1 loot-table JSON (``GameDataSource``).

The engine implements the subset of the 1.16 loot-table format that chest and mob tables
use: pools with constant / uniform / binomial ``rolls`` (``bonus_rolls`` only matter with
luck, which a run never has), weighted entries (``item``, ``empty``, nested
``loot_table``, and the composites ``alternatives`` / ``group`` / ``sequence``),
``set_count`` / ``limit_count`` / ``looting_enchant`` / ``furnace_smelt`` functions
(count-neutral functions such as ``enchant_randomly`` or ``exploration_map`` are accepted
and ignored) and the conditions ``random_chance``, ``random_chance_with_looting``,
``killed_by_player``, ``entity_properties`` (on-fire flag only), ``inverted``,
``alternative`` and ``survives_explosion``. Anything else raises
:class:`UnsupportedLootFeature` instead of being silently mis-simulated.

Mojang's tables are never vendored: at run time they come from the user's client jar
(:class:`rsg.core.assets.JarAssetSource`, ``paths.client_jar_path``). Without it the
simulation calculators raise ``NotConfigured``; :func:`loot_scenario` then falls back to the
researchers' calculated facts (``loot.iron_7plus``, ``loot.ruined_portal``) and labels the
result ``method="lookup"``. Engine tests use synthetic tables; the real-table figures
(village weaponsmith + golem 31%, shipwreck treasure 61%, buried treasure 74%, both 97%;
ruined portal lighter 73%, gold armour piece 61%) are ``untested_integration`` tests.
"""

import math
from collections import Counter
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Mapping

import numpy as np
from pydantic import Field

from rsg.core.assets import GameDataSource
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import CalcResult, FactBase

from .base import DEFAULT_SEED, FactReader, calculator


class UnsupportedLootFeature(ValueError):
    """The table uses a loot-table feature this engine does not simulate."""


IGNORED_FUNCTIONS = frozenset(
    {
        "enchant_randomly",
        "enchant_with_levels",
        "set_damage",
        "set_nbt",
        "set_name",
        "set_lore",
        "set_stew_effect",
        "exploration_map",
        "copy_name",
        "copy_nbt",
        "copy_state",
        "set_contents",
        "set_attributes",
        "explosion_decay",
        "apply_bonus",  # only with a tool context (block loot), never for chests
        "fill_player_head",
    }
)

SMELT_RESULTS: dict[str, str] = {
    "cod": "cooked_cod",
    "salmon": "cooked_salmon",
    "beef": "cooked_beef",
    "porkchop": "cooked_porkchop",
    "chicken": "cooked_chicken",
    "mutton": "cooked_mutton",
    "rabbit": "cooked_rabbit",
    "potato": "baked_potato",
}


def _bare(name: str) -> str:
    return name.split(":", 1)[1] if ":" in name else name


@dataclass(frozen=True)
class LootContext:
    """What the loot conditions may ask about (chests: defaults)."""

    killed_by_player: bool = True
    looting: int = 0
    on_fire: bool = False


def _int_range(spec: Any, rng: np.random.Generator) -> int:
    """1.16 number providers: constant, {min, max} uniform (inclusive ints), binomial."""
    if isinstance(spec, bool):
        raise UnsupportedLootFeature(f"bad number provider {spec!r}")
    if isinstance(spec, (int, float)):
        return int(math.floor(spec))
    if isinstance(spec, dict):
        kind = _bare(str(spec.get("type", "uniform")))
        if kind == "uniform":
            lo, hi = math.floor(float(spec["min"])), math.floor(float(spec["max"]))
            return lo if lo >= hi else int(rng.integers(lo, hi + 1))
        if kind == "binomial":
            return int(rng.binomial(int(spec["n"]), float(spec["p"])))
        if kind == "constant":
            return int(math.floor(float(spec["value"])))
    raise UnsupportedLootFeature(f"unsupported number provider {spec!r}")


def _mean_range(spec: Any) -> float:
    if isinstance(spec, (int, float)) and not isinstance(spec, bool):
        return float(math.floor(spec))
    kind = _bare(str(spec.get("type", "uniform")))
    if kind == "uniform":
        lo, hi = math.floor(float(spec["min"])), math.floor(float(spec["max"]))
        return float(lo) if lo >= hi else (lo + hi) / 2.0
    if kind == "binomial":
        return float(spec["n"]) * float(spec["p"])
    if kind == "constant":
        return float(math.floor(float(spec["value"])))
    raise UnsupportedLootFeature(f"unsupported number provider {spec!r}")


class LootEngine:
    """Rolls loot tables from a :class:`GameDataSource` (or an in-memory mapping)."""

    def __init__(self, source: GameDataSource | Mapping[str, dict[str, Any]], *, context: LootContext | None = None) -> None:
        self._source = source
        self.context = context or LootContext()
        self._cache: dict[str, dict[str, Any]] = {}

    def table(self, path: str) -> dict[str, Any]:
        key = _bare(path)
        if key not in self._cache:
            if isinstance(self._source, Mapping):
                if key not in self._source:
                    raise KeyError(f"loot table {key!r} not in the synthetic source")
                self._cache[key] = self._source[key]
            else:
                self._cache[key] = self._source.loot_table(key)
        return self._cache[key]

    # -- conditions --------------------------------------------------------------------------------
    def _condition(self, cond: dict[str, Any], rng: np.random.Generator) -> bool:
        kind = _bare(str(cond.get("condition", "")))
        ctx = self.context
        if kind == "random_chance":
            return bool(rng.random() < float(cond["chance"]))
        if kind == "random_chance_with_looting":
            return bool(rng.random() < float(cond["chance"]) + ctx.looting * float(cond.get("looting_multiplier", 0.0)))
        if kind == "killed_by_player":
            return ctx.killed_by_player != bool(cond.get("inverse", False))
        if kind == "survives_explosion":
            return True
        if kind == "inverted":
            return not self._condition(cond["term"], rng)
        if kind == "alternative":
            return any(self._condition(t, rng) for t in cond["terms"])
        if kind == "entity_properties":
            pred = cond.get("predicate", {})
            flags = pred.get("flags", {}) if isinstance(pred, dict) else {}
            if set(pred) - {"flags"} or set(flags) - {"is_on_fire"}:
                raise UnsupportedLootFeature(f"entity_properties predicate {pred!r}")
            return ctx.on_fire == bool(flags.get("is_on_fire", ctx.on_fire))
        raise UnsupportedLootFeature(f"loot condition {kind!r}")

    def _passes(self, node: dict[str, Any], rng: np.random.Generator) -> bool:
        return all(self._condition(c, rng) for c in node.get("conditions", ()))

    # -- entries -----------------------------------------------------------------------------------
    def _expand(self, entry: dict[str, Any], rng: np.random.Generator) -> list[dict[str, Any]]:
        """Leaf choices an entry contributes to the weighted draw (composites expand children)."""
        kind = _bare(str(entry.get("type", "item")))
        if not self._passes(entry, rng):
            return []
        if kind in ("item", "empty", "loot_table"):
            return [entry]
        children = entry.get("children", [])
        if kind == "alternatives":
            for child in children:
                got = self._expand(child, rng)
                if got:
                    return got
            return []
        if kind == "group":
            return [leaf for child in children for leaf in self._expand(child, rng)]
        if kind == "sequence":
            out: list[dict[str, Any]] = []
            for child in children:
                got = self._expand(child, rng)
                if not got:
                    break
                out += got
            return out
        raise UnsupportedLootFeature(f"loot entry type {kind!r}")

    def _apply_functions(self, item: str, functions: list[dict[str, Any]], rng: np.random.Generator) -> tuple[str, int]:
        count = 1
        for fn in functions:
            name = _bare(str(fn.get("function", "")))
            if not self._passes(fn, rng):
                continue
            if name == "set_count":
                count = _int_range(fn["count"], rng)
            elif name == "limit_count":
                lim = fn["limit"]
                if isinstance(lim, dict):
                    if "min" in lim:
                        count = max(count, int(math.floor(float(lim["min"]))))
                    if "max" in lim:
                        count = min(count, int(math.floor(float(lim["max"]))))
                else:
                    count = min(count, int(lim))
            elif name == "looting_enchant":
                if self.context.looting > 0:
                    count += sum(_int_range(fn["count"], rng) for _ in range(self.context.looting))
                    if "limit" in fn and int(fn["limit"]) > 0:
                        count = min(count, int(fn["limit"]))
            elif name == "furnace_smelt":
                item = SMELT_RESULTS.get(item, item)
            elif name in IGNORED_FUNCTIONS:
                continue
            else:
                raise UnsupportedLootFeature(f"loot function {name!r}")
        return item, max(0, count)

    def _generate_entry(self, entry: dict[str, Any], rng: np.random.Generator, out: Counter[str], depth: int) -> None:
        kind = _bare(str(entry.get("type", "item")))
        if kind == "empty":
            return
        if kind == "loot_table":
            self._roll_table(self.table(str(entry["name"])), rng, out, depth + 1)
            return
        item, n = self._apply_functions(_bare(str(entry["name"])), list(entry.get("functions", [])), rng)
        if n > 0:
            out[item] += n

    def _roll_table(self, table: dict[str, Any], rng: np.random.Generator, out: Counter[str], depth: int = 0) -> None:
        if depth > 16:
            raise UnsupportedLootFeature("loot_table nesting deeper than 16")
        if table.get("functions"):
            raise UnsupportedLootFeature("table-level functions")
        for pool in table.get("pools", []):
            if not self._passes(pool, rng):
                continue
            if pool.get("functions"):
                raise UnsupportedLootFeature("pool-level functions")
            for _ in range(_int_range(pool.get("rolls", 1), rng)):
                choices = [c for e in pool.get("entries", []) for c in self._expand(e, rng)]
                weights = np.array([max(int(c.get("weight", 1)), 0) for c in choices], dtype=float)
                if not choices or weights.sum() <= 0:
                    continue
                pick = choices[int(rng.choice(len(choices), p=weights / weights.sum()))]
                self._generate_entry(pick, rng, out, depth)

    def roll(self, path: str, rng: np.random.Generator) -> Counter[str]:
        """One opening of the table at ``path`` (e.g. ``chests/buried_treasure``)."""
        out: Counter[str] = Counter()
        self._roll_table(self.table(path), rng, out)
        return out

    def expected_rolls(self, path: str) -> float:
        """Mean number of pool rolls of a table (diagnostic)."""
        return sum(_mean_range(p.get("rolls", 1)) for p in self.table(path).get("pools", []))


def simulate_counts(
    engine: LootEngine,
    tables: list[str],
    groups: dict[str, list[str]],
    trials: int,
    rng: np.random.Generator,
    extra_uniform: dict[str, tuple[int, int]] | None = None,
) -> dict[str, np.ndarray]:
    """Per-trial total count of each group (sum of its items) over opening every table once."""
    counts = {g: np.zeros(trials, dtype=np.int64) for g in groups}
    members = {g: {_bare(i) for i in items} for g, items in groups.items()}
    for t in range(trials):
        bag: Counter[str] = Counter()
        for path in tables:
            bag.update(engine.roll(path, rng))
        if extra_uniform:
            for item, (lo, hi) in extra_uniform.items():
                bag[_bare(item)] += int(rng.integers(lo, hi + 1))
        for g, items in members.items():
            counts[g][t] = sum(bag[i] for i in items)
    return counts


def _not_configured() -> NotConfigured:
    return NotConfigured(
        "calculators.loot",
        "set paths.client_jar_path to your own Minecraft 1.16.1 client jar so loot tables can be read",
        env_var="RSG__PATHS__CLIENT_JAR_PATH",
        config_key="paths.client_jar_path",
        doc="docs/ENABLING.md#client-jar",
    )


@calculator(
    "loot_simulate",
    "Simulate opening 1.16.1 loot tables (e.g. chests/buried_treasure) from the user's client jar: per item-group "
    "mean, P(any) and P(>= threshold). Needs the client jar (NotConfigured otherwise).",
    context_params=("data",),
)
def loot_simulate(
    facts: FactBase,
    *,
    tables: Annotated[list[str], Field(min_length=1, max_length=8, description="Loot table paths opened once each per trial.")],
    groups: Annotated[dict[str, list[str]], Field(description="Group name -> item ids summed, e.g. {'iron': ['iron_ingot']}.")],
    at_least: Annotated[dict[str, int], Field(description="Group -> threshold for P(count >= threshold).")] = {},  # noqa: B006
    extra_uniform: Annotated[dict[str, tuple[int, int]], Field(description="Extra item -> (min, max) uniform drop added per trial.")] = {},  # noqa: B006
    trials: Annotated[int, Field(ge=100, le=200_000, description="Simulated openings.")] = 20000,
    seed: Annotated[int, Field(description="RNG seed (recorded).")] = DEFAULT_SEED,
    data: GameDataSource | Mapping[str, dict[str, Any]] | None = None,
) -> CalcResult:
    r = FactReader(facts)
    if data is None:
        raise _not_configured()
    unknown = set(at_least) - set(groups)
    if unknown:
        raise ValueError(f"at_least names unknown groups {sorted(unknown)}")
    r.value("loot.chest_odds_source")
    engine = LootEngine(data)
    rng = np.random.default_rng(seed)
    counts = simulate_counts(engine, tables, groups, trials, rng, extra_uniform)
    value: dict[str, Any] = {"tables": tables, "groups": {}}
    for g, c in counts.items():
        row: dict[str, Any] = {"mean": float(c.mean()), "p_any": float((c > 0).mean())}
        if g in at_least:
            row["threshold"] = at_least[g]
            row["p_at_least"] = float((c >= at_least[g]).mean())
        value["groups"][g] = row
    return r.result(value, "monte_carlo", samples=trials, seed=seed)


Scenario = Literal[
    "iron7_village_weaponsmith_plus_golem",
    "iron7_shipwreck_treasure",
    "iron7_buried_treasure",
    "iron7_shipwreck_and_buried",
    "ruined_portal_lighter",
    "ruined_portal_gold_armour",
]

IRON = ["iron_ingot"]
LIGHTER = ["flint_and_steel", "fire_charge"]
GOLD_ARMOUR = ["golden_helmet", "golden_chestplate", "golden_leggings", "golden_boots"]

SCENARIOS: dict[str, dict[str, Any]] = {
    "iron7_village_weaponsmith_plus_golem": {
        "tables": ["chests/village/village_weaponsmith"],
        "items": IRON,
        "threshold": 7,
        "golem": True,
        "fact": ("loot.iron_7plus", "village_weaponsmith_plus_golem"),
    },
    "iron7_shipwreck_treasure": {"tables": ["chests/shipwreck_treasure"], "items": IRON, "threshold": 7, "fact": ("loot.iron_7plus", "shipwreck_treasure")},
    "iron7_buried_treasure": {"tables": ["chests/buried_treasure"], "items": IRON, "threshold": 7, "fact": ("loot.iron_7plus", "buried_treasure")},
    "iron7_shipwreck_and_buried": {
        "tables": ["chests/shipwreck_treasure", "chests/buried_treasure"],
        "items": IRON,
        "threshold": 7,
        "fact": ("loot.iron_7plus", "shipwreck_and_buried"),
    },
    "ruined_portal_lighter": {"tables": ["chests/ruined_portal"], "items": LIGHTER, "threshold": 1, "fact": ("loot.ruined_portal", "flint_and_steel_or_fire_charge")},
    "ruined_portal_gold_armour": {"tables": ["chests/ruined_portal"], "items": GOLD_ARMOUR, "threshold": 1, "fact": ("loot.ruined_portal", "gold_armour_piece")},
}
"""Playbook loot questions: which tables, which items, which threshold, which fact holds the researchers' answer."""


@calculator(
    "loot_scenario",
    "Probability of a playbook loot outcome: 7+ iron from a village weaponsmith plus the golem, a shipwreck treasure "
    "chest, buried treasure or both; a lighter or a gold armour piece from a ruined portal chest. Simulated from the "
    "client jar's 1.16.1 tables when configured, otherwise the researchers' calculated fact (method 'lookup').",
    context_params=("data",),
)
def loot_scenario(
    facts: FactBase,
    *,
    scenario: Annotated[Scenario, Field(description="Named playbook loot question.")],
    trials: Annotated[int, Field(ge=100, le=200_000, description="Simulated openings (jar only).")] = 20000,
    seed: Annotated[int, Field(description="RNG seed (jar only; recorded).")] = DEFAULT_SEED,
    data: GameDataSource | Mapping[str, dict[str, Any]] | None = None,
) -> CalcResult:
    r = FactReader(facts)
    spec = SCENARIOS[scenario]
    fact_id, key = spec["fact"]
    if data is None:
        table = r.mapping(fact_id)
        value = {"scenario": scenario, "probability": float(table[key]), "threshold": spec["threshold"], "simulated": False}
        return r.result(value, "lookup", notes="client jar not configured: researchers' calculated fact, not a fresh simulation")
    r.value("loot.chest_odds_source")
    extra: dict[str, tuple[int, int]] = {}
    if spec.get("golem"):
        lo, hi = r.pair("golem.iron_drop_range")
        extra["iron_ingot"] = (int(lo), int(hi))
    engine = LootEngine(data)
    rng = np.random.default_rng(seed)
    counts = simulate_counts(engine, list(spec["tables"]), {"target": list(spec["items"])}, trials, rng, extra)["target"]
    p = float((counts >= spec["threshold"]).mean())
    reference = r.mapping(fact_id)[key]
    value = {
        "scenario": scenario,
        "probability": p,
        "threshold": spec["threshold"],
        "simulated": True,
        "mean_count": float(counts.mean()),
        "fact_reference": float(reference),
    }
    return r.result(value, "monte_carlo", samples=trials, seed=seed)
