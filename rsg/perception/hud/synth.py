"""Synthetic HUD assets and screens (tests, calibration self-checks, benchmarks).

:class:`SyntheticHudAssets` is a :class:`~rsg.perception.hud.textures.TextureSource`
that generates every sheet the HUD / GUI readers use *procedurally* at the vanilla
sheet coordinates (``gui/icons``, ``gui/widgets``, ``gui/container/inventory``,
``gui/recipe_book``), plus item textures, block textures, item models and
status-effect icons. The shapes mimic the semantics of the real sprites (a heart
container, full / half hearts, poison and wither tints, absorption, a translucent
hotbar ...) so the readers are exercised the way the real client exercises them, but
no Mojang pixel is involved. The bitmap font is the core's
:class:`~rsg.core.assets.SyntheticAssetSource` font.

:func:`render_hud` draws a :class:`HudScene` in the client's drawing order with the
layout the readers parse (:class:`~rsg.perception.hud.layout.HudLayout`).
"""

from __future__ import annotations

import colorsys
import hashlib
from dataclasses import dataclass, field
from typing import Any, Iterable

import numpy as np

from rsg.core.assets import SyntheticAssetSource
from rsg.core.items import ItemId

from ..overlay.synth import SYNTHETIC_LANG
from ..text.font import BitmapFont
from ..text.ink import scaled_size
from ..text.render import draw_text, fill
from .icons import FLAT_PARENTS, IconLibrary, ItemTemplate
from .layout import HudLayout, SpriteRef
from .textures import TextureSource

# INVENTED wording under real 1.16.1 language keys (no Mojang text). Printable ASCII only,
# because the synthetic font covers code points 33-126.
SYNTHETIC_GUI_LANG: dict[str, str] = {
    **SYNTHETIC_LANG,
    "menu.game": "Game Paused Menu",
    "menu.paused": "World Frozen",
    "menu.returnToGame": "Resume Play",
    "menu.returnToMenu": "Save & Exit to Title",
    "menu.shareToLan": "Share on LAN",
    "menu.options": "Settings...",
    "menu.sendFeedback": "Feedback",
    "menu.reportBugs": "Bug Reports",
    "gui.advancements": "Progress Log",
    "gui.stats": "Stats",
    "gui.done": "Finished",
    "deathScreen.respawn": "Return to Life",
    "deathScreen.titleScreen": "Main Menu",
    "options.title": "Settings Hub",
    "options.videoTitle": "Display Settings",
    "options.video": "Display...",
    "options.controls": "Input...",
    "controls.title": "Input Bindings",
    "options.mouse_settings": "Pointer...",
    "options.mouse_settings.title": "Pointer Settings",
    "options.sounds": "Audio...",
    "options.sounds.title": "Audio Settings",
    "options.language": "Tongue...",
    "options.chat.title": "Talk Settings...",
    "options.resourcepack": "Packs...",
    "options.accessibility.title": "Access...",
    "options.skinCustomisation": "Look...",
    "options.fov": "View Angle",
    "options.fov.min": "Standard",
    "options.fov.max": "Max Zoom",
    "options.generic_value": "%s: %s",
    "options.percent_value": "%s: %s%%",
    "options.percent_add_value": "%s: +%s%%",
    "options.on": "YES",
    "options.off": "NO",
    "options.difficulty": "Hardness",
    "options.difficulty.peaceful": "Calm",
    "options.difficulty.easy": "Mild",
    "options.difficulty.normal": "Medium",
    "options.difficulty.hard": "Tough",
    "options.renderDistance": "View Range",
    "options.chunks": "%s regions",
    "options.guiScale": "Interface Size",
    "options.guiScale.auto": "Automatic",
    "options.gamma": "Light Level",
    "options.gamma.min": "Gloomy",
    "options.gamma.max": "Vivid",
    "options.entityDistanceScaling": "Mob Range",
    "options.fullscreen": "Whole Screen",
    "options.attackIndicator": "Hit Meter",
    "options.attack.crosshair": "Centre",
    "options.attack.hotbar": "Bar",
    "options.viewBobbing": "Head Sway",
    "options.graphics": "Render Mode",
    "options.graphics.fast": "Quick",
    "options.graphics.fancy": "Pretty",
    "options.graphics.fabulous": "Gorgeous!",
    "options.renderClouds": "Sky Puffs",
    "options.clouds.fast": "Quick",
    "options.clouds.fancy": "Pretty",
    "options.particles": "Sparkles",
    "options.particles.all": "Every",
    "options.particles.decreased": "Fewer",
    "options.particles.minimal": "Least",
    "options.mipmapLevels": "Texture Blur",
    "options.biomeBlendRadius": "Colour Mix",
    "options.biomeBlendRadius.1": "NO (Speedy)",
    "options.biomeBlendRadius.3": "3x3 (Quick)",
    "options.biomeBlendRadius.5": "5x5 (Usual)",
    "options.entityShadows": "Mob Shadows",
    "options.accessibility.text_background": "Text Backdrop",
    "options.accessibility.text_background.chat": "Talk Only",
    "options.accessibility.text_background.everywhere": "All Over",
    "options.accessibility.text_background_opacity": "Backdrop Opacity",
    "options.chat.opacity": "Talk Opacity",
    "options.chat.line_spacing": "Row Gap",
    "options.autoJump": "Step Up",
    "options.rawMouseInput": "Direct Pointer",
    "options.realmsNotifications": "Cloud News",
    "options.invertMouse": "Flip Pointer",
    "options.mouseWheelSensitivity": "Wheel Speed",
    "options.discrete_mouse_scroll": "Step Wheel",
    "options.touchscreen": "Tap Mode",
    "options.sensitivity": "Pointer Speed",
    "options.sensitivity.min": "*snore*",
    "options.sensitivity.max": "WARP!!!",
    "options.showSubtitles": "Captions",
    "soundCategory.master": "Main Volume",
    "controls.reset": "Defaults",
    "container.crafting": "Workbench",
    "container.inventory": "Backpack",
    "container.furnace": "Smelter",
    "container.chest": "Box",
    "container.chestDouble": "Big Box",
    "menu.singleplayer": "Solo Play",
    "menu.multiplayer": "Group Play",
    "menu.online": "Cloud Worlds",
    "menu.quit": "Leave Game",
    "multiplayer.downloadingTerrain": "Fetching land...",
    "menu.savingLevel": "Storing world",
    "menu.generatingTerrain": "Shaping land",
    "menu.loadingLevel": "Opening world",
    "mount.onboard": "Hold %1$s to get off",
    "key.sneak": "Crouch",
    "key.keyboard.left.shift": "L-Shift",
    "effect.minecraft.fire_resistance": "Heat Ward",
    "effect.minecraft.regeneration": "Mending",
    "effect.minecraft.poison": "Venom",
    "effect.minecraft.absorption": "Buffer",
    "item.minecraft.potion.effect.fire_resistance": "Flask of Heat Ward",
    "potion.withDuration": "%s (%s)",
}

