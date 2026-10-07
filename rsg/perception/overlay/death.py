"""Death screen + death message -> :class:`rsg.core.observation.DeathInfo` (channel DEATH).

The 1.16.1 death screen draws a red gradient over the world, the title
(``deathScreen.title``; ``deathScreen.title.hardcore`` in hardcore) centred at double
scale, and the death message centred below it; the same message is also posted to
chat. :class:`DeathSource` needs positive evidence for either answer:

* ``dead=True`` when the title is read and matches the language table, with the
  message from the death screen (or, failing that, the newest recognised death
  message in chat) and its classified cause (:func:`~.chat.classify_death`);
* ``dead=False`` only when the gradient tint is provably absent (:func:`death_tint`:
  pixels on rows the screen draws no widget on fall outside what any scene under the
  gradient can produce) and the newest chat line is not a death message;
* UNKNOWN otherwise: a blank / black capture, a tinted frame whose title is unreadable
  or not in the language table (another client language, occlusion, a wrong
  ``title_y``), an ambiguous tint test, or a death message newest in chat without the
  screen;
* UNAVAILABLE without a language table (the title cannot be recognised without it).
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from rsg.core.observation import DeathCause, DeathInfo, Frame, GameText, ObsChannel, Reading
from rsg.core.stamp import Stamp

from ..calibration.layout import DeathScreenLayout
from ..text.decode import segments
from ..text.ink import InkMode, InkSpec, sample_grid, scaled_size
from ..text.render import argb_to_rgba
from ..text.lexicon import normalise
from ..text.reader import LineRead, TextReader
from .base import OverlayContext, OverlaySource
from .chat import LANG_SOURCE_PREFIX, ChatReader, MessageRecogniser, RecognisedMessage

TITLE_KEYS: tuple[str, ...] = ("deathScreen.title", "deathScreen.title.hardcore")

TINT_PRESENT = "present"
TINT_ABSENT = "absent"
TINT_AMBIGUOUS = "ambiguous"


def death_tint(pixels: np.ndarray, scale: int, layout: DeathScreenLayout) -> tuple[str, float]:
    """Is the death-screen gradient over this frame? Returns (verdict, fraction in bounds).

    On the sampled rows every pixel is ``a*C + (1-a)*S`` for some scene colour S, so each
    channel lies in ``[a*C, a*C + (1-a)*255]`` with the gradient's colour C and alpha a at
    that row. A frame with many pixels outside those bounds cannot be under the tint
    (``absent``); one with nearly all inside may be (``present``); in between is
    ``ambiguous``. Pixels are BGR.
    """
    h, w = pixels.shape[:2]
    sw, sh = scaled_size(w, h, scale)
    if sw <= 0 or sh <= 1:
        return TINT_AMBIGUOUS, 0.0
    r0, g0, b0, a0 = argb_to_rgba(layout.overlay_top_argb)
    r1, g1, b1, a1 = argb_to_rgba(layout.overlay_bottom_argb)
    c0 = np.array([b0, g0, r0], np.float32)
    c1 = np.array([b1, g1, r1], np.float32)
    rows = sorted({y for y in layout.tint_rows_top if 0 <= y < sh} | {sh - 1 - y for y in layout.tint_rows_bottom if 0 <= sh - 1 - y < sh})
    cols = np.arange(0, sw, max(1, layout.tint_column_stride)) * scale + scale // 2
    cols = cols[cols < w]
    if not rows or cols.size == 0:
        return TINT_AMBIGUOUS, 0.0
    inside = 0
    total = 0
    m = float(layout.tint_margin)
    for y in rows:
        t = y / (sh - 1)
        a = a0 + (a1 - a0) * t
        c = c0 + (c1 - c0) * t
        lo = a * c - m
        hi = a * c + (1.0 - a) * 255.0 + m
        py = min(h - 1, y * scale + scale // 2)
        px = pixels[py, cols].astype(np.float32)
        ok = ((px >= lo) & (px <= hi)).all(axis=1)
        inside += int(ok.sum())
        total += int(ok.size)
    frac = inside / total
    if frac >= layout.tint_present_min:
        return TINT_PRESENT, frac
    if frac < layout.tint_absent_below:
        return TINT_ABSENT, frac
    return TINT_AMBIGUOUS, frac


@dataclass(frozen=True)
class DeathScreenRead:
    title: LineRead | None
    message: LineRead | None


class DeathScreenReader:
    """Reads the centred title (double scale) and message lines of the death screen."""

    def __init__(self, reader: TextReader, layout: DeathScreenLayout) -> None:
        self.reader = reader
        self.layout = layout

    def _centred(self, pixels: np.ndarray, top: int, unit: int, width_units: int) -> LineRead | None:
        """A centred line whose font pixel is ``unit`` screen pixels, top at ``top`` units."""
        spec = InkSpec(mode=InkMode.MIN, threshold=self.layout.ink_threshold)
        sample = sample_grid(pixels, 0, top * unit, width_units, unit, spec)
        dec = self.reader.decoder(None)
        best: LineRead | None = None
        spans = segments(sample.codes, 3 * dec.space_advance + 1)
        if not spans:
            return None
        # centred text may contain wide gaps only between words; decode the hull of all spans
        s0, e0 = spans[0][0], spans[-1][1]
        line = self.reader.decode_span(sample, max(0, s0 - dec.max_leading_blank), min(width_units, e0 + dec.max_advance), mode=spec.mode, approximate=False, stats=False)
        if line.text is not None and line.exact:
            width = self.reader.font.text_width(line.text)
            if abs(line.start_col - (width_units // 2 - width // 2)) <= 1:
                best = line
        return best

    def read(self, pixels: np.ndarray, scale: int) -> DeathScreenRead:
        lay = self.layout
        h, w = pixels.shape[:2]
        sw, _ = scaled_size(w, h, scale)
        ts = lay.title_scale
        title = self._centred(pixels, lay.title_y, scale * ts, (sw // ts))
        message = self._centred(pixels, lay.message_y, scale, sw) if title is not None else None
        return DeathScreenRead(title, message)


class DeathSource(OverlaySource):
    """ObservationSource for the DEATH channel."""

    channel = ObsChannel.DEATH
    source_id = "perception.overlay.death"

    def __init__(self, ctx: OverlayContext) -> None:
        super().__init__(ctx)
        self.screen_reader = DeathScreenReader(ctx.reader, ctx.layout.death)
        # the death screen tints everything (chat included) red; read chat with a lower floor
        self.chat_reader = ChatReader(ctx.reader, ctx.layout.chat, ctx.layout.actionbar, ink_floor=ctx.layout.death.chat_ink_floor, ink_mode=InkMode.MIN, f3=ctx.layout.f3, tint_argb=ctx.layout.death.overlay_bottom_argb)
        self.recogniser = MessageRecogniser(ctx.lexicon) if ctx.lexicon is not None else None

    def _titles(self) -> set[str]:
        lex = self.ctx.lexicon
        if lex is None:
            return set()
        return {normalise(t) for k in TITLE_KEYS if (t := lex.get(k))}

    def _chat_death(self, px: np.ndarray, scale: int, *, newest_only: bool = False) -> RecognisedMessage | None:
        """The newest recognised death message in chat (``newest_only``: only if it is the newest exact line)."""
        if self.recogniser is None:
            return None
        for line in reversed(self.chat_reader.read_chat(px, scale)):
            if line.text is None or not line.exact:
                continue
            rec = self.recogniser.recognise(line.text)
            if rec is not None and rec.is_death:
                return rec
            if newest_only:
                return None
        return None

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[DeathInfo]:
        titles = self._titles()
        if not titles or self.recogniser is None:
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="death screen needs the language table (client jar)")
        px = self.ctx.game_pixels(frame)
        if self.ctx.is_uniform(px):
            return self.unknown(stamp, "blank frame: cannot tell whether the death screen is shown")
        scale = self.ctx.scale_for(frame)
        screen = self.screen_reader.read(px, scale)
        if screen.title is None or screen.title.text is None or normalise(screen.title.text) not in titles:
            tint, frac = death_tint(px, scale, self.ctx.layout.death)
            if tint == TINT_PRESENT:
                return self.unknown(stamp, f"death-screen tint ({frac:.0%} of samples) without a readable title")
            if tint == TINT_AMBIGUOUS:
                return self.unknown(stamp, f"death-screen tint test ambiguous ({frac:.0%} of samples in bounds)")
            if self._chat_death(px, scale, newest_only=True) is not None:
                return self.unknown(stamp, "a death message is the newest chat line but no death screen is visible")
            return self.ok(DeathInfo(dead=False), stamp, 0.95)
        rec: RecognisedMessage | None = None
        if screen.message is not None and screen.message.text:
            rec = self.recogniser.recognise(screen.message.text)
            if rec is not None and not rec.is_death:
                rec = None
        if rec is None:
            rec = self._chat_death(px, scale)
        if rec is None:
            text = screen.message.text if screen.message is not None and screen.message.text else None
            msg = GameText(text=text, source="death_screen") if text else None
            return self.ok(DeathInfo(dead=True, message=msg, cause=DeathCause.UNKNOWN if msg else None), stamp, 0.9, "death message not recognised")
        return self.ok(DeathInfo(dead=True, message=GameText(text=rec.text, source=f"{LANG_SOURCE_PREFIX}{rec.key}"), cause=rec.death_cause), stamp, 1.0)
