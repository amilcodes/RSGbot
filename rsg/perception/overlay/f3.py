"""F3 debug-screen reader and parser -> :class:`rsg.core.observation.F3Readout`.

Reading (:class:`F3Reader`): the 1.16.1 debug screen draws its left and right columns
on the same 9-unit line grid, each non-empty line on a translucent grey box, text
0xE0E0E0 without shadow. Each band is sampled once across the whole width, split into
ink segments, and a segment is attributed to the left column if its first glyph starts
at ``left_x`` and to the right column if its last advance ends exactly
``right_margin`` units before the scaled width. Both anchors are verified on the
decoded text, which is what keeps truncated (partially occluded) lines out.

Parsing (:func:`parse_f3`): lines are recognised by content, not position (the line
count varies with "Waiting for chunk...", shaders, targeted block/fluid/entity). Rules:

* numbers come only from bit-exact, unambiguous lines (calibration ``policy``);
* XYZ fields must carry the format's decimals (a missing trailing digit is a truncated
  read, not a coarser number);
* cross-checks: Block = floor(XYZ) within half a printed digit, and the Chunk line's
  in-chunk offsets and chunk coordinates agree with Block. A disagreeing pair whose
  odd line cannot be identified by a third line is dropped as a whole; a line whose
  right end was not verified (``TextLine.end_verified``: its trailing field may have
  lost glyphs to an occluder) is kept only when a verified line corroborates it.
  Facing must agree with its cardinal and axis text;
* fields at the end of a left line (Block z, Chunk cz, Biome id, the last SC group)
  need a verified line end or corroboration (a Biome id is also accepted when no
  biome id in the language table extends it, so no cut-off read can produce it);
* values outside the plausibility limits, unknown dimensions, non-vanilla ids and (with a
  language table) ids without a language key are UNKNOWN;
* an F3 screen from another game version is refused as a whole.

Field formats parsed (1.16.1): ``XYZ: %.3f / %.5f / %.3f``, ``Block: x y z``,
``Chunk: rx ry rz in cx cy cz``, ``Facing: <dir> (Towards <sign> <axis>) (yaw / pitch)``,
``<dimension id> FC: n``, ``E: a/b, ...``, ``C: .../... (s) D: n, ...``,
``SC: n, M: a, C: b, A: c, W: d, W: e, M: f``, ``Client Light: n (s sky, b block)``,
``Biome: id``, ``Local Difficulty: a // b (Day d)``, ``<n> fps ...``, and on the right
``Targeted Block: x, y, z`` / ``Targeted Fluid: x, y, z`` followed by the id line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Iterable, Sequence

import numpy as np

from rsg.core.knowledge import FactBase
from rsg.core.observation import F3Readout, Frame, ObsChannel, Reading
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Cardinal, Dimension, Facing, Vec3, cardinal_from_yaw
from rsg.core.version import GAME_VERSION

from ..calibration.layout import F3Layout, ParserPolicy, PlausibilityLimits
from ..calibration.store import CalibrationRecord, ThresholdLookup, bastion_threshold
from ..text.decode import Decoded, segments
from ..text.ink import GridSample, InkMode, reduce_channels, scaled_size
from ..text.lexicon import LangLexicon
from ..text.reader import LineRead, TextReader
from ..text.render import argb_to_rgba
from .base import OverlayContext, OverlaySource

# -- line model ------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TextLine:
    """A decoded line as the parser sees it.

    ``end_verified`` says the line's right end was seen to coincide with the end of its
    background box (so a trailing field cannot have been cut off by an occluder).
    """

    text: str
    confidence: float = 1.0
    exact: bool = True
    end_verified: bool = True

    @staticmethod
    def of(item: "TextLine | LineRead | str | None", end_verified: bool = True) -> "TextLine | None":
        if item is None:
            return None
        if isinstance(item, TextLine):
            return item
        if isinstance(item, str):
            return TextLine(item) if item else None
        if item.text is None:
            return None
        return TextLine(item.text, item.confidence, item.exact and not item.alternatives, end_verified)


@dataclass
class F3Lines:
    """Decoded F3 bands: ``left[i]`` / ``right[i]`` are band i's lines (None when empty / unreadable)."""

    left: list[LineRead | None] = field(default_factory=list)
    right: list[LineRead | None] = field(default_factory=list)
    left_end_verified: list[bool] = field(default_factory=list)
    scale: int = 0

    def left_text_lines(self) -> list[TextLine | None]:
        return [TextLine.of(r, v) for r, v in zip(self.left, self.left_end_verified)]

    def right_text_lines(self) -> list[TextLine | None]:
        return [TextLine.of(r) for r in self.right]


