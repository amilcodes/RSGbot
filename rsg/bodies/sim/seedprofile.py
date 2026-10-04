"""Per-seed world variation drawn from the research distributions.

A :class:`SeedProfile` is a pure function of (seed, facts). It lists what the world
contains so tests can reason about scenario variety without generating terrain:

* Overworld (toy priors, ``sim.structures.overworld``): village, shipwreck (with a
  treasure map and its buried treasure at the fact chunk offset), ruined portal, surface
  lava pool; each present or absent, at a sampled distance and bearing from spawn.
* Strongholds (facts): ``stronghold.first_ring_count`` at equal angular spacing, each at a
  distance drawn from ``stronghold.first_ring_radius``; the starter-staircase chunk; the
  portal-room depth from ``sim.stronghold.portal_depth_pmf`` (calibrated to
  ``stronghold.portal_room_distance``); 12 frames each prefilled with
  ``end_portal.frame_prefilled_chance``.
* End: the arrival situation (``sim.end.arrival``) and the enderman population.
* Nether (lazy, :class:`NetherPlanner`): one structure per ``nether.region_size`` region,
  a fortress with ``nether.fortress_probability``, else a bastion of a uniform
  ``bastion.types`` type that fails when its spot lies in basalt deltas
  (``nether.bastion_fails_in_basalt_deltas``), placed within a 23-chunk offset range.
"""

import math
import random
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .rng import hash_ints
from .rules import SimRules

__all__ = ["EndArrival", "NetherPlanner", "NetherRegion", "OverworldStructure", "SeedProfile", "StrongholdPlan"]


