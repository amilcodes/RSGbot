"""The ONE detector-class vocabulary for every training label path.

The rsg-practice mod maps each label box's wire class (``cls``) to a Python detector class
(``det_cls``, ``Detection.cls``) with ``rsg_practice/label_classes.json``
(``rsg-practice/label-classes@1``). This module holds the same table so that:

* practice-stream boxes from an older mod build without ``det_cls`` are mapped exactly as
  the mod would have mapped them (``practice_labels.practice_cls_to_detection``), and
* teacher-state projection (``label_projection``) labels the same objects with the same
  names, by first assigning each teacher block / entity the mod's wire category
  (:func:`block_category`) and then expanding the same template.

Templates (as in the mod): ``{ns}``/``{path}`` = entity type id parts, ``{block}`` = block
id with ``:`` -> ``.``, ``{item}`` = item id with ``:`` -> ``.``, ``{part}`` = dragon part
name, ``{kind}`` = chest kind. A ``None`` value means "kept in the stream, excluded from
detector training" (experience orbs, effect clouds, lightning, markers).

``tests/training/test_label_classes.py`` parses the mod's JSON resource and checks that
this table equals it, so the two cannot drift silently.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from rsg.perception.detector.class_map import validate_cls_name

LABEL_CLASSES_SCHEMA = "rsg-practice/label-classes@1"

ENTITY_DEFAULT_TEMPLATE = "entity.{ns}.{path}"
"""Detector class of an ``entity:<ns>:<path>`` box without its own entry."""

PRACTICE_LABEL_CLASSES: dict[str, str | None] = {
    "entity:minecraft:item": "item.{item}",
    "entity:minecraft:experience_orb": None,
    "entity:minecraft:area_effect_cloud": None,
    "entity:minecraft:lightning_bolt": None,
    "entity:minecraft:marker": None,
    "lava": "hazard.lava",
    "fire": "hazard.fire",
    "magma": "hazard.magma",
    "dragon_breath": "hazard.dragon_breath",
    "nether_portal": "block.minecraft.nether_portal",
    "end_portal": "block.minecraft.end_portal",
    "chest": "block.{block}",
    "spawner": "block.minecraft.spawner",
    "obsidian_frame": "structure.portal_frame",
    "end_portal_frame": "block.minecraft.end_portal_frame",
    "bed": "block.bed",
    "eye_of_ender": "eye_of_ender",
    "end_crystal": "entity.minecraft.end_crystal",
    "dragon_head": "hitbox.dragon.head",
    "dragon_part": "hitbox.dragon.{part}",
}
"""Wire class -> detector class template (a copy of the mod's ``label_classes.json``)."""

ENTITY_DERIVED_CATEGORIES: dict[str, str] = {
    "minecraft:eye_of_ender": "eye_of_ender",
    "minecraft:end_crystal": "end_crystal",
}
"""Entity types whose box the mod emits under a special category instead of ``entity:``.

``dragon_breath`` (an area-effect cloud with dragon-breath particles) is decided per
entity by :func:`entity_category`; the dragon's part hitboxes are separate boxes the mod
emits in addition to the dragon's own ``entity:minecraft:ender_dragon`` box.
"""

CHEST_BLOCKS: frozenset[str] = frozenset({"minecraft:chest", "minecraft:trapped_chest", "minecraft:barrel", "minecraft:ender_chest"})
FIRE_BLOCKS: frozenset[str] = frozenset({"minecraft:fire", "minecraft:soul_fire"})
OBSIDIAN_BLOCKS: frozenset[str] = frozenset({"minecraft:obsidian", "minecraft:crying_obsidian"})

_BLOCK_CATEGORY: dict[str, str] = {
    "minecraft:lava": "lava",
    "minecraft:magma_block": "magma",
    "minecraft:nether_portal": "nether_portal",
    "minecraft:end_portal": "end_portal",
    "minecraft:spawner": "spawner",
    "minecraft:end_portal_frame": "end_portal_frame",
    **{b: "chest" for b in CHEST_BLOCKS},
    **{b: "fire" for b in FIRE_BLOCKS},
}


class Unmapped(Exception):
    """A template needs a value the box does not carry (for example ``{item}`` without an item)."""


def _dotted(namespaced: Any) -> str:
    if not isinstance(namespaced, str) or ":" not in namespaced:
        raise Unmapped(f"expected a namespaced id, got {namespaced!r}")
    return namespaced.replace(":", ".")


def expand_template(template: str, *, wire_cls: str, block: str | None = None, attrs: Mapping[str, Any] | None = None) -> str:
    """Fill a class template from a box's wire class, block id and attributes; validated."""
    attrs = attrs or {}
    values: dict[str, str] = {}
    if "{ns}" in template or "{path}" in template:
        type_id = wire_cls[len("entity:") :] if wire_cls.startswith("entity:") else ""
        if ":" not in type_id:
            raise Unmapped(f"{wire_cls!r} is not an entity class")
        values["ns"], values["path"] = type_id.split(":", 1)
    if "{block}" in template:
        values["block"] = _dotted(block)
    if "{item}" in template:
        values["item"] = _dotted(attrs.get("item"))
    if "{part}" in template:
        part = attrs.get("part")
        if not isinstance(part, str) or not part:
            raise Unmapped("dragon part box without attrs.part")
        values["part"] = part
    if "{kind}" in template:
        kind = attrs.get("kind")
        if not isinstance(kind, str) or not kind:
            raise Unmapped("chest box without attrs.kind")
        values["kind"] = kind
    try:
        out = template.format(**values)
    except (KeyError, IndexError) as exc:
        raise Unmapped(f"template {template!r} has an unknown placeholder") from exc
    return validate_cls_name(out)


def detector_class(
    wire_cls: str,
    *,
    block: str | None = None,
    attrs: Mapping[str, Any] | None = None,
    table: Mapping[str, str | None] = PRACTICE_LABEL_CLASSES,
) -> tuple[str | None, str | None]:
    """``(det_cls, None)``, or ``(None, reason)`` with reason ``excluded`` / ``unmapped_class``."""
    if wire_cls in table:
        template = table[wire_cls]
        if template is None:
            return None, "excluded"
    elif wire_cls.startswith("entity:"):
        template = ENTITY_DEFAULT_TEMPLATE
    else:
        return None, "unmapped_class"
    try:
        return expand_template(template, wire_cls=wire_cls, block=block, attrs=attrs), None
    except (Unmapped, ValueError):
        return None, "unmapped_class"


def block_category(block_id: str) -> str | None:
    """The mod's wire category for a block id (``obsidian_frame`` and ``bed`` need context; see callers)."""
    if block_id in _BLOCK_CATEGORY:
        return _BLOCK_CATEGORY[block_id]
    if block_id.endswith("_bed"):
        return "bed"
    return None


def entity_category(type_id: str, attrs: Mapping[str, Any] | None = None) -> str:
    """The mod's wire class for an entity: a special category, or ``entity:<type id>``."""
    attrs = attrs or {}
    if type_id in ENTITY_DERIVED_CATEGORIES:
        return ENTITY_DERIVED_CATEGORIES[type_id]
    if type_id == "minecraft:area_effect_cloud":
        particle = attrs.get("particle")
        if isinstance(particle, str) and "dragon_breath" in particle:
            return "dragon_breath"
    return f"entity:{type_id}"


def load_label_classes(path: Path | str) -> tuple[str, dict[str, str | None]]:
    """Parse a mod ``label_classes.json`` (``rsg-practice/label-classes@1``): (entity default, table)."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if raw.get("schema") != LABEL_CLASSES_SCHEMA:
        raise ValueError(f"{path}: expected schema {LABEL_CLASSES_SCHEMA!r}, got {raw.get('schema')!r}")
    classes = raw.get("classes")
    if not isinstance(classes, dict):
        raise ValueError(f"{path}: 'classes' must be an object")
    return str(raw.get("entity_default", ENTITY_DEFAULT_TEMPLATE)), {str(k): (None if v is None else str(v)) for k, v in classes.items()}
