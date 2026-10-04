"""The per-tick action schema and its VPT-style discrete codec (Track B).

One :class:`PolicyAction` is what a human (or the learned policy) does in one game tick
through the native interface:

* held keys (:class:`rsg.core.body.KeyState`: movement, jump, sneak, sprint, attack, use);
* a relative camera change ``(d_yaw, d_pitch)`` in F3 degrees (``rsg.core.units``):
  positive ``d_yaw`` turns clockwise seen from above (to the right), positive ``d_pitch``
  looks down;
* edge-triggered presses: a hotbar slot, drop, swap-offhand, inventory toggle;
* the cursor position in frame pixels while a GUI is open (teacher cursor paths). In a GUI,
  ``attack`` / ``use`` are the left / right mouse buttons and ``sneak`` is shift, exactly as
  in the game, so GUI work needs no extra action fields.

Esc / F3+Esc are deliberately absent: pausing belongs to the ``PauseController``
(ARCHITECTURE section 7), never to a policy.

:class:`ActionSpace` encodes an action into the VPT-style factorised head (a binary vector
over :data:`BUTTONS` and one mu-law camera bin per axis, :class:`CameraQuantizer`) and back.
The codec is pure numpy so the realtime runtime (``rsg.motor.policy``, agent side, which may
not import ``rsg.training``) can carry an identical copy; see the core change request in
``docs/modules/training.md``.

Action chunks stay at one or two ticks (``rsg.core.latency.MAX_ACTION_CHUNK_TICKS``).
"""

from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rsg.core.body import KeyState
from rsg.core.latency import MAX_ACTION_CHUNK_TICKS

MOVEMENT_KEYS: tuple[str, ...] = ("forward", "back", "left", "right", "jump", "sneak", "sprint", "attack", "use")
"""``KeyState`` fields, in codec order."""

PRESS_KEYS: tuple[str, ...] = ("drop", "swap_offhand", "inventory")
"""Edge-triggered single presses."""

HOTBAR_KEYS: tuple[str, ...] = tuple(f"hotbar.{i}" for i in range(1, 10))
"""Number keys 1-9 (slot index 0-8)."""

BUTTONS: tuple[str, ...] = MOVEMENT_KEYS + PRESS_KEYS + HOTBAR_KEYS
"""Binary button vector layout of :class:`ActionSpace` (21 entries)."""


