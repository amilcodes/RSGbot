"""Entity hitbox dimensions and related player / mob numbers from the FactBase (never literals).

Distance estimation, hitbox classification, hazard ground distances and the enderman gaze
region need game numbers, so they come from facts:

* bulk entity sizes are imported by the knowledge module (M01) from PrismarineJS
  minecraft-data as ONE dict fact per entity, ``entity.<name>`` =
  ``{width: .., height: ..}`` (``rsg.knowledge.schema.entity_fact_id`` /
  ``EntityValue``). An optional ``eye_height`` key is read when present;
* dotted ids ``entity.<name>.width`` / ``.height`` / ``.eye_height`` are accepted as
  fallbacks (core-fact style, for example the proposed ``entity.player.eye_height``), and
  so are the existing core ids ``<name>.height`` (for example ``enderman.height``);
* the player's sneaking eye height comes from ``entity.player.sneak_eye_height`` (the
  alias ``entity.player.eye_height_sneaking`` used by ``rsg.training`` is accepted too);
* the ender dragon's sub-hitboxes come from a dict fact ``dragon.part_sizes``
  (``{part: [width, height]}``) when present;
* the enderman stare tolerance (``enderman.stare_tolerance``, the ``k`` of the 1.16.1
  stare test ``dot > 1 - k / d``) and its range (``enderman.provoke_look.range_blocks``).

A missing fact gives ``None``: the caller reports an unknown distance, an unclassified
hitbox or a conservative region rather than guessing. See
docs/modules/perception_detector.md for the fact ids this module asks for.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rsg.core.errors import FactNotFound
from rsg.core.knowledge import FactBase

DRAGON_PARTS_FACT = "dragon.part_sizes"
PLAYER_EYE_FACT = "entity.player.eye_height"
PLAYER_SNEAK_EYE_FACT = "entity.player.sneak_eye_height"
PLAYER_SNEAK_EYE_ALIASES = ("entity.player.eye_height_sneaking", "player.eye_height_sneaking", "player.sneak_eye_height")  # rsg.training's ids, then the motor's
STARE_TOLERANCE_FACT = "enderman.stare_tolerance"
PROVOKE_LOOK_FACT = "enderman.provoke_look"


def entity_name(cls_or_id: str) -> str:
    """'entity.minecraft.enderman' / 'minecraft:enderman' / 'enderman' -> 'enderman'."""
    s = cls_or_id
    if s.startswith("entity."):
        s = s[len("entity.") :]
    if s.startswith("minecraft."):
        s = s[len("minecraft.") :]
    if ":" in s:
        s = s.split(":", 1)[1]
    return s.split(".")[0]


def _as_float(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


@dataclass(frozen=True, slots=True)
class EntitySize:
    name: str
    width: float | None
    height: float | None
    eye_height: float | None
    fact_ids: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return self.width is not None and self.height is not None


class EntitySizeTable:
    """Read-only view of entity dimensions (and a few related numbers) in a FactBase."""

    def __init__(self, facts: FactBase) -> None:
        self._facts = facts
        self._cache: dict[str, EntitySize] = {}

    @property
    def facts(self) -> FactBase:
        return self._facts

    def _value(self, fid: str) -> Any:
        if fid not in self._facts:
            return None
        try:
            return self._facts.value(fid).value
        except FactNotFound:  # rejected facts may not be used
            return None

    def _num(self, *ids: str) -> tuple[float | None, str | None]:
        for fid in ids:
            v = _as_float(self._value(fid))
            if v is not None:
                return v, fid
        return None, None

    def _dict_key(self, fid: str, key: str) -> float | None:
        v = self._value(fid)
        if isinstance(v, dict):
            return _as_float(v.get(key))
        return None

    def size(self, entity: str) -> EntitySize:
        name = entity_name(entity)
        hit = self._cache.get(name)
        if hit is not None:
            return hit
        used: list[str] = []
        dict_id = f"entity.{name}"
        out: dict[str, float | None] = {}
        for key, fallbacks in (
            ("height", (f"entity.{name}.height", f"{name}.height")),
            ("width", (f"entity.{name}.width", f"{name}.width")),
            ("eye_height", (f"entity.{name}.eye_height", f"{name}.eye_height")),
        ):
            v = self._dict_key(dict_id, key)  # M01's minecraft-data import shape
            fid: str | None = dict_id if v is not None else None
            if v is None:
                v, fid = self._num(*fallbacks)
            out[key] = v
            if fid and fid not in used:
                used.append(fid)
        res = EntitySize(name=name, width=out["width"], height=out["height"], eye_height=out["eye_height"], fact_ids=tuple(used))
        self._cache[name] = res
        return res

    def height(self, entity: str) -> float | None:
        return self.size(entity).height

    def width(self, entity: str) -> float | None:
        return self.size(entity).width

    def eye_height(self, entity: str) -> float | None:
        return self.size(entity).eye_height

    def standing_eye_height(self) -> float | None:
        """The player's standing eye height (``entity.player.eye_height``), if known."""
        return self.eye_height("player")

    def sneak_eye_height(self) -> float | None:
        """The player's sneaking eye height (``entity.player.sneak_eye_height``), if known."""
        return self._num(PLAYER_SNEAK_EYE_FACT, *PLAYER_SNEAK_EYE_ALIASES)[0]

    def player_eye_height(self, sneaking: bool | None = None) -> float | None:
        """Camera height above the feet for ground-plane distances, conservatively.

        ``sneaking=False``: the standing eye height. ``sneaking=True``: the sneaking eye
        height. ``sneaking=None`` (unknown): the SMALLER of the two, because a lower camera
        gives nearer (safe-side) distances; if the sneaking height is not known the value
        is ``None`` (no bound can be given).
        """
        stand = self.standing_eye_height()
        if sneaking is False:
            return stand
        sneak = self.sneak_eye_height()
        if sneaking is True:
            return sneak
        if stand is None or sneak is None:
            return None
        return min(stand, sneak)

    def dragon_part(self, part: str) -> tuple[float, float] | None:
        """(width, height) of an ender dragon sub-hitbox from ``dragon.part_sizes``, if known."""
        v = self._value(DRAGON_PARTS_FACT)
        if not isinstance(v, dict) or part not in v:
            return None
        pair = v[part]
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            return None
        try:
            return float(pair[0]), float(pair[1])
        except (TypeError, ValueError):
            return None

    def stare_tolerance(self) -> float | None:
        """``k`` of the enderman stare test ``look . to_eye > 1 - k / d`` (``enderman.stare_tolerance``)."""
        v = self._num(STARE_TOLERANCE_FACT)[0]
        return v if v is not None and v > 0 else None

    def stare_range(self) -> float | None:
        """Range within which an enderman can be provoked by a stare (``enderman.provoke_look``)."""
        return self._dict_key(PROVOKE_LOOK_FACT, "range_blocks")
