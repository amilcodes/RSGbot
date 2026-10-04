"""1.16.1 relay stub: MCio-style synchronous stepping with in-band frames and input.

MineRL and MineStudio target 1.16.5 and MCio targets 1.21.3; nothing lists 1.16.1. The
design (``relay_1_16_1.md`` next to this file) is a small Fabric relay that, per step,
applies the policy's input events inside the client, runs exactly N client+server ticks,
renders, and returns the framebuffer and a state snapshot over one socket, so training
needs neither OS input injection nor screen capture.

Today the rsg-practice mod's ``tick.*`` API covers the stepping half
(:class:`rsg.training.stepping.PracticeTickStepper`), with OS-level input and capture for
the other half. The two classes below are the planned backends. They are placeholders: they
raise ``NotConfigured`` and never return a frame or a step they did not take.
"""

from __future__ import annotations

from typing import Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.availability import placeholder
from rsg.core.errors import NotConfigured
from rsg.core.ruleset import CapabilityToken

from .stepping import StepResult, SteppedObservation, SyncStepperAdapter, TickStatus

COMPONENT = "training.relay"
RELAY_ENABLE = (
    "build and install the 1.16.1 relay mod described in rsg/training/relay_1_16_1.md "
    "(until then use PracticeTickStepper over the rsg-practice mod)"
)
OS_ENABLE = "OS-level stepping cannot step exact ticks without a mod; use the rsg-practice tick API (docs/PRACTICE_MOD.md)"


class RelayConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = "127.0.0.1"
    port: int = Field(default=47616, ge=1, le=65535)
    frame_delivery: Literal["readback", "capture"] = "readback"  # framebuffer readback in-band, or OS capture
    frame_size: tuple[int, int] = (640, 360)  # (w, h) of readback frames
    step_timeout_ms: int = Field(default=60_000, ge=1)
    max_step: int = Field(default=64, ge=1)


class _NotBuilt(SyncStepperAdapter):
    """Shared fail-closed surface for planned stepping backends."""

    _component = COMPONENT
    _enable = RELAY_ENABLE

    def _fail(self) -> NotConfigured:
        return NotConfigured(self._component, self._enable)

    async def status(self) -> TickStatus:
        raise self._fail()

    async def freeze(self) -> TickStatus:
        raise self._fail()

    async def unfreeze(self) -> TickStatus:
        raise self._fail()

    async def step(self, n: int = 1) -> StepResult:
        raise self._fail()

    async def step_observe(self, n: int = 1, observe: Mapping[str, Any] | None = None) -> SteppedObservation:
        raise self._fail()

    async def observe(self, observe: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
        raise self._fail()


@placeholder(COMPONENT, RELAY_ENABLE)
class Relay116Stepper(_NotBuilt):
    """Planned client of the 1.16.1 relay mod (``SyncStepper`` plus in-band frames and input)."""

    def __init__(self, *tokens: CapabilityToken, config: RelayConfig | None = None) -> None:
        super().__init__(*tokens, max_step=(config or RelayConfig()).max_step)
        self.config = config or RelayConfig()
        raise NotConfigured(COMPONENT, RELAY_ENABLE)


@placeholder("training.os_stepping", OS_ENABLE)
class OsLevelStepper(_NotBuilt):
    """Pause-menu stepping through OS input only (documented as not exact; never enabled)."""

    _component = "training.os_stepping"
    _enable = OS_ENABLE

    def __init__(self, *tokens: CapabilityToken) -> None:
        super().__init__(*tokens)
        raise NotConfigured("training.os_stepping", OS_ENABLE)
