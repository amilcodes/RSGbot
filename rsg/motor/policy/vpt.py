"""VptPolicy: the learned 20 Hz visuomotor policy (Track B), built in place, not runnable here.

It loads our fine-tuned realtime policy (``models.policy_weights_path``) as a TorchScript
module that maps a 128x128 RGB frame (plus a recurrent state) to the factorised head of the
shared codec that :class:`~rsg.motor.policy.actions.ActionSpace` decodes: one logit per
button and one categorical per camera axis.

The OpenAI VPT foundation checkpoint (``models.vpt_weights_path``) is *not* loadable here:
it is a pickled PyTorch state dict with VPT's joint head (8,461 button combinations x 121
camera actions), not a TorchScript module with this head. It must first be converted (and
its head re-trained to the codec) by ``rsg.training``; until then a configured
``vpt_weights_path`` alone reports NOT_CONFIGURED with that hint.

Fail-closed rules:

* without ``models.policy_weights_path``, without the file, without torch, or when the file
  is not a loadable TorchScript module, it raises ``NotConfigured`` (config key
  ``models.policy_weights_path``; docs/ENABLING.md#vpt-policy);
* it never returns an action it did not compute from the loaded model.

Everything that touches torch is imported lazily and marked ``@untested``: this
environment has neither torch nor weights.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rsg.core.availability import Availability, HealthReport, placeholder, untested
from rsg.core.config import Settings
from rsg.core.errors import NotConfigured

from .actions import ActionChunk, ActionSpace
from .protocol import PolicyInput, PolicyOutput

COMPONENT = "motor.policy"
ENABLE = "set models.policy_weights_path (TorchScript export of the fine-tuned policy head of the shared codec) and install torch (pip install 'rsg-agent[ml]')"
VPT_CONVERT_HINT = (
    "models.vpt_weights_path is the OpenAI VPT foundation checkpoint (pickled state dict, joint 8461x121 head); "
    "convert and fine-tune it with rsg.training into a TorchScript export, then set models.policy_weights_path"
)
INPUT_SIZE = 128  # VPT's input resolution (a model parameter, not a game number)


@placeholder(COMPONENT, ENABLE)
@untested("needs torch and policy weights; never executed in this environment")
class VptPolicy:
    """TorchScript VPT-style policy. ``load()`` must succeed before ``act``."""

    name = "vpt"
    needs_frames = True

    def __init__(self, settings: Settings | None = None, *, weights_path: Path | str | None = None, device: str = "cpu", action_space: ActionSpace | None = None, temperature: float = 1.0) -> None:
        self.settings = settings
        self.weights_path = Path(weights_path) if weights_path is not None else self._configured_path(settings)
        self.unconverted_vpt_path: Path | None = None
        if self.weights_path is None and settings is not None and settings.models.vpt_weights_path is not None:
            self.unconverted_vpt_path = Path(settings.models.vpt_weights_path)
        self.device = device
        self.action_space = action_space or ActionSpace()
        self.temperature = float(temperature)
        self._model: Any = None
        self._state: Any = None
        self._torch: Any = None

    @staticmethod
    def _configured_path(settings: Settings | None) -> Path | None:
        if settings is None or settings.models.policy_weights_path is None:
            return None
        return Path(settings.models.policy_weights_path)

    def availability(self) -> HealthReport:
        if self.weights_path is None and self.unconverted_vpt_path is not None:
            return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=VPT_CONVERT_HINT, enable_hint=ENABLE)
        if self.weights_path is None:
            return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail="no policy weights configured", enable_hint=ENABLE)
        if not self.weights_path.exists():
            return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=f"{self.weights_path} does not exist", enable_hint=ENABLE)
        if self._model is None:
            return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail="weights present; not loaded", enable_hint=ENABLE)
        return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail="loaded; never validated against a live client", enable_hint=ENABLE)

    def _require_weights(self) -> Path:
        if self.weights_path is None and self.unconverted_vpt_path is not None:
            raise NotConfigured(COMPONENT, VPT_CONVERT_HINT, config_key="models.policy_weights_path", doc="docs/ENABLING.md#vpt-policy")
        if self.weights_path is None:
            raise NotConfigured(COMPONENT, ENABLE, env_var="RSG__MODELS__POLICY_WEIGHTS_PATH", config_key="models.policy_weights_path", doc="docs/ENABLING.md#vpt-policy")
        if not self.weights_path.exists():
            raise NotConfigured(COMPONENT, f"models.policy_weights_path points to a missing file: {self.weights_path}", config_key="models.policy_weights_path", doc="docs/ENABLING.md#vpt-policy")
        return self.weights_path

    def load(self) -> None:
        path = self._require_weights()
        try:
            import torch  # noqa: PLC0415 - heavy ML dependency, imported lazily
        except ImportError as exc:
            raise NotConfigured(COMPONENT, "install torch (pip install 'rsg-agent[ml]')", doc="docs/ENABLING.md#ml-runtimes") from exc
        try:
            model = torch.jit.load(str(path), map_location=self.device)
        except (RuntimeError, ValueError, OSError) as exc:
            raise NotConfigured(COMPONENT, f"{path} is not a TorchScript export of the policy head ({exc.__class__.__name__}); {ENABLE}", config_key="models.policy_weights_path", doc="docs/ENABLING.md#vpt-policy") from exc
        self._torch = torch
        self._model = model
        self._model.eval()
        self._state = None

    async def reset(self, instruction: str) -> None:
        if self._model is None:
            raise NotConfigured(COMPONENT, "VptPolicy.load() has not run: " + ENABLE, config_key="models.policy_weights_path")
        self._state = None

    async def act(self, inp: PolicyInput) -> PolicyOutput:
        if self._model is None:
            raise NotConfigured(COMPONENT, "VptPolicy.load() has not run: " + ENABLE, config_key="models.policy_weights_path")
        if inp.frame is None:
            raise NotConfigured(COMPONENT, "the policy needs frames; run it on a PixelBody with a frame source")
        torch = self._torch
        import cv2  # noqa: PLC0415

        rgb = cv2.cvtColor(cv2.resize(inp.frame.pixels, (INPUT_SIZE, INPUT_SIZE), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
        x = torch.from_numpy(rgb).to(self.device).unsqueeze(0)
        with torch.no_grad():
            buttons_logits, camera_logits, self._state = self._model(x, self._state)
        probs = torch.sigmoid(buttons_logits[0] / self.temperature)
        buttons = (probs > 0.5).to(torch.int64).cpu().numpy()
        cam = torch.argmax(camera_logits[0], dim=-1).cpu().numpy()
        action = self.action_space.decode(buttons, cam)
        return PolicyOutput(chunk=ActionChunk.of(action), info={"button_probs": probs.cpu().numpy().tolist()})
