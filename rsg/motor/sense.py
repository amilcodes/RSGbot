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
from rsg.core.provenance import Provenance
from rsg.core.units import BlockPos, Dimension, Facing, Vec3

FOV_EXTRA_KEY = "perception.fov_detected"
"""Observation extras key under which perception may publish the FOV read from the options
screen or measured from the frame. Motor treats it as the only FOV verification."""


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
    def targeted_fluid(self) -> tuple[BlockPos, str] | None:
        f = self.f3
        if f is None or f.targeted_fluid is None or f.targeted_fluid_id is None:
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
        """The hazard channel was read (and is at or above the confidence floor).

        An unknown channel is *not* "no hazards": callers that consult hazards must fail
        closed (sneak, slow down, or refuse) when this is ``False``.
        """
        return self.hazards is not None

    def hazards_of(self, *kinds: HazardKind) -> list[HazardObservation]:
        """Hazards of the given kinds; ``[]`` both for "none seen" and for an unknown channel
        (check :attr:`hazards_known` before treating ``[]`` as safe)."""
        return [h for h in (self.hazards or ()) if h.kind in kinds]

    def slot_known(self) -> bool:
        """The hotbar and the selected slot were read (so :meth:`held` is meaningful)."""
        return self.hotbar is not None and self.selected_slot is not None

    @property
    def subtitles(self) -> tuple[Subtitle, ...] | None:
        return self.value(ObsChannel.SUBTITLES)

    def subtitle(self, key: str) -> Subtitle | None:
        for s in self.subtitles or ():
            if s.key == key:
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


def provenance_of(snap: Snapshot, channel: ObsChannel) -> Provenance:
    return snap.reading(channel).provenance


def slot_matches(s: SlotReading | None, item: str, variant: str | None = None, *, any_variant: bool = False) -> bool:
    return s is not None and s.stack is not None and s.stack.item == item and (any_variant or s.stack.variant == variant)
