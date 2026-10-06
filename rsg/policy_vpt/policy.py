"""NativeVptPolicy: OpenAI VPT or STEVE-1 behind the Track B ``VisuomotorPolicy`` interface.

``rsg.motor.policy.vpt.VptPolicy`` delegates here when ``models.policy_weights_path`` points
at a VPT/STEVE-1 ``.weights`` file or an experiment spec (``models/policy_vpt.yaml``); see
:class:`rsg.policy_vpt.model.ModelSpec`.

* :meth:`decide` is one model step: frame -> preprocess (title bar, 128x128, INTER_LINEAR,
  RGB) -> recurrent step (state kept here; reset per skill) -> decoded ``PolicyAction`` for
  one tick. The learned task skills (:mod:`rsg.policy_vpt.skills`) call it and do their own
  chunking, pausing and stepping.
* :meth:`act` adapts it to the generic 20 Hz ``PolicySkill`` (``motor.policy_run``): the
  decision becomes a chunk of ``min(chunk_ticks, 2)`` ticks.

Inference runs in one worker thread (``run_in_executor``) so the event loop keeps serving the
body while MPS computes; the model is only ever touched from that thread.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np

from rsg.core.availability import Availability, HealthReport
from rsg.core.errors import NotConfigured
from rsg.motor.policy.actions import PolicyAction
from rsg.motor.policy.protocol import PolicyInput, PolicyOutput

from .chunking import ChunkConfig, as_policy_chunk
from .conditioning import GoalResolver, match_visual_prompt
from .decode import decode_factored
from .model import ModelSpec, PolicyModel, TorchVptModel
from .preprocess import PreprocessConfig, to_agent_rgb

COMPONENT = "motor.policy"
EXPERIMENT_NOTE = "experimental native VPT/STEVE-1 controller (rsg.policy_vpt); research only, never validated in a live game"


@dataclass(frozen=True)
class Decision:
    action: PolicyAction  # one tick, as decoded (before any safety filter)
    factored: dict[str, np.ndarray]
    infer_ms: float  # preprocess + model step, wall clock
    info: dict[str, Any] = field(default_factory=dict)


class NativeVptPolicy:
    """A loaded VPT/STEVE-1 network plus everything around one step."""

    name = "vpt-native"
    needs_frames = True

    def __init__(
        self,
        spec: ModelSpec,
        *,
        model: PolicyModel | None = None,
        preprocess: PreprocessConfig | None = None,
        chunk: ChunkConfig | None = None,
        goals: GoalResolver | None = None,
        content_height: int | None = None,
    ) -> None:
        self.spec = spec
        self.preprocess = preprocess or PreprocessConfig(aspect=spec.aspect, content_height=content_height)
        self.chunk = chunk or ChunkConfig(ticks=spec.chunk_ticks, camera=spec.chunk_camera)
        self.goals = goals
        self._model: PolicyModel | None = model
        self._executor: ThreadPoolExecutor | None = None
        self._first = True
        self.goal_source: str | None = None
        self.name = f"vpt-native:{spec.label}"

    # -- lifecycle ---------------------------------------------------------------------------------------------
    @property
    def loaded(self) -> bool:
        return self._model is not None

    def availability(self) -> HealthReport:
        missing = self.spec.missing_files()
        if missing:
            return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=f"missing {', '.join(str(p) for p in missing)}", enable_hint="python -m rsg.policy_vpt.fetch")
        if self._model is None:
            return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail=f"{self.spec.label} present, not loaded; {EXPERIMENT_NOTE}")
        return HealthReport(component=COMPONENT, availability=Availability.UNTESTED, detail=f"{self.spec.label} loaded; {EXPERIMENT_NOTE}")

    def load(self) -> None:
        if self._model is not None:
            return
        missing = self.spec.missing_files()
        if missing:
            raise NotConfigured(COMPONENT, f"missing {', '.join(str(p) for p in missing)}: run python -m rsg.policy_vpt.fetch", config_key="models.policy_weights_path")
        try:
            import torch  # noqa: F401, PLC0415
        except ImportError as exc:
            raise NotConfigured(COMPONENT, "install torch (pip install 'rsg-agent[vpt]')", doc="docs/LICENSING.md") from exc
        m = TorchVptModel(self.spec)
        try:
            m.load()
        except (RuntimeError, ValueError, OSError, KeyError) as exc:
            raise NotConfigured(COMPONENT, f"{self.spec.label} did not load: {type(exc).__name__}: {exc}"[:400], config_key="models.policy_weights_path") from exc
        self._model = m
        if self.spec.kind == "steve1" and self.goals is None:
            self.goals = GoalResolver(device=getattr(m, "device", None))

    def _require(self) -> PolicyModel:
        if self._model is None:
            raise NotConfigured(COMPONENT, "NativeVptPolicy.load() has not run", config_key="models.policy_weights_path")
        return self._model

    async def _run(self, fn: Any, *args: Any, **kw: Any) -> Any:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vpt")
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(self._executor, lambda: fn(*args, **kw))

    # -- conditioning ------------------------------------------------------------------------------------------
    def prompt_for(self, instruction: str) -> str | None:
        """The STEVE-1 prompt for an instruction: a visual-prompt match, else the spec's default."""
        if match_visual_prompt(instruction) is not None:
            return instruction
        return self.spec.prompt or instruction

    async def reset(self, instruction: str) -> None:
        m = self._require()
        self._first = True
        self.goal_source = None
        if self.spec.kind == "steve1":
            if self.goals is None:
                self.goals = GoalResolver()
            prompt = self.prompt_for(instruction)
            goal = self.goals.resolve(prompt or "")
            m.set_goal(goal.embedding)
            self.goal_source = goal.source
        await self._run(m.reset)

    # -- one step ----------------------------------------------------------------------------------------------
    def _step_sync(self, frame: Any) -> Decision:
        m = self._require()
        t0 = time.perf_counter()
        img = to_agent_rgb(frame, self.preprocess)
        out = m.step(img, first=self._first)
        self._first = False
        action = decode_factored(out.factored)
        return Decision(action=action, factored=out.factored, infer_ms=(time.perf_counter() - t0) * 1000.0, info=dict(out.info))

    async def decide(self, frame: Any) -> Decision:
        """One model step on ``frame`` (a Frame or an HxWx3 BGR array)."""
        if frame is None:
            raise NotConfigured(COMPONENT, "the learned controller needs frames; run it on a PixelBody")
        self._require()
        return await self._run(self._step_sync, frame)

    async def act(self, inp: PolicyInput) -> PolicyOutput:
        if inp.frame is None:
            raise NotConfigured(COMPONENT, "the policy needs frames; run it on a PixelBody with a frame source")
        d = await self.decide(inp.frame)
        return PolicyOutput(chunk=as_policy_chunk(d.action, self.chunk), info={"infer_ms": d.infer_ms, "goal": self.goal_source, **d.info})

    def with_chunk(self, ticks: int, camera: str | None = None) -> "NativeVptPolicy":
        """A view of this policy with another chunk length (shares the loaded model)."""
        other = NativeVptPolicy(self.spec, model=self._model, preprocess=self.preprocess, chunk=ChunkConfig(ticks=ticks, camera=camera or self.chunk.camera), goals=self.goals)
        other._executor = self._executor
        return other

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=False)
            self._executor = None

    # -- skills ------------------------------------------------------------------------------------------------
    def task_skills(self) -> list[Any]:
        """The learned task skills (policy.chop_tree, policy.mine_stone, policy.mine_ore, policy.explore)."""
        from .skills import build_task_skills  # noqa: PLC0415

        return build_task_skills(self)


