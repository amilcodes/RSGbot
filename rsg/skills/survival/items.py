"""Pure item planning: what to bank, what to keep, what goes into a spare kit (unit-tested).

Counts are keyed ``(item, variant)`` like the core inventory ledger. Labels follow the
world model's compact convention (``ender_pearl``, ``potion[fire_resistance]``) so the
``contents`` attribute of a BANK_CHEST / SPARE_KIT_CHEST entry reads the same whoever wrote
it (``rsg.supervisor.signals.parse_contents`` parses them back).

* :func:`objectives_to_bank` (INV-C, before the fortress): every irreplaceable item, but one
  fire-resistance potion (or the configured number) stays with the player for the bunker.
* :func:`irreplaceables_to_bank` (INV-A): every irreplaceable item.
* :func:`plan_spare_kit` (INV-D): a spare pickaxe, food, blocks and a spare bed, never
  leaving the player without a pickaxe, food or blocks of its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Mapping, Sequence

from rsg.core.items import IRREPLACEABLE_ITEMS, ItemId, is_bed

ItemKey = tuple[ItemId, str | None]

FIRE_RES_VARIANTS: frozenset[str] = frozenset({"fire_resistance", "long_fire_resistance"})
POTION_ITEMS: frozenset[ItemId] = frozenset({"minecraft:potion", "minecraft:splash_potion"})
_LABEL_RE = re.compile(r"^(?P<name>[a-z0-9_:./-]+?)(\[(?P<variant>[a-z0-9_]+)\])?$")


def label(key: ItemKey) -> str:
    """Compact label: ``ender_pearl`` or ``potion[fire_resistance]`` (non-minecraft ids keep their namespace)."""
    item, variant = key
    name = item.split(":", 1)[1] if item.startswith("minecraft:") else item
    return f"{name}[{variant}]" if variant else name


def parse_label(text: str) -> ItemKey | None:
    m = _LABEL_RE.match(text.strip())
    if m is None:
        return None
    name = m.group("name")
    item = name if ":" in name else f"minecraft:{name}"
    return item, m.group("variant")


def labels(counts: Mapping[ItemKey, int]) -> dict[str, int]:
    """Counts as labels, sorted, zero counts dropped."""
    return {label(k): n for k, n in sorted(counts.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")) if n > 0}


def from_labels(raw: Mapping[str, int] | None) -> dict[ItemKey, int]:
    out: dict[ItemKey, int] = {}
    for text, n in (raw or {}).items():
        k = parse_label(str(text))
        if k is not None and isinstance(n, int) and n > 0:
            out[k] = out.get(k, 0) + n
    return out


def is_fire_resistance(key: ItemKey) -> bool:
    return key[0] in POTION_ITEMS and key[1] in FIRE_RES_VARIANTS


def irreplaceables_in(counts: Mapping[ItemKey, int]) -> dict[ItemKey, int]:
    return {k: n for k, n in counts.items() if k in IRREPLACEABLE_ITEMS and n > 0}


def irreplaceables_to_bank(counts: Mapping[ItemKey, int]) -> dict[ItemKey, int]:
    """INV-A: every irreplaceable item carried."""
    return irreplaceables_in(counts)


def objectives_to_bank(counts: Mapping[ItemKey, int], *, keep_fire_resistance: int = 1) -> tuple[dict[ItemKey, int], dict[ItemKey, int]]:
    """INV-C: (deposit, keep). Pearls and every other irreplaceable go in; ``keep_fire_resistance``
    fire-resistance potions stay (drinkable ones first, the longest duration first)."""
    irr = irreplaceables_in(counts)
    deposit = dict(irr)
    keep: dict[ItemKey, int] = {}
    left = keep_fire_resistance
    fire = sorted((k for k in irr if is_fire_resistance(k)), key=lambda k: (k[0] != "minecraft:potion", k[1] != "long_fire_resistance"))
    for k in fire:
        if left <= 0:
            break
        n = min(left, deposit[k])
        keep[k] = n
        deposit[k] -= n
        left -= n
        if deposit[k] == 0:
            del deposit[k]
    return deposit, keep


@dataclass(frozen=True)
class KitPlan:
    """What goes into the spare-kit chest, and which kit parts could not be spared."""

    put: dict[ItemKey, int] = field(default_factory=dict)
    missing: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not self.put


def plan_spare_kit(
    counts: Mapping[ItemKey, int],
    *,
    pickaxes: Sequence[ItemId],
    foods: Iterable[ItemId],
    blocks: Sequence[ItemId],
    food_items: int,
    block_items: int,
    keep_food_items: int,
    keep_blocks: int,
) -> KitPlan:
    """A spare pickaxe, food, blocks and a spare bed, keeping enough of each for the player.

    * pickaxe: the worst pickaxe held, only when another pickaxe stays with the player;
    * food: up to ``food_items`` of the foods held beyond ``keep_food_items`` (most plentiful first);
    * blocks: up to ``block_items`` building blocks beyond ``keep_blocks``;
    * bed: one bed, only when the player keeps another one.
    """
    put: dict[ItemKey, int] = {}
    missing: list[str] = []
    held_picks = [(p, counts.get((p, None), 0)) for p in pickaxes]
    total_picks = sum(n for _, n in held_picks)
    if total_picks >= 2:
        worst = next(p for p, n in reversed(held_picks) if n > 0)
        put[(worst, None)] = 1
    else:
        missing.append("pickaxe")
    food_held = sorted(((f, counts.get((f, None), 0)) for f in foods), key=lambda t: (-t[1], t[0]))
    spare_food = max(0, sum(n for _, n in food_held) - keep_food_items)
    want = min(food_items, spare_food)
    for f, n in food_held:
        if want <= 0:
            break
        k = min(n, want)
        if k > 0:
            put[(f, None)] = put.get((f, None), 0) + k
            want -= k
    if food_items > 0 and not any(k[0] in set(foods) for k in put):
        missing.append("food")
    block_held = [(b, counts.get((b, None), 0)) for b in blocks]
    spare_blocks = max(0, sum(n for _, n in block_held) - keep_blocks)
    want = min(block_items, spare_blocks)
    for b, n in block_held:
        if want <= 0:
            break
        k = min(n, want)
        if k > 0:
            put[(b, None)] = put.get((b, None), 0) + k
            want -= k
    if block_items > 0 and not any(k[0] in set(blocks) for k in put):
        missing.append("blocks")
    beds = sorted(k for k, n in counts.items() if is_bed(k[0]) and n > 0)
    if sum(counts[k] for k in beds) >= 2:
        put[beds[0]] = 1
    else:
        missing.append("bed")
    return KitPlan(put={k: n for k, n in put.items() if n > 0}, missing=tuple(missing))


def shortfall(expected: Mapping[ItemKey, int], have: Mapping[ItemKey, int]) -> dict[ItemKey, int]:
    """Items of ``expected`` that ``have`` does not cover (``expected - have`` where positive)."""
    return {k: n - have.get(k, 0) for k, n in expected.items() if have.get(k, 0) < n}
