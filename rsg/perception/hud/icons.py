"""Item icon templates and the slot icon matcher.

Inventory icons in 1.16.1 come in three shapes, decided by the item's model
(``models/item/<name>.json`` in the user's jar):

* **Flat** (``item/generated``, ``item/handheld``): the item texture layers drawn 1:1 at
  GUI scale with full brightness. A template is exact: every opaque texel is one GUI
  unit of known colour. Layered items are composited (potions tint ``layer0`` with the
  potion colour).
* **Block** (a block model with cube elements): rendered in 3-D (the GUI display
  transform rotates the cube and shades its faces) at *screen* resolution. The
  template here is an approximation (projection, face choice and shading are
  calibratable, see :class:`BlockProjection`) compared after area averaging with a
  looser tolerance, and its confidence is capped. Calibration captures replace it.
* **Special** (``builtin/entity``: beds, shields, chests): no template can be derived
  from textures; they are recognised only from captured templates (the practice mod's
  known inventories, stored per machine by :mod:`rsg.perception.hud.calibration`).

**Enchantment glint.** Potions with effects (``PotionItem.hasGlint``) and enchanted items
are drawn with the animated, additive glint. Templates of glint-capable items
(:func:`glint_capable`) therefore predict an *interval* per opaque texel: the plain
colour up to the colour plus the largest glint contribution
(``MatchTolerances.glint_rgb_max``), which also covers the unglinted rendering.

**Potion variants.** The icon shows the liquid colour, not the duration: ``fire_resistance``
and ``long_fire_resistance`` look identical, as do the effect-free water / awkward /
mundane / thick bottles. Such a read names the family representative (``fire_resistance``,
``water``) with its confidence capped at :data:`AMBIGUOUS_VARIANT_CONFIDENCE`, below the
world model's slot floor, so it never asserts a duration; the tooltip read
(:func:`rsg.perception.gui.containers.potion_variant_from_tooltip`) resolves it.

Unrecognised icons are never guessed: the slot reads UNKNOWN (not empty).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict

from rsg.core.availability import untested
from rsg.core.items import IRREPLACEABLE_ITEMS, KIT_CRITICAL_ITEMS, ItemId
from rsg.core.knowledge import FactBase

from .sprites import Interval
from .textures import TextureSource, bare, to_rgba

ICON = 16  # item icons are 16 x 16 GUI units
OPAQUE = 0.98  # alpha above which a template texel predicts its own colour exactly

# Route vocabulary: items the playbook handles. Extended from the fact base (foods, beds,
# logs, planks, boats) by :func:`vocabulary_from_facts`. Item ids only, no game numbers.
ROUTE_ITEMS: tuple[ItemId, ...] = (
    "minecraft:oak_log", "minecraft:oak_planks", "minecraft:stick", "minecraft:crafting_table",
    "minecraft:wooden_pickaxe", "minecraft:wooden_axe", "minecraft:wooden_shovel", "minecraft:stone_pickaxe",
    "minecraft:stone_axe", "minecraft:stone_shovel", "minecraft:stone_sword", "minecraft:iron_pickaxe",
    "minecraft:iron_axe", "minecraft:iron_shovel", "minecraft:cobblestone", "minecraft:stone", "minecraft:dirt",
    "minecraft:gravel", "minecraft:sand", "minecraft:netherrack", "minecraft:obsidian", "minecraft:furnace",
    "minecraft:coal", "minecraft:charcoal", "minecraft:iron_ore", "minecraft:iron_ingot", "minecraft:iron_nugget",
    "minecraft:gold_ore", "minecraft:gold_ingot", "minecraft:gold_nugget", "minecraft:gold_block",
    "minecraft:flint", "minecraft:flint_and_steel", "minecraft:bucket", "minecraft:water_bucket",
    "minecraft:lava_bucket", "minecraft:shield", "minecraft:bow", "minecraft:arrow", "minecraft:string",
    "minecraft:feather", "minecraft:oak_boat", "minecraft:white_wool", "minecraft:white_bed",
    "minecraft:hay_block", "minecraft:wheat", "minecraft:bread", "minecraft:golden_boots",
    "minecraft:golden_helmet", "minecraft:iron_helmet", "minecraft:iron_chestplate", "minecraft:iron_leggings",
    "minecraft:iron_boots", "minecraft:ender_pearl", "minecraft:blaze_rod", "minecraft:blaze_powder",
    "minecraft:ender_eye", "minecraft:snowball", "minecraft:fire_charge", "minecraft:torch",
    "minecraft:carved_pumpkin", "minecraft:glass_bottle", "minecraft:magma_cream", "minecraft:quartz",
    "minecraft:soul_sand", "minecraft:crying_obsidian", "minecraft:rotten_flesh", "minecraft:bone",
    "minecraft:gunpowder", "minecraft:leather", "minecraft:chest",
    # dark blocks picked up on the route: behind the translucent hotbar over a dark scene an
    # unknown dark icon could pass for an empty slot, so they are recognised explicitly
    "minecraft:blackstone", "minecraft:gilded_blackstone", "minecraft:basalt", "minecraft:polished_basalt",
    "minecraft:soul_soil", "minecraft:nether_bricks", "minecraft:magma_block", "minecraft:nether_gold_ore",
    "minecraft:nether_quartz_ore", "minecraft:coal_ore", "minecraft:end_stone",
)

POTION_TINTS: dict[str, int] = {
    "fire_resistance": 0xE49A3A,
    "water": 0x385DC6,  # also awkward / mundane / thick: no effect colour
}
"""Potion liquid colours (client rendering data, ``PotionUtil.getColor``)."""

POTION_ITEMS: tuple[ItemId, ...] = ("minecraft:potion", "minecraft:splash_potion")

POTION_FAMILIES: dict[str, tuple[str, ...]] = {
    "fire_resistance": ("fire_resistance", "long_fire_resistance"),
    "water": ("water", "awkward", "mundane", "thick"),
}
"""Icon-indistinguishable potion variants, keyed by the representative an icon read names."""

NO_EFFECT_POTIONS: frozenset[str] = frozenset(POTION_FAMILIES["water"])
"""Potion variants without effects (no glint)."""

AMBIGUOUS_VARIANT_CONFIDENCE = 0.5
"""Confidence cap of a slot read whose variant is only known up to its family (below the
world model's ``min_slot_confidence``)."""

ENCHANTABLE_SUFFIXES: tuple[str, ...] = (
    "_pickaxe", "_axe", "_shovel", "_hoe", "_sword", "_helmet", "_chestplate", "_leggings", "_boots",
)
ENCHANTABLE_ITEMS: frozenset[ItemId] = frozenset(
    {"minecraft:bow", "minecraft:crossbow", "minecraft:fishing_rod", "minecraft:trident", "minecraft:shield",
     "minecraft:flint_and_steel", "minecraft:shears", "minecraft:elytra", "minecraft:carrot_on_a_stick",
     "minecraft:enchanted_book", "minecraft:enchanted_golden_apple"}
)


def glint_capable(item: ItemId, variant: str | None = None) -> bool:
    """Can this icon be drawn with the enchantment glint (potions with effects, enchantable gear)?"""
    if item in POTION_ITEMS:
        return (variant or "water") not in NO_EFFECT_POTIONS
    return item in ENCHANTABLE_ITEMS or item.endswith(ENCHANTABLE_SUFFIXES)


def variant_family(item: ItemId, variant: str | None) -> tuple[str, ...] | None:
    """The variants an icon read of ``(item, variant)`` cannot tell apart (None: unambiguous)."""
    if item in POTION_ITEMS and variant is not None:
        fam = POTION_FAMILIES.get(variant)
        if fam is not None and len(fam) > 1:
            return fam
    return None

FLAT_PARENTS = frozenset({"item/generated", "builtin/generated", "item/handheld", "item/handheld_rod"})
SPECIAL_PARENTS = frozenset({"builtin/entity", "item/template_bed", "item/template_shulker_box", "item/chest"})


class IconKind(StrEnum):
    FLAT = "flat"  # exact: texture layers 1:1
    BLOCK = "block"  # approximate 3-D projection
    CAPTURED = "captured"  # measured from real frames (calibration)


class ItemSpec(BaseModel):
    """One vocabulary entry: an item id and an optional variant (potion type)."""

    model_config = ConfigDict(frozen=True)

    item: ItemId
    variant: str | None = None


class BlockProjection(BaseModel):
    """GUI display of a block item: rotation, scale and face shading (approximate, calibratable).

    The 1.16.1 block display transform rotates the cube 30 degrees about X and 225 about Y
    and scales it by 0.625. Which side face lands left and the shading factors are the
    least certain parts; captured templates supersede this projection.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rot_x_deg: float = 30.0
    rot_y_deg: float = 225.0
    scale: float = 0.625
    shade_top: float = 1.0
    shade_left: float = 0.8
    shade_right: float = 0.6
    supersample: int = 4


@dataclass(frozen=True)
class ItemTemplate:
    """A recognisable icon: RGBA float32 (16, 16, 4) at one value per GUI unit."""

    item: ItemId
    variant: str | None
    rgba: np.ndarray
    kind: IconKind
    source: str = ""
    glint: bool = False  # may carry the additive enchantment glint

    @property
    def approximate(self) -> bool:
        return self.kind is IconKind.BLOCK

    @property
    def area_sampled(self) -> bool:
        """Compare against area-averaged samples (3-D blocks and captures) rather than centre samples."""
        return self.kind is not IconKind.FLAT

    @property
    def key(self) -> tuple[ItemId, str | None]:
        return (self.item, self.variant)


# -- vocabulary --------------------------------------------------------------------------------------------------


def default_vocabulary() -> list[ItemSpec]:
    items = dict.fromkeys(list(ROUTE_ITEMS) + sorted(KIT_CRITICAL_ITEMS))
    out = [ItemSpec(item=i) for i in items]
    variants = sorted({v for (i, v) in IRREPLACEABLE_ITEMS if v is not None and i in POTION_ITEMS} | {"water"})
    for pot in POTION_ITEMS:
        for v in variants:
            if v.startswith("long_"):
                continue  # indistinguishable from the base effect by icon
            out.append(ItemSpec(item=pot, variant=v))
    for (i, v) in sorted(IRREPLACEABLE_ITEMS, key=lambda t: (t[0], t[1] or "")):
        if v is None and i not in items:
            out.append(ItemSpec(item=i))
    return out


def vocabulary_from_facts(facts: FactBase | None, base: Iterable[ItemSpec] | None = None) -> list[ItemSpec]:
    """The default vocabulary plus foods (``food.item.*``) and the bed / log / plank / boat tags."""
    out = list(base) if base is not None else default_vocabulary()
    seen = {(s.item, s.variant) for s in out}
    if facts is None:
        return out
    extra: list[str] = []
    for fid in facts.ids():
        if fid.startswith("food.item."):
            extra.append("minecraft:" + fid[len("food.item.") :])
    for tag in ("tag.items.beds", "tag.items.oak_logs", "tag.items.planks", "tag.items.boats"):
        if tag in facts:
            val = facts.value(tag).value
            if isinstance(val, (list, tuple)):
                extra += [str(v) for v in val if isinstance(v, str) and not v.startswith("#")]
    for i in extra:
        if (i, None) not in seen:
            out.append(ItemSpec(item=i))
            seen.add((i, None))
    return out


# -- model resolution ----------------------------------------------------------------------------------------------


def _ns(ref: str) -> str:
    return ref.split(":", 1)[1] if ":" in ref else ref


@dataclass
class ResolvedModel:
    kind: str  # "flat" | "block" | "special" | "missing"
    layers: list[str] = field(default_factory=list)  # texture paths for flat icons
    faces: dict[str, str] = field(default_factory=dict)  # up/north/east/... -> texture path
    parents: list[str] = field(default_factory=list)


def resolve_item_model(textures: TextureSource, item: ItemId, max_depth: int = 12) -> ResolvedModel:
    """Walk ``models/item/<name>.json`` and its parents; decide flat / block / special."""
    name = bare(item)
    model = textures.model(f"item/{name}")
    if model is None:
        if textures.texture(f"item/{name}") is not None:
            return ResolvedModel("flat", layers=[f"item/{name}"])
        if textures.texture(f"block/{name}") is not None:
            p = f"block/{name}"
            return ResolvedModel("block", faces={k: p for k in ("up", "north", "south", "east", "west", "down")})
        return ResolvedModel("missing")
    merged: dict[str, str] = {}
    elements: list[dict[str, Any]] | None = None
    parents: list[str] = []
    cur: dict[str, Any] | None = model
    depth = 0
    while cur is not None and depth < max_depth:
        for k, v in (cur.get("textures") or {}).items():
            merged.setdefault(k, v)
        if elements is None and cur.get("elements"):
            elements = cur["elements"]
        parent = cur.get("parent")
        if not parent:
            break
        p = _ns(parent)
        parents.append(p)
        if p in FLAT_PARENTS or p in SPECIAL_PARENTS:
            break
        cur = textures.model(p)
        depth += 1
    if any(p in SPECIAL_PARENTS for p in parents):
        return ResolvedModel("special", parents=parents)
    if any(p in FLAT_PARENTS for p in parents) or (elements is None and "layer0" in merged):
        layers = []
        i = 0
        while f"layer{i}" in merged:
            layers.append(_ns(merged[f"layer{i}"]))
            i += 1
        return ResolvedModel("flat" if layers else "missing", layers=layers, parents=parents)
    if elements:
        faces: dict[str, str] = {}
        for el in elements:
            for face, spec in (el.get("faces") or {}).items():
                ref = spec.get("texture", "")
                seen = 0
                while ref.startswith("#") and seen < 8:
                    ref = merged.get(ref[1:], "")
                    seen += 1
                if ref and not ref.startswith("#"):
                    faces.setdefault(face, _ns(ref))
        if faces:
            return ResolvedModel("block", faces=faces, parents=parents)
    return ResolvedModel("missing", parents=parents)


# -- template construction -----------------------------------------------------------------------------------------


def _first_frame(tex: np.ndarray) -> np.ndarray:
    """Animated textures are vertical strips: keep frame 0, resized to 16 x 16."""
    h, w = tex.shape[:2]
    if h > w:
        tex = tex[:w]
    if tex.shape[:2] != (ICON, ICON):
        import cv2

        tex = cv2.resize(tex, (ICON, ICON), interpolation=cv2.INTER_NEAREST)
    return tex


def composite_layers(layers: Sequence[np.ndarray], tints: Sequence[int | None] | None = None) -> np.ndarray:
    """Alpha-composite RGBA layers (first at the bottom); ``tints`` multiply a layer's colour."""
    out = np.zeros((ICON, ICON, 4), np.float32)
    for i, layer in enumerate(layers):
        lay = _first_frame(to_rgba(layer)).astype(np.float32)
        rgb = lay[..., :3]
        tint = tints[i] if tints is not None and i < len(tints) else None
        if tint is not None:
            rgb = rgb * (np.array([(tint >> 16) & 255, (tint >> 8) & 255, tint & 255], np.float32) / 255.0)
        a = lay[..., 3:4] / 255.0
        out_a = out[..., 3:4] / 255.0
        new_a = a + out_a * (1 - a)
        with np.errstate(invalid="ignore", divide="ignore"):
            col = np.where(new_a > 0, (rgb * a + out[..., :3] * out_a * (1 - a)) / np.maximum(new_a, 1e-6), 0.0)
        out[..., :3] = col
        out[..., 3:4] = new_a * 255.0
    return out


def _rot_x(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[1, 0, 0], [0, c, -s], [0, s, c]], np.float64)