class UnreadableSpec:
    """Stands in for the native policy when the configured spec cannot be read (fails closed)."""

    name = "vpt-native:unreadable"
    needs_frames = True
    goal_source = None
    chunk = None

    def __init__(self, path: Any, error: str) -> None:
        self.path = path
        self.error = error

    def availability(self) -> HealthReport:
        return HealthReport(component=COMPONENT, availability=Availability.NOT_CONFIGURED, detail=f"{self.path}: {self.error}", enable_hint="see docs/modules/policy_vpt.md")

    def load(self) -> None:
        raise NotConfigured(COMPONENT, f"{self.path}: {self.error}", config_key="models.policy_weights_path")

    async def reset(self, instruction: str) -> None:
        self.load()

    async def decide(self, frame: Any) -> Decision:
        self.load()
        raise AssertionError("unreachable")

    async def act(self, inp: PolicyInput) -> PolicyOutput:
        self.load()
        raise AssertionError("unreachable")

    def task_skills(self) -> list[Any]:
        return []


def native_policy_for(path: Any, **kw: Any) -> NativeVptPolicy | UnreadableSpec:
    """Build (not load) the native policy for a ``models.policy_weights_path`` value."""
    try:
        spec = ModelSpec.from_path(path)
    except Exception as exc:  # noqa: BLE001 - a bad spec (missing file, YAML error, bad key) fails closed
        return UnreadableSpec(path, f"{type(exc).__name__}: {exc}"[:300])
    device = kw.pop("device", None)
    if device is not None:
        spec = replace(spec, device=str(device))
    return NativeVptPolicy(spec, **kw)