SYNTH_BLOCK_ITEMS: frozenset[str] = frozenset(
    {"cobblestone", "stone", "dirt", "gravel", "sand", "netherrack", "obsidian", "gold_block", "iron_ore", "gold_ore",
     "oak_planks", "oak_log", "crafting_table", "furnace", "hay_block", "white_wool", "soul_sand", "crying_obsidian",
     "carved_pumpkin", "blackstone", "gilded_blackstone", "basalt", "polished_basalt", "soul_soil", "nether_bricks",
     "magma_block", "nether_gold_ore", "nether_quartz_ore", "coal_ore", "end_stone"}
)
SYNTH_SPECIAL_ITEMS: frozenset[str] = frozenset({"shield", "chest"})
"""Items whose synthetic model is ``builtin/entity`` (like the real shield, beds and chest)."""

EMPTY_SLOT_PREFIX = "empty_armor_slot_"
"""``item/empty_armor_slot_<helmet|chestplate|leggings|boots|shield>``: drawn in empty armour / offhand slots."""
EMPTY_SLOT_RGB = (30, 36, 40)
"""Outline colour of the synthetic empty-slot silhouettes (invented; dark on the slot grey)."""

EFFECT_NAMES: tuple[str, ...] = (
    "fire_resistance", "regeneration", "absorption", "resistance", "poison", "wither", "hunger", "weakness", "slowness",
    "mining_fatigue", "nausea", "blindness", "speed", "night_vision", "water_breathing", "slow_falling", "strength",
)
HARMFUL_EFFECTS: frozenset[str] = frozenset({"poison", "wither", "hunger", "weakness", "slowness", "mining_fatigue", "nausea", "blindness"})


def _rng(*parts: Any) -> np.random.Generator:
    h = hashlib.sha256(":".join(str(p) for p in parts).encode()).digest()
    return np.random.default_rng(int.from_bytes(h[:8], "big"))


def _mask(rows: Iterable[str]) -> np.ndarray:
    return np.array([[c == "X" for c in r] for r in rows], dtype=bool)


HEART = _mask([".XX...XX.", "XXXX.XXXX", "XXXXXXXXX", "XXXXXXXXX", ".XXXXXXX.", "..XXXXX..", "...XXX...", "....X....", "........."])
SHANK = _mask(["....XXXX.", "...XXXXXX", "...XXXXXX", "..XXXXXX.", ".XXXXXX..", "XXXX.....", "XX.......", "XX.......", "........."])
SHIELD_ICON = _mask(["XXXXXXXXX", "XXXXXXXXX", "XXXXXXXXX", "XXXXXXXXX", ".XXXXXXX.", ".XXXXXXX.", "..XXXXX..", "...XXX...", "....X...."])
BUBBLE = _mask(["..XXXXX..", ".XXXXXXX.", "XXXXXXXXX", "XXXXXXXXX", "XXXXXXXXX", "XXXXXXXXX", "XXXXXXXXX", ".XXXXXXX.", "..XXXXX.."])


def _outline(m: np.ndarray) -> np.ndarray:
    p = np.pad(m, 1)
    inner = p[1:-1, 1:-1] & p[:-2, 1:-1] & p[2:, 1:-1] & p[1:-1, :-2] & p[1:-1, 2:]
    return m & ~inner


def _paint(sheet: np.ndarray, ref: SpriteRef, mask: np.ndarray, rgb: tuple[int, int, int], alpha: int = 255) -> None:
    region = sheet[ref.v : ref.v + ref.h, ref.u : ref.u + ref.w]
    region[mask[: ref.h, : ref.w]] = (*rgb, alpha)


def _left(m: np.ndarray, cols: int = 5) -> np.ndarray:
    out = m.copy()
    out[:, cols:] = False
    return out


