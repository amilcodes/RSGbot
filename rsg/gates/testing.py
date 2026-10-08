"""Test builders for gate scenarios (used by tests/gates and by other modules' tests).

Never used at run time. Everything builds real core objects (WorldView, SkillSpec,
ledger snapshots) so the gates see exactly what the world model would hand them.
"""

from typing import Any, Iterable, Mapping

from pydantic import BaseModel

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.items import ItemId
from rsg.core.ledger import (
    CoordEntry,
    CoordinateBookSnapshot,
    CoordKind,
    EntryStatus,
    InventoryItem,
    InventorySnapshot,
    MilestoneRecord,
    MilestoneSnapshot,
)
from rsg.core.observation import Detection, HazardKind, HazardObservation, HudState, Reading
from rsg.core.predicates import PredicateSpec
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.skill import RiskClass, SkillContext, SkillRegistry, SkillSpec
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view
from rsg.core.units import Dimension, Vec3


class StubSkill:
    """A registrable skill that only carries a spec. Running it is a test error."""

    def __init__(self, spec: SkillSpec) -> None:
        self.spec = spec

    async def run(self, ctx: SkillContext) -> Any:
        raise NotImplementedError(f"{self.spec.name} is a gate-test stub")

    async def safe_idle(self, ctx: SkillContext) -> None:
        return None


def make_spec(
    name: str,
    *,
    tags: Iterable[str] = (),
    phases: Iterable[str] = (),
    risk: RiskClass = RiskClass.LOW,
    preconditions: Iterable[PredicateSpec] = (),
    required_capabilities: Iterable[str] = (),
    milestones: Iterable[str] = (),
    params_model: type[BaseModel] | None = None,
    summary: str | None = None,
) -> SkillSpec:
    return SkillSpec(
        name=name,
        summary=summary or f"test skill {name}",
        phases=tuple(phases),
        params_model=params_model,
        default_tick_budget=200,
        max_tick_budget=2000,
        required_capabilities=tuple(required_capabilities),
        preconditions=tuple(preconditions),
        gate_tags=tuple(tags),
        risk=risk,
        milestones=tuple(milestones),
    )


def skill_registry(*specs: SkillSpec) -> SkillRegistry:
    reg = SkillRegistry()
    for s in specs:
        reg.register(StubSkill(s))
    return reg


def reading(value: Any, provenance: Provenance = Provenance.SIM, *, confidence: float = 1.0, source: str = "test") -> Reading[Any]:
    """An OK reading (use Reading.unknown / LOW_CONFIDENCE / STALE explicitly for other cases)."""
    return Reading.ok(value, provenance=provenance, stamp=Stamp(tick=0, wall=0.0), source=source, confidence=confidence)


def det(
    cls: str,
    distance: float | None = None,
    *,
    tags: Iterable[str] = (),
    confidence: float = 0.95,
    yaw: float | None = None,
) -> Detection:
    return Detection(cls=cls, distance_est=distance, tags=tuple(tags), confidence=confidence, yaw_offset_deg=yaw)


def hazard(
    kind: HazardKind, distance: float | None, *, depth: float | None = None, yaw: float | None = None, confidence: float = 0.95
) -> HazardObservation:
    return HazardObservation(kind=kind, distance_est=distance, depth_blocks=depth, yaw_offset_deg=yaw, confidence=confidence)


def milestones(*ids: str, phase: str = "dragon", provenance: Provenance = Provenance.SIM) -> MilestoneSnapshot:
    ev = Evidence(kind=EvidenceKind.STATE, provenance=provenance, stamp=Stamp(), source="test", summary="test milestone")
    return MilestoneSnapshot(records=tuple(MilestoneRecord(milestone_id=i, phase=phase, reached_at=Stamp(), evidence=(ev,)) for i in ids))


def inventory(counts: Mapping[ItemId | tuple[ItemId, str | None], int], provenance: Provenance = Provenance.SIM) -> InventorySnapshot:
    items = []
    for k, n in counts.items():
        item, variant = (k, None) if isinstance(k, str) else k
        if n > 0:
            items.append(InventoryItem(item=item, variant=variant, count=n, verified_at=Stamp(), provenance=provenance))
    return InventorySnapshot(items=tuple(items), known=True, last_full_verify=Stamp())


def coord(
    kind: CoordKind,
    dimension: Dimension,
    pos: Vec3,
    *,
    attrs: Mapping[str, Any] | None = None,
    entry_id: str | None = None,
    confidence: float = 1.0,
    wall: float = 0.0,
    provenance: Provenance = Provenance.LEDGER,
) -> CoordEntry:
    return CoordEntry(
        entry_id=entry_id or f"{kind.value}-test",
        kind=kind,
        dimension=dimension,
        pos=pos,
        confidence=confidence,
        provenance=provenance,
        stamp=Stamp(wall=wall),
        proposer="test",
        status=EntryStatus.ACCEPTED,
        attrs=dict(attrs or {}),
    )


def _wrap(v: Any, provenance: Provenance) -> Reading[Any]:
    return v if isinstance(v, Reading) else reading(v, provenance)


def gate_view(
    *,
    mode: RunMode = RunMode.OFFLINE_SIM,
    provenance: Provenance = Provenance.SIM,
    dimension: Dimension | Reading[Any] | None = None,
    position: Vec3 | Reading[Any] | None = None,
    detections: Iterable[Detection] | Reading[Any] | None = None,
    hazards: Iterable[HazardObservation] | Reading[Any] | None = None,
    f3: Any = None,
    hud: HudState | Reading[Any] | None = None,
    extras: Mapping[str, Any] | None = None,
    reached: Iterable[str] = (),
    inventory_snapshot: InventorySnapshot | None = None,
    coords: Iterable[CoordEntry] = (),
    phase: str | None = None,
    stage_epoch: int = 0,
    seq: int = 1,
) -> Any:
    """A WorldView with the given channels OK (provenance ``provenance``); everything else UNAVAILABLE."""
    fields: dict[str, Any] = {}
    if dimension is not None:
        fields["dimension"] = _wrap(dimension, provenance)
    if position is not None:
        fields["position"] = _wrap(position, provenance)
    if detections is not None:
        fields["detections"] = detections if isinstance(detections, Reading) else reading(tuple(detections), provenance)
    if hazards is not None:
        fields["hazards"] = hazards if isinstance(hazards, Reading) else reading(tuple(hazards), provenance)
    if f3 is not None:
        fields["f3"] = _wrap(f3, provenance)
    if hud is not None:
        fields["hud"] = _wrap(hud, provenance)
    if extras:
        fields["extras"] = {k: _wrap(v, provenance) for k, v in extras.items()}
    if reached:
        fields["milestones"] = milestones(*reached, provenance=provenance)
    if inventory_snapshot is not None:
        fields["inventory"] = inventory_snapshot
    coords = tuple(coords)
    if coords:
        fields["coords"] = CoordinateBookSnapshot(entries=coords)
    return make_view(mode, seq=seq, phase=phase, stage_epoch=stage_epoch, **fields)
