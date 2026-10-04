"""Piglin bartering under the 1.16.1 loot table (facts ``barter.*``).

Each gold ingot given to an adult piglin draws one entry of the 1.16.1 barter table
(total weight 423; ender pearls 4-8 at weight 20, which is about seven times the 1.16.2+
yield). Pearls arrive in rare lumps, so the median hides the risk.

The quantities the playbook needs are computed EXACTLY by dynamic programming over the
capped item counts (each ingot is an independent draw), not by simulation:

* ingots needed for a target (12 pearls: median 44, 90% 96-97, 95% 116);
* the probability of reaching a target from a gold budget (16 blocks -> 98% for 12 pearls);
* fire resistance within n ingots (the closed form 1 - (1 - 20/423)^n);
* expected yields (about 75 string per 100 ingots), barter time and pearls from bartering
  combined with enderman kills.

A seeded Monte Carlo (:func:`barter_monte_carlo`) reproduces the researchers' simulation
method and cross-checks the exact numbers in the tests. Baby piglins
(``piglin.baby_fraction``) take gold and return nothing; ``include_baby_loss`` models ingots
fed to an unsorted crowd.

The fact table is the one thing in the pearl route that differs most between 1.16.1 and
1.16.2+ (pearls 20/423 vs 10/459). :func:`verify_barter_table` compares it with the
``gameplay/piglin_bartering`` table of the user's own client jar when one is configured;
the toolbox runs it before any barter tool and in its availability report.

Inputs are bounded (``MAX_INGOTS``, ``MAX_TARGET_COUNT``, ``MAX_DP_STATES``) so a tool call
cannot run an unbounded loop or allocate an unbounded state; probabilities are clamped to
[0, 1] against floating-point drift.
"""

import json
import math
from dataclasses import dataclass
from typing import Annotated, Any, Mapping

import numpy as np
from pydantic import Field

from rsg.core.knowledge import CalcResult, FactBase

from rsg.core.assets import GameDataSource
from rsg.core.availability import untested

from .base import DEFAULT_SEED, CalculatorDataError, FactReader, calculator, clamp_probability, quantile_from_cdf
from .kills import binomial_pmf

ITEM_GROUPS: dict[str, tuple[str, ...]] = {
    "fire_resistance": ("potion_fire_resistance", "splash_potion_fire_resistance"),
}
"""Virtual target names covering several table entries (either fire resistance potion)."""

DEFAULT_QUANTILES = (0.5, 0.9, 0.95)
_DP_EPS = 1e-9
MAX_INGOTS = 20_000
"""Largest ingot budget a tool call may evaluate (about 2,200 gold blocks; far beyond any run)."""
MAX_TARGET_COUNT = 2_000
"""Largest count per barter target."""
MAX_DP_STATES = 250_000
"""Largest joint DP state (product of target counts + 1); joint targets beyond it are refused."""
MAX_KILLS = 10_000
MC_CHUNK_TRIALS = 50_000
"""The Monte Carlo runs at most this many sequences at once (bounded memory)."""
BARTER_TABLE_PATH = "gameplay/piglin_bartering"


@dataclass(frozen=True)
class BarterEntry:
    item: str
    weight: int
    min_count: int
    max_count: int

    @property
    def mean_count(self) -> float:
        return (self.min_count + self.max_count) / 2.0


def _bare(item: str) -> str:
    return item.split(":", 1)[1] if ":" in item else item


