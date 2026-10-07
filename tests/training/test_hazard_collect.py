"""Hazard-detector data collection (rsg.training.hazard_collect) against a scripted backend:
the shot plan and its commands, the freeze -> snapshot -> capture -> snapshot stability rule,
hazard-only labels, negatives, cleanup on failure, and the YOLO dataset built from the episodes."""

import re

import numpy as np
import pytest

from rsg.core.observation import Frame
from rsg.training.episodes import EpisodeReader
from rsg.training.hazard_collect import (
    DEFAULT_SLOTS,
    SUMMONS,
    TAG,
    CollectBackend,
    CollectPlan,
    HazardCollector,
    ScenarioSlot,
    build_dataset,
    plan_shots,
    stable,
)
from rsg.training.hazard_detector import hazard_class_map
from rsg.training.practice_labels import PracticeLabelFrame

FB = (320, 180)


def lf(frame, boxes, yaw=0.0):
    return PracticeLabelFrame.model_validate(
        {"schema": "rsg-practice/labels@1", "frame": frame, "fb": list(FB), "camera": {"yaw": yaw, "pitch": 0.0, "fov": 70.0}, "server_tick": frame, "boxes": boxes}
    )


def box(det_cls, i, x=100.0, vis=1.0, wire=None):
    return {"cls": wire or ("entity:" + det_cls.split(".", 1)[1].replace(".", ":", 1)), "id": i, "bbox": [x, 50.0, x + 20.0, 80.0], "vis": vis, "det_cls": det_cls}


class FakeBackend:
    """Summons become boxes; ``unstable_every`` makes every n-th second snapshot differ."""

    ruleset_hash = "0" * 64

    def __init__(self, *, unstable_every=0, extra_boxes=(), fail_on=None):
        self.cmds: list[str] = []
        self.events: list[str] = []
        self.scene: list[dict] = []
        self.n = 0
        self.snap_n = 0
        self.unstable_every = unstable_every
        self.extra = list(extra_boxes)
        self.fail_on = fail_on

    async def start_scenario(self, scenario, variant):
        self.events.append(f"start {scenario} v{variant}")

    async def command(self, line):
        self.cmds.append(line)
        if self.fail_on and self.fail_on in line:
            raise RuntimeError("refused")
        if line.startswith("kill"):
            self.scene = []
        m = re.match(r"summon (minecraft:[a-z_]+) ", line)
        if m:
            det = next(k for k, (e, _n) in SUMMONS.items() if e == m.group(1))
            self.scene.append(box(det, len(self.scene) + 1, x=10.0 + 30 * len(self.scene)))
        if line.startswith("fill") and "minecraft:lava replace minecraft:air" in line:
            self.scene.append({"cls": "lava", "block": "minecraft:lava", "pos": [1, 2, len(self.scene)], "bbox": [0.0, 120.0, 200.0, 179.0], "vis": 0.8, "det_cls": "hazard.lava"})

    async def configure_labels(self):
        self.events.append("labels on")

    async def restore_labels(self):
        self.events.append("labels reset")

    async def freeze(self):
        self.events.append("freeze")

    async def unfreeze(self):
        self.events.append("unfreeze")

    async def step(self, n):
        self.n += n

    async def label_snapshot(self):
        self.snap_n += 1
        boxes = [dict(b) for b in self.scene + self.extra]
        if self.unstable_every and self.snap_n % (2 * self.unstable_every) == 0 and boxes:
            boxes[0]["bbox"] = [b + 9.0 for b in boxes[0]["bbox"]]
        return lf(self.n, boxes)

    async def grab(self):
        return Frame(frame_id=self.n * 10 + self.snap_n, pixels=np.full((FB[1], FB[0], 3), 40, dtype=np.uint8), wall=float(self.n), gui_scale=2)


def plan(**kw):
    kw.setdefault("slots", (ScenarioSlot(scenario="fortress.blaze_bunker", variant=1, shots=12),))
    kw.setdefault("keep_negative_frames", 1.0)
    return CollectPlan(**kw)


def test_the_fake_is_a_backend():
    assert isinstance(FakeBackend(), CollectBackend)


def test_shots_are_deterministic_and_commands_tag_everything():
    p = plan()
    a, b = plan_shots(p.slots[0], p, 0), plan_shots(p.slots[0], p, 0)
    assert a == b and len(a) == 12
    assert plan_shots(p.slots[0], p, 1) != a
    for shot in a:
        cmds = shot.commands()
        assert cmds[0] == f"kill @e[tag={TAG}]" and cmds[1].startswith("tp @s ~ ~ ~ ")
        for c in cmds:
            if c.startswith("summon"):
                assert f'Tags:["{TAG}"]' in c and "^" in c
        assert shot.cleanup()[0] == f"kill @e[tag={TAG}]"
        for s in shot.spawns:
            assert p.distance_blocks[0] - 1e-6 <= s.forward <= p.distance_blocks[1] + 1e-6


