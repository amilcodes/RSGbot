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

from ..calibration.layout import ActionBarLayout, ChatLayout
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

    def __init__(self, reader: TextReader, chat: ChatLayout, actionbar: ActionBarLayout, *, ink_floor: int | None = None) -> None:
        self.reader = reader
        self.chat = chat
        self.actionbar = actionbar
        self.ink_floor = chat.ink_floor if ink_floor is None else ink_floor  # lower under the death-screen tint

    def background_ceiling(self) -> int:
        """Brightest value a pixel under the chat background can have (plus margin)."""
        lay = self.chat
        return int(np.ceil((1.0 - lay.background_alpha) * 255.0)) + lay.background_margin

    def read_chat(self, pixels: np.ndarray, scale: int) -> list[LineRead]:
        """Visible chat lines, oldest first. Stops at the first slot above the newest line
        that has no chat background (the background row above each line's text proves it)."""
        lay = self.chat
        h, w = pixels.shape[:2]
        sw, sh = scaled_size(w, h, scale)
        spec = InkSpec(mode=InkMode.MIN, threshold=None, otsu_floor=self.ink_floor, otsu_ceiling=250)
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
            out.append(self.reader.decode_span(sample, 0, n_cols, mode=spec.mode, starts=[0], approximate=False, stats=False))
        out.reverse()
        return out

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
        self.chat_reader = ChatReader(ctx.reader, ctx.layout.chat, ctx.layout.actionbar)
        self.recogniser = MessageRecogniser(ctx.lexicon) if ctx.lexicon is not None else None

    def kind_of(self, text: str) -> ChatKind:
        if self.recogniser is not None and self.recogniser.is_player_chat(text):
            return ChatKind.CHAT
        return ChatKind.SYSTEM

    def read_lines(self, frame: Frame | np.ndarray) -> tuple[list[ChatLine], int]:
        """Exact lines as ChatLines plus the number of chat slots that did not decode."""
        px = self.ctx.game_pixels(frame)
        scale = self.ctx.scale_for(frame)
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