def barter_entries(reader: FactReader) -> list[BarterEntry]:
    """The 1.16.1 table from the fact base, cross-checked against the per-entry facts."""
    table = reader.mapping("barter.table_1_16_1")
    entries = []
    for item, spec in table.items():
        if not isinstance(spec, (list, tuple)) or len(spec) != 3:
            raise CalculatorDataError(f"barter.table_1_16_1[{item!r}] must be [weight, min, max], got {spec!r}")
        w, lo, hi = (int(x) for x in spec)
        if w <= 0 or lo < 0 or hi < lo:
            raise CalculatorDataError(f"barter.table_1_16_1[{item!r}] is malformed: {spec!r}")
        entries.append(BarterEntry(_bare(item), w, lo, hi))
    by_item = {e.item: e for e in entries}
    total = sum(e.weight for e in entries)
    problems = []
    if total != int(reader.num("barter.total_weight")):
        problems.append(f"table weights sum to {total}, barter.total_weight says {reader.num('barter.total_weight')}")
    for item, weight_id, range_id in (
        ("ender_pearl", "barter.pearl.weight", "barter.pearl.count_range"),
        ("string", "barter.string.weight", "barter.string.count_range"),
        ("obsidian", "barter.obsidian.weight", None),
    ):
        e = by_item.get(item)
        if e is None:
            problems.append(f"barter table lacks {item}")
            continue
        if e.weight != int(reader.num(weight_id)):
            problems.append(f"{item} weight {e.weight} disagrees with {weight_id}")
        if range_id is not None and (e.min_count, e.max_count) != tuple(int(x) for x in reader.pair(range_id)):
            problems.append(f"{item} count range disagrees with {range_id}")
    fr = sum(by_item[i].weight for i in ITEM_GROUPS["fire_resistance"] if i in by_item)
    if fr != int(reader.num("barter.fire_res_any.weight")):
        problems.append(f"fire resistance weights sum to {fr}, barter.fire_res_any.weight disagrees")
    if problems:
        raise CalculatorDataError("inconsistent barter facts: " + "; ".join(problems))
    return entries


def _resolve_targets(entries: list[BarterEntry], targets: dict[str, int]) -> list[tuple[str, frozenset[str], int]]:
    """Map target names to the table entries they count. Returns (name, items, count)."""
    if not targets:
        raise ValueError("at least one target item is required")
    known = {e.item for e in entries}
    out: list[tuple[str, frozenset[str], int]] = []
    claimed: set[str] = set()
    for raw, count in targets.items():
        name = _bare(raw)
        items = frozenset(ITEM_GROUPS.get(name, (name,)))
        if not items <= known:
            raise ValueError(f"unknown barter item {raw!r}; known: {sorted(known | set(ITEM_GROUPS))}")
        if items & claimed:
            raise ValueError(f"target {raw!r} overlaps another target")
        if int(count) < 1:
            raise ValueError(f"target count for {raw!r} must be >= 1")
        if int(count) > MAX_TARGET_COUNT:
            raise ValueError(f"target count for {raw!r} exceeds {MAX_TARGET_COUNT}")
        claimed |= items
        out.append((name, items, int(count)))
    states = math.prod(t + 1 for _, _, t in out)
    if states > MAX_DP_STATES:
        raise ValueError(f"joint target too large for the exact calculation ({states} states > {MAX_DP_STATES}); split it")
    return out


# --- cross-check against the user's jar ---------------------------------------------------------------------------


def _jar_entry_key(entry: Mapping[str, Any]) -> str:
    """The fact-table key for one jar loot entry (``potion`` + fire resistance NBT -> ``potion_fire_resistance``)."""
    name = _bare(str(entry.get("name", "")))
    functions = entry.get("functions", []) or []
    blob = json.dumps(functions)
    if "soul_speed" in blob:
        return ("enchanted_book" if name == "book" else name) + "_soul_speed"
    if "fire_resistance" in blob:
        return f"{name}_fire_resistance"
    return name


def _jar_entry_count(entry: Mapping[str, Any]) -> tuple[int, int]:
    for fn in entry.get("functions", []) or []:
        if _bare(str(fn.get("function", ""))) == "set_count":
            c = fn.get("count")
            if isinstance(c, (int, float)):
                return int(c), int(c)
            if isinstance(c, Mapping) and "min" in c and "max" in c:
                return int(c["min"]), int(c["max"])
            raise CalculatorDataError(f"unsupported set_count in the jar's barter table: {fn!r}")
    return 1, 1


def jar_barter_table(data: GameDataSource | Mapping[str, Any]) -> dict[str, tuple[int, int, int]]:
    """The jar's barter table as ``{key: (weight, min, max)}`` in the fact table's keys."""
    raw = data[BARTER_TABLE_PATH] if isinstance(data, Mapping) else data.loot_table(BARTER_TABLE_PATH)
    pools = raw.get("pools", [])
    if len(pools) != 1:
        raise CalculatorDataError(f"expected one pool in {BARTER_TABLE_PATH}, found {len(pools)}")
    out: dict[str, tuple[int, int, int]] = {}
    for e in pools[0].get("entries", []):
        key = _jar_entry_key(e)
        lo, hi = _jar_entry_count(e)
        out[key] = (int(e.get("weight", 1)), lo, hi)
    return out