# -- reader ----------------------------------------------------------------------------------------------------


def box_ceiling(layout: F3Layout) -> int:
    """Brightest value (any channel) a pixel under the translucent F3 box can have, plus margin."""
    r, g, b, a = argb_to_rgba(layout.box_argb)
    return int(np.ceil(a * max(r, g, b) + (1.0 - a) * 255.0)) + layout.box_margin


def box_floor(layout: F3Layout) -> int:
    """Darkest value (any channel) a pixel under the translucent F3 box can have, minus margin."""
    r, g, b, a = argb_to_rgba(layout.box_argb)
    return int(np.floor(a * min(r, g, b))) - layout.box_margin


class F3Reader:
    """Finds and decodes the F3 left / right columns in a frame.

    Per band: one ink sampling across the whole width; columns whose box-top row
    (the unit row above the text, which inside a box holds only box pixels) is
    brighter or darker than any box pixel can be are outside every box, so their "ink"
    is scene and is discarded. This keeps bright scenery next to the text from
    corrupting lines, and proves where a box (hence a line) ends.
    """

    def __init__(self, reader: TextReader, layout: F3Layout) -> None:
        self.reader = reader
        self.layout = layout
        if layout.ink_threshold <= box_ceiling(layout):
            raise ValueError("F3 ink threshold must be above the box ceiling")

    def _left(self, sample: GridSample, maybe_out: np.ndarray, out_col: np.ndarray, seg_end: int, sw: int) -> tuple[LineRead | None, bool]:
        """Left-column line pinned at ``left_x``; returns the line and whether its end was verified."""
        lay = self.layout
        dec = self.reader.decoder(None)
        x = lay.left_x
        c1 = min(sw, seg_end + dec.max_advance)
        line = self.reader.decode_span(sample, x, c1, mode=InkMode.MIN, starts=[x], approximate=False, stats=False)
        if line.text is not None and line.start_col == x:
            # the box ends one unit after the text's advance: that padding column's top row
            # must look like box and the column beyond it like scene (an occluder that
            # covers the box edge as well as the text proves nothing)
            e = line.end_col
            return line, e + 1 < sw and not bool(out_col[e]) and bool(out_col[e + 1])
        # bright scenery right after the box: longest exact prefix whose leftover ink is outside any box
        sub = sample.codes[x:c1]
        found: list[tuple[str, int, int]] = []
        dec.exact(sub, [0], prefixes=found)
        ink_idx = np.flatnonzero(sub)
        by_end: dict[int, set[str]] = {}
        for text, _, end in found:
            by_end.setdefault(end, set()).add(text)
        for end in sorted(by_end, reverse=True):
            if end < len(sub) and sub[end]:
                continue  # the box column right after the text must be blank
            rest = ink_idx[ink_idx > end]
            if rest.size and not maybe_out[x + rest].all():
                continue
            texts = sorted(by_end[end])
            decoded = Decoded(text=texts[0], confidence=1.0 if len(texts) == 1 else 0.5, exact=True, alternatives=tuple(texts[1:]), start=0, end=end, ink_bits=int(np.count_nonzero(sub[:end])))
            return self.reader.to_line(sample, decoded, InkMode.MIN, offset_col=x, stats=False), False
        return None, False

    def _right(self, sample: GridSample, maybe_out: np.ndarray, seg_start: int, right_end: int) -> LineRead | None:
        """Right-column line whose last advance ends exactly at ``right_end``."""
        dec = self.reader.decoder(None)
        c0 = max(0, seg_start - dec.max_leading_blank)
        line = self.reader.decode_span(sample, c0, right_end + 1, mode=InkMode.MIN, approximate=False, stats=False)
        if line.text is not None and line.end_col == right_end:
            return line
        # bright scenery just left of the box: try word starts, excusing ink outside any box
        sub = sample.codes[c0 : right_end + 1]
        ink_idx = np.flatnonzero(sub)
        for st in range(1, len(sub)):
            if sub[st - 1] != 0 or (sub[st] == 0 and dec.max_leading_blank == 0):
                continue
            before = ink_idx[ink_idx < st - 1]
            if before.size and not maybe_out[c0 + before].all():
                continue
            found = dec.exact(sub[st:], [0])
            if len(found) >= 1 and found[0][2] == len(sub) - st - 1 and found[0][1] == 0:
                texts = [t for t, _, e in found if e == found[0][2]]
                decoded = Decoded(text=texts[0], confidence=1.0 if len(texts) == 1 else 0.5, exact=True, alternatives=tuple(texts[1:]), start=0, end=found[0][2])
                return self.reader.to_line(sample, decoded, InkMode.MIN, offset_col=c0 + st, stats=False)
        return None

    def read(self, pixels: np.ndarray, scale: int, *, approximate: bool = False) -> F3Lines:
        lay = self.layout
        h, w = pixels.shape[:2]
        sw, _ = scaled_size(w, h, scale)
        s = scale
        n_bands = 0
        while n_bands < lay.max_lines and (lay.top_y + n_bands * lay.line_pitch + 8) * s <= h:
            n_bands += 1
        out = F3Lines(scale=scale)
        if n_bands == 0:
            return out
        y_end = (lay.top_y + (n_bands - 1) * lay.line_pitch + 8) * s
        region = pixels[:y_end, : sw * s]
        if region.shape[1] < sw * s:
            region = np.pad(region, ((0, 0), (0, sw * s - region.shape[1]), (0, 0)))
        ink = reduce_channels(region, InkMode.MIN) >= lay.ink_threshold
        brightest = reduce_channels(region, InkMode.MAX)
        darkest = reduce_channels(region, InkMode.MIN)
        ceiling = box_ceiling(lay)
        floor = box_floor(lay)
        dec = self.reader.decoder(None)
        lead, tol = dec.max_leading_blank, lay.anchor_tolerance
        right_end = sw - lay.right_margin  # x + width of every right line
        need = max(1, int(np.ceil(0.5 * s * s)))
        full_cols = w // s
        blank = 0
        for i in range(n_bands):
            y = lay.top_y + i * lay.line_pitch
            rows = ink[y * s : (y + 8) * s]
            bits = rows.reshape(8, s, sw, s).sum(axis=(1, 3), dtype=np.int32) >= need
            top = brightest[max(0, (y - 1) * s) : y * s]
            top_dark = darkest[max(0, (y - 1) * s) : y * s]
            # mean over the block: robust to capture noise on box pixels near the ceiling / floor
            if top.shape[0]:
                out_col = (top.reshape(top.shape[0], sw, s).mean(axis=(0, 2)) > ceiling) | (top_dark.reshape(top.shape[0], sw, s).mean(axis=(0, 2)) < floor)
            else:
                out_col = np.zeros(sw, dtype=bool)
            codes = np.packbits(bits.astype(np.uint8), axis=0, bitorder="little")[0]
            out_col[full_cols:] = True  # a partially visible last column never carries F3 text
            codes[out_col] = 0
            sample = GridSample(codes, 0, y * s, s, lay.ink_threshold, rows, region[y * s : (y + 8) * s])
            # sensitive "maybe outside a box" test (any pixel above the ceiling), used only to
            # excuse leftover ink when a line is cut short of adjacent scenery
            if top.shape[0]:
                maybe_out = (top.reshape(top.shape[0], sw, s).max(axis=(0, 2)) > ceiling) | (top_dark.reshape(top.shape[0], sw, s).min(axis=(0, 2)) < floor)
            else:
                maybe_out = np.zeros(sw, dtype=bool)
            segs = segments(codes, lay.segment_gap)
            left: LineRead | None = None
            right: LineRead | None = None
            verified = False
            for s0, e0 in segs:
                if left is None and s0 <= lay.left_x + lead + tol and e0 > lay.left_x:  # scenery may touch the box's left edge
                    left, verified = self._left(sample, maybe_out, out_col, e0, sw)
                if right is None and right_end - 1 - tol <= e0:  # scenery may touch the box's right edge
                    right = self._right(sample, maybe_out, s0, right_end)
            out.left.append(left)
            out.left_end_verified.append(verified)
            out.right.append(right)
            if not segs:
                blank += 1
                if blank >= lay.stop_after_blank_bands and i > 0:
                    break
            else:
                blank = 0
        return out


