"""The hazard detector (rsg.training.hazard_detector): class map, memory gate, network shapes,
target assignment, loss, the train -> eval -> export -> runtime-decode path.

Torch tests use 128x72 inputs and at most a few dozen optimiser steps on a handful of synthetic
images (unit tests of the code path, ~1 MB of tensors). Real training goes through the memory
gate (the program rule while the live game runs); these tests bypass it with ``require_gate=False``."""

import importlib.util

import numpy as np
import pytest

from rsg.perception.detector.class_map import ClassMap, OutputFormat
from rsg.training.hazard_detector import (
    HAZARD_CLASSES,
    HazardTrainConfig,
    MemoryGate,
    MemoryGateClosed,
    YoloHazardDataset,
    check_memory,
    hazard_class_map,
    make_synthetic_dataset,
    parse_memory_pressure,
    parse_swap_free_mb,
    train_hazard_detector,
)

HAS_TORCH = importlib.util.find_spec("torch") is not None
needs_torch = pytest.mark.skipif(not HAS_TORCH, reason="torch is not installed")
SMALL = (128, 72)


# --- class map ------------------------------------------------------------------------------------------------------------


def test_class_map_covers_what_the_sentinel_and_reflexes_read():
    from rsg.motor.reflexes.skills import SHOOTER_PREFIXES
    from rsg.supervisor.sentinel import SentinelConfig

    cm = hazard_class_map()
    names = {c.cls for c in cm.classes}
    assert cm.output_format is OutputFormat.YOLO_V8 and cm.num_classes == len(HAZARD_CLASSES) == 15
    assert set(SentinelConfig().fireball_classes) <= names  # the sentinel's fireball signal
    assert set(SHOOTER_PREFIXES) <= names  # the break-line-of-sight reflex
    assert "hazard.lava" in names and "hazard.fire" in names
    assert cm.by_cls("hazard.lava").hazard.value == "lava"
    assert cm.threshold_for(cm.by_cls("entity.minecraft.fireball").index) < cm.score_threshold
    assert ClassMap.model_validate(cm.model_dump(mode="json")) == cm  # round-trips through the runtime loader schema


def test_class_names_match_the_practice_mod_vocabulary():
    from rsg.training.label_classes import detector_class

    for cls, *_ in HAZARD_CLASSES:
        if cls.startswith("entity."):
            _, ns, path = cls.split(".", 2)
            assert detector_class(f"entity:{ns}:{path}") == (cls, None)
    assert detector_class("lava")[0] == "hazard.lava" and detector_class("fire")[0] == "hazard.fire"


# --- memory gate -------------------------------------------------------------------------------------------------------


def test_memory_gate_parsing_and_fail_closed():
    assert parse_memory_pressure("Pageouts: 1\nSystem-wide memory free percentage: 34%\n") == 34.0
    assert parse_swap_free_mb("vm.swapusage: total = 15360.00M  used = 13766.94M  free = 1593.06M  (encrypted)") == pytest.approx(1593.06)
    assert parse_swap_free_mb("free = 2.50G") == pytest.approx(2560.0)

    def fake(free, swap):
        return lambda cmd: f"System-wide memory free percentage: {free}%" if "memory_pressure" in cmd[0] else f"free = {swap}M"

    assert check_memory(run=fake(34, 3000)).ok
    g = check_memory(run=fake(34, 1593))
    assert not g.ok and "swap free" in g.reason
    assert not check_memory(run=fake(20, 3000)).ok
    assert not check_memory(run=lambda cmd: "garbage").ok  # unreadable: closed


def test_training_refuses_to_start_while_the_gate_is_closed(tmp_path):
    closed = lambda *a: MemoryGate(ok=False, free_pct=30, swap_free_mb=900, reason="swap free 900 MB < 2048 MB")  # noqa: E731
    with pytest.raises(MemoryGateClosed, match="deferred"):
        train_hazard_detector(tmp_path / "none", tmp_path / "out", HazardTrainConfig(), gate=closed)


# --- data -------------------------------------------------------------------------------------------------------------


def test_dataset_letterboxes_boxes_like_the_runtime(tmp_path):
    ds_dir = make_synthetic_dataset(tmp_path / "d", n_train=6, n_val=2, size=(160, 120), seed=3, max_objects=3)
    ds = YoloHazardDataset(ds_dir, "train", SMALL)
    for i in range(len(ds)):
        _bgr, raw_boxes, cls = ds.raw(i)
        x, boxes, cls2 = ds[i]
        assert x.shape == (3, SMALL[1], SMALL[0]) and x.dtype == np.float32 and 0.0 <= x.min() and x.max() <= 1.0
        s = min(SMALL[0] / 160, SMALL[1] / 120)
        pad_x = (SMALL[0] - round(160 * s)) // 2
        if raw_boxes.size:
            assert np.allclose(boxes[:, 0], raw_boxes[:, 0] * s + pad_x, atol=1e-3)
        assert list(cls) == list(cls2)
    aug = YoloHazardDataset(ds_dir, "train", SMALL, augment=True, seed=1)
    for _ in range(3):
        for i in range(len(aug)):
            x, boxes, cls = aug[i]
            assert len(boxes) == len(cls)
            if boxes.size:
                assert (boxes[:, 0] >= -1e-3).all() and (boxes[:, 2] <= SMALL[0] + 1e-3).all() and (boxes[:, 2] > boxes[:, 0]).all()


