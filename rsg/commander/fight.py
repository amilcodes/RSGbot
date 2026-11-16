"""``fight``: one mob in a closed per-tick loop, aimed from pixels (the body primitive behind the lean ``fight``).

The model names the mob (a point of image 0, or the crosshair) and the style; code does what a player does every
tick (the user 2026-10-18: "our agent should essentially be able to smoothly fight a mob"; research in the
conversation: TAS input per tick, mineflayer-pvp's 20 Hz loop, ROCKET-1's segment-and-track):

1. a fresh capture; the tracker (SAM 2.1-tiny, re-seeded with the last box and aim point) finds the mob;
2. the camera turns onto its upper body (free in lockstep: the mod turns on the render thread);
3. the distance comes from the box height (a mob ~1.9 blocks tall, the frame's vertical FOV);
4. out of reach: walk in (shield up in the shield style); in reach, weapon charged, aim on it: one swing;
   otherwise hold the shield; two ticks per step;
5. stop: the mob is gone (dead or out of view) for two looks in a row, health at ``flee_hp`` or lower, hit while F3
   names nothing under the crosshair (the box is on something else), the cap.

In lockstep (rsg/live/lockstep.py) every read, the tracker and every turn cost no game time: a fight costs the
ticks it walks, swings and blocks. Without lockstep it still works, with the world running during the reads.
"""

from __future__ import annotations

import asyncio
import math
import os
import threading
from dataclasses import dataclass, field
from typing import Any, Protocol

import numpy as np

MOB_HEIGHT = 1.9  # zombie / skeleton / creeper are 1.7-2.0 blocks: the box height gives the distance
REACH = 2.9  # survival melee reach is 3 blocks from the eye; a little inside it
CLOSE = 1.6  # nearer than this: back off a step (a zombie pushing in spoils the aim)
HURT_RECENT_TICKS = 20  # a box nearer than CLOSE with F3 naming nothing walks in, unless hit within this many ticks
STEP_TICKS = 2
POINT_BLANK = 2.5  # the track dropped this close: the mob is still right in front, keep swinging ahead
BLIND_LOOKS = 20  # for up to this many looks (~40 ticks: three sword swings) before the fight calls it gone
SHIELD_NEAR = 4.0  # raise the shield only this close: blocking slows walking to a fifth, and a skeleton backs off faster
MAX_CHASE = 20.0  # farther than this the 'mob' is not worth chasing (or the track slid onto something far away)
STALL_TICKS = 60  # walking in this long without getting a block closer: it is keeping away (kiting)
JUMP_BLOCKS = 3.0  # a distance change this large between two looks is another object, not the mob
AIM_TOL_DEG = 3.0  # the aim point this close to the crosshair counts as on the mob
LOST_LOOKS = 4  # looks in a row without the mob before the fight ends (a knocked-back mob is found again)

# full-strength cooldown in ticks (1.16.1: 20 / attack speed): swords 1.6/s, axes 0.8-1.0/s, the hand 4/s
# where the track is in the world (the F3 pose, the pixel's direction, the distance estimate) must be somewhere the mob
# can have got to: the track that reached the trees overhead (live 2026-10-19 pilot bench) or another object across the
# field is not the mob, whatever its colours say
EYE = 1.62
CLIMB_PER_TICK = 0.2  # a mob rises or falls at most this fast (a jump: ~1.25 blocks in 6 ticks)
RUN_PER_TICK = 0.45  # a mob covers at most this much ground per tick, knockback included
WORLD_SLACK = 1.2  # blocks of estimate noise, plus a share of the distance (the box-size distance is +-30%)
LOW_MOB_BLOCKS = 0.75
"""Walking in at a mob whose feet are this far below the player's is walking toward a drop: the walk-in is crouched, and a
crouched player on the ground never steps off an edge (live 2026-10-22: a fight walked 2.7 blocks toward a magma cube on
the basalt below and off a crevice edge, a 24-block fall)."""
HEIGHT_RANGE = 3.0  # a mob fought in melee stays within this many blocks of the height it started at
# every in-reach swing at a mob lands (one swing per charge is slower than its 10-tick hurt immunity): swings that show
# neither a hurt flash nor knockback are hitting something else
NO_HIT_SWINGS = 4
HELD_SWINGS = 8  # charged swings in a row held back (no entity under the crosshair): the fight hands back and says why
# hit this many times while F3 named no entity under the crosshair for OFF_MOB_TICKS or more: the box is on something
# else (live 2026-10-23 FULL_rsg_village i2: in a pit the box settled on the wall, the camera stayed on stone for ~56
# ticks with the shield up while the zombie hit the player from the side, 12 -> 4; dead while sheltering after)
OFF_MOB_HITS = 2
OFF_MOB_TICKS = 10


def cover_between(s: Any, dist: float | None) -> str | None:
    """The block F3's crosshair ray hits when it is nearer than the mob (the game targets an entity only before the first
    block on the ray, and a click would hit the block): its id and distance, else None."""
    tb, pos = getattr(s, "targeted_block", None), getattr(s, "position", None)
    if tb is None or pos is None or dist is None:
        return None
    bd = math.dist((pos.x, pos.y + EYE, pos.z), (tb.x + 0.5, tb.y + 0.5, tb.z + 0.5))
    if bd < dist - 0.3:
        bid = str(getattr(s, "targeted_block_id", "") or "a block").removeprefix("minecraft:")
        return f"{bid} {bd:.1f} blocks away"
    return None
KNOCKBACK_BLOCKS = 0.3

COOLDOWN = (("_sword", 13), ("_axe", 25), ("trident", 18), ("_pickaxe", 17), ("_shovel", 20), ("_hoe", 20))


def cooldown_ticks(item: str | None) -> int:
    name = (item or "").lower()
    for suffix, ticks in COOLDOWN:
        if name.endswith(suffix) or suffix.strip("_") in name.split(":")[-1].split("_"):
            return ticks
    return 5  # the hand and other items: 4 attacks per second


@dataclass
class Track:
    """The tracked mob on one frame (frame pixels)."""

    box: tuple[float, float, float, float]  # x0, y0, x1, y1
    area: float
    score: float
    mask: Any = field(default=None, repr=False, compare=False)  # the tracker-resolution mask it came from

    @property
    def height(self) -> float:
        return self.box[3] - self.box[1]

    @property
    def aim_point(self) -> tuple[float, float]:
        """Upper body: a third of the way down the box (the head and chest; a swing there lands). A box wider than
        tall (a spider) at its centre: its hitbox is low, the top third is the back edge."""
        x0, y0, x1, y1 = self.box
        frac = 0.5 if (x1 - x0) > (y1 - y0) else 0.33
        return (x0 + x1) / 2.0, y0 + frac * (y1 - y0)

    def touches_edge(self, w: int, h: int, margin: float = 2.0) -> bool:
        x0, y0, x1, y1 = self.box
        return x0 <= margin or y0 <= margin or x1 >= w - margin or y1 >= h - margin


MOB_WIDTH = 1.4  # a spider: wider than tall (its box width gives the distance)