# -- parser ----------------------------------------------------------------------------------------------------

_NUM = r"-?\d+"
RE_VERSION = re.compile(r"^Minecraft (\S+)(?: .*)?$")
RE_FPS = re.compile(r"^(\d+) fps\b")
RE_C = re.compile(r"^C: \d+/\d+ (?:\(s\) )?D: (\d+),")
RE_E = re.compile(r"^E: (\d+)/(\d+), B: \d+")
RE_DIM = re.compile(r"^([a-z0-9_.-]+:[a-z0-9_./-]+) FC: \d+$")
RE_XYZ = re.compile(rf"^XYZ: ({_NUM}\.\d+) / ({_NUM}\.\d+) / ({_NUM}\.\d+)$")
RE_BLOCK = re.compile(rf"^Block: ({_NUM}) ({_NUM}) ({_NUM})$")
RE_CHUNK = re.compile(rf"^Chunk: (\d+) (\d+) (\d+) in ({_NUM}) ({_NUM}) ({_NUM})$")
RE_FACING = re.compile(rf"^Facing: (north|south|east|west) \(Towards (positive|negative) ([XZ])\) \(({_NUM}\.\d+) / ({_NUM}\.\d+)\)$")
RE_LIGHT = re.compile(r"^Client Light: (\d+) \((\d+) sky, (\d+) block\)$")
RE_BIOME = re.compile(r"^Biome: ([a-z0-9_.-]+):([a-z0-9_./-]+)$")
RE_DIFF = re.compile(r"^Local Difficulty: (\d+\.\d+) // (\d+\.\d+) \(Day (\d+)\)$")
RE_SC = re.compile(r"^SC: (\d+), (.+)$")
RE_SC_GROUP = re.compile(r"^([A-Z]): (\d+)$")
RE_TARGET = re.compile(rf"^Targeted (Block|Fluid): ({_NUM}), ({_NUM}), ({_NUM})$")
RE_ID = re.compile(r"^([a-z0-9_.-]+):([a-z0-9_./-]+)$")