def test_default_slots_keep_overworld_and_nether_classes_apart():
    nether = {c for s in DEFAULT_SLOTS if not s.scenario.startswith("spawn.") for c in s.classes}
    over = {c for s in DEFAULT_SLOTS if s.scenario.startswith("spawn.") for c in s.classes}
    assert "entity.minecraft.creeper" not in nether and "entity.minecraft.ghast" not in over
    assert not any(s.scenario == "spawn.structureless" and s.variant == 0 for s in DEFAULT_SLOTS)  # v0: portal-scenario lava


async def test_collects_hazard_labels_and_writes_an_episode(tmp_path):
    be = FakeBackend(extra_boxes=[{"cls": "entity:minecraft:item", "id": 99, "bbox": [5, 5, 9, 9], "vis": None, "det_cls": "item.minecraft.stick"}])
    rep = await HazardCollector(be, tmp_path / "eps").run(plan())
    assert rep.shots == 12 and rep.frames == 12 and len(rep.episodes) == 1
    assert be.events[0] == "labels on" and be.events[-1] == "labels reset" and "freeze" in be.events and "unfreeze" in be.events
    assert any(c.startswith("effect give @s minecraft:resistance") for c in be.cmds)
    r = EpisodeReader(tmp_path / "eps" / rep.episodes[0])
    assert r.manifest.source.value == "practice_labels" and r.manifest.run_mode.value == "training"
    labels = r.labels()
    steps = r.steps()
    assert len(steps) == 12 and all(st.labelled for st in steps)
    names = {lb.cls for labs in labels.values() for lb in labs}
    assert names and all(n.startswith(("entity.minecraft.", "hazard.")) for n in names)
    assert "item.minecraft.stick" not in names  # other classes are not this detector's labels (and do not void the frame)
    assert sum(rep.per_class.values()) == sum(len(v) for v in labels.values())


async def test_unstable_snapshots_are_retried_then_skipped(tmp_path):
    be = FakeBackend(unstable_every=1)  # every second snapshot moves a box
    rep = await HazardCollector(be, tmp_path / "eps").run(plan(retries=1))
    assert rep.skipped.get("unstable", 0) >= 2  # each unstable shot is tried twice (retries=1)
    assert rep.frames < rep.shots  # shots with a moving box are lost; empty (stable) ones are kept


async def test_a_hazard_of_unknown_visibility_voids_the_frame(tmp_path):
    be = FakeBackend(extra_boxes=[box("entity.minecraft.ghast", 77, vis=None)])
    rep = await HazardCollector(be, tmp_path / "eps").run(plan())
    assert rep.frames == 0 and rep.skipped.get("hazard_visibility_unknown") == rep.shots


async def test_failures_still_restore_labels_and_unfreeze(tmp_path):
    class Boom(FakeBackend):
        async def step(self, n):
            raise RuntimeError("tick step refused")

    be = Boom()
    with pytest.raises(RuntimeError):
        await HazardCollector(be, tmp_path / "eps").run(plan())
    assert be.events[-2:] == ["unfreeze", "labels reset"]
    assert be.cmds[-1] == f"kill @e[tag={TAG}]"


async def test_refused_commands_are_counted_not_fatal(tmp_path):
    be = FakeBackend(fail_on="summon minecraft:ghast")
    rep = await HazardCollector(be, tmp_path / "eps").run(plan(slots=(ScenarioSlot(scenario="nether.structure_search", shots=20, classes=("entity.minecraft.ghast", "entity.minecraft.blaze")),)))
    assert rep.command_errors > 0 and rep.frames == 20


async def test_episodes_become_a_yolo_dataset_with_the_hazard_class_map(tmp_path):
    be = FakeBackend()
    p = plan(slots=(ScenarioSlot(scenario="fortress.blaze_bunker", shots=10), ScenarioSlot(scenario="bastion.bridge", shots=10)))
    rep = await HazardCollector(be, tmp_path / "eps").run(p)
    stats = build_dataset(tmp_path / "eps", tmp_path / "yolo", val_fraction=0.5)
    assert sum(stats.images.values()) == rep.frames
    cm = hazard_class_map()
    for txt in (tmp_path / "yolo" / "labels").rglob("*.txt"):
        for line in txt.read_text().splitlines():
            idx = int(line.split()[0])
            assert 0 <= idx < cm.num_classes


def test_stability_rule():
    a = lf(1, [box("entity.minecraft.blaze", 1)])
    assert stable(a, lf(2, [box("entity.minecraft.blaze", 1)]), 2.0)
    assert not stable(a, lf(2, [box("entity.minecraft.blaze", 1, x=104.0)]), 2.0)
    assert not stable(a, lf(2, [box("entity.minecraft.blaze", 1)], yaw=5.0), 2.0)
    assert not stable(a, lf(2, []), 2.0)