# --- network, targets, loss ---------------------------------------------------------------------------------------------


@needs_torch
def test_network_and_export_shapes():
    import torch

    from rsg.training.hazard_detector import build_export_module, build_hazard_net

    net = build_hazard_net(15).eval()
    x = torch.zeros(2, 3, SMALL[1], SMALL[0])
    with torch.no_grad():
        outs = net(x)
        y = build_export_module(net)(x)
    assert [tuple(c.shape) for c, _ in outs] == [(2, 15, 9, 16), (2, 15, 5, 8)]
    assert tuple(y.shape) == (2, 19, 9 * 16 + 5 * 8)
    assert float(y[:, 4:].max()) <= 1.0 and float(y[:, 4:].min()) >= 0.0
    assert sum(p.numel() for p in net.parameters()) < 400_000


@needs_torch
def test_assignment_targets_decode_back_to_the_box_and_cover_tiny_boxes():
    import torch

    from rsg.training.hazard_detector import _decode_boxes, assign_level

    gt = torch.tensor([[40.0, 20.0, 46.0, 25.0], [10.0, 5.0, 120.0, 70.0]])  # a 6x5 fireball, a 110x65 lava region
    cls = torch.tensor([1, 13])
    c3, b3, p3, _ = assign_level(gt, cls, 9, 16, 8, (0.0, 96.0), 15)
    c4, b4, p4, _ = assign_level(gt, cls, 5, 8, 16, (48.0, 1e9), 15)
    assert bool(c3[1].any()) and not bool(c3[13].any())  # tiny box on stride 8 only (>= 1 positive)
    assert bool(c4[13].any()) and not bool(c4[1].any())  # big box on stride 16 only
    dec = _decode_boxes(torch, b4[None], 16)[0]
    yy, xx = p4.nonzero(as_tuple=True)
    cx, cy, w, h = dec[0, yy, xx], dec[1, yy, xx], dec[2, yy, xx], dec[3, yy, xx]
    assert torch.allclose(cx, torch.full_like(cx, 65.0), atol=1e-3) and torch.allclose(w, torch.full_like(w, 110.0), atol=1e-2)
    assert torch.allclose(cy, torch.full_like(cy, 37.5), atol=1e-3) and torch.allclose(h, torch.full_like(h, 65.0), atol=1e-2)


@needs_torch
def test_loss_falls_when_overfitting_one_batch():
    import torch

    from rsg.training.hazard_detector import build_hazard_net, hazard_loss

    torch.manual_seed(0)
    net = build_hazard_net(15, width=0.5)
    x = torch.rand(2, 3, SMALL[1], SMALL[0])
    gb = [torch.tensor([[30.0, 20.0, 60.0, 50.0]]), torch.tensor([[80.0, 10.0, 90.0, 18.0]])]
    gc = [torch.tensor([2]), torch.tensor([3])]
    opt = torch.optim.AdamW(net.parameters(), lr=3e-3)
    losses = []
    for _ in range(25):
        loss, parts = hazard_loss(net(x), gb, gc, 15)
        opt.zero_grad()
        loss.backward()
        opt.step()
        losses.append(float(loss))
    assert parts["pos"] >= 2
    assert losses[-1] < 0.6 * losses[0]


# --- the whole path ------------------------------------------------------------------------------------------------------


@needs_torch
def test_train_eval_export_and_runtime_decode(tmp_path):
    import torch

    from rsg.perception.detector.runtime import decode_output, letterbox
    from rsg.training.hazard_detector import evaluate_hazard_detector, export_hazard_detector

    ds = make_synthetic_dataset(tmp_path / "d", n_train=8, n_val=4, size=(160, 90), seed=1)
    cfg = HazardTrainConfig(epochs=2, batch=4, max_steps=3, input_size=SMALL, device="cpu", warmup_steps=1, eval_every_epochs=1, require_gate=False, width=0.5)
    rep = train_hazard_detector(ds, tmp_path / "train", cfg, log=lambda s: None)
    assert rep.steps == 3 and rep.stopped == "max_steps" and (tmp_path / "train" / "last.pt").exists()
    ev = evaluate_hazard_detector(rep.checkpoint, ds, "val")
    assert ev.images == 4 and ev.latency_ms_p50 is not None
    man = export_hazard_detector(rep.checkpoint, tmp_path / "export")
    assert man["parity_max_abs_err"] < 1e-4 and len(man["sha256"]) == 64
    cm = ClassMap.load(tmp_path / "export" / "class_map.yaml")
    assert cm.input_size == SMALL and cm.num_classes == 15
    # the runtime's TorchDetector path: torch.jit.load + letterbox + decode_output
    model = torch.jit.load(str(tmp_path / "export" / "hazard_detector.ts")).eval()
    frame = np.full((90, 160, 3), 60, dtype=np.uint8)
    tensor, lb = letterbox(frame, cm.input_size, rgb=cm.input_rgb)
    with torch.no_grad():
        out = model(torch.from_numpy(tensor))
    dets = decode_output(out.numpy(), cm, lb)
    assert all(0 <= d.class_index < 15 for d in dets)


def test_gate_bypass_is_explicit():
    assert HazardTrainConfig().require_gate is True