class PolicyAction(BaseModel):
    """What happens through keyboard and mouse during one game tick."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    keys: KeyState = Field(default_factory=KeyState)
    camera: tuple[float, float] = (0.0, 0.0)  # (d_yaw, d_pitch) degrees this tick; F3 convention
    hotbar: int | None = Field(default=None, ge=0, le=8)  # slot selected this tick (None = no change)
    drop: bool = False
    swap_offhand: bool = False
    inventory: bool = False
    cursor_px: tuple[float, float] | None = None  # GUI cursor in frame pixels (GUI open only)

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
        """True when nothing is pressed and the camera does not move (VPT filters these for IDM/BC)."""
        return (
            not self.keys.any_held
            and abs(self.d_yaw) <= camera_eps_deg
            and abs(self.d_pitch) <= camera_eps_deg
            and self.hotbar is None
            and not (self.drop or self.swap_offhand or self.inventory)
        )

    def buttons(self) -> dict[str, bool]:
        """Every entry of :data:`BUTTONS` as a bool."""
        keys = self.keys.model_dump()
        out = {k: bool(keys[k]) for k in MOVEMENT_KEYS}
        out.update(drop=self.drop, swap_offhand=self.swap_offhand, inventory=self.inventory)
        for i, name in enumerate(HOTBAR_KEYS):
            out[name] = self.hotbar == i
        return out


NULL_ACTION = PolicyAction()


class ActionChunk(BaseModel):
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


class CameraQuantizer(BaseModel):
    """VPT-style foveated camera binning: mu-law companding, then uniform bins.

    With the defaults (``max_deg=10``, ``bin_deg=2``, ``mu=10``) there are 11 bins per axis
    and small motions get finer resolution than large ones. Values beyond ``max_deg`` per
    tick are clipped (a teacher turning faster is spread over ticks by :func:`split_camera`).
    These are codec parameters of the learned model, not game numbers.
    """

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
        """Degrees -> bin indices (int64, same shape)."""
        v = self._compand(np.asarray(deg, dtype=np.float64))
        idx = np.rint((v + self.max_deg) / self.bin_deg).astype(np.int64)
        return np.clip(idx, 0, self.n_bins - 1)

    def decode(self, idx: int | np.ndarray) -> np.ndarray:
        """Bin indices -> degrees (the bin centre, expanded back through the mu-law)."""
        i = np.asarray(idx, dtype=np.int64)
        if np.any((i < 0) | (i >= self.n_bins)):
            raise ValueError(f"camera bin out of range 0..{self.n_bins - 1}")
        v = i.astype(np.float64) * self.bin_deg - self.max_deg
        return self._expand(v)

    def bin_centres(self) -> np.ndarray:
        return self.decode(np.arange(self.n_bins))


def split_camera(d_yaw: float, d_pitch: float, max_deg: float) -> list[tuple[float, float]]:
    """Split a large camera change into per-tick deltas no larger than ``max_deg`` on either axis."""
    if max_deg <= 0:
        raise ValueError("max_deg must be positive")
    n = max(1, math.ceil(max(abs(d_yaw), abs(d_pitch)) / max_deg - 1e-12))
    return [(d_yaw / n, d_pitch / n)] * n


class EncodedAction(BaseModel):
    """Factorised discrete action: buttons (0/1 per :data:`BUTTONS`) and camera bins (yaw, pitch)."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    buttons: tuple[int, ...]
    camera: tuple[int, int]

    def as_arrays(self) -> tuple[np.ndarray, np.ndarray]:
        return np.asarray(self.buttons, dtype=np.uint8), np.asarray(self.camera, dtype=np.int64)


class ActionSpace(BaseModel):
    """Codec between :class:`PolicyAction` and the VPT-style factorised head."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    camera: CameraQuantizer = Field(default_factory=CameraQuantizer)
    buttons: tuple[str, ...] = BUTTONS

    @field_validator("buttons")
    @classmethod
    def _known(cls, v: tuple[str, ...]) -> tuple[str, ...]:
        if tuple(v) != BUTTONS:
            raise ValueError("the button layout is fixed (rsg.training.actions.BUTTONS)")
        return v

    @property
    def n_buttons(self) -> int:
        return len(self.buttons)

    def encode(self, action: PolicyAction) -> EncodedAction:
        b = action.buttons()
        cam = self.camera.encode(np.asarray(action.camera, dtype=np.float64))
        return EncodedAction(buttons=tuple(int(b[k]) for k in self.buttons), camera=(int(cam[0]), int(cam[1])))

    def encode_arrays(self, actions: Sequence[PolicyAction]) -> tuple[np.ndarray, np.ndarray]:
        """Batch encode: ``(N, n_buttons)`` uint8 and ``(N, 2)`` int64."""
        if not actions:
            return np.zeros((0, self.n_buttons), dtype=np.uint8), np.zeros((0, 2), dtype=np.int64)
        enc = [self.encode(a) for a in actions]
        return (
            np.asarray([e.buttons for e in enc], dtype=np.uint8),
            np.asarray([e.camera for e in enc], dtype=np.int64),
        )

    def decode(self, buttons: Sequence[int] | np.ndarray, camera: Sequence[int] | np.ndarray, *, cursor_px: tuple[float, float] | None = None) -> PolicyAction:
        """Decode one action. Several hotbar buttons resolve to the lowest slot."""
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
        """What the policy head can represent of ``action`` (camera quantised and clipped)."""
        e = self.encode(action)
        return self.decode(e.buttons, e.camera, cursor_px=action.cursor_px)


def chunk_actions(actions: Iterable[PolicyAction], chunk_ticks: int) -> list[ActionChunk]:
    """Group a tick-by-tick action stream into chunks of ``chunk_ticks`` (last one may be shorter)."""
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