_SC_SEQUENCES: dict[str, tuple[str, ...]] = {
    "MCAWWM": ("monster", "creature", "ambient", "water_creature", "water_ambient", "misc"),
    "MCAWM": ("monster", "creature", "ambient", "water_creature", "misc"),
}

_CARDINAL_AXIS = {  # F3 "Towards ..." text implied by each horizontal facing (rsg.core.units convention)
    Cardinal.NORTH: ("negative", "Z"),
    Cardinal.SOUTH: ("positive", "Z"),
    Cardinal.WEST: ("negative", "X"),
    Cardinal.EAST: ("positive", "X"),
}

VANILLA_NAMESPACE = "minecraft"


@dataclass(frozen=True)
class F3Parse:
    """Parser output: the readout plus what was rejected and why."""

    readout: F3Readout
    visible: bool  # an F3 screen was recognised at all
    confidence: float
    game_version: str | None = None
    problems: tuple[str, ...] = ()
    position_corroborated: bool = False

    @property
    def refused(self) -> bool:
        return self.game_version is not None and self.game_version != GAME_VERSION


def _numeric(line: TextLine, policy: ParserPolicy) -> bool:
    if policy.numeric_requires_exact:
        return line.exact and line.confidence >= 1.0
    return line.confidence >= policy.min_line_confidence


