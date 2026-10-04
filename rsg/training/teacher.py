"""Privileged teacher state: what the teacher knows at one frame (training data only).

A :class:`TeacherState` is the per-frame privileged record stored next to a recorded
frame. It feeds three offline consumers and nothing else:

* label projection (``label_projection``): entity and block boxes become 2D
  ``DetectorLabel``s;
* DAgger relabelling (``dagger``): the teacher policy acts on it to produce target actions;
* episode scoring: teacher trackers grade episodes. They are never student inputs.

Sources and provenance (``rsg.core.provenance``):

* ``PRIVILEGED``: unfiltered ground truth, e.g. the rsg-practice mod's ``state.snapshot``
  (:meth:`TeacherState.from_practice_snapshot`) or a full-state Mineflayer teacher;
* ``STATE_LOS``: the line-of-sight-restricted StateBody teacher (the design's default
  teacher, which narrows the privileged-teacher distribution shift);
* ``SIM``: the SimBody toy simulator.

Any other provenance is refused: pixel readings are student inputs, not teacher labels.
Unknown values are ``None`` (the mod's JSON ``null``), never 0 or ``[0, 0, 0]``.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.provenance import Provenance
from rsg.core.units import Dimension, Facing, Vec3
from rsg.perception.detector.labels import TEACHER_PROVENANCES

__all__ = ["TEACHER_PROVENANCES", "TeacherBlock", "TeacherEntity", "TeacherState"]


def _vec(v: Any, name: str) -> tuple[float, float, float] | None:
    if v is None:
        return None
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise ValueError(f"{name} must be [x, y, z] or null")
    out = tuple(float(x) for x in v)
    if not all(math.isfinite(x) for x in out):
        raise ValueError(f"{name} must be finite")
    return out  # type: ignore[return-value]


class TeacherEntity(BaseModel):
    """One entity the teacher knows about, in world coordinates (feet position as on F3)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ref: str  # opaque teacher id (entity id / uuid); never a run-time input
    type_id: str  # namespaced, e.g. "minecraft:blaze"
    pos: tuple[float, float, float] | None = None
    aabb: tuple[float, float, float, float, float, float] | None = None  # minX, minY, minZ, maxX, maxY, maxZ
    attrs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("type_id")
    @classmethod
    def _ns(cls, v: str) -> str:
        if ":" not in v or v != v.lower():
            raise ValueError(f"entity type {v!r} must be a lower-case namespaced id like 'minecraft:blaze'")
        return v

    @field_validator("aabb")
    @classmethod
    def _box(cls, v: tuple[float, ...] | None) -> tuple[float, ...] | None:
        if v is None:
            return None
        if len(v) != 6 or not all(math.isfinite(x) for x in v):
            raise ValueError("aabb must be 6 finite numbers")
        if v[0] > v[3] or v[1] > v[4] or v[2] > v[5]:
            raise ValueError("aabb min must be <= max on every axis")
        return v

    @property
    def name(self) -> str:
        return self.type_id.split(":", 1)[1]

    def feet(self) -> Vec3 | None:
        return None if self.pos is None else Vec3(*self.pos)

    def box_bounds(self) -> tuple[Vec3, Vec3] | None:
        if self.aabb is None:
            return None
        a = self.aabb
        return Vec3(a[0], a[1], a[2]), Vec3(a[3], a[4], a[5])


