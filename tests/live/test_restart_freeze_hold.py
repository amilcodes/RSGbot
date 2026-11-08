"""An in-place restart keeps the world frozen into lockstep (live 2026-11-08 END-59: the next attempt's start unfroze a
world left frozen at the stop, and ~90 ticks ran unsteered before lockstep froze it again; a fireball's cloud landed on
the player, 15 -> 4 -> dead)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from rsg.live.director import START_HOLD_OWNER, SegmentDirector


class FakeFreezer:
    def __init__(self, frozen: bool) -> None:
        self.server_frozen = frozen
        self.owners: set[str] = set()
        self.unfreezes = 0

    def available(self):
        return True, "fake"

    async def frozen(self):
        return self.server_frozen

    async def force_unfreeze(self):
        self.owners.clear()
        self.server_frozen = False
        self.unfreezes += 1

    async def freeze(self, owner: str = "operator"):
        self.owners.add(owner)
        self.server_frozen = True

    async def unfreeze(self, owner: str = "operator"):
        self.owners.discard(owner)
        if not self.owners:
            self.server_frozen = False
            self.unfreezes += 1


def _director(scenario: str, lockstep: bool, fz: FakeFreezer) -> SegmentDirector:
    d = SegmentDirector.__new__(SegmentDirector)
    d.options = SimpleNamespace(think_pause="tick_freeze", commander={"lockstep": lockstep})
    d.spec = SimpleNamespace(setup=SimpleNamespace(scenario=scenario))
    d._freezer = fz
    d._think = None
    d.ruleset = SimpleNamespace(mode=SimpleNamespace(value="training"), role=SimpleNamespace(value="trainer"))
    d.logged = []
    d._oplog = lambda a, r: d.logged.append((a, r))  # type: ignore[method-assign]
    return d


def _agent():
    return SimpleNamespace(body=SimpleNamespace(), pause=SimpleNamespace(actuator=None))


def test_an_in_place_restart_onto_lockstep_keeps_the_world_frozen_until_lockstep_holds_it():
    async def go():
        fz = FakeFreezer(frozen=True)
        d = _director("continue", True, fz)
        await d._setup_think_pause(_agent())
        assert fz.server_frozen and fz.unfreezes == 0 and START_HOLD_OWNER in fz.owners
        await fz.freeze("lockstep")  # LockstepSession.start
        await d._release_start_hold()
        assert fz.server_frozen and fz.unfreezes == 0 and fz.owners == {"lockstep"}
        assert any("kept" in r for _, r in d.logged)

    asyncio.run(go())


def test_a_fresh_setup_or_no_lockstep_still_unfreezes_a_leftover_freeze():
    async def go():
        for scenario, lockstep in (("end.arrival", True), ("continue", False)):
            fz = FakeFreezer(frozen=True)
            d = _director(scenario, lockstep, fz)
            await d._setup_think_pause(_agent())
            assert not fz.server_frozen and fz.unfreezes == 1 and not fz.owners, (scenario, lockstep)

    asyncio.run(go())


def test_the_start_hold_is_let_go_when_lockstep_never_takes_over():
    async def go():
        fz = FakeFreezer(frozen=True)
        d = _director("continue", True, fz)
        await d._setup_think_pause(_agent())
        await d._release_start_hold()  # lockstep refused: the world runs as before
        assert not fz.server_frozen and not fz.owners

    asyncio.run(go())