def _rot_y(deg: float) -> np.ndarray:
    r = math.radians(deg)
    c, s = math.cos(r), math.sin(r)
    return np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]], np.float64)


# face -> (origin corner, u axis, v axis) in model units, with the texture's (u, v) orientation
_FACES: dict[str, tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]] = {
    # name: (normal, corner at uv=(0,0), +u direction, +v direction)
    "up": ((0, 1, 0), (0, 16, 0), (1, 0, 0), (0, 0, 1)),
    "down": ((0, -1, 0), (0, 0, 16), (1, 0, 0), (0, 0, -1)),
    "north": ((0, 0, -1), (16, 16, 0), (-1, 0, 0), (0, -1, 0)),
    "south": ((0, 0, 1), (0, 16, 16), (1, 0, 0), (0, -1, 0)),
    "east": ((1, 0, 0), (16, 16, 16), (0, 0, -1), (0, -1, 0)),
    "west": ((-1, 0, 0), (0, 16, 0), (0, 0, 1), (0, -1, 0)),
}


@untested("the GUI block projection (face choice, shading) approximates the client; captured templates supersede it")
def render_block_icon(face_textures: dict[str, np.ndarray], proj: BlockProjection) -> np.ndarray:
    """Approximate GUI rendering of a full cube: RGBA float32 (16, 16, 4), area-averaged."""
    ss = max(1, proj.supersample)
    n = ICON * ss
    rot = _rot_x(proj.rot_x_deg) @ _rot_y(proj.rot_y_deg)
    out = np.zeros((n, n, 4), np.float32)
    ys, xs = np.mgrid[0:n, 0:n]
    # screen coordinates (GUI units) of pixel centres, origin at the icon centre, y up
    sx = (xs + 0.5) / ss - ICON / 2
    sy = ICON / 2 - (ys + 0.5) / ss
    k = proj.scale
    visible = []
    for name, (normal, corner, du, dv) in _FACES.items():
        nrm = rot @ np.array(normal, np.float64)
        if nrm[2] <= 1e-6 or name not in face_textures:
            continue
        visible.append((name, nrm, corner, du, dv))
    for name, nrm, corner, du, dv in visible:
        c = rot @ (np.array(corner, np.float64) - 8.0) * k
        eu = rot @ np.array(du, np.float64) * 16.0 * k
        ev = rot @ np.array(dv, np.float64) * 16.0 * k
        m = np.array([[eu[0], ev[0]], [eu[1], ev[1]]])
        if abs(np.linalg.det(m)) < 1e-9:
            continue
        inv = np.linalg.inv(m)
        px, py = sx - c[0], sy - c[1]
        u = inv[0, 0] * px + inv[0, 1] * py
        v = inv[1, 0] * px + inv[1, 1] * py
        inside = (u >= 0) & (u < 1) & (v >= 0) & (v < 1)
        if not inside.any():
            continue
        tex = _first_frame(to_rgba(face_textures[name])).astype(np.float32)
        ti = np.clip((v * ICON).astype(int), 0, ICON - 1)
        tj = np.clip((u * ICON).astype(int), 0, ICON - 1)
        texel = tex[ti, tj]
        if name == "up":
            shade = proj.shade_top
        elif name == "down":
            shade = proj.shade_right
        else:
            shade = proj.shade_left if nrm[0] < 0 else proj.shade_right
        col = texel[..., :3] * shade
        sel = inside & (texel[..., 3] > 0)
        out[sel, :3] = col[sel]
        out[sel, 3] = 255.0
    if ss > 1:
        out = out.reshape(ICON, ss, ICON, ss, 4).mean(axis=(1, 3))
    return out


