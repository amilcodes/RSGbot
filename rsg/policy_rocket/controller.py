"""Pointing-instructed ROCKET-3 controller: spotter pixel -> SAM 2 mask -> ROCKET-3 acts.

Flow per instruction (once): the Claude vision spotter picks a pixel on the current frame;
:class:`PointToMask` (SAM 2.1-tiny) turns it into a mask; :meth:`RocketController.set_goal`
encodes that frame + mask + interaction type into cached goal tokens and resets the
Transformer-XL memory. Flow per step (20 Hz): :meth:`RocketController.act` encodes only the
current frame and returns a VPT-format action.

The skill side (``policy_rocket.interact``: preprocessing, re-pointing, safety, chunking, goal
checks) is :mod:`rsg.policy_rocket.skills`; :mod:`rsg.policy_rocket.policy` wraps this
controller and :class:`PointToMask` behind the interface ``rsg.policy_vpt``'s skill wrapper uses.

Output contract: ``RocketAction.factored`` is the same factored VPT action
(``buttons`` (1, 20) 0/1 over ``vpt_lib.actions.Buttons.ALL``, ``camera`` (1, 2) bins) that
``rsg.policy_vpt`` policies produce, and ``env`` is the MineRL-style dict with camera in
degrees. Turning either into keys and mouse deltas, chunking, the safety filter and the skill
wrapper are ``rsg.policy_vpt``'s job and are deliberately not duplicated here.

No game input and no screen capture happen in this module: frames are passed in.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import IntEnum
from typing import Any

import numpy as np

from rsg.policy_vpt.vendor import ensure_vendor_path

OBS_SIZE = 224  # O_t, O_g and M_g are all 224x224 (paper Appendix D); MineStudio squashes 640x360
# Camera quantisation used by VPT's agent.py and MineStudio (and so by ROCKET-3's action head).
ACTION_TRANSFORMER_KWARGS = {"camera_binsize": 2, "camera_maxval": 10, "camera_mu": 10, "camera_quantization_scheme": "mu_law"}


class Interaction(IntEnum):
    """``cross_view_obj_id`` values (MineStudio ROCKET demo; the released RL config uses MINE=2)."""

    HUNT = 0
    MINE = 2
    USE = 3
    CRAFT = 4
    SWITCH = 5
    APPROACH = 6


def resize_rgb(frame: np.ndarray) -> np.ndarray:
    import cv2  # noqa: PLC0415

    return cv2.resize(frame, (OBS_SIZE, OBS_SIZE), interpolation=cv2.INTER_LINEAR)


def resize_mask(mask: np.ndarray) -> np.ndarray:
    import cv2  # noqa: PLC0415

    return cv2.resize(mask.astype(np.uint8), (OBS_SIZE, OBS_SIZE), interpolation=cv2.INTER_NEAREST)


class PointToMask:
    """SAM 2.1-tiny point prompt -> binary mask at the frame's resolution."""

    def __init__(self, predictor, device: str):
        self.predictor = predictor
        self.device = device

    def __call__(self, frame_rgb: np.ndarray, xy: tuple[float, float] | None = None, *, box: tuple[float, float, float, float] | None = None, multimask: bool = True) -> tuple[np.ndarray, float]:
        """frame_rgb (H, W, 3) uint8 RGB, a pixel ``xy`` (x, y) and/or a ``box`` (x0, y0, x1, y1)
        -> (mask (H, W) bool, SAM score). With a box, one mask is asked for (SAM's advice)."""
        import torch  # noqa: PLC0415

        if xy is None and box is None:
            raise ValueError("PointToMask needs a point or a box")
        kw: dict[str, Any] = {}
        if xy is not None:
            kw.update(point_coords=np.array([xy], np.float32), point_labels=np.array([1]))
        if box is not None:
            kw["box"] = np.array(box, np.float32)
            multimask = False
        with torch.inference_mode():
            self.predictor.set_image(frame_rgb)
            masks, scores, _ = self.predictor.predict(multimask_output=multimask, **kw)
        i = int(np.argmax(scores))
        return masks[i] > 0, float(scores[i])


