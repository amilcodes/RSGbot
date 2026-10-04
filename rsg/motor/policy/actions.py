"""The Track B action schema and VPT-style codec, agent side.

The realtime runtime must decode exactly the head that ``rsg.training`` encodes, but agent
code may not import ``rsg.training`` (import guard). The training module asked core to host
the codec as ``rsg.core.actions`` (docs/modules/training.md, core change request 1, which
docs/modules/motor.md seconds). Until core has it, this module carries a copy of the same
definitions; ``tests/motor/test_policy.py`` checks it field-for-field and bin-for-bin
against ``rsg.training.actions`` so the two cannot drift. Once ``rsg.core.actions`` exists
it is used instead and the copy below is dead code.
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.body import KeyState
from rsg.core.latency import MAX_ACTION_CHUNK_TICKS

try:  # pragma: no cover - taken once core adopts the shared codec
    from rsg.core.actions import (  # type: ignore[import-not-found]
        BUTTONS,
        HOTBAR_KEYS,
        MOVEMENT_KEYS,
        NULL_ACTION,
        PRESS_KEYS,
        ActionChunk,
        ActionSpace,
        CameraQuantizer,
        EncodedAction,
        PolicyAction,
        chunk_actions,
        split_camera,
    )

    SHARED_CODEC = True
except ImportError:
    SHARED_CODEC = False

    MOVEMENT_KEYS: tuple[str, ...] = ("forward", "back", "left", "right", "jump", "sneak", "sprint", "attack", "use")  # type: ignore[no-redef]
    PRESS_KEYS: tuple[str, ...] = ("drop", "swap_offhand", "inventory")  # type: ignore[no-redef]
    HOTBAR_KEYS: tuple[str, ...] = tuple(f"hotbar.{i}" for i in range(1, 10))  # type: ignore[no-redef]
    BUTTONS: tuple[str, ...] = MOVEMENT_KEYS + PRESS_KEYS + HOTBAR_KEYS  # type: ignore[no-redef]

    class PolicyAction(BaseModel):  # type: ignore[no-redef]
        """What happens through keyboard and mouse during one game tick."""

        model_config = ConfigDict(frozen=True, extra="forbid")

        keys: KeyState = Field(default_factory=KeyState)
        camera: tuple[float, float] = (0.0, 0.0)  # (d_yaw, d_pitch) degrees this tick; F3 convention
        hotbar: int | None = Field(default=None, ge=0, le=8)
        drop: bool = False
        swap_offhand: bool = False
        inventory: bool = False
        cursor_px: tuple[float, float] | None = None

        @field_validator("camera")
        @classmethod
        def _finite(cls, v: tuple[float, float]) -> tuple[float, float]:
            if not all(math.isfinite(x) for x in v):
                raise ValueError("camera deltas must be finite")
            return (float(v[0]) + 0.0, float(v[1]) + 0.0)

        @property
        def d_yaw(self) -> float:
            return self.camera[0]

        @property
        def d_pitch(self) -> float:
            return self.camera[1]

        def is_null(self, camera_eps_deg: float = 1e-6) -> bool:
            return (
                not self.keys.any_held
                and abs(self.d_yaw) <= camera_eps_deg
                and abs(self.d_pitch) <= camera_eps_deg
                and self.hotbar is None
                and not (self.drop or self.swap_offhand or self.inventory)
            )

        def buttons(self) -> dict[str, bool]:
            keys = self.keys.model_dump()
            out = {k: bool(keys[k]) for k in MOVEMENT_KEYS}
            out.update(drop=self.drop, swap_offhand=self.swap_offhand, inventory=self.inventory)
            for i, name in enumerate(HOTBAR_KEYS):
                out[name] = self.hotbar == i
            return out

    NULL_ACTION = PolicyAction()  # type: ignore[no-redef]

    class ActionChunk(BaseModel):  # type: ignore[no-redef]
        """One policy step: one or two consecutive ticks of actions (never more)."""

        model_config = ConfigDict(frozen=True, extra="forbid")

        actions: tuple[PolicyAction, ...]

        @model_validator(mode="after")
        def _len(self) -> "ActionChunk":
            if not 1 <= len(self.actions) <= MAX_ACTION_CHUNK_TICKS:
                raise ValueError(f"an action chunk spans 1..{MAX_ACTION_CHUNK_TICKS} ticks, got {len(self.actions)}")
            return self

        @property
        def ticks(self) -> int:
            return len(self.actions)

        @classmethod
        def of(cls, *actions: PolicyAction) -> "ActionChunk":
            return cls(actions=tuple(actions))

    class CameraQuantizer(BaseModel):  # type: ignore[no-redef]
        """VPT-style foveated camera binning: mu-law companding, then uniform bins."""

        model_config = ConfigDict(frozen=True, extra="forbid")

        max_deg: float = Field(default=10.0, gt=0)
        bin_deg: float = Field(default=2.0, gt=0)
        mu: float = Field(default=10.0, gt=0)

        @model_validator(mode="after")
        def _grid(self) -> "CameraQuantizer":
            n = 2.0 * self.max_deg / self.bin_deg
            if abs(n - round(n)) > 1e-9 or round(n) % 2:
                raise ValueError("2 * max_deg / bin_deg must be an even integer (odd bin count with a zero bin)")
            return self

        @property
        def n_bins(self) -> int:
            return int(round(2.0 * self.max_deg / self.bin_deg)) + 1

        @property
        def zero_bin(self) -> int:
            return self.n_bins // 2

        def _compand(self, x: np.ndarray) -> np.ndarray:
            v = np.clip(x, -self.max_deg, self.max_deg) / self.max_deg
            v = np.sign(v) * np.log1p(self.mu * np.abs(v)) / math.log1p(self.mu)
            return v * self.max_deg

        def _expand(self, v: np.ndarray) -> np.ndarray:
            u = v / self.max_deg
            u = np.sign(u) * (np.power(1.0 + self.mu, np.abs(u)) - 1.0) / self.mu
            return u * self.max_deg

        def encode(self, deg: float | np.ndarray) -> np.ndarray:
            v = self._compand(np.asarray(deg, dtype=np.float64))
            idx = np.rint((v + self.max_deg) / self.bin_deg).astype(np.int64)
            return np.clip(idx, 0, self.n_bins - 1)

        def decode(self, idx: int | np.ndarray) -> np.ndarray:
            i = np.asarray(idx, dtype=np.int64)
            if np.any((i < 0) | (i >= self.n_bins)):
                raise ValueError(f"camera bin out of range 0..{self.n_bins - 1}")
            v = i.astype(np.float64) * self.bin_deg - self.max_deg
            return self._expand(v)

        def bin_centres(self) -> np.ndarray:
            return self.decode(np.arange(self.n_bins))

    def split_camera(d_yaw: float, d_pitch: float, max_deg: float) -> list[tuple[float, float]]:  # type: ignore[no-redef]
        if max_deg <= 0:
            raise ValueError("max_deg must be positive")
        n = max(1, math.ceil(max(abs(d_yaw), abs(d_pitch)) / max_deg - 1e-12))
        return [(d_yaw / n, d_pitch / n)] * n

    class EncodedAction(BaseModel):  # type: ignore[no-redef]
        model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

        buttons: tuple[int, ...]
        camera: tuple[int, int]

        def as_arrays(self) -> tuple[np.ndarray, np.ndarray]:
            return np.asarray(self.buttons, dtype=np.uint8), np.asarray(self.camera, dtype=np.int64)

    class ActionSpace(BaseModel):  # type: ignore[no-redef]
        """Codec between PolicyAction and the VPT-style factorised head."""

        model_config = ConfigDict(frozen=True, extra="forbid")

        camera: CameraQuantizer = Field(default_factory=CameraQuantizer)
        buttons: tuple[str, ...] = BUTTONS

        @field_validator("buttons")
        @classmethod
        def _known(cls, v: tuple[str, ...]) -> tuple[str, ...]:
            if tuple(v) != BUTTONS:
                raise ValueError("the button layout is fixed (BUTTONS)")
            return v

        @property
        def n_buttons(self) -> int:
            return len(self.buttons)

        def encode(self, action: PolicyAction) -> EncodedAction:
            b = action.buttons()
            cam = self.camera.encode(np.asarray(action.camera, dtype=np.float64))
            return EncodedAction(buttons=tuple(int(b[k]) for k in self.buttons), camera=(int(cam[0]), int(cam[1])))

        def decode(self, buttons: Sequence[int] | np.ndarray, camera: Sequence[int] | np.ndarray, *, cursor_px: tuple[float, float] | None = None) -> PolicyAction:
            bv = np.asarray(buttons).astype(bool).reshape(-1)
            if bv.shape[0] != self.n_buttons:
                raise ValueError(f"expected {self.n_buttons} buttons, got {bv.shape[0]}")
            cv = np.asarray(camera).reshape(-1)
            if cv.shape[0] != 2:
                raise ValueError("camera needs (yaw_bin, pitch_bin)")
            named = dict(zip(self.buttons, (bool(x) for x in bv)))
            hot = next((i for i, k in enumerate(HOTBAR_KEYS) if named[k]), None)
            deg = self.camera.decode(cv.astype(np.int64))
            return PolicyAction(
                keys=KeyState(**{k: named[k] for k in MOVEMENT_KEYS}),
                camera=(float(deg[0]), float(deg[1])),
                hotbar=hot,
                drop=named["drop"],
                swap_offhand=named["swap_offhand"],
                inventory=named["inventory"],
                cursor_px=cursor_px,
            )

        def round_trip(self, action: PolicyAction) -> PolicyAction:
            e = self.encode(action)
            return self.decode(e.buttons, e.camera, cursor_px=action.cursor_px)

    def chunk_actions(actions: Iterable[PolicyAction], chunk_ticks: int) -> list[ActionChunk]:  # type: ignore[no-redef]
        if not 1 <= chunk_ticks <= MAX_ACTION_CHUNK_TICKS:
            raise ValueError(f"chunk_ticks must be 1..{MAX_ACTION_CHUNK_TICKS}")
        out: list[ActionChunk] = []
        buf: list[PolicyAction] = []
        for a in actions:
            buf.append(a)
            if len(buf) == chunk_ticks:
                out.append(ActionChunk(actions=tuple(buf)))
                buf = []
        if buf:
            out.append(ActionChunk(actions=tuple(buf)))
        return out


__all__ = [
    "BUTTONS",
    "HOTBAR_KEYS",
    "MOVEMENT_KEYS",
    "NULL_ACTION",
    "PRESS_KEYS",
    "SHARED_CODEC",
    "ActionChunk",
    "ActionSpace",
    "CameraQuantizer",
    "EncodedAction",
    "PolicyAction",
    "chunk_actions",
    "split_camera",
]
