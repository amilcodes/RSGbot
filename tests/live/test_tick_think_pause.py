"""TRAINING think pauses freeze ticks through the oracle (``rsg.live.operator.TickFreezePauser``):
no pause menu, confirmation from ``tick.status``, and one owner-counted freezer shared with the
operator pause (an operator resume never unfreezes a think pause, nor the other way round)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from rsg.core.clock import GameClock, PauseController, PauseReason, PauseVariant
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset
from rsg.live.operator import OracleTickFreezer, TickFreezePauser


class FakeTickClient:
    def __init__(self, holds: bool = True) -> None:
        self._holds = holds
        self.frozen = False
        self.ops: list[str] = []

    def holds(self, ch: Channel) -> bool:
        return self._holds and ch is Channel.SYNC_STEPPING

    async def call(self, op: str, args: Any = None) -> dict[str, Any]:
        self.ops.append(op)
        if op == "tick.freeze":
            self.frozen = True
        elif op == "tick.unfreeze":
            self.frozen = False
        return {"frozen": self.frozen}


class FakeBody:
    def __init__(self) -> None:
        self.released = 0
        self.menu_presses = 0

    async def release_all(self) -> None:
        self.released += 1

    async def pause(self, variant: Any) -> None:  # the in-game menu: must never be used
        self.menu_presses += 1


def _arena(client: Any) -> Any:
    return type("Arena", (), {"client": client})()


@pytest.fixture
def training() -> Ruleset:
    return install_ruleset(Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id="t-tick"))


def test_freezer_counts_owners() -> None:
    cl = FakeTickClient()
    fz = OracleTickFreezer(_arena(cl))

    async def go() -> None:
        await fz.freeze("think")
        await fz.freeze()  # the operator pause, while the agent thinks
        assert cl.ops == ["tick.freeze"] and cl.frozen
        await fz.unfreeze()  # the operator resumes: the think pause still holds the world
        assert cl.frozen and cl.ops == ["tick.freeze"]
        await fz.unfreeze("think")
        assert not cl.frozen and cl.ops == ["tick.freeze", "tick.unfreeze"]
        assert await fz.frozen() is False

    asyncio.run(go())


def test_think_pause_freezes_ticks_instead_of_the_menu(training: Ruleset) -> None:
    cl = FakeTickClient()
    fz = OracleTickFreezer(_arena(cl))
    body = FakeBody()
    pauser = TickFreezePauser(body, fz)
    clock = GameClock()
    clock.start()
    pc = PauseController(training, clock, pauser, preferred_variant=PauseVariant.ESC_MENU)

    async def go() -> None:
        async with pc.think(PauseReason.THINK_ARBITER):
            assert pc.paused and cl.frozen and body.released == 1
        assert not pc.paused and not cl.frozen
        # the operator holds the world when the think ends: the think pause still counts as over
        await pc.pause(PauseReason.THINK_STRATEGIST)
        await fz.freeze()
        await pc.resume()
        assert not pc.paused and cl.frozen
        await fz.unfreeze()
        assert not cl.frozen

    asyncio.run(go())
    assert body.menu_presses == 0
    assert pauser.record()["pauses"] == 2 and pauser.record()["mode"] == "tick_freeze"


def test_failed_freeze_is_not_confirmed(training: Ruleset) -> None:
    class Broken(FakeTickClient):
        async def call(self, op: str, args: Any = None) -> dict[str, Any]:
            if op == "tick.freeze":
                raise RuntimeError("gate TICK refused")
            return await super().call(op, args)

    fz = OracleTickFreezer(_arena(Broken()))
    clock = GameClock()
    clock.start()
    pc = PauseController(training, clock, TickFreezePauser(FakeBody(), fz))
    from rsg.core.errors import Unavailable

    with pytest.raises(Unavailable):
        asyncio.run(pc.pause(PauseReason.THINK_ARBITER))
    assert not pc.paused and fz.owners == set()