# 1.16.1 entity sizes (width, height in blocks): a known mob's box gives its distance at its real size (a cow is 1.4 tall,
# a pig 0.9: the zombie default made them look farther than they were). The fight learns the type from F3's "Targeted
# Entity" or the pilot's mob=. Flyers are not held to the ground-mob limits of the world check.
MOB_DIMS: dict[str, tuple[float, float]] = {
    "zombie": (0.6, 1.95), "husk": (0.6, 1.95), "drowned": (0.6, 1.95), "zombie_villager": (0.6, 1.95), "witch": (0.6, 1.95),
    "skeleton": (0.6, 1.99), "stray": (0.6, 1.99), "wither_skeleton": (0.7, 2.4), "creeper": (0.6, 1.7), "enderman": (0.6, 2.9),
    "spider": (1.4, 0.9), "cave_spider": (0.7, 0.5), "blaze": (0.6, 1.8), "piglin": (0.6, 1.95), "zombified_piglin": (0.6, 1.95),
    "hoglin": (1.3965, 1.4), "magma_cube": (2.04, 2.04), "slime": (2.04, 2.04), "ghast": (4.0, 4.0), "phantom": (0.9, 0.5),
    "cow": (0.9, 1.4), "mooshroom": (0.9, 1.4), "pig": (0.9, 0.9), "sheep": (0.9, 1.3), "chicken": (0.4, 0.7), "rabbit": (0.4, 0.5),
}
FLYERS = frozenset({"blaze", "ghast", "phantom", "bat"})
RANGED = frozenset({"skeleton", "stray", "blaze", "pillager", "witch", "ghast"})
"""Mobs that shoot: the shield stays up while walking in at any distance (lowered only for the swing). Live 2026-10-22
(attempt 193017): a skeleton ~5 blocks off, beyond SHIELD_NEAR, shot the player 6 -> 2 while the fight walked in with
the shield down from a pillar top it could not step off."""
WALK_STUCK_LOOKS = 3
"""Looks in a row with the walk-in key held and the feet moving under 0.05 blocks: the walk is going nowhere (an edge,
a fence, a wall), so the fight stops walking and holds the shield up instead."""
FLYER_CLIMB_PER_TICK = 0.5
FLYER_WAIT_PITCH = 35.0  # a flyer this far above the view's level is waited for, not walked under
# a ground mob's upper body in melee is at most this far above the view's level (a zombie a block up a ledge, a block
# away: ~34 degrees); with F3 naming nothing the aim does not turn higher (live 2026-10-23 RSGX-23: the red hurt flash
# of a zombie beside an acacia house moved the box onto the orange roof, the camera followed it up to -50 / -57 while
# the zombie hit from below: 8-18 swings held back, 20 -> 3 in three fights)
WALKER_UP_DEG = 40.0
CLIMBERS = frozenset({"spider", "cave_spider", "enderman"})  # a wall climber, or a head far above the view's level


CLICK_PLANTS = frozenset({
    "grass", "tall_grass", "fern", "large_fern", "dead_bush", "dandelion", "poppy", "blue_orchid", "allium", "azure_bluet",
    "oxeye_daisy", "cornflower", "lily_of_the_valley", "wither_rose", "sunflower", "lilac", "rose_bush", "peony",
    "crimson_roots", "warped_roots", "nether_sprouts", "crimson_fungus", "warped_fungus", "brown_mushroom", "red_mushroom",
})
"""Plants a single click breaks at once. In 1.16 the crosshair ray stops at their outline, so one standing in front of
a mob catches the click: F3 names the plant, not the mob (live 2026-10-23 FULL_rsg_village: two hits at a cow refused,
the crosshair on tall grass in front of it)."""
BLOCK_REACH = 4.5  # survival block reach from the eye


def plant_in_way(s: Any, reach: float = BLOCK_REACH) -> str | None:
    """F3's targeted block when it is a plant a click breaks at once (:data:`CLICK_PLANTS`, tulips) within reach of the
    eye, else None (F3's targeted-block line reaches 20 blocks; a click only 4.5)."""
    bid, tb, pos = getattr(s, "targeted_block_id", None), getattr(s, "targeted_block", None), getattr(s, "position", None)
    if not bid or tb is None or pos is None:
        return None
    name = str(bid).removeprefix("minecraft:")
    if name not in CLICK_PLANTS and not name.endswith("_tulip"):
        return None
    eye = (pos.x, pos.y + 1.62, pos.z)
    if math.dist(eye, (tb.x + 0.5, tb.y + 0.5, tb.z + 0.5)) > reach:
        return None
    return name


def mob_kind(name: str | None) -> str | None:
    """``minecraft:blaze`` / ``blaze`` -> ``blaze`` when its size is known, else None."""
    k = str(name or "").strip().lower().removeprefix("minecraft:")
    return k if k in MOB_DIMS else None


def distance_blocks(track: Track, frame_h: int, vfov_deg: float, mob_h: float = MOB_HEIGHT, mob_w: float | None = None) -> float | None:
    """Distance from the box height: the view spans 2 d tan(vfov/2) blocks vertically at distance d. A box wider than
    tall is measured by its width instead (square pixels: the same scale on both axes) when the mob is wider than tall
    (a spider: the default when the mob is unknown); a known taller-than-wide mob seen side-on (a cow) keeps its height."""
    if track.height <= 1.0 or frame_h <= 0:
        return None
    width = track.box[2] - track.box[0]
    wide = MOB_WIDTH if mob_w is None else mob_w
    by_width = width > track.height and (mob_w is None or mob_w >= mob_h)
    span = (wide * frame_h / width) if by_width else (mob_h * frame_h / track.height)
    return span / (2.0 * math.tan(math.radians(vfov_deg) / 2.0))


def track_from_mask(mask: np.ndarray, score: float) -> Track | None:
    ys, xs = np.nonzero(mask)
    if xs.size == 0:
        return None
    return Track((float(xs.min()), float(ys.min()), float(xs.max()) + 1.0, float(ys.max()) + 1.0), float(xs.size), float(score))


class MobTracker(Protocol):
    def start(self, rgb: np.ndarray, xy: tuple[float, float], box: tuple[float, float, float, float] | None = None) -> Track | None: ...

    def update(self, rgb: np.ndarray) -> Track | None: ...


def _iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Intersection over union of two (x0, y0, x1, y1) boxes."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


