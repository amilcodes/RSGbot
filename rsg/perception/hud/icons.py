"""Item icon templates and the slot icon matcher.

Inventory icons in 1.16.1 come in three shapes, decided by the item's model
(``models/item/<name>.json`` in the user's jar):

* **Flat** (``item/generated``, ``item/handheld``): the item texture layers drawn 1:1 at
  GUI scale with full brightness. A template is exact: every opaque texel is one GUI
  unit of known colour. Layered items are composited (potions tint ``layer0`` with the
  potion colour).
* **Block** (a block model with cube elements): rendered in 3-D at *screen* resolution
  with the client's GUI lighting. :mod:`rsg.perception.hud.blocks` reproduces the render
  exactly from the jar's model (validated on a live client); the matcher compares it per
  screen pixel at the frame's GUI scale. Per-machine face factors are calibratable
  (:class:`BlockProjection`, :func:`rsg.perception.hud.calibration.fit_block_projection`).
  The 16 x 16 ``rgba`` of a block template is only an area-averaged fallback (loose
  tolerance, capped confidence) for callers without native pixels.
* **Special** (``builtin/entity``: beds, shields, chests): no template can be derived
  from textures; they are recognised only from captured templates (the practice mod's
  known inventories, stored per machine by :mod:`rsg.perception.hud.calibration`; at the
  capture's GUI scale they are compared per screen pixel as well).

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

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, model_validator

from rsg.core.items import IRREPLACEABLE_ITEMS, KIT_CRITICAL_ITEMS, ItemId
from rsg.core.knowledge import FactBase

from .blocks import LIGHTMAP_FULL, BlockModel, area_average, block_model_from_chain, face_role, gui_light, render_block_gui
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
    "minecraft:flint", "minecraft:flint_and_steel", "minecraft:shears", "minecraft:bucket", "minecraft:water_bucket",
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
    # every wood the route may chop (the oak entries are above), and the foods it eats or cooks
    "minecraft:spruce_log", "minecraft:birch_log", "minecraft:jungle_log", "minecraft:acacia_log",
    "minecraft:dark_oak_log", "minecraft:crimson_stem", "minecraft:warped_stem", "minecraft:spruce_planks",
    "minecraft:birch_planks", "minecraft:jungle_planks", "minecraft:acacia_planks", "minecraft:dark_oak_planks",
    "minecraft:crimson_planks", "minecraft:warped_planks", "minecraft:cooked_beef", "minecraft:cooked_porkchop",
    "minecraft:cooked_mutton", "minecraft:cooked_chicken", "minecraft:cooked_salmon", "minecraft:cooked_cod",
    "minecraft:baked_potato", "minecraft:beef", "minecraft:porkchop", "minecraft:mutton", "minecraft:chicken",
    "minecraft:salmon", "minecraft:cod", "minecraft:potato", "minecraft:carrot", "minecraft:apple",
    "minecraft:golden_carrot", "minecraft:golden_apple", "minecraft:melon_slice", "minecraft:sweet_berries",
    # incidental pickups of the early game: stone variants dug by staircases and tunnels, saplings and
    # seeds from leaves and grass. Outside the vocabulary their slots read UNKNOWN, and one unknown
    # player slot fails every count and craft (live FULL_to_nether F1 2026-10-07: craft_kit failed
    # motor.screen_unreadable 5x holding 24 cobblestone next to granite / diorite / andesite)
    "minecraft:granite", "minecraft:diorite", "minecraft:andesite", "minecraft:sandstone", "minecraft:red_sand",
    "minecraft:clay_ball", "minecraft:lapis_lazuli", "minecraft:wheat_seeds", "minecraft:oak_sapling",
    "minecraft:birch_sapling", "minecraft:spruce_sapling", "minecraft:jungle_sapling", "minecraft:acacia_sapling",
    "minecraft:dark_oak_sapling",
    # everything else an early game picks up or loots (P0-1, 2026-10-07): stones and soils a staircase digs,
    # flowers and plants walked over, seeds, foods and mob drops, ore drops, fish buckets, wool of the natural
    # sheep colours, gear from village / shipwreck / ruined-portal / buried-treasure chests, and the 1.16.1
    # piglin barters. Each one is checked against the client jar by ``rsg.perception.hud.icon_bench``.
    "minecraft:mossy_cobblestone", "minecraft:coarse_dirt", "minecraft:red_sandstone", "minecraft:terracotta",
    "minecraft:dandelion", "minecraft:poppy",
    "minecraft:blue_orchid", "minecraft:allium", "minecraft:azure_bluet", "minecraft:red_tulip", "minecraft:orange_tulip",
    "minecraft:white_tulip", "minecraft:pink_tulip", "minecraft:oxeye_daisy", "minecraft:cornflower",
    "minecraft:lily_of_the_valley", "minecraft:sunflower", "minecraft:lilac", "minecraft:rose_bush", "minecraft:peony",
    "minecraft:sugar_cane", "minecraft:kelp", "minecraft:bamboo", "minecraft:cactus", "minecraft:lily_pad",
    "minecraft:brown_mushroom", "minecraft:red_mushroom", "minecraft:cocoa_beans", "minecraft:pumpkin",
    "minecraft:beetroot_seeds", "minecraft:pumpkin_seeds", "minecraft:melon_seeds",
    "minecraft:rabbit", "minecraft:cooked_rabbit", "minecraft:beetroot", "minecraft:poisonous_potato",
    "minecraft:dried_kelp", "minecraft:cookie", "minecraft:pumpkin_pie", "minecraft:mushroom_stew",
    "minecraft:rabbit_stew", "minecraft:beetroot_soup", "minecraft:tropical_fish", "minecraft:pufferfish",
    "minecraft:spider_eye", "minecraft:egg", "minecraft:ink_sac", "minecraft:slime_ball", "minecraft:rabbit_hide",
    "minecraft:rabbit_foot", "minecraft:redstone", "minecraft:diamond", "minecraft:emerald",
    "minecraft:milk_bucket", "minecraft:cod_bucket", "minecraft:salmon_bucket", "minecraft:pufferfish_bucket",
    "minecraft:tropical_fish_bucket", "minecraft:black_wool", "minecraft:gray_wool", "minecraft:light_gray_wool",
    "minecraft:brown_wool", "minecraft:pink_wool", "minecraft:paper", "minecraft:book", "minecraft:tnt",
    "minecraft:wooden_hoe", "minecraft:stone_hoe", "minecraft:iron_hoe", "minecraft:wooden_sword",
    "minecraft:iron_sword", "minecraft:golden_sword", "minecraft:golden_pickaxe", "minecraft:golden_axe",
    "minecraft:golden_shovel", "minecraft:golden_hoe", "minecraft:golden_chestplate", "minecraft:golden_leggings",
    "minecraft:diamond_pickaxe", "minecraft:diamond_axe", "minecraft:diamond_shovel", "minecraft:glistering_melon_slice",
    "minecraft:saddle", "minecraft:heart_of_the_sea", "minecraft:prismarine_crystals", "minecraft:experience_bottle",
    "minecraft:enchanted_book", "minecraft:glowstone_dust", "minecraft:nether_brick", "minecraft:nether_wart",
    "minecraft:crimson_fungus", "minecraft:warped_fungus", "minecraft:ghast_tear", "minecraft:shroomlight",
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


DAMAGEABLE_ITEMS: frozenset[ItemId] = frozenset(
    {"minecraft:bow", "minecraft:crossbow", "minecraft:fishing_rod", "minecraft:trident", "minecraft:shield",
     "minecraft:flint_and_steel", "minecraft:shears", "minecraft:elytra", "minecraft:carrot_on_a_stick",
     "minecraft:warped_fungus_on_a_stick"}
)


def damageable(item: ItemId) -> bool:
    """Can this item's slot show a durability bar (tools, weapons, armour and the listed gear)?"""
    return item in DAMAGEABLE_ITEMS or item.endswith(ENCHANTABLE_SUFFIXES)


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


