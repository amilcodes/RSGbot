"""Training-module adapters over the practice client (TRAINING / TRAINER, and TEACHER for labels).

The training module defines the interfaces and already implements them over any
``rsg.training.label_source.OracleSession``; the practice client *is* such a session. These
factories wire the two together and hand the client the extra capability each adapter needs:

* :func:`practice_label_source`: ``LabelSource`` over the ``labels`` channel
  (``TEACHER_LABELS``), the detector's auto-labels aligned with ``clock.sync``;
* :func:`practice_tick_stepper`: ``SyncStepper`` over ``tick.*`` (``SYNC_STEPPING``). The
  token comes only from :class:`~rsg.training.training_mode.TrainingMode`, which refuses every
  ruleset except TRAINING / TRAINER; this package never mints it;
* :func:`practice_scenario_control`: ``ScenarioControl`` over ``scenario.*`` (``COMMANDS``);
* :class:`PracticeTrainingLink`: all of the above from one TrainingMode and one session.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping

from rsg.core.availability import untested
from rsg.core.events import Event
from rsg.core.ruleset import CapabilityToken, Channel, Ruleset
from rsg.training.label_source import ClockSync, OracleLabelSource, sync_clock
from rsg.training.scenarios import PracticeScenarioControl
from rsg.training.stepping import PracticeTickStepper
from rsg.training.training_mode import TrainingMode

from .client import PracticeOracleClient
from .config import PracticeClientConfig

DEFAULT_MAX_STEP = 64
"""Step cap when the mod's ``tick.max_step`` is unknown (the training module's default)."""


def practice_label_source(
    client: PracticeOracleClient,
    token: CapabilityToken,
    *,
    configure: Mapping[str, Any] | None = None,
    source_id: str = "practice.labels",
) -> OracleLabelSource:
    """A live label stream (``token``: ``TEACHER_LABELS``, granted to TEACHER and TRAINER)."""
    client.grant(token)
    return OracleLabelSource(client, token, configure=configure, source_id=source_id)


def mod_max_step(client: PracticeOracleClient) -> int | None:
    """The mod's ``tick.max_step`` from the practice instance's config file, if readable."""
    mc = client.config.mod_config()
    return mc.tick_max_step if mc is not None else None


LOCKSTEP_REQUIREMENTS = "tick.enabled in config/rsg-practice.json, an integrated (single-player) cheats world, Open to LAN closed, uncapped FPS for await_frame"


@untested(f"exercised against rsg.practice.testing.FakePracticeServer only; never against a live rsg-practice build ({LOCKSTEP_REQUIREMENTS})")
def practice_tick_stepper(
    mode: TrainingMode,
    client: PracticeOracleClient,
    *,
    max_step: int | None = None,
    timeout_ms: int = 60_000,
    await_frame: bool = True,
) -> PracticeTickStepper:
    """A ``SyncStepper`` over the mod's tick control; the SYNC_STEPPING token comes from ``mode``.

    ``max_step`` defaults to the mod's own ``tick.max_step`` (requests above it would be
    refused with ``bad_request``), else :data:`DEFAULT_MAX_STEP`.
    """
    cap = max_step if max_step is not None else (mod_max_step(client) or DEFAULT_MAX_STEP)

    def factory(token: CapabilityToken) -> PracticeTickStepper:
        client.grant(token)
        return PracticeTickStepper(client, token, max_step=cap, timeout_ms=timeout_ms, await_frame=await_frame)

    return mode.sync_stepper(factory)


def grant_tick_control(ruleset: Ruleset, client: PracticeOracleClient) -> PracticeTickStepper:
    """Give ``client`` the mod's tick control (``tick.freeze`` / ``unfreeze`` / ``step``) in a
    TRAINING / TRAINER process, for the live harness's think and operator pauses.

    The SYNC_STEPPING token is minted by :class:`~rsg.training.training_mode.TrainingMode`, the
    only minter (``tests/training/test_training_mode.py``), for a :class:`PracticeTickStepper`
    whose factory grants it to ``client``; the stepper is returned for callers that step. Raises
    ``RulesetViolation`` outside TRAINING / TRAINER (the ruleset never grants the channel there)."""
    return practice_tick_stepper(TrainingMode(ruleset), client)


def practice_scenario_control(client: PracticeOracleClient, token: CapabilityToken) -> PracticeScenarioControl:
    """Scenario start / status / stop for training episodes (``token``: ``COMMANDS``)."""
    client.grant(token)
    return PracticeScenarioControl(client, token)


@untested(f"exercised against rsg.practice.testing.FakePracticeServer only; never against a live rsg-practice build (lockstep needs {LOCKSTEP_REQUIREMENTS})")
class PracticeTrainingLink:
    """One practice session serving a TRAINING process: labels, stepping, scenarios, clock sync."""

    def __init__(
        self,
        mode: TrainingMode,
        client: PracticeOracleClient | None = None,
        *,
        config: PracticeClientConfig | None = None,
        publish: Callable[[Event], Any] | None = None,
        env: Mapping[str, str] | None = None,
        seed: bool = False,
    ) -> None:
        self.mode = mode
        if client is None:
            tokens = [mode.token(Channel.MINEFLAYER_STATE_FULL)]
            if seed:
                tokens.append(mode.token(Channel.SEED))
            client = PracticeOracleClient(*tokens, config=config, publish=publish, env=env)
        self.client = client

    async def connect(self) -> None:
        await self.client.connect()

    async def close(self) -> None:
        await self.client.close()

    def labels(self, *, configure: Mapping[str, Any] | None = None) -> OracleLabelSource:
        return self.mode.with_token(Channel.TEACHER_LABELS, lambda t: practice_label_source(self.client, t, configure=configure))

    def stepper(self, *, max_step: int | None = None, timeout_ms: int = 60_000, await_frame: bool = True) -> PracticeTickStepper:
        return practice_tick_stepper(self.mode, self.client, max_step=max_step, timeout_ms=timeout_ms, await_frame=await_frame)

    def scenarios(self) -> PracticeScenarioControl:
        return self.mode.with_token(Channel.COMMANDS, lambda t: practice_scenario_control(self.client, t))

    async def clock(self, rounds: int = 8) -> ClockSync:
        """NTP-style offset between the mod's ``mono_ns`` and the local capture clock."""
        return await sync_clock(self.client, rounds, now_ns=self.client.clock_ns)
