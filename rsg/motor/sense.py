"""Fresh observations for closed-loop primitives, and evidence built from them.

A primitive never trusts what it commanded; it reads what the body perceived afterwards.
:class:`Snapshot` wraps one ``Body.capture()`` with typed accessors that apply the risk
policy's confidence floor and return ``None`` for anything unknown, and builds
:class:`~rsg.core.evidence.Evidence` whose provenance is the reading's own (pixel channels
on a PixelBody, SIM on SimBody, STATE_LOS on StateBody), so the supervisor's
``outcome.credited_in(mode)`` decides what counts in each run mode.

Primitives capture directly from the leased body (perception is shared and needs no lease)
rather than waiting for the WorldModel's next view: in the pause tier the reading must be
taken *before* the Esc menu covers the overlay (see :mod:`rsg.motor.stepping`).
"""

from __future__ import annotations

import re
from typing import Any, Iterable

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.items import SlotReading, SlotState
from rsg.core.observation import (
    ChatLine,
    DeathInfo,
    Detection,
    EyeThrow,
    F3Readout,
    HazardKind,
    HazardObservation,
    HudState,
    ObsChannel,
    Observation,
    Reading,
    ScreenState,
    ScreenType,
    Subtitle,
)
from rsg.core.units import BlockPos, Dimension, Facing, Vec3

_ENTITY_ID = re.compile(r"^minecraft:[a-z0-9_]+$")


def targeted_entity_from_lines(lines: Iterable[str]) -> str | None:
    """The id under F3's "Targeted Entity" heading (1.16.1 DebugHud prints the heading, then the entity type id, only
    while the client's entity pick finds one: an entity a click would hit now, within the 3-block attack reach)."""
    seq = [str(t).strip() for t in lines]
    for i, t in enumerate(seq):
        if t.startswith("Targeted Entit") and i + 1 < len(seq) and _ENTITY_ID.match(seq[i + 1]):
            return seq[i + 1]
    return None

def profiler_chart_from_lines(lines: Iterable[str]) -> bool | None:
    """Whether F3's own help line says the profiler pie chart is shown ("Debug: Pie [shift]: visible" / "hidden"), or
    None when the line is not read. Open, the chart's title shares a text band with "Targeted Entity" at GUI scale 2 and
    that line goes unread (live 2026-10-22: a chart left open by pie_scan held back every swing of every fight)."""
    for t in lines:
        t = str(t)
        if "Pie [shift]:" in t:
            rest = t.split("Pie [shift]:", 1)[1].strip().lower()
            if rest.startswith("visible"):
                return True
            if rest.startswith("hidden"):
                return False
    return None


FOV_EXTRA_KEY = "perception.fov_detected"
"""Observation extras key under which perception may publish the FOV read from the options
screen or measured from the frame. Motor treats it as the only FOV verification."""


EMPTY_FLUID_IDS = frozenset({"minecraft:empty", "empty"})
"""F3 fluid ids that mean "no fluid here"."""


