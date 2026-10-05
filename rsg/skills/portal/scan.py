"""Looking for lava: camera sweeps that collect lava cells from the hazard channel.

The hazard channel reports visible lava with its surface position (perception projects it;
on SimBody it is the visible lava blocks in range). A sweep turns the camera through a set of
yaws and pitches and keeps every lava cell it saw, plus the estimated positions of distant
lava cues the detector reports (``hazard.lava``, ``structure.lava_pool``, ``block.minecraft.lava``)
that are still too far for the hazard channel. An unknown hazard channel is never "no lava":
the sweep says how many captures had it unreadable.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.observation import ObsChannel
from rsg.core.units import BlockPos, Facing, Vec3, wrap_degrees
from rsg.motor.context import F3
from rsg.motor.reflexes.skills import estimate_position

from ..overworld.base import FieldRun
from .pool import lava_cells_from_hazards

LAVA_CUE_CLASSES: tuple[str, ...] = ("hazard.lava", "structure.lava_pool", "block.minecraft.lava")
HAZARDS = ObsChannel.HAZARDS


@dataclass
class LavaSweep:
    cells: set[BlockPos] = field(default_factory=set)
    cues: list[Vec3] = field(default_factory=list)
    unknown_captures: int = 0
    captures: int = 0
    evidence: list[Evidence] = field(default_factory=list)


async def sweep_for_lava(run: FieldRun, *, pitches: tuple[float, ...], step_deg: float, center_yaw: float | None = None, span_deg: float = 360.0) -> LavaSweep:
    """Turn through ``span_deg`` of yaw around ``center_yaw`` (default: all round) at each pitch."""
    out = LavaSweep()
    s = await run.snap(F3, HAZARDS)
    base = center_yaw if center_yaw is not None else (s.facing.yaw if s.facing is not None else 0.0)
    n = max(1, int(round(span_deg / step_deg)))
    offsets = [0.0] if span_deg <= 0 else [(-span_deg / 2.0 + (k + 0.5) * span_deg / n) if span_deg < 360.0 else k * step_deg for k in range(n)]
    for pitch in pitches:
        for off in offsets:
            yaw = wrap_degrees(base + off)
            r = await run.m.aim.look_to(Facing(yaw, pitch), tol_deg=3.0, stepping=False)
            if not r.ok and r.reason in ("core.death", "motor.f3_unreadable"):
                run.keep(r)
            s = await run.snap(F3, HAZARDS)
            out.captures += 1
            if not s.hazards_known:
                out.unknown_captures += 1
            cells = lava_cells_from_hazards(s.hazards)
            if cells - out.cells:
                ev = s.evidence(HAZARDS, EvidenceKind.READING, f"{len(cells)} lava cells in view")
                if ev is not None:
                    out.evidence.append(ev)
            out.cells |= cells
            for d in s.detections or ():
                if not d.cls.startswith(LAVA_CUE_CLASSES):
                    continue
                p = estimate_position(run.mc, s, d)
                if p is not None and all(q.horizontal_distance(p) > 4.0 for q in out.cues):
                    out.cues.append(p)
                    ev = s.detection_evidence(f"{d.cls} at about {p.x:.0f},{p.y:.0f},{p.z:.0f}")
                    if ev is not None:
                        out.evidence.append(ev)
    return out


__all__ = ["LAVA_CUE_CLASSES", "LavaSweep", "sweep_for_lava"]