class TeacherBlock(BaseModel):
    """One block the teacher knows about (integer block coordinates, as the F3 ``Block:`` line)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pos: tuple[int, int, int]
    block_id: str  # "minecraft:lava"
    attrs: dict[str, Any] = Field(default_factory=dict)

    @field_validator("block_id")
    @classmethod
    def _ns(cls, v: str) -> str:
        if ":" not in v or v != v.lower():
            raise ValueError(f"block id {v!r} must be a lower-case namespaced id")
        return v


class TeacherState(BaseModel):
    """Everything the teacher knows at one frame. Training data only; never in a WorldView."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provenance: Provenance
    tick: int | None = None  # game tick of the snapshot (server tick or exact body tick)
    dimension: Dimension | None = None
    feet: tuple[float, float, float] | None = None
    eye: tuple[float, float, float] | None = None  # camera position when the teacher knows it exactly
    facing: tuple[float, float] | None = None  # (yaw, pitch), F3 convention
    sneaking: bool | None = None
    health: float | None = None
    food: int | None = None
    entities: tuple[TeacherEntity, ...] = ()
    blocks: tuple[TeacherBlock, ...] = ()
    los_filtered: bool = False  # True once restricted to what the player could see (see label_projection.los_filter)
    extras: dict[str, Any] = Field(default_factory=dict)  # namespaced teacher-only values (scores, structure starts ...)

    @field_validator("provenance")
    @classmethod
    def _teacher_only(cls, v: Provenance) -> Provenance:
        if v not in TEACHER_PROVENANCES:
            raise ValueError(f"teacher state must be {sorted(p.value for p in TEACHER_PROVENANCES)}, not {v.value!r}")
        return v

    @field_validator("feet", "eye", mode="before")
    @classmethod
    def _v3(cls, v: Any) -> Any:
        return _vec(v, "position")

    @field_validator("facing")
    @classmethod
    def _facing(cls, v: tuple[float, float] | None) -> tuple[float, float] | None:
        if v is None:
            return None
        f = Facing(float(v[0]), float(v[1]))
        return (f.yaw, f.pitch)

    @model_validator(mode="after")
    def _refs_unique(self) -> "TeacherState":
        refs = [e.ref for e in self.entities]
        if len(set(refs)) != len(refs):
            raise ValueError("entity refs must be unique within one teacher state")
        return self

    def facing_obj(self) -> Facing | None:
        return None if self.facing is None else Facing(*self.facing)

    def feet_vec(self) -> Vec3 | None:
        return None if self.feet is None else Vec3(*self.feet)

    def eye_vec(self) -> Vec3 | None:
        return None if self.eye is None else Vec3(*self.eye)

    def entity(self, ref: str) -> TeacherEntity | None:
        for e in self.entities:
            if e.ref == ref:
                return e
        return None

    # -- adapters -------------------------------------------------------------------------------------
    @classmethod
    def from_practice_snapshot(cls, snapshot: Mapping[str, Any]) -> "TeacherState":
        """Parse an rsg-practice ``state.snapshot`` result (PROTOCOL.md section 6.1). Always PRIVILEGED.

        Unknown fields are ignored (protocol rule: clients ignore what they do not know);
        missing or null values stay ``None``.
        """
        player = snapshot.get("player") or {}
        world = snapshot.get("world") or {}
        tick = snapshot.get("server_tick", world.get("server_tick"))
        dim_raw = player.get("dimension")
        dimension = Dimension(dim_raw) if dim_raw in {d.value for d in Dimension} else None
        yaw, pitch = player.get("yaw"), player.get("pitch")
        facing = (float(yaw), float(pitch)) if yaw is not None and pitch is not None else None
        ents: list[TeacherEntity] = []
        for raw in snapshot.get("entities") or ():
            if not isinstance(raw, Mapping) or raw.get("type") is None:
                continue
            ref = raw.get("uuid") or raw.get("id")
            if ref is None:
                continue
            aabb = raw.get("aabb")
            ents.append(
                TeacherEntity(
                    ref=str(ref),
                    type_id=str(raw["type"]),
                    pos=_vec(raw.get("pos"), "entity pos"),
                    aabb=tuple(float(x) for x in aabb) if aabb is not None else None,  # type: ignore[arg-type]
                    attrs=dict(raw.get("attrs") or {}),
                )
            )
        extras: dict[str, Any] = {}
        if snapshot.get("dragon") is not None:
            extras["teacher.dragon"] = snapshot["dragon"]
        if snapshot.get("tick") is not None:
            extras["teacher.tick_status"] = snapshot["tick"]
        return cls(
            provenance=Provenance.PRIVILEGED,
            tick=int(tick) if tick is not None else None,
            dimension=dimension,
            feet=player.get("pos"),
            eye=player.get("eye_pos"),
            facing=facing,
            sneaking=player.get("sneaking"),
            health=player.get("health"),
            food=player.get("food"),
            entities=tuple(ents),
            extras=extras,
        )
