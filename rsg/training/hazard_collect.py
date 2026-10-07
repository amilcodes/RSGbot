"""Hazard-detector data collection on the practice instance (TRAINING / TRAINER only).

The practice mod already projects exact screen boxes for every entity and lava / fire block
(``labels`` channel, PROTOCOL.md section 8; ``rsg.training.practice_labels``). This module turns
that stream into detector episodes made for the hazard classes (``hazard_detector.HAZARD_CLASSES``):

1. a scenario puts the player in a real place (fortress, bastion, Nether wastes, Overworld spawn);
2. the player is made damage-proof (resistance / fire resistance, particles hidden) and every
   shot summons 0-4 hazards in front of the camera (tagged ``rsgc``; fireballs, small fireballs
   and arrows hover with no power / gravity so far shots are possible), places lava / fire
   patches, turns the camera (``tp`` rotation) and advances the frozen world a few ticks;
3. with the world tick-frozen: label snapshot -> frame capture -> label snapshot; the frame is
   kept only when both snapshots agree (same boxes within ``stable_px``, same camera), so the
   label is exactly the captured image without a frame tag;
4. labels go through the shared conversion (``labels_from_practice_frame``: visibility, size,
   screens, Retina scaling) and are written as ``PRACTICE_LABELS`` episodes; shots without a
   hazard are kept as negatives at ``negative_fraction``;
5. :func:`build_dataset` exports the episodes through ``export_yolo_dataset`` with the hazard class
   map (split by episode).

Everything game-facing is behind :class:`CollectBackend`; the practice-client implementation is
:class:`rsg.practice.hazard_collect.PracticeCollectBackend` (``@untested``: never run against the
live build; the live run is queued, see ``docs/DECISIONS.md`` "[detector]"). It lives with the
other practice adapters because the training side never imports the client that adapts to it
(``tests/practice/test_boundary.py``). The collector logic is tested against a fake backend
(tests/training/test_hazard_collect.py).

CLI: ``python -m rsg.training.hazard_collect {plan,dataset} ...`` (offline);
``python -m rsg.practice.hazard_collect run OUT`` collects on the practice instance.
"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any, Protocol, Sequence, runtime_checkable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from rsg.core.observation import Frame
from rsg.core.ruleset import RunMode

from .detector_train import ExportStats, YoloExportConfig, export_yolo_dataset
from .episodes import CameraIntrinsics, EpisodeManifest, EpisodeReader, EpisodeSource, EpisodeWriter
from .hazard_detector import HAZARD_CLASSES, hazard_class_map
from .practice_labels import PracticeLabelFilter, PracticeLabelFrame, box_detector_class, labels_from_practice_frame

__all__ = [
    "CollectBackend",
    "CollectPlan",
    "CollectReport",
    "HazardCollector",
    "ScenarioSlot",
    "Shot",
    "build_dataset",
    "plan_shots",
]

TAG = "rsgc"
HAZARD_NAMES: frozenset[str] = frozenset(c for c, *_ in HAZARD_CLASSES)

SUMMONS: dict[str, tuple[str, str]] = {
    # det_cls -> (entity id, NBT); every summon also gets Tags:["rsgc"]
    "entity.minecraft.ghast": ("minecraft:ghast", "PersistenceRequired:1b"),
    "entity.minecraft.fireball": ("minecraft:fireball", "power:[0.0d,0.0d,0.0d],ExplosionPower:0"),
    "entity.minecraft.blaze": ("minecraft:blaze", "PersistenceRequired:1b"),
    "entity.minecraft.small_fireball": ("minecraft:small_fireball", "power:[0.0d,0.0d,0.0d]"),
    "entity.minecraft.piglin": ("minecraft:piglin", "PersistenceRequired:1b,IsImmuneToZombification:1b"),
    "entity.minecraft.zombified_piglin": ("minecraft:zombified_piglin", "PersistenceRequired:1b"),
    "entity.minecraft.hoglin": ("minecraft:hoglin", "PersistenceRequired:1b,IsImmuneToZombification:1b"),
    "entity.minecraft.magma_cube": ("minecraft:magma_cube", "PersistenceRequired:1b"),
    "entity.minecraft.wither_skeleton": ("minecraft:wither_skeleton", "PersistenceRequired:1b"),
    "entity.minecraft.enderman": ("minecraft:enderman", "PersistenceRequired:1b"),
    "entity.minecraft.creeper": ("minecraft:creeper", "PersistenceRequired:1b"),
    "entity.minecraft.skeleton": ("minecraft:skeleton", "PersistenceRequired:1b"),
    "entity.minecraft.arrow": ("minecraft:arrow", "NoGravity:1b,pickup:0b"),
}
"""How each entity class is put in view. Blocks (lava, fire) are placed, not summoned."""

CLASS_WEIGHTS: dict[str, float] = {
    "entity.minecraft.fireball": 2.0,  # the classes that hurt fastest and are smallest on screen
    "entity.minecraft.small_fireball": 2.0,
    "entity.minecraft.arrow": 1.5,
    "entity.minecraft.blaze": 1.5,
    "entity.minecraft.ghast": 1.5,
    "hazard.lava": 1.5,
    "hazard.fire": 1.0,
}

PROTECT: tuple[str, ...] = (
    "effect give @s minecraft:resistance 1000000 4 true",
    "effect give @s minecraft:fire_resistance 1000000 0 true",
    "effect give @s minecraft:regeneration 1000000 1 true",
    "effect give @s minecraft:saturation 1000000 0 true",
)
"""Damage-proof the collecting player (``true``: particles hidden, so the frames stay clean)."""


class ScenarioSlot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    scenario: str
    variant: int = 0
    shots: int = Field(120, ge=1)
    time: str | None = None  # "day" / "night" / None (scenario default); Overworld only
    classes: tuple[str, ...] = ()  # empty: every summonable hazard class


class CollectPlan(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    slots: tuple[ScenarioSlot, ...]
    seed: int = 0
    max_per_shot: int = Field(4, ge=1, le=8)
    negative_fraction: float = Field(0.15, ge=0.0, le=1.0)  # shots with nothing summoned (kept as negatives)
    keep_negative_frames: float = Field(0.5, ge=0.0, le=1.0)  # of frames that show no hazard, keep this share
    distance_blocks: tuple[float, float] = (3.0, 40.0)
    pitch_deg: tuple[float, float] = (-30.0, 45.0)
    advance_ticks: tuple[int, int] = (2, 12)  # world ticks stepped after summoning (mobs move, turn, animate)
    stable_px: float = Field(2.0, ge=0.0)
    retries: int = Field(1, ge=0, le=3)
    episode_prefix: str = "hazard"


NETHER_CLASSES: tuple[str, ...] = tuple(c for c in (*SUMMONS, "hazard.lava", "hazard.fire") if c != "entity.minecraft.creeper")
OVERWORLD_CLASSES: tuple[str, ...] = ("entity.minecraft.creeper", "entity.minecraft.skeleton", "entity.minecraft.arrow", "entity.minecraft.enderman", "hazard.lava", "hazard.fire")

DEFAULT_SLOTS: tuple[ScenarioSlot, ...] = (
    ScenarioSlot(scenario="fortress.blaze_bunker", variant=0, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="fortress.blaze_bunker", variant=1, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="nether.structure_search", variant=0, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="nether.structure_search", variant=1, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="nether.structure_search", variant=2, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="pearls.barter_booth", variant=0, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="bastion.bridge", variant=0, classes=NETHER_CLASSES),
    ScenarioSlot(scenario="spawn.structureless", variant=1, time="day", shots=80, classes=OVERWORLD_CLASSES),
    ScenarioSlot(scenario="spawn.structureless", variant=2, time="night", shots=80, classes=OVERWORLD_CLASSES),
    ScenarioSlot(scenario="spawn.structureless", variant=3, time="night", shots=80, classes=OVERWORLD_CLASSES),
)
"""Nether backgrounds dominate (most hazard classes live there); Overworld day / night for
creepers, skeletons, endermen, lava pools. Spawn variant 0 is avoided (portal-scenario lava)."""


class Spawn(BaseModel):
    model_config = ConfigDict(frozen=True)

    cls: str
    forward: float  # blocks along the view
    right: float
    up: float


class Shot(BaseModel):
    model_config = ConfigDict(frozen=True)

    yaw: float
    pitch: float
    spawns: tuple[Spawn, ...]
    advance: int

    def commands(self) -> list[str]:
        """The world commands of this shot (run as the player; ``^`` = local view coordinates)."""
        out = [f"kill @e[tag={TAG}]"]
        out.append(f"tp @s ~ ~ ~ {self.yaw:.1f} {self.pitch:.1f}")
        for s in self.spawns:
            at = f"^{-s.right:.2f} ^{s.up:.2f} ^{s.forward:.2f}"
            if s.cls == "hazard.lava":
                out.append(f"fill {at} {at} minecraft:lava replace minecraft:air")
            elif s.cls == "hazard.fire":
                out.append(f"setblock {at} minecraft:fire keep")
            else:
                ent, nbt = SUMMONS[s.cls]
                out.append(f"summon {ent} {at} {{Tags:[\"{TAG}\"],{nbt}}}")
        return out

    def cleanup(self) -> list[str]:
        out = [f"kill @e[tag={TAG}]"]
        for s in self.spawns:
            if s.cls in ("hazard.lava", "hazard.fire"):
                at = f"^{-s.right:.2f} ^{s.up:.2f} ^{s.forward:.2f}"
                block = "minecraft:lava" if s.cls == "hazard.lava" else "minecraft:fire"
                out.append(f"fill {at} {at} minecraft:air replace {block}")
        return out


def plan_shots(slot: ScenarioSlot, plan: CollectPlan, slot_index: int = 0) -> list[Shot]:
    """Deterministic shots for one slot (seeded by the plan seed and the slot index)."""
    rng = np.random.default_rng([plan.seed, slot_index])
    classes = [c for c in (slot.classes or tuple(SUMMONS) + ("hazard.lava", "hazard.fire")) if c in SUMMONS or c in ("hazard.lava", "hazard.fire")]
    w = np.array([CLASS_WEIGHTS.get(c, 1.0) for c in classes], dtype=np.float64)
    w /= w.sum()
    d0, d1 = plan.distance_blocks
    shots: list[Shot] = []
    for _ in range(slot.shots):
        yaw = float(rng.uniform(-180.0, 180.0))
        pitch = float(rng.uniform(*plan.pitch_deg))
        n = 0 if rng.random() < plan.negative_fraction else int(rng.integers(1, plan.max_per_shot + 1))
        spawns = []
        for _k in range(n):
            c = str(rng.choice(classes, p=w))
            # log-uniform distance: far, small objects are the hard ones
            fwd = float(math.exp(rng.uniform(math.log(d0), math.log(d1))))
            if c in ("hazard.lava", "hazard.fire"):
                fwd = min(fwd, 12.0)
            right = float(rng.uniform(-0.45, 0.45) * fwd)
            up = float(rng.uniform(-0.2, 0.35) * fwd)
            spawns.append(Spawn(cls=c, forward=round(fwd, 2), right=round(right, 2), up=round(up, 2)))
        shots.append(Shot(yaw=yaw, pitch=pitch, spawns=tuple(spawns), advance=int(rng.integers(plan.advance_ticks[0], plan.advance_ticks[1] + 1))))
    return shots


@runtime_checkable
class CollectBackend(Protocol):
    """What the collector needs from the practice instance (TRAINING / TRAINER)."""

    ruleset_hash: str

    async def start_scenario(self, scenario: str, variant: int) -> None: ...
    async def command(self, line: str) -> None: ...
    async def configure_labels(self) -> None: ...
    async def restore_labels(self) -> None: ...
    async def freeze(self) -> None: ...
    async def unfreeze(self) -> None: ...
    async def step(self, n: int) -> None: ...
    async def label_snapshot(self) -> PracticeLabelFrame: ...
    async def grab(self) -> Frame: ...


class CollectReport(BaseModel):
    model_config = ConfigDict(frozen=True)

    episodes: tuple[str, ...]
    shots: int
    frames: int
    negatives: int
    per_class: dict[str, int]
    skipped: dict[str, int]
    command_errors: int


def _boxes_key(lf: PracticeLabelFrame) -> dict[tuple[str, Any], tuple[float, float, float, float] | None]:
    return {(b.cls, b.id if b.id is not None else (b.block, b.pos)): b.bbox for b in lf.boxes}


def stable(a: PracticeLabelFrame, b: PracticeLabelFrame, tol_px: float) -> bool:
    """The two snapshots describe the same image: same camera, same boxes within ``tol_px``."""
    ca, cb = a.camera, b.camera
    if (ca is None) != (cb is None):
        return False
    if ca is not None and cb is not None and (ca.yaw != cb.yaw or ca.pitch != cb.pitch or ca.fov != cb.fov):
        return False
    ka, kb = _boxes_key(a), _boxes_key(b)
    if ka.keys() != kb.keys():
        return False
    for k, ba in ka.items():
        bb = kb[k]
        if (ba is None) != (bb is None):
            return False
        if ba is not None and bb is not None and max(abs(x - y) for x, y in zip(ba, bb)) > tol_px:
            return False
    return True


class HazardCollector:
    """Runs a :class:`CollectPlan` against a backend and writes one episode per slot."""

    def __init__(self, backend: CollectBackend, out_root: Path | str, *, flt: PracticeLabelFilter | None = None) -> None:
        self.b = backend
        self.out_root = Path(out_root)
        self.flt = flt or PracticeLabelFilter()
        self.skipped: dict[str, int] = {}
        self.per_class: dict[str, int] = {}
        self.command_errors = 0

    def _skip(self, why: str) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + 1

    async def _cmd(self, line: str) -> None:
        try:
            await self.b.command(line)
        except Exception:  # noqa: BLE001 - a refused summon / fill costs one object, never the run
            self.command_errors += 1

    async def _capture(self, plan: CollectPlan) -> tuple[Frame, PracticeLabelFrame] | None:
        for _ in range(plan.retries + 1):
            l1 = await self.b.label_snapshot()
            frame = await self.b.grab()
            l2 = await self.b.label_snapshot()
            if stable(l1, l2, plan.stable_px):
                return frame, l1
            self._skip("unstable")
        return None

    async def run(self, plan: CollectPlan) -> CollectReport:
        rng = np.random.default_rng([plan.seed, 9999])
        episodes: list[str] = []
        shots_done = frames = negatives = 0
        await self.b.configure_labels()
        try:
            for si, slot in enumerate(plan.slots):
                await self.b.start_scenario(slot.scenario, slot.variant)
                await self.b.freeze()
                for line in PROTECT:
                    await self._cmd(line)
                if slot.time is not None:
                    await self._cmd(f"time set {slot.time}")
                eid = f"{plan.episode_prefix}-{plan.seed}-{si:02d}-{slot.scenario.replace('.', '_')}-v{slot.variant}"
                writer: EpisodeWriter | None = None
                try:
                    for shot in plan_shots(slot, plan, si):
                        shots_done += 1
                        for line in shot.commands():
                            await self._cmd(line)
                        await self.b.step(shot.advance)
                        got = await self._capture(plan)
                        for line in shot.cleanup():
                            await self._cmd(line)
                        if got is None:
                            continue
                        frame, lf = got
                        conv = labels_from_practice_frame(lf, frame_id=frame.frame_id, capture_size=frame.size, flt=self.flt)
                        if conv.frame_skipped is not None:
                            self._skip(conv.frame_skipped)
                            continue
                        if conv.ambiguous and any(box_detector_class(bx)[0] in HAZARD_NAMES and bx.vis is None for bx in lf.boxes):
                            # a hazard of unknown visibility: the hazard labels are not complete (a box of
                            # another class with unknown visibility does not matter to this detector)
                            self._skip("hazard_visibility_unknown")
                            continue
                        labels = [lb for lb in conv.labels if lb.cls in HAZARD_NAMES]
                        if not labels:
                            if rng.random() >= plan.keep_negative_frames:
                                self._skip("negative_subsampled")
                                continue
                            negatives += 1
                        if writer is None:
                            fov = lf.camera.fov if lf.camera is not None and lf.camera.fov else 70.0
                            w, h = frame.size
                            manifest = EpisodeManifest(
                                episode_id=eid,
                                source=EpisodeSource.PRACTICE_LABELS,
                                run_mode=RunMode.TRAINING,
                                ruleset_hash=self.b.ruleset_hash,
                                body_kind="practice_collect",
                                camera=CameraIntrinsics(width=w, height=h, vfov_deg=float(fov), gui_scale=frame.gui_scale),
                                scenario_id=slot.scenario,
                                notes=f"hazard detector collection; variant {slot.variant}; seed {plan.seed}",
                            )
                            writer = EpisodeWriter(self.out_root, manifest, overwrite=True)
                        writer.add_step(
                            pixels=frame.pixels,
                            tick=lf.server_tick,
                            wall_s=frame.wall,
                            labels=labels,
                            labelled=True,  # complete for the hazard classes: the conversion was clean
                            frame_id=frame.frame_id,
                            vfov_deg=lf.camera.fov if lf.camera is not None else None,
                            gui_scale=frame.gui_scale,
                        )
                        frames += 1
                        for lb in labels:
                            self.per_class[lb.cls] = self.per_class.get(lb.cls, 0) + 1
                finally:
                    if writer is not None:
                        writer.close()
                        episodes.append(eid)
                    await self._cmd(f"kill @e[tag={TAG}]")
                    await self.b.unfreeze()
        finally:
            await self.b.restore_labels()
        return CollectReport(
            episodes=tuple(episodes),
            shots=shots_done,
            frames=frames,
            negatives=negatives,
            per_class=dict(sorted(self.per_class.items())),
            skipped=dict(sorted(self.skipped.items())),
            command_errors=self.command_errors,
        )


def build_dataset(episodes_root: Path | str, out_dir: Path | str, *, val_fraction: float = 0.15) -> ExportStats:
    """Every complete episode under ``episodes_root`` -> a YOLO dataset with the hazard class map."""
    root = Path(episodes_root)
    readers = [EpisodeReader(p.parent) for p in sorted(root.glob("*/manifest.json"))]
    return export_yolo_dataset(readers, hazard_class_map(), out_dir, YoloExportConfig(val_fraction=val_fraction))


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m rsg.training.hazard_collect", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("plan", help="print the default plan and its class counts (no game)")
    pl.add_argument("--seed", type=int, default=0)
    d = sub.add_parser("dataset", help="episodes -> YOLO dataset (hazard class map)")
    d.add_argument("episodes")
    d.add_argument("out")
    a = p.parse_args(argv)
    if a.cmd == "plan":
        plan = CollectPlan(slots=DEFAULT_SLOTS, seed=a.seed)
        counts: dict[str, int] = {}
        n = 0
        for i, s in enumerate(plan.slots):
            for shot in plan_shots(s, plan, i):
                n += 1
                for sp in shot.spawns:
                    counts[sp.cls] = counts.get(sp.cls, 0) + 1
        print(json.dumps({"shots": n, "spawns_per_class": dict(sorted(counts.items())), "plan": plan.model_dump()}, indent=2))
        return 0
    if a.cmd == "dataset":
        print(build_dataset(a.episodes, a.out).model_dump_json(indent=2))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