@untested("the jar table format is modelled from the 1.16 data pack; run against the user's own 1.16.1 client jar")
def verify_barter_table(reader: FactReader, data: GameDataSource | Mapping[str, Any]) -> list[str]:
    """Differences between ``barter.table_1_16_1`` and the jar's ``gameplay/piglin_bartering``.

    An empty list means they agree. A missing table or an unsupported entry raises
    :class:`CalculatorDataError` (the check could not be made).
    """
    try:
        jar = jar_barter_table(data)
    except KeyError as exc:
        raise CalculatorDataError(f"{BARTER_TABLE_PATH} not found in the game data: {exc}") from exc
    facts = {e.item: (e.weight, e.min_count, e.max_count) for e in barter_entries(reader)}
    diffs = []
    for key in sorted(set(facts) | set(jar)):
        f, j = facts.get(key), jar.get(key)
        if f != j:
            diffs.append(f"{key}: fact {list(f) if f else None} vs jar {list(j) if j else None}")
    return diffs


def _dimension_kernels(entries: list[BarterEntry], resolved: list[tuple[str, frozenset[str], int]]) -> tuple[list[np.ndarray], float]:
    """Per target dimension, the per-ingot probability of adding c items (index c); and P(no target item)."""
    total = float(sum(e.weight for e in entries))
    kernels: list[np.ndarray] = []
    p_other = 1.0
    for _, items, _ in resolved:
        hi = max(e.max_count for e in entries if e.item in items)
        k = np.zeros(hi + 1)
        for e in entries:
            if e.item in items:
                p = e.weight / total
                k[e.min_count : e.max_count + 1] += p / (e.max_count - e.min_count + 1)
                p_other -= p
        kernels.append(k)
    return kernels, p_other


def _shift_add(dst: np.ndarray, src: np.ndarray, axis: int, c: int, weight: float) -> None:
    """dst[..., min(k + c, cap), ...] += weight * src[..., k, ...] along ``axis``."""
    s = np.moveaxis(src, axis, 0)
    d = np.moveaxis(dst, axis, 0)
    cap = s.shape[0] - 1
    if c <= 0:
        d += weight * s
        return
    if c < cap:
        d[c:cap] += weight * s[0 : cap - c]
    d[cap] += weight * s[max(cap - c, 0) :].sum(axis=0)


def _step(state: np.ndarray, kernels: list[np.ndarray], p_other: float, waste: float) -> np.ndarray:
    new = (waste + (1.0 - waste) * p_other) * state
    for axis, k in enumerate(kernels):
        for c in np.nonzero(k)[0]:
            _shift_add(new, state, axis, int(c), (1.0 - waste) * float(k[c]))
    return new


def _success_cdf(
    entries: list[BarterEntry],
    resolved: list[tuple[str, frozenset[str], int]],
    *,
    waste: float,
    max_ingots: int,
    until: float = 1.0 - _DP_EPS,
) -> np.ndarray:
    """cdf[n-1] = P(every target met within n ingots), for n = 1.. (stops early once >= until)."""
    kernels, p_other = _dimension_kernels(entries, resolved)
    state = np.zeros(tuple(t + 1 for _, _, t in resolved))
    state[(0,) * len(resolved)] = 1.0
    corner = tuple(t for _, _, t in resolved)
    cdf: list[float] = []
    for _ in range(max_ingots):
        state = _step(state, kernels, p_other, waste)
        cdf.append(clamp_probability(state[corner]))
        if cdf[-1] >= until:
            break
    return np.asarray(cdf)


def _count_distribution(entries: list[BarterEntry], items: frozenset[str], cap: int, ingots: int, waste: float) -> np.ndarray:
    """P(count == k) for k < cap and P(count >= cap) at index cap, after ``ingots`` ingots."""
    kernels, p_other = _dimension_kernels(entries, [("x", items, cap)])
    state = np.zeros(cap + 1)
    state[0] = 1.0
    for _ in range(ingots):
        state = _step(state, kernels, p_other, waste)
    return np.clip(state, 0.0, 1.0)


def _waste(reader: FactReader, include_baby_loss: bool) -> float:
    return reader.num("piglin.baby_fraction") if include_baby_loss else 0.0


