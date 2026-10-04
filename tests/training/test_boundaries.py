"""Module boundaries: lazy heavy imports, placeholders and untested markers, agent-side exclusion."""

import ast
import importlib
import pkgutil
import subprocess
import sys
from pathlib import Path

import rsg.training
from rsg.core.availability import PLACEHOLDER_REGISTRY
from rsg.core.guards import AGENT_FORBIDDEN_MODULES, AGENT_SIDE_PACKAGES

PKG_DIR = Path(rsg.training.__file__).resolve().parent
HEAVY = ("torch", "onnxruntime", "tensorflow", "jax", "transformers", "ultralytics", "lib", "agent")


def _modules() -> list[str]:
    return [f"rsg.training.{m.name}" for m in pkgutil.iter_modules([str(PKG_DIR)])]


def test_every_module_imports_without_heavy_dependencies():
    code = (
        "import importlib, sys\n"
        f"mods = {_modules()!r}\n"
        "for m in mods: importlib.import_module(m)\n"
        f"bad = [h for h in {HEAVY!r} if h in sys.modules]\n"
        "print('BAD', bad)\n"
        "assert not bad, bad\n"
    )
    root = PKG_DIR.parents[1]
    res = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stdout + res.stderr


def test_no_top_level_heavy_imports():
    offenders = []
    for path in PKG_DIR.glob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            offenders += [f"{path.name}: {n}" for n in names if n.split(".")[0] in HEAVY]
    assert offenders == []


def test_placeholders_are_registered_and_known():
    for m in _modules():
        importlib.import_module(m)
    ours = {q.rsplit(".", 1)[1] for q in PLACEHOLDER_REGISTRY if q.startswith("rsg.training.")}
    # each of these has a fail-closed test in this directory
    assert ours == {"TorchIdmModel", "UltralyticsDetectorTrainer", "VptFineTuner", "Relay116Stepper", "OsLevelStepper"}


def test_heavy_code_paths_are_marked_untested():
    from rsg.training import detector_train, idm, torch_models, vpt_finetune

    marked = [
        idm.train_idm,
        idm.TorchIdmModel.predict,
        torch_models.build_idm_network,
        detector_train.UltralyticsDetectorTrainer.train,
        detector_train.UltralyticsDetectorTrainer.export_onnx,
        vpt_finetune.VptFineTuner.load,
        vpt_finetune.VptFineTuner._build_agent,
        vpt_finetune.VptFineTuner.train_bc,
    ]
    assert all(getattr(f, "__rsg_untested__", None) for f in marked)


def test_training_stays_off_the_agent_side():
    assert "rsg.training" in AGENT_FORBIDDEN_MODULES
    assert not any(p == "rsg.training" or p.startswith("rsg.training.") for p in AGENT_SIDE_PACKAGES)
