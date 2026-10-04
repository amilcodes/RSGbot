"""Torch network builders for training (UNTESTED: torch is not installed in this environment).

torch is imported inside each function (``tests/core/test_placeholder_lint.py`` refuses
top-level heavy imports). :func:`require_torch` turns a missing install into
``NotConfigured`` so callers fail closed with an instruction instead of an ImportError.
"""

from __future__ import annotations

from typing import Any

from rsg.core.availability import untested
from rsg.core.errors import NotConfigured


def require_torch(component: str) -> Any:
    """Import torch or raise ``NotConfigured`` naming the install command."""
    try:
        import torch  # noqa: PLC0415 - heavy dependency, imported lazily on purpose
    except ImportError as exc:
        raise NotConfigured(component, "install torch (pip install -e '.[ml]')", doc="docs/ENABLING.md#ml-runtimes") from exc
    return torch


@untested("needs torch; the IDM architecture is exercised only by train_idm")
def build_idm_network(space: Any, config: Any) -> Any:
    """A small non-causal IDM: per-frame conv encoder, temporal conv over the window, three heads.

    Input ``(B, T, 3, H, W)`` in [0, 1]; outputs button logits ``(B, n_buttons)`` and yaw /
    pitch logits ``(B, n_bins)`` for the window's centre tick.
    """
    torch = require_torch("training.idm")
    nn = torch.nn
    n_buttons = space.n_buttons
    n_bins = space.camera.n_bins
    t_len = config.window.length

    class IdmNet(nn.Module):  # type: ignore[misc, name-defined]
        def __init__(self) -> None:
            super().__init__()
            self.frame = nn.Sequential(
                nn.Conv2d(3, 32, 5, stride=2, padding=2), nn.GELU(),
                nn.Conv2d(32, 64, 3, stride=2, padding=1), nn.GELU(),
                nn.Conv2d(64, 128, 3, stride=2, padding=1), nn.GELU(),
                nn.AdaptiveAvgPool2d(1),
            )
            self.temporal = nn.Sequential(
                nn.Conv1d(128, 256, 3, padding=1), nn.GELU(),
                nn.Conv1d(256, 256, 3, padding=1), nn.GELU(),
            )
            self.buttons = nn.Linear(256, n_buttons)
            self.yaw = nn.Linear(256, n_bins)
            self.pitch = nn.Linear(256, n_bins)

        def forward(self, x: Any) -> tuple[Any, Any, Any]:
            b, t, c, h, w = x.shape
            f = self.frame(x.reshape(b * t, c, h, w)).reshape(b, t, 128).transpose(1, 2)
            z = self.temporal(f)[:, :, t_len // 2]
            return self.buttons(z), self.yaw(z), self.pitch(z)

    return IdmNet()