def _ingot_budget(reader: FactReader, ingots: int | None, gold_blocks: int | None) -> int:
    if ingots is None and gold_blocks is None:
        raise ValueError("give ingots, gold_blocks or both")
    total = int(ingots or 0)
    if gold_blocks:
        total += int(gold_blocks) * int(reader.pending_num("recipe.gold_block_ingots"))
    if total < 0:
        raise ValueError("the ingot budget cannot be negative")
    if total > MAX_INGOTS:
        raise ValueError(f"the ingot budget {total} exceeds {MAX_INGOTS}")
    return total


TargetsArg = Annotated[
    dict[str, Annotated[int, Field(ge=1, le=MAX_TARGET_COUNT)]],
    Field(
        description="Minimum counts to reach, e.g. {'ender_pearl': 14, 'fire_resistance': 1}. Item names are 1.16.1 "
        "barter-table ids (ender_pearl, string, obsidian, crying_obsidian, fire_charge, ...) or the group "
        "'fire_resistance' (either potion).",
    ),
]
BabyArg = Annotated[
    bool, Field(description="Assume a {{piglin.baby_fraction}} share of ingots goes to baby piglins and is lost (unsorted crowd).")
]


@calculator(
    "barter_ingots_for_target",
    "Exact ingots needed to reach a barter target under the 1.16.1 table: quantiles (median, 90%, 95% by default), "
    "mean, and the equivalent gold blocks. Use this instead of recalled numbers for pearl/obsidian/fire-resistance plans.",
)
def barter_ingots_for_target(
    facts: FactBase,
    *,
    targets: TargetsArg = {"ender_pearl": 12},  # noqa: B006 - copied by pydantic / never mutated
    quantiles: Annotated[list[float], Field(description="Probabilities in (0, 1) for which to report ingot counts.")] = list(DEFAULT_QUANTILES),  # noqa: B006
    include_baby_loss: BabyArg = False,
    max_ingots: Annotated[int, Field(ge=1, le=MAX_INGOTS, description="Upper bound on ingots considered.")] = 5000,
) -> CalcResult:
    r = FactReader(facts)
    entries = barter_entries(r)
    resolved = _resolve_targets(entries, targets)
    if any(not 0.0 < q < 1.0 for q in quantiles):
        raise ValueError("quantiles must lie strictly between 0 and 1")
    cdf = _success_cdf(entries, resolved, waste=_waste(r, include_baby_loss), max_ingots=max_ingots)
    per_block = int(r.pending_num("recipe.gold_block_ingots"))
    qs = {}
    blocks = {}
    for q in quantiles:
        n = quantile_from_cdf(cdf, q)
        qs[f"{q:g}"] = n
        blocks[f"{q:g}"] = None if n is None else math.ceil(n / per_block)
    survival = 1.0 - cdf
    mean = 1.0 + float(survival.sum())  # E[N] = sum_{n>=0} P(N > n), P(N > 0) = 1
    truncated = cdf[-1] < 1.0 - 1e-6
    value = {
        "targets": {name: t for name, _, t in resolved},
        "ingot_quantiles": qs,
        "gold_block_quantiles": blocks,
        "mean_ingots": mean,
        "mean_is_lower_bound": bool(truncated),
        "include_baby_loss": include_baby_loss,
    }
    return r.result(value, "closed_form", notes="exact dynamic programme over capped counts; each ingot is an independent table draw")


@calculator(
    "barter_success_probability",
    "Exact probability that a gold budget (ingots and/or gold blocks) reaches a barter target under the 1.16.1 table.",
)
def barter_success_probability(
    facts: FactBase,
    *,
    targets: TargetsArg = {"ender_pearl": 12},  # noqa: B006
    ingots: Annotated[int | None, Field(ge=0, le=MAX_INGOTS, description="Gold ingots to barter.")] = None,
    gold_blocks: Annotated[
        int | None,
        Field(ge=0, le=MAX_INGOTS, description="Gold blocks to convert ({{recipe.gold_block_ingots}} ingots each)."),
    ] = None,
    include_baby_loss: BabyArg = False,
) -> CalcResult:
    r = FactReader(facts)
    entries = barter_entries(r)
    resolved = _resolve_targets(entries, targets)
    n = _ingot_budget(r, ingots, gold_blocks)
    p = 0.0
    if n > 0:
        # the CDF is non-decreasing, so stopping once it is within 1e-15 of 1 bounds P(n) to that tolerance
        cdf = _success_cdf(entries, resolved, waste=_waste(r, include_baby_loss), max_ingots=n, until=1.0 - 1e-15)
        p = clamp_probability(cdf[min(n, cdf.size) - 1])
    value = {"targets": {name: t for name, _, t in resolved}, "ingots": n, "probability": p, "include_baby_loss": include_baby_loss}
    return r.result(value, "closed_form", notes="exact dynamic programme")


