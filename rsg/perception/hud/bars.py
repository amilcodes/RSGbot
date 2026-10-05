"""Status-bar icon rows: hearts, armour, hunger, air and mount hearts.

Each icon slot of a row is drawn as a short stack of sprites (``InGameHud.renderStatusBars``):
a container / background, then optionally a "previous health" blink overlay, then the
current full or half icon. The reader builds every legal stack for a row as a
*composite hypothesis* (an :class:`~rsg.perception.hud.sprites.Interval` over the
unknown scene behind transparent texels) and classifies each slot by the composite that
agrees best, searching the small vertical offsets the client adds (regeneration wave,
low-health shake, zero-saturation jitter).

Values are reconstructed exactly as the client lays them out, and the layout is
validated: hearts fill from the left (absorption hearts take the highest indices, the
first one drawn being half when absorption is odd); hunger and air fill from the right.
A slot that matches nothing, or a row that breaks the layout rules, makes the value
unknown rather than approximately right.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Hashable, Iterable, Sequence

import numpy as np

from ..calibration.layout import ChatLayout
from .layout import HudLayout, SpriteRef
from .sprites import Interval, SpriteSheets, sample_area, sample_centres

Label = tuple[Hashable, ...]


@dataclass(frozen=True)
class CompositeSet:
    """Stacked composite hypotheses for one icon size (vectorised matching)."""

    labels: list[Label]
    lo: np.ndarray  # (K, h, w, 3)
    hi: np.ndarray
    constrained: np.ndarray  # (K, h, w) bool
    specificity: np.ndarray  # (K,) constrained pixel counts

    @classmethod
    def build(cls, items: Sequence[tuple[Label, Sequence[np.ndarray]]], h: int, w: int, max_width: float = 127.5) -> "CompositeSet":
        labels, los, his, cons = [], [], [], []
        for label, layers in items:
            iv = Interval.unknown(h, w)
            for layer in layers:
                iv = iv.over(layer)
            labels.append(label)
            los.append(iv.lo)
            his.append(iv.hi)
            cons.append(iv.constrained(max_width))
        c = np.stack(cons)
        return cls(labels, np.stack(los), np.stack(his), c, c.sum(axis=(1, 2)))

    def darkened(self, alpha: float) -> "CompositeSet":
        """The same stacks under a translucent black layer of opacity ``alpha`` (a chat line's background).

        Every range (the scene behind transparent texels included) scales by ``1 - alpha``; the
        constrained pixels, and so the specificity, stay those of the undarkened stacks.
        """
        if alpha <= 0:
            return self
        k = 1.0 - alpha
        return CompositeSet(self.labels, self.lo * k, self.hi * k, self.constrained, self.specificity)

    def classify(self, obs: np.ndarray, tol: float) -> tuple[int, float]:
        """Index and agreement of the best composite (ties -> the most specific)."""
        with np.errstate(invalid="ignore"):
            ok = np.maximum(self.lo - obs[None], obs[None] - self.hi).max(axis=-1) <= tol
        agree = (ok & self.constrained).sum(axis=(1, 2)) / np.maximum(self.specificity, 1)
        order = np.lexsort((-self.specificity, -agree))
        k = int(order[0])
        return k, float(agree[k])


@dataclass(frozen=True)
class SlotClass:
    label: Label | None  # None: no composite accepted
    score: float
    dy: int


@dataclass(frozen=True)
class ChatBand:
    """Is the newest chat line's translucent background drawn over the bottom status row band?

    ``state``: ``clear`` (verified no chat background), ``chat`` (background seen, ``alpha``
    estimated) or ``unknown`` (the scene gives no evidence either way: too dark, too noisy).
    """

    state: str
    alpha: float = 0.0
    pairs: int = 0
    detail: str = ""


def classify_slot(pixels: np.ndarray, x: int, y: int, scale: int, comps: CompositeSet, dys: Iterable[int], tol: float, accept: float) -> SlotClass:
    best = SlotClass(None, 0.0, 0)
    h, w = comps.lo.shape[1:3]
    for dy in dys:
        obs = sample_centres(pixels, x, y + dy, w, h, scale)
        if np.isnan(obs).all():
            continue
        k, s = comps.classify(obs, tol)
        if s > best.score + 1e-9:
            best = SlotClass(comps.labels[k], s, dy)
        if s >= 0.999:
            break
    if best.score < accept:
        return SlotClass(None, best.score, best.dy)
    return best


# -- heart / status composites -------------------------------------------------------------------------------------

VARIANTS = ("normal", "poison", "wither")


def _shift(ref: SpriteRef, du: int) -> SpriteRef:
    return ref.model_copy(update={"u": ref.u + du})


def heart_composites(sheets: SpriteSheets, layout: HudLayout) -> CompositeSet | None:
    """Labels ``(top, variant, blink)`` with top in full / half / abs_full / abs_half / none."""
    hs = layout.hearts
    size = layout.status.icon_size
    items: list[tuple[Label, list[np.ndarray]]] = []
    base = {False: sheets.sprite(hs.container), True: sheets.sprite(hs.container_blink)}
    if any(v is None for v in base.values()):
        return None
    offsets = {"normal": 0, "poison": hs.poison_offset, "wither": hs.wither_offset}
    for blink in (False, True):
        cont = base[blink]
        for variant, off in offsets.items():
            full = sheets.sprite(_shift(hs.full, off))
            half = sheets.sprite(_shift(hs.half, off))
            bfull = sheets.sprite(_shift(hs.blink_full, off))
            bhalf = sheets.sprite(_shift(hs.blink_half, off))
            unders: list[tuple[str, list[np.ndarray]]] = [("none", [])]
            if blink:
                unders += [("bfull", [bfull] if bfull is not None else []), ("bhalf", [bhalf] if bhalf is not None else [])]
            for under, ulayers in unders:
                tops: list[tuple[str, np.ndarray | None]] = [("none", None), ("full", full), ("half", half)]
                if variant == "normal":
                    tops += [("abs_full", sheets.sprite(hs.absorption_full)), ("abs_half", sheets.sprite(hs.absorption_half))]
                for top, spr in tops:
                    if top != "none" and spr is None:
                        continue
                    layers = [cont, *ulayers] + ([spr] if spr is not None else [])
                    items.append(((top, variant if top in ("full", "half") or under != "none" else "any", blink, under), layers))
    # de-duplicate labels that collapse to the same stack ("none" tops are variant independent without blink)
    seen: dict[Label, list[np.ndarray]] = {}
    for label, layers in items:
        seen.setdefault(label, layers)
    return CompositeSet.build(list(seen.items()), size, size)


def simple_composites(sheets: SpriteSheets, size: int, entries: Sequence[tuple[Label, Sequence[SpriteRef]]]) -> CompositeSet | None:
    items: list[tuple[Label, list[np.ndarray]]] = []
    for label, refs in entries:
        layers = [sheets.sprite(r) for r in refs]
        if any(l is None for l in layers):
            return None
        items.append((label, [l for l in layers if l is not None]))
    return CompositeSet.build(items, size, size)


def food_composites(sheets: SpriteSheets, layout: HudLayout) -> CompositeSet | None:
    st = layout.sprites
    entries: list[tuple[Label, Sequence[SpriteRef]]] = []
    for hunger, bg, full, half in ((False, st.food_background, st.food_full, st.food_half), (True, st.food_background_hunger, st.food_full_hunger, st.food_half_hunger)):
        entries += [(("none", hunger), [bg]), (("full", hunger), [bg, full]), (("half", hunger), [bg, half])]
    return simple_composites(sheets, layout.status.icon_size, entries)


def mount_composites(sheets: SpriteSheets, layout: HudLayout) -> CompositeSet | None:
    st = layout.sprites
    return simple_composites(sheets, layout.status.icon_size, [(("none",), [st.mount_container]), (("full",), [st.mount_container, st.mount_full]), (("half",), [st.mount_container, st.mount_half])])


def armor_composites(sheets: SpriteSheets, layout: HudLayout) -> CompositeSet | None:
    st = layout.sprites
    return simple_composites(sheets, layout.status.icon_size, [(("none",), [st.armor_empty]), (("half",), [st.armor_half]), (("full",), [st.armor_full])])


def air_composites(sheets: SpriteSheets, layout: HudLayout) -> CompositeSet | None:
    st = layout.sprites
    return simple_composites(sheets, layout.status.icon_size, [(("full",), [st.air_full]), (("popping",), [st.air_popping])])


# -- row results -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class HeartsRead:
    visible: bool
    health: int | None = None  # half-heart points
    absorption: int | None = None
    max_health: int | None = None
    rows: int | None = None
    variant: str | None = None  # normal | poison | wither (hearts colour)
    blinking: bool = False  # recent damage
    confidence: float = 0.0
    detail: str = ""


@dataclass(frozen=True)
class CountRow:
    """A row read as 2 x full + half (hunger, armour, mount) or a bubble count (air)."""

    visible: bool
    value: int | None = None
    confidence: float = 0.0
    slots_matched: int = 0
    flags: dict[str, object] = field(default_factory=dict)
    detail: str = ""


def _filled(c: SlotClass) -> bool:
    """A heart slot showing a heart top (health or absorption), not a bare container (which a dark
    scene can imitate)."""
    return c.label is not None and c.label[0] != "none"


def _points(tops: Sequence[str], full: str = "full", half: str = "half") -> int | None:
    """2 x full + half for a row that must read full..., [half], none... from its start."""
    seen_partial = False
    total = 0
    for t in tops:
        if t == full and not seen_partial:
            total += 2
        elif t == half and not seen_partial:
            total += 1
            seen_partial = True
        elif t == "none":
            seen_partial = True
        else:
            return None
    return total


class StatusBarReader:
    """Hearts, armour, hunger, mount hearts and air from the HUD.

    ``chat`` (the overlay chat layout) lets the armour reader see through the newest chat
    line: in 1.16.1 its translucent background (rows ``sh - 49 .. sh - 41``) lies exactly on
    the armour row of a one-row health bar.
    """

    CLEAR_RATIO = 0.95  # median inside/outside brightness at or above this: no chat background
    CHAT_RATIO = 0.92  # at or below this: a chat background of opacity 1 - ratio
    MIN_PAIRS = 16
    MIN_OUTSIDE = 32.0  # brightness below which a column carries no darkening evidence
    ALPHA_STEP = 0.05

    def __init__(self, sheets: SpriteSheets, layout: HudLayout, chat: ChatLayout | None = None) -> None:
        self.layout = layout
        self.chat = chat
        self.hearts = heart_composites(sheets, layout)
        self.food = food_composites(sheets, layout)
        self.mount = mount_composites(sheets, layout)
        self.armor = armor_composites(sheets, layout)
        self.air = air_composites(sheets, layout)
        tol = layout.tolerances
        self.tol = float(tol.sprite)
        self.accept = float(tol.sprite_accept)

    @property
    def available(self) -> bool:
        return all(c is not None for c in (self.hearts, self.food, self.armor, self.air))

    # -- hearts --------------------------------------------------------------------------------------------------
    def _heart_row(self, pixels: np.ndarray, sw: int, sh: int, scale: int, row: int, rows: int) -> list[SlotClass]:
        assert self.hearts is not None
        per = self.layout.status.icons_per_row
        out = []
        for c in range(per):
            x, y = self.layout.heart_pos(sw, sh, row * per + c, rows)
            out.append(classify_slot(pixels, x, y, scale, self.hearts, self.layout.status.heart_dy, self.tol, self.accept))
        return out

    def read_hearts(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> HeartsRead:
        if self.hearts is None:
            return HeartsRead(False, detail="heart sprites unavailable")
        per = self.layout.status.icons_per_row
        row0 = self._heart_row(pixels, sw, sh, scale, 0, 1)
        if row0[0].label is None:
            return HeartsRead(False, detail="no heart at the first slot")
        best: tuple[int, list[SlotClass]] | None = None
        for rows in range(self.layout.status.max_heart_rows, 1, -1):
            if any(s.label is None for s in row0):
                break  # a second row needs a full first row
            upper: list[SlotClass] = []
            ok = True
            tx, ty = self.layout.heart_pos(sw, sh, (rows - 1) * per, rows)
            if not _filled(classify_slot(pixels, tx, ty, scale, self.hearts, self.layout.status.heart_dy, self.tol, self.accept)):
                continue  # cheap rejection: no filled heart where this many rows would put the top row
            for r in range(1, rows):
                cls_ = self._heart_row(pixels, sw, sh, scale, r, rows)
                # rows above the first carry absorption: every slot shows a heart top, never a bare container
                if not _filled(cls_[0]) or (r < rows - 1 and not all(_filled(s) for s in cls_)):
                    ok = False
                    break
                dys = [s.dy for s in cls_ if s.label is not None]
                if float(np.median(dys)) != 0.0:
                    ok = False  # a whole row found only at an offset: wrong row spacing
                    break
                upper += cls_
            if ok:
                best = (rows, row0 + upper)
                break
        if best is None:
            probe = self._heart_row(pixels, sw, sh, scale, 1, 2)
            if _filled(probe[0]):
                return HeartsRead(True, rows=None, detail="hearts above the first row do not fit any row layout")
            best = (1, row0)
        rows, slots = best
        # slots used: the whole first row, then the filled prefix of the top row
        n = (rows - 1) * per
        top_row = slots[(rows - 1) * per :]
        k = 0
        if rows == 1:
            while k < len(top_row) and top_row[k].label is not None:
                k += 1
        else:
            while k < len(top_row) and _filled(top_row[k]):
                k += 1
        n += k
        used = slots[:n]
        if rows == 1 and k < per:
            # a vanilla player always has a full first row; a gap is occlusion, not missing health
            return HeartsRead(True, rows=rows, detail="unreadable heart slot in the first row")
        if k < per:
            # the slot after the last heart of the top row must not look like a damaged heart
            tx, ty = self.layout.heart_pos(sw, sh, (rows - 1) * per + k, rows)
            if _filled(classify_slot(pixels, tx, ty, scale, self.hearts, self.layout.status.heart_dy, self.tol, 0.6)):
                return HeartsRead(True, rows=rows, detail="partly visible heart after the top row")
        labels = [s.label for s in used]
        assert all(l is not None for l in labels)
        tops = [str(l[0]) for l in labels if l is not None]
        abs_n = 0
        i = n - 1
        while i >= 0 and tops[i] in ("abs_full", "abs_half"):
            abs_n += 1
            i -= 1
        abs_tops = tops[n - abs_n :]
        absorption = 0
        for j, t in enumerate(reversed(abs_tops)):  # drawn from the highest index down
            if t == "abs_half":
                if j != 0:
                    return HeartsRead(True, rows=rows, detail="absorption half heart out of place")
                absorption += 1
            else:
                absorption += 2
        health = _points(tops[: n - abs_n])
        if health is None:
            return HeartsRead(True, rows=rows, detail="hearts break the fill order")
        variants = {str(l[1]) for l in labels if l is not None and l[0] in ("full", "half")}
        variant = variants.pop() if len(variants) == 1 else ("normal" if not variants else None)
        blinking = any(bool(l[2]) for l in labels if l is not None)
        conf = min(s.score for s in used) if used else 0.0
        return HeartsRead(True, health, absorption, 2 * (n - abs_n), rows, variant, blinking, conf)

    # -- hunger / mount ------------------------------------------------------------------------------------------
    def read_food(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> CountRow:
        if self.food is None:
            return CountRow(False, detail="food sprites unavailable")
        cls_ = []
        for i in range(self.layout.status.icons_per_row):
            x, y = self.layout.food_pos(sw, sh, i)
            cls_.append(classify_slot(pixels, x, y, scale, self.food, self.layout.status.food_dy, self.tol, self.accept))
        matched = sum(c.label is not None for c in cls_)
        if matched == 0:
            return CountRow(False, detail="no food row")
        if matched < len(cls_):
            return CountRow(True, None, 0.0, matched, detail="unreadable food slot")
        tops = [str(c.label[0]) for c in cls_ if c.label is not None]
        # the hunger effect shows in the shank colour; empty backgrounds may not tell it apart
        filled = {bool(c.label[1]) for c in cls_ if c.label is not None and c.label[0] != "none"}
        hunger_effect = filled or {bool(c.label[1]) for c in cls_ if c.label is not None}
        value = _points(tops)
        if value is None or len(hunger_effect) != 1:
            return CountRow(True, None, 0.0, matched, detail="food row breaks the fill order")
        return CountRow(True, value, min(c.score for c in cls_), matched, {"hunger_effect": hunger_effect.pop()})

    def read_mount(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> CountRow:
        if self.mount is None:
            return CountRow(False, detail="mount sprites unavailable")
        cls_ = []
        for i in range(self.layout.status.icons_per_row):
            x, y = self.layout.food_pos(sw, sh, i)
            cls_.append(classify_slot(pixels, x, y, scale, self.mount, (0,), self.tol, self.accept))
        if cls_[0].label is None:
            return CountRow(False)
        k = 0
        while k < len(cls_) and cls_[k].label is not None:
            k += 1
        value = _points([str(c.label[0]) for c in cls_[:k] if c.label is not None])
        return CountRow(True, value, min(c.score for c in cls_[:k]), k)

    # -- armour / air -------------------------------------------------------------------------------------------
    def chat_band(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> ChatBand:
        """Look for the newest chat line's background along its bottom edge, left of the status rows.

        The background ends one row below the text's last row; across that edge every column
        of the scene is darkened by the same factor ``1 - alpha``. Columns whose inside unit is
        brighter than the outside one (descender ink) or whose outside is too dark to show a
        darkening are skipped; the median inside/outside ratio decides.
        """
        lay = self.chat
        if lay is None:
            return ChatBand("unknown", detail="no chat layout")
        top = sh - lay.bottom
        y_in = top + lay.line_pitch - 2
        x0 = max(0, lay.x - 2)
        x1 = min(lay.x + lay.width + 4, self.layout.health_origin(sw, sh)[0] - 1, sw)
        if x1 - x0 < self.MIN_PAIRS or y_in + 1 >= sh or y_in < 0:
            return ChatBand("unknown", detail="no free columns beside the status rows")
        both = sample_area(pixels, x0, y_in, x1 - x0, 2, scale)
        if np.isnan(both).any():
            return ChatBand("unknown", detail="chat band outside the frame")
        inside, outside = both[0].max(axis=-1), both[1].max(axis=-1)
        ok = (outside >= self.MIN_OUTSIDE) & (inside <= outside + 20.0)
        n = int(ok.sum())
        if n < self.MIN_PAIRS:
            return ChatBand("unknown", pairs=n, detail="the scene below the chat line is too dark to show a background")
        ratio = float(np.median(inside[ok] / outside[ok]))
        if ratio >= self.CLEAR_RATIO:
            return ChatBand("clear", 0.0, n)
        if ratio <= self.CHAT_RATIO:
            return ChatBand("chat", float(min(lay.background_alpha, max(0.0, 1.0 - ratio))), n, f"chat background (median ratio {ratio:.2f})")
        return ChatBand("unknown", 1.0 - ratio, n, f"inconclusive darkening (median ratio {ratio:.2f})")

    def _alphas(self, band: ChatBand) -> list[float]:
        if band.state == "clear":
            return [0.0]
        top = self.chat.background_alpha if self.chat is not None else 0.5
        if band.state == "chat":
            # the measured opacity, give or take one step (the scene ratio is a good estimate)
            cand = [band.alpha + d * self.ALPHA_STEP for d in (-1.0, -0.5, 0.0, 0.5, 1.0)]
            return sorted({round(min(top, max(0.0, a)), 4) for a in cand})
        steps = int(round(top / self.ALPHA_STEP))
        return [round(i * self.ALPHA_STEP, 4) for i in range(steps + 1)]

    def _fill_mimicked(self, pixels: np.ndarray, x: int, y: int, scale: int, label: Label, alpha: float) -> bool:
        """Could the scene behind an *empty* armour slot imitate this full / half icon's fill?

        The empty sprite is an outline with a transparent interior, so a scene the colour of the
        fill (light clouds, snow, or a bright scene darkened by a chat line) fits a full icon as
        well as an empty one. The scene just above the slot stands in for what the interior would
        show; when the observed fill is that colour (with or without the darkening) the slot is
        ambiguous.
        """
        assert self.armor is not None
        comps = self.armor
        k = comps.labels.index(label)
        k_none = comps.labels.index(("none",))
        fill = comps.constrained[k] & ~comps.constrained[k_none]
        if not fill.any():
            return False
        h, w = comps.lo.shape[1:3]
        obs = sample_centres(pixels, x, y, w, h, scale)
        above = sample_area(pixels, x, y - 1, w, 1, scale)[0]
        if np.isnan(obs).any() or np.isnan(above).any():
            return True
        seen = obs[fill].mean(axis=0)
        ref = np.median(above, axis=0)
        return any(float(np.abs(seen - ref * (1.0 - a)).max()) <= self.tol for a in {0.0, alpha})

    def read_armor(self, pixels: np.ndarray, sw: int, sh: int, scale: int, rows: int) -> CountRow:
        """Armour points; ``rows`` must be the *verified* number of heart rows.

        Zero is a positive claim (the client hides the row at 0 armour), so it is reported only
        when no armour icon is seen *and* the row area is verified free of a chat background;
        otherwise an absent row reads unknown. A drawn row is matched through any chat
        background opacity (each stack blended with black), so armour is read under chat.
        """
        if self.armor is None:
            return CountRow(False, detail="armour sprites unavailable")
        band = self.chat_band(pixels, sw, sh, scale)
        sets = [(a, self.armor.darkened(a)) for a in self._alphas(band)]
        cls_: list[SlotClass] = []
        alphas: list[float] = []
        for i in range(self.layout.status.icons_per_row):
            x, y = self.layout.armor_pos(sw, sh, i, rows)
            best, best_a = SlotClass(None, 0.0, 0), 0.0
            best_key: tuple[float, int, float] = (-1.0, -1, 0.0)
            for a, comps in sets:
                c = classify_slot(pixels, x, y, scale, comps, (0,), self.tol, self.accept)
                if c.label is None:
                    continue
                # equal fits: the more specific stack (a full icon over its bare outline), then the
                # opacity closest to the measured chat background
                key = (round(c.score, 6), int(comps.specificity[comps.labels.index(c.label)]), -abs(a - band.alpha))
                if key > best_key:
                    best, best_a, best_key = c, a, key
            cls_.append(best)
            alphas.append(best_a)
        drawn = [c.label is not None and c.label[0] != "none" for c in cls_]
        flags: dict[str, object] = {"chat": band.state, "darkened": float(np.median(alphas)) if alphas else 0.0}
        if cls_[0].label is None or cls_[0].label[0] == "none":
            # a drawn row starts with a full or half icon: this row is not (visibly) drawn
            if any(drawn):
                return CountRow(True, None, 0.0, sum(c.label is not None for c in cls_), flags, detail="armour icons without a first icon: occluded")
            if band.state == "clear":
                return CountRow(False, 0, 1.0, 0, flags, detail="armour row not drawn (0 armour)")
            return CountRow(True, None, 0.0, 0, flags, detail=f"armour row not seen, area not verified unobstructed ({band.state}: {band.detail or 'no evidence'})")
        matched = sum(c.label is not None for c in cls_)
        if matched < len(cls_):
            return CountRow(True, None, 0.0, matched, flags, detail="unreadable armour slot")
        for i, (c, a) in enumerate(zip(cls_, alphas)):
            if c.label is not None and c.label[0] != "none":
                x, y = self.layout.armor_pos(sw, sh, i, rows)
                if self._fill_mimicked(pixels, x, y, scale, c.label, a):
                    return CountRow(True, None, 0.0, matched, flags, detail=f"armour slot {i}: the scene could imitate the icon fill (empty or filled)")
        value = _points([str(c.label[0]) for c in cls_ if c.label is not None])
        if value is None:
            return CountRow(True, None, 0.0, matched, flags, detail="armour row breaks the fill order")
        return CountRow(True, value, min(c.score for c in cls_), matched, flags)

    def read_air(self, pixels: np.ndarray, sw: int, sh: int, scale: int) -> CountRow:
        """Full bubbles from the right, then at most one popping bubble; ``visible=False`` when none are drawn."""
        if self.air is None:
            return CountRow(False, detail="air sprites unavailable")
        cls_ = []
        for i in range(self.layout.status.icons_per_row):
            x, y = self.layout.air_pos(sw, sh, i)
            cls_.append(classify_slot(pixels, x, y, scale, self.air, (0,), self.tol, self.accept))
        k = 0
        full = 0
        popping = 0
        while k < len(cls_) and cls_[k].label is not None:
            if cls_[k].label == ("full",):
                if popping:
                    return CountRow(True, None, 0.0, k, detail="air bubbles out of order")
                full += 1
            else:
                popping += 1
            k += 1
        if k == 0:
            return CountRow(False, detail="no air bubbles drawn")
        if any(c.label is not None for c in cls_[k:]) or popping > 1:
            return CountRow(True, None, 0.0, k, detail="air bubbles out of order")
        return CountRow(True, full, min(c.score for c in cls_[:k]), k, {"popping": popping})
