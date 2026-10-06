"""Put the vendored, patched MIT model code (``third_party/``) on ``sys.path`` on demand."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VPT_DIR = REPO_ROOT / "third_party" / "vpt"  # provides package ``vpt_lib``
MINECLIP_DIR = REPO_ROOT / "third_party" / "mineclip"  # provides package ``mineclip``
MODELS_DIR = REPO_ROOT / "models"


def ensure_vendor_path() -> None:
    for d in (VPT_DIR, MINECLIP_DIR):
        s = str(d)
        if d.is_dir() and s not in sys.path:
            sys.path.insert(0, s)