class SamTracker:
    """SAM 2.1-tiny on a downscaled frame. Each frame is embedded once and prompted several ways (the last box grown,
    points at and around the last aim point); each mask is cut to its main connected piece (particles and the hurt
    flash's sparks split off) and the candidate most like the last track (size, place, shape) wins.

    Live 2026-10-18 (BENCH_fight_zombie): one box prompt per look let the mask balloon over hit particles to the
    frame's height (distance read 0.9 blocks) and lost the zombie on its knockback; SAM's own score was no guide
    (the whole zombie scored 0.04, its head 0.38)."""

    def __init__(self, segment: Any = None, *, scale: float = 0.25, width: int | None = 768, min_score: float = 0.02, grow: float = 0.35, max_share: float = 0.15) -> None:
        self._segment = segment  # tests: (rgb, xy, box=) -> (mask, score); None: SAM 2 itself, loaded on first use
        self._predictor: Any = None
        self.scale = scale
        self.width = width  # resize every frame to this width (overrides scale)
        self.min_score = min_score
        self.grow = grow
        self.max_share = max_share
        self.last: Track | None = None
        self.misses = 0  # looks in a row without the mob (the search around the last place widens)
        self.start_aspect: float | None = None  # height / width of the first track
        self.hist: np.ndarray | None = None  # the mob's hue / saturation histogram (finding it again)
        self.reacquired = 0
        # one SAM user at a time: the background warm-up and a fight's first look loading it in two threads raced in
        # torch's script registry (live 2026-10-18: KeyError('__torch__.torch.nn.functional.interpolate'))
        self._lock = threading.Lock()

    # -- SAM ---------------------------------------------------------------------------------------------------
    def _embed(self, small: np.ndarray) -> None:
        if self._segment is not None:
            self._image = small
            return
        import torch

        if self._predictor is None:
            from rsg.policy_rocket.loader import build_sam2_predictor

            self._predictor, _report = build_sam2_predictor()
        with torch.inference_mode():
            self._predictor.set_image(small)

    def _prompt(self, xy: tuple[float, float] | None, box: tuple[float, float, float, float] | None) -> list[tuple[np.ndarray, float]]:
        """SAM's masks for one prompt on the embedded frame: three for a point alone, one for a box."""
        if self._segment is not None:
            m, s = self._segment(self._image, xy, box=box)
            return [(np.asarray(m, bool), float(s))]
        import torch

        kw: dict[str, Any] = {}
        if xy is not None:
            kw.update(point_coords=np.array([xy], np.float32), point_labels=np.array([1]))
        if box is not None:
            kw["box"] = np.array(box, np.float32)
        with torch.inference_mode():
            masks, scores, _ = self._predictor.predict(multimask_output=box is None, **kw)
        return [(masks[i] > 0, float(scores[i])) for i in range(len(scores))]

    def _small(self, rgb: np.ndarray) -> np.ndarray:
        if self.width:
            self.scale = min(1.0, self.width / float(rgb.shape[1]))
        if self.scale == 1.0:
            return rgb
        import cv2

        h, w = rgb.shape[:2]
        return cv2.resize(rgb, (max(1, int(w * self.scale)), max(1, int(h * self.scale))), interpolation=cv2.INTER_AREA)

    # -- candidates --------------------------------------------------------------------------------------------
    @staticmethod
    def _main_piece(mask: np.ndarray, near: tuple[float, float] | None) -> np.ndarray:
        """The connected piece holding ``near`` (else the largest): particles and sparks are separate pieces. Small gaps
        are bridged first (a closing): a skeleton's thin bones come out of SAM as skull, ribs and legs apart, and the
        tracker kept the legs alone (live 2026-10-18: the distance read 4-5 blocks at 2)."""
        import cv2

        h, w = mask.shape[:2]
        k = max(3, int(round(w / 160)))  # ~5 px at 768 wide: bridges bone gaps, not the gap to a particle
        closed = cv2.morphologyEx(mask.astype(np.uint8), cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (k, 2 * k + 1)))
        n, lab, stats, _c = cv2.connectedComponentsWithStats(closed, connectivity=8)
        if n <= 2:
            return closed.astype(bool)
        k = 0
        if near is not None:
            x, y = int(round(near[0])), int(round(near[1]))
            if 0 <= y < lab.shape[0] and 0 <= x < lab.shape[1]:
                k = int(lab[y, x])
        if k == 0:
            k = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        return lab == k

    @staticmethod
    def _mob_like(t: Track, h: int) -> bool:
        """A mob between ~1.5 and ~16 blocks: 5-90% of the frame height tall, and not a flat strip (a zombie stands
        ~2.5x as tall as wide, a spider ~0.6x); a box running off the bottom is a mob right in front of the camera."""
        w = max(1.0, t.box[2] - t.box[0])
        if t.box[3] >= h - 2:
            return True
        return 0.05 * h <= t.height <= 0.9 * h and 0.5 <= t.height / w <= 5.0

    @staticmethod
    def _on_overlay(t: Track, w: int, h: int) -> bool:
        """The box centre lies on a screen overlay: the F3 text (top left, top right), the hotbar, the held items
        (live 2026-10-18: a fight that started with no mob at the crosshair tracked the F3 text block)."""
        cx, cy = (t.box[0] + t.box[2]) / 2.0 / w, (t.box[1] + t.box[3]) / 2.0 / h
        return (cx < 0.32 and cy < 0.45) or (cx > 0.70 and cy < 0.30) or (cy > 0.90 and 0.30 < cx < 0.70) or (cy > 0.62 and (cx < 0.28 or cx > 0.72))

    def _candidates(self, small: np.ndarray, prompts: list[tuple[tuple[float, float] | None, tuple[float, float, float, float] | None]], *, embed: bool = True) -> list[Track]:
        h, w = small.shape[:2]
        out = []
        # a mob that was already big on screen may fill it (live 2026-10-18: at 1.1 blocks the zombie's mask broke the
        # 15%-of-the-frame and 90%-of-its-height limits, the fight ended 'gone' with the mob alive and the player died)
        share, tall = self.max_share, 0.9 * h
        if self.last is not None:
            s = self.scale
            last_share = self.last.area * s * s / float(w * h)
            share = min(0.6, max(share, 2.5 * last_share))
            if self.last.height * s > 0.4 * h:
                tall = float(h) + 1.0
        if embed:
            self._embed(small)
        for xy, box in prompts:
            for m, score in self._prompt(xy, box):
                if score < self.min_score:
                    continue
                piece = self._main_piece(m, xy)
                t = track_from_mask(piece, score)
                if t is None or t.area < 30 or t.area > share * w * h or t.height > tall or self._on_overlay(t, w, h):
                    continue  # a speck, the ground / sky, or a screen overlay rather than a mob
                t.mask = piece
                out.append(t)
        return out

    def _full(self, t: Track) -> Track:
        s = self.scale
        return Track(tuple(v / s for v in t.box), t.area / (s * s), t.score, t.mask)  # type: ignore[arg-type]

    # -- the colour model: finding the mob again after the track drops ---------------------------------------------
    @staticmethod
    def _hs_hist(small: np.ndarray, mask: np.ndarray) -> np.ndarray | None:
        import cv2

        if mask is None or not mask.any():
            return None
        hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
        hist = cv2.calcHist([hsv], [0, 1], mask.astype(np.uint8), [30, 32], [0, 180, 0, 256])
        cv2.normalize(hist, hist, 0, 255, cv2.NORM_MINMAX)
        return hist

    def _learn(self, small: np.ndarray, t: Track) -> None:
        """Blend the mob's colours into the model (a moving average: the red hurt flash passes)."""
        h = self._hs_hist(small, t.mask)
        if h is None:
            return
        self.hist = h if self.hist is None else 0.8 * self.hist + 0.2 * h

    def _reacquire(self, small: np.ndarray) -> Track | None:
        """The track dropped: the frame's regions in the mob's colours (back projection of its colour model), each
        prompted with SAM, the one most like the mob in colour and shape (live 2026-10-18: knocked back or past the
        view's edge, the mob was given up as 'gone' while alive)."""
        import cv2

        if self.hist is None or self.last is None:
            return None
        h, w = small.shape[:2]
        hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
        prob = cv2.calcBackProject([hsv], [0, 1], self.hist.astype(np.float32), [0, 180, 0, 256], 1)
        prob = cv2.GaussianBlur(prob, (9, 9), 0)
        if float(prob.max()) <= 0:
            return None
        _t, binary = cv2.threshold(prob, 0.45 * float(prob.max()), 255, cv2.THRESH_BINARY)
        n, lab, stats, cents = cv2.connectedComponentsWithStats(binary.astype(np.uint8), connectivity=8)
        last_small = self.last.area * self.scale * self.scale
        blobs = []
        for k in range(1, n):
            a = float(stats[k, cv2.CC_STAT_AREA])
            cx, cy = float(cents[k][0]), float(cents[k][1])
            probe = Track((cx - 1, cy - 1, cx + 1, cy + 1), 4.0, 1.0)
            if a < 0.1 * last_small or self._on_overlay(probe, w, h):
                continue
            blobs.append((a, cx, cy))
        best, best_d = None, None
        for _a, cx, cy in sorted(blobs, reverse=True)[:3]:
            for c in self._candidates(small, [((cx, cy), None)], embed=False):
                if not self._mob_like(c, h):
                    continue
                ratio = c.area / max(1.0, last_small)
                if not (0.2 <= ratio <= 5.0):
                    continue
                hh = self._hs_hist(small, c.mask)
                if hh is None:
                    continue
                d = cv2.compareHist(self.hist.astype(np.float32), hh.astype(np.float32), cv2.HISTCMP_BHATTACHARYYA)
                if d < 0.55 and (best_d is None or d < best_d):
                    best, best_d = c, d
        return None if best is None else self._full(best)

    def _like_last(self, t: Track) -> float | None:
        """How unlike the last track ``t`` is (lower is closer); None when it cannot be the same mob."""
        last = self.last
        if last is None:
            return 0.0
        ratio = t.area / max(1.0, last.area)
        if not (1 / 3 <= ratio <= 3.0):
            return None
        asp = t.height / max(1.0, t.box[2] - t.box[0])
        if self.start_aspect is not None and not (0.5 * self.start_aspect <= asp <= 2.0 * self.start_aspect):
            return None  # another shape: live 2026-10-18 the box slid onto a dirt wall once the zombie was knocked back
        (cx, cy), (lx, ly) = t.aim_point, last.aim_point
        off = math.hypot(cx - lx, cy - ly) / max(8.0, last.height)
        if off > 1.5 + 0.75 * self.misses:
            return None
        asp = abs(math.log(max(1e-3, (t.box[2] - t.box[0]) / max(1.0, t.height)) / max(1e-3, (last.box[2] - last.box[0]) / max(1.0, last.height))))
        return abs(math.log(ratio)) + off + 0.5 * asp

    def warm(self) -> None:
        """Load SAM and run one look on a blank frame (the first call on MPS is slow): call off the event loop."""
        blank = np.zeros((360, 640, 3), np.uint8)
        with self._lock:
            self._candidates(blank, [((320.0, 180.0), None)])

    # -- the protocol --------------------------------------------------------------------------------------------
    def start(self, rgb: np.ndarray, xy: tuple[float, float], box: tuple[float, float, float, float] | None = None) -> Track | None:
        """The mob under ``xy``: the largest plausible of SAM's masks there (its best-scoring one is often a part)."""
        self.last, self.misses = None, 0
        small = self._small(rgb)  # sets self.scale for this frame's width first
        s = self.scale
        sh, sw = small.shape[:2]
        x, y = xy[0] * s, xy[1] * s
        with self._lock:
            if box is not None:
                # the pilot's box around the whole mob: SAM's most reliable prompt (one mask for the object in it). The
                # candidate that matches the box wins, and the size floor follows the box: a sheep or a chicken 8-12
                # blocks off stands 3-5% of the frame tall (live 2026-11-16 i2: the box prompt's sheep failed the 5%
                # floor, the point prompts found the oak trunk beside it, the largest won, and the fight walked into
                # the tree for 92 ticks)
                b = tuple(v * s for v in box)
                bh = max(1.0, b[3] - b[1])

                def fits(c: Track) -> bool:
                    return self._mob_like(c, sh) or (0.5 * bh <= c.height <= 2.5 * bh and _iou(c.box, b) > 0.1)

                cands = [c for c in self._candidates(small, [((x, y), b)]) if fits(c)]
                if not cands:
                    cands = [c for c in self._candidates(small, [((x, y), None)], embed=False) if fits(c) and _iou(c.box, b) > 0.1]
                if cands:
                    pick = max(cands, key=lambda c: _iou(c.box, b))
                    self.hist = None
                    self._learn(small, pick)
                    self.last = self._full(pick)
                    self.start_aspect = self.last.height / max(1.0, self.last.box[2] - self.last.box[0])
                    return self.last
            else:
                cands = [c for c in self._candidates(small, [((x, y), None)]) if self._mob_like(c, sh)]
            if not cands:
                # nothing mob-shaped right at the point (the model's pixel a little off, a thin skeleton): a small ring
                r = 0.035 * sw
                ring = [(x + r * math.cos(k * math.pi / 4), y + r * math.sin(k * math.pi / 4)) for k in range(8)] + [(x, y + 2 * r), (x, y - 2 * r)]
                pts = [((min(sw - 1.0, max(0.0, px)), min(sh - 1.0, max(0.0, py))), None) for px, py in ring]
                cands = [c for c in self._candidates(small, pts, embed=False) if self._mob_like(c, sh)]
                if box is not None:  # with the pilot's box, only something where the box is (not the tree beside it)
                    cands = [c for c in cands if _iou(c.box, tuple(v * s for v in box)) > 0.1]
        if not cands:
            return None
        # the largest COMPACT candidate: off the frame's edges and at most a tenth of it (live 2026-10-18: the largest of
        # SAM's masks at a spider was the spider and the floor around it, and the fight tracked the floor)
        compact = [c for c in cands if not c.touches_edge(sw, sh) and c.area <= 0.10 * sw * sh]
        pick = max(compact or cands, key=lambda c: c.area)
        self.hist = None
        self._learn(small, pick)
        self.last = self._full(pick)
        self.start_aspect = self.last.height / max(1.0, self.last.box[2] - self.last.box[0])
        return self.last

    def shift(self, dx: float, dy: float) -> None:
        """The camera turned: the mob moved (dx, dy) pixels on screen (the next prompt starts there)."""
        if self.last is not None:
            x0, y0, x1, y1 = self.last.box
            self.last = Track((x0 + dx, y0 + dy, x1 + dx, y1 + dy), self.last.area, self.last.score)

    def update(self, rgb: np.ndarray) -> Track | None:
        if self.last is None:
            return None
        small = self._small(rgb)  # sets self.scale for this frame's width first
        s = self.scale
        h, w = small.shape[:2]
        x0, y0, x1, y1 = (v * s for v in self.last.box)
        bw, bh = x1 - x0, y1 - y0
        g = self.grow * (1 + self.misses)
        box = (max(0.0, x0 - bw * g), max(0.0, y0 - bh * g), min(float(w), x1 + bw * g), min(float(h), y1 + bh * g))
        ax, ay = self.last.aim_point[0] * s, self.last.aim_point[1] * s
        r = 1 + self.misses
        pts = [(ax, ay), (ax, ay + 0.35 * bh), (ax - 0.6 * bw * r, ay), (ax + 0.6 * bw * r, ay), (ax, ay - 0.4 * bh * r), (ax, ay + 0.8 * bh * r)]
        points = [((min(w - 1.0, max(0.0, px)), min(h - 1.0, max(0.0, py))), None) for px, py in pts]
        best, best_d = None, None
        with self._lock:
            # the box prompt first (one SAM decode); the six point prompts only when it gives no close match
            for prompts in ([((ax, ay), box)], points):
                for c in self._candidates(small, prompts, embed=prompts is not points):
                    full = self._full(c)
                    d = self._like_last(full)
                    if d is not None and (best_d is None or d < best_d):
                        best, best_d = full, d
                if best_d is not None and best_d < 0.6:
                    break
            if best is None:
                best = self._reacquire(small)
                if best is not None:
                    self.reacquired += 1
        if best is None:
            self.misses += 1
            return None
        if best.mask is not None:
            self._learn(small, best)
        self.last, self.misses = best, 0
        return best