class SyntheticHudAssets:
    """Procedural TextureSource (and font / language provider) for tests. Deterministic per seed."""

    def __init__(self, seed: int = 0, lang: dict[str, str] | None = None, layout: HudLayout | None = None) -> None:
        self.seed = seed
        self.layout = layout or HudLayout()
        self.lang_table = dict(SYNTHETIC_GUI_LANG if lang is None else lang)
        self.core = SyntheticAssetSource(seed=seed, lang=self.lang_table)
        self._sheets: dict[str, np.ndarray] = {
            "gui/icons": self._icons(),
            "gui/widgets": self._widgets(),
            "gui/container/inventory": self._inventory(),
            "gui/recipe_book": self._recipe_book(),
            "gui/toasts": self._toasts(),
        }
        self._cache: dict[str, np.ndarray | None] = {}

    # -- TextureSource -------------------------------------------------------------------------------------------
    def texture(self, path: str) -> np.ndarray | None:
        path = path.split(":", 1)[-1]
        if path in self._sheets:
            return self._sheets[path].copy()
        if path not in self._cache:
            self._cache[path] = self._make(path)
        t = self._cache[path]
        return None if t is None else t.copy()

    def model(self, name: str) -> dict[str, Any] | None:
        name = name.split(":", 1)[-1]
        if name in FLAT_PARENTS or name == "builtin/entity":
            return None  # built-in parents have no file
        kind, _, rest = name.partition("/")
        if kind == "item":
            if rest in SYNTH_SPECIAL_ITEMS or rest.endswith("_bed"):
                return {"parent": "builtin/entity"}
            if rest in SYNTH_BLOCK_ITEMS:
                return {"parent": f"minecraft:block/{rest}"}
            if rest in ("potion", "splash_potion"):
                return {"parent": "item/generated", "textures": {"layer0": "item/potion_overlay", "layer1": f"item/{rest}"}}
            return {"parent": "item/handheld" if rest.endswith(("_pickaxe", "_axe", "_shovel", "_sword")) else "item/generated", "textures": {"layer0": f"minecraft:item/{rest}"}}
        if kind == "block":
            if rest == "cube":
                faces = {f: {"texture": f"#{f}"} for f in ("down", "up", "north", "south", "west", "east")}
                return {"elements": [{"from": [0, 0, 0], "to": [16, 16, 16], "faces": faces}]}
            if rest == "cube_all":
                return {"parent": "block/cube", "textures": {f: "#all" for f in ("down", "up", "north", "south", "west", "east")}}
            if rest == "cube_column":
                return {"parent": "block/cube", "textures": {"up": "#end", "down": "#end", "north": "#side", "south": "#side", "west": "#side", "east": "#side"}}
            if rest == "orientable":
                return {"parent": "block/cube", "textures": {"up": "#top", "down": "#top", "north": "#front", "south": "#side", "west": "#side", "east": "#side"}}
            if rest in ("oak_log",):
                return {"parent": "block/cube_column", "textures": {"end": "block/oak_log_top", "side": "block/oak_log"}}
            if rest in ("furnace", "crafting_table", "carved_pumpkin"):
                return {"parent": "block/orientable", "textures": {"top": f"block/{rest}_top", "front": f"block/{rest}_front", "side": f"block/{rest}_side"}}
            if rest in SYNTH_BLOCK_ITEMS:
                return {"parent": "block/cube_all", "textures": {"all": f"block/{rest}"}}
        return None

    def describe(self) -> str:
        return f"synthetic-hud:{self.seed}"

    # -- font / lang -------------------------------------------------------------------------------------------
    def font(self) -> BitmapFont:
        return BitmapFont.from_assets(self.core)

    def lang(self) -> dict[str, str]:
        return dict(self.lang_table)

    # -- procedural textures -------------------------------------------------------------------------------------
    def _make(self, path: str) -> np.ndarray | None:
        kind, _, name = path.partition("/")
        if kind == "item":
            if name == "potion_overlay":
                return self._potion_overlay()
            if name.startswith(EMPTY_SLOT_PREFIX):
                return self._empty_slot_sprite(name)
            if name in SYNTH_BLOCK_ITEMS or name in SYNTH_SPECIAL_ITEMS:
                return None
            return self._item(name)
        if kind == "block":
            rng = _rng(self.seed, "block", name)
            img = rng.integers(30, 230, size=(16, 16, 4), dtype=np.uint8)
            img[..., 3] = 255
            return img
        if kind == "mob_effect" and name in EFFECT_NAMES:
            return self._effect_icon(name)
        return None

    def _item(self, name: str) -> np.ndarray:
        rng = _rng(self.seed, "item", name)
        img = np.zeros((16, 16, 4), np.uint8)
        # a random blob: union of a few rectangles, guaranteed >= 40 opaque texels
        mask = np.zeros((16, 16), bool)
        while mask.sum() < 40:
            x0, y0 = rng.integers(0, 12, size=2)
            w, h = rng.integers(3, 9, size=2)
            mask[y0 : y0 + h, x0 : x0 + w] = True
        cols = rng.integers(20, 236, size=(16, 16, 3), dtype=np.uint8)
        img[..., :3] = cols
        img[..., 3] = np.where(mask, 255, 0)
        if name in ("potion", "splash_potion"):
            img[4:12, 5:11, 3] = 0  # leave room for the tinted liquid
        return img

    def _empty_slot_sprite(self, name: str) -> np.ndarray:
        """An empty armour / offhand slot silhouette: a one-texel dark outline of an invented shape
        (the real ones are opaque outlines of a helmet, chestplate, leggings, boots and a shield)."""
        rng = _rng(self.seed, "empty_slot", name)
        yy, xx = np.mgrid[0:16, 0:16]
        cy, cx = 7.5 + rng.uniform(-1, 1), 7.5 + rng.uniform(-1, 1)
        ry, rx = rng.uniform(4.5, 6.5), rng.uniform(3.5, 6.0)
        shape = ((yy - cy) / ry) ** 2 + ((xx - cx) / rx) ** 2 <= 1.0
        img = np.zeros((16, 16, 4), np.uint8)
        img[_outline(shape)] = (*EMPTY_SLOT_RGB, 255)
        return img

    def _potion_overlay(self) -> np.ndarray:
        img = np.zeros((16, 16, 4), np.uint8)
        img[5:12, 5:11] = (255, 255, 255, 255)
        img[8, 6:10, :3] = 180  # a little shading inside the liquid
        return img

    def _effect_icon(self, name: str) -> np.ndarray:
        rng = _rng(self.seed, "effect", name)
        img = rng.integers(10, 246, size=(18, 18, 4), dtype=np.uint8)
        yy, xx = np.mgrid[0:18, 0:18]
        img[..., 3] = np.where((yy - 8.5) ** 2 + (xx - 8.5) ** 2 <= 64, 255, 0)
        return img

    def _icons(self) -> np.ndarray:
        L = self.layout
        sheet = np.zeros((256, 256, 4), np.uint8)
        out = _outline(HEART)
        inner = HEART & ~out
        hs = L.hearts
        _paint(sheet, hs.container, out, (0, 0, 0))
        _paint(sheet, hs.container, inner, (52, 18, 18))
        _paint(sheet, hs.container_blink, out, (255, 255, 255))
        _paint(sheet, hs.container_blink, inner, (52, 18, 18))
        colours = {0: (210, 24, 24), hs.poison_offset: (148, 132, 22), hs.wither_offset: (64, 52, 52)}
        for off, rgb in colours.items():
            for ref, m, col in ((hs.full, inner, rgb), (hs.half, _left(inner), rgb), (hs.blink_full, inner, (236, 228, 228)), (hs.blink_half, _left(inner), (236, 228, 228))):
                r = ref.model_copy(update={"u": ref.u + off})
                _paint(sheet, r, m, col)
                hl = np.zeros_like(m)
                hl[2, 2] = m[2, 2]
                _paint(sheet, r, hl, tuple(min(255, c + 60) for c in col))
        _paint(sheet, hs.absorption_full, inner, (226, 186, 34))
        _paint(sheet, hs.absorption_half, _left(inner), (226, 186, 34))
        st = L.sprites
        sh_out = _outline(SHIELD_ICON)
        _paint(sheet, st.armor_empty, sh_out, (60, 60, 70))
        _paint(sheet, st.armor_half, sh_out, (60, 60, 70))
        _paint(sheet, st.armor_half, _left(SHIELD_ICON & ~sh_out), (206, 206, 214))
        _paint(sheet, st.armor_full, sh_out, (60, 60, 70))
        _paint(sheet, st.armor_full, SHIELD_ICON & ~sh_out, (206, 206, 214))
        _paint(sheet, st.mount_container, out, (10, 10, 30))
        _paint(sheet, st.mount_container, inner, (40, 30, 60))
        _paint(sheet, st.mount_full, inner, (230, 120, 40))
        _paint(sheet, st.mount_half, _left(inner), (230, 120, 40))
        b_out = _outline(BUBBLE)
        _paint(sheet, st.air_full, b_out, (20, 60, 200))
        _paint(sheet, st.air_full, BUBBLE & ~b_out, (150, 200, 255))
        _paint(sheet, st.air_popping, b_out, (20, 60, 200))
        _paint(sheet, st.air_popping, BUBBLE & ~b_out & np.eye(9, dtype=bool)[::-1], (255, 255, 255))
        s_out = _outline(SHANK)
        s_in = SHANK & ~s_out
        _paint(sheet, st.food_background, s_out, (30, 20, 10))
        _paint(sheet, st.food_background, s_in, (70, 50, 30))
        _paint(sheet, st.food_background_hunger, s_out, (10, 60, 10))
        _paint(sheet, st.food_background_hunger, s_in, (40, 110, 40))
        _paint(sheet, st.food_full, s_in, (196, 118, 52))
        _paint(sheet, st.food_half, _left(s_in), (196, 118, 52))
        _paint(sheet, st.food_full_hunger, s_in, (110, 160, 40))
        _paint(sheet, st.food_half_hunger, _left(s_in), (110, 160, 40))
        xb = np.ones((5, 182), bool)
        _paint(sheet, st.xp_background, xb, (24, 40, 24))
        xin = np.zeros((5, 182), bool)
        xin[1:4, :] = True
        _paint(sheet, st.xp_progress, xin, (120, 230, 60))
        cross = np.zeros((15, 15), bool)
        cross[7, 2:13] = True
        cross[2:13, 7] = True
        _paint(sheet, st.crosshair, cross, (255, 255, 255))
        _paint(sheet, st.attack_background, np.ones((4, 16), bool), (64, 64, 64))
        _paint(sheet, st.attack_progress, np.ones((4, 16), bool), (232, 232, 232))
        ring = np.zeros((16, 16), bool)
        ring[[0, 15], :] = True
        ring[:, [0, 15]] = True
        _paint(sheet, st.attack_full, ring, (232, 232, 232))
        return sheet

    def _widgets(self) -> np.ndarray:
        L = self.layout
        sheet = np.zeros((256, 256, 4), np.uint8)
        hb = L.hotbar
        bar = sheet[hb.sprite.v : hb.sprite.v + hb.sprite.h, hb.sprite.u : hb.sprite.u + hb.sprite.w]
        bar[...] = (72, 72, 72, 255)
        bar[0, :] = bar[-1, :] = (16, 16, 16, 255)
        bar[:, 0] = bar[:, -1] = (16, 16, 16, 255)
        for n in range(hb.slots):
            x0 = hb.item_dx + n * hb.slot_pitch
            bar[2, x0 - 1 : x0 + 17] = (140, 140, 140, 255)
            bar[19, x0 - 1 : x0 + 17] = (140, 140, 140, 255)
            bar[3:19, x0 : x0 + 16] = (36, 36, 44, 150)  # translucent slot interior
        sel = np.zeros((hb.selection.h, hb.selection.w), bool)
        sel[[0, 1, -2, -1], :] = True
        sel[:, [0, 1, -2, -1]] = True
        _paint(sheet, hb.selection, sel, (244, 244, 236))
        for ref in (hb.offhand_left, hb.offhand_right):
            frame = np.zeros((ref.h, ref.w), bool)
            frame[[0, -1], :] = True
            frame[:, [0, -1]] = True
            _paint(sheet, ref, frame, (16, 16, 16))
            inner = np.zeros((ref.h, ref.w), bool)
            inner[1:-1, 1:-1] = True
            _paint(sheet, ref, inner & ~frame, (72, 72, 72))
            ix = 3 if ref is hb.offhand_left else 10
            slot = np.zeros((ref.h, ref.w), bool)
            slot[4:20, ix : ix + 16] = True
            _paint(sheet, ref, slot, (36, 36, 44), alpha=150)
        # inactive, normal, hovered (as the 1.16.1 strips: the inactive one is nearly flat, its bevels
        # are not black; the hovered one is outlined in white instead of black)
        for v, fillc, light, dark, edge in ((46, 44, 45, 40, 0), (66, 111, 161, 71, 0), (86, 121, 171, 81, 255)):
            btn = sheet[v : v + 20, 0:200]
            btn[...] = (fillc, fillc, fillc, 255)
            btn[1, 1:-1] = btn[1:-1, 1] = (light, light, light, 255)
            btn[-2, 1:-1] = btn[1:-1, -2] = (dark, dark, dark, 255)
            btn[0, :] = btn[-1, :] = (edge, edge, edge, 255)
            btn[:, 0] = btn[:, -1] = (edge, edge, edge, 255)
        return sheet

    def _inventory(self) -> np.ndarray:
        L = self.layout
        sheet = np.zeros((256, 256, 4), np.uint8)
        for ref, fillc in ((L.effects.box, (198, 198, 198)), (L.effects.box_ambient, (150, 180, 230))):
            box = sheet[ref.v : ref.v + ref.h, ref.u : ref.u + ref.w]
            box[...] = (*fillc, 255)
            box[0, :] = box[-1, :] = (0, 0, 0, 255)
            box[:, 0] = box[:, -1] = (0, 0, 0, 255)
            box[1, 1:-1] = box[1:-1, 1] = (255, 255, 255, 255)
            box[-2, 1:-1] = box[1:-1, -2] = (85, 85, 85, 255)
        return sheet

    def _toasts(self) -> np.ndarray:
        """Four 160 x 32 toast backgrounds: bevelled border, flat interior (distinct per kind)."""
        t = self.layout.toasts
        sheet = np.zeros((256, 256, 4), np.uint8)
        fills = ((34, 30, 44), (52, 46, 40), (28, 40, 52), (60, 54, 66))
        borders = ((214, 196, 120), (176, 176, 196), (120, 168, 200), (200, 140, 160))
        for v, fillc, bord in zip(t.frames_v, fills, borders):
            f = sheet[v : v + t.height, 0 : t.width]
            f[...] = (*fillc, 255)
            f[:2, :] = f[-2:, :] = (*bord, 255)
            f[:, :2] = f[:, -2:] = (*bord, 255)
            f[2, 2:-2] = f[2:-2, 2] = (255, 255, 255, 255)
            f[-3, 2:-2] = f[2:-2, -3] = (40, 40, 40, 255)
        return sheet

    def _recipe_book(self) -> np.ndarray:
        sheet = np.zeros((256, 256, 4), np.uint8)
        panel = sheet[1:167, 1:148]
        panel[...] = (198, 198, 198, 255)
        panel[0, :] = panel[-1, :] = (0, 0, 0, 255)
        panel[:, 0] = panel[:, -1] = (0, 0, 0, 255)
        panel[29:133, 9:138] = (150, 150, 150, 255)
        for (u, v), fillc in (((29, 206), (176, 176, 176)), ((54, 206), (204, 112, 112)), ((29, 231), (176, 176, 176)), ((54, 231), (204, 112, 112))):
            f = sheet[v : v + 25, u : u + 25]
            f[...] = (*fillc, 255)
            f[0, :] = f[-1, :] = (30, 30, 30, 255)
            f[:, 0] = f[:, -1] = (30, 30, 30, 255)
            if v == 231:
                f[1:3, 1:-1] = (240, 240, 240, 255)
        arrow = np.zeros((17, 12), bool)
        for r in range(17):
            w = 8 - abs(8 - r)
            arrow[r, 2 : 2 + max(1, w)] = True
        sheet[208:225, 1:13][arrow] = (230, 230, 230, 255)
        sheet[226:243, 1:13][arrow[:, ::-1]] = (230, 230, 230, 255)
        return sheet


