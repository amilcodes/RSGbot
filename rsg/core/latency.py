"""Per-layer cadence and latency budgets, runtime histograms and the latency alarm.

Budgets (design report, "The stack, layer by layer"):

    layer             cadence             budget
    shell capture     every frame         5-15 ms
    input injection   per event           a few ms (unmeasured: measure in the pixel self-test)
    perception        20 Hz               ~10-15 ms
    motor inference   20 Hz               30-40 ms
    motor end-to-end  20 Hz               < 100 ms, NEVER > 200 ms (alarm)
    arbiter           2-10 Hz             < 250 ms
    strategist        events + 10-30 s    3-5 s per call, never blocking
    supervisor        1 Hz                (cheap)

Action chunks stay at one or two ticks (three-action chunks cut JARVIS-VLA's success
from 0.67 to 0.20).
"""

import bisect
from collections import deque
from enum import StrEnum
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

MAX_ACTION_CHUNK_TICKS = 2


class Layer(StrEnum):
    SHELL_CAPTURE = "shell_capture"
    INPUT_INJECTION = "input_injection"
    PERCEPTION = "perception"
    MOTOR_INFERENCE = "motor_inference"
    MOTOR_E2E = "motor_e2e"
    ARBITER = "arbiter"
    STRATEGIST = "strategist"
    SUPERVISOR = "supervisor"


class LayerBudget(BaseModel):
    model_config = ConfigDict(frozen=True)

    cadence_hz: tuple[float, float] | None
    target_ms: float
    alarm_ms: float


DEFAULT_BUDGETS: dict[Layer, LayerBudget] = {
    Layer.SHELL_CAPTURE: LayerBudget(cadence_hz=None, target_ms=15.0, alarm_ms=30.0),
    Layer.INPUT_INJECTION: LayerBudget(cadence_hz=None, target_ms=5.0, alarm_ms=20.0),
    Layer.PERCEPTION: LayerBudget(cadence_hz=(20.0, 20.0), target_ms=15.0, alarm_ms=50.0),
    Layer.MOTOR_INFERENCE: LayerBudget(cadence_hz=(20.0, 20.0), target_ms=40.0, alarm_ms=50.0),
    Layer.MOTOR_E2E: LayerBudget(cadence_hz=(20.0, 20.0), target_ms=100.0, alarm_ms=200.0),
    Layer.ARBITER: LayerBudget(cadence_hz=(2.0, 10.0), target_ms=250.0, alarm_ms=500.0),
    Layer.STRATEGIST: LayerBudget(cadence_hz=(1.0 / 30.0, 1.0 / 10.0), target_ms=5000.0, alarm_ms=15000.0),
    Layer.SUPERVISOR: LayerBudget(cadence_hz=(1.0, 1.0), target_ms=50.0, alarm_ms=250.0),
}


class LatencyBudgets(BaseModel):
    model_config = ConfigDict(frozen=True)

    budgets: dict[Layer, LayerBudget] = Field(default_factory=lambda: dict(DEFAULT_BUDGETS))

    def get(self, layer: Layer) -> LayerBudget:
        return self.budgets.get(layer, DEFAULT_BUDGETS[layer])


HISTOGRAM_EDGES_MS: tuple[float, ...] = (1, 2, 5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200, 300, 500, 1000, 2000, 5000, 10000)


class LatencyMonitor:
    def __init__(
        self,
        budgets: LatencyBudgets | None = None,
        publish: Callable[[Any], None] | None = None,
        reservoir: int = 2048,
    ) -> None:
        self.budgets = budgets or LatencyBudgets()
        self._publish = publish
        self._counts: dict[Layer, list[int]] = {l: [0] * (len(HISTOGRAM_EDGES_MS) + 1) for l in Layer}
        self._samples: dict[Layer, deque[float]] = {l: deque(maxlen=reservoir) for l in Layer}
        self.alarms: dict[Layer, int] = {l: 0 for l in Layer}

    def record(self, layer: Layer, ms: float) -> bool:
        """Record one sample; returns True (and publishes LatencyAlarm) when over the alarm bound."""
        idx = bisect.bisect_left(HISTOGRAM_EDGES_MS, ms)
        self._counts[layer][idx] += 1
        self._samples[layer].append(ms)
        budget = self.budgets.get(layer)
        if ms > budget.alarm_ms:
            self.alarms[layer] += 1
            if self._publish is not None:
                from .events import LatencyAlarm

                self._publish(LatencyAlarm(layer=layer.value, ms=ms, budget_ms=budget.alarm_ms))
            return True
        return False

    def histogram(self, layer: Layer) -> dict[str, int]:
        labels = [f"<={e:g}" for e in HISTOGRAM_EDGES_MS] + [f">{HISTOGRAM_EDGES_MS[-1]:g}"]
        return dict(zip(labels, self._counts[layer]))

    def percentile(self, layer: Layer, q: float) -> float | None:
        xs = sorted(self._samples[layer])
        if not xs:
            return None
        k = min(len(xs) - 1, max(0, int(round(q / 100.0 * (len(xs) - 1)))))
        return xs[k]

    def summary(self) -> dict[str, dict[str, float | int | None]]:
        return {
            l.value: {
                "n": len(self._samples[l]),
                "p50": self.percentile(l, 50),
                "p95": self.percentile(l, 95),
                "alarms": self.alarms[l],
            }
            for l in Layer
        }