def _decimals(s: str) -> int:
    return len(s.split(".", 1)[1]) if "." in s else 0


def _block_consistent(xyz_text: tuple[str, str, str], block: BlockPos) -> bool:
    """Block = floor(XYZ), allowing for the printed rounding: the block's unit interval
    must overlap ``[printed - half ulp, printed + half ulp]`` (exact decimal arithmetic)."""
    for t, b in zip(xyz_text, (block.x, block.y, block.z)):
        p = Decimal(t)
        half = Decimal(1).scaleb(-_decimals(t)) / 2
        if not (b <= p + half and b + 1 > p - half):
            return False
    return True


def _chunk_consistent(block: BlockPos, rel: tuple[int, int, int], chunk: tuple[int, int, int]) -> bool:
    return rel == (block.x & 15, block.y & 15, block.z & 15) and chunk == (block.x >> 4, block.y >> 4, block.z >> 4)


def parse_f3(
    left: Sequence[TextLine | LineRead | str | None],
    right: Sequence[TextLine | LineRead | str | None] = (),
    *,
    limits: PlausibilityLimits | None = None,
    policy: ParserPolicy | None = None,
    layout: F3Layout | None = None,
    lexicon: LangLexicon | None = None,
) -> F3Parse:
    """Parse decoded F3 lines into a cross-checked :class:`F3Readout`."""
    limits = limits or PlausibilityLimits()
    policy = policy or ParserPolicy()
    layout = layout or F3Layout()
    L = [TextLine.of(x) for x in left]
    R = [TextLine.of(x) for x in right]
    problems: list[str] = []
    f: dict[str, object] = {}
    recognised = 0
    version: str | None = None

    xyz_txt: tuple[str, str, str] | None = None
    block: BlockPos | None = None
    block_verified = False
    chunk_rel: tuple[int, int, int] | None = None
    chunk: tuple[int, int, int] | None = None
    chunk_verified = False

    def coord_ok(x: float, y: float, z: float) -> bool:
        return abs(x) <= limits.coord_abs_max and abs(z) <= limits.coord_abs_max and limits.y_min <= y <= limits.y_max

    for ln in L:
        if ln is None:
            continue
        t = ln.text
        num = _numeric(ln, policy)
        if (m := RE_VERSION.match(t)) is not None:
            recognised += 1
            version = m.group(1)
        elif (m := RE_XYZ.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("xyz: line not exact")
                continue
            parts = (m.group(1), m.group(2), m.group(3))
            if tuple(_decimals(p) for p in parts) != tuple(layout.xyz_decimals):
                problems.append("xyz: unexpected decimals (truncated read)")
                continue
            x, y, z = (float(p) for p in parts)
            if not coord_ok(x, y, z):
                problems.append("xyz: implausible")
                continue
            xyz_txt = parts
        elif (m := RE_BLOCK.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("block: line not exact")
                continue
            bx, by, bz = (int(m.group(i)) for i in (1, 2, 3))
            if not coord_ok(bx, by, bz):
                problems.append("block: implausible")
                continue
            block = BlockPos(bx, by, bz)
            block_verified = ln.end_verified
        elif (m := RE_CHUNK.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("chunk: line not exact")
                continue
            rel = tuple(int(m.group(i)) for i in (1, 2, 3))
            ch = tuple(int(m.group(i)) for i in (4, 5, 6))
            if any(not 0 <= r <= 15 for r in rel):
                problems.append("chunk: implausible in-chunk offset")
                continue
            chunk_rel, chunk = rel, ch  # type: ignore[assignment]
            chunk_verified = ln.end_verified
        elif (m := RE_FACING.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("facing: line not exact")
                continue
            card = Cardinal(m.group(1))
            yaw_s, pitch_s = m.group(4), m.group(5)
            if _decimals(yaw_s) != layout.facing_decimals or _decimals(pitch_s) != layout.facing_decimals:
                problems.append("facing: unexpected decimals")
                continue
            yaw, pitch = float(yaw_s), float(pitch_s)
            half = 0.5 * 10.0 ** (-layout.facing_decimals)
            if not (-180.0 - half <= yaw <= 180.0 + half and -90.0 <= pitch <= 90.0):
                problems.append("facing: implausible angles")
                continue
            if card not in {cardinal_from_yaw(yaw - half), cardinal_from_yaw(yaw), cardinal_from_yaw(yaw + half)}:
                problems.append("facing: cardinal disagrees with yaw")
                continue
            if _CARDINAL_AXIS[card] != (m.group(2), m.group(3)):
                problems.append("facing: axis text disagrees with cardinal")
                continue
            f["facing"] = Facing(yaw, pitch)
            f["facing_cardinal"] = card
        elif (m := RE_DIM.match(t)) is not None:
            recognised += 1
            try:
                f["dimension"] = Dimension(m.group(1))
            except ValueError:
                problems.append(f"dimension: unknown id {m.group(1)!r}")
        elif (m := RE_E.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("entities: line not exact")
                continue
            a, b = int(m.group(1)), int(m.group(2))
            if a > b or b > limits.entities_max:
                problems.append("entities: implausible")
                continue
            f["entities_rendered"], f["entities_loaded"] = a, b
        elif (m := RE_C.match(t)) is not None:
            recognised += 1
            if not num:
                continue
            rd = int(m.group(1))
            if limits.render_distance_min <= rd <= limits.render_distance_max:
                f["render_distance"] = rd
            else:
                problems.append("render distance: implausible")
        elif (m := RE_SC.match(t)) is not None:
            recognised += 1
            if not num:
                problems.append("spawn counts: line not exact")
                continue
            groups = [RE_SC_GROUP.match(g.strip()) for g in m.group(2).split(",")]
            if any(g is None for g in groups):
                problems.append("spawn counts: unparsable group")
                continue
            letters = "".join(g.group(1) for g in groups if g)
            names = _SC_SEQUENCES.get(letters)
            if names is None:
                problems.append(f"spawn counts: unexpected groups {letters!r}")
                continue
            counts = {n: int(g.group(2)) for n, g in zip(names, groups) if g}
            if not ln.end_verified:
                counts.pop(names[-1], None)  # the trailing group could have lost digits to an occluder
            if any(v > limits.entities_max for v in counts.values()):
                problems.append("spawn counts: implausible")
                continue
            counts["water"] = counts.get("water_creature", 0) + counts.get("water_ambient", 0)
            f["mob_counts"] = counts
            f["spawn_chunks"] = int(m.group(1))
        elif (m := RE_LIGHT.match(t)) is not None:
            recognised += 1
            if not num:
                continue
            vals = [int(m.group(i)) for i in (1, 2, 3)]
            if all(0 <= v <= limits.light_max for v in vals):
                f["light_client"], f["light_sky"], f["light_block"] = vals
            else:
                problems.append("light: implausible")
        elif (m := RE_BIOME.match(t)) is not None:
            recognised += 1
            ns, path = m.group(1), m.group(2)
            if not ln.end_verified and (lexicon is None or not len(lexicon) or lexicon.has_extension(f"biome.{ns}.{path}")):
                # a cut-off id can still be a valid id ("desert_hills" -> "desert"); an
                # unverified end is accepted only when no valid id extends the text read
                problems.append("biome: line end not verified (possibly truncated)")
            elif ns != VANILLA_NAMESPACE:
                problems.append("biome: non-vanilla namespace")
            elif lexicon is not None and len(lexicon) and lexicon.get(f"biome.{ns}.{path}") is None:
                problems.append(f"biome: {ns}:{path} has no language key (misread)")
            else:
                f["biome"] = f"{ns}:{path}"
        elif (m := RE_DIFF.match(t)) is not None:
            recognised += 1
            if not num:
                continue
            ld, day = float(m.group(1)), int(m.group(3))
            if 0.0 <= ld <= limits.local_difficulty_max and 0 <= day <= limits.day_max:
                f["local_difficulty"], f["day"] = ld, day
            else:
                problems.append("local difficulty: implausible")
        elif (m := RE_FPS.match(t)) is not None:
            recognised += 1
            if num and int(m.group(1)) <= limits.fps_max:
                f["fps"] = int(m.group(1))

    # cross-checks over XYZ / Block / Chunk. XYZ is self-verifying (its decimals are
    # enforced above); Block and Chunk end in a number that an occluder can shorten, so
    # an unverified one needs a verified partner that agrees with it.
    xyz: Vec3 | None = None
    if xyz_txt is not None:
        xyz = Vec3(*(float(p) for p in xyz_txt))
    xb = xyz_txt is not None and block is not None and _block_consistent(xyz_txt, block)
    bc = block is not None and chunk_rel is not None and chunk is not None and _chunk_consistent(block, chunk_rel, chunk)
    if xyz_txt is not None and block is not None and not xb:
        if bc and (block_verified or chunk_verified):
            problems.append("xyz disagrees with block and chunk; xyz dropped")
            xyz = None
        else:
            problems.append("xyz disagrees with block; both dropped")
            xyz, block = None, None
    if block is not None and chunk_rel is not None and not bc:
        if xb:
            problems.append("chunk line disagrees with block and xyz; chunk dropped")
            chunk_rel, chunk = None, None
        else:
            # one pair, no third line: either could be the misread one
            problems.append("block and chunk disagree; both dropped")
            block, chunk_rel, chunk = None, None, None
    if block is not None and not block_verified and not (xb or (bc and chunk_verified)):
        problems.append("block: line end not verified and not corroborated; dropped")
        block = None
    if block is None and chunk_rel is not None:
        problems.append("chunk line without a usable block line; chunk dropped")
        chunk_rel, chunk = None, None
    if chunk_rel is not None and not chunk_verified and not bc:
        problems.append("chunk: line end not verified and not corroborated; dropped")
        chunk_rel, chunk = None, None
    corroborated = (xyz is not None and block is not None) or (block is not None and chunk is not None)
    f["xyz"], f["block"], f["chunk_relative"], f["chunk"] = xyz, block, chunk_rel, chunk

    # right column: targeted block / fluid and their id lines
    for i, ln in enumerate(R):
        if ln is None or (m := RE_TARGET.match(ln.text)) is None:
            continue
        recognised += 1
        kind = m.group(1).lower()
        nxt = R[i + 1] if i + 1 < len(R) else None
        if not _numeric(ln, policy):
            problems.append(f"targeted {kind}: line not exact")
            continue
        pos = BlockPos(*(int(m.group(j)) for j in (2, 3, 4)))
        if not (abs(pos.x) <= limits.coord_abs_max and abs(pos.z) <= limits.coord_abs_max and limits.y_min <= pos.y <= limits.y_max):
            problems.append(f"targeted {kind}: implausible position")
            continue
        ident: str | None = None
        if nxt is not None and (mi := RE_ID.match(nxt.text)) is not None and nxt.exact:
            if mi.group(1) != VANILLA_NAMESPACE:
                problems.append(f"targeted {kind}: non-vanilla id")
            elif kind == "block" and lexicon is not None and len(lexicon) and lexicon.get(f"block.{mi.group(1)}.{mi.group(2)}") is None:
                problems.append(f"targeted block: {nxt.text} has no language key (misread)")
            else:
                ident = nxt.text
        f[f"targeted_{kind}"] = pos
        f[f"targeted_{kind}_id"] = ident

    raw = tuple(x.text for x in L if x is not None) + tuple(x.text for x in R if x is not None)
    visible = recognised > 0
    if version is not None and version != GAME_VERSION:
        problems.append(f"F3 shows game version {version!r}, expected {GAME_VERSION}")
        return F3Parse(F3Readout(raw_lines=raw), visible=visible, confidence=0.0, game_version=version, problems=tuple(problems))

    readout = F3Readout(raw_lines=raw, **{k: v for k, v in f.items() if v is not None})
    if not visible:
        conf = 0.0
    else:
        has_pos = readout.xyz is not None or readout.block is not None
        conf = 1.0 if corroborated else (0.85 if has_pos else 0.5)
        if readout.facing is None:
            conf *= 0.9
        if any("disagrees" in p for p in problems):
            conf *= 0.8
    return F3Parse(readout, visible=visible, confidence=conf, game_version=version, problems=tuple(problems), position_corroborated=corroborated)


# -- bastion entity-counter test -----------------------------------------------------------------------------


PARTIAL_FLOOR_FACT = "bastion.entity_counter_partial_floor"  # requested core fact (see module notes)


@dataclass(frozen=True)
class BastionCheck:
    """``b - (M + C)`` against the V09-validated calibration threshold or the fact base.

    ``validated`` is True only for a threshold that a validation run (V09) produced
    (calibration with ``validation_ref``) or a fact whose status is validated; an
    unvalidated calibration value is never used below the fact's conservative value.
    ``partial`` marks the research's "partial or false" band ``[partial_floor,
    threshold)``: re-test after moving a few chunks (``retest_advised``).
    """

    signal: int | None
    threshold: int | None
    threshold_source: str | None
    used_conservative: bool
    above_threshold: bool | None  # None: signal or threshold unknown
    partial: bool | None  # in [partial_floor, threshold); None when no floor is known
    validated: bool = False
    partial_floor: int | None = None

    @property
    def indicates_bastion(self) -> bool:
        return bool(self.above_threshold)

    @property
    def retest_advised(self) -> bool:
        """The signal is in the partial band: move 3-4 chunks and read F3 again."""
        return bool(self.partial)


def _partial_floor(calibration: CalibrationRecord, facts: FactBase | None) -> int | None:
    if calibration.bastion.partial_floor is not None:
        return int(calibration.bastion.partial_floor)
    if facts is not None and PARTIAL_FLOOR_FACT in facts:
        return int(facts.num(PARTIAL_FLOOR_FACT))
    return None


def bastion_check(readout: F3Readout, calibration: CalibrationRecord, facts: FactBase | None) -> BastionCheck:
    """Evaluate the entity-counter bastion signal of one F3 readout."""
    sig = readout.bastion_signal()
    th: ThresholdLookup | None = bastion_threshold(calibration, facts)
    if th is None:
        return BastionCheck(sig, None, None, False, None, None)
    t = int(th.value)
    above = None if sig is None else sig >= t
    floor = _partial_floor(calibration, facts)
    partial = None if (sig is None or floor is None) else (floor <= sig < t)
    return BastionCheck(sig, t, th.source, th.used_conservative, above, partial, th.validated, floor)


# -- source ------------------------------------------------------------------------------------------------------


class F3Source(OverlaySource):
    """ObservationSource for the F3 channel."""

    channel = ObsChannel.F3
    source_id = "perception.overlay.f3"

    def __init__(self, ctx: OverlayContext) -> None:
        super().__init__(ctx)
        self.f3_reader = F3Reader(ctx.reader, ctx.layout.f3)

    def parse_frame(self, frame: Frame | np.ndarray) -> F3Parse:
        px = self.ctx.game_pixels(frame)
        scale = self.ctx.scale_for(frame)
        lines = self.f3_reader.read(px, scale)
        cal = self.ctx.calibration
        return parse_f3(lines.left_text_lines(), lines.right_text_lines(), limits=cal.limits, policy=cal.policy, layout=cal.layout.f3, lexicon=self.ctx.lexicon)

    def read_frame(self, frame: Frame, stamp: Stamp) -> Reading[F3Readout]:
        res = self.parse_frame(frame)
        if res.refused:
            return self.unknown(stamp, "; ".join(res.problems))
        if not res.visible:
            return self.unknown(stamp, "F3 overlay not visible")
        detail = "; ".join(res.problems) if res.problems else None
        return self.ok(res.readout, stamp, res.confidence, detail)


def lines_from_strings(lines: Iterable[str]) -> list[TextLine | None]:
    """Convenience for tests and tools: exact TextLines from plain strings ('' = empty band)."""
    return [TextLine(s) if s else None for s in lines]