@dataclass
class FightLog:
    ticks: int = 0
    swings: int = 0
    hit_flashes: int = 0  # swings after which the mob's pixels reddened (the hurt tint): a landed hit
    looks: int = 0
    lost_looks: int = 0
    end: str = ""
    hp0: float | None = None
    hp1: float | None = None
    dist_last: float | None = None
    held: int = 0  # charged swings held back: F3 showed no entity under the crosshair
    plants: int = 0  # plants in front of the mob broken by a click (CLICK_PLANTS)
    confirmed: int = 0  # swings made after a re-read following the aim turn showed the entity
    reanchored: int = 0  # tracks started again at the crosshair because F3 named an entity there
    followed: int = 0  # turns toward the view's edge a lost mob left by (off_edge_point)
    notes: list[str] = field(default_factory=list)

    def text(self) -> str:
        hp = f"; health {self.hp0:g} -> {self.hp1:g}" if self.hp0 is not None and self.hp1 is not None else ""
        d = f"; mob ~{self.dist_last:.1f} blocks away at the end" if self.dist_last is not None and self.end != "gone" else ""
        held = f"; {self.held} swings held back (F3 showed no entity under the crosshair)" if self.held else ""
        held += f"; {self.confirmed} swung after a re-read once aimed" if self.confirmed else ""
        held += f"; tracking restarted at the crosshair {self.reanchored}x (F3 named the mob there)" if self.reanchored else ""
        held += f"; {self.plants} plant(s) in front of the mob broken first" if self.plants else ""
        held += f"; turned {self.followed}x toward the edge the mob left the view by" if self.followed else ""
        return (f"fight: {self.swings} swings ({self.hit_flashes} with a hurt flash on the mob), {self.ticks} ticks; "
                f"ended: {self.end}{hp}{d}{held}" + ("; " + "; ".join(self.notes[-3:]) if self.notes else ""))