def build_template(textures: TextureSource, spec: ItemSpec, proj: BlockProjection | None = None) -> ItemTemplate | None:
    """Template for one vocabulary entry from the jar (or synthetic) textures; None if not derivable."""
    res = resolve_item_model(textures, spec.item)
    if res.kind == "flat":
        layers = [textures.texture(p) for p in res.layers]
        if any(l is None for l in layers):
            return None
        tints: list[int | None] = [None] * len(layers)
        if spec.item in POTION_ITEMS:
            tint = POTION_TINTS.get(spec.variant or "water")
            if tint is None:
                return None
            tints[0] = tint
        elif spec.variant is not None:
            return None
        rgba = composite_layers([l for l in layers if l is not None], tints)
        return ItemTemplate(spec.item, spec.variant, rgba, IconKind.FLAT, source=textures.describe(), glint=glint_capable(spec.item, spec.variant))
    if res.kind == "block" and spec.variant is None:
        faces = {k: textures.texture(v) for k, v in res.faces.items()}
        faces = {k: v for k, v in faces.items() if v is not None}
        if not faces:
            return None
        rgba = render_block_icon(faces, proj or BlockProjection())
        return ItemTemplate(spec.item, None, rgba, IconKind.BLOCK, source=textures.describe())
    return None


# -- library -------------------------------------------------------------------------------------------------------