class OverworldStructure(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: str  # village | shipwreck | buried_treasure | ruined_portal | lava_pool
    x: int
    z: int
    attrs: dict[str, Any] = Field(default_factory=dict)


class StrongholdPlan(BaseModel):
    model_config = ConfigDict(frozen=True)

    index: int
    angle_deg: float
    distance: float
    chunk: tuple[int, int]  # starter-staircase chunk
    floor_y: int  # floor of the starter room
    portal_depth: int  # rooms from the start room to the portal room
    prefilled: tuple[bool, ...]  # 12 frames

    @property
    def eye_target(self) -> tuple[float, float]:
        return (self.chunk[0] * 16 + 8.0, self.chunk[1] * 16 + 8.0)


class EndArrival(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: str  # open | gap | overhang | buried_shallow | buried_deep
    gap: int = 0
    depth: int = 0


class NetherRegion(BaseModel):
    model_config = ConfigDict(frozen=True)

    rx: int
    rz: int
    kind: str  # fortress | bastion | none
    x: int
    z: int
    bastion_type: str | None = None
    failed_reason: str | None = None


def _pmf_draw(rng: random.Random, pmf: dict[Any, float]) -> Any:
    u = rng.random() * sum(float(v) for v in pmf.values())
    acc = 0.0
    for k, v in pmf.items():
        acc += float(v)
        if u < acc:
            return k
    return list(pmf)[-1]


class SeedProfile(BaseModel):
    model_config = ConfigDict(frozen=True)

    seed: int
    world_spawn: tuple[int, int]
    overworld: tuple[OverworldStructure, ...]
    strongholds: tuple[StrongholdPlan, ...]
    end_arrival: EndArrival
    end_endermen: int

    @classmethod
    def from_seed(cls, seed: int, rules: SimRules) -> "SeedProfile":
        rng = random.Random(hash_ints(seed, "seedprofile"))
        pri = rules.table("structures.overworld")
        spread = int(pri["spawn_spread"])
        sx, sz = rng.randint(-spread, spread), rng.randint(-spread, spread)
        ow: list[OverworldStructure] = []
        for kind in ("village", "shipwreck", "ruined_portal", "surface_lava_pool"):
            spec = pri[kind]
            if rng.random() >= float(spec["p"]):
                continue
            ang = rng.random() * 2 * math.pi
            dist = rng.uniform(float(spec["dist"][0]), float(spec["dist"][1]))
            x, z = int(sx + math.cos(ang) * dist), int(sz + math.sin(ang) * dist)
            name = "lava_pool" if kind == "surface_lava_pool" else kind
            attrs: dict[str, Any] = {"bearing_from_spawn_deg": round(math.degrees(ang), 2), "distance": round(dist, 1)}
            if name == "lava_pool":
                lo, hi = spec["size"]
                attrs["size"] = (rng.randint(int(lo), int(hi)), rng.randint(int(lo), int(hi)))
            ow.append(OverworldStructure(kind=name, x=x, z=z, attrs=attrs))
            if name == "shipwreck":
                bang = rng.random() * 2 * math.pi
                bd = rng.uniform(80, 220)
                bx, bz = int(x + math.cos(bang) * bd), int(z + math.sin(bang) * bd)
                ox, oz = rules.value("buried_treasure.chunk_offset")
                cx, cz = bx >> 4, bz >> 4
                ow.append(OverworldStructure(kind="buried_treasure", x=cx * 16 + int(ox), z=cz * 16 + int(oz), attrs={"from_shipwreck": True}))
        # strongholds: first ring
        lo, hi = rules.stronghold_band
        n = int(rules.num("stronghold.first_ring_count"))
        sh_cfg = rules.table("stronghold")
        p_frame = rules.num("end_portal.frame_prefilled_chance")
        base = rng.random() * 2 * math.pi
        shs: list[StrongholdPlan] = []
        for i in range(n):
            ang = base + i * 2 * math.pi / n
            dist = rng.uniform(lo, hi)
            cx = int(math.floor(math.cos(ang) * dist / 16.0))
            cz = int(math.floor(math.sin(ang) * dist / 16.0))
            y = rng.randint(int(sh_cfg["y_range"][0]), int(sh_cfg["y_range"][1]))
            depth = int(_pmf_draw(rng, sh_cfg["portal_depth_pmf"]))
            pre = tuple(rng.random() < p_frame for _ in range(12))
            shs.append(StrongholdPlan(index=i, angle_deg=round(math.degrees(ang) % 360, 3), distance=round(dist, 2), chunk=(cx, cz), floor_y=y, portal_depth=depth, prefilled=pre))
        arr = rules.table("end.arrival")
        kind = str(_pmf_draw(rng, arr["kinds"]))
        gap = rng.randint(int(arr["gap_blocks"][0]), int(arr["gap_blocks"][1])) if kind == "gap" else 0
        depth = 0
        if kind == "buried_shallow":
            depth = rng.randint(*map(int, arr["buried_shallow_depth"]))
        elif kind == "buried_deep":
            depth = rng.randint(*map(int, arr["buried_deep_depth"]))
        elo, ehi = rules.table("worldgen.end")["endermen"]
        return cls(
            seed=seed,
            world_spawn=(sx, sz),
            overworld=tuple(ow),
            strongholds=tuple(shs),
            end_arrival=EndArrival(kind=kind, gap=gap, depth=depth),
            end_endermen=rng.randint(int(elo), int(ehi)),
        )

    def structure(self, kind: str) -> OverworldStructure | None:
        return next((s for s in self.overworld if s.kind == kind), None)

    def nearest_stronghold(self, x: float, z: float) -> StrongholdPlan:
        return min(self.strongholds, key=lambda s: math.hypot(s.eye_target[0] - x, s.eye_target[1] - z))

    def summary(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "world_spawn": self.world_spawn,
            "overworld": [s.kind for s in self.overworld],
            "strongholds": [(s.chunk, round(s.distance), s.portal_depth, sum(s.prefilled)) for s in self.strongholds],
            "end_arrival": self.end_arrival.kind,
        }


class NetherPlanner:
    """Deterministic one-structure-per-region Nether placement."""

    def __init__(self, seed: int, rules: SimRules, biome_at: Any) -> None:
        self.seed = seed
        self.rules = rules
        self.size = int(rules.num("nether.region_size"))
        self.p_fortress = rules.num("nether.fortress_probability")
        self.types = [str(t) for t in rules.value("bastion.types")]
        self.fail_in_deltas = rules.value("nether.bastion_fails_in_basalt_deltas") is True
        self.biome_at = biome_at
        self._cache: dict[tuple[int, int], NetherRegion] = {}
        chunks = self.size // 16
        self.offset_chunks = max(1, chunks - 4)  # 27-chunk spacing, 4-chunk separation -> 23 offsets

    def region_of(self, x: float, z: float) -> tuple[int, int]:
        return (math.floor(x / self.size), math.floor(z / self.size))

    def region(self, rx: int, rz: int) -> NetherRegion:
        key = (rx, rz)
        r = self._cache.get(key)
        if r is not None:
            return r
        rng = random.Random(hash_ints(self.seed, "nether.region", rx, rz))
        ox = rng.randrange(self.offset_chunks)
        oz = rng.randrange(self.offset_chunks)
        x = rx * self.size + ox * 16 + 8
        z = rz * self.size + oz * 16 + 8
        if rng.random() < self.p_fortress:
            r = NetherRegion(rx=rx, rz=rz, kind="fortress", x=x, z=z)
        else:
            bt = self.types[rng.randrange(len(self.types))]
            if self.fail_in_deltas and self.biome_at(x, z) == "basalt_deltas":
                r = NetherRegion(rx=rx, rz=rz, kind="none", x=x, z=z, bastion_type=bt, failed_reason="basalt_deltas")
            else:
                r = NetherRegion(rx=rx, rz=rz, kind="bastion", x=x, z=z, bastion_type=bt)
        self._cache[key] = r
        return r

    def around(self, x: float, z: float, radius_regions: int = 1) -> list[NetherRegion]:
        rx, rz = self.region_of(x, z)
        return [self.region(rx + i, rz + j) for i in range(-radius_regions, radius_regions + 1) for j in range(-radius_regions, radius_regions + 1)]
