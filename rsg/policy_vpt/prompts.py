"""STEVE-1's published visual-prompt embeddings (``models/steve1/visual_prompt_embeds/*.pkl``).

Each file is a pickled numpy array (a 512-d MineCLIP video embedding). They are read with
an unpickler that only allows numpy's array-reconstruction globals.
"""

from __future__ import annotations

import io
import pickle
from pathlib import Path

import numpy as np

from .vendor import MODELS_DIR

PROMPT_DIR = MODELS_DIR / "steve1" / "visual_prompt_embeds"
_ALLOWED = {
    ("numpy.core.multiarray", "_reconstruct"),
    ("numpy._core.multiarray", "_reconstruct"),
    ("numpy._core.numeric", "_frombuffer"),
    ("numpy.core.numeric", "_frombuffer"),
    ("numpy", "ndarray"),
    ("numpy", "dtype"),
}


class _NumpyOnlyUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        if (module, name) not in _ALLOWED:
            raise pickle.UnpicklingError(f"refusing global {module}.{name} in a prompt embedding")
        if module == "numpy":
            return getattr(np, name)
        import importlib  # noqa: PLC0415

        return getattr(importlib.import_module(module.replace("numpy.core", "numpy._core", 1)), name)


def load_visual_prompt(name: str, prompt_dir: Path = PROMPT_DIR) -> np.ndarray:
    arr = _NumpyOnlyUnpickler(io.BytesIO((prompt_dir / f"{name}.pkl").read_bytes())).load()
    arr = np.asarray(arr, dtype=np.float32).reshape(1, -1)
    if arr.shape[1] != 512:
        raise ValueError(f"{name}: expected a 512-d embedding, got {arr.shape}")
    return arr


def available_prompts(prompt_dir: Path = PROMPT_DIR) -> list[str]:
    return sorted(p.stem for p in prompt_dir.glob("*.pkl"))
