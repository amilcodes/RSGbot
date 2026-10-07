"""One item slot -> :class:`~rsg.core.items.SlotReading` (shared by the hotbar, offhand and GUI grids).

A slot shows, in drawing order: its background (hotbar texture, container slot, recipe
button frame), the item icon, the stack count, the durability bar and, when hovered in
a container screen, a translucent white highlight over the 16 x 16 area. The reader:

1. verifies the stack count (:class:`~rsg.perception.hud.counts.CountReader`);
2. detects the durability bar (black 13 x 2 strip at ``(x+2, y+13)`` with a coloured
   top row whose width and hue give the remaining durability);
3. matches the icon with the count and bar pixels masked out, with and without the
   hover highlight;
4. accepts "count 1" only when the icon also explains the count area (no hidden digits).

States: EMPTY only when the background is positively seen; UNKNOWN whenever the slot
is occluded, mid-animation, unrecognised or ambiguous. Unknown is never empty.
"""

from __future__ import annotations

import colorsys
import hashlib
from collections import OrderedDict
from dataclasses import dataclass, replace

import numpy as np

from rsg.core.items import SlotReading

from .counts import RIGHT_EDGE, TOP, CountRead, CountReader
from .icons import ICON, IconMatch, IconMatcher, damageable
from .sprites import Interval, sample_area, sample_centres, sample_native

HIGHLIGHT_ALPHA = 0x80 / 255.0  # HandledScreen hover highlight 0x80FFFFFF


@dataclass(frozen=True)
class Durability:
    remaining: float  # 0..1 from the bar hue (hue / 120 degrees)
    width: int  # coloured pixels (of 13)
    mask: np.ndarray  # bool (16, 16) pixels of the bar


@dataclass(frozen=True)
class SlotAnalysis:
    """Full result for one slot: the reading plus what produced it."""

    reading: SlotReading
    match: IconMatch
    count: CountRead
    durability: Durability | None
    highlighted: bool
    detail: str = ""

    @property
    def count_value(self) -> int | None:
        """The verified stack count drawn in the slot (2..64), whether or not the icon was recognised.

        None when no count is drawn (a single item, an empty slot) or the digits are unreadable.
        An UNKNOWN reading with a count still says "a stack of N of something" (the HUD source
        reports it in its detail; consumers that only need a count, e.g. "enough blocks to
        pillar", can use it).
        """
        return self.count.count

    @property
    def unknown_with_count(self) -> bool:
        return self.reading.state.value == "unknown" and self.count.count is not None


def detect_durability(centres: np.ndarray, *, black_max: float = 40.0, min_saturation: float = 0.6) -> Durability | None:
    """The durability bar if present: row 14 black over columns 2..14, row 13 coloured prefix then black."""
    if np.isnan(centres[13:15, 2:15]).any():
        return None
    bottom = centres[14, 2:15]
    if not (bottom.max(axis=-1) <= black_max).all():
        return None
    top = centres[13, 2:15]
    dark = top.max(axis=-1) <= black_max
    width = 0
    while width < 13 and not dark[width]:
        width += 1
    if not dark[width:].all():
        return None
    mask = np.zeros((ICON, ICON), bool)
    mask[13:15, 2:15] = True
    if width == 0:
        return None  # indistinguishable from a dark icon edge; a 0-width bar is a tool about to break
    rgb = np.median(top[:width], axis=0) / 255.0
    h, s, v = colorsys.rgb_to_hsv(float(rgb[0]), float(rgb[1]), float(rgb[2]))
    if s < min_saturation or v < 0.5:
        return None
    if h > 0.5:  # hue wraps below red; the bar never goes past green
        return None
    remaining = max(0.0, min(1.0, h * 3.0))
    if abs(width - round(13 * remaining)) > 2:
        return None
    return Durability(remaining, width, mask)


