"""Subtitle box -> ``tuple[Subtitle, ...]`` (channel SUBTITLES).

1.16.1 draws subtitles bottom right, one entry per line (oldest at the bottom), on a
black 80 % box whose width fits the longest entry plus room for an arrow on each side.
An entry shows ``<`` at the box's left edge when the sound is to the left, ``>`` at the
right edge when it is to the right, and no arrow when it is roughly ahead. The text is
grey, fading linearly from the new-entry level to the expiry level over the entry's
lifetime, so the grey level gives the entry's age.

``Subtitle.key`` (core contract: the normalised sound event, e.g.
``entity.creeper.primed``, as rsg.arbiter and the state body M08 use it) is derived
from the language table and, when available, the jar's ``sounds.json``:

1. the rendered text is reverse-mapped to its ``subtitles.<stem>`` language key; text
   shared by several subtitle keys gives ``key=None``;
2. with a sound-event index (:class:`SoundEventIndex`, built from ``sounds.json`` by the
   factory), the stem is mapped to the sound event(s) that use it: exactly one event
   gives that event; several events (``subtitles.block.generic.break`` is used by many
   break sounds) give ``key=None``, because the pixels cannot tell which one played;
3. without the index the key is the subtitle-key stem (``subtitles.`` stripped), which
   equals the sound event for every subtitle whose key is not shared.

:meth:`SubtitleSource.candidates` lists every possible event for a text. The alarm table
(``rsg/core/data/alarms.yaml``) writes keys with the ``subtitles.`` prefix; use
:func:`normalise_subtitle_key` before comparing (see the core change request in
docs/modules/perception_overlay.md).

Reading statuses: no box line -> OK ``()`` (no subtitles shown) unless the frame is
blank (UNKNOWN); box lines present but none decodable -> UNKNOWN; some decodable ->
the decodable entries at LOW_CONFIDENCE with a detail (a missing entry could be any
sound, so absence of a key is not proven); subtitles disabled in the client profile ->
UNAVAILABLE.

``SubtitleDirection.NONE`` means "no arrow": the sound is ahead (or straight behind).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

import numpy as np

from rsg.core.observation import Frame, ObsChannel, Reading, Subtitle, SubtitleDirection
from rsg.core.stamp import Stamp

from ..calibration.layout import SubtitleLayout
from ..text.ink import InkMode, InkSpec, reduce_channels, sample_grid, scaled_size
from ..text.lexicon import SUBTITLE_PREFIX
from ..text.reader import LineRead, TextReader
from .base import OverlayContext, OverlaySource


@dataclass(frozen=True, slots=True)
class SubtitleLine:
    """One decoded subtitle entry before key lookup."""

    text: str
    direction: SubtitleDirection
    age_s: float | None
    confidence: float
    exact: bool
    box: tuple[int, int]  # scaled columns [left, right) of the box


class SubtitleReader:
    """Finds the subtitle box and decodes its entries."""

    def __init__(self, reader: TextReader, layout: SubtitleLayout) -> None:
        self.reader = reader
        self.layout = layout

    def _box_span(self, pixels: np.ndarray, top: int, scale: int, sw: int) -> tuple[int, int] | None:
        """Scaled columns ``[left, right)`` of the box, from its text-free top row."""
        lay = self.layout
        y0 = (top - 1) * scale
        if y0 < 0:
            return None
        row = reduce_channels(pixels[y0 : y0 + scale, : sw * scale], InkMode.MAX)
        if row.shape[1] < sw * scale:  # partially visible last column: pad it as "not box"
            row = np.pad(row, ((0, 0), (0, sw * scale - row.shape[1])), constant_values=255)
        dark = (row <= lay.dark_max).reshape(row.shape[0], sw, scale).all(axis=(0, 2))
        right = sw - 1  # last box column is sw - 2 (exclusive end sw - 1)
        c = right - 1
        if c < 0 or not dark[c]:
            return None
        while c - 1 >= 0 and dark[c - 1]:
            c -= 1
        if right - c < lay.min_box_width:
            return None
        return c, right

    def _decode(self, pixels: np.ndarray, top: int, span: tuple[int, int], scale: int) -> LineRead | None:
        lay = self.layout
        left, right = span
        spec = InkSpec(mode=InkMode.MAX, threshold=None, otsu_floor=lay.ink_floor, otsu_ceiling=lay.ink_ceiling)
        sample = sample_grid(pixels, left * scale, top * scale, right - left, scale, spec)
        if not sample.codes.any():
            return None
        return self.reader.decode_span(sample, 0, sample.n_cols, mode=InkMode.MAX, free_gaps=True, approximate=False)

    def read(self, pixels: np.ndarray, scale: int) -> list[SubtitleLine]:
        lay = self.layout
        h, w = pixels.shape[:2]
        sw, sh = scaled_size(w, h, scale)
        out: list[SubtitleLine] = []
        tops: list[int] = []
        span: tuple[int, int] | None = None
        for i in range(lay.max_lines):
            cy = sh - lay.bottom - i * lay.line_pitch
            top = cy - lay.half_height
            if top - 1 < 0:
                break
            here = self._box_span(pixels, top, scale, sw)
            below = self._box_span(pixels, top + 2 * lay.half_height + 1, scale, sw)  # the text-free row under it
            if here is None or below is None:
                break
            # every entry shares one box width, so its left edge is found before any entry is decoded: the dark run of
            # an entry's text-free rows (above and below its text) reaches at least that edge, further when the scene
            # beside it is dark too (live 2026-10-30 END-13: a dark scene beside the bottom entry widened the box, a
            # bright speck there read "' Dragon flaps >", and the wingbeat went unheard). An entry higher up narrows
            # the edge only when it reads whole inside the narrower box: a dark patch of the scene above the box
            # passes for an entry and would cut the real ones short ("yer hurts").
            own = (max(here[0], below[0]), here[1])
            if span is None:
                span = own
            elif own[0] > span[0]:
                got = self._decode(pixels, top, own, scale)
                if got is not None and got.text is not None and got.exact:
                    span = (own[0], span[1])
            tops.append(top)
        if span is None:
            return out
        for top in tops:
            line = self._decode(pixels, top, span, scale)
            if line is None:
                continue  # an empty box row (should not happen); keep scanning upwards
            if line.text is None:
                out.append(SubtitleLine("", SubtitleDirection.NONE, None, 0.0, False, span))  # a box line we could not read
                continue
            text, direction = _split_arrows(line.text)
            if not text:
                continue
            age = None
            if line.level is not None and lay.fade_from != lay.fade_to:
                frac = (lay.fade_from - line.level) / (lay.fade_from - lay.fade_to)
                age = max(0.0, min(lay.display_s, frac * lay.display_s))
            out.append(SubtitleLine(text, direction, age, line.confidence, line.exact, span))
        return out


def _split_arrows(text: str) -> tuple[str, SubtitleDirection]:
    t = text.strip()
    if t.startswith("< ") or t == "<":
        return t[1:].strip(), SubtitleDirection.LEFT
    if t.endswith(" >") or t == ">":
        return t[:-1].strip(), SubtitleDirection.RIGHT
    return t, SubtitleDirection.NONE


def normalise_subtitle_key(key: str) -> str:
    """``subtitles.entity.creeper.primed`` -> ``entity.creeper.primed`` (idempotent)."""
    return key[len(SUBTITLE_PREFIX) :] if key.startswith(SUBTITLE_PREFIX) else key


@dataclass(frozen=True)
class SoundEventIndex:
    """Subtitle-key stem -> sound events that show it, from the jar's ``sounds.json``.

    Event names have their namespace stripped (``minecraft:entity.creeper.primed`` ->
    ``entity.creeper.primed``), matching the state body's ``Subtitle.key``.
    """

    events: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    @classmethod
    def from_sounds_json(cls, sounds: Mapping[str, object]) -> "SoundEventIndex":
        out: dict[str, list[str]] = {}
        for event, spec in sounds.items():
            if not isinstance(spec, dict):
                continue
            sub = spec.get("subtitle")
            if not isinstance(sub, str):
                continue
            ev = event.split(":", 1)[1] if ":" in event else event
            out.setdefault(normalise_subtitle_key(sub), []).append(ev)
        return cls({k: tuple(sorted(v)) for k, v in out.items()})

    def for_stem(self, stem: str) -> tuple[str, ...]:
        return tuple(self.events.get(stem, ()))

    def __len__(self) -> int:
        return len(self.events)


class SubtitleSource(OverlaySource):
    """ObservationSource for the SUBTITLES channel (see the module docstring for keys and statuses)."""

    channel = ObsChannel.SUBTITLES
    source_id = "perception.overlay.subtitles"

    def __init__(self, ctx: OverlayContext, sound_events: SoundEventIndex | None = None) -> None:
        super().__init__(ctx)
        self.sub_reader = SubtitleReader(ctx.reader, ctx.layout.subtitles)
        self.sound_events = sound_events

    def candidates(self, text: str) -> tuple[str, ...]:
        """Every sound event (or, without a sound-event index, subtitle-key stem) whose subtitle renders as ``text``."""
        if self.ctx.lexicon is None:
            return ()
        stems = self.ctx.lexicon.subtitle_keys(text)
        if not self.sound_events:
            return stems
        out: list[str] = []
        for st in stems:
            evs = self.sound_events.for_stem(st)
            out.extend(evs if evs else (st,))
        return tuple(dict.fromkeys(out))

    def key_for(self, text: str) -> str | None:
        """The unique sound event for ``text``; None when unknown or ambiguous."""
        cands = self.candidates(text)
        return cands[0] if len(cands) == 1 else None

    def stem_for(self, text: str) -> str | None:
        """The unique subtitle-key stem for ``text`` (``entity.generic.explode`` for "Explosion"), even when several
        sound events share it; None when unknown or when the text renders several subtitle keys."""
        if self.ctx.lexicon is None:
            return None
        stems = self.ctx.lexicon.subtitle_keys(text)
        return stems[0] if len(stems) == 1 else None

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[tuple[Subtitle, ...]]:
        prof = self.ctx.profile
        if prof is not None and not prof.subtitles:
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="subtitles disabled in the client profile")
        px = self.ctx.game_pixels(frame)
        scale = self.ctx.scale_for(frame)
        lines = self.sub_reader.read(px, scale)
        if any(not ln.exact or not ln.text for ln in lines) and self.ctx.is_dimmed(frame):
            # a menu's dim makes the whole image as dark as the subtitle box: read through it
            und = self.ctx.undimmed_pixels(frame)
            if und is not None:
                alt = self.sub_reader.read(und, scale)
                if sum(1 for ln in alt if not ln.exact or not ln.text) < sum(1 for ln in lines if not ln.exact or not ln.text):
                    lines = alt
        if not lines:
            if self.ctx.is_uniform(px):
                return self.unknown(stamp, "blank frame: cannot tell whether subtitles are shown")
            return self.ok((), stamp, 1.0)
        subs = []
        conf = 1.0
        for ln in lines:
            if not ln.exact or not ln.text:
                continue  # damaged entry: do not report text we are unsure of
            subs.append(Subtitle(text=ln.text, key=self.key_for(ln.text), direction=ln.direction, age_s=ln.age_s, stem=self.stem_for(ln.text)))
            conf = min(conf, ln.confidence)
        bad = len(lines) - len(subs)
        if not subs:
            return self.unknown(stamp, f"{bad} subtitle line(s) unreadable")
        if bad:
            # the readable entries are real; an unreadable one could be any sound, so cap
            # the reading below the OK floor: absence of a key is not proven
            floor = self.ctx.calibration.policy.low_confidence_below
            return self.ok(tuple(subs), stamp, min(conf, 0.5 * floor), f"{bad} subtitle line(s) unreadable")
        return self.ok(tuple(subs), stamp, conf)