LEGACY_SHADES = (1.0, 0.8, 0.6)
"""Guessed face factors of the first (unvalidated) projection; records carrying exactly these are
read as "not measured" so the client's GUI lighting applies."""


class BlockProjection(BaseModel):
    """GUI display of a block item (see :mod:`rsg.perception.hud.blocks`), calibratable per machine.

    ``rot_*`` / ``scale`` are the ``block/block`` GUI display transform, used when an item model
    chain carries no ``display.gui`` of its own. Face colours are the texel times the client's
    GUI lighting factor (top 0.928, left 0.696, right 0.400) times ``brightness`` (the full-light
    lightmap entry, 0.99) unless a measured factor is set: ``shade_top`` / ``shade_left`` /
    ``shade_right`` are complete texel -> screen factors fitted from frames of known inventories
    (:func:`rsg.perception.hud.blocks.fit_block_shading`); None means "not measured".
    ``supersample`` is the GUI scale of the 16 x 16 area template used where no native pixels
    are available.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    rot_x_deg: float = 30.0
    rot_y_deg: float = 225.0
    scale: float = 0.625
    shade_top: float | None = None
    shade_left: float | None = None
    shade_right: float | None = None
    brightness: float = LIGHTMAP_FULL
    supersample: int = 4

    @model_validator(mode="before")
    @classmethod
    def _legacy(cls, data: Any) -> Any:
        if isinstance(data, dict) and tuple(data.get(k) for k in ("shade_top", "shade_left", "shade_right")) == LEGACY_SHADES:
            data = {k: v for k, v in data.items() if k not in ("shade_top", "shade_left", "shade_right")}
        return data

    @property
    def measured(self) -> bool:
        return any(v is not None for v in (self.shade_top, self.shade_left, self.shade_right))

    def face_factor(self, rotation: np.ndarray, normal: np.ndarray) -> float:
        """Texel -> screen colour factor of a face (model-space ``normal``) under GUI ``rotation``."""
        role = face_role(rotation, np.asarray(normal, np.float64))
        override = {"top": self.shade_top, "left": self.shade_left, "right": self.shade_right}.get(role)
        if override is not None:
            return float(override)
        return gui_light(rotation, normal) * self.brightness


@dataclass(frozen=True)
class ItemTemplate:
    """A recognisable icon: RGBA float32 (16, 16, 4) at one value per GUI unit."""

    item: ItemId
    variant: str | None
    rgba: np.ndarray
    kind: IconKind
    source: str = ""
    glint: bool = False  # may carry the additive enchantment glint
    block: BlockModel | None = None  # 3-D block items: the model, rendered at native resolution per GUI scale
    projection: BlockProjection | None = None
    native_rgba: np.ndarray | None = None  # captured at screen resolution: (16 * native_scale)^2 RGBA, alpha 0 / 255
    native_scale: int = 0

    @property
    def approximate(self) -> bool:
        """The 16 x 16 ``rgba`` is an approximation (a 3-D render averaged at one reference scale)."""
        return self.kind is IconKind.BLOCK

    @property
    def native(self) -> bool:
        """A 3-D block render: compared at native pixel resolution at any GUI scale."""
        return self.kind is IconKind.BLOCK and self.block is not None

    def native_at(self, scale: int) -> bool:
        """Compared per screen pixel at GUI ``scale`` (block renders always, native captures at their own scale)."""
        return self.native or (self.native_rgba is not None and self.native_scale == scale)

    def render(self, scale: int) -> np.ndarray:
        """RGBA float32 ``(16 * scale, 16 * scale, 4)`` as drawn at GUI ``scale`` (block items exactly,
        native captures at their scale; otherwise the 16 x 16 template nearest-neighbour upscaled)."""
        if self.native_rgba is not None and self.native_scale == scale:
            return self.native_rgba.astype(np.float32)
        if self.block is not None:
            return render_block_gui(self.block, self.projection or BlockProjection(), scale)  # type: ignore[return-value]
        s = max(1, int(scale))
        return np.kron(self.rgba, np.ones((s, s, 1), np.float32)) if s > 1 else self.rgba.copy()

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
    block: BlockModel | None = None  # elements with resolved textures and the GUI display transform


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
    chain: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = model
    depth = 0
    while cur is not None and depth < max_depth:
        chain.append(cur)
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
            return ResolvedModel("block", faces=faces, parents=parents, block=block_model_from_chain(textures, chain, merged))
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


def render_block_icon(face_textures: dict[str, np.ndarray], proj: BlockProjection) -> np.ndarray:
    """A full cube's 16 x 16 area template: the exact GUI render at GUI scale ``proj.supersample``,
    averaged per GUI unit (colour over covered pixels, alpha = coverage). Native-resolution
    matching uses :func:`rsg.perception.hud.blocks.render_block_gui` instead."""
    model = BlockModel.cube({k: v for k, v in face_textures.items() if v is not None})
    s = max(1, proj.supersample)
    return area_average(render_block_gui(model, proj, s), s)  # type: ignore[arg-type]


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
        p = proj or BlockProjection()
        model = res.block
        if model is None:
            faces = {k: textures.texture(v) for k, v in res.faces.items()}
            faces = {k: v for k, v in faces.items() if v is not None}
            if not faces:
                return None
            model = BlockModel.cube(faces)
        s = max(1, p.supersample)
        rgba = area_average(render_block_gui(model, p, s), s)  # type: ignore[arg-type]
        return ItemTemplate(spec.item, None, rgba, IconKind.BLOCK, source=textures.describe(), block=model, projection=p)
    return None


# -- library -------------------------------------------------------------------------------------------------------


class IconLibrary:
    """Item templates stacked for vectorised matching. Captured templates override derived ones."""

    def __init__(self, templates: Iterable[ItemTemplate] = ()) -> None:
        self._by_key: dict[tuple[ItemId, str | None, IconKind], ItemTemplate] = {}
        self._stack: dict[tuple[bool, int], tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]] | None = None
        self._native: dict[int, tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]] | None = None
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
        self._native = None
        self.version += 1

    def capture(self, item: ItemId, observed_rgb: np.ndarray, item_mask: np.ndarray, *, variant: str | None = None, source: str = "capture",
                native_rgb: np.ndarray | None = None, native_mask: np.ndarray | None = None, scale: int = 0) -> ItemTemplate:
        """Add a template measured from a real frame (``observed_rgb`` area-sampled, ``item_mask`` = item pixels).

        ``native_rgb`` / ``native_mask`` (``16 * scale`` square) also keep the icon at screen resolution:
        at that GUI scale it is then compared pixel by pixel (exact on the machine it was captured on).
        """
        rgba = np.zeros((ICON, ICON, 4), np.float32)
        rgba[..., :3] = np.nan_to_num(observed_rgb.astype(np.float32))
        rgba[..., 3] = np.where(item_mask, 255.0, 0.0)
        nat = None
        if native_rgb is not None and native_mask is not None and scale >= 1 and native_rgb.shape[:2] == (ICON * scale, ICON * scale):
            nat = np.zeros((ICON * scale, ICON * scale, 4), np.float32)
            nat[..., :3] = np.nan_to_num(native_rgb.astype(np.float32))
            nat[..., 3] = np.where(native_mask, 255.0, 0.0)
        t = ItemTemplate(item, variant, rgba, IconKind.CAPTURED, source=source, glint=glint_capable(item, variant),
                         native_rgba=nat, native_scale=scale if nat is not None else 0)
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

    @staticmethod
    def _pack(ts: list[ItemTemplate], arrays: list[np.ndarray], size: int) -> tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]:
        rgb = np.stack([a[..., :3] for a in arrays]) if ts else np.zeros((0, size, size, 3), np.float32)
        alpha = np.stack([a[..., 3:4] / 255.0 for a in arrays]) if ts else np.zeros((0, size, size, 1), np.float32)
        glint = np.array([1.0 if t.glint else 0.0 for t in ts], np.float32).reshape(-1, 1, 1, 1)
        return ts, rgb.astype(np.float32), alpha.astype(np.float32), glint

    def stacks(self, area: bool, *, native_scale: int = 0) -> tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]:
        """(templates, rgb (N,16,16,3), alpha 0..1 (N,16,16,1), glint flag (N,1,1,1)) for centre- or area-sampled matching.

        ``native_scale`` > 0 leaves out the templates compared at native resolution at that GUI scale
        (:meth:`native_stack`).
        """
        if self._stack is None:
            self._stack = {}
        key = (area, native_scale)
        if key not in self._stack:
            ts = [t for t in self.templates() if t.area_sampled == area and not (native_scale and t.native_at(native_scale))]
            self._stack[key] = self._pack(ts, [t.rgba for t in ts], ICON)
        return self._stack[key]

    def native_stack(self, scale: int, step: int = 1) -> tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]:
        """Block templates rendered exactly at GUI ``scale``: rgb (N, n, n, 3), alpha (N, n, n, 1) with
        ``n = 16 * scale / step`` (every ``step``-th screen pixel: still exact values, fewer of them).

        Cached per (scale, step) until the library changes.
        """
        s = max(1, int(scale))
        k = max(1, int(step))
        if self._native is None:
            self._native = {}
        key = s * 1000 + k
        if key not in self._native:
            ts = [t for t in self.templates() if t.native_at(s)]
            off = k // 2
            self._native[key] = self._pack(ts, [t.render(s)[off::k, off::k] for t in ts], len(range(off, ICON * s, k)))
        return self._native[key]

    def reproject(self, projection: BlockProjection) -> int:
        """Re-render every derived block template under ``projection`` (a calibrated shading fit).

        Captured templates are untouched. Returns the number of templates re-rendered.
        """
        n = 0
        for key, t in list(self._by_key.items()):
            if t.kind is IconKind.BLOCK and t.block is not None:
                s = max(1, projection.supersample)
                rgba = area_average(render_block_gui(t.block, projection, s), s)  # type: ignore[arg-type]
                self._by_key[key] = ItemTemplate(t.item, t.variant, rgba, t.kind, source=t.source, glint=t.glint, block=t.block, projection=projection)
                n += 1
        self._stack = None
        self._native = None
        self.version += 1
        return n

    # -- persistence (captured templates only; derived ones are rebuilt from the jar) ------------------------------
    def save_captured(self, path: Path | str) -> Path:
        """Captured templates to ``.npz`` (16 x 16 templates, plus ``native_<i>`` arrays for native captures)."""
        caps = [t for t in self._by_key.values() if t.kind is IconKind.CAPTURED]
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        natives = {f"native_{i}": t.native_rgba.astype(np.float32) for i, t in enumerate(caps) if t.native_rgba is not None}
        np.savez_compressed(
            p,
            items=np.array([t.item for t in caps], dtype=str),
            variants=np.array([t.variant or "" for t in caps], dtype=str),
            rgba=np.stack([t.rgba for t in caps]) if caps else np.zeros((0, ICON, ICON, 4), np.float32),
            native_scales=np.array([t.native_scale if t.native_rgba is not None else 0 for t in caps], dtype=np.int64),
            **natives,
        )
        return p

    def load_captured(self, path: Path | str) -> int:
        p = Path(path)
        if not p.is_file():
            return 0
        data = np.load(p, allow_pickle=False)
        scales = data["native_scales"] if "native_scales" in data.files else np.zeros(len(data["items"]), np.int64)
        n = 0
        for i, (item, var, rgba) in enumerate(zip(data["items"], data["variants"], data["rgba"])):
            sc = int(scales[i]) if i < len(scales) else 0
            nat = data[f"native_{i}"].astype(np.float32) if sc > 0 and f"native_{i}" in data.files else None
            self.add(ItemTemplate(str(item), str(var) or None, rgba.astype(np.float32), IconKind.CAPTURED, source=str(p),
                                  glint=glint_capable(str(item), str(var) or None), native_rgba=nat, native_scale=sc if nat is not None else 0))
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


def upsample(arr: np.ndarray, scale: int) -> np.ndarray:
    """Repeat each GUI unit ``scale`` times along both axes (16 x 16 [...] -> 16s x 16s [...])."""
    if scale <= 1:
        return arr
    return np.repeat(np.repeat(arr, scale, axis=0), scale, axis=1)


def upsample_interval(iv: Interval, scale: int) -> Interval:
    return Interval(upsample(iv.lo, scale), upsample(iv.hi, scale))


@dataclass
class _View:
    """One sampling of the icon area: per GUI unit (centres / area) or per pixel (native)."""

    obs: np.ndarray
    background: Interval
    exclude: np.ndarray
    bg_ok: np.ndarray
    unit: float  # pixels per GUI unit (1, or scale^2 for native)
    stack: tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray]
    tol: float
    native: bool


class IconMatcher:
    """Matches observed icon areas against an :class:`IconLibrary` and an empty-slot hypothesis.

    Flat sprites are compared per GUI unit (centre samples), captured templates per GUI unit
    (area averages), and 3-D block items, when the slot's native pixels are given, per screen
    pixel against the exact render at the frame's GUI scale (``tol_native`` / ``accept_native``).
    Without native pixels block items fall back to their approximate 16 x 16 area templates
    (``tol_block`` / ``accept_block``, confidence capped).
    """

    def __init__(self, library: IconLibrary, *, tol_flat: float = 30, tol_block: float = 56, accept_flat: float = 0.94,
                 accept_block: float = 0.80, accept_empty: float = 0.97, margin: float = 0.04, min_opaque: int = 6,
                 tol_background: float = 24, min_discriminative: float = 0.25, min_contradicting: int = 6,
                 tight_residual: float = 10.0, glint_rgb_max: tuple[int, int, int] = (72, 24, 168),
                 empty_dark_margin: float = 24, empty_dark_fraction: float = 0.5, empty_dark_confidence: float = 0.5,
                 wide_background: float = 64.0, tol_native: float = 20, accept_native: float = 0.92, native_max_scale: int = 4) -> None:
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
        self.tol_native = tol_native
        self.accept_flat = accept_flat
        self.accept_block = accept_block
        self.accept_native = accept_native
        self.native_max_scale = native_max_scale
        self._binary_cache: dict[tuple[int, int, int], bool] = {}
        self.accept_empty = accept_empty
        self.margin = margin
        self.min_opaque = min_opaque
        self.tol_background = tol_background

    def _scores(self, obs: np.ndarray, background: Interval, exclude: np.ndarray, stack: tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray], tol: float, binary: bool = False) -> tuple[list[ItemTemplate], np.ndarray, np.ndarray]:
        """Agreement of ``obs`` (already un-highlighted) with every template drawn over ``background``.

        Each template is an interval too: ``rgb * a + background * (1 - a)``, so opaque texels
        predict their colour, transparent ones the background, and partly covered GUI units of
        area templates a range between the two.
        """
        ts, rgb, alpha, glint = stack
        if not ts:
            return [], np.zeros(0), np.zeros(0, int)
        if binary:
            # opaque-or-transparent templates without glint (native renders): one distance per pixel
            opaque = alpha[..., 0] >= 0.5
            with np.errstate(invalid="ignore"):
                near = np.abs(obs[None] - rgb).max(axis=-1) <= tol
            bg_con = background.constrained() & ~exclude
            bg_ok = background.agree(obs, tol) & bg_con
            ok_c = np.where(opaque, near & ~exclude[None], bg_ok[None])
            con = np.where(opaque, ~exclude[None], bg_con[None])
            n = con.sum(axis=(1, 2))
            agree = ok_c.sum(axis=(1, 2))
            opaque_n = (opaque & ~exclude[None]).sum(axis=(1, 2))
            return ts, np.where(n > 0, agree / np.maximum(n, 1), 0.0), opaque_n
        lo = background.lo[None] * (1 - alpha) + rgb * alpha
        hi = background.hi[None] * (1 - alpha) + rgb * alpha
        constrained = ((hi - lo).max(axis=-1) <= 127.5) & ~exclude[None]  # judged without the glint range
        hi = hi + glint * self.glint * alpha  # additive glint over the item's own pixels
        with np.errstate(invalid="ignore"):
            ok = np.maximum(lo - obs[None], obs[None] - hi).max(axis=-1) <= tol  # (N,h,w)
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

    def _discriminated(self, views: list[_View], a: tuple[float, ItemTemplate, float, int, int], b: tuple[float, ItemTemplate, float, int, int], own_a: np.ndarray, own_b: np.ndarray) -> bool:
        """Two leaders that share most pixels (a stone and a wooden pickaxe: same handle, different head):
        on the pixels where their colours clearly differ, ``a`` must fit tightly and ``b`` must not."""
        if a[3] != b[3]:
            return False
        v = views[a[3]]
        ra, rb = v.stack[1][a[4]], v.stack[1][b[4]]
        differ = own_a & own_b & (np.abs(ra - rb).max(axis=-1) > 2 * self.tight_residual)
        if float(differ.sum()) / v.unit < self.min_opaque:
            return False
        g = self.glint.reshape(3)
        plain_a = float((self._residual(v.obs[differ], ra[differ], False) <= self.tight_residual).mean())
        # an additive glint would raise ``a``'s pixels too: a tight plain fit means no glint on this icon
        glinted = plain_a < 0.9
        fit_a = float((self._residual(v.obs[differ], ra[differ], a[1].glint and glinted, g) <= self.tight_residual).mean())
        fit_b = float((self._residual(v.obs[differ], rb[differ], b[1].glint and glinted, g) <= self.tight_residual).mean())
        return fit_a >= 0.9 and fit_b <= 0.3

    def _binary(self, stack: tuple[list[ItemTemplate], np.ndarray, np.ndarray, np.ndarray], scale: int) -> bool:
        """Are all templates of a native stack fully opaque or fully transparent per pixel, without glint?"""
        key = (self.library.version, scale, stack[1].shape[1])
        hit = self._binary_cache.get(key)
        if hit is None:
            a = stack[2]
            hit = bool(np.all((a == 0) | (a == 1)) and not stack[3].any())
            self._binary_cache = {key: hit}
        return hit

    @staticmethod
    def _native_ok(native: np.ndarray | None) -> int:
        """The GUI scale of a native icon sample (0 when unusable)."""
        if native is None or native.ndim != 3 or native.shape[0] != native.shape[1] or native.shape[0] % ICON:
            return 0
        if np.isnan(native).any():
            return 0
        return native.shape[0] // ICON

    def template_agreement(self, centres: np.ndarray, area: np.ndarray | None, background: Interval, template: ItemTemplate, *, highlight: float = 0.0, native: np.ndarray | None = None) -> tuple[np.ndarray, np.ndarray]:
        """(agrees, constrained) masks (16 x 16 GUI units) of one template drawn over ``background``.

        A natively compared block template agrees in a GUI unit when at least 3/4 of the unit's
        constrained pixels agree; the unit is constrained when all its pixels are.
        """
        s = self._native_ok(native)
        if s and template.native_at(s):
            assert native is not None
            obs = (native - 255.0 * highlight) / (1.0 - highlight) if highlight > 0 else native
            r = template.render(s)
            a = r[..., 3:4] / 255.0
            bg = upsample_interval(background, s)
            lo = bg.lo * (1 - a) + r[..., :3] * a
            hi = bg.hi * (1 - a) + r[..., :3] * a
            con = (hi - lo).max(axis=-1) <= 127.5
            with np.errstate(invalid="ignore"):
                ok = np.maximum(lo - obs, obs - hi).max(axis=-1) <= self.tol_native
            con_u = con.reshape(ICON, s, ICON, s).all(axis=(1, 3))
            good = (ok & con).reshape(ICON, s, ICON, s).sum(axis=(1, 3))
            tot = con.reshape(ICON, s, ICON, s).sum(axis=(1, 3))
            ok_u = good >= 0.75 * np.maximum(tot, 1)
            return ok_u, con_u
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
        native: np.ndarray | None = None,
    ) -> IconMatch:
        """Best explanation of a 16x16 icon area: empty, an item, or unknown.

        ``background`` is what the slot shows without an item; ``exclude`` masks pixels
        covered by the stack count or durability bar; ``highlight`` is the alpha of a
        white hover highlight drawn over the slot (0 when not hovered). ``native`` is the
        icon area at screen resolution (RGB, ``16 * scale`` square): 3-D block items are
        then compared pixel by pixel against their exact render at that scale.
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
        s = self._native_ok(native)
        views: list[_View] = []
        for flag, raw in ((False, centres), (True, area if area is not None else centres)):
            obs = un(raw)
            views.append(_View(obs, background, ex, background.agree(obs, self.tol_background), 1.0,
                               self.library.stacks(flag, native_scale=s), self.tol_block if flag else self.tol_flat, False))
        if s:
            assert native is not None
            # large GUI scales: every k-th screen pixel (k * k fewer comparisons, values still exact)
            k = max(1, -(-s // self.native_max_scale))
            off = k // 2
            obs_n = un(native)[off::k, off::k]
            bg_full = upsample_interval(background, s)
            bg_n = Interval(bg_full.lo[off::k, off::k], bg_full.hi[off::k, off::k])
            ex_n = upsample(ex, s)[off::k, off::k]
            unit = (obs_n.shape[0] / ICON) ** 2
            views.append(_View(obs_n, bg_n, ex_n, bg_n.agree(obs_n, self.tol_background), float(unit), self.library.native_stack(s, k), self.tol_native, True))
        cands: list[tuple[float, ItemTemplate, float, int, int]] = []  # (score, template, opaque units, view, index)
        for vi, v in enumerate(views):
            ts, scores, opaque_n = self._scores(v.obs, v.background, v.exclude, v.stack, v.tol, binary=v.native and self._binary(v.stack, s))
            for idx, (t, sc_, on) in enumerate(zip(ts, scores, opaque_n)):
                units = float(on) / v.unit
                if units >= self.min_opaque:
                    cands.append((float(sc_), t, units, vi, idx))
        cands.sort(key=lambda c: (-c[0], -c[2]))
        # refine the leaders by how tightly each fits its *own* opaque pixels (what tells items apart)
        top = cands[:5]
        tight: list[float] = []
        owns: list[np.ndarray] = []
        for sc_, t, on, vi, idx in top:
            v = views[vi]
            rgb_t = v.stack[1][idx]
            own = (v.stack[2][idx][..., 0] >= OPAQUE) & ~v.exclude
            owns.append(own)
            res = self._residual(v.obs[own], rgb_t[own], t.glint, self.glint.reshape(3))
            tight.append(float((res <= self.tight_residual).mean()) if res.size else 0.0)
        # leaders within the margin of the top score are ranked by their tight fit (a template that fits
        # its own pixels exactly beats one that is merely consistent; float ties never decide)
        lead = top[0][0] if top else 0.0
        order = sorted(range(len(top)), key=lambda i: (-(top[i][0] >= lead - self.margin), -tight[i], -top[i][0]))
        best = top[order[0]] if top else None
        best_tight = tight[order[0]] if top else 0.0
        second_item = top[order[1]][0] if len(order) > 1 else 0.0
        second_tight = tight[order[1]] if len(order) > 1 else 0.0
        if best is not None:
            t = best[1]
            v = views[best[3]]
            approx = t.approximate and not v.native
            accept = self.accept_native if v.native else (self.accept_block if approx else self.accept_flat)
            # does the item's own area contradict "empty"? (decisive pixels, not the whole slot)
            own = owns[order[0]]
            empty_on_own = float(v.bg_ok[own].mean()) if own.any() else 1.0
            contradicting = float((~v.bg_ok & own).sum()) / v.unit
            decisive = (1.0 - empty_on_own) >= self.min_discriminative and contradicting >= self.min_contradicting
            if not decisive and own.sum() / v.unit >= self.min_opaque:
                # behind a translucent background almost any dark pixel is "consistent with empty";
                # a textured template that fits pixel-tight is still overwhelming evidence
                own_rgb = v.stack[1][best[4]][own]
                texture = float(own_rgb.std())
                # "not flat": a uniform scene behind the slot cannot fit the template tightly
                flat_fit = float((np.abs(own_rgb - np.median(own_rgb, axis=0)).max(axis=-1) <= self.tight_residual).mean())
                decisive = best_tight >= 0.95 and (texture >= 12.0 or flat_fit <= 0.8)
            separated = best[0] - second_item >= self.margin or (best_tight - second_tight >= 0.3 and best_tight >= 0.9)
            if not separated and len(order) > 1:
                separated = self._discriminated(views, top[order[0]], top[order[1]], owns[order[0]], owns[order[1]])
            few = best[2] < 12 and best_tight < 0.95  # little evidence left after masking the count: demand a tight fit
            if best[0] >= accept and separated and decisive and not few:
                runner = second_item if best[0] - second_item >= self.margin else max(0.0, best[0] - (best_tight - second_tight) / 2)
                fam = variant_family(t.item, t.variant)
                cap = AMBIGUOUS_VARIANT_CONFIDENCE if fam is not None else 1.0
                detail = f"variant known only up to its family {fam}" if fam is not None else ""
                return IconMatch("item", t.item, t.variant, best[0], runner, empty, approx, detail, confidence_cap=cap, family=fam)
        top_item = best[0] if best is not None else 0.0
        if empty >= self.accept_empty and empty - top_item >= self.margin:
            return self.empty_match(background, c_obs, empty, top_item, ex)
        name = best[1].item if best is not None else None
        return IconMatch("unknown", score=top_item, runner_up=second_item, empty_score=empty, detail=f"no confident match (best {name} {top_item:.2f}, empty {empty:.2f})")
