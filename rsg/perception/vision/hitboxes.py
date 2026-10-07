"""F3+B hitbox outline extraction and classification.

With hitboxes toggled on (F3+B, a legal debug chord), the 1.16.1 client draws for every
rendered entity:

* its bounding box as a WHITE wireframe (the 12 edges of the AABB);
* for living entities, a thin RED box at standing eye height;
* a short BLUE line from the eye along the look direction;
* for the ender dragon, each sub-hitbox (head, neck, body, tail, wings) as a GREEN
  wireframe in addition to the white main box.

The colours are pure (#FFFFFF, #FF0000, #0000FF, #40FF00) and the strokes are at most
the client's line width (``max(2.5, framebuffer width / 1920 * 2.5)`` px; 1 px on macOS,
where wide GL lines are not supported). This module turns them into boxes:

1. colour-keyed line masks: pure-white pixels (every channel >= 232: the F3 text grey
   #E0E0E0 is excluded), and pure red / green / blue (the other channels <= 80: the
   #FF5555 / #55FF55 formatting colours of F3 values are excluded), each AND-ed with a
   morphological top-hat, then with everything as thick as a stroke + 1 removed (glyph
   blocks at a GUI scale above the stroke width, sky, snow). The crosshair plus
   (and, for the coloured masks, the F3 axis gizmo) is masked as thin strokes only, and
   white / red lines crossing it are bridged again (:class:`CrosshairGeometry`), so the
   entity under the crosshair is never cut apart;
2. connected components of the dilated white+red+blue mask; each one's box is taken from
   its white and red pixels; components must be hollow outlines (low fill, enough
   outline pixels) made of long STRAIGHT strokes (:func:`straight_fraction`), rows of
   glyph-sized components are rejected as overlay text, and a whole box must carry the
   F3+B pattern: the red eye-height line or blue look-line pixels (every entity draws its
   look line from the eye). A CUT box (its lines may be out of view) is kept only when
   hitboxes are known to be on: the body's hint, or another box with the pattern in the
   same frame. :attr:`HitboxScan.pattern_found` is the per-frame "F3+B is on" evidence;
3. TRUNCATION: a box within a stroke of the frame border, or touching an excluded overlay
   region, may continue out of view. It is reported as ``hitbox.entity`` with the tag
   ``truncated``, a bearing and NO distance, never named from its clipped aspect. A flat
   (area-effect cloud) box cut at the bottom or a side reports distance 0.0 (lower bound,
   tag ``truncated_near``): the cloud may extend to the player out of view;
4. classification by the aspect band of each candidate's fact-sized AABB projected through
   the actual :class:`CameraModel` at the box's bearing (perspective, not orthographic;
   :func:`perspective_fit`), plus the red eye-height line where present; the fit also
   gives the distance;
5. enderman GAZE REGIONS (``hitbox.gaze_cone.enderman``): the 1.16.1 stare test provokes
   an enderman when ``look . to_eye > 1 - k / d`` (``k`` = fact ``enderman.stare_tolerance``,
   ``d`` = eye-to-eye distance), a cone of half-angle ``acos(1 - k/d)`` around the
   enderman's EYE that is much larger than its head at range. The region's bbox encloses
   that cone; unknown distance or tolerance gives a conservative (larger) region;
6. dragon parts: each green outline is a part box. A head is named only when a square-ish
   whole part has a neck-sized part next to it at a consistent implied distance (both
   sizes from ``dragon.part_sizes``) and no other part passes the same test (a near tail
   segment can look smaller than the head). When the parts overlap on screen into one
   outline, no head is named.

Everything that cannot be determined (no size fact, ambiguous aspect, a cut box) is
reported as such (``hitbox.entity`` with tag ``ambiguous`` or ``truncated``,
``distance_est=None``), never guessed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable, Sequence

import cv2
import numpy as np

from rsg.core.observation import Detection
from rsg.core.units import Facing

from ..detector.camera import NEAR_PLANE, CameraModel, camera_basis
from ..detector.entity_sizes import EntitySizeTable
from ..detector.postprocess import make_detection
from .frame_ops import CrosshairGeometry, apply_mask

HITBOX_TAG = "hitbox_visible"
TRUNCATED_TAG = "truncated"
GAZE_CLS = "hitbox.gaze_cone.enderman"
SIDES = ("left", "top", "right", "bottom")


@dataclass(frozen=True)
class HitboxConfig:
    """Tuning parameters (pixel thresholds, not game facts)."""

    white_min: int = 232  # every channel at least this bright: F3+B lines are pure white (F3 text is #E0E0E0)
    grey_tol: int = 24  # max - min channel spread for "white"
    key_min: int = 200  # dominant channel value for the pure red / green / blue line colours
    key_margin: int = 150  # dominant channel minus the larger other channel
    key_other_max: int = 80  # the other channels of a key colour (F3 "false" #FF5555 is text, not the eye line)
    tophat_kernel: int = 9  # structures narrower than this survive the top-hat
    tophat_min: int = 35
    max_line_px: float | None = None  # thickest stroke kept; None: the client's line width for the frame,
    # max(2.5, framebuffer width / 1920 * 2.5) (1 px on macOS, where wide GL lines are not supported)
    min_straight: float = 0.8  # fraction of an outline's pixels on long straight segments
    min_segment_px: int = 8  # shortest straight segment counted (glyph strokes are shorter)
    require_pattern: bool = True  # a white box needs the red eye-height line or the blue look line
    blue_min_px: int = 3  # blue look-line pixels in or next to a box that count as its look line
    dilate_iter: int = 2  # closes gaps where other coloured lines cross white edges
    min_box_px: int = 6
    max_fill: float = 0.6
    min_outline: float = 0.55  # outline pixels >= min_outline * (w + h)
    text_height_per_gui: int = 9  # glyph cell height per GUI scale unit (text rejection)
    default_gui_scale: int = 2
    aspect_tol: float = 0.12  # relative widening of the projected aspect band
    aspect_px_err: float = 1.5  # pixel measurement error per side, widens the band by err/w + err/h
    persp_azimuths: tuple[float, ...] = (0.0, 15.0, 30.0, 45.0)  # sampled when the camera yaw is unknown
    persp_iters: int = 5
    flat_aspect_max: float = 0.35  # wide, flat boxes (area-effect clouds)
    flat_truncated_aspect_max: float = 1.0  # a bottom-cut, non-living box below the horizon (End only)
    eye_ratio_tol: float = 0.15
    eye_line_min_spread: float = 0.4  # red pixels near the eye row must span this fraction of the box width
    min_dragon_parts: int = 2
    neck_distance_tol: float = 0.6  # implied neck / head distance ratio within [1/(1+t), 1+t]
    neck_gap_mult: float = 2.0  # head-neck screen gap at most this many neck sizes
    neck_max_sep_mult: float = 1.5  # head-neck 3D centre separation at most this x (head + neck width) / 2 ...
    neck_distance_rel_err: float = 0.15  # ... plus this fraction of the distance (implied-distance error)
    gaze_min_distance_blocks: float = 2.0  # assumed distance for the gaze cone when the box distance is unknown
    gaze_margin_px: float = 2.0
    line_px: float = 2.0  # rendered stroke width; box geometry is the bbox shrunk by half a stroke per side

    @property
    def edge_margin_px(self) -> int:
        """Distance from the frame border (or an exclusion) within which a box counts as cut."""
        return int(math.ceil(self.line_px + self.dilate_iter + 1))


@dataclass(frozen=True)
class HitboxBox:
    """One extracted wireframe (frame pixels, continuous coordinates)."""

    bbox: tuple[float, float, float, float]
    colour: str  # "white" or "green"
    pixel_count: int
    fill: float
    eye_line_y: float | None = None  # red eye-height line row (white boxes of living entities)
    look_vector: bool = False
    line_px: float = 0.0  # stroke width removed from the geometry
    cut: tuple[str, ...] = ()  # cut by the frame / an exclusion: "left", "top", "right", "bottom", "interior";
    # "gizmo": the F3 axis gizmo may hide the red eye line (living state unknown)
    pattern: bool = True  # carries F3+B colour evidence (red eye line / blue look line; green for dragon parts)

    @property
    def truncated(self) -> bool:
        """The outline may continue out of view: its extent is not the entity's extent."""
        return bool(self.cut)

    @property
    def geom(self) -> tuple[float, float, float, float]:
        """The box's outline geometry: bbox shrunk by half a stroke on each side."""
        x0, y0, x1, y1 = self.bbox
        t = min(self.line_px / 2.0, (x1 - x0) / 4.0, (y1 - y0) / 4.0)
        return x0 + t, y0 + t, x1 - t, y1 - t

    @property
    def width(self) -> float:
        g = self.geom
        return g[2] - g[0]

    @property
    def height(self) -> float:
        g = self.geom
        return g[3] - g[1]

    @property
    def aspect(self) -> float:
        return self.height / max(self.width, 1e-6)

    @property
    def center(self) -> tuple[float, float]:
        return (self.bbox[0] + self.bbox[2]) / 2.0, (self.bbox[1] + self.bbox[3]) / 2.0

    def contains(self, other: "HitboxBox", slack: float = 2.0) -> bool:
        a, b = self.bbox, other.bbox
        return a[0] - slack <= b[0] and a[1] - slack <= b[1] and b[2] <= a[2] + slack and b[3] <= a[3] + slack