# -- rendering helpers ------------------------------------------------------------------------------------------


def blit(pixels: np.ndarray, rgba: np.ndarray, x: int, y: int, scale: int, *, alpha_scale: float = 1.0) -> None:
    """Draw an RGBA sprite (one texel per GUI unit) at GUI ``(x, y)``, alpha-blended, nearest-neighbour."""
    if rgba is None:
        return
    img = np.kron(rgba.astype(np.float32), np.ones((scale, scale, 1), np.float32)) if scale > 1 else rgba.astype(np.float32)
    h, w = pixels.shape[:2]
    px, py = x * scale, y * scale
    x0, y0, x1, y1 = max(0, px), max(0, py), min(w, px + img.shape[1]), min(h, py + img.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    sub = img[y0 - py : y1 - py, x0 - px : x1 - px]
    a = (sub[..., 3:4] / 255.0) * alpha_scale
    region = pixels[y0:y1, x0:x1].astype(np.float32)
    rgb = sub[..., 2::-1]  # RGB -> BGR
    pixels[y0:y1, x0:x1] = np.clip(region * (1 - a) + rgb * a + 0.5, 0, 255).astype(np.uint8)


def blit_inverted(pixels: np.ndarray, rgba: np.ndarray, x: int, y: int, scale: int) -> None:
    """The crosshair blend (ONE_MINUS_DST_COLOR, ONE_MINUS_SRC_COLOR): out = s (1 - d) + d (1 - s)."""
    img = np.kron(rgba.astype(np.float32), np.ones((scale, scale, 1), np.float32)) if scale > 1 else rgba.astype(np.float32)
    h, w = pixels.shape[:2]
    px, py = x * scale, y * scale
    x0, y0, x1, y1 = max(0, px), max(0, py), min(w, px + img.shape[1]), min(h, py + img.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    sub = img[y0 - py : y1 - py, x0 - px : x1 - px]
    a = sub[..., 3:4] / 255.0
    s = sub[..., 2::-1] / 255.0 * a
    d = pixels[y0:y1, x0:x1].astype(np.float32) / 255.0
    out = s * (1 - d) + d * (1 - s)
    pixels[y0:y1, x0:x1] = np.clip(out * 255.0 + 0.5, 0, 255).astype(np.uint8)


def sprite(assets: TextureSource, ref: SpriteRef) -> np.ndarray:
    sheet = assets.texture(f"gui/{ref.sheet}")
    if sheet is None:
        raise KeyError(f"sheet gui/{ref.sheet} unavailable from {assets.describe()}")
    return sheet[ref.v : ref.v + ref.h, ref.u : ref.u + ref.w].astype(np.float32)


def icon_for(library: IconLibrary, item: ItemId, variant: str | None = None) -> ItemTemplate:
    t = library.get(item, variant)
    if t is None:
        raise KeyError(f"no template for {item} {variant}")
    return t


def glint_layer(phase: float = 0.0, rgb_max: tuple[int, int, int] = (72, 24, 168)) -> np.ndarray:
    """A synthetic glint frame: diagonal additive stripes (0..``rgb_max``) at animation ``phase`` (0..1)."""
    yy, xx = np.mgrid[0:16, 0:16]
    t = ((xx + yy) / 32.0 + phase) % 1.0
    w = np.clip(1.0 - np.abs(t - 0.5) * 4.0, 0.0, 1.0)  # bright band, dark elsewhere
    return w[..., None] * np.asarray(rgb_max, np.float32)[None, None]


def blit_native(pixels: np.ndarray, rgba: np.ndarray, x: int, y: int, scale: int) -> None:
    """Draw an RGBA image already at screen resolution with its top-left at GUI ``(x, y)``."""
    h, w = pixels.shape[:2]
    px, py = x * scale, y * scale
    x0, y0, x1, y1 = max(0, px), max(0, py), min(w, px + rgba.shape[1]), min(h, py + rgba.shape[0])
    if x1 <= x0 or y1 <= y0:
        return
    sub = rgba[y0 - py : y1 - py, x0 - px : x1 - px].astype(np.float32)
    a = sub[..., 3:4] / 255.0
    region = pixels[y0:y1, x0:x1].astype(np.float32)
    pixels[y0:y1, x0:x1] = np.clip(region * (1 - a) + sub[..., 2::-1] * a + 0.5, 0, 255).astype(np.uint8)


def draw_item(pixels: np.ndarray, rgba: "np.ndarray | ItemTemplate", x: int, y: int, scale: int, *, glint: np.ndarray | None = None) -> None:
    """Draw an item icon; ``glint`` (16 x 16 x 3, RGB) is added over the icon's own pixels.

    An :class:`ItemTemplate` of a 3-D block item (or a native capture at this scale) is drawn
    as the client draws it: rendered at screen resolution (:meth:`ItemTemplate.render`).
    """
    if isinstance(rgba, ItemTemplate):
        if rgba.native_at(scale) and glint is None:
            blit_native(pixels, rgba.render(scale), x, y, scale)
            return
        rgba = rgba.rgba
    if glint is None:
        blit(pixels, rgba, x, y, scale)
        return
    img = rgba.astype(np.float32).copy()
    opaque = img[..., 3:4] / 255.0
    img[..., :3] = np.clip(img[..., :3] + glint * opaque, 0, 255)
    blit(pixels, img, x, y, scale)


def draw_stack_overlay(pixels: np.ndarray, font: BitmapFont, x: int, y: int, scale: int, count: int, durability: float | None = None) -> None:
    """Count (white, shadowed, right-aligned) and durability bar as ``renderGuiItemOverlay`` draws them."""
    if count != 1:
        text = str(count)
        draw_text(pixels, font, text, x + 17 - font.text_width(text), y + 9, scale=scale, rgb=(255, 255, 255), shadow=True)
    if durability is not None:
        width = int(round(13 * durability))
        r, g, b = colorsys.hsv_to_rgb(durability / 3.0, 1.0, 1.0)
        fill(pixels, x + 2, y + 13, x + 15, y + 15, (0, 0, 0), 1.0, scale=scale)
        if width > 0:
            fill(pixels, x + 2, y + 13, x + 2 + width, y + 14, (int(r * 255), int(g * 255), int(b * 255)), 1.0, scale=scale)


Stack = tuple[str, int] | tuple[str, int, str | None] | None


def normalise_stack(s: Stack) -> tuple[str, int, str | None] | None:
    if s is None:
        return None
    item, count, *rest = s
    return (item if ":" in item else f"minecraft:{item}", int(count), rest[0] if rest else None)


@dataclass
class HudScene:
    """What the HUD shows (values in game units: half-heart points, hunger points, armour points)."""

    hotbar: list[Stack] = field(default_factory=lambda: [None] * 9)
    selected: int = 0
    offhand: Stack = None
    durability: dict[int, float] = field(default_factory=dict)  # hotbar slot -> remaining fraction
    health: int = 20
    max_health: int = 20
    absorption: int = 0
    heart_variant: str = "normal"  # normal | poison | wither
    blink_previous: int | None = None  # previous health when the hearts blink after damage
    regen_index: int | None = None  # heart raised by the regeneration wave
    shake: dict[int, int] = field(default_factory=dict)  # heart index -> dy (low-health shake)
    hunger: int = 20
    hunger_effect: bool = False
    food_jitter: dict[int, int] = field(default_factory=dict)
    air_full: int | None = None  # None: air bar hidden
    air_popping: int = 0
    armor: int = 0
    xp_bar: bool = True
    xp_level: int = 0
    xp_progress: float = 0.0
    effects: list[tuple[str, float]] = field(default_factory=list)  # (effect name, icon alpha 0..1)
    attack_progress: float | None = None  # None: indicator not drawn (charged)
    debug_crosshair: bool = False  # F3 open: the debug axes replace the crosshair and the indicator
    mount_health: int | None = None  # living mount: its hearts replace the food row
    mount_max: int = 20
    glint: dict[int, float] = field(default_factory=dict)  # hotbar slot -> glint animation phase (enchanted / potion)


def render_hud(pixels: np.ndarray, assets: TextureSource, library: IconLibrary, scene: HudScene, scale: int, *, layout: HudLayout | None = None, font: BitmapFont | None = None) -> None:
    """Draw ``scene`` onto the BGR frame in place, in the client's drawing order.

    ``assets`` is any texture source (the synthetic one, or the user's jar in the opt-in
    integration test); ``layout`` and ``font`` default to the synthetic source's own.
    """
    L = layout or getattr(assets, "layout", None) or HudLayout()
    if font is None:
        if not isinstance(assets, SyntheticHudAssets):
            raise ValueError("pass font= for a non-synthetic texture source")
        font = assets.font()
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    st = L.sprites
    # crosshair + attack indicator (inverting blend), or the debug axes
    cx, cy = L.crosshair_origin(sw, sh)
    if scene.debug_crosshair:
        fill(pixels, sw // 2 - 5, sh // 2, sw // 2 + 5, sh // 2 + 1, (255, 0, 0), 1.0, scale=scale)
        fill(pixels, sw // 2, sh // 2 - 5, sw // 2 + 1, sh // 2 + 5, (0, 255, 0), 1.0, scale=scale)
    else:
        blit_inverted(pixels, sprite(assets, st.crosshair), cx, cy, scale)
        if scene.attack_progress is not None:
            ix, iy = L.indicator_origin(sw, sh)
            blit_inverted(pixels, sprite(assets, st.attack_background), ix, iy, scale)
            n = int(scene.attack_progress * L.crosshair.progress_divisor)
            if n > 0:
                blit_inverted(pixels, sprite(assets, st.attack_progress)[:, : min(n, 16)], ix, iy, scale)
    # hotbar
    hb = L.hotbar
    left, top = L.hotbar_left(sw), L.hotbar_top(sh)
    blit(pixels, sprite(assets, hb.sprite), left, top, scale)
    sx, sy = L.selection_origin(sw, sh, scene.selected)
    blit(pixels, sprite(assets, hb.selection), sx, sy, scale)
    off = normalise_stack(scene.offhand)
    if off is not None:
        ref, fx, fy = L.offhand_frame(sw, sh)
        blit(pixels, sprite(assets, ref), fx, fy, scale)
    for n, stack in enumerate(scene.hotbar):
        s = normalise_stack(stack)
        if s is None:
            continue
        x, y = L.hotbar_item(sw, sh, n)
        g = glint_layer(scene.glint[n], L.tolerances.glint_rgb_max) if n in scene.glint else None
        draw_item(pixels, icon_for(library, s[0], s[2]), x, y, scale, glint=g)
        draw_stack_overlay(pixels, font, x, y, scale, s[1], scene.durability.get(n))
    if off is not None:
        x, y = L.offhand_item(sw, sh)
        draw_item(pixels, icon_for(library, off[0], off[2]), x, y, scale)
        draw_stack_overlay(pixels, font, x, y, scale, off[1])
    # status bars
    hs = L.hearts
    slots = -(-(scene.max_health + scene.absorption) // 2)
    rows = -(-slots // L.status.icons_per_row)
    for i in range(10):
        if scene.armor > 0:
            ax, ay = L.armor_pos(sw, sh, i, rows)
            ref = st.armor_full if i * 2 + 1 < scene.armor else st.armor_half if i * 2 + 1 == scene.armor else st.armor_empty
            blit(pixels, sprite(assets, ref), ax, ay, scale)
    off_v = {"normal": 0, "poison": hs.poison_offset, "wither": hs.wither_offset}[scene.heart_variant]
    u_left = scene.absorption
    for i in range(slots - 1, -1, -1):
        x, y = L.heart_pos(sw, sh, i, rows)
        y += scene.shake.get(i, 0)
        if scene.regen_index == i and u_left <= 0:
            y -= 2
        blink = scene.blink_previous is not None
        blit(pixels, sprite(assets, hs.container_blink if blink else hs.container), x, y, scale)
        if blink and scene.blink_previous is not None:
            j = scene.blink_previous
            if i * 2 + 1 < j:
                blit(pixels, sprite(assets, hs.blink_full.model_copy(update={"u": hs.blink_full.u + off_v})), x, y, scale)
            if i * 2 + 1 == j:
                blit(pixels, sprite(assets, hs.blink_half.model_copy(update={"u": hs.blink_half.u + off_v})), x, y, scale)
        if u_left > 0:
            if u_left == scene.absorption and scene.absorption % 2 == 1:
                blit(pixels, sprite(assets, hs.absorption_half), x, y, scale)
                u_left -= 1
            else:
                blit(pixels, sprite(assets, hs.absorption_full), x, y, scale)
                u_left -= 2
        else:
            if i * 2 + 1 < scene.health:
                blit(pixels, sprite(assets, hs.full.model_copy(update={"u": hs.full.u + off_v})), x, y, scale)
            if i * 2 + 1 == scene.health:
                blit(pixels, sprite(assets, hs.half.model_copy(update={"u": hs.half.u + off_v})), x, y, scale)
    if scene.mount_health is None:
        for i in range(10):
            x, y = L.food_pos(sw, sh, i)
            y += scene.food_jitter.get(i, 0)
            bg = st.food_background_hunger if scene.hunger_effect else st.food_background
            blit(pixels, sprite(assets, bg), x, y, scale)
            full = st.food_full_hunger if scene.hunger_effect else st.food_full
            half = st.food_half_hunger if scene.hunger_effect else st.food_half
            if i * 2 + 1 < scene.hunger:
                blit(pixels, sprite(assets, full), x, y, scale)
            if i * 2 + 1 == scene.hunger:
                blit(pixels, sprite(assets, half), x, y, scale)
    else:
        for i in range(-(-scene.mount_max // 2)):
            x, y = L.food_pos(sw, sh, i % 10)
            y -= (i // 10) * 10
            blit(pixels, sprite(assets, st.mount_container), x, y, scale)
            if i * 2 + 1 < scene.mount_health:
                blit(pixels, sprite(assets, st.mount_full), x, y, scale)
            if i * 2 + 1 == scene.mount_health:
                blit(pixels, sprite(assets, st.mount_half), x, y, scale)
    if scene.air_full is not None:
        for i in range(scene.air_full + scene.air_popping):
            x, y = L.air_pos(sw, sh, i)
            blit(pixels, sprite(assets, st.air_full if i < scene.air_full else st.air_popping), x, y, scale)
    # experience (after the status bars: the level text is drawn over them)
    if scene.xp_bar:
        bx, by = L.xp_bar_origin(sw, sh)
        blit(pixels, sprite(assets, st.xp_background), bx, by, scale)
        k = int(scene.xp_progress * 183)
        if k > 0:
            blit(pixels, sprite(assets, st.xp_progress)[:, : min(k, 182)], bx, by, scale)
        if scene.xp_level > 0:
            text = str(scene.xp_level)
            tx = (sw - font.text_width(text)) // 2
            ty = sh - L.xp.level_bottom
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                draw_text(pixels, font, text, tx + dx, ty + dy, scale=scale, rgb=(0, 0, 0))
            draw_text(pixels, font, text, tx, ty, scale=scale, rgb=L.xp.level_rgb)
    # status effects (top right)
    ef = L.effects
    good = bad = 0
    for name, alpha in scene.effects:
        harmful = name in HARMFUL_EFFECTS
        k = bad if harmful else good
        bx, by = L.effect_box(sw, k, harmful)
        if harmful:
            bad += 1
        else:
            good += 1
        blit(pixels, sprite(assets, ef.box), bx, by, scale)
        icon = assets.texture(f"mob_effect/{name}")
        if icon is not None:
            blit(pixels, icon.astype(np.float32), bx + ef.icon_inset, by + ef.icon_inset, scale, alpha_scale=alpha)


def render_toast(pixels: np.ndarray, assets: TextureSource, scale: int, *, row: int = 0, kind: int = 0, visible: float = 1.0,
                 layout: HudLayout | None = None, font: BitmapFont | None = None, text: str | None = None) -> None:
    """A toast at the top right (``visible`` < 1: still sliding in), drawn over everything."""
    L = layout or getattr(assets, "layout", None) or HudLayout()
    t = L.toasts
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w, h, scale)
    ref = SpriteRef(sheet=t.sheet, u=0, v=t.frames_v[kind], w=t.width, h=t.height)
    x = sw - int(round(t.width * visible))
    blit(pixels, sprite(assets, ref), x, row * t.height, scale)
    if font is not None and text:
        draw_text(pixels, font, text, x + 30, row * t.height + 7, scale=scale, rgb=(255, 255, 0))


def render_f3_boxes(pixels: np.ndarray, scale: int, widths: Iterable[int], *, layout: HudLayout | None = None, font: BitmapFont | None = None, seed: int = 0) -> None:
    """Grey right-column F3 boxes (and random light text) at the top right, as the debug screen draws them."""
    L = layout or HudLayout()
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w, h, scale)
    rng = np.random.default_rng(seed)
    for i, width in enumerate(widths):
        top = 2 + 9 * i - 1
        x1 = sw - 2 + 1
        x0 = sw - 2 - width - 1
        fill(pixels, x0, top, x1, top + 9, L.effects.f3_box_rgb, L.effects.f3_box_alpha, scale=scale)
        if font is not None:
            text = "".join(chr(int(c)) for c in rng.integers(65, 90, size=max(1, width // 6)))
            tw = font.text_width(text)
            draw_text(pixels, font, text, sw - 2 - tw, top + 1, scale=scale, rgb=L.effects.f3_text_rgb)


def make_library(assets: SyntheticHudAssets, vocabulary: Iterable[Any] | None = None) -> IconLibrary:
    """Icon library over the synthetic textures, plus captured templates for the special items."""
    lib = IconLibrary.from_textures(assets, vocabulary)
    for name in sorted(SYNTH_SPECIAL_ITEMS | {"white_bed"}):
        rng = _rng(assets.seed, "special", name)
        rgb = rng.integers(20, 236, size=(16, 16, 3)).astype(np.float32)
        mask = np.zeros((16, 16), bool)
        mask[2:14, 3:13] = True
        lib.capture(f"minecraft:{name}", rgb, mask, source="synthetic-capture")
    return lib


def write_synthetic_jar(path: "str | Path", assets: SyntheticHudAssets, items: Iterable[str] | None = None) -> "Path":
    """Write a jar-shaped zip with the synthetic font, language table, GUI sheets, item textures,
    item / block models and effect icons (no Mojang content), for factory and jar-reader tests."""
    import json
    import zipfile
    from pathlib import Path

    import cv2

    from rsg.core.assets import FONT_PAGE_PATH, LANG_PATH

    from .icons import ROUTE_ITEMS
    from .textures import MODEL_ROOT, TEXTURE_ROOT

    def png(rgba: np.ndarray) -> bytes:
        ok, buf = cv2.imencode(".png", cv2.cvtColor(rgba.astype(np.uint8), cv2.COLOR_RGBA2BGRA))
        assert ok
        return buf.tobytes()

    out = Path(path)
    names = sorted({i.split(":", 1)[-1] for i in (items if items is not None else ROUTE_ITEMS)} | {"potion", "splash_potion"})
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1", "name": "1.16.1"}))
        z.writestr(FONT_PAGE_PATH, png(assets.core.font_page()))
        z.writestr(LANG_PATH, json.dumps(assets.lang()))
        for sheet in ("gui/icons", "gui/widgets", "gui/container/inventory", "gui/recipe_book", "gui/toasts"):
            z.writestr(f"{TEXTURE_ROOT}/{sheet}.png", png(assets.texture(sheet)))  # type: ignore[arg-type]
        for name in EFFECT_NAMES:
            z.writestr(f"{TEXTURE_ROOT}/mob_effect/{name}.png", png(assets.texture(f"mob_effect/{name}")))  # type: ignore[arg-type]
        models: set[str] = set()
        written: set[str] = set()

        def model(name: str) -> None:
            if name in models:
                return
            m = assets.model(name)
            if m is None:
                return
            models.add(name)
            z.writestr(f"{MODEL_ROOT}/{name}.json", json.dumps(m))
            parent = m.get("parent")
            if parent:
                model(parent.split(":", 1)[-1])
            for ref in (m.get("textures") or {}).values():
                ref = ref.split(":", 1)[-1]
                if not ref.startswith("#"):
                    tex = assets.texture(ref)
                    if tex is not None and ref not in written:
                        written.add(ref)
                        z.writestr(f"{TEXTURE_ROOT}/{ref}.png", png(tex))

        for name in names:
            model(f"item/{name}")
    return out


__all__ = [
    "EFFECT_NAMES",
    "HARMFUL_EFFECTS",
    "HudScene",
    "SYNTHETIC_GUI_LANG",
    "Stack",
    "SyntheticHudAssets",
    "blit",
    "blit_inverted",
    "draw_item",
    "draw_stack_overlay",
    "glint_layer",
    "icon_for",
    "make_library",
    "normalise_stack",
    "render_f3_boxes",
    "render_hud",
    "render_toast",
    "sprite",
    "write_synthetic_jar",
]
