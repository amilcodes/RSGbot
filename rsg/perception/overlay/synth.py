"""Synthetic overlay screens, drawn with the layout the parsers read.

Used by the module's tests (with :class:`~rsg.core.assets.SyntheticAssetSource`, so no
Mojang assets are involved), by the calibration probe (render what a correct reading
looks like) and by benchmark tools. Each ``render_*`` function draws one overlay onto
a BGR frame in place, following :mod:`rsg.perception.calibration.layout`.

:class:`F3Scene` formats the F3 left and right columns the way 1.16.1 prints them
(see :mod:`rsg.perception.overlay.f3` for the parsed formats). The filler lines
(memory, GPU strings, chunk statistics) are realistic in shape but invented.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Sequence

import cv2
import numpy as np

from rsg.core.observation import SubtitleDirection
from rsg.core.units import BlockPos, Dimension, Vec3, cardinal_from_yaw

from rsg.core.config import ClientSettingsProfile

from ..calibration.layout import OverlayLayout
from ..calibration.store import layout_for_profile
from ..text.font import BitmapFont
from ..text.ink import scaled_size
from ..text.render import RGB, argb_to_rgba, draw_text, fill, fill_argb

DEFAULT_LAYOUT: OverlayLayout = layout_for_profile(ClientSettingsProfile())
"""The default client profile's overlay (text background opacity 1.0, "Everywhere": solid black
chat and subtitle boxes), the same layout ``CalibrationRecord.default()`` reads with."""

# An INVENTED language table: real key names, wording deliberately unlike the real
# 1.16.1 en_us strings (no Mojang text), so a test cannot pass through a hard-coded
# English literal. Tests and offline tools use it with SyntheticAssetSource(lang=...);
# at run time the table always comes from the user's jar. SYNTHETIC_LANG_ALT is a second,
# different invented table for the same keys: tests run key recognition against both.
SYNTHETIC_LANG: dict[str, str] = {
    "deathScreen.title": "You perished!",
    "deathScreen.title.hardcore": "Run over!",
    "deathScreen.score": "Tally",
    "block.minecraft.set_spawn": "Respawn anchor noted",
    "block.minecraft.spawn.not_valid": "No home bed or anchor here",
    "block.minecraft.bed.no_sleep": "Sleep only at night",
    "chat.type.text": "{%s} %s",
    "entity.minecraft.ender_dragon": "Sky Wyrm",
    "entity.minecraft.zombie": "Shambler",
    "entity.minecraft.blaze": "Ember Spirit",
    "death.attack.lava": "%1$s tried a lava bath",
    "death.attack.lava.player": "%1$s tried a lava bath fleeing %2$s",
    "death.attack.outOfWorld": "%1$s left the map",
    "death.fell.accident.generic": "%1$s took a long drop",
    "death.fell.killer": "%1$s was fated to drop",
    "death.attack.fall": "%1$s kissed the ground",
    "death.attack.inFire": "%1$s sat in the flames",
    "death.attack.onFire": "%1$s turned to ash",
    "death.attack.hotFloor": "%1$s stepped on hot rock",
    "death.attack.explosion": "%1$s went boom",
    "death.attack.explosion.player": "%1$s was scattered by %2$s",
    "death.attack.badRespawnPoint.message": "%1$s was undone by %2$s",
    "death.attack.mob": "%1$s fell to %2$s",
    "death.attack.mob.item": "%1$s fell to %2$s wielding %3$s",
    "death.attack.fireball": "%1$s caught a fire orb from %2$s",
    "death.attack.indirectMagic": "%1$s was zapped by %2$s",
    "death.attack.drown": "%1$s forgot to breathe",
    "death.attack.starve": "%1$s ran out of snacks",
    "death.attack.dragonBreath": "%1$s inhaled wyrm smoke",
    "death.attack.magic": "%1$s met a hex",
    "death.attack.wither": "%1$s faded to dust",
    "death.attack.inWall": "%1$s got stuck in rock",
    "death.attack.generic": "%1$s expired",
    "subtitles.entity.creeper.primed": "Creeper fizzes",
    "subtitles.entity.ghast.warn": "Ghast howls",
    "subtitles.entity.ghast.shoot": "Ghast spits a fire orb",
    "subtitles.entity.blaze.shoot": "Ember Spirit spits",
    "subtitles.entity.enderman.stare": "Enderman glares",
    "subtitles.block.lava.pop": "Magma blips",
    "subtitles.entity.generic.footsteps": "Feet patter",
    "subtitles.block.generic.footsteps": "Feet patter",
    "subtitles.block.generic.break": "Something crumbles",
    "subtitles.entity.enderman.teleport": "Enderman warps",
    # the 22 hostile-subtitle alarm keys of rsg/core/data/alarms.yaml (invented, unique wording)
    "subtitles.entity.skeleton.shoot": "Bone archer looses",
    "subtitles.entity.drowned.shoot": "Sunken one hurls a fork",
    "subtitles.entity.witch.throw": "Hag tosses a flask",
    "subtitles.entity.piglin.angry": "Pig brute snarls",
    "subtitles.entity.zombified_piglin.angry": "Rotten pig snarls",
    "subtitles.entity.hoglin.angry": "Tusker bellows",
    "subtitles.entity.hoglin.attack": "Tusker gores",
    "subtitles.entity.zoglin.angry": "Rotten tusker bellows",
    "subtitles.entity.zombie.ambient": "Shambler moans",
    "subtitles.entity.husk.ambient": "Dry shambler moans",
    "subtitles.entity.zombie_villager.ambient": "Rotten villager moans",
    "subtitles.entity.drowned.step": "Sunken one squelches",
    "subtitles.entity.skeleton.ambient": "Bone archer clatters",
    "subtitles.entity.stray.ambient": "Frost archer clatters",
    "subtitles.entity.spider.ambient": "Crawler chitters",
    "subtitles.entity.witch.ambient": "Hag cackles",
    "subtitles.entity.wither_skeleton.ambient": "Ash knight clatters",
    "subtitles.entity.magma_cube.squish": "Ember jelly splats",
    "subtitles.entity.slime.squish": "Green jelly splats",
    "subtitles.entity.silverfish.ambient": "Stone mite skitters",
    "subtitles.entity.hoglin.ambient": "Tusker grunts",
    "subtitles.entity.hoglin.step": "Tusker tramples",
    "biome.minecraft.plains": "Flatland",
    "biome.minecraft.nether_wastes": "Hot Barrens",
    "biome.minecraft.the_end": "Final Void",
    "block.minecraft.stone": "Rockstuff",
    "block.minecraft.netherrack": "Hellrock",
    "block.minecraft.lava": "Melted Rock",
}

SYNTHETIC_LANG_ALT: dict[str, str] = {
    **SYNTHETIC_LANG,
    "deathScreen.title": "Game paused forever!",
    "chat.type.text": "%s whispers %s",
    "entity.minecraft.ender_dragon": "Void Serpent",
    "entity.minecraft.zombie": "Walker",
    "entity.minecraft.blaze": "Fire Wisp",
    "death.attack.mob": "%1$s lost a duel with %2$s",
    "death.attack.mob.item": "%1$s lost a duel with %2$s holding %3$s",
    "death.attack.indirectMagic": "%1$s was hexed by %2$s",
    "death.attack.outOfWorld": "%1$s slipped off reality",
    "death.attack.drown": "%1$s held their breath too long",
    "death.attack.dragonBreath": "%1$s choked on serpent fumes",
    "subtitles.entity.creeper.primed": "Green thing sizzles",
    "subtitles.entity.blaze.shoot": "Fire Wisp hurls",
    "subtitles.entity.ghast.shoot": "Sky jelly launches",
    "subtitles.entity.enderman.stare": "Tall one shrieks",
}


def scene(width: int = 1280, height: int = 720, *, seed: int = 0, kind: str = "noise", level: int = 255) -> np.ndarray:
    """A background "world" frame: ``noise`` (uniform 0..level), ``bright`` (near white), ``dark`` or ``gradient``."""
    rng = np.random.default_rng(seed)
    if kind == "noise":
        return rng.integers(0, level + 1, size=(height, width, 3), dtype=np.uint8)
    if kind == "bright":
        return rng.integers(max(0, level - 20), level + 1, size=(height, width, 3), dtype=np.uint8)
    if kind == "dark":
        return rng.integers(0, 30, size=(height, width, 3), dtype=np.uint8)
    if kind == "gradient":
        x = np.linspace(0, 255, width, dtype=np.float32)[None, :, None]
        y = np.linspace(0, 255, height, dtype=np.float32)[:, None, None]
        img = np.concatenate([np.broadcast_to(x, (height, width, 1)), np.broadcast_to(y, (height, width, 1)), np.full((height, width, 1), 128, np.float32)], axis=2)
        return img.astype(np.uint8)
    raise ValueError(f"unknown scene kind {kind!r}")


def add_noise(pixels: np.ndarray, sigma: float, *, seed: int = 0) -> np.ndarray:
    """Gaussian capture noise over the whole frame (returns a new array)."""
    rng = np.random.default_rng(seed)
    noisy = pixels.astype(np.float32) + rng.normal(0.0, sigma, size=pixels.shape)
    return np.clip(noisy + 0.5, 0, 255).astype(np.uint8)


# -- F3 -------------------------------------------------------------------------------------------------------


_TOWARDS = {"north": "Towards negative Z", "south": "Towards positive Z", "west": "Towards negative X", "east": "Towards positive X"}


@dataclass
class F3Scene:
    """World state to print on a synthetic F3 screen."""

    position: Vec3
    yaw: float = 0.0
    pitch: float = 0.0
    dimension: Dimension = Dimension.OVERWORLD
    entities_rendered: int = 12
    entities_loaded: int = 76
    spawn_chunks: int = 289
    mob_counts: tuple[int, int, int, int, int, int] = (12, 5, 0, 2, 3, 0)  # M C A W W M
    render_distance: int = 12
    light: tuple[int, int, int] = (15, 15, 0)
    biome: str = "minecraft:plains"
    local_difficulty: tuple[float, float] = (0.75, 0.0)
    day: int = 0
    fps: int = 60
    targeted_block: tuple[BlockPos, str] | None = None
    targeted_fluid: tuple[BlockPos, str] | None = None
    version: str = "1.16.1"
    extra_right: Sequence[str] = field(default_factory=tuple)

    def left_lines(self) -> list[str]:
        p = self.position
        b = p.block()
        card = cardinal_from_yaw(self.yaw).value
        m, c, a, w1, w2, misc = self.mob_counts
        return [
            f"Minecraft {self.version} ({self.version}/vanilla)",
            f"{self.fps} fps T: 120 vsync fancy fancy-clouds B: 2",
            "Integrated server @ 3 ms ticks, 0 tx, 0 rx",
            f"C: 249/15000 (s) D: {self.render_distance}, pC: 000, pU: 00, aB: 12",
            f"E: {self.entities_rendered}/{self.entities_loaded}, B: 0",
            f"P: 0. T: {self.entities_loaded}",
            f"Chunks[C] W: 961, 625 E: {self.entities_loaded},38,0",
            "Chunks[S] W: 2209 E: 120,59,1",
            f"{self.dimension.value} FC: 0",
            "",
            f"XYZ: {p.x:.3f} / {p.y:.5f} / {p.z:.3f}",
            f"Block: {b.x} {b.y} {b.z}",
            f"Chunk: {b.x & 15} {b.y & 15} {b.z & 15} in {b.x >> 4} {b.y >> 4} {b.z >> 4}",
            f"Facing: {card} ({_TOWARDS[card]}) ({_wrap1(self.yaw)} / {self.pitch:.1f})",
            f"Client Light: {self.light[0]} ({self.light[1]} sky, {self.light[2]} block)",
            f"Server Light: ({self.light[1]} sky, {self.light[2]} block)",
            "CH S: 63 M: 63",
            "SH S: 63 O: 63 M: 63 ML: 63",
            f"Biome: {self.biome}",
            f"Local Difficulty: {self.local_difficulty[0]:.2f} // {self.local_difficulty[1]:.2f} (Day {self.day})",
            f"SC: {self.spawn_chunks}, M: {m}, C: {c}, A: {a}, W: {w1}, W: {w2}, M: {misc}",
            "Sounds: 4/247 + 0/8 (Mood 0%)",
        ]

    def right_lines(self) -> list[str]:
        out = [
            "Java: 1.8.0_51 64bit",
            "Mem:  25% 512/2048MB",
            "Allocated:  50% 1024MB",
            "",
            "CPU: 8x Synthetic CPU",
            "",
            "Display: 1280x720 (Synthetic Vendor)",
            "Synthetic Renderer 1.0",
            "4.1 Synthetic GL",
        ]
        if self.targeted_block is not None:
            pos, ident = self.targeted_block
            out += ["", f"Targeted Block: {pos.x}, {pos.y}, {pos.z}", ident]
        if self.targeted_fluid is not None:
            pos, ident = self.targeted_fluid
            out += ["", f"Targeted Fluid: {pos.x}, {pos.y}, {pos.z}", ident]
        out += list(self.extra_right)
        return out


def _wrap1(yaw: float) -> str:
    """Yaw printed like the game: wrapped to [-180, 180), one decimal."""
    w = math.fmod(yaw, 360.0)
    if w >= 180.0:
        w -= 360.0
    if w < -180.0:
        w += 360.0
    return f"{w:.1f}"


def render_f3(
    pixels: np.ndarray,
    font: BitmapFont,
    scale: int,
    left: Sequence[str],
    right: Sequence[str] = (),
    *,
    layout: OverlayLayout = DEFAULT_LAYOUT,
    origin_px: tuple[int, int] = (0, 0),
) -> None:
    """Draw F3 columns: a translucent box per non-empty line, then the text (no shadow)."""
    lay = layout.f3
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w - origin_px[0], h - origin_px[1], scale)
    ox, oy = origin_px
    sub = pixels[oy:, ox:]
    r, g, b, a = argb_to_rgba(lay.box_argb)
    for i, text in enumerate(left):
        if not text:
            continue
        y = lay.top_y + i * lay.line_pitch
        width = font.text_width(text)
        fill(sub, lay.left_x - 1, y - 1, lay.left_x + width + 1, y + lay.line_pitch - 1, (r, g, b), a, scale=scale)
        draw_text(sub, font, text, lay.left_x, y, scale=scale, rgb=lay.text_rgb)
    for i, text in enumerate(right):
        if not text:
            continue
        y = lay.top_y + i * lay.line_pitch
        width = font.text_width(text)
        x = sw - lay.right_margin - width
        fill(sub, x - 1, y - 1, x + width + 1, y + lay.line_pitch - 1, (r, g, b), a, scale=scale)
        draw_text(sub, font, text, x, y, scale=scale, rgb=lay.text_rgb)


# -- chat / action bar --------------------------------------------------------------------------------------


def render_chat(
    pixels: np.ndarray,
    font: BitmapFont,
    scale: int,
    lines: Sequence[str],
    *,
    layout: OverlayLayout = DEFAULT_LAYOUT,
    rgb: RGB = (255, 255, 255),
    background_alpha: float | None = None,  # None: the layout's (the profile's text background opacity)
) -> None:
    """Draw chat lines; ``lines`` are oldest first (the last one is the newest, at the bottom)."""
    lay = layout.chat
    h, w = pixels.shape[:2]
    _, sh = scaled_size(w, h, scale)
    for m, text in enumerate(reversed(list(lines))):
        top = sh - lay.bottom - m * lay.line_pitch
        fill(pixels, lay.x - 2, top - 1, lay.x + lay.width + 4, top + lay.line_pitch - 1, (0, 0, 0), lay.background_alpha if background_alpha is None else background_alpha, scale=scale)
        draw_text(pixels, font, text, lay.x, top, scale=scale, rgb=rgb, shadow=True)


def render_action_bar(pixels: np.ndarray, font: BitmapFont, scale: int, text: str, *, layout: OverlayLayout = DEFAULT_LAYOUT, rgb: RGB = (255, 255, 255)) -> None:
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    x = sw // 2 - font.text_width(text) // 2
    draw_text(pixels, font, text, x, sh - layout.actionbar.bottom, scale=scale, rgb=rgb, shadow=True)


# -- subtitles --------------------------------------------------------------------------------------------------


def subtitle_grey(age_s: float, layout: OverlayLayout = DEFAULT_LAYOUT) -> int:
    lay = layout.subtitles
    t = max(0.0, min(1.0, age_s / lay.display_s))
    return int(math.floor(lay.fade_from + (lay.fade_to - lay.fade_from) * t))


def render_subtitles(
    pixels: np.ndarray,
    font: BitmapFont,
    scale: int,
    entries: Sequence[tuple[str, SubtitleDirection, float]],
    *,
    layout: OverlayLayout = DEFAULT_LAYOUT,
) -> None:
    """Draw subtitle entries ``(text, direction, age_s)``; entry 0 is the bottom line."""
    lay = layout.subtitles
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    if not entries:
        return
    j = max(font.text_width(t) for t, _, _ in entries)
    j += font.text_width("<") + font.text_width(" ") + font.text_width(">") + font.text_width(" ")
    half = j // 2
    for i, (text, direction, age) in enumerate(entries):
        cx = sw - half - lay.right_margin
        cy = sh - lay.bottom - i * lay.line_pitch
        fill(pixels, cx - half - 1, cy - lay.half_height - 1, cx + half + 1, cy + lay.half_height + 1, (0, 0, 0), lay.box_alpha, scale=scale)
        grey = subtitle_grey(age, layout)
        rgb = (grey, grey, grey)
        top = cy - lay.half_height
        if direction is SubtitleDirection.RIGHT:
            draw_text(pixels, font, ">", cx + half - font.text_width(">"), top, scale=scale, rgb=rgb)
        elif direction is SubtitleDirection.LEFT:
            draw_text(pixels, font, "<", cx - half, top, scale=scale, rgb=rgb)
        o = font.text_width(text)
        draw_text(pixels, font, text, cx - o // 2, top, scale=scale, rgb=rgb)


# -- boss bar --------------------------------------------------------------------------------------------------


def render_boss_bar(
    pixels: np.ndarray,
    font: BitmapFont,
    scale: int,
    name: str,
    fraction: float,
    *,
    layout: OverlayLayout = DEFAULT_LAYOUT,
    progress_rgb: RGB = (236, 0, 184),
    background_rgb: RGB = (90, 10, 70),
    index: int = 0,
) -> int:
    """Draw one boss bar; returns the filled width in GUI units."""
    lay = layout.bossbar
    h, w = pixels.shape[:2]
    sw, _ = scaled_size(w, h, scale)
    x = sw // 2 - lay.bar_width // 2
    y = lay.bar_top + index * lay.pitch
    fill(pixels, x, y, x + lay.bar_width, y + lay.bar_height, background_rgb, scale=scale)
    filled = min(lay.bar_width, int(fraction * lay.fill_divisor))
    if filled > 0:
        fill(pixels, x, y, x + filled, y + lay.bar_height, progress_rgb, scale=scale)
    tw = font.text_width(name)
    draw_text(pixels, font, name, sw // 2 - tw // 2, y - (lay.bar_top - lay.name_top), scale=scale, rgb=(255, 255, 255), shadow=True)
    return filled


# -- death screen ----------------------------------------------------------------------------------------------


def render_death_screen(
    pixels: np.ndarray,
    font: BitmapFont,
    scale: int,
    title: str,
    message: str | None,
    score_line: str | None = None,
    *,
    layout: OverlayLayout = DEFAULT_LAYOUT,
) -> None:
    lay = layout.death
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    # vertical gradient overlay
    r0, g0, b0, a0 = argb_to_rgba(lay.overlay_top_argb)
    r1, g1, b1, a1 = argb_to_rgba(lay.overlay_bottom_argb)
    for yy in range(sh):
        t = yy / max(1, sh - 1)
        rgb = (int(r0 + (r1 - r0) * t), int(g0 + (g1 - g0) * t), int(b0 + (b1 - b0) * t))
        fill(pixels, 0, yy, sw, yy + 1, rgb, a0 + (a1 - a0) * t, scale=scale)
    ts = lay.title_scale
    tw = font.text_width(title)
    cx = sw // 2 // ts
    draw_text(pixels, font, title, cx - tw // 2, lay.title_y, scale=scale * ts, rgb=(255, 255, 255), shadow=True)
    if message:
        mw = font.text_width(message)
        draw_text(pixels, font, message, sw // 2 - mw // 2, lay.message_y, scale=scale, rgb=(255, 255, 255), shadow=True)
    if score_line:
        sw2 = font.text_width(score_line)
        draw_text(pixels, font, score_line, sw // 2 - sw2 // 2, lay.score_y, scale=scale, rgb=(255, 255, 255), shadow=True)


# -- profiler pie chart ----------------------------------------------------------------------------------------


def pie_colour(name: str) -> RGB:
    """A per-entry colour with every channel in [0x44, 0xEE] (like the profiler's name-hash colours)."""
    h = 0
    for ch in name:
        h = (31 * h + ord(ch)) & 0xFFFFFFFF
    v = (h & 0xAAAAAA) + 0x444444
    return (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF


def render_pie(
    pixels: np.ndarray,
    font: BitmapFont,
    path: Sequence[str],
    entries: Sequence[tuple[str, float, float]],
    *,
    total_pct: float = 100.0,
    layout: OverlayLayout = DEFAULT_LAYOUT,
    unspecified_last: bool = False,
) -> None:
    """Draw the profiler legend: header ``[0] a.b.c`` and entries ``(name, pct_parent, pct_total)``."""
    lay = layout.pie
    s = lay.font_scale
    h, w = pixels.shape[:2]
    fw, fh = w // s, h // s
    j, k = fw - lay.centre_right, fh - lay.centre_bottom
    fill_argb(pixels, j - lay.radius - 16, k + lay.header_dy - 16, j + lay.radius + 16, fh, lay.background_argb, scale=s)
    # the disc (drawn above the legend; never overlaps text rows)
    total = sum(max(0.0, e[1]) for e in entries) or 1.0
    start = 0.0
    for name, pp, _ in entries:
        sweep = 360.0 * max(0.0, pp) / total
        cv2.ellipse(pixels, (j * s, k * s), (lay.radius * s, lay.radius * s // 2), 0, start - 90, start + sweep - 90, pie_colour(name)[::-1], -1)
        start += sweep
    header = "[0] " + ".".join(path) + " "
    draw_text(pixels, font, header, j + lay.label_dx, k + lay.header_dy, scale=s, rgb=(255, 255, 255), shadow=True)
    tot = f"{total_pct:.2f}%"
    draw_text(pixels, font, tot, j + lay.total_pct_right - font.text_width(tot), k + lay.header_dy, scale=s, rgb=(255, 255, 255), shadow=True)
    for r, (name, pp, pt) in enumerate(entries):
        y = k + lay.entries_dy + r * lay.entry_pitch
        rgb = pie_colour(name)
        idx = "?" if (unspecified_last and name == "unspecified") else str(r + 1)
        draw_text(pixels, font, f"[{idx}] {name}", j + lay.label_dx, y, scale=s, rgb=rgb, shadow=True)
        a = f"{pp:.2f}%"
        draw_text(pixels, font, a, j + lay.parent_pct_right - font.text_width(a), y, scale=s, rgb=rgb, shadow=True)
        b = f"{pt:.2f}%"
        draw_text(pixels, font, b, j + lay.total_pct_right - font.text_width(b), y, scale=s, rgb=rgb, shadow=True)


# -- live-capture conditions (window chrome, formatted chat, menus) ----------------------------------------------


def render_title_bar(pixels: np.ndarray, height: int = 56, *, bar: int = 246, separator: tuple[int, int] = (208, 233), seed: int = 0) -> None:
    """A macOS-style window title bar over the top ``height`` rows (light appearance).

    Flat grey with a two-row separator at the bottom, three window buttons at the left and
    a dark title in the middle: what a window capture (``kCGWindowImageBoundsIgnoreFraming``)
    of a windowed client carries above the game image. Synthetic; no real UI is copied.
    """
    h, w = pixels.shape[:2]
    pixels[:height] = bar
    pixels[height - 2] = separator[0]
    pixels[height - 1] = separator[1]
    r = max(3, height // 5)
    cy = height // 2 - 1
    for i, col in enumerate(((95, 95, 255), (40, 190, 255), (65, 200, 40))):  # BGR
        cx = 2 * r + 2 + i * (2 * r + r // 2 + 4)
        yy, xx = np.ogrid[:height, :w]
        pixels[:height][(yy - cy) ** 2 + (xx - cx) ** 2 <= r * r] = col
    rng = np.random.default_rng(seed)
    t0, t1 = w // 2 - w // 12, w // 2 + w // 12
    title = rng.random((height // 3, t1 - t0)) < 0.3
    pixels[cy - height // 6 : cy - height // 6 + height // 3, t0:t1][title] = 40


def render_chat_runs(
    pixels: np.ndarray,
    font: BitmapFont,
    scale: int,
    runs: Sequence[tuple[str, RGB, bool]],
    *,
    m: int = 0,
    layout: OverlayLayout = DEFAULT_LAYOUT,
    background_alpha: float | None = None,  # None: the layout's (the profile's text background opacity)
) -> None:
    """One formatted chat line in slot ``m`` (0 = newest): runs of ``(text, rgb, bold)``,
    e.g. ``[("[Debug]:", (255, 255, 85), True), (" Pause ...", (255, 255, 255), False)]``."""
    lay = layout.chat
    h, w = pixels.shape[:2]
    _, sh = scaled_size(w, h, scale)
    top = sh - lay.bottom - m * lay.line_pitch
    fill(pixels, lay.x - 2, top - 1, lay.x + lay.width + 4, top + lay.line_pitch - 1, (0, 0, 0), lay.background_alpha if background_alpha is None else background_alpha, scale=scale)
    x = lay.x
    for text, rgb, bold in runs:
        x += draw_text(pixels, font, text, x, top, scale=scale, rgb=rgb, shadow=True, bold=bold)


def render_menu_buttons(pixels: np.ndarray, scale: int, rects: Sequence[tuple[int, int, int, int]], *, rgb: RGB = (110, 110, 110)) -> None:
    """Opaque menu buttons (GUI-unit rects ``(x, y, w, h)``) drawn after the dim, as screens do."""
    for x, y, bw, bh in rects:
        fill(pixels, x, y, x + bw, y + bh, (0, 0, 0), 1.0, scale=scale)
        fill(pixels, x + 1, y + 1, x + bw - 1, y + bh - 1, rgb, 1.0, scale=scale)