@dataclass(frozen=True)
class HitboxScan:
    boxes: tuple[HitboxBox, ...]
    dragon_parts: tuple[HitboxBox, ...]
    dragon_parts_merged: bool = False  # a single green outline: parts may overlap on screen
    rejected: int = 0  # candidate outlines dropped for lacking the F3+B pattern (straight strokes + red / blue lines)

    @property
    def pattern_found(self) -> bool:
        """At least one outline with the F3+B line pattern: hitboxes are (very likely) toggled on."""
        return bool(self.boxes) or bool(self.dragon_parts)


# --- masks -------------------------------------------------------------------------------------------


def _tophat(channel: np.ndarray, k: int) -> np.ndarray:
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (k, k))
    return cv2.morphologyEx(channel, cv2.MORPH_TOPHAT, kernel)


def _thin(candidates: np.ndarray, channel: np.ndarray, cfg: HitboxConfig) -> np.ndarray:
    """``candidates`` AND (top-hat of ``channel`` >= tophat_min), computed only around the candidates."""
    out = np.zeros(candidates.shape, np.uint8)
    if not candidates.any():
        return out
    x, y, w, h = cv2.boundingRect(candidates.astype(np.uint8))
    m = cfg.tophat_kernel
    H, W = candidates.shape
    x0, y0, x1, y1 = max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m)
    th = _tophat(np.ascontiguousarray(channel[y0:y1, x0:x1]), cfg.tophat_kernel) >= cfg.tophat_min
    out[y0:y1, x0:x1] = (candidates[y0:y1, x0:x1] & th).astype(np.uint8) * 255
    return out


def stroke_limit(width: int, cfg: HitboxConfig) -> int:
    """Thickest F3+B stroke expected in a frame ``width`` pixels wide."""
    if cfg.max_line_px is not None:
        return max(1, int(math.ceil(cfg.max_line_px)))
    return max(1, int(math.ceil(max(2.5, width / 1920.0 * 2.5))))


def _thin_only(mask: np.ndarray, t: int) -> np.ndarray:
    """``mask`` minus everything at least (t+1) x (t+1) solid: glyph blocks, bright areas, sprites."""
    if not mask.any():
        return mask
    k = np.ones((t + 1, t + 1), np.uint8)
    return cv2.bitwise_and(mask, cv2.bitwise_not(cv2.morphologyEx(mask, cv2.MORPH_OPEN, k)))


def line_masks(bgr: np.ndarray, cfg: HitboxConfig) -> dict[str, np.ndarray]:
    """Thin-line masks keyed 'white', 'red', 'green', 'blue' (uint8, 255 = line pixel).

    F3+B draws pure colours: white #FFFFFF boxes, the red #FF0000 eye-height box, the blue
    #0000FF look line and #40FF00 dragon parts, as strokes at most :func:`stroke_limit`
    pixels wide. Overlay text (#E0E0E0 F3 glyphs, the #FF5555 / #55FF55 formatting
    colours) fails the colour keys, and anything thicker than a stroke (glyph blocks at a
    GUI scale above the stroke width, sky, snow) is removed.
    """
    b, g, r = cv2.split(bgr)
    mn = cv2.min(cv2.min(b, g), r)
    mx = cv2.max(cv2.max(b, g), r)
    t = stroke_limit(bgr.shape[1], cfg)
    white_c = (mn >= cfg.white_min) & ((mx.astype(np.int16) - mn) <= cfg.grey_tol)
    white = _thin(white_c, cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if white_c.any() else mn, cfg)
    out = {"white": _thin_only(white, t)}
    for name, ch, o1, o2 in (("red", r, g, b), ("green", g, r, b), ("blue", b, r, g)):
        other = cv2.max(o1, o2)
        dom = (ch >= cfg.key_min) & (other <= cfg.key_other_max) & ((ch.astype(np.int16) - other) >= cfg.key_margin)
        out[name] = _thin_only(_thin(dom, ch, cfg), t)
    return out