class IconLibrary:
    """Item templates stacked for vectorised matching. Captured templates override derived ones."""

    def __init__(self, templates: Iterable[ItemTemplate] = ()) -> None:
        self._by_key: dict[tuple[ItemId, str | None, IconKind], ItemTemplate] = {}
        self._stack: dict[bool, tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]] | None = None
        self.version = 0
        """Incremented on every change: readers key their result caches by it."""
        for t in templates:
            self.add(t)

    @classmethod
    def from_textures(
        cls,
        textures: TextureSource,
        vocabulary: Iterable[ItemSpec] | None = None,
        *,
        projection: BlockProjection | None = None,
    ) -> "IconLibrary":
        lib = cls()
        for spec in vocabulary if vocabulary is not None else default_vocabulary():
            t = build_template(textures, spec, projection)
            if t is not None:
                lib.add(t)
        return lib

    def add(self, template: ItemTemplate) -> None:
        if template.rgba.shape != (ICON, ICON, 4):
            raise ValueError("item templates are 16 x 16 RGBA")
        self._by_key[(template.item, template.variant, template.kind)] = template
        self._stack = None
        self.version += 1

    def capture(self, item: ItemId, observed_rgb: np.ndarray, item_mask: np.ndarray, *, variant: str | None = None, source: str = "capture") -> ItemTemplate:
        """Add a template measured from a real frame (``observed_rgb`` area-sampled, ``item_mask`` = item pixels)."""
        rgba = np.zeros((ICON, ICON, 4), np.float32)
        rgba[..., :3] = np.nan_to_num(observed_rgb.astype(np.float32))
        rgba[..., 3] = np.where(item_mask, 255.0, 0.0)
        t = ItemTemplate(item, variant, rgba, IconKind.CAPTURED, source=source, glint=glint_capable(item, variant))
        self.add(t)
        return t

    def templates(self) -> list[ItemTemplate]:
        """Active templates: a captured template hides derived ones for the same item and variant."""
        captured = {(i, v) for (i, v, k) in self._by_key if k is IconKind.CAPTURED}
        return [t for (i, v, k), t in self._by_key.items() if k is IconKind.CAPTURED or (i, v) not in captured]

    def __len__(self) -> int:
        return len(self.templates())

    def items(self) -> set[ItemId]:
        return {t.item for t in self.templates()}

    def get(self, item: ItemId, variant: str | None = None) -> ItemTemplate | None:
        for t in self.templates():
            if t.item == item and t.variant == variant:
                return t
        return None

    def stacks(self, area: bool) -> tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]:
        """(templates, rgb (N,16,16,3), alpha 0..1 (N,16,16,1), glint flag (N,1,1,1)) for centre- or area-sampled matching."""
        if self._stack is None:
            self._stack = {}
            for flag in (False, True):
                ts = [t for t in self.templates() if t.area_sampled == flag]
                rgb = np.stack([t.rgba[..., :3] for t in ts]) if ts else np.zeros((0, ICON, ICON, 3), np.float32)
                alpha = np.stack([t.rgba[..., 3:4] / 255.0 for t in ts]) if ts else np.zeros((0, ICON, ICON, 1), np.float32)
                glint = np.array([1.0 if t.glint else 0.0 for t in ts], np.float32).reshape(-1, 1, 1, 1)
                self._stack[flag] = (ts, rgb.astype(np.float32), alpha.astype(np.float32), glint)
        return self._stack[area]

    # -- persistence (captured templates only; derived ones are rebuilt from the jar) ------------------------------
    def save_captured(self, path: Path | str) -> Path:
        caps = [t for t in self._by_key.values() if t.kind is IconKind.CAPTURED]
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(
            p,
            items=np.array([t.item for t in caps], dtype=str),
            variants=np.array([t.variant or "" for t in caps], dtype=str),
            rgba=np.stack([t.rgba for t in caps]) if caps else np.zeros((0, ICON, ICON, 4), np.float32),
        )
        return p

    def load_captured(self, path: Path | str) -> int:
        p = Path(path)
        if not p.is_file():
            return 0
        data = np.load(p, allow_pickle=False)
        n = 0
        for item, var, rgba in zip(data["items"], data["variants"], data["rgba"]):
            self.add(ItemTemplate(str(item), str(var) or None, rgba.astype(np.float32), IconKind.CAPTURED, source=str(p), glint=glint_capable(str(item), str(var) or None)))
            n += 1
        return n


