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

from ..overlay.chat import ChatReader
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
        px, s, sw, sh = g.pixels, g.scale, g.sw, g.sh
        hud = ctx.hud
        hb = read_hotbar_frame(px, sw, sh, s, ctx.sheets, hud)
        if not hb.visible:
            return HudParse(False, g, hb, detail=f"hotbar not visible (score {hb.score:.2f}): a screen is open, the HUD is hidden or occluded")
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
        effects = self.effects.read(px, sw, s)
        attack = self.attack.read(px, sw, sh, s)
        overlays = read_overlays(px, sw, sh, s, hud)
        mount_msg = self._mount_message(px, s)
        return HudParse(
            visible=True, geometry=g, hotbar_frame=hb, hotbar=tuple(slots), offhand_present=present, offhand=off,
            hearts=hearts, food=food, mount=mount, armor=armor, air=air, xp=xp, effects=effects, attack=attack,
            overlays=overlays, mount_message=mount_msg,
        )

    def _mount_message(self, px: np.ndarray, scale: int) -> bool:
        lex = self.ctx.lexicon
        if lex is None or lex.get(MOUNT_ONBOARD_KEY) is None:
            return False
        line = self.chat.read_action_bar(px, scale)
        if line is None or not line.text:
            return False
        return lex.match(line.text, (MOUNT_ONBOARD_KEY,)) is not None
