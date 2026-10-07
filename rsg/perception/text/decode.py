"""Decode a row of font-resolution column codes into text.

Two decoders share one segmentation model (a line is glyphs and spaces laid end to end,
each glyph occupying exactly its advance):

* :meth:`LineDecoder.exact` enumerates segmentations in which every column matches
  bit-for-bit. Real captures of integer-scaled bitmap text are pixel exact, so this is
  the fast path (tens of microseconds per line). More than one exact segmentation means
  the line is genuinely ambiguous for this glyph set; the caller sees every alternative.
* :meth:`LineDecoder.approximate` is a Hamming-cost dynamic programme over the same
  model (vectorised glyph costs, a Python loop over positions grouped by advance). It is
  the fallback for damaged lines (partial occlusion, overlapping HUD elements) and
  reports its cost, so callers can refuse to turn a damaged line into a number.

``free_gaps`` replaces the fixed space advance by "any run of blank columns", for
layouts that pad text to arbitrary widths (subtitle arrows, centred segments). Spaces
in the output are then collapsed to one.
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import numpy as np

from .font import BitmapFont, Glyph

_POPCOUNT = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)


def popcount(codes: np.ndarray) -> np.ndarray:
    """Number of ink bits per column code."""
    return _POPCOUNT[np.asarray(codes, dtype=np.uint8)]


@dataclass(frozen=True, slots=True)
class Decoded:
    """Result of decoding one line.

    text
        Best reading, or ``None`` when nothing could be decoded.
    confidence
        1.0 for a unique exact match, 0.5 for an ambiguous exact match, at most 0.9 (falling
        steeply with mismatched pixels) for an approximate reading.
    exact
        True when every column matched the font bit-for-bit.
    cost
        Mismatched font pixels of the best approximate reading (0 when exact).
    alternatives
        Other exact readings of the same pixels (ambiguous glyph sequences).
    start, end
        Font-column span of the decoded text (start of first glyph, end of last advance).
    ink_bits
        Ink font pixels in the decoded span (the denominator of ``confidence``).
    """

    text: str | None
    confidence: float
    exact: bool
    cost: int = 0
    alternatives: tuple[str, ...] = ()
    start: int = 0
    end: int = 0
    ink_bits: int = 0
    glyph_costs: tuple[int, ...] = field(default=())

    @property
    def ambiguous(self) -> bool:
        return len(self.alternatives) > 0

    @staticmethod
    def empty() -> "Decoded":
        return Decoded(text=None, confidence=0.0, exact=False)


class LineDecoder:
    """Decoder over a fixed glyph set (the whole font or a restricted charset)."""

    def __init__(self, font: BitmapFont, charset: Iterable[str] | None = None, *, max_alternatives: int = 4, bold: bool = False) -> None:
        self.font = font
        self.bold = bold
        charset = None if charset is None else list(charset)
        self.glyphs: list[Glyph] = font.glyphs(charset)
        if bold:
            # regular and bold glyphs mixed on one line (chat prefixes like "[Debug]:" are bold)
            self.glyphs = self.glyphs + font.bold_glyphs(charset)
        if not self.glyphs:
            raise ValueError("decoder needs at least one glyph")
        self.allow_space = charset is None or " " in set(charset)
        self.space_advance = font.space_advance
        self.max_alternatives = max(1, max_alternatives)
        self.max_advance = max(g.advance for g in self.glyphs)
        self.max_leading_blank = max(g.leading_blank for g in self.glyphs)
        # exact path: glyphs indexed by their first column code
        self._by_first: dict[int, list[Glyph]] = {}
        for g in self.glyphs:
            self._by_first.setdefault(g.columns[0], []).append(g)
        # approximate path: glyph column matrix padded to max_advance, with validity mask
        n, a = len(self.glyphs), self.max_advance
        self._gcols = np.zeros((n, a), dtype=np.uint8)
        self._gmask = np.zeros((n, a), dtype=bool)
        for i, g in enumerate(self.glyphs):
            self._gcols[i, : g.advance] = np.frombuffer(g.columns, dtype=np.uint8)
            self._gmask[i, : g.advance] = True
        self._adv = np.array([g.advance for g in self.glyphs], dtype=np.int64)
        self._adv_groups = {int(v): np.flatnonzero(self._adv == v) for v in np.unique(self._adv)}
        self._chars = np.array([g.char for g in self.glyphs])

    # -- helpers -------------------------------------------------------------------------------------------
    def default_starts(self, codes: np.ndarray) -> list[int]:
        """Candidate first-glyph positions: the first ink column minus possible leading blanks."""
        ink = np.flatnonzero(codes)
        if ink.size == 0:
            return []
        first = int(ink[0])
        return list(range(max(0, first - self.max_leading_blank), first + 1))

    # -- exact ---------------------------------------------------------------------------------------------
    def exact(
        self,
        codes: np.ndarray,
        starts: Sequence[int] | None = None,
        *,
        free_gaps: bool = False,
        prefixes: list[tuple[str, int, int]] | None = None,
    ) -> list[tuple[str, int, int]]:
        """Every exact segmentation as ``(text, start, end)``, at most ``max_alternatives``.

        When ``prefixes`` is a list, every exactly decoded *prefix* that ends on a glyph
        (``(text, start, end)``) is appended to it as well, for callers that must cut a
        line short of trailing scenery (see :class:`rsg.perception.overlay.f3.F3Reader`).
        """
        codes = np.asarray(codes, dtype=np.uint8)
        ink = np.flatnonzero(codes)
        if ink.size == 0:
            return []
        last_ink = int(ink[-1])
        starts = self.default_starts(codes) if starts is None else [s for s in starts if 0 <= s <= int(ink[0])]
        if not starts:
            return []
        n = int(codes.shape[0])
        line = codes.tobytes() + bytes(self.max_advance + self.space_advance)
        next_ink = _next_ink_table(codes)
        space = bytes(self.space_advance)
        cap = self.max_alternatives
        reach: dict[int, list[tuple[str, int]]] = {}
        for s in starts:
            reach.setdefault(s, []).append(("", s))
        done: list[tuple[str, int, int]] = []
        heap = sorted(reach)
        heapq.heapify(heap)
        seen: set[int] = set()
        while heap:
            i = heapq.heappop(heap)
            if i in seen:
                continue
            seen.add(i)
            hyps = reach.pop(i, None)
            if not hyps:
                continue
            if prefixes is not None:
                prefixes.extend((t, s0, i) for t, s0 in hyps if t and not t.endswith(" "))
            if i > last_ink:
                for text, s0 in hyps:
                    if len(done) < cap:
                        done.append((text.rstrip(" ") if free_gaps else text, s0, i))
                continue
            b = line[i]
            for g in self._by_first.get(b, ()):
                if line.startswith(g.columns, i):
                    _push(reach, heap, i + g.advance, hyps, g.char, cap)
            if b == 0:
                if free_gaps:
                    j = int(next_ink[i])
                    if j > i:
                        _push(reach, heap, j, hyps, " ", cap)
                elif self.allow_space and line.startswith(space, i):
                    _push(reach, heap, i + self.space_advance, hyps, " ", cap)
        if free_gaps:
            done = [(" ".join(t.split()), s, e) for t, s, e in done]
        uniq: dict[str, tuple[str, int, int]] = {}
        for t in done:
            uniq.setdefault(t[0], t)
        return list(uniq.values())

    # -- approximate --------------------------------------------------------------------------------------
    def approximate(self, codes: np.ndarray, starts: Sequence[int] | None = None, *, free_gaps: bool = False) -> tuple[str, int, int, int, tuple[int, ...]] | None:
        """Minimum-cost segmentation: ``(text, cost, start, end, per_glyph_costs)`` or None."""
        codes = np.asarray(codes, dtype=np.uint8)
        ink_idx = np.flatnonzero(codes)
        if ink_idx.size == 0:
            return None
        n = int(codes.shape[0])
        a = self.max_advance
        sp = self.space_advance
        padded = np.concatenate([codes, np.zeros(a + sp, dtype=np.uint8)])
        win = np.lib.stride_tricks.sliding_window_view(padded, a)[:n]  # (n, a)
        cost = (_POPCOUNT[win[None, :, :] ^ self._gcols[:, None, :]] * self._gmask[:, None, :]).sum(axis=2, dtype=np.int32)  # (G, n)
        best_by_adv: list[tuple[int, np.ndarray, np.ndarray]] = []
        for adv, idx in self._adv_groups.items():
            sub = cost[idx]
            arg = sub.argmin(axis=0)
            best_by_adv.append((adv, sub[arg, np.arange(n)], idx[arg]))
        pop = _POPCOUNT[padded].astype(np.int32)
        csum = np.concatenate([[0], np.cumsum(pop)])
        total = n + a + sp + 1
        inf = np.iinfo(np.int32).max // 4
        best = np.full(total, inf, dtype=np.int64)
        back_pos = np.full(total, -1, dtype=np.int64)
        back_sym = np.full(total, -1, dtype=np.int64)  # glyph index, -2 = space / gap
        back_cost = np.zeros(total, dtype=np.int64)
        starts = self.default_starts(codes) if starts is None else [s for s in starts if 0 <= s < n]
        if not starts:
            return None
        for s in starts:
            best[s] = int(csum[s])  # ink skipped before the start is unexplained
        next_ink = _next_ink_table(codes)
        last_ink = int(ink_idx[-1])
        for i in range(n):
            bi = best[i]
            if bi >= inf:
                continue
            for adv, mins, args in best_by_adv:
                j = i + adv
                c = bi + int(mins[i])
                if c < best[j]:
                    best[j] = c
                    back_pos[j] = i
                    back_sym[j] = int(args[i])
                    back_cost[j] = int(mins[i])
            if free_gaps:
                if codes[i] == 0:
                    j = int(next_ink[i])
                    if bi < best[j]:
                        best[j] = bi
                        back_pos[j] = i
                        back_sym[j] = -2
                        back_cost[j] = 0
            elif self.allow_space:
                j = i + sp
                c = bi + int(csum[j] - csum[i])
                if c < best[j]:
                    best[j] = c
                    back_pos[j] = i
                    back_sym[j] = -2
                    back_cost[j] = int(csum[j] - csum[i])
        # finish: any end position after the last ink; columns after the end must be blank (else they cost)
        ends = np.arange(last_ink + 1, total)
        tail = csum[-1] - csum[np.minimum(ends, len(csum) - 1)]
        final = best[ends] + tail
        k = int(np.argmin(final))
        if final[k] >= inf:
            return None
        end = int(ends[k])
        chars: list[str] = []
        gcosts: list[int] = []
        j = end
        while back_pos[j] >= 0:
            sym = int(back_sym[j])
            chars.append(" " if sym == -2 else str(self._chars[sym]))
            if sym != -2:
                gcosts.append(int(back_cost[j]))
            j = int(back_pos[j])
        text = "".join(reversed(chars))
        if free_gaps:
            text = " ".join(text.split())
        return text.rstrip(" "), int(final[k]), j, end, tuple(reversed(gcosts))

    # -- combined -----------------------------------------------------------------------------------------
    def decode(
        self,
        codes: np.ndarray,
        starts: Sequence[int] | None = None,
        *,
        approximate: bool = True,
        free_gaps: bool = False,
    ) -> Decoded:
        """Exact first; approximate fallback when no exact segmentation exists."""
        codes = np.asarray(codes, dtype=np.uint8)
        ink_bits = int(popcount(codes).sum())
        if ink_bits == 0:
            return Decoded.empty()
        found = self.exact(codes, starts, free_gaps=free_gaps)
        if found:
            text, s, e = found[0]
            alts = tuple(t for t, _, _ in found[1:])
            conf = 1.0 if not alts else 0.5
            return Decoded(text=text, confidence=conf, exact=True, cost=0, alternatives=alts, start=s, end=e, ink_bits=ink_bits)
        if not approximate:
            return Decoded(text=None, confidence=0.0, exact=False, ink_bits=ink_bits)
        res = self.approximate(codes, starts, free_gaps=free_gaps)
        if res is None:
            return Decoded(text=None, confidence=0.0, exact=False, ink_bits=ink_bits)
        text, cost, s, e, gcosts = res
        # approximate readings are never fully trusted: one wrong digit is a wrong number
        conf = max(0.0, 0.9 * (1.0 - 8.0 * cost / max(ink_bits, 1)))
        return Decoded(text=text or None, confidence=conf if text else 0.0, exact=False, cost=cost, start=s, end=e, ink_bits=ink_bits, glyph_costs=gcosts)


def _next_ink_table(codes: np.ndarray) -> np.ndarray:
    """For each column i, the index of the first ink column >= i (len(codes) if none)."""
    n = int(codes.shape[0])
    idx = np.where(np.asarray(codes) != 0, np.arange(n), n)
    out = np.empty(n + 1, dtype=np.int64)
    out[:n] = np.minimum.accumulate(idx[::-1])[::-1]
    out[n] = n
    return out


def _push(reach: dict[int, list[tuple[str, int]]], heap: list[int], pos: int, hyps: list[tuple[str, int]], ch: str, cap: int) -> None:
    lst = reach.get(pos)
    if lst is None:
        lst = []
        reach[pos] = lst
        heapq.heappush(heap, pos)
    for text, s0 in hyps:
        if len(lst) >= cap:
            break
        cand = (text + ch, s0)
        if cand not in lst:
            lst.append(cand)


def segments(codes: np.ndarray, min_gap: int) -> list[tuple[int, int]]:
    """Split a code row into ``[start, end)`` ink spans separated by >= ``min_gap`` blank columns."""
    ink = np.flatnonzero(np.asarray(codes))
    if ink.size == 0:
        return []
    breaks = np.flatnonzero(np.diff(ink) > min_gap)
    starts = np.concatenate([[ink[0]], ink[breaks + 1]])
    ends = np.concatenate([ink[breaks], [ink[-1]]]) + 1
    return [(int(s), int(e)) for s, e in zip(starts, ends)]