def _debug_frame(rgb: np.ndarray, track: Track | None, label: str) -> None:
    """RSG_FIGHT_DEBUG=<dir>: each look's frame (quarter size; RSG_FIGHT_DEBUG_SCALE=1 or 2 for larger) with the
    tracked box, the aim point and the crosshair."""
    d = os.environ.get("RSG_FIGHT_DEBUG")
    if not d:
        return
    import cv2

    k = max(1, int(os.environ.get("RSG_FIGHT_DEBUG_SCALE", "4") or 4))
    os.makedirs(d, exist_ok=True)
    img = np.ascontiguousarray(rgb[::k, ::k, ::-1])
    h, w = img.shape[:2]
    cv2.drawMarker(img, (w // 2, h // 2), (0, 255, 255), cv2.MARKER_CROSS, 12, 1)
    if track is not None:
        x0, y0, x1, y1 = (int(v / k) for v in track.box)
        cv2.rectangle(img, (x0, y0), (x1, y1), (0, 0, 255), 1)
        ax, ay = (int(v / k) for v in track.aim_point)
        cv2.circle(img, (ax, ay), 3, (0, 255, 0), -1)
    cv2.putText(img, label[:80], (4, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (255, 255, 255), 1)
    n = len([f for f in os.listdir(d) if f.endswith(".png")])
    cv2.imwrite(os.path.join(d, f"{n:04d}.png"), img)


def world_point(s: Any, px: float, py: float, size: tuple[int, int], vfov: float, dist: float | None) -> tuple[float, float, float] | None:
    """The tracked aim point in world coordinates: the eye (F3 feet + eye height), the pixel's direction (the camera's
    yaw / pitch plus the pixel's offset in the view) and the distance estimate. None without a pose or a distance."""
    from rsg.bodies.pixel.aim import screen_aim_deltas

    pos, fac = getattr(s, "position", None), getattr(s, "facing", None)
    if pos is None or fac is None or dist is None:
        return None
    d = screen_aim_deltas(px, py, size, vfov, fac.pitch)
    yaw = math.radians(fac.yaw + d.dyaw_deg)
    pitch = math.radians(fac.pitch + d.dpitch_deg)  # Minecraft pitch: positive is down
    horiz = dist * math.cos(pitch)
    return (pos.x - math.sin(yaw) * horiz, pos.y + EYE - dist * math.sin(pitch), pos.z + math.cos(yaw) * horiz)


def implausible(a: tuple[float, float, float], b: tuple[float, float, float], ticks: int, dist: float, start: tuple[float, float, float] | None,
                flyer: bool = False) -> str | None:
    """Why the mob cannot be at world point ``b`` ``ticks`` after it was at ``a`` (None: it can). A flyer (a blaze, a
    ghast) climbs faster and is not held near the height it started at."""
    dv, dh = abs(b[1] - a[1]), math.hypot(b[0] - a[0], b[2] - a[2])
    if dv > WORLD_SLACK + 0.15 * dist + (FLYER_CLIMB_PER_TICK if flyer else CLIMB_PER_TICK) * ticks:
        return f"rose or fell {dv:.1f} blocks in {ticks} ticks"
    if dh > WORLD_SLACK + 0.3 * dist + RUN_PER_TICK * ticks:
        return f"moved {dh:.1f} blocks in {ticks} ticks"
    if start is not None and not flyer and abs(b[1] - start[1]) > HEIGHT_RANGE:
        return f"{abs(b[1] - start[1]):.1f} blocks {'above' if b[1] > start[1] else 'below'} where the fight began"
    return None


def off_edge_point(box: tuple[float, float, float, float], w: int, h: int, kind: str | None, margin: float = 2.0) -> tuple[float, float] | None:
    """The frame point to turn onto when the track is lost and its last box lay against an edge, off-centre: the mob left
    the view there (a spider running under the view to the feet: live 2026-10-23 RSGX-23, the box then drifted onto
    cobwebs and 8 swings were held back twice while it bit from below, dead). The point on that edge in line with the
    box; turning it to the centre brings what was just past the edge into view. None: the box was not at an edge, or
    reached past the crosshair's row / column (a zombie at point-blank fills the view and is still in front)."""
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
    if y1 >= h - margin and y0 > h / 2.0:
        return min(max(cx, 0.0), w - 1.0), h - 1.0
    if x0 <= margin and x1 < w / 2.0:
        return 0.0, min(max(cy, 0.0), h - 1.0)
    if x1 >= w - margin and x0 > w / 2.0:
        return w - 1.0, min(max(cy, 0.0), h - 1.0)
    if y0 <= margin and y1 < h / 2.0 and (kind in FLYERS or kind in CLIMBERS):  # a walker does not leave by the top
        return min(max(cx, 0.0), w - 1.0), 0.0
    return None


def seen_last(box: tuple[float, float, float, float] | None, w: int, h: int, dist: float | None) -> str:
    """Where the mob was last seen, in words for the pilot ("left of centre, ~3 blocks")."""
    if box is None:
        return "never tracked"
    cx, cy = (box[0] + box[2]) / 2.0 / w, (box[1] + box[3]) / 2.0 / h
    side = "left" if cx < 0.4 else "right" if cx > 0.6 else "ahead"
    side += ", low" if cy > 0.7 else ", high" if cy < 0.3 else ""
    return f"last seen {side}" + (f", ~{dist:.0f} blocks" if dist is not None else "")


def redness(rgb: np.ndarray, box: tuple[float, float, float, float]) -> float:
    """Mean red excess inside the box (a hurt mob is tinted red for ~10 ticks)."""
    x0, y0, x1, y1 = (int(round(v)) for v in box)
    patch = rgb[max(0, y0):max(y0 + 1, y1), max(0, x0):max(x0 + 1, x1)].astype(np.float32)
    if patch.size == 0:
        return 0.0
    return float((patch[..., 0] - (patch[..., 1] + patch[..., 2]) / 2.0).mean())


async def run_fight(mc: Any, body: Any, tracker: Any, *, cap: int, style: str = "shield", flee_hp: int = 6, gate: Any = None, start_box: tuple[float, float] | None = None,
                    mob: str | None = None) -> FightLog:
    """The loop (module docstring). ``gate(keys, mob_distance) -> str | None``: why walking with ``keys`` now is
    unsafe (the move gate's lava / drop check), else None. The camera is on the mob when this starts (look_at it first)."""
    from rsg.bodies.pixel.aim import screen_aim_deltas
    from rsg.core.body import KeyState, LookMode
    from rsg.perception.vision.hints import META_FOV

    log = FightLog()
    kind = mob_kind(mob)  # the pilot's mob=, replaced by F3's targeted entity once the crosshair finds one

    def dist_of(t: Track, frame_h: int, v: float) -> float | None:
        wd, ht = MOB_DIMS[kind] if kind is not None else (None, MOB_HEIGHT)
        return distance_blocks(t, frame_h, v, mob_h=ht, mob_w=wd)

    def aim_of(t: Track) -> tuple[float, float]:
        """A flyer's hitbox is the column at the middle of what is seen (a blaze's rods and smoke spin around it): the
        box centre; other mobs a third down (the upper body)."""
        x0, y0, x1, y1 = t.box
        x, y = ((x0 + x1) / 2.0, (y0 + y1) / 2.0) if kind in FLYERS else t.aim_point
        if y0 <= 2.0 and y1 > h / 2.0:
            # cut by the view's top with the crosshair's row inside it: its top is out of view, and a third down what is
            # seen is above the upper body (a roof or the sky the box slid onto pulled the camera up step by step): the
            # pitch stays
            y = h / 2.0
        return x, y

    fov = getattr(body, "fov_deg", None)

    hurt_seen = {"hp": None, "at": -10**6}  # health on the last read, and the tick of the last drop between reads

    async def look() -> tuple[Any, np.ndarray | None, float]:
        """F3 / HUD and the frame through the motor fast path (milliseconds; a full read per look took ~30 s on a
        swapping Mac, live 2026-10-18), else a full capture."""
        snap_motor = getattr(mc, "snap_motor", None)
        s = await (snap_motor() if callable(snap_motor) else mc.snap())
        frame = getattr(body, "last_motor_frame", None) if callable(snap_motor) else None
        if frame is None:
            if callable(snap_motor):
                s = await mc.snap()
            frame = getattr(body, "last_frame", None)
        hp_now = getattr(s, "health", None)
        if hp_now is not None:
            if hurt_seen["hp"] is not None and hp_now < hurt_seen["hp"] - 0.5:
                hurt_seen["at"] = log.ticks
            hurt_seen["hp"] = hp_now
        if frame is None:
            return s, None, 70.0
        v = fov if isinstance(fov, (int, float)) else (frame.meta or {}).get(META_FOV, 70.0)
        return s, np.ascontiguousarray(frame.pixels[..., ::-1]), float(v)

    s, rgb, vfov = await look()
    log.hp0 = s.health
    if rgb is None:
        log.end = "no frame to track the mob on"
        return log
    h, w = rgb.shape[:2]
    held = getattr(s, "held_item", None)
    cd = cooldown_ticks(held() if callable(held) else held)
    off = s.offhand
    shield = style == "shield" and getattr(getattr(off, "stack", None), "item", None) == "minecraft:shield"
    # off the event loop: SAM's first look loads the model (~5 s) and each look takes 0.1-0.3 s; on the loop they starved
    # the input heartbeat (live 2026-10-18: the mod suspended input mid-fight and the swing never landed)
    seed = None
    if start_box is not None:  # the pilot's box, centred by the turn onto it (fractions of the image)
        bw, bh = start_box[0] * w, start_box[1] * h
        seed = (w / 2.0 - bw / 2.0, h / 2.0 - bh / 2.0, w / 2.0 + bw / 2.0, h / 2.0 + bh / 2.0)
    track = await asyncio.to_thread(tracker.start, rgb, (w / 2.0, h / 2.0), seed) if seed is not None else await asyncio.to_thread(tracker.start, rgb, (w / 2.0, h / 2.0))
    _debug_frame(rgb, track, f"start {track and (round(track.area), round(track.score, 2))}")
    if track is None:
        log.end = "no mob under the crosshair (look_at it, or give target=)"
        log.hp1 = s.health
        return log
    since = cd  # charged at the start
    lost = jumps = 0
    prev_last: Any = None
    prev_box: tuple[float, float, float, float] | None = track.box
    last_hp: float | None = s.health
    best_dist: float | None = None  # the nearest it has been, and when (kiting check)
    closer_at = 0
    flash_ref: float | None = None
    where: tuple[float, float, float] | None = None  # the mob's last plausible world point, its tick, the first one
    where_tick = 0
    where0: tuple[float, float, float] | None = None
    left_why = ""
    swing_dist: float | None = None  # the distance at the last in-reach swing, for its knockback
    misses = 0
    held_run = 0  # charged swings held back in a row
    walk_moved = False  # the last look's walk in got the feet somewhere (held swings then are not counted)
    stuck_looks = 0  # looks in a row with the walk-in held and no progress (WALK_STUCK_LOOKS)
    feet0 = None
    named_at = 0  # the last tick F3 named an entity under the crosshair (the fight starts aimed at the mob)
    followed = False  # turned toward the edge the mob left by, this loss
    off_hits = 0
    try:
        while log.ticks < cap:
            log.looks += 1
            dist = None
            wp = None
            walked = False  # this turn held the walk-in key (WALK_STUCK_LOOKS)
            hold_aim = False
            # F3 names an entity under the crosshair: the mob is there and within the 3-block reach, whatever the box says
            f3_on = getattr(s, "f3", None) is not None and getattr(s, "targeted_entity", None) is not None
            if (track is not None and rgb is not None and f3_on
                    and not (track.box[0] <= w / 2.0 <= track.box[2] and track.box[1] <= h / 2.0 <= track.box[3])):
                # F3 names an entity under the crosshair and the box is elsewhere: the crosshair is on the mob and the box
                # is not. Start the track again from the crosshair instead of turning to the box (live 2026-10-23
                # RSG-9-r11: in a dark cave the box slid onto the wall during the sword's cooldown, the turn to it took the
                # crosshair 40 degrees off a zombie F3 named, and the next 8 charged swings were held back; dead)
                again = await asyncio.to_thread(tracker.start, rgb, (w / 2.0, h / 2.0))
                if again is not None:
                    track, log.reanchored = again, log.reanchored + 1
                else:
                    hold_aim = True
            if track is None:
                lost += 1
                log.lost_looks += 1
                close = log.dist_last is not None and log.dist_last <= POINT_BLANK
                if lost >= (BLIND_LOOKS if close else LOST_LOOKS):
                    log.end = "gone (dead, or lost: " + seen_last(prev_box, w, h, log.dist_last) + "; look and fight again with a new box if it is alive)"
                    break
                edge = off_edge_point(prev_box, w, h, kind) if (prev_box is not None and not followed) else None
                if edge is not None:
                    # it left the view by an edge: turn that way once, the tracker's prompt moved along
                    followed = True
                    log.followed += 1
                    d = screen_aim_deltas(*edge, (w, h), vfov, s.facing.pitch if s.facing is not None else None)
                    await mc.ensure_running()
                    await body.look(d.dyaw_deg, d.dpitch_deg, LookMode.REL)
                    if hasattr(tracker, "shift"):
                        tracker.shift(w / 2.0 - edge[0], h / 2.0 - edge[1])
            else:
                followed = False
                # running off the view's edge: right in front of the camera (point-blank, not 'unknown': live
                # 2026-10-18 an unknown distance switched the point-blank swings off with the skeleton at 1.3 blocks)
                dist = min(1.2, dist_of(track, h, vfov) or 1.2) if track.touches_edge(w, h) else dist_of(track, h, vfov)
                if f3_on:
                    # a box (re)started at point-blank can be a piece of the mob and measure it far off (live 2026-10-23
                    # RSG-9-r11 attempt 015521: a zombie filling the view gave a box 'at 12.9 blocks', the jump check called
                    # it 'moved 8.7 blocks in 7 ticks' and the fight ended 'gone' after one swing with the zombie on the
                    # player): F3's reach bounds the distance and the box is not checked for jumps
                    dist = REACH if dist is None else min(dist, REACH)
                wp = None if (f3_on or track.touches_edge(w, h)) else world_point(s, *aim_of(track), (w, h), vfov, dist)
                why = implausible(where, wp, log.ticks - where_tick, dist or 0.0, where0, kind in FLYERS) if (wp is not None and where is not None) else None
                if why is not None:
                    left_why = why
                if why is not None or (not f3_on and dist is not None and log.dist_last is not None and abs(dist - log.dist_last) > JUMP_BLOCKS + 0.25 * STEP_TICKS):
                    # the box jumped to something much nearer or farther: not the mob (live 2026-10-18: a 66-block chase).
                    # No turn toward it; the next look searches around the mob's last place again
                    jumps += 1
                    log.lost_looks += 1
                    if prev_last is not None and hasattr(tracker, "last"):
                        tracker.last = prev_last
                    track, dist = None, None
                    if jumps >= LOST_LOOKS:
                        log.end = (f"gone (the track left where the mob can be: it {left_why}); look and fight again with a new box if it is alive"
                                   if left_why else "gone (the track jumped away)")
                        break
                else:
                    lost = jumps = 0
                    left_why = ""
                    if wp is not None:
                        where, where_tick = wp, log.ticks
                        where0 = where0 or wp
                    px, py = aim_of(track)
                    d = screen_aim_deltas(px, py, (w, h), vfov, s.facing.pitch if s.facing is not None else None)
                    dpitch, sy = d.dpitch_deg, h / 2.0 - py
                    if (kind is not None and kind not in FLYERS and kind not in CLIMBERS and not f3_on and s.facing is not None
                            and s.facing.pitch + dpitch < -WALKER_UP_DEG):
                        # a ground mob is not up there (WALKER_UP_DEG): turn up no farther than the limit
                        lim = min(0.0, -WALKER_UP_DEG - s.facing.pitch) if s.facing.pitch >= -WALKER_UP_DEG else -WALKER_UP_DEG - s.facing.pitch
                        sy = sy * (lim / dpitch) if abs(dpitch) > 1e-6 else 0.0
                        dpitch = lim
                    if not hold_aim and (abs(d.dyaw_deg) > 0.4 or abs(dpitch) > 0.4):
                        await mc.ensure_running()
                        await body.look(d.dyaw_deg, dpitch, LookMode.REL)
                        if hasattr(tracker, "shift"):
                            tracker.shift(w / 2.0 - px, sy)
                    log.dist_last = dist
                    if dist is not None and dist > MAX_CHASE:
                        log.end = f"out of reach (~{dist:.0f} blocks)"
                        break
                    if dist is not None:
                        if dist <= REACH or best_dist is None or dist < best_dist - 1.0:
                            # in reach, or a block nearer than the best since: the clock restarts (live 2026-10-18: a
                            # zombie knocked back to 4 blocks counted as 'cannot close in' against its old 2-block best)
                            best_dist, closer_at = (None, log.ticks) if dist <= REACH else (dist, log.ticks)
                        elif dist > REACH and log.ticks - closer_at >= STALL_TICKS * (3 if kind in FLYERS else 1):
                            log.end = f"cannot close in (stays ~{dist:.0f} blocks away)"
                            break
            # point-blank: the track dropped with the mob right in front (it fills the view): swing straight ahead
            blind = track is None and log.dist_last is not None and log.dist_last <= POINT_BLANK and lost < BLIND_LOOKS
            in_reach = blind or (track is not None and (dist is None or dist <= REACH))
            # F3's "Targeted Entity" says what a click hits now (an entity within the 3-block reach): with F3 read, swing
            # only then, at any size of mob (a cow or pig is smaller than the box distance assumes); unread, the box
            # distance decides as before (live 2026-10-20 RSG-7: a fight sagged off a cow and swung at the grass)
            f3_read = getattr(s, "f3", None) is not None
            on_mob = f3_read and getattr(s, "targeted_entity", None) is not None
            hurt_now = s.health is not None and last_hp is not None and s.health < last_hp - 0.5
            hurt_recent = hurt_now or log.ticks - hurt_seen["at"] <= HURT_RECENT_TICKS
            if since >= cd and in_reach and f3_read and not on_mob:
                # that read came before this step's turn onto the aim point: read again after it (one tick in lockstep,
                # for the crosshair ray to follow the turn) and swing if F3 now names an entity (live 2026-10-20
                # FortF-2: 47 swings held back at a bobbing blaze whose 0.6-wide hitbox the pre-turn crosshair missed)
                s_aim, rgb_aim, _ = await look()
                if getattr(s_aim, "targeted_entity", None) is None and plant_in_way(s_aim) is not None:
                    # a plant in front of the mob catches the click: one click breaks it, then read again
                    await mc.set_keys(KeyState(attack=True))
                    await mc.wait(1)
                    await mc.set_keys(KeyState())
                    log.ticks += 1
                    log.plants += 1
                    s_aim, rgb_aim, _ = await look()
                if getattr(s_aim, "f3", None) is not None and getattr(s_aim, "targeted_entity", None) is not None:
                    s, on_mob = s_aim, True
                    log.confirmed += 1
                    if rgb_aim is not None:
                        rgb = rgb_aim
                else:
                    log.held += 1
                    # blind point-blank swings (no box) are not a box off the mob; nor is a look whose walk in on the aim got
                    # closer (live 2026-11-15 i2: a box spread onto the grass measured a chicken 10 blocks off at 0.5-0.9,
                    # and 8 held looks, 16 ticks, ended every fight before it walked a block)
                    held_run += track is not None and not walk_moved
                    if held_run >= HELD_SWINGS:
                        cover = cover_between(s_aim, dist)
                        log.end = (f"held back {held_run} swings: a {cover} is between you and the mob (a click would hit it): move for a clear line, then fight again"
                                   if cover else f"held back {held_run} swings: F3 names no entity under the crosshair (the box is not on the mob, or it is beyond the 3-block reach): look and fight again with a new box")
                        break
            if on_mob:
                kind = mob_kind(getattr(s, "targeted_entity", None)) or kind
                cx, cy = w / 2.0, h / 2.0
                if track is None or not (track.box[0] <= cx <= track.box[2] and track.box[1] <= cy <= track.box[3]):
                    # F3 says the mob is under the crosshair and the box is elsewhere (on smoke, a wall, the fire drawn
                    # over a burning player's view: live 2026-10-20 FortF-3): start the track again from the crosshair
                    again = await asyncio.to_thread(tracker.start, rgb, (cx, cy))
                    if again is not None:
                        track, log.reanchored = again, log.reanchored + 1
            if on_mob:
                held_run = 0
                named_at = log.ticks
            if since >= cd and (on_mob or (in_reach and not f3_read)):
                flash_ref = redness(rgb, track.box) if track is not None else None
                # a box running off the view (point-blank) shows no knockback and no clean flash: no evidence either way
                swing_dist = dist if (track is not None and not blind and not track.touches_edge(w, h)) else None
                await mc.set_keys(KeyState(attack=True))  # the shield is down for the swing (it blocks the click)
                await mc.wait(1)
                await mc.set_keys(KeyState())
                log.swings += 1
                log.ticks += 1
                since = 1
            else:
                want: dict[str, bool] = {}
                above = kind in FLYERS and s.facing is not None and s.facing.pitch < -FLYER_WAIT_PITCH
                if track is not None and dist is not None and not above and (dist > REACH or (f3_read and not on_mob and (dist >= CLOSE or not hurt_recent))):
                    # out of reach, or "in reach" by the box while the crosshair holds no entity: a step closer (a flyer
                    # well above is waited for: walking under it brings it no nearer). A box nearer than CLOSE with F3
                    # naming nothing is a box measured wrong, not a mob pushing in: walk on the aim unless something hurts
                    # (live 2026-11-15 i2: backed off from chickens 10 blocks away)
                    why = gate(("forward",), dist) if gate is not None else None
                    if why is None and stuck_looks >= WALK_STUCK_LOOKS:
                        why = "the walk in made no progress (an edge, a fence or a wall): shield up instead"
                    if why is None:
                        want["forward"] = True
                        if stuck_looks >= 1:
                            # the last walk in got nowhere: a one-block rise (a plain move hops it itself). Jump onto it;
                            # a walk that gets nowhere jumping too gives up at WALK_STUCK_LOOKS (live 2026-11-16 i2: a cow
                            # on a grassy ledge one block up, 'cannot close in (stays ~3 blocks away)' after one hit)
                            want["jump"] = True
                        pos = getattr(s, "position", None)
                        if wp is not None and pos is not None:
                            ht = MOB_DIMS[kind][1] if kind is not None else MOB_HEIGHT
                            feet = wp[1] - ht * (0.5 if kind in FLYERS else 2.0 / 3.0)  # the aim point is the box centre / upper body
                            if feet < pos.y - LOW_MOB_BLOCKS:
                                want["sneak"] = True
                                want.pop("jump", None)  # crouched toward a mob below: no jump off an edge
                    elif not log.notes or not log.notes[-1].startswith("not walking in"):
                        log.notes.append(f"not walking in: {why}"[:160])
                elif track is not None and dist is not None and dist < CLOSE:
                    want["back"] = True
                elif hurt_now and (on_mob or (dist is not None and dist <= REACH)):
                    # hit in melee range while no swing was ready or none landed: a step out of its reach, shield up
                    # (live 2026-10-20 FortF-3: two blazes' melee, ~4 a second, through a held-back fight)
                    want["back"] = True
                if shield and (dist is None or dist <= SHIELD_NEAR or "forward" not in want or kind in RANGED):
                    want["use"] = True  # far off and walking in at a melee mob: shield down (blocking walks at a fifth of the speed)
                feet0 = getattr(s, "position", None)
                walked = bool(want.get("forward"))
                await mc.set_keys(KeyState(**want))
                await mc.wait(STEP_TICKS)
                log.ticks += STEP_TICKS
                since += STEP_TICKS
            s, rgb2, vfov = await look()
            if rgb2 is not None:
                rgb = rgb2
            walk_moved = False
            if walked:
                feet1 = getattr(s, "position", None)
                moved = None if feet0 is None or feet1 is None else math.hypot(feet1.x - feet0.x, feet1.z - feet0.z)
                stuck_looks = stuck_looks + 1 if moved is not None and moved < 0.05 else 0
                walk_moved = moved is not None and moved >= 0.05
            prev_last = getattr(tracker, "last", None)
            track = await asyncio.to_thread(tracker.update, rgb)
            _debug_frame(rgb, track, f"look {log.looks} t{log.ticks} {track and (round(track.area), round(track.score, 2))} d={log.dist_last and round(log.dist_last, 1)}")
            if flash_ref is not None:
                flashed = track is not None and redness(rgb, track.box) > flash_ref + 12.0
                if flashed:
                    log.hit_flashes += 1
                flash_ref = None
                if swing_dist is not None:
                    nd = dist_of(track, h, vfov) if (track is not None and not track.touches_edge(w, h)) else None
                    if flashed or nd is None or nd >= swing_dist + KNOCKBACK_BLOCKS:
                        misses = 0  # a flash, knockback, or no clean reading after the swing (not counted against it)
                    else:
                        misses += 1
                        if misses >= NO_HIT_SWINGS:
                            log.end = (f"swinging without effect ({misses} swings in reach, no hurt flash or knockback): the track is on "
                                       "something else; look and fight again with a new box if the mob is there")
                            break
                    swing_dist = None
            if track is None and log.hp0 is not None and s.health is not None and last_hp is not None and s.health < last_hp - 0.5 and not (log.dist_last is not None and log.dist_last <= POINT_BLANK):
                log.end = f"hit by something not in view (health {last_hp:g} -> {s.health:g}); look around (scan) and fight it with a box"
                break
            if getattr(s, "targeted_entity", None) is not None:
                named_at = log.ticks
            if (track is not None and getattr(s, "f3", None) is not None and log.ticks - named_at >= OFF_MOB_TICKS
                    and s.health is not None and last_hp is not None and s.health < last_hp - 0.5
                    and (kind not in RANGED or (log.dist_last is not None and log.dist_last <= REACH))):
                # hurt while the crosshair, on the box, has named no entity for a while: what hits is not where the box is
                # (a ranged mob's box far off is the exception: its arrows hit from beyond F3's 3-block reach)
                off_hits += 1
                if off_hits >= OFF_MOB_HITS:
                    start = log.hp0 if log.hp0 is not None else last_hp
                    log.end = (f"hit {off_hits} times while F3 named no entity under the crosshair (health {start:g} -> {s.health:g}): the box "
                               "is on something else (a wall, a block), not on what hits you; look around (scan) and fight it with a new box")
                    break
            if track is not None:
                prev_box = track.box
            last_hp = s.health if s.health is not None else last_hp
            if flee_hp and s.health is not None and s.health <= flee_hp:
                log.end = f"low health ({s.health:g} <= {flee_hp})"
                break
        else:
            log.end = f"tick cap ({cap})"
    finally:
        await mc.set_keys(KeyState())
    log.hp1 = s.health
    return log


def warm_in_background(tracker: Any, loop: Any) -> Any:
    """``tracker.warm()`` in a worker thread (a future; failures are swallowed: the first fight loads it then)."""
    def go() -> None:
        try:
            tracker.warm()
        except Exception:  # noqa: BLE001
            pass

    return loop.run_in_executor(None, go)