@calculator(
    "barter_expected_yield",
    "Expected count of every 1.16.1 barter item from a number of ingots, plus the per-ingot probability of each entry.",
)
def barter_expected_yield(
    facts: FactBase,
    *,
    ingots: Annotated[int, Field(ge=0, le=1_000_000, description="Gold ingots bartered.")] = 100,
    include_baby_loss: BabyArg = False,
) -> CalcResult:
    r = FactReader(facts)
    entries = barter_entries(r)
    total = float(sum(e.weight for e in entries))
    keep = 1.0 - _waste(r, include_baby_loss)
    per_item = {e.item: ingots * keep * e.weight / total * e.mean_count for e in entries}
    per_ingot = {e.item: e.weight / total for e in entries}
    groups = {g: sum(per_item[i] for i in items) for g, items in ITEM_GROUPS.items()}
    value = {"ingots": ingots, "expected": per_item, "expected_groups": groups, "per_ingot_probability": per_ingot}
    return r.result(value, "closed_form")


@calculator(
    "barter_time",
    "Barter time in minutes for a number of ingots with k piglins trading in parallel (each examines an ingot for "
    "{{barter.examine_seconds}} s). Without a piglin count it uses the booth-throughput fact (conservative: one piglin).",
)
def barter_time(
    facts: FactBase,
    *,
    ingots: Annotated[int, Field(ge=0, le=1_000_000, description="Gold ingots to barter.")] = 100,
    piglins: Annotated[int | None, Field(ge=1, le=1000, description="Adult piglins trading in parallel.")] = None,
) -> CalcResult:
    r = FactReader(facts)
    examine_s = r.num("barter.examine_seconds")
    notes = []
    if piglins is None:
        booth = r.mapping("booth.barter_throughput")
        raw = booth.get("piglins", 1)
        piglins = int(min(raw) if isinstance(raw, (list, tuple)) else raw)
        notes.append(f"piglin count taken from booth.barter_throughput ({piglins})")
    minutes = ingots * examine_s / piglins / 60.0
    value = {"ingots": ingots, "piglins": piglins, "minutes": minutes, "minutes_per_100_ingots": 100 * examine_s / piglins / 60.0}
    return r.result(value, "closed_form", notes=notes)


@calculator(
    "pearls_combined_probability",
    "Probability of reaching a pearl target from bartering a number of ingots plus killing a number of endermen "
    "(each kill drops a pearl with the fact-base chance).",
)
def pearls_combined_probability(
    facts: FactBase,
    *,
    target: Annotated[int, Field(ge=1, le=MAX_TARGET_COUNT, description="Pearls needed.")] = 14,
    ingots: Annotated[int, Field(ge=0, le=MAX_INGOTS, description="Gold ingots bartered.")] = 0,
    enderman_kills: Annotated[int, Field(ge=0, le=MAX_KILLS, description="Endermen killed by the player.")] = 0,
    include_baby_loss: BabyArg = False,
) -> CalcResult:
    r = FactReader(facts)
    entries = barter_entries(r)
    items = frozenset({"ender_pearl"})
    barter = _count_distribution(entries, items, target, ingots, _waste(r, include_baby_loss))
    p_drop = r.num("enderman.pearl_drop_chance")
    kills = np.array([binomial_pmf(enderman_kills, k, p_drop) for k in range(enderman_kills + 1)])
    p = 0.0
    for b, pb in enumerate(barter):
        need = target - b
        p += float(pb) * (1.0 if need <= 0 else float(kills[need:].sum()))
    value = {"target": target, "ingots": ingots, "enderman_kills": enderman_kills, "probability": clamp_probability(p)}
    return r.result(value, "closed_form", notes="barter pearl distribution (exact) convolved with Binomial(kills, drop chance)")