def straight_fraction(core: np.ndarray, cfg: HitboxConfig, line_px: float) -> float:
    """Fraction of an outline's pixels lying on straight segments at least ``min_segment_px`` long.

    A projected AABB is a few long straight edges; glyph strokes, foliage and flower
    petals are not.
    """
    n = int(core.sum())
    if n == 0:
        return 0.0
    h, w = core.shape
    seg = max(cfg.min_segment_px, int(0.2 * min(h, w)))
    img = np.zeros((h + 2, w + 2), np.uint8)
    img[1:-1, 1:-1] = core.astype(np.uint8) * 255
    gap = max(2, int(math.ceil(line_px)) + 1)
    lines = cv2.HoughLinesP(img, 1, np.pi / 180.0, threshold=max(5, seg // 2), minLineLength=seg, maxLineGap=gap)
    if lines is None:
        return 0.0
    drawn = np.zeros_like(img)
    th = 2 * int(math.ceil(max(1.0, line_px))) + 1
    for x0, y0, x1, y1 in np.asarray(lines).reshape(-1, 4):
        cv2.line(drawn, (int(x0), int(y0)), (int(x1), int(y1)), 255, th)
    return float(((drawn[1:-1, 1:-1] > 0) & core).sum()) / n


def _bridge_bar(sub: np.ndarray, orig: np.ndarray, r0: int, r1: int, c0: int, c1: int, vertical: bool, max_run: int) -> None:
    """Re-join lines that CROSS a masked bar (rows r0..r1, cols c0..c1 inclusive, crop coords).

    For a vertical bar, rows where line pixels sit just left AND just right of the bar
    (within the bar width, for diagonal crossings) are filled across it, but only in short
    runs: a line crossing the bar touches its sides over a few rows, while two box edges
    running PARALLEL to the bar (a narrow box around the crosshair) touch them along the
    whole bar and must not be joined into a solid block. Horizontal bars likewise. The
    sides are read from ``orig`` (before any bar was removed), so the other bar of the plus
    cannot split a parallel edge into short runs.
    """
    h, w = sub.shape
    if vertical:
        if c0 - 1 < 0 or c1 + 1 >= w:
            return
        a = orig[r0 : r1 + 1, c0 - 1] > 0
        b = orig[r0 : r1 + 1, c1 + 1] > 0
        k = c1 - c0 + 1
    else:
        if r0 - 1 < 0 or r1 + 1 >= h:
            return
        a = orig[r0 - 1, c0 : c1 + 1] > 0
        b = orig[r1 + 1, c0 : c1 + 1] > 0
        k = r1 - r0 + 1
    if not a.any() or not b.any():
        return

    def runs(v: np.ndarray) -> list[tuple[int, int]]:
        idx = np.flatnonzero(v)
        if idx.size == 0:
            return []
        cuts = np.flatnonzero(np.diff(idx) > 1) + 1
        return [(int(r[0]), int(r[-1]) + 1) for r in np.split(idx, cuts)]

    ra = [r for r in runs(a) if r[1] - r[0] <= max_run]  # longer runs: edges along the bar, not across it
    rb = [r for r in runs(b) if r[1] - r[0] <= max_run]
    # one-to-one pairing, closest first: each crossing line enters on one side and leaves on the other
    pairs = sorted(
        (max(pa[0], pb[0]) - min(pa[1], pb[1]), i, j) for i, pa in enumerate(ra) for j, pb in enumerate(rb)
    )
    used_a: set[int] = set()
    used_b: set[int] = set()
    for gap, i, j in pairs:
        if gap > k:
            break  # too far apart to be one (possibly diagonal) line
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        lo, hi = min(ra[i][0], rb[j][0]), max(ra[i][1], rb[j][1])
        if vertical:
            sub[r0 + lo : r0 + hi, c0 : c1 + 1] = 255
        else:
            sub[r0 : r1 + 1, c0 + lo : c0 + hi] = 255


def mask_crosshair(masks: dict[str, np.ndarray], xh: CrosshairGeometry) -> np.ndarray:
    """Remove the crosshair strokes (and the gizmo disc for coloured masks) in place; bridge white lines.

    White: the plus is removed and lines crossing it are re-joined (:func:`_bridge_bar`).
    Red / green / blue: the plus and, when ``xh.gizmo_radius`` > 0, the gizmo disc are
    removed (the gizmo is drawn in exactly these colours). Returns the bool mask (full
    frame) of the gizmo disc, so boxes whose coloured evidence it may hide can be flagged.
    """
    any_mask = next(iter(masks.values()))
    H, W = any_mask.shape
    margin = 2 * xh.half_width + 3
    rx, ry, rw, rh = xh.rect(margin=margin)
    x0, y0, x1, y1 = max(0, rx), max(0, ry), min(W, rx + rw), min(H, ry + rh)
    gizmo_full = np.zeros((H, W), bool)
    if x1 <= x0 or y1 <= y0:
        return gizmo_full
    arms = xh.arms((H, W))[y0:y1, x0:x1]
    disc = xh.disc((H, W))[y0:y1, x0:x1]
    cx, cy = xh.cx - x0, xh.cy - y0
    hl, hw = xh.half_len, xh.half_width
    max_run = 3 * (2 * hw + 1)
    for name, m in masks.items():
        sub = m[y0:y1, x0:x1]
        if name == "white":
            orig = sub.copy()
            sub[arms] = 0
            _bridge_bar(sub, orig, max(0, cy - hl), min(sub.shape[0] - 1, cy + hl), cx - hw, cx + hw, True, max_run)
            _bridge_bar(sub, orig, cy - hw, cy + hw, max(0, cx - hl), min(sub.shape[1] - 1, cx + hl), False, max_run)
        else:
            sub[arms | disc] = 0
    gizmo_full[y0:y1, x0:x1] = disc
    return gizmo_full


# --- extraction ----------------------------------------------------------------------------------------


@dataclass
class _Comp:
    x: int
    y: int
    w: int
    h: int
    count: int
    label: int


def _is_outline(c: _Comp, cfg: HitboxConfig) -> bool:
    """A hollow outline: big enough, not a solid blob, with enough outline pixels.

    Small boxes are naturally "fuller" (two nearly coincident faces of strokes ``t`` wide
    cover about ``8 t / s`` of an ``s``-pixel box), so the fill limit grows as boxes shrink.
    """
    if c.w < cfg.min_box_px or c.h < cfg.min_box_px:
        return False
    fill = c.count / float(c.w * c.h)
    max_fill = min(0.92, max(cfg.max_fill, 10.0 * max(cfg.line_px, 1.0) / min(c.w, c.h)))
    if fill > max_fill:
        return False
    return c.count >= cfg.min_outline * (c.w + c.h)


def _text_rows(comps: Sequence[_Comp], text_h: int) -> set[int]:
    """Labels of components that sit in a row of >= 3 glyph-sized neighbours (overlay text)."""
    small = [c for c in comps if c.h <= text_h and c.w <= 2 * text_h]
    small.sort(key=lambda c: (c.y + c.h / 2, c.x))
    flagged: set[int] = set()
    used = [False] * len(small)
    for i, c in enumerate(small):
        if used[i]:
            continue
        cy = c.y + c.h / 2
        row = [j for j, d in enumerate(small) if abs((d.y + d.h / 2) - cy) <= text_h / 3]
        row.sort(key=lambda j: small[j].x)
        # chain components with small horizontal gaps
        chain = [row[0]] if row else []
        best: list[int] = []
        for a, bidx in zip(row, row[1:]):
            gap = small[bidx].x - (small[a].x + small[a].w)
            if gap <= text_h:
                chain.append(bidx)
            else:
                if len(chain) > len(best):
                    best = chain
                chain = [bidx]
        if len(chain) > len(best):
            best = chain
        if len(best) >= 3:
            for j in best:
                flagged.add(small[j].label)
                used[j] = True
    return flagged


def cut_sides(
    comp: np.ndarray,
    origin: tuple[int, int],
    bbox: tuple[int, int, int, int],
    frame_shape: tuple[int, int],
    excluded: np.ndarray | None,
    margin: int,
) -> tuple[str, ...]:
    """Sides along which an outline may continue out of view.

    ``comp`` is the component's bool mask in a crop whose top-left is ``origin`` (x, y);
    ``bbox`` = (x0, y0, x1, y1) in frame pixels. A side is cut when the bbox is within
    ``margin`` of the frame border there, or when the component (grown by ``margin``)
    touches an excluded pixel (``excluded`` = bool mask, True = not observable) near that
    side; contact elsewhere is reported as "interior".
    """
    H, W = frame_shape
    x0, y0, x1, y1 = bbox
    cut: list[str] = []
    if x0 <= margin:
        cut.append("left")
    if y0 <= margin:
        cut.append("top")
    if x1 >= W - margin:
        cut.append("right")
    if y1 >= H - margin:
        cut.append("bottom")
    if excluded is None:
        return tuple(cut)
    ox, oy = origin
    ch, cw = comp.shape
    ex0, ey0 = max(0, ox - margin), max(0, oy - margin)
    ex1, ey1 = min(W, ox + cw + margin), min(H, oy + ch + margin)
    exc = excluded[ey0:ey1, ex0:ex1]
    if not exc.any():
        return tuple(cut)
    grown = np.zeros(exc.shape, np.uint8)
    grown[oy - ey0 : oy - ey0 + ch, ox - ex0 : ox - ex0 + cw] = comp.astype(np.uint8)
    grown = cv2.dilate(grown, np.ones((2 * margin + 1, 2 * margin + 1), np.uint8)) > 0
    contact = grown & exc
    if not contact.any():
        return tuple(cut)
    ys, xs = np.nonzero(contact)
    ys = ys + ey0
    xs = xs + ex0
    found: list[str] = []
    for side, sel in (
        ("left", xs <= x0 + margin),
        ("top", ys <= y0 + margin),
        ("right", xs >= x1 - 1 - margin),
        ("bottom", ys >= y1 - 1 - margin),
    ):
        if sel.any():
            found.append(side)
    if not found:
        found.append("interior")
    for s in found:
        if s not in cut:
            cut.append(s)
    return tuple(cut)


class HitboxExtractor:
    """Extracts white entity wireframes and green dragon-part wireframes from a BGR frame."""

    def __init__(self, config: HitboxConfig | None = None) -> None:
        self.cfg = config or HitboxConfig()

    def extract(
        self,
        bgr: np.ndarray,
        keep: np.ndarray | None = None,
        gui_scale: int | None = None,
        *,
        crosshair: CrosshairGeometry | None = None,
        hitboxes_on: bool | None = None,
    ) -> HitboxScan:
        """Boxes in ``bgr``; ``keep`` (255 = usable) masks overlays, ``crosshair`` the centre strokes.

        A whole white box must show the F3+B pattern itself (red eye line or blue look line).
        A CUT box (frame edge, overlay, gizmo) whose red / blue lines may be out of view is
        kept only when hitboxes are known to be on: ``hitboxes_on=True`` (the body toggled
        F3+B), or another outline in the same frame shows the pattern.
        """
        cfg = self.cfg
        masks = line_masks(bgr, cfg)
        for k in masks:
            masks[k] = apply_mask(masks[k], keep)
        excluded = (keep == 0) if keep is not None else None
        gizmo = None
        if crosshair is not None:
            gizmo = mask_crosshair(masks, crosshair)
            if not gizmo.any():
                gizmo = None
        text_h = cfg.text_height_per_gui * (gui_scale or cfg.default_gui_scale)
        masks["white"] = self._drop_text(masks["white"], text_h)
        t = stroke_limit(bgr.shape[1], cfg)
        boxes, rej = self._white_boxes(masks, excluded, gizmo, t)
        green_excl = excluded if gizmo is None else (gizmo if excluded is None else (excluded | gizmo))
        parts, merged, rej2 = self._green_parts(masks["green"], green_excl, t)
        if cfg.require_pattern and hitboxes_on is not True:
            evidence = bool(parts) or any(b.pattern for b in boxes)
            if not evidence:
                rej += len(boxes)
                boxes = []  # only cut boxes without visible red / blue lines: not enough to say F3+B is on
        return HitboxScan(tuple(boxes), tuple(parts), merged, rej + rej2)

    @staticmethod
    def _drop_text(white: np.ndarray, text_h: int) -> np.ndarray:
        """Remove rows of glyph-sized components (overlay text) BEFORE dilation merges them."""
        if not white.any():
            return white
        n, labels, stats, _ = cv2.connectedComponentsWithStats(white, connectivity=8)
        comps = [_Comp(int(stats[i, 0]), int(stats[i, 1]), int(stats[i, 2]), int(stats[i, 3]), int(stats[i, 4]), i) for i in range(1, n)]
        text = _text_rows(comps, text_h)
        if not text:
            return white
        drop = np.isin(labels, np.fromiter(text, dtype=np.int32))
        out = white.copy()
        out[drop] = 0
        return out

    def _components(self, mask: np.ndarray) -> tuple[np.ndarray, list[_Comp]]:
        kernel = np.ones((3, 3), np.uint8)
        dil = cv2.dilate(mask, kernel, iterations=self.cfg.dilate_iter) if self.cfg.dilate_iter > 0 else mask
        n, labels, stats, _ = cv2.connectedComponentsWithStats(dil, connectivity=8)
        comps = [
            _Comp(int(stats[i, 0]), int(stats[i, 1]), int(stats[i, 2]), int(stats[i, 3]), int(stats[i, 4]), i)
            for i in range(1, n)
        ]
        return labels, comps

    def _eye_line(self, red_sub: np.ndarray, y0: int, width: int) -> float | None:
        """Row of the red eye-height box: the median red row, if red pixels near it span the box."""
        cfg = self.cfg
        if red_sub.sum() < max(3, width // 3):
            return None
        ys, xs = np.nonzero(red_sub)
        med = float(np.median(ys))
        band = np.abs(ys - med) <= cfg.line_px + 1.0
        if not band.any():
            return None
        spread = float(xs[band].max() - xs[band].min() + 1)
        if spread < cfg.eye_line_min_spread * width:
            return None  # a short red stroke (F3 axis gizmo, a red mob texture), not the eye-height box
        return med + y0 + 0.5

    def _white_boxes(
        self, masks: dict[str, np.ndarray], excluded: np.ndarray | None, gizmo: np.ndarray | None = None, stroke: int = 3
    ) -> tuple[list[HitboxBox], int]:
        """White outlines with the F3+B pattern; also returns how many candidates were rejected.

        A candidate must be a hollow outline of long straight strokes and, unless
        ``require_pattern`` is off, carry the red eye-height line (living entities) or blue
        look-line pixels in or right next to it (every entity draws its look line from the eye).
        """
        white, red, blue = masks["white"], masks["red"], masks["blue"]
        H, W = white.shape
        outline = cv2.bitwise_or(cv2.bitwise_or(white, red), blue)
        labels, comps = self._components(outline)
        wr = cv2.bitwise_or(white, red) > 0
        margin = self.cfg.edge_margin_px
        out: list[HitboxBox] = []
        rejected = 0
        for c in comps:
            sub_lab = labels[c.y : c.y + c.h, c.x : c.x + c.w] == c.label
            core = sub_lab & wr[c.y : c.y + c.h, c.x : c.x + c.w]
            if not core.any():
                continue
            ys, xs = np.nonzero(core)
            x0, x1 = int(xs.min()) + c.x, int(xs.max()) + c.x + 1
            y0, y1 = int(ys.min()) + c.y, int(ys.max()) + c.y + 1
            cc = _Comp(x0, y0, x1 - x0, y1 - y0, int(core.sum()), c.label)
            if not _is_outline(cc, self.cfg):
                continue
            core_box = core[y0 - c.y : y1 - c.y, x0 - c.x : x1 - c.x]
            if straight_fraction(core_box, self.cfg, stroke) < self.cfg.min_straight:
                rejected += 1
                continue  # not straight strokes: foliage, petals, glyph remnants
            red_sub = (red[y0:y1, x0:x1] > 0) & sub_lab[y0 - c.y : y1 - c.y, x0 - c.x : x1 - c.x]
            eye_y = self._eye_line(red_sub, y0, cc.w)
            m = 2 * stroke + 1  # the look line starts at the eye, inside the box, and may leave it
            n_blue = int((blue[max(0, y0 - m) : y1 + m, max(0, x0 - m) : x1 + m] > 0).sum())
            blue_any = n_blue >= self.cfg.blue_min_px
            cut = cut_sides(sub_lab, (c.x, c.y), (x0, y0, x1, y1), (H, W), excluded, margin)
            if eye_y is None and gizmo is not None and gizmo[y0:y1, x0:x1].any():
                cut = (*cut, "gizmo")  # the axis gizmo may hide the red eye line: living / not living unknown
            has_pattern = eye_y is not None or blue_any
            if self.cfg.require_pattern and not has_pattern and not cut:
                rejected += 1
                continue  # whole box with no red eye line and no blue look line: not an F3+B entity box
            out.append(
                HitboxBox(
                    bbox=(float(x0), float(y0), float(x1), float(y1)),
                    colour="white",
                    pixel_count=cc.count,
                    fill=cc.count / float(cc.w * cc.h),
                    eye_line_y=eye_y,
                    look_vector=blue_any,
                    line_px=self.cfg.line_px,
                    cut=cut,
                    pattern=has_pattern,
                )
            )
        return out, rejected

    def _green_parts(self, green: np.ndarray, excluded: np.ndarray | None, stroke: int = 3) -> tuple[list[HitboxBox], bool, int]:
        """Green part wireframes, one per connected outline.

        Wireframes are see-through, so the cells of one merged outline cannot be told apart
        from the front and back faces of a single box. A lone outline is therefore reported
        as one part with ``merged=True`` (it may be several parts overlapping on screen), and
        no head is named from it.
        """
        if not green.any():
            return [], False, 0
        H, W = green.shape
        labels, comps = self._components(green)
        margin = self.cfg.edge_margin_px
        parts: list[HitboxBox] = []
        rejected = 0
        for c in comps:
            if c.w < self.cfg.min_box_px or c.h < self.cfg.min_box_px:
                continue
            sub_lab = labels[c.y : c.y + c.h, c.x : c.x + c.w] == c.label
            if straight_fraction(sub_lab & (green[c.y : c.y + c.h, c.x : c.x + c.w] > 0), self.cfg, stroke) < self.cfg.min_straight:
                rejected += 1
                continue  # green foliage edges, not part wireframes
            cut = cut_sides(sub_lab, (c.x, c.y), (c.x, c.y, c.x + c.w, c.y + c.h), (H, W), excluded, margin)
            parts.append(
                HitboxBox(
                    bbox=(float(c.x), float(c.y), float(c.x + c.w), float(c.y + c.h)),
                    colour="green",
                    pixel_count=c.count,
                    fill=c.count / float(c.w * c.h),
                    line_px=self.cfg.line_px,
                    cut=cut,
                )
            )
        return parts, len(parts) == 1, rejected


# --- perspective geometry -----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PerspectiveFit:
    """Projected silhouette of a candidate AABB placed on a box's bearing at the matching range."""

    aspect_lo: float
    aspect_hi: float
    distance: float  # horizontal distance to the AABB centre (blocks)
    eye_ratio: float | None  # (bottom row - eye row) / height of the projection, when an eye height is given


def _project_box(
    camera: CameraModel,
    basis: tuple[np.ndarray, np.ndarray],
    centre: np.ndarray,
    width: float,
    height: float,
    eye_height: float | None,
) -> tuple[float, float, float, float | None] | None:
    """(pixel width, pixel height, bottom row, eye row) of an AABB centred at ``centre`` (eye at origin)."""
    rot, offs = basis
    cam = (centre[None, :] + offs * np.array([width, height, width])[None, :]) @ rot.T
    z = cam[:, 2]
    if (z <= NEAR_PLANE).any():
        return None
    f = camera.focal_px
    u = f * cam[:, 0] / z
    v = f * cam[:, 1] / z
    pw, ph = float(u.max() - u.min()), float(v.max() - v.min())
    eye_v = None
    if eye_height is not None:
        ring = centre[None, :] + np.array([[sx * width / 2, eye_height - height / 2, sz * width / 2] for sx in (-1, 1) for sz in (-1, 1)])
        rc = ring @ rot.T
        if (rc[:, 2] <= NEAR_PLANE).any():
            return None
        eye_v = float((f * rc[:, 1] / rc[:, 2]).mean())
    return pw, ph, float(v.max()), eye_v


_CORNERS = np.array([[sx, sy, sz] for sx in (-0.5, 0.5) for sy in (-0.5, 0.5) for sz in (-0.5, 0.5)], dtype=np.float64)


def perspective_fit(
    camera: CameraModel,
    u: float,
    v: float,
    obs_height_px: float,
    facing: Facing | None,
    width: float,
    height: float,
    eye_height: float | None = None,
    *,
    azimuths: Sequence[float] = (0.0, 15.0, 30.0, 45.0),
    iters: int = 5,
) -> PerspectiveFit | None:
    """Place a ``width`` x ``height`` x ``width`` AABB on the ray through (u, v) so its projected
    height matches ``obs_height_px`` (fixed-point iteration on the range) and report the
    projected aspect band and distance.

    With the camera facing known the box's world-axis orientation relative to the view is
    exact; otherwise the camera yaw is sampled over ``azimuths`` (a level camera is then
    assumed, as for every bearing without a pitch). None when the box would cross the near
    plane or the inputs are degenerate.
    """
    if obs_height_px <= 1.0 or width <= 0 or height <= 0:
        return None
    cams = [facing] if facing is not None else [Facing(float(a), 0.0) for a in azimuths]
    aspects: list[float] = []
    dists: list[float] = []
    ratios: list[float] = []
    for cf in cams:
        fwd, right, up = camera_basis(cf)
        rot = np.array([right, (-up[0], -up[1], -up[2]), fwd], dtype=np.float64)
        d = np.array(camera.ray(u, v, cf), dtype=np.float64)
        r = max(height * camera.focal_px / obs_height_px, 0.5)
        res = None
        for _ in range(max(1, iters)):
            res = _project_box(camera, (rot, _CORNERS), d * r, width, height, eye_height)
            if res is None or res[1] <= 1e-6:
                res = None
                break
            r = r * res[1] / obs_height_px
        if res is None:
            continue
        res = _project_box(camera, (rot, _CORNERS), d * r, width, height, eye_height)
        if res is None:
            continue
        pw, ph, vb, ve = res
        aspects.append(ph / max(pw, 1e-6))
        dists.append(r * math.hypot(float(d[0]), float(d[2])))
        if ve is not None and ph > 0:
            ratios.append((vb - ve) / ph)
    if not aspects:
        return None
    return PerspectiveFit(
        aspect_lo=min(aspects),
        aspect_hi=max(aspects),
        distance=float(np.mean(dists)),
        eye_ratio=float(np.mean(ratios)) if ratios else None,
    )


# --- classification ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HitboxCandidate:
    """An entity the classifier may name in this context (its sizes come from facts)."""

    entity: str
    living: bool | None = None  # living entities draw a red eye-height line


@dataclass(frozen=True)
class HitboxClass:
    cls: str
    entity: str | None
    confidence: float
    ambiguous: bool
    height_blocks: float | None
    width_blocks: float | None
    matches: tuple[str, ...] = ()
    distance: float | None = None  # from the perspective fit of the (unique) dimensions


def aspect_range(width: float, height: float, elevation_deg: float, tol: float) -> tuple[float, float]:
    """Orthographic aspect band of a ``width``-square, ``height``-tall box seen at an elevation.

    Used only when no camera model is available (FOV unknown); with a camera,
    :func:`perspective_fit` gives the exact projected band. Silhouette width ``W`` in
    [w, w*sqrt(2)] with yaw, silhouette height ``h cos e + W sin|e|`` (the top or bottom
    face shows), so aspect in ``[h cos e / (w sqrt 2) + sin|e|, h cos e / w + sin|e|]``,
    widened by ``tol``. Too tight under perspective at near range and steep views.
    """
    e = math.radians(abs(elevation_deg))
    lo = height * math.cos(e) / (width * math.sqrt(2.0)) + math.sin(e)
    hi = height * math.cos(e) / width + math.sin(e)
    return lo * (1.0 - tol), hi * (1.0 + tol)


class HitboxClassifier:
    """Names a wireframe by projected aspect (and eye line) against fact-sourced entity sizes."""

    def __init__(self, sizes: EntitySizeTable, config: HitboxConfig | None = None) -> None:
        self.sizes = sizes
        self.cfg = config or HitboxConfig()

    def classify(
        self,
        box: HitboxBox,
        candidates: Iterable[HitboxCandidate],
        elevation_deg: float,
        *,
        camera: CameraModel | None = None,
        facing: Facing | None = None,
    ) -> HitboxClass:
        """Class of an UNCUT box. ``camera`` enables the perspective band and the distance."""
        cfg = self.cfg
        living = box.eye_line_y is not None
        hits: list[tuple[str, float, float, float, float | None]] = []  # entity, score, w, h, distance
        g = box.geom
        u, v = (g[0] + g[2]) / 2.0, (g[1] + g[3]) / 2.0
        px_err = cfg.aspect_px_err / max(box.width, 1.0) + cfg.aspect_px_err / max(box.height, 1.0)
        for cand in candidates:
            sz = self.sizes.size(cand.entity)
            if not sz.complete:
                continue
            w, h = float(sz.width), float(sz.height)  # type: ignore[arg-type]
            if cand.living is not None and cand.living != living:
                continue
            fit = None
            if camera is not None:
                fit = perspective_fit(
                    camera, u, v, box.height, facing, w, h, sz.eye_height if living else None,
                    azimuths=cfg.persp_azimuths, iters=cfg.persp_iters,
                )
            if fit is not None:
                lo = fit.aspect_lo * (1.0 - cfg.aspect_tol - px_err)
                hi = fit.aspect_hi * (1.0 + cfg.aspect_tol + px_err)
            else:
                lo, hi = aspect_range(w, h, elevation_deg, cfg.aspect_tol)
            if not lo <= box.aspect <= hi:
                continue
            if living and sz.eye_height is not None and box.height > 0:
                ratio_obs = (g[3] - box.eye_line_y) / box.height  # type: ignore[operator]
                pred = fit.eye_ratio if fit is not None and fit.eye_ratio is not None else sz.eye_height / h
                if abs(ratio_obs - pred) > cfg.eye_ratio_tol:
                    continue
            mid = (lo + hi) / 2.0
            half = max((hi - lo) / 2.0, 1e-6)
            score = 1.0 - min(1.0, abs(box.aspect - mid) / half) * 0.5
            hits.append((sz.name, score, w, h, fit.distance if fit is not None else None))
        if not hits:
            return HitboxClass("hitbox.entity", None, 0.4, ambiguous=False, height_blocks=None, width_blocks=None)
        dims = {(w, h) for _, _, w, h, _ in hits}
        names = tuple(sorted({n for n, _, _, _, _ in hits}))
        if len(names) > 1:
            # Several entities fit. Same dims still give a distance; the name stays unknown.
            if len(dims) == 1:
                w, h = next(iter(dims))
                return HitboxClass("hitbox.entity", None, 0.5, True, h, w, names, hits[0][4])
            return HitboxClass("hitbox.entity", None, 0.4, True, None, None, names)
        name, score, w, h, dist = max(hits, key=lambda t: t[1])
        return HitboxClass(f"entity.minecraft.{name}", name, min(0.9, 0.55 + 0.35 * score), False, h, w, names, dist)


# --- detections ------------------------------------------------------------------------------------------


@dataclass
class HitboxDetections:
    entities: list[Detection] = field(default_factory=list)
    heads: list[Detection] = field(default_factory=list)
    dragon: list[Detection] = field(default_factory=list)
    flat: list[Detection] = field(default_factory=list)
    gaze: list[Detection] = field(default_factory=list)
    classes: dict[int, HitboxClass] = field(default_factory=dict)  # index into scan.boxes -> class

    def all(self) -> list[Detection]:
        return [*self.entities, *self.heads, *self.gaze, *self.dragon, *self.flat]


def box_distance(
    camera: CameraModel, box: HitboxBox, facing: Facing | None, height: float, width: float | None, elevation_deg: float
) -> float | None:
    """Horizontal distance from the angular height of a box (face-corrected approximation).

    Prefer :func:`perspective_fit`, which the classifier uses; this closed form remains for
    callers without candidate dimensions in a fit.
    """
    h_eff = height
    if width is not None:
        h_eff = height * math.cos(math.radians(elevation_deg)) + width * (1 + math.sqrt(2)) / 2 * abs(
            math.sin(math.radians(elevation_deg))
        )
        h_eff = h_eff / max(math.cos(math.radians(elevation_deg)), 1e-3)
    g = box.geom
    return camera.distance_from_vertical_extent(box.center[0], g[1], g[3], h_eff, facing)


def _clip(b: tuple[float, float, float, float], frame_size: tuple[int, int] | None) -> tuple[float, float, float, float]:
    if frame_size is None:
        return b
    w, h = frame_size
    return max(0.0, b[0]), max(0.0, b[1]), min(float(w), b[2]), min(float(h), b[3])


def gaze_region(
    box: HitboxBox,
    camera: CameraModel | None,
    facing: Facing | None,
    distance: float | None,
    sizes: EntitySizeTable,
    cfg: HitboxConfig,
    *,
    confidence: float,
    possible: bool,
    frame_size: tuple[int, int] | None = None,
) -> Detection | None:
    """The screen region in which a crosshair would provoke this enderman (``hitbox.gaze_cone.enderman``).

    Centre: the enderman's eye (box centre column, red eye-line row; the top of the visible
    box when the eye line is not visible). Half-angle: ``acos(1 - k / d)`` with ``k`` the
    fact ``enderman.stare_tolerance`` and ``d`` the eye-to-eye distance (from the box's
    horizontal distance and the eye ray's elevation). Unknown ``d``: the cone at
    ``gaze_min_distance_blocks`` (larger), plus the whole box widened by its width, tag
    ``gaze_cone_unknown_distance``. Unknown ``k``: the widened box only, tag
    ``gaze_cone_unknown_tolerance``. Beyond the provoke range fact no region is emitted.
    """
    k = sizes.stare_tolerance()
    rng = sizes.stare_range()
    if distance is not None and rng is not None and distance * (1.0 - cfg.aspect_tol) > rng:
        return None
    ex = box.center[0]
    ey = box.eye_line_y if box.eye_line_y is not None else box.bbox[1]
    tags: list[str] = [HITBOX_TAG, "gaze_cone"]
    if possible:
        tags.append("possible_enderman")
    theta: float | None = None
    d3 = None
    if distance is not None and camera is not None:
        off = camera.pixel_to_offsets(ex, ey, facing)
        wp = off.world_pitch if off.world_pitch is not None else off.pitch_offset_deg
        d3 = distance / max(math.cos(math.radians(wp)), 1e-3)
    if k is None:
        tags.append("gaze_cone_unknown_tolerance")
    else:
        d_use = d3 if d3 is not None else cfg.gaze_min_distance_blocks
        if d3 is None:
            tags.append("gaze_cone_unknown_distance")
        c = 1.0 - k / max(d_use, 1e-6)
        theta = math.pi if c <= -1.0 else math.acos(max(-1.0, min(1.0, c)))
    m = cfg.gaze_margin_px
    regions: list[tuple[float, float, float, float]] = []
    if theta is not None and camera is not None:
        r_px = camera.focal_px * math.tan(min(theta, math.radians(89.0)))
        regions.append((ex - r_px - m, ey - r_px - m, ex + r_px + m, ey + r_px + m))
    if theta is None or d3 is None or camera is None:
        x0, y0, x1, y1 = box.bbox
        bw = x1 - x0
        regions.append((x0 - bw - m, y0 - bw - m, x1 + bw + m, y1 + m))
    bb = (min(r[0] for r in regions), min(r[1] for r in regions), max(r[2] for r in regions), max(r[3] for r in regions))
    return make_detection(GAZE_CLS, _clip(bb, frame_size), camera, facing, confidence=confidence, distance=distance, tags=tuple(tags), point=(ex, ey))


def _below_horizon(camera: CameraModel | None, facing: Facing | None, u: float, v: float) -> bool | None:
    if camera is None or facing is None:
        return None
    off = camera.pixel_to_offsets(u, v, facing)
    return off.world_pitch is not None and off.world_pitch > 0.0


def hitbox_detections(
    scan: HitboxScan,
    classifier: HitboxClassifier,
    candidates: Sequence[HitboxCandidate],
    camera: CameraModel | None,
    facing: Facing | None,
    *,
    flat_cls: str | None = None,
    eye_height: float | None = None,
    frame_size: tuple[int, int] | None = None,
) -> HitboxDetections:
    """Turn a scan into Detections (entities, head regions, gaze regions, dragon, flat clouds).

    ``eye_height`` is the camera height above the feet for flat-cloud ground distances (use
    the conservative value: the sneaking height when sneaking may be on).
    """
    out = HitboxDetections()
    cfg = classifier.cfg
    if frame_size is None and camera is not None:
        frame_size = (camera.width, camera.height)
    enderman_possible = any(c.entity == "enderman" for c in candidates)
    for i, box in enumerate(scan.boxes):
        elev = 0.0
        if camera is not None:
            off = camera.pixel_to_offsets(box.center[0], box.center[1], facing)
            wp = off.world_pitch if off.world_pitch is not None else off.pitch_offset_deg
            elev = -wp
        living = box.eye_line_y is not None
        cut_near = bool({"bottom", "left", "right"} & set(box.cut))
        is_flat = box.aspect < cfg.flat_aspect_max
        if not is_flat and flat_cls is not None and cut_near and not living and box.aspect < cfg.flat_truncated_aspect_max:
            # standing in or next to a cloud: only its far part is in view, cut by the frame
            is_flat = bool(_below_horizon(camera, facing, box.center[0], box.bbox[1]))
        if is_flat:
            if flat_cls is not None:
                tags = [HITBOX_TAG]
                dist: float | None = None
                conf = 0.5
                if cut_near:
                    dist = 0.0  # lower bound: the cloud continues out of view, possibly up to the player
                    tags += [TRUNCATED_TAG, "truncated_near"]
                    conf = 0.45
                elif camera is not None and eye_height is not None:
                    dist = camera.ground_distance(box.center[0], box.bbox[3], facing, eye_height)
                out.flat.append(
                    make_detection(
                        flat_cls, box.bbox, camera, facing, confidence=conf, distance=dist,
                        tags=tuple(tags), point=(box.center[0], box.bbox[3]),
                    )
                )
            continue
        contains_dragon = any(box.contains(p, slack=4.0) for p in scan.dragon_parts)
        tags = [HITBOX_TAG]
        if living:
            tags.append("living")
        if box.truncated:
            tags.append(TRUNCATED_TAG)
            if contains_dragon:
                out.dragon.append(
                    make_detection("entity.minecraft.ender_dragon", box.bbox, camera, facing, confidence=0.6, tags=tuple(tags))
                )
                continue
            out.entities.append(make_detection("hitbox.entity", box.bbox, camera, facing, confidence=0.35, tags=tuple(tags)))
            if enderman_possible and (living or "top" in box.cut):
                gz = gaze_region(box, camera, facing, None, classifier.sizes, cfg, confidence=0.35, possible=True, frame_size=frame_size)
                if gz is not None:
                    out.gaze.append(gz)
            continue
        hc = classifier.classify(box, candidates, elev, camera=camera, facing=facing)
        out.classes[i] = hc
        dist = hc.distance if camera is not None else None
        if hc.ambiguous:
            tags.append("ambiguous")
        if contains_dragon:
            out.dragon.append(
                make_detection("entity.minecraft.ender_dragon", box.bbox, camera, facing, confidence=0.75, tags=tuple(tags))
            )
            continue
        out.entities.append(make_detection(hc.cls, box.bbox, camera, facing, confidence=hc.confidence, distance=dist, tags=tuple(tags)))
        if living:
            top = box.bbox[1]
            head_bottom = min(box.bbox[3], box.eye_line_y + (box.eye_line_y - top) * 0.5 + 1.0)  # type: ignore[operator]
            head_cls = f"hitbox.head.{hc.entity}" if hc.entity else "hitbox.head"
            out.heads.append(
                make_detection(
                    head_cls, (box.bbox[0], top, box.bbox[2], head_bottom), camera, facing,
                    confidence=hc.confidence * 0.9, distance=dist, tags=(HITBOX_TAG,),
                    point=(box.center[0], box.eye_line_y),  # type: ignore[arg-type]
                )
            )
            is_ender = hc.entity == "enderman"
            maybe_ender = hc.entity is None and enderman_possible and ("enderman" in hc.matches or not hc.matches)
            if is_ender or maybe_ender:
                gz = gaze_region(
                    box, camera, facing, dist if is_ender else None, classifier.sizes, cfg,
                    confidence=hc.confidence, possible=not is_ender, frame_size=frame_size,
                )
                if gz is not None:
                    out.gaze.append(gz)
    out.dragon.extend(dragon_part_detections(scan, classifier.sizes, camera, facing, cfg))
    return out


def _gap(a: HitboxBox, b: HitboxBox) -> float:
    ax0, ay0, ax1, ay1 = a.bbox
    bx0, by0, bx1, by1 = b.bbox
    dx = max(0.0, max(ax0, bx0) - min(ax1, bx1))
    dy = max(0.0, max(ay0, by0) - min(ay1, by1))
    return math.hypot(dx, dy)


def dragon_part_detections(
    scan: HitboxScan,
    sizes: EntitySizeTable,
    camera: CameraModel | None,
    facing: Facing | None,
    cfg: HitboxConfig | None = None,
) -> list[Detection]:
    """Green part boxes plus a head hypothesis checked against a neck (sizes from facts).

    A whole (uncut), square-ish part ``c`` is a head candidate when another whole part
    ``n`` lies within ``neck_gap_mult`` neck sizes of it on screen, the distance implied
    by ``n`` as a NECK is consistent with the distance implied by ``c`` as a HEAD (ratio in
    ``[1/(1+t), 1+t]``), and the two implied 3D centres are attached (within
    ``neck_max_sep_mult`` x the mean of their widths plus the distance error). Heads and
    necks are paired one-to-one, closest in 3D first. The head is named only when exactly
    one candidate is paired; it carries ``head_hypothesis`` and the head-implied distance.

    In 1.16.1 the head box sits at the front of the neck box, so from most views their
    outlines overlap and merge into one green component: then no head is named at all. Without a camera or the
    ``dragon.part_sizes`` fact no head is named.
    """
    cfg = cfg or HitboxConfig()
    parts = list(scan.dragon_parts)
    dets: list[Detection] = []
    for p in parts:
        tags = (HITBOX_TAG, TRUNCATED_TAG) if p.truncated else (HITBOX_TAG,)
        dets.append(make_detection("hitbox.dragon.part", p.bbox, camera, facing, confidence=0.6, tags=tags))
    if len(parts) < max(2, cfg.min_dragon_parts) or scan.dragon_parts_merged or camera is None:
        return dets
    hs = sizes.dragon_part("head")
    ns = sizes.dragon_part("neck")
    if hs is None or ns is None:
        return dets
    whole = [p for p in parts if not p.truncated and 0.5 <= p.aspect <= 2.0]

    def implied(p: HitboxBox, h_blocks: float) -> float | None:
        g = p.geom
        return camera.distance_from_vertical_extent(p.center[0], g[1], g[3], h_blocks, facing)

    t = cfg.neck_distance_tol

    def centre3d(p: HitboxBox, d: float) -> tuple[float, float, float]:
        ray = camera.ray(p.center[0], p.center[1], facing)
        k = d / max(math.hypot(ray[0], ray[2]), 1e-6)
        return ray[0] * k, ray[1] * k, ray[2] * k

    max_sep_base = cfg.neck_max_sep_mult * (hs[0] + ns[0]) / 2.0
    pairs: list[tuple[float, int, int, float]] = []  # (3D separation, head idx, neck idx, head distance)
    for i, c in enumerate(whole):
        d_head = implied(c, hs[1])
        if d_head is None:
            continue
        for j, n in enumerate(whole):
            if j == i:
                continue
            d_neck = implied(n, ns[1])
            if d_neck is None:
                continue
            ratio = d_neck / d_head
            if not 1.0 / (1.0 + t) <= ratio <= 1.0 + t:
                continue
            if _gap(c, n) > cfg.neck_gap_mult * max(n.width, n.height):
                continue
            sep = math.dist(centre3d(c, d_head), centre3d(n, d_neck))
            if sep > max_sep_base + cfg.neck_distance_rel_err * max(d_head, d_neck):
                continue  # not attached in 3D (a far tail next to the neck on screen)
            pairs.append((sep, i, j, d_head))
    # one neck per head and one head per neck, closest in 3D first
    accepted: list[tuple[HitboxBox, float]] = []
    used_h: set[int] = set()
    used_n: set[int] = set()
    for sep, i, j, d_head in sorted(pairs):
        if i in used_h or j in used_n or i in used_n or j in used_h:
            continue
        used_h.add(i)
        used_n.add(j)
        accepted.append((whole[i], d_head))
    if len(accepted) != 1:
        return dets  # none, or several head-like parts: no basis for naming one
    head, dist = accepted[0]
    tags = (HITBOX_TAG, "head_hypothesis", "neck_checked")
    dets.append(make_detection("hitbox.dragon.head", head.bbox, camera, facing, confidence=0.55, distance=dist, tags=tags))
    return dets