def detect_spent_bar(centres: np.ndarray, *, black_max: float = 40.0) -> Durability | None:
    """A durability bar with no coloured pixel left: the 13 x 2 black strip alone.

    ``renderGuiItemOverlay`` draws the black strip for every damaged item and a coloured top row
    ``round(13 * remaining)`` wide, so below 1/26 of the durability only black is left (live F2,
    2026-10-07: the wooden pickaxe two uses from breaking read UNKNOWN until the end of the run).
    On its own a black strip is indistinguishable from a dark icon edge, so the reader only tries
    it as a mask after the plain match failed, and keeps it only for a damageable item.
    """
    if np.isnan(centres[13:15, 2:15]).any():
        return None
    if not (centres[13:15, 2:15].max(axis=-1) <= black_max).all():
        return None
    mask = np.zeros((ICON, ICON), bool)
    mask[13:15, 2:15] = True
    return Durability(0.0, 0, mask)


class SlotReader:
    """Reads a 16 x 16 item slot at GUI ``(x, y)``."""

    def __init__(self, icons: IconMatcher, counts: CountReader, *, highlight_alpha: float = HIGHLIGHT_ALPHA, cache_size: int = 1024) -> None:
        self.icons = icons
        self.counts = counts
        self.highlight_alpha = highlight_alpha
        self.cache_size = cache_size
        self._cache: OrderedDict[bytes, SlotAnalysis] = OrderedDict()

    def _key(self, pixels: np.ndarray, x: int, y: int, scale: int, background: Interval, hover: bool | None) -> bytes | None:
        """Fingerprint of everything the result depends on: the slot's pixels (with the count
        overhang), the scale, the background model, the hover hypothesis and the icon library's
        version (a capture or a new template invalidates earlier results)."""
        H, W = pixels.shape[:2]
        x0, y0, x1, y1 = (x - 4) * scale, y * scale, (x + 20) * scale, (y + 19) * scale
        if x0 < 0 or y0 < 0 or x1 > W or y1 > H:
            return None
        h = hashlib.blake2b(digest_size=16)
        h.update(np.ascontiguousarray(pixels[y0:y1, x0:x1]).tobytes())
        h.update(background.lo.tobytes())
        h.update(background.hi.tobytes())
        h.update(bytes([scale, 2 if hover is None else int(hover)]))
        h.update(int(self.icons.library.version).to_bytes(8, "little", signed=False))
        return h.digest()

    def read(
        self,
        pixels: np.ndarray,
        x: int,
        y: int,
        scale: int,
        background: Interval,
        *,
        hover: bool | None = False,
    ) -> SlotAnalysis:
        """``hover`` True / False when known; None tries both and keeps the decisive explanation.

        Results are cached by slot appearance: GUI frames repeat, so steady screens cost a hash.
        """
        key = self._key(pixels, x, y, scale, background, hover) if self.cache_size else None
        if key is not None and key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        result = self._read(pixels, x, y, scale, background, hover)
        if key is not None:
            self._cache[key] = result
            if len(self._cache) > self.cache_size:
                self._cache.popitem(last=False)
        return result

    def _read(self, pixels: np.ndarray, x: int, y: int, scale: int, background: Interval, hover: bool | None) -> SlotAnalysis:
        centres = sample_centres(pixels, x, y, ICON, ICON, scale)
        if np.isnan(centres).any():
            m = IconMatch("unknown", detail="slot outside the frame")
            return SlotAnalysis(SlotReading.unknown(), m, CountRead.blank(), None, False, m.detail)
        options = [False, True] if hover is None else [bool(hover)]
        area: np.ndarray | None = None
        native: np.ndarray | None = None
        # fast path: a plain background (most container slots are empty)
        for hl in options:
            bg = background.fill((255, 255, 255), self.highlight_alpha) if hl else background
            c = bg.constrained()
            if c.all() and bool(bg.agree(centres, self.icons.tol_background).all()):
                m = self.icons.empty_match(bg, centres, 1.0)
                empty = SlotAnalysis(SlotReading.empty(confidence=m.confidence), m, CountRead.blank(), None, hl, m.detail)
                if m.background_width <= self.icons.wide_background or m.confidence_cap < 1.0:
                    return empty  # opaque slot, or already capped below the slot floor (a dark scene)
                # A translucent slot (the hotbar) passes for empty under ANY icon darker than the slot
                # tint plus the brightest scene: a single coal, obsidian or nether brick read EMPTY at
                # confidence 0.86 over a bright scene (icon bench, 2026-10-07). When some pixels sit at
                # the dark end of the interval (a dark icon, or a shadow in the world), the full match
                # decides: an icon that fits its own pixels tightly is read; otherwise the slot stays
                # EMPTY, capped below the slot floor when an icon fits as well as the empty slot does.
                with np.errstate(invalid="ignore"):
                    dark = ((centres - bg.lo).max(axis=-1) <= self.icons.empty_dark_margin) & c
                if int(dark.sum()) < self.icons.min_opaque:
                    return empty
                area = sample_area(pixels, x, y, ICON, ICON, scale) if scale > 1 else centres
                native = sample_native(pixels, x, y, ICON, ICON, scale)
                full = self._read_one(pixels, x, y, scale, centres, area, bg, hl, native)
                if full.reading.state.value == "stack":
                    return full
                if full.match.state == "unknown" and full.match.score >= full.match.empty_score - self.icons.margin and empty.reading.confidence > self.icons.empty_dark_confidence:
                    capped = replace(m, confidence_cap=self.icons.empty_dark_confidence, detail=f"an icon fits as well as an empty slot ({full.match.detail})")
                    return SlotAnalysis(SlotReading.empty(confidence=capped.confidence), capped, CountRead.blank(), None, hl, capped.detail)
                return empty
        if area is None:
            area = sample_area(pixels, x, y, ICON, ICON, scale) if scale > 1 else centres
            native = sample_native(pixels, x, y, ICON, ICON, scale)
        best: SlotAnalysis | None = None
        for hl in options:
            a = self._read_one(pixels, x, y, scale, centres, area, background, hl, native)
            if a.reading.state.value != "unknown":
                return a  # decisive under this hypothesis (a highlight shifts every colour, so at most one fits)
            if best is None:
                best = a
        assert best is not None
        return best

    def _leading_cell_explained(self, centres: np.ndarray, area: np.ndarray, background: Interval, m: IconMatch, text: str, highlight: float, native: np.ndarray | None = None) -> bool:
        """A one-digit count: the cell a tens digit would occupy must show the icon (or background) cleanly.

        A damaged or erased tens digit leaves pixels there that the icon does not explain; the
        icon match itself tolerates a few mismatches, so this cell is held to a stricter standard.
        """
        t = self.icons.library.get(m.item, m.variant) if m.item is not None else None
        if t is None:
            return False
        ok, constrained = self.icons.template_agreement(centres, area, background, t, highlight=highlight, native=native)
        width = self.counts.font.text_width(text)
        lead = self.counts.font.text_width("0")
        x1 = RIGHT_EDGE - width
        cell = np.zeros((ICON, ICON), bool)
        cell[TOP:ICON, max(0, x1 - lead) : max(0, x1)] = True
        cell &= constrained
        bad = int((cell & ~ok).sum())
        return bad <= self.LEADING_CELL_MISMATCHES

    LEADING_CELL_MISMATCHES = 1

    def _icon_explains(self, centres: np.ndarray, area: np.ndarray, background: Interval, m: IconMatch, pixels: np.ndarray | None, highlight: float, native: np.ndarray | None) -> bool:
        """Does the recognised icon itself predict every one of ``pixels`` (its own opaque pixels, read
        tightly)? Then count-like ink there is the icon (a feather's white vanes next to grey ones), not
        a damaged digit; anything else stays a suspected count."""
        if pixels is None or not pixels.any() or m.item is None:
            return False
        t = self.icons.library.get(m.item, m.variant)
        if t is None:
            return False
        ok, constrained = self.icons.template_agreement(centres, area, background, t, highlight=highlight, native=native)
        own = t.rgba[..., 3] >= 0.98 * 255.0
        partners = np.zeros_like(pixels)
        partners[1:, 1:] = pixels[:-1, :-1]  # where a digit's drop shadow would be
        partners &= ~pixels
        return bool((ok & constrained & own)[pixels].all() and (ok & constrained)[partners].all())

    def _confirm_candidate(self, centres: np.ndarray, area: np.ndarray, background: Interval, count: CountRead, highlight: float, native: np.ndarray | None) -> CountRead:
        """A count whose left neighbourhood shows white ink: accepted only when the recognised icon
        itself predicts every one of those pixels (light icon pixels, e.g. arrow fletching or string,
        over the dark hotbar), otherwise it stays suspicious (a damaged leading digit)."""
        assert count.candidate_mask is not None and count.residue is not None
        m = self.icons.match(centres, area, background, exclude=count.candidate_mask, highlight=highlight, native=native)
        t = self.icons.library.get(m.item, m.variant) if m.state == "item" and m.item is not None else None
        if t is None:
            return count
        ok, constrained = self.icons.template_agreement(centres, area, background, t, highlight=highlight, native=native)
        own = t.rgba[..., 3] >= 0.98 * 255.0
        res = count.residue
        if res.any() and bool((ok & constrained & own)[res].all()):
            return count.confirmed()
        return count

    def _read_one(self, pixels: np.ndarray, x: int, y: int, scale: int, centres: np.ndarray, area: np.ndarray, background: Interval, hl: bool, native: np.ndarray | None = None) -> SlotAnalysis:
        alpha = self.highlight_alpha if hl else 0.0
        count = self.counts.read(pixels, x, y, scale, highlight=alpha)
        if count.count is None and count.candidate is not None:
            count = self._confirm_candidate(centres, area, background, count, alpha, native)
        # the hover highlight is drawn over the overlay too: look for the bar under it
        plain = (centres - 255.0 * alpha) / (1.0 - alpha) if alpha > 0 else centres
        dur = detect_durability(plain) if count.count is None else None
        dmask = dur.mask if dur is not None else np.zeros((ICON, ICON), bool)
        m = self.icons.match(centres, area, background, exclude=count.mask | dmask, highlight=alpha, native=native)
        if m.state != "item" and dur is None and count.count is None:
            spent = detect_spent_bar(plain)
            if spent is not None:
                m2 = self.icons.match(centres, area, background, exclude=count.mask | spent.mask, highlight=alpha, native=native)
                if m2.state == "item" and m2.item is not None and damageable(m2.item):
                    m, dur, dmask = m2, spent, spent.mask
        if m.state == "item" and m.item is not None:
            if count.count is not None:
                n = count.count
                if count.text is not None and len(count.text) == 1 and not self._leading_cell_explained(centres, area, background, m, count.text, alpha, native):
                    return SlotAnalysis(SlotReading.unknown(), m, count, dur, hl, "a leading count digit may be hidden: its cell is not explained by the icon")
            else:
                if count.suspicious and not (count.candidate is None and self._icon_explains(centres, area, background, m, count.residue, alpha, native)):
                    return SlotAnalysis(SlotReading.unknown(), m, count, dur, hl, "count-like ink not readable")
                # no digits were found, so the icon match above already covered the count area
                whole = m if not count.mask.any() else self.icons.match(centres, area, background, exclude=dmask, highlight=alpha, native=native)
                if whole.state != "item" or whole.item != m.item or whole.variant != m.variant:
                    return SlotAnalysis(SlotReading.unknown(), m, count, dur, hl, "count area not explained by the icon")
                n = 1
            reading = SlotReading.of(m.item, n, variant=m.variant, confidence=m.confidence)
            return SlotAnalysis(reading, m, count, dur, hl, m.detail)
        if m.state == "empty":
            if count.count is not None or count.suspicious or dur is not None:
                return SlotAnalysis(SlotReading.unknown(), m, count, dur, hl, "overlay on an apparently empty slot")
            return SlotAnalysis(SlotReading.empty(confidence=m.confidence), m, count, dur, hl, m.detail)
        detail = m.detail if count.count is None else f"{m.detail}; count {count.count} read (icon not recognised)"
        return SlotAnalysis(SlotReading.unknown(), m, count, dur, hl, detail)
