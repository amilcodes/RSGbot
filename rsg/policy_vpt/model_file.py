"""Read VPT ``.model`` files (tiny pickles of constructor args) without trusting pickle.

The official files contain plain dicts/lists/numbers plus ``gym3.types`` objects (the
recorded action space). :class:`RestrictedUnpickler` maps exactly those four
``gym3.types`` classes onto the vendored shim and refuses every other global, so a
tampered file cannot execute code.
"""

from __future__ import annotations

import io
import pickle
from pathlib import Path
from typing import Any

from .vendor import ensure_vendor_path

_GYM3 = {"DictType", "TensorType", "Discrete", "Real"}


class RestrictedUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str) -> Any:
        if module == "gym3.types" and name in _GYM3:
            ensure_vendor_path()
            from vpt_lib import gym3_types  # noqa: PLC0415

            return getattr(gym3_types, name)
        raise pickle.UnpicklingError(f"refusing global {module}.{name} in a VPT .model file")


def read_model_args(path: Path | str) -> dict[str, Any]:
    """Return ``{"policy_kwargs": ..., "pi_head_kwargs": ...}`` as VPT's run_agent.py does."""
    data = RestrictedUnpickler(io.BytesIO(Path(path).read_bytes())).load()
    args = data["model"]["args"]
    policy_kwargs = dict(args["net"]["args"])
    pi_head_kwargs = dict(args["pi_head_opts"])
    pi_head_kwargs["temperature"] = float(pi_head_kwargs["temperature"])
    return {"policy_kwargs": policy_kwargs, "pi_head_kwargs": pi_head_kwargs}