# -- matching ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class IconMatch:
    """Outcome of matching one 16 x 16 icon area."""

    state: str  # "empty" | "item" | "unknown"
    item: ItemId | None = None
    variant: str | None = None
    score: float = 0.0
    runner_up: float = 0.0
    empty_score: float = 0.0
    approximate: bool = False
    detail: str = ""
    background_width: float = 0.0  # mean width (0..255) of the background interval: translucent slots are wide
    confidence_cap: float = 1.0  # ambiguity cap (dark scene behind a translucent slot, potion family)
    family: tuple[str, ...] | None = None  # variants the icon cannot tell apart (potion durations)

    @property
    def confidence(self) -> float:
        if self.state == "unknown":
            return 0.0
        if self.state == "empty":
            # behind a translucent background a dark unrecognised icon can pass for an empty slot
            conf = max(0.0, min(1.0, self.score * (1.0 - 0.5 * self.background_width / 255.0)))
            return min(conf, self.confidence_cap)
        gap = self.score - self.runner_up
        conf = self.score if gap >= 0.15 else self.score * (0.7 + 2.0 * max(0.0, gap))
        conf = max(0.0, min(1.0, conf))
        conf = min(conf, 0.85) if self.approximate else conf
        return min(conf, self.confidence_cap)


class IconMatcher:
    """Matches observed icon areas against an :class:`IconLibrary` and an empty-slot hypothesis."""

    def __init__(self, library: IconLibrary, *, tol_flat: float = 30, tol_block: float = 56, accept_flat: float = 0.94,
                 accept_block: float = 0.80, accept_empty: float = 0.97, margin: float = 0.04, min_opaque: int = 6,
                 tol_background: float = 24, min_discriminative: float = 0.25, min_contradicting: int = 6,
                 tight_residual: float = 10.0, glint_rgb_max: tuple[int, int, int] = (72, 24, 168),
                 empty_dark_margin: float = 24, empty_dark_fraction: float = 0.5, empty_dark_confidence: float = 0.5,
                 wide_background: float = 64.0) -> None:
        self.library = library
        self.glint = np.asarray(glint_rgb_max, np.float32).reshape(1, 1, 1, 3)
        self.empty_dark_margin = empty_dark_margin
        self.empty_dark_fraction = empty_dark_fraction
        self.empty_dark_confidence = empty_dark_confidence
        self.wide_background = wide_background
        self.tight_residual = tight_residual
        self.min_discriminative = min_discriminative
        self.min_contradicting = min_contradicting
        self.tol_flat = tol_flat
        self.tol_block = tol_block
        self.accept_flat = accept_flat
        self.accept_block = accept_block
        self.accept_empty = accept_empty
        self.margin = margin
        self.min_opaque = min_opaque
        self.tol_background = tol_background

    def _scores(self, obs: np.ndarray, background: Interval, exclude: np.ndarray, area: bool, tol: float) -> tuple[list[ItemTemplate], np.ndarray, np.ndarray]:
        """Agreement of ``obs`` (already un-highlighted) with every template drawn over ``background``.

        Each template is an interval too: ``rgb * a + background * (1 - a)``, so opaque texels
        predict their colour, transparent ones the background, and the soft edges of 3-D block
        icons a range between the two.
        """
        ts, rgb, alpha, glint = self.library.stacks(area)
        if not ts:
            return [], np.zeros(0), np.zeros(0, int)
        lo = background.lo[None] * (1 - alpha) + rgb * alpha
        hi = background.hi[None] * (1 - alpha) + rgb * alpha
        constrained = ((hi - lo).max(axis=-1) <= 127.5) & ~exclude[None]  # judged without the glint range
        hi = hi + glint * self.glint * alpha  # additive glint over the item's own pixels
        with np.errstate(invalid="ignore"):
            ok = np.maximum(lo - obs[None], obs[None] - hi).max(axis=-1) <= tol  # (N,16,16)
        n = constrained.sum(axis=(1, 2))
        agree = (ok & constrained).sum(axis=(1, 2))
        opaque_n = ((alpha[..., 0] >= OPAQUE) & ~exclude[None]).sum(axis=(1, 2))
        scores = np.where(n > 0, agree / np.maximum(n, 1), 0.0)
        return ts, scores, opaque_n

    @staticmethod
    def _residual(obs: np.ndarray, rgb: np.ndarray, glint: bool, glint_max: np.ndarray | None = None) -> np.ndarray:
        """Per-pixel distance of ``obs`` from a template colour (from the interval [rgb, rgb + glint] if glinted)."""
        if not glint:
            return np.abs(obs - rgb).max(axis=-1)
        g = glint_max if glint_max is not None else np.zeros(3, np.float32)
        return np.maximum(np.maximum(rgb - obs, obs - (rgb + g)), 0.0).max(axis=-1)

    def template_agreement(self, centres: np.ndarray, area: np.ndarray | None, background: Interval, template: ItemTemplate, *, highlight: float = 0.0) -> tuple[np.ndarray, np.ndarray]:
        """(agrees, constrained) masks (16 x 16) of one template drawn over ``background``."""
        raw = area if (template.area_sampled and area is not None) else centres
        obs = (raw - 255.0 * highlight) / (1.0 - highlight) if highlight > 0 else raw
        a = template.rgba[..., 3:4] / 255.0
        rgb = template.rgba[..., :3]
        lo = background.lo * (1 - a) + rgb * a
        hi = background.hi * (1 - a) + rgb * a
        constrained = (hi - lo).max(axis=-1) <= 127.5
        if template.glint:
            hi = hi + self.glint.reshape(1, 1, 3) * a
        tol = self.tol_block if template.area_sampled else self.tol_flat
        with np.errstate(invalid="ignore"):
            ok = np.maximum(lo - obs, obs - hi).max(axis=-1) <= tol
        return ok, constrained

    def empty_match(self, background: Interval, obs: np.ndarray, score: float, runner_up: float = 0.0, exclude: np.ndarray | None = None) -> IconMatch:
        """An EMPTY result with its ambiguity: behind a translucent slot over a dark scene the pixels
        hug the background's lower bound, where a dark unrecognised icon looks the same, so the
        confidence is capped below the world model's slot floor."""
        bgc = background.constrained()
        if exclude is not None:
            bgc = bgc & ~exclude
        width = float((background.hi - background.lo).max(axis=-1)[bgc].mean()) if bgc.any() else 255.0
        cap = 1.0
        if width > self.wide_background and bgc.any():
            with np.errstate(invalid="ignore"):
                near_lo = (obs - background.lo).max(axis=-1) <= self.empty_dark_margin
            if float(near_lo[bgc].mean()) >= self.empty_dark_fraction:
                cap = self.empty_dark_confidence
        detail = "translucent slot over a dark scene: a dark unknown item would look the same" if cap < 1.0 else ""
        return IconMatch("empty", score=score, runner_up=runner_up, empty_score=score, background_width=width, detail=detail, confidence_cap=cap)

    def match(
        self,
        centres: np.ndarray,
        area: np.ndarray | None,
        background: Interval,
        *,
        exclude: np.ndarray | None = None,
        highlight: float = 0.0,
    ) -> IconMatch:
        """Best explanation of a 16x16 icon area: empty, an item, or unknown.

        ``background`` is what the slot shows without an item; ``exclude`` masks pixels
        covered by the stack count or durability bar; ``highlight`` is the alpha of a
        white hover highlight drawn over the slot (0 when not hovered).
        """
        if np.isnan(centres).any():
            return IconMatch("unknown", detail="icon area outside the frame")
        ex = np.zeros((ICON, ICON), bool) if exclude is None else exclude
        # a hover highlight blends white over the slot: undo it on the observation instead
        k = 1.0 / (1.0 - highlight) if highlight > 0 else 1.0
        un = (lambda o: (o - 255.0 * highlight) * k) if highlight > 0 else (lambda o: o)
        c_obs = un(centres)
        bgc_all = background.constrained()
        bgc = bgc_all & ~ex
        empty = 0.0
        if bgc.sum() > 0:
            empty = float((background.agree(c_obs, self.tol_background) & bgc).sum() / bgc.sum())
        cands: list[tuple[float, ItemTemplate, int]] = []
        bg_ok_by_kind: dict[bool, np.ndarray] = {}
        obs_by_kind: dict[bool, np.ndarray] = {}
        for flag, raw in ((False, centres), (True, area if area is not None else centres)):
            obs = un(raw)
            obs_by_kind[flag] = obs
            bg_ok = background.agree(obs, self.tol_background)
            bg_ok_by_kind[flag] = bg_ok
            tol = self.tol_block if flag else self.tol_flat
            ts, scores, opaque_n = self._scores(obs, background, ex, flag, tol)
            for t, s, on in zip(ts, scores, opaque_n):
                if on >= self.min_opaque:
                    cands.append((float(s), t, int(on)))
        cands.sort(key=lambda c: (-c[0], -c[2]))
        # refine the leaders by how tightly each fits its *own* opaque pixels (what tells items apart)
        top = cands[:5]
        tight: list[float] = []
        for sc_, t, on in top:
            own = (t.rgba[..., 3] >= OPAQUE * 255.0) & ~ex
            res = self._residual(obs_by_kind[t.area_sampled][own], t.rgba[..., :3][own], t.glint, self.glint.reshape(3))
            tight.append(float((res <= self.tight_residual).mean()) if res.size else 0.0)
        order = sorted(range(len(top)), key=lambda i: (-top[i][0], -tight[i]))
        best = top[order[0]] if top else None
        best_tight = tight[order[0]] if top else 0.0
        second_item = top[order[1]][0] if len(order) > 1 else 0.0
        second_tight = tight[order[1]] if len(order) > 1 else 0.0
        if best is not None:
            t = best[1]
            accept = self.accept_block if t.approximate else self.accept_flat
            # does the item's own area contradict "empty"? (decisive pixels, not the whole slot)
            own = (t.rgba[..., 3] >= OPAQUE * 255.0) & ~ex
            empty_on_own = float(bg_ok_by_kind[t.area_sampled][own].mean()) if own.any() else 1.0
            contradicting = int((~bg_ok_by_kind[t.area_sampled] & own).sum())
            decisive = (1.0 - empty_on_own) >= self.min_discriminative and contradicting >= self.min_contradicting
            if not decisive and own.sum() >= self.min_opaque:
                # behind a translucent background almost any dark pixel is "consistent with empty";
                # a textured template that fits pixel-tight is still overwhelming evidence
                texture = float(t.rgba[..., :3][own].std())
                decisive = best_tight >= 0.95 and texture >= 12.0
            separated = best[0] - second_item >= self.margin or (best_tight - second_tight >= 0.3 and best_tight >= 0.9)
            few = best[2] < 12 and best_tight < 0.95  # little evidence left after masking the count: demand a tight fit
            if best[0] >= accept and separated and decisive and not few:
                runner = second_item if best[0] - second_item >= self.margin else max(0.0, best[0] - (best_tight - second_tight) / 2)
                fam = variant_family(t.item, t.variant)
                cap = AMBIGUOUS_VARIANT_CONFIDENCE if fam is not None else 1.0
                detail = f"variant known only up to its family {fam}" if fam is not None else ""
                return IconMatch("item", t.item, t.variant, best[0], runner, empty, t.approximate, detail, confidence_cap=cap, family=fam)
        top_item = best[0] if best is not None else 0.0
        if empty >= self.accept_empty and empty - top_item >= self.margin:
            return self.empty_match(background, c_obs, empty, top_item, ex)
        name = best[1].item if best is not None else None
        return IconMatch("unknown", score=top_item, runner_up=second_item, empty_score=empty, detail=f"no confident match (best {name} {top_item:.2f}, empty {empty:.2f})")
