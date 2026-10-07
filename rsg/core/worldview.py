"""WorldView: the immutable per-tick snapshot every upper layer reads.

Produced once per perception tick by the single owner ``rsg.worldmodel.WorldModel``,
which fuses the Body's Observation, dead reckoning and the ledgers. Readers (gates,
option generator, arbiter, strategist digest, supervisor, skills) never mutate it.

Enforcement: constructing a WorldView validates every reading's provenance against the
run mode (``rsg.core.ruleset.provenance_allowed``). Under RULESET_* a PRIVILEGED,
STATE_LOS or SIM field raises ``PrivilegedChannelForbidden``; under REHEARSAL a
PRIVILEGED field raises, so teacher labels can never reach the student's view.
"""

from typing import Any, Iterator

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .clock import ClockSnapshot
from .errors import PrivilegedChannelForbidden
from .ledger import CoordinateBookSnapshot, InventorySnapshot, MilestoneSnapshot
from .observation import (
    BossBar,
    ChatLine,
    DeathInfo,
    Detection,
    EyeThrow,
    F3Readout,
    HazardObservation,
    HudState,
    PieChart,
    Reading,
    ScreenState,
    Subtitle,
)
from .provenance import Provenance
from .ruleset import RunMode, provenance_allowed
from .stamp import Stamp
from .units import Dimension, Facing, Vec3

READING_FIELDS: tuple[str, ...] = (
    "position",
    "dimension",
    "facing",
    "f3",
    "pie",
    "hud",
    "screen",
    "detections",
    "hazards",
    "subtitles",
    "chat",
    "bossbar",
    "eye",
    "death",
)


class WorldView(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    mode: RunMode
    seq: int = Field(ge=0)
    stamp: Stamp
    clock: ClockSnapshot
    phase: str | None  # supervisor-owned current phase id (rsg.core.knowledge.PhaseId value)
    stage_epoch: int = Field(ge=0)  # incremented on every PhaseChanged; directives carry it

    position: Reading[Vec3]
    dimension: Reading[Dimension]
    facing: Reading[Facing]
    f3: Reading[F3Readout]
    pie: Reading[PieChart]
    hud: Reading[HudState]
    screen: Reading[ScreenState]
    detections: Reading[tuple[Detection, ...]]
    hazards: Reading[tuple[HazardObservation, ...]]
    subtitles: Reading[tuple[Subtitle, ...]]
    chat: Reading[tuple[ChatLine, ...]]
    bossbar: Reading[BossBar]
    eye: Reading[EyeThrow]
    death: Reading[DeathInfo]

    inventory: InventorySnapshot
    coords: CoordinateBookSnapshot
    milestones: MilestoneSnapshot
    extras: dict[str, Reading[Any]] = Field(default_factory=dict)

    @field_validator("extras")
    @classmethod
    def _namespaced(cls, v: dict[str, Reading[Any]]) -> dict[str, Reading[Any]]:
        for k in v:
            if "." not in k or k != k.lower():
                raise ValueError(f"extras key {k!r} must be namespaced lower-case, e.g. 'nether.bastion_bearing'")
        return v

    @model_validator(mode="after")
    def _provenance_guard(self) -> "WorldView":
        def bad(prov: Provenance, where: str) -> None:
            raise PrivilegedChannelForbidden(
                f"WorldView field {where} has provenance {prov.value!r}, not allowed in mode {self.mode.value!r}"
            )

        for name, reading in self.iter_readings():
            if not provenance_allowed(self.mode, reading.provenance):
                bad(reading.provenance, name)
        for item in self.inventory.items:
            if not provenance_allowed(self.mode, item.provenance):
                bad(item.provenance, f"inventory[{item.item}]")
        for e in self.coords.entries:
            if not provenance_allowed(self.mode, e.provenance):
                bad(e.provenance, f"coords[{e.entry_id}]")
        for r in self.milestones.records:
            for ev in r.evidence:
                if not provenance_allowed(self.mode, ev.provenance):
                    bad(ev.provenance, f"milestones[{r.milestone_id}]")
        return self

    # -- helpers -------------------------------------------------------------------------------------
    def iter_readings(self) -> Iterator[tuple[str, Reading[Any]]]:
        for name in READING_FIELDS:
            yield name, getattr(self, name)
        for k, r in self.extras.items():
            yield f"extras[{k}]", r

    def health(self, min_confidence: float = 0.0) -> float | None:
        hud = self.hud.value_or_none(min_confidence)
        return None if hud is None else hud.health

    def hunger(self, min_confidence: float = 0.0) -> int | None:
        hud = self.hud.value_or_none(min_confidence)
        return None if hud is None else hud.hunger

    def in_dimension(self, dim: Dimension) -> bool | None:
        d = self.dimension.value_or_none()
        return None if d is None else d is dim

    def item_count(self, item: str, variant: str | None = None) -> int | None:
        return self.inventory.count(item, variant)

    def detections_of(self, cls_prefix: str) -> list[Detection]:
        dets = self.detections.value_or_none() or ()
        return [d for d in dets if d.cls.startswith(cls_prefix)]

    def subtitle_seen(self, key_or_text: str, within_s: float | None = None) -> bool | None:
        """A key matches in either form (a leading ``subtitles.`` is ignored on both sides); text verbatim."""
        subs = self.subtitles.value_or_none()
        if subs is None:
            return None
        for s in subs:
            if s.matches_key(key_or_text) or s.text == key_or_text:
                if within_s is None or s.age_s is None or s.age_s <= within_s:
                    return True
        return False

    def extra(self, key: str) -> Reading[Any] | None:
        return self.extras.get(key)

    @classmethod
    def unavailable(
        cls,
        mode: RunMode,
        *,
        seq: int = 0,
        stamp: Stamp | None = None,
        clock: ClockSnapshot | None = None,
        phase: str | None = None,
        stage_epoch: int = 0,
        source: str = "worldview.unavailable",
    ) -> "WorldView":
        """A view in which every channel is explicitly UNAVAILABLE (start-up / unconfigured stack)."""
        st = stamp or Stamp()
        ck = clock or ClockSnapshot(
            igt_ticks=0,
            igt_exact=False,
            rta_seconds=0.0,
            paused=False,
            loading=False,
            pause_count=0,
            paused_seconds=0.0,
            day_time_ticks=None,
        )
        un = lambda: Reading.unavailable(provenance=Provenance.ASSUMED, stamp=st, source=source)  # noqa: E731
        return cls(
            mode=mode,
            seq=seq,
            stamp=st,
            clock=ck,
            phase=phase,
            stage_epoch=stage_epoch,
            **{name: un() for name in READING_FIELDS},
            inventory=InventorySnapshot(),
            coords=CoordinateBookSnapshot(),
            milestones=MilestoneSnapshot(),
        )

    def evolve(self, **changes: Any) -> "WorldView":
        """Copy with changes, re-running validation (used by WorldModel and tests)."""
        data = {k: getattr(self, k) for k in type(self).model_fields}
        data.update(changes)
        return type(self)(**data)