@dataclass
class RocketAction:
    factored: dict[str, np.ndarray]  # VPT factored action, as rsg.policy_vpt produces
    env: dict[str, Any]  # button name -> 0/1, "camera" -> [pitch, yaw] degrees
    target_visible: float  # sigmoid of the auxiliary visibility logit
    target_point: tuple[float, float]  # auxiliary centroid prediction (raw head output)
    seconds: float


_OWN = object()


class RocketController:
    def __init__(self, policy, device: str, *, deterministic: bool = False, feed_prev_action: bool = True):
        ensure_vendor_path()
        from vpt_lib.actions import ActionTransformer  # noqa: PLC0415

        from rsg.policy_vpt.loader import _action_space  # noqa: PLC0415

        self.policy = policy
        self.device = device
        self.deterministic = deterministic
        self.feed_prev_action = feed_prev_action
        self.mapper, _ = _action_space()
        self.transformer = ActionTransformer(**ACTION_TRANSFORMER_KWARGS)
        self.goal = None
        self.state = None
        self.prev_env: dict[str, Any] | None = None

    def _sync(self) -> None:
        import torch  # noqa: PLC0415

        if self.device == "mps":
            torch.mps.synchronize()

    def set_goal(self, goal_frame_rgb: np.ndarray, mask: np.ndarray, interaction: Interaction | int, *, reset_memory: bool = True) -> float:
        """Encode the goal view + mask once (the goal cache). Returns seconds taken."""
        import torch  # noqa: PLC0415

        t0 = time.perf_counter()
        with torch.inference_mode():
            g = torch.from_numpy(resize_rgb(goal_frame_rgb))[None].to(self.device)
            m = torch.from_numpy(resize_mask(mask))[None].to(self.device)
            self.goal = self.policy.encode_goal(g, m, torch.tensor([int(interaction)], device=self.device))
        if reset_memory or self.state is None:
            self.reset_memory()
        self._sync()
        return time.perf_counter() - t0

    def reset_memory(self) -> None:
        """Empty the Transformer-XL memory and forget the previous action (the goal stays cached)."""
        self.state = self.policy.initial_state(1)
        self.prev_env = None

    def _prev_action_tensors(self, prev_env: dict[str, Any] | None):
        import torch  # noqa: PLC0415

        if not (self.feed_prev_action and self.policy.use_prev_action and prev_env is not None):
            return None
        from .model import BINARY_ACTION_KEYS  # noqa: PLC0415

        d = {k.replace("_", "."): torch.tensor([int(prev_env.get(k.replace("_", "."), 0))], device=self.device) for k in BINARY_ACTION_KEYS}
        d["camera"] = torch.tensor([list(prev_env["camera"])], dtype=torch.float32, device=self.device)
        return d

    def act(self, frame_rgb: np.ndarray, prev_env: dict[str, Any] | None | object = _OWN) -> RocketAction:
        """One step. ``prev_env``: the previous action as executed (MineStudio env layout); by
        default the action this controller sampled last (what the released code feeds back)."""
        import torch  # noqa: PLC0415

        if self.goal is None:
            raise RuntimeError("set_goal() first")
        prev = self.prev_env if prev_env is _OWN else prev_env
        t0 = time.perf_counter()
        with torch.inference_mode():
            img = torch.from_numpy(resize_rgb(frame_rgb))[None].to(self.device)
            out, self.state = self.policy.step(img, self.goal, self.state, prev_action=self._prev_action_tensors(prev))  # type: ignore[arg-type]
            a = self.policy.pi_head.sample(out["pi_logits"], deterministic=self.deterministic)
            hier = {k: v[:, 0].cpu().numpy() for k, v in a.items()}
            vis = float(torch.sigmoid(out["exist"]).reshape(-1)[0])
            pt = tuple(float(x) for x in out["point"].reshape(-1)[:2].cpu())
        factored = self.mapper.to_factored(hier)
        env = {k: (v[0].tolist() if k == "camera" else int(v[0])) for k, v in self.transformer.policy2env(factored).items()}
        self.prev_env = env
        return RocketAction(factored=factored, env=env, target_visible=vis, target_point=pt, seconds=time.perf_counter() - t0)