class Snapshot:
    """One observation with typed, confidence-floored accessors (``None`` = unknown)."""

    def __init__(self, obs: Observation, min_confidence: float = 0.0) -> None:
        self.obs = obs
        self.min_confidence = float(min_confidence)

    # -- raw ------------------------------------------------------------------------------------------------
    def reading(self, channel: ObsChannel) -> Reading[Any]:
        return self.obs.get(channel)

    def value(self, channel: ObsChannel) -> Any:
        return self.obs.get(channel).value_or_none(self.min_confidence)

    @property
    def stamp(self) -> Any:
        return self.obs.stamp

    @property
    def hazard_source(self) -> "Snapshot | None":
        """The motor fast path's slow observation (:attr:`Observation.hazard_source`) as a snapshot:
        the frame the HAZARDS reading was taken on, with its own F3 pose (coverage geometry must use
        that view's eye and facing, not this fresher frame's). None: the readings share one frame."""
        src = self.obs.hazard_source
        if src is None:
            return None
        cached = self.__dict__.get("_hazard_source_snap")
        if cached is None or cached.obs is not src:
            cached = Snapshot(src, self.min_confidence)
            self.__dict__["_hazard_source_snap"] = cached
        return cached

    @property
    def tick(self) -> int | None:
        return self.obs.stamp.tick

    # -- F3 ---------------------------------------------------------------------------------------------------
    @property
    def f3(self) -> F3Readout | None:
        return self.value(ObsChannel.F3)

    @property
    def position(self) -> Vec3 | None:
        f = self.f3
        return None if f is None else f.xyz

    @property
    def facing(self) -> Facing | None:
        f = self.f3
        return None if f is None else f.facing

    @property
    def dimension(self) -> Dimension | None:
        f = self.f3
        return None if f is None else f.dimension

    @property
    def block(self) -> BlockPos | None:
        f = self.f3
        if f is None:
            return None
        if f.block is not None:
            return f.block
        return None if f.xyz is None else f.xyz.block()

    @property
    def targeted_block(self) -> BlockPos | None:
        f = self.f3
        return None if f is None else f.targeted_block

    @property
    def targeted_block_id(self) -> str | None:
        f = self.f3
        return None if f is None else f.targeted_block_id

    @property
    def targeted_entity(self) -> str | None:
        """The entity a click would hit now (F3 "Targeted Entity"), or None (live 2026-10-20 RSG-7: fights swung at the
        grass when the tracked box sagged off a cow)."""
        f = self.f3
        return None if f is None else targeted_entity_from_lines(f.raw_lines)

    @property
    def profiler_chart(self) -> bool | None:
        """F3's "Debug: Pie [shift]" state: True when the profiler pie chart is shown (:func:`profiler_chart_from_lines`)."""
        f = self.f3
        return None if f is None else profiler_chart_from_lines(f.raw_lines)

    @property
    def targeted_fluid(self) -> tuple[BlockPos, str] | None:
        """The fluid under the crosshair, or None. The 1.16.1 overlay prints "Targeted Fluid" for
        every block the fluid ray reaches, with ``minecraft:empty`` when it holds no fluid: that is
        no fluid (live S1 2026-10-06: every solid cell probed as FLUID "minecraft:empty", so
        staircase steps were never cleared and stone around the feet was never found)."""
        f = self.f3
        if f is None or f.targeted_fluid is None or f.targeted_fluid_id is None or f.targeted_fluid_id in EMPTY_FLUID_IDS:
            return None
        return f.targeted_fluid, f.targeted_fluid_id

    # -- HUD --------------------------------------------------------------------------------------------------
    @property
    def hud(self) -> HudState | None:
        return self.value(ObsChannel.HUD)

    @property
    def health(self) -> float | None:
        h = self.hud
        return None if h is None else h.health

    @property
    def hunger(self) -> int | None:
        h = self.hud
        return None if h is None else h.hunger

    @property
    def selected_slot(self) -> int | None:
        h = self.hud
        return None if h is None else h.selected_slot

    @property
    def hotbar(self) -> tuple[SlotReading, ...] | None:
        h = self.hud
        if h is None or len(h.hotbar) != 9:
            return None
        return h.hotbar

    def held(self) -> SlotReading | None:
        hb, sel = self.hotbar, self.selected_slot
        if hb is None or sel is None:
            return None
        return hb[sel]

    def held_item(self) -> str | None:
        s = self.held()
        return None if s is None or s.stack is None else s.stack.item

    def hotbar_index_of(self, item: str, variant: str | None = None, *, any_variant: bool = False) -> int | None:
        hb = self.hotbar
        if hb is None:
            return None
        for i, s in enumerate(hb):
            if s.state is SlotState.STACK and s.stack is not None and s.stack.item == item and (any_variant or s.stack.variant == variant):
                return i
        return None

    def hotbar_count(self, item: str, variant: str | None = None, *, any_variant: bool = False) -> int | None:
        """Total count of ``item`` across the nine hotbar slots; ``None`` if any slot is unreadable."""
        hb = self.hotbar
        if hb is None or any(s.state is SlotState.UNKNOWN for s in hb):
            return None
        return sum(
            s.stack.count for s in hb if s.stack is not None and s.stack.item == item and (any_variant or s.stack.variant == variant)
        )

    @property
    def offhand(self) -> SlotReading | None:
        h = self.hud
        return None if h is None else h.offhand

    # -- screen -----------------------------------------------------------------------------------------------
    @property
    def screen(self) -> ScreenState | None:
        return self.value(ObsChannel.SCREEN)

    @property
    def screen_type(self) -> ScreenType | None:
        s = self.screen
        return None if s is None else s.screen

    # -- world channels ---------------------------------------------------------------------------------------
    @property
    def detections(self) -> tuple[Detection, ...] | None:
        return self.value(ObsChannel.DETECTIONS)

    def detections_of(self, cls_prefix: str) -> list[Detection]:
        return [d for d in (self.detections or ()) if d.cls.startswith(cls_prefix)]

    @property
    def hazards(self) -> tuple[HazardObservation, ...] | None:
        return self.value(ObsChannel.HAZARDS)

    @property
    def hazards_known(self) -> bool:
        """The hazard channel vouches for the WHOLE surroundings: read at or above the
        confidence floor and not limited to the view (no coverage attached).

        An unknown channel is *not* "no hazards": callers that consult hazards must fail
        closed (sneak, slow down, or refuse) when this is ``False``. A pixel reading carries a
        coverage (:attr:`hazard_coverage`: only the visible, unobstructed part of the view was
        checked) and is never "known" here; coverage-aware callers (:mod:`rsg.motor.hazards`)
        verify the area they need instead.
        """
        return self.hazards is not None and self.raw_hazard_coverage is None

    @property
    def raw_hazard_coverage(self) -> Any | None:
        """The coverage the HAZARDS payload carries (any confidence), or None (plain tuple / unknown)."""
        r = self.obs.get(ObsChannel.HAZARDS)
        if not r.known:
            return None
        cov = getattr(r.value, "coverage", None)
        return cov if cov is not None and hasattr(cov, "sees_many") else None

    @property
    def hazard_coverage(self) -> Any | None:
        """The part of the view the hazard reading verified, when its in-view confidence is at
        or above the floor (``None`` otherwise). Duck-typed
        (:class:`rsg.perception.vision.coverage.HazardCoverage`): ``kinds``, ``confidence``,
        ``checks(*kinds)``, ``sees_many(eye, facing, points)``, ``regions``, ``locate(...)``."""
        cov = self.raw_hazard_coverage
        if cov is None or float(getattr(cov, "confidence", 0.0)) < self.min_confidence:
            return None
        return cov

    def hazards_of(self, *kinds: HazardKind) -> list[HazardObservation]:
        """Hazards of the given kinds; ``[]`` both for "none seen" and for an unknown channel
        (check :attr:`hazards_known` before treating ``[]`` as safe)."""
        return [h for h in (self.hazards or ()) if h.kind in kinds]

    def hazard_items(self, *kinds: HazardKind) -> list[HazardObservation]:
        """EVIDENCE of hazards of the given kinds at any confidence (a low-confidence or
        view-limited reading still proves what it saw). Never use ``[]`` as "safe"."""
        r = self.obs.get(ObsChannel.HAZARDS)
        if not r.known or not isinstance(r.value, (tuple, list)):
            return []
        return [h for h in r.value if isinstance(h, HazardObservation) and h.kind in kinds]

    def slot_known(self) -> bool:
        """The hotbar and the selected slot were read (so :meth:`held` is meaningful)."""
        return self.hotbar is not None and self.selected_slot is not None

    @property
    def subtitles(self) -> tuple[Subtitle, ...] | None:
        return self.value(ObsChannel.SUBTITLES)

    def subtitle(self, key: str) -> Subtitle | None:
        """The first line carrying ``key`` in either form (``subtitles.`` language key or the stem pixels emit)."""
        for s in self.subtitles or ():
            if s.matches_key(key):
                return s
        return None

    @property
    def chat(self) -> tuple[ChatLine, ...] | None:
        return self.value(ObsChannel.CHAT)

    @property
    def eye(self) -> EyeThrow | None:
        return self.value(ObsChannel.EYE_TRACK)

    @property
    def death(self) -> DeathInfo | None:
        return self.value(ObsChannel.DEATH)

    @property
    def dead(self) -> bool | None:
        d = self.death
        return None if d is None else d.dead

    def fov(self) -> float | None:
        r = self.obs.extras.get(FOV_EXTRA_KEY)
        if r is None:
            return None
        v = r.value_or_none(self.min_confidence)
        return float(v) if isinstance(v, (int, float)) else None

    # -- evidence ---------------------------------------------------------------------------------------------
    def evidence(
        self,
        channel: ObsChannel,
        kind: EvidenceKind,
        summary: str,
        *,
        before: Any = None,
        after: Any = None,
    ) -> Evidence | None:
        """Evidence from this snapshot's ``channel`` reading, or ``None`` if the reading is not known.

        Provenance, stamp and source are the reading's own, never upgraded.
        """
        r = self.obs.get(channel)
        if not r.known or r.confidence < self.min_confidence:
            return None
        return Evidence(kind=kind, provenance=r.provenance, stamp=r.stamp, source=r.source, summary=summary[:300], before=before, after=after)

    def f3_evidence(self, summary: str, *, before: Any = None, after: Any = None) -> Evidence | None:
        return self.evidence(ObsChannel.F3, EvidenceKind.READING, summary, before=before, after=after)

    def hud_evidence(self, summary: str, *, before: Any = None, after: Any = None, kind: EvidenceKind = EvidenceKind.HUD_CHANGE) -> Evidence | None:
        return self.evidence(ObsChannel.HUD, kind, summary, before=before, after=after)

    def screen_evidence(self, summary: str, *, before: Any = None, after: Any = None, kind: EvidenceKind = EvidenceKind.SCREEN) -> Evidence | None:
        return self.evidence(ObsChannel.SCREEN, kind, summary, before=before, after=after)

    def detection_evidence(self, summary: str, *, before: Any = None, after: Any = None) -> Evidence | None:
        return self.evidence(ObsChannel.DETECTIONS, EvidenceKind.DETECTION, summary, before=before, after=after)


def keep(evidence: Iterable[Evidence | None]) -> list[Evidence]:
    """Drop the ``None`` entries of an evidence list."""
    return [e for e in evidence if e is not None]
