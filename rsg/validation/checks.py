"""Ground-truth checks that judge set-piece and drill attempts.

A subject agent's own claim of success is never trusted: after each attempt the trial engine
evaluates the spec's :class:`GroundTruthCheck` list against the world (server commands,
privileged in the VALIDATION role). Each check returns ``True`` / ``False``, or ``None`` when
it cannot be evaluated (a missing anchor, an unparsable reply, a capability the driver lacks);
an attempt passes only when every check is ``True``, so "unknown" can never count as a pass.

Anchors are the positions and baselines a setup routine recorded (``frame`` cells, the
``stronghold_chunk``, ``baseline_items``, ``deaths_before`` ...); checks reference them by name.
"""

from __future__ import annotations

import math
import re
from enum import StrEnum
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.units import Dimension

from . import commands as C
from .errors import CommandFailed, ReplyParseError, RconError
from .lab import Lab


class CheckKind(StrEnum):
    BLOCKS_ARE = "blocks_are"  # every position in anchors[anchor] is `block`
    ITEM_AT_LEAST = "item_at_least"  # player holds >= count of item
    ITEM_GAIN_AT_LEAST = "item_gain_at_least"  # gained >= count since the baseline anchors["baseline_items"][item]
    ITEMS_RECOVERED = "items_recovered"  # holds >= fraction of every item in anchors[anchor] (a kit dict)
    NO_NEW_DEATH = "no_new_death"  # death count == anchors["deaths_before"] (+ allowed)
    ALIVE = "alive"  # player present with health > 0
    ENTITY_ABSENT = "entity_absent"  # no entity matches selector (in dimension)
    ENTITY_PRESENT = "entity_present"
    ADVANCEMENT = "advancement"  # player has the advancement
    PLAYER_IN_CHUNK = "player_in_chunk"  # player's chunk within `radius` chunks of anchors[anchor] ([cx, cz])
    PLAYER_NEAR = "player_near"  # horizontal distance to anchors[anchor] <= radius
    DAMAGE_AT_MOST = "damage_at_most"  # damage taken since setup <= amount (statistic)
    IN_DIMENSION = "in_dimension"
    CHEST_CONTAINS = "chest_contains"  # container at anchors[anchor] holds >= count of item
    ANY_OF = "any_of"  # at least one nested check passes
    ALL_OF = "all_of"  # every nested check passes


