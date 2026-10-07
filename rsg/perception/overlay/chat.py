"""Chat, system and action-bar lines -> ``tuple[ChatLine, ...]`` (channel CHAT).

Lines are read from the fixed 1.16.1 chat layout (bottom left, newest at the bottom,
white text with shadow on a 50 % black background) and the action-bar slot (centred
above the hotbar). Only bit-exact lines are reported; every line is wrapped as
:class:`~rsg.core.observation.GameText`, which is data and never instructions. A line
recognised by language key carries ``GameText.source = "lang:<key>"`` (the convention the
world model reads); other lines carry ``"chat"`` or ``"actionbar"``.

Recognition goes through the language table, never recalled strings:

* ``chat.type.text`` ("<%s> %s") marks player chat (:attr:`ChatKind.CHAT`); everything
  else in the chat area is :attr:`ChatKind.SYSTEM`;
* ``block.minecraft.set_spawn`` is the respawn-point message (bed clicked);
* ``death.*`` keys are death messages, classified by :func:`classify_death` into
  lava, void, fall, fire, explosion, mob, drowning, starvation, dragon, magic,
  suffocation or unknown. The dragon is recognised by its own language name
  (``entity.minecraft.ender_dragon``) appearing as the killer.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from rsg.core.observation import ChatKind, ChatLine, DeathCause, Frame, GameText, ObsChannel, Reading
from rsg.core.stamp import Stamp

from ..calibration.layout import ActionBarLayout, ChatLayout, F3Layout
from ..text.decode import segments
from ..text.ink import InkMode, InkSpec, reduce_channels, sample_grid, scaled_size
from ..text.lexicon import LangLexicon, MessageMatch
from ..text.reader import LineRead, TextReader
from .base import OverlayContext, OverlaySource

CHAT_TEMPLATE_KEY = "chat.type.text"
SET_SPAWN_KEY = "block.minecraft.set_spawn"
DRAGON_NAME_KEY = "entity.minecraft.ender_dragon"
DEATH_PREFIX = "death."
LANG_SOURCE_PREFIX = "lang:"
"""``GameText.source`` prefix marking a line recognised by language key (consumed by rsg.worldmodel)."""
RECOGNISED_PREFIXES: tuple[str, ...] = (DEATH_PREFIX, SET_SPAWN_KEY, "block.minecraft.spawn.", "block.minecraft.bed.")
"""Language-key families the recogniser matches (deaths, respawn point, bed feedback)."""

# Ordered: the first rule whose prefix matches the death key wins (more specific first).
_CAUSE_RULES: tuple[tuple[str, DeathCause], ...] = (
    ("death.attack.lava", DeathCause.LAVA),
    ("death.attack.outOfWorld", DeathCause.VOID),
    ("death.fell.outOfWorld", DeathCause.VOID),
    ("death.attack.dragonBreath", DeathCause.DRAGON),
    ("death.attack.fall", DeathCause.FALL),
    ("death.fell.", DeathCause.FALL),
    ("death.attack.flyIntoWall", DeathCause.FALL),
    ("death.attack.inFire", DeathCause.FIRE),
    ("death.attack.onFire", DeathCause.FIRE),
    ("death.attack.hotFloor", DeathCause.FIRE),
    ("death.attack.lightningBolt", DeathCause.FIRE),
    ("death.attack.explosion", DeathCause.EXPLOSION),
    ("death.attack.badRespawnPoint", DeathCause.EXPLOSION),
    ("death.attack.fireworks", DeathCause.EXPLOSION),
    ("death.attack.drown", DeathCause.DROWNING),
    ("death.attack.starve", DeathCause.STARVATION),
    ("death.attack.even_more_magic", DeathCause.MAGIC),
    ("death.attack.indirectMagic", DeathCause.MAGIC),
    ("death.attack.magic", DeathCause.MAGIC),
    ("death.attack.wither", DeathCause.MAGIC),
    ("death.attack.inWall", DeathCause.SUFFOCATION),
    ("death.attack.cramming", DeathCause.SUFFOCATION),
    ("death.attack.mob", DeathCause.MOB),
    ("death.attack.player", DeathCause.MOB),
    ("death.attack.arrow", DeathCause.MOB),
    ("death.attack.trident", DeathCause.MOB),
    ("death.attack.fireball", DeathCause.MOB),
    ("death.attack.thrown", DeathCause.MOB),
    ("death.attack.sting", DeathCause.MOB),
    ("death.attack.thorns", DeathCause.MOB),
    ("death.attack.witherSkull", DeathCause.MOB),
)

_DRAGON_OVERRIDABLE = frozenset({DeathCause.MOB, DeathCause.MAGIC, DeathCause.EXPLOSION, DeathCause.UNKNOWN})


def classify_death(key: str, args: tuple[str, ...] = (), lexicon: LangLexicon | None = None) -> DeathCause:
    """Death cause of a ``death.*`` language key (plus its arguments).

    Mob-like causes become DRAGON when the killer argument is the dragon's language
    name; environmental causes (lava, void, fall, ...) keep their category even when
    the dragon knocked the player into them, because that is what decides recovery.
    """
    if not key.startswith(DEATH_PREFIX):
        return DeathCause.UNKNOWN
    cause = DeathCause.UNKNOWN
    for prefix, c in _CAUSE_RULES:
        if key == prefix or key.startswith(prefix + ".") or (prefix.endswith(".") and key.startswith(prefix)):
            cause = c
            break
    if cause in _DRAGON_OVERRIDABLE and lexicon is not None:
        dragon = lexicon.get(DRAGON_NAME_KEY)
        if dragon and any(a.strip() == dragon for a in args[1:]):
            return DeathCause.DRAGON
    return cause


@dataclass(frozen=True, slots=True)
class RecognisedMessage:
    """A game message identified by its language key."""

    key: str
    text: str
    args: tuple[str, ...]
    death_cause: DeathCause | None = None

    @property
    def is_death(self) -> bool:
        return self.key.startswith(DEATH_PREFIX)

    @property
    def is_set_spawn(self) -> bool:
        return self.key == SET_SPAWN_KEY

    @property
    def subject(self) -> str | None:
        """First placeholder (the player's name in death messages)."""
        return self.args[0] if self.args else None


class MessageRecogniser:
    """Matches decoded lines against the language table."""

    def __init__(self, lexicon: LangLexicon, prefixes: tuple[str, ...] = RECOGNISED_PREFIXES) -> None:
        self.lexicon = lexicon
        self.prefixes = prefixes

    def recognise(self, text: str) -> RecognisedMessage | None:
        m: MessageMatch | None = self.lexicon.match(text, self.prefixes)
        if m is None:
            return None
        cause = classify_death(m.key, m.args, self.lexicon) if m.key.startswith(DEATH_PREFIX) else None
        return RecognisedMessage(key=m.key, text=m.text, args=m.args, death_cause=cause)

    def is_player_chat(self, text: str) -> bool:
        return self.lexicon.match(text, (CHAT_TEMPLATE_KEY,)) is not None


class ChatReader:
    """Reads the chat lines and the action-bar line from fixed layouts."""

    def __init__(
        self,
        reader: TextReader,
        chat: ChatLayout,
        actionbar: ActionBarLayout,
        *,
        ink_floor: int | None = None,
        ink_mode: InkMode | None = None,
        f3: F3Layout | None = None,
        tint_argb: int | None = None,
    ) -> None:
        self.reader = reader
        self.tint_argb = tint_argb  # a full-screen overlay drawn over the chat (the death screen's red gradient)
        self.f3 = f3 or F3Layout()  # the F3 left column reaches the chat area at large GUI scales
        self.chat = chat
        self.actionbar = actionbar
        self.ink_floor = chat.ink_floor if ink_floor is None else ink_floor  # lower under the death-screen tint
        # MAX by default: formatted chat is coloured (the "[Debug]:" prefix is bold yellow,
        # MIN 0x55) and inside the 50 % black background no scene pixel exceeds ~128 in any
        # channel. The death screen's red tint needs MIN (its red channel is high).
        self.ink_mode = InkMode(chat.ink_mode) if ink_mode is None else ink_mode

    def background_ceiling(self) -> int:
        """Brightest value a pixel under the chat background can have (plus margin)."""
        lay = self.chat
        base = (1.0 - lay.background_alpha) * 255.0
        if self.tint_argb is not None:
            ta = ((self.tint_argb >> 24) & 0xFF) / 255.0
            tmax = max((self.tint_argb >> 16) & 0xFF, (self.tint_argb >> 8) & 0xFF, self.tint_argb & 0xFF)
            base = base * (1.0 - ta) + ta * tmax  # an opaque black box turns tint-coloured under the overlay
        return int(np.ceil(base)) + lay.background_margin

    def read_chat(self, pixels: np.ndarray, scale: int) -> list[LineRead]:
        """Visible chat lines, oldest first. Stops at the first slot above the newest line
        that has no chat background (the background row above each line's text proves it)."""
        lay = self.chat
        h, w = pixels.shape[:2]
        sw, sh = scaled_size(w, h, scale)
        floor = self.ink_floor if self.ink_mode is InkMode.MIN else max(self.ink_floor, self.background_ceiling() + 1)
        spec = InkSpec(mode=self.ink_mode, threshold=None, otsu_floor=floor, otsu_ceiling=250)
        n_cols = max(0, min(lay.width + 2, sw - lay.x))
        ceiling = self.background_ceiling()
        out: list[LineRead] = []
        for m in range(lay.max_lines):
            top = sh - lay.bottom - m * lay.line_pitch
            if top - 1 < 0 or n_cols == 0:
                break
            y0 = (top - 1) * scale
            row = reduce_channels(pixels[y0 : y0 + scale, lay.x * scale : (lay.x + n_cols) * scale], InkMode.MAX)
            if row.shape[1] < n_cols * scale:
                row = np.pad(row, ((0, 0), (0, n_cols * scale - row.shape[1])), constant_values=255)
            outside = row.reshape(scale, n_cols, scale).mean(axis=(0, 2)) > ceiling
            if outside[: lay.start_probe].mean() > 0.5:
                break  # no chat background where a line would start
            sample = sample_grid(pixels, lay.x * scale, top * scale, n_cols, scale, spec)
            codes = sample.codes.copy()
            codes[outside] = 0  # scenery beyond the background box
            if not codes.any():
                break
            sample = replace(sample, codes=codes)
            line = self.reader.decode_span(sample, 0, n_cols, mode=spec.mode, starts=[0], approximate=False)
            if line.text is None:  # formatted text: bold runs ("[Debug]:" prefixes, titles)
                line = self.reader.decode_span(sample, 0, n_cols, mode=spec.mode, starts=[0], approximate=False, bold=True)
            if self._f3_in_slot(pixels, scale, top, line):
                break  # an F3 line, not chat: chat would cover it with its background, so no chat from here up
            if line.text is None and not codes[: lay.start_probe].any():
                break  # every chat line starts at the left edge: ink elsewhere on a dark scene is not chat
            out.append(line)
        out.reverse()
        return out

    def _f3_in_slot(self, pixels: np.ndarray, scale: int, top: int, line: LineRead) -> bool:
        """True when the chat slot at ``top`` shows an F3 left-column line instead of chat.

        With F3 open the left column runs into the chat area (at GUI scale 7 on a Retina
        window it reaches the bottom), and its grey box passes for chat background. A chat
        line is drawn over F3 with its own background, which dims the F3 text under the F3
        ink threshold; so F3 text that still decodes at its own band position means no chat
        line covers it. When the band coincides with the slot the colour decides (F3 text is
        0xE0E0E0 grey without shadow, chat text is white or coloured).
        """
        f3 = self.f3
        n_cols = max(0, (pixels.shape[1] // scale) - f3.left_x)
        spec = InkSpec(mode=InkMode.MIN, threshold=f3.ink_threshold)
        dec = self.reader.decoder(None)
        for band_top in range(top - 7, top + 8):
            if (band_top - f3.top_y) % f3.line_pitch or band_top < f3.top_y:
                continue
            if band_top == top:
                if line.text is not None and line.exact and line.rgb is not None:
                    r, g, b = line.rgb
                    grey = max(r, g, b) - min(r, g, b) <= 12
                    if grey and abs(min(r, g, b) - f3.text_rgb[0]) <= 12:
                        return True
                continue
            sample = sample_grid(pixels, f3.left_x * scale, band_top * scale, n_cols, scale, spec)
            found: list[tuple[str, int, int]] = []
            dec.exact(sample.codes, [0], prefixes=found)
            if any(len(t.strip()) >= 4 for t, _, _ in found):
                return True
        return False

    def read_action_bar(self, pixels: np.ndarray, scale: int) -> LineRead | None:
        """The centred action-bar message, if one decodes exactly and is centred."""
        lay = self.actionbar
        h, w = pixels.shape[:2]
        sw, sh = scaled_size(w, h, scale)
        top = sh - lay.bottom
        if top < 0:
            return None
        x0 = max(0, sw // 2 - lay.half_width)
        n = min(sw, sw // 2 + lay.half_width) - x0
        spec = InkSpec(mode=InkMode.MIN, threshold=lay.ink_threshold)
        sample = sample_grid(pixels, x0 * scale, top * scale, n, scale, spec)
        dec = self.reader.decoder(None)
        best: LineRead | None = None
        for s0, e0 in segments(sample.codes, 3 * dec.space_advance + 1):
            line = self.reader.decode_span(sample, max(0, s0 - dec.max_leading_blank), min(n, e0 + dec.max_advance), mode=spec.mode, approximate=False, stats=False)
            if line.text is None or not line.exact:
                continue
            width = self.reader.font.text_width(line.text)
            expected_x = sw // 2 - width // 2 - x0
            if abs(line.start_col - expected_x) <= 1 and (best is None or len(line.text) > len(best.text or "")):
                best = line
        return best


class ChatSource(OverlaySource):
    """ObservationSource for the CHAT channel (chat, system and action-bar lines)."""

    channel = ObsChannel.CHAT
    source_id = "perception.overlay.chat"

    def __init__(self, ctx: OverlayContext) -> None:
        super().__init__(ctx)
        self.chat_reader = ChatReader(ctx.reader, ctx.layout.chat, ctx.layout.actionbar, f3=ctx.layout.f3)
        self.recogniser = MessageRecogniser(ctx.lexicon) if ctx.lexicon is not None else None

    def kind_of(self, text: str) -> ChatKind:
        if self.recogniser is not None and self.recogniser.is_player_chat(text):
            return ChatKind.CHAT
        return ChatKind.SYSTEM

    def read_lines(self, frame: Frame | np.ndarray) -> tuple[list[ChatLine], int]:
        """Exact lines as ChatLines plus the number of chat slots that did not decode.

        Under a menu's dim (Esc menu open: the chat is drawn, then dimmed) the plain read
        finds nothing; the lines are then read from the undimmed image.
        """
        px = self.ctx.game_pixels(frame)
        scale = self.ctx.scale_for(frame)
        lines, bad = self._read_pixels(px, scale)
        if (bad or not lines) and self.ctx.is_dimmed(frame):
            und = self.ctx.undimmed_pixels(frame)
            if und is not None:
                lines2, bad2 = self._read_pixels(und, scale)
                if len(lines2) > len(lines) or (len(lines2) == len(lines) and bad2 < bad):
                    return lines2, bad2
        return lines, bad

    def _read_pixels(self, px: np.ndarray, scale: int) -> tuple[list[ChatLine], int]:
        lines: list[ChatLine] = []
        bad = 0
        for ln in self.chat_reader.read_chat(px, scale):
            if ln.text is None or not ln.exact or ln.alternatives:
                bad += 1
                continue
            lines.append(ChatLine(text=GameText(text=ln.text, source=self.source_tag(ln.text, "chat")), kind=self.kind_of(ln.text)))
        bar = self.chat_reader.read_action_bar(px, scale)
        if bar is not None and bar.text:
            lines.append(ChatLine(text=GameText(text=bar.text, source=self.source_tag(bar.text, "actionbar")), kind=ChatKind.ACTIONBAR))
        return lines, bad

    def source_tag(self, text: str, default: str) -> str:
        """``lang:<key>`` for lines recognised by language key (the world model's convention), else ``default``."""
        if self.recogniser is None:
            return default
        rec = self.recogniser.recognise(text)
        return f"{LANG_SOURCE_PREFIX}{rec.key}" if rec is not None else default

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[tuple[ChatLine, ...]]:
        lines, bad = self.read_lines(frame)
        if not lines and not bad and self.ctx.is_uniform(self.ctx.game_pixels(frame)):
            return self.unknown(stamp, "blank frame: cannot tell whether chat is shown")
        detail = f"{bad} chat line(s) unreadable" if bad else None
        conf = 1.0 if not bad else max(0.5, 1.0 - 0.1 * bad)
        return self.ok(tuple(lines), stamp, conf, detail)

    def recognise(self, line: ChatLine) -> RecognisedMessage | None:
        """Convenience: recognise a ChatLine's text (None without a language table)."""
        return None if self.recogniser is None else self.recogniser.recognise(line.text.text)
