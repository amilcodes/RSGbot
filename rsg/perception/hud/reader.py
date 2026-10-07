"""HUD frame -> :class:`HudParse` (everything read, with evidence) -> :class:`~rsg.core.observation.HudState`.

Field semantics (``HudState``):

* ``health`` / ``absorption``: HP as displayed (the client rounds fractional health
  up), from the heart rows; ``hunger`` and ``armor`` in points; ``air`` in full
  bubbles (10 when the bar is hidden *and* the view is not underwater; 0 when no
  bubble is drawn underwater; unknown otherwise).
* ``hotbar``: nine :class:`~rsg.core.items.SlotReading` (empty and unknown are distinct),
  ``offhand`` (the frame is drawn only for a non-empty offhand, so an absent frame
  next to a verified hotbar reads EMPTY).
* ``effects``: the icons in the top-right boxes (no durations: the HUD does not show
  them; the inventory screen does, see :mod:`rsg.perception.gui.containers`).
* ``on_fire`` / ``in_lava_overlay`` / ``underwater``: colour heuristics, published only
  when the overlay thresholds are validated (``OverlayThresholds.validated``); unknown
  otherwise.
* ``attack_cooldown``: from the crosshair indicator; unknown while F3 replaces the
  crosshair with the debug axes.
* ``mounted``: True when a living mount's hearts replace the food row or the
  "dismount" action-bar message (``mount.onboard``) is visible; otherwise unknown
  (a boat changes nothing on the HUD).
* ``saturation_estimate`` is never displayed and stays None.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from rsg.core.items import SlotReading
from rsg.core.observation import Frame, HudState

from ..calibration.geometry import dim_alpha, dim_present
from ..calibration.layout import PauseDimLayout
from ..overlay.chat import ChatReader
from ..text.ink import scaled_size
from .bars import CountRow, HeartsRead, StatusBarReader
from .context import FrameGeometry, HudGuiContext
from .indicators import (
    AttackIndicatorReader,
    AttackRead,
    EffectsRead,
    EffectsReader,
    HotbarFrame,
    OverlayRead,
    XpRead,
    read_hotbar_frame,
    read_offhand_frame,
    read_overlays,
    read_xp,
    slot_background,
)
from .slots import SlotAnalysis

MOUNT_ONBOARD_KEY = "mount.onboard"


def undim_rows(pixels: np.ndarray, y0: int, layout: PauseDimLayout | None = None) -> np.ndarray:
    """A copy of the game image with the menu dim inverted on rows ``y0`` .. bottom (BGR uint8).

    The gradient spans the whole game image (its alpha depends on the row's position in the full
    height), so the rows are inverted with the full-height gradient, not a gradient over the slice.
    """
    out = pixels.copy()
    h = pixels.shape[0]
    if y0 >= h:
        return out
    alpha, colour = dim_alpha(h, layout)
    a = alpha[y0:, None, None]
    c = colour[y0:, None, :]
    band = out[y0:].astype(np.float32)
    band -= a * c
    band /= 1.0 - a
    band += 0.5
    np.clip(band, 0, 255, out=band)
    out[y0:] = band.astype(np.uint8)
    return out


@dataclass(frozen=True)
class HudParse:
    """Everything the HUD reader saw in one frame."""

    visible: bool
    geometry: FrameGeometry | None
    hotbar_frame: HotbarFrame | None = None
    hotbar: tuple[SlotAnalysis, ...] = ()
    offhand_present: bool | None = None
    offhand: SlotAnalysis | None = None
    hearts: HeartsRead | None = None
    food: CountRow | None = None
    mount: CountRow | None = None
    armor: CountRow | None = None
    air: CountRow | None = None
    xp: XpRead | None = None
    effects: EffectsRead | None = None
    attack: AttackRead | None = None
    overlays: OverlayRead | None = None
    mount_message: bool = False
    detail: str = ""
    notes: dict[str, str] = field(default_factory=dict)

    # -- HudState ------------------------------------------------------------------------------------------------
    def air_bubbles(self) -> int | None:
        if self.air is None:
            return None
        if self.air.visible:
            return self.air.value
        if self.food is None or not self.food.visible:
            return None  # HUD not verified
        ov = self.overlays
        if ov is None or not ov.validated:
            return None  # an unvalidated colour heuristic must not decide between full air and drowning
        if ov.underwater is True:
            return 0
        if ov.underwater is False and ov.clearly_dry:
            return 10
        return None

    def mounted(self) -> bool | None:
        if self.mount is not None and self.mount.visible:
            return True
        if self.mount_message:
            return True
        return None

    def hotbar_counts(self) -> tuple[int | None, ...]:
        """The verified stack count of each hotbar slot, independent of icon recognition (() when unread).

        ``HudState.hotbar`` cannot carry a count on an UNKNOWN slot; this keeps "a stack of 32 of
        something" available (None: no count drawn, i.e. empty, a single item or unreadable).
        """
        return tuple(a.count_value for a in self.hotbar) if len(self.hotbar) == 9 else ()

    def unrecognised_counts(self) -> dict[str, int]:
        """``{"slot 0": 32, "offhand": 5}``: counts read on slots whose icon is UNKNOWN."""
        out = {f"slot {n}": a.count.count for n, a in enumerate(self.hotbar) if a.unknown_with_count and a.count.count is not None}
        if self.offhand is not None and self.offhand.unknown_with_count and self.offhand.count.count is not None:
            out["offhand"] = self.offhand.count.count
        return out

    def offhand_reading(self) -> SlotReading | None:
        if self.offhand_present is None:
            return None
        if self.offhand_present is False:
            return SlotReading.empty(confidence=0.9)
        return self.offhand.reading if self.offhand is not None else SlotReading.unknown()

    def to_state(self) -> HudState:
        h = self.hearts
        health = float(h.health) if h is not None and h.health is not None else None
        absorption = float(h.absorption) if h is not None and h.absorption is not None else None
        hunger = self.food.value if self.food is not None and self.food.visible else None
        hotbar = tuple(a.reading for a in self.hotbar) if len(self.hotbar) == 9 else ()
        sel = self.hotbar_frame.selected if self.hotbar_frame is not None else None
        effects = self.effects.readings() if self.effects is not None and self.effects.read else None
        ov = self.overlays
        return HudState(
            health=health,
            absorption=absorption,
            hunger=hunger,
            saturation_estimate=None,
            air=self.air_bubbles(),
            armor=self.armor.value if self.armor is not None else None,
            xp_level=self.xp.level if self.xp is not None and self.xp.bar_visible else None,
            selected_slot=sel,
            hotbar=hotbar,
            offhand=self.offhand_reading(),
            effects=effects,
            on_fire=ov.on_fire if ov is not None else None,
            in_lava_overlay=ov.in_lava if ov is not None else None,
            underwater=ov.underwater if ov is not None else None,
            attack_cooldown=self.attack.cooldown if self.attack is not None else None,
            mounted=self.mounted(),
        )

    def confidence(self) -> float:
        """Reading-level confidence: the weakest of hearts, hunger and the hotbar frame.

        Each hotbar ``SlotReading`` carries its own confidence (consumers threshold per slot).
        """
        vals: list[float] = []
        if self.hearts is not None and self.hearts.health is not None:
            vals.append(self.hearts.confidence)
        if self.food is not None and self.food.value is not None:
            vals.append(self.food.confidence)
        if self.hotbar_frame is not None and self.hotbar_frame.visible:
            vals.append(self.hotbar_frame.score)
        return float(min(vals)) if vals else 0.0


class HudReader:
    """Reads every HUD element of a frame."""

    def __init__(self, ctx: HudGuiContext) -> None:
        self.ctx = ctx
        self.bars = StatusBarReader(ctx.sheets, ctx.hud, ctx.overlay.layout.chat)
        self.effects = EffectsReader(ctx.sheets, ctx.textures, ctx.hud)
        self.attack = AttackIndicatorReader(ctx.sheets, ctx.hud)
        lay = ctx.overlay.layout
        self.chat = ChatReader(ctx.reader, lay.chat, lay.actionbar)

    def read(self, frame: Frame | np.ndarray) -> HudParse:
        ctx = self.ctx
        g = ctx.geometry(frame)
        hud = ctx.hud
        hb = read_hotbar_frame(g.pixels, g.sw, g.sh, g.scale, ctx.sheets, hud)
        notes: dict[str, str] = {}
        h, w = g.pixels.shape[:2]
        if hb.visible:
            ctx.reset_scale_probe("hud", w, h)
        elif ctx.scale_probe_due("hud", w, h):
            found = self._detect_scale(frame, g)
            if found is not None:
                notes["gui_scale"] = f"hotbar verified at GUI scale {found[0].scale}, not the configured {g.scale}"
                g, hb = found
                ctx.reset_scale_probe("hud", w, h)
        dimmed = False
        if not hb.visible:
            found_dim = self._through_dim(frame, g)
            if found_dim is not None:
                g, hb = found_dim
                dimmed = True
                notes["menu_dim"] = "HUD read through the menu background dim (a menu screen is open)"
        if not hb.visible:
            return HudParse(False, g, hb, detail=f"hotbar not visible (score {hb.score:.2f}): a screen is open, the HUD is hidden or occluded")
        declared = ctx.declared_scale(frame, w, h)
        if "gui_scale" not in notes and not ctx.scale_pinned and g.scale != declared:
            src = ctx.overlay.geometry_for(frame).source
            how = {"probe": "the F3 text", "hotbar": "the hotbar", "fallback": "the hotbar"}.get(src, src)
            notes["gui_scale"] = f"GUI scale {g.scale} measured from {how}, not the configured {declared}"
        px, s, sw, sh = g.pixels, g.scale, g.sw, g.sh
        slots: list[SlotAnalysis] = []
        for n in range(hud.hotbar.slots):
            bg = slot_background(ctx.sheets, hud, n, hb.selected)
            x, y = hud.hotbar_item(sw, sh, n)
            if bg is None:
                break
            slots.append(ctx.slots.read(px, x, y, s, bg, hover=False))
        present, _, off_bg = read_offhand_frame(px, sw, sh, s, ctx.sheets, hud)
        off: SlotAnalysis | None = None
        if present and off_bg is not None:
            ox, oy = hud.offhand_item(sw, sh)
            off = ctx.slots.read(px, ox, oy, s, off_bg, hover=False)
        hearts = self.bars.read_hearts(px, sw, sh, s)
        food = self.bars.read_food(px, sw, sh, s)
        mount = self.bars.read_mount(px, sw, sh, s) if not food.visible else CountRow(False)
        # the armour row sits above the heart rows: only a fully read health bar verifies their number
        armor = self.bars.read_armor(px, sw, sh, s, hearts.rows) if hearts.health is not None and hearts.rows is not None else CountRow(True, None, 0.0, detail="heart rows not verified")
        air = self.bars.read_air(px, sw, sh, s) if not mount.visible else CountRow(True, None, 0.0, detail="air row moves above mount hearts")
        xp = read_xp(px, sw, sh, s, ctx.sheets, hud, ctx.reader)
        if dimmed:
            # only the HUD rows were un-dimmed; the effect boxes, crosshair and world view were not
            effects = EffectsRead(False, detail="menu dim: effect boxes not read")
            attack = AttackRead(None, None, 0.0, "menu dim: crosshair not read")
            overlays = OverlayRead(None, None, None, 0.0, 0.0, 0.0, False, "menu dim: world view not read")
        else:
            effects = self.effects.read(px, sw, s)
            attack = self.attack.read(px, sw, sh, s)
            overlays = read_overlays(px, sw, sh, s, hud)
        mount_msg = self._mount_message(px, s)
        return HudParse(
            visible=True, geometry=g, hotbar_frame=hb, hotbar=tuple(slots), offhand_present=present, offhand=off,
            hearts=hearts, food=food, mount=mount, armor=armor, air=air, xp=xp, effects=effects, attack=attack,
            overlays=overlays, mount_message=mount_msg, notes=notes,
        )

    HUD_ROWS = 100
    """GUI units above the bottom edge that hold every HUD row (hotbar, xp, 4 heart rows, armour, air,
    action bar, the newest chat line beside them) and are un-dimmed under a menu."""

    def _through_dim(self, frame: Frame | np.ndarray, g: FrameGeometry) -> tuple[FrameGeometry, HotbarFrame] | None:
        """The HUD under a menu's background dim, when the hotbar verifies once the dim is inverted.

        Every 1.16.1 menu over a world (the Esc game menu, options, advancements ...) first draws a
        fixed translucent gradient over the whole HUD (:mod:`rsg.perception.calibration.geometry`),
        so the dimmed hotbar no longer matches its sprite. The gradient is an exact per-row affine
        map: only the bottom :attr:`HUD_ROWS` GUI units are inverted (cost), at the current scale and,
        throttled, at the other candidate scales. None when the frame is not consistent with the dim.
        """
        ctx = self.ctx
        lay = ctx.overlay.layout.pause_dim
        if not dim_present(g.pixels, lay):
            return None
        h, w = g.pixels.shape[:2]
        scales = [g.scale]
        if ctx.scale_probe_due("hud_dim", w, h):
            scales += [s for s in ctx.candidate_scales(w, h) if s != g.scale]
        y0 = max(0, h - self.HUD_ROWS * max(scales))
        und = undim_rows(g.pixels, y0, lay)
        hits: list[tuple[FrameGeometry, HotbarFrame]] = []
        for s in scales:
            sw, sh = scaled_size(w, h, s)
            hb = read_hotbar_frame(und, sw, sh, s, ctx.sheets, ctx.hud)
            if hb.visible:
                hits.append((FrameGeometry(und, s, sw, sh, g.origin_px), hb))
                if s == g.scale:
                    break
        if not hits:
            return None
        if hits[0][0].scale == g.scale:
            ctx.reset_scale_probe("hud_dim", w, h)
            return hits[0]
        if len(hits) != 1:
            return None
        ctx.note_detected_scale(w, h, hits[0][0].scale)
        ctx.reset_scale_probe("hud_dim", w, h)
        return hits[0]

    def _detect_scale(self, frame: Frame | np.ndarray, g: FrameGeometry) -> tuple[FrameGeometry, HotbarFrame] | None:
        """The one other GUI scale at which the hotbar verifies, when the current scale shows none.

        A profile / frame scale that disagrees with the client (GUI scale "Auto" on a large Retina
        window is 6-8, not the profile's default), or a GUI-scale change made in the options screen
        mid-session, leaves every HUD read UNKNOWN. The hotbar is drawn at a fixed place for each
        scale, so it identifies the scale. The caller throttles the probe
        (:meth:`HudGuiContext.scale_probe_due`; never when a calibration record pins the scale);
        ambiguous results (two scales verify) are not used.
        """
        ctx = self.ctx
        h, w = g.pixels.shape[:2]
        hits: list[tuple[FrameGeometry, HotbarFrame]] = []
        for s in ctx.candidate_scales(w, h):
            if s == g.scale:
                continue
            g2 = ctx.geometry(frame, scale=s)
            hb2 = read_hotbar_frame(g2.pixels, g2.sw, g2.sh, s, ctx.sheets, ctx.hud)
            if hb2.visible:
                hits.append((g2, hb2))
        if len(hits) != 1:
            return None
        ctx.note_detected_scale(w, h, hits[0][0].scale)
        return hits[0]

    def _mount_message(self, px: np.ndarray, scale: int) -> bool:
        lex = self.ctx.lexicon
        if lex is None or lex.get(MOUNT_ONBOARD_KEY) is None:
            return False
        line = self.chat.read_action_bar(px, scale)
        if line is None or not line.text:
            return False
        return lex.match(line.text, (MOUNT_ONBOARD_KEY,)) is not None