class GroundTruthCheck(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: CheckKind
    name: str = ""
    anchor: str | None = None
    block: str | None = None
    item: str | None = None
    count: float | None = None
    selector: str | None = None
    advancement: str | None = None
    radius: float | None = None
    amount: float | None = None
    dimension: Dimension | None = None
    allowed: int = 0
    any_of: tuple["GroundTruthCheck", ...] = Field(default=())  # nested checks of ANY_OF and ALL_OF

    @property
    def label(self) -> str:
        return self.name or self.kind.value


class CheckResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    name: str
    passed: bool | None
    detail: str = ""


_ID_THEN_COUNT = re.compile(r'id:\s*"(?P<id>[a-z0-9_:./-]+)"\s*,\s*Count:\s*(?P<n>\d+)b')
_COUNT_THEN_ID = re.compile(r'Count:\s*(?P<n>\d+)b\s*,\s*(?:Slot:\s*-?\d+b\s*,\s*)?id:\s*"(?P<id>[a-z0-9_:./-]+)"')


def count_items_in_snbt(snbt_text: str, item: str) -> int:
    """Sum ``Count`` of entries with ``id: "<item>"`` in a container's ``Items`` SNBT list.

    1.16.1 prints entries as ``{Slot: 0b, id: "minecraft:ender_pearl", Count: 12b, tag: {...}}``;
    the reversed order is accepted too.
    """
    want = item if ":" in item else f"minecraft:{item}"
    pattern = _ID_THEN_COUNT if _ID_THEN_COUNT.search(snbt_text) else _COUNT_THEN_ID
    return sum(int(m.group("n")) for m in pattern.finditer(snbt_text) if m.group("id") == want)


def _anchor(anchors: Mapping[str, Any], name: str | None) -> Any:
    if name is None or name not in anchors:
        return None
    return anchors[name]


async def evaluate_check(check: GroundTruthCheck, lab: Lab, anchors: Mapping[str, Any]) -> CheckResult:
    """Evaluate one check; never raises for a bad reply (that is ``passed=None``)."""
    try:
        passed, detail = await _evaluate(check, lab, anchors)
    except (ReplyParseError, CommandFailed, RconError, KeyError, TypeError, ValueError) as exc:
        passed, detail = None, f"not evaluable: {exc}"
    lab.log("check", check=check.label, passed=passed, detail=detail)
    return CheckResult(name=check.label, passed=passed, detail=detail)


async def _evaluate(check: GroundTruthCheck, lab: Lab, anchors: Mapping[str, Any]) -> tuple[bool | None, str]:
    k = check.kind
    if k is CheckKind.ANY_OF:
        results = [await evaluate_check(c, lab, anchors) for c in check.any_of]
        if any(r.passed for r in results):
            return True, "; ".join(f"{r.name}={r.passed}" for r in results)
        if all(r.passed is False for r in results):
            return False, "no alternative passed"
        return None, "an alternative was not evaluable"
    if k is CheckKind.ALL_OF:
        results = [await evaluate_check(c, lab, anchors) for c in check.any_of]
        detail = "; ".join(f"{r.name}={r.passed}" for r in results)
        if not results:
            return None, "no nested checks"
        if any(r.passed is False for r in results):
            return False, detail
        if all(r.passed for r in results):
            return True, detail
        return None, detail
    if k is CheckKind.BLOCKS_ARE:
        cells = _anchor(anchors, check.anchor)
        if not cells or check.block is None:
            return None, f"anchor {check.anchor!r} missing"
        bad = [tuple(c) for c in cells if not await lab.block_is(int(c[0]), int(c[1]), int(c[2]), check.block, dimension=check.dimension)]
        return (not bad), f"{len(cells) - len(bad)}/{len(cells)} cells are {check.block}"
    if k is CheckKind.ITEM_AT_LEAST:
        assert check.item is not None and check.count is not None
        n = await lab.item_count(check.item)
        return n >= check.count, f"{n} {check.item}"
    if k is CheckKind.ITEM_GAIN_AT_LEAST:
        assert check.item is not None and check.count is not None
        base = (_anchor(anchors, "baseline_items") or {}).get(check.item)
        if base is None:
            return None, f"no baseline for {check.item}"
        n = await lab.item_count(check.item)
        return n - int(base) >= check.count, f"{n - int(base)} {check.item} gained"
    if k is CheckKind.ITEMS_RECOVERED:
        kit = _anchor(anchors, check.anchor)
        if not isinstance(kit, Mapping) or not kit:
            return None, f"anchor {check.anchor!r} missing"
        frac = 1.0 if check.amount is None else float(check.amount)
        short = []
        for item, want in kit.items():
            have = await lab.item_count(str(item))
            if have < math.ceil(frac * int(want)):
                short.append(f"{item} {have}/{want}")
        return (not short), "all recovered" if not short else "short: " + ", ".join(short)
    if k is CheckKind.NO_NEW_DEATH:
        before = _anchor(anchors, "deaths_before")
        if before is None:
            return None, "no death baseline"
        now = await lab.deaths()
        return now - int(before) <= check.allowed, f"{now - int(before)} new deaths"
    if k is CheckKind.ALIVE:
        probe = await lab.probe()
        if probe.health is None:
            return False, "player not present"
        return probe.health > 0, f"health {probe.health}"
    if k in (CheckKind.ENTITY_ABSENT, CheckKind.ENTITY_PRESENT):
        assert check.selector is not None
        n = await lab.count(check.selector, dimension=check.dimension)
        return (n == 0) if k is CheckKind.ENTITY_ABSENT else (n > 0), f"{n} matching"
    if k is CheckKind.ADVANCEMENT:
        assert check.advancement is not None
        sel = f"@a[name={lab.player},advancements={{{check.advancement}=true}}]"
        n = C.parse_execute_count(await lab.text(C.execute_if_entity(sel)))
        return n > 0, f"advancement {check.advancement}: {n > 0}"
    if k is CheckKind.PLAYER_IN_CHUNK:
        target = _anchor(anchors, check.anchor)
        if target is None:
            return None, f"anchor {check.anchor!r} missing"
        x, _, z = await lab.position()
        cx, cz = math.floor(x) >> 4, math.floor(z) >> 4
        r = int(check.radius or 0)
        ok = abs(cx - int(target[0])) <= r and abs(cz - int(target[1])) <= r
        return ok, f"player chunk ({cx}, {cz}) vs ({target[0]}, {target[1]})"
    if k is CheckKind.PLAYER_NEAR:
        target = _anchor(anchors, check.anchor)
        if target is None or check.radius is None:
            return None, f"anchor {check.anchor!r} missing"
        x, _, z = await lab.position()
        d = math.hypot(x - float(target[0]), z - float(target[-1]))
        return d <= check.radius, f"{d:.1f} blocks from {check.anchor}"
    if k is CheckKind.DAMAGE_AT_MOST:
        assert check.amount is not None
        dmg = await lab.damage_stat()
        if dmg is None:
            return None, "damage statistic not set"
        return dmg <= check.amount, f"{dmg:g} HP taken"
    if k is CheckKind.IN_DIMENSION:
        probe = await lab.probe()
        if probe.dimension is None:
            return None, "dimension unknown"
        return probe.dimension == check.dimension, f"in {probe.dimension.value}"
    if k is CheckKind.CHEST_CONTAINS:
        pos = _anchor(anchors, check.anchor)
        if pos is None:
            return None, f"anchor {check.anchor!r} missing"
        assert check.item is not None and check.count is not None
        cmd = f"data get block {C.xyz(int(pos[0]), int(pos[1]), int(pos[2]))} Items"
        if check.dimension is not None:
            cmd = C.in_dimension(check.dimension, cmd)
        reply = await lab.text(cmd)
        if "Found no elements matching" in reply:
            return False, "container empty"
        if "is not a block entity" in reply or "The target block is not" in reply:
            return False, "no container at the anchor"
        n = count_items_in_snbt(reply, check.item)
        return n >= check.count, f"{n} {check.item} in the container"
    raise ValueError(f"unknown check kind {k}")