def _mc_done_at(
    rng: np.random.Generator,
    n: int,
    probs: np.ndarray,
    lo: np.ndarray,
    hi: np.ndarray,
    dim_of: np.ndarray,
    need: np.ndarray,
    waste: float,
    max_ingots: int,
) -> np.ndarray:
    """Ingots at which each of ``n`` simulated sequences met every target (-1 = not within ``max_ingots``)."""
    dims = need.size
    counts = np.zeros((n, dims), dtype=np.int64)
    done_at = np.full(n, -1, dtype=np.int64)
    block = 64
    used = 0
    while used < max_ingots and (done_at < 0).any():
        active = np.nonzero(done_at < 0)[0]
        width = min(block, max_ingots - used)
        draws = rng.choice(probs.size, size=(active.size, width), p=probs)
        amounts = rng.integers(lo[draws], hi[draws] + 1)
        if waste > 0:
            amounts = np.where(rng.random(draws.shape) < waste, 0, amounts)
        reached = np.ones((active.size, width), dtype=bool)
        for d in range(dims):
            inc = np.where(dim_of[draws] == d, amounts, 0)
            cum = counts[active, d][:, None] + np.cumsum(inc, axis=1)
            reached &= cum >= need[d]
            counts[active, d] = cum[:, -1]
        hit = reached.any(axis=1)
        first = np.argmax(reached, axis=1)
        done_at[active[hit]] = used + first[hit] + 1
        used += width
    return done_at


@calculator(
    "barter_monte_carlo",
    "Seeded Monte Carlo of barter sequences (the researchers' method): ingot quantiles to reach a target. Prefer "
    "barter_ingots_for_target (exact); this exists to cross-check it.",
)
def barter_monte_carlo(
    facts: FactBase,
    *,
    targets: TargetsArg = {"ender_pearl": 12},  # noqa: B006
    trials: Annotated[int, Field(ge=100, le=200_000, description="Simulated barter sequences.")] = 20000,
    seed: Annotated[int, Field(description="RNG seed (recorded in the result).")] = DEFAULT_SEED,
    quantiles: Annotated[list[float], Field(description="Probabilities in (0, 1).")] = list(DEFAULT_QUANTILES),  # noqa: B006
    include_baby_loss: BabyArg = False,
    max_ingots: Annotated[int, Field(ge=1, le=MAX_INGOTS)] = 5000,
) -> CalcResult:
    r = FactReader(facts)
    entries = barter_entries(r)
    resolved = _resolve_targets(entries, targets)
    if any(not 0.0 < q < 1.0 for q in quantiles):
        raise ValueError("quantiles must lie strictly between 0 and 1")
    rng = np.random.default_rng(seed)
    waste = _waste(r, include_baby_loss)
    total = float(sum(e.weight for e in entries))
    probs = np.array([e.weight / total for e in entries])
    lo = np.array([e.min_count for e in entries])
    hi = np.array([e.max_count for e in entries])
    dim_of = np.full(len(entries), -1)
    for d, (_, items, _) in enumerate(resolved):
        for i, e in enumerate(entries):
            if e.item in items:
                dim_of[i] = d
    need = np.array([t for _, _, t in resolved])
    done_at = np.concatenate(
        [
            _mc_done_at(rng, min(MC_CHUNK_TRIALS, trials - start), probs, lo, hi, dim_of, need, waste, max_ingots)
            for start in range(0, trials, MC_CHUNK_TRIALS)
        ]
    )
    unfinished = int((done_at < 0).sum())
    # unfinished sequences need MORE than max_ingots: they sort last, so a quantile that falls among them is unknown
    ordered = np.sort(np.where(done_at > 0, done_at, np.iinfo(np.int64).max))
    qs: dict[str, int | None] = {}
    for q in quantiles:
        k = max(0, math.ceil(q * trials) - 1)  # inverted-CDF quantile index
        qs[f"{q:g}"] = int(ordered[k]) if k < trials - unfinished else None
    finished = done_at[done_at > 0]
    value = {
        "targets": {name: t for name, _, t in resolved},
        "ingot_quantiles": qs,
        "mean_ingots": float(finished.mean()) if finished.size else None,
        "mean_is_lower_bound": unfinished > 0,
        "unfinished_trials": unfinished,
    }
    notes = []
    if unfinished:
        notes.append(f"{unfinished} sequences did not finish within max_ingots; quantiles beyond the finished share are null")
    return r.result(value, "monte_carlo", samples=trials, seed=seed, notes=notes)
