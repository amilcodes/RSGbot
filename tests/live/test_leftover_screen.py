"""Attempt setup closes a container screen the previous attempt left open (live W1 2026-10-06:
a heartbeat lapse during an inventory read left the inventory up and every later trial was
refused "the game is not in a world (screen inventory)"). Other screens still refuse."""

from types import SimpleNamespace

import pytest

from rsg.core.body import PrimitiveResult
from rsg.core.observation import ScreenState, ScreenType
from rsg.live.director import AttemptRefused, SegmentDirector


class _Body:
    def __init__(self, screens):
        self.screens = list(screens)
        self.closed = 0
        self.actuator = SimpleNamespace()

    async def observe(self):
        scr = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return SimpleNamespace(screen=SimpleNamespace(value_or_none=lambda: ScreenState(screen=scr)))

    async def close_screen(self):
        self.closed += 1
        return PrimitiveResult(ok=True)


class _Director:
    _ensure_running = SegmentDirector._ensure_running

    def __init__(self):
        self.log = []

    def _oplog(self, action, result=""):
        self.log.append((action, result))

    async def _ensure_f3(self, agent):
        self.f3 = True

    async def _declare_hitboxes(self, agent):
        pass


async def test_a_leftover_inventory_is_closed_before_setup():
    d, body = _Director(), _Body([ScreenType.INVENTORY, ScreenType.IN_GAME])
    await d._ensure_running(SimpleNamespace(body=body))
    assert body.closed == 1 and d.f3 is True
    assert d.log and "inventory" in d.log[0][1]


async def test_a_screen_read_as_credits_or_unknown_is_closed_before_setup():
    """Live 2026-10-24 EC2 i1: an inventory left open under an item tooltip read as the credits; the restart was refused."""
    for scr in (ScreenType.CREDITS, ScreenType.UNKNOWN):
        d, body = _Director(), _Body([scr, ScreenType.IN_GAME])
        await d._ensure_running(SimpleNamespace(body=body))
        assert body.closed == 1 and d.f3 is True, scr


async def test_a_title_screen_still_refuses():
    d, body = _Director(), _Body([ScreenType.TITLE])
    with pytest.raises(AttemptRefused):
        await d._ensure_running(SimpleNamespace(body=body))
    assert body.closed == 0


async def test_a_screen_that_will_not_close_refuses():
    d, body = _Director(), _Body([ScreenType.INVENTORY, ScreenType.INVENTORY])
    with pytest.raises(AttemptRefused):
        await d._ensure_running(SimpleNamespace(body=body))
    assert body.closed == 1


class _DeadBody(_Body):
    def __init__(self, screens):
        super().__init__(screens)
        self.clicked = []

    async def click_widget(self, widget_id):
        self.clicked.append(widget_id)
        return PrimitiveResult(ok=True)


async def test_a_leftover_death_screen_is_respawned_before_setup():
    # route tour 2026-10-07: S5c died at its very end; every later setup was refused on the death screen
    d, body = _Director(), _DeadBody([ScreenType.DEATH, ScreenType.DEATH, ScreenType.IN_GAME])
    await d._ensure_running(SimpleNamespace(body=body))
    assert body.clicked == ["death.respawn"] and d.f3 is True
    assert "respawned" in d.log[0][0]


async def test_a_death_screen_that_stays_up_refuses():
    d, body = _Director(), _DeadBody([ScreenType.DEATH])
    with pytest.raises(AttemptRefused):
        await d._ensure_running(SimpleNamespace(body=body))
    assert body.clicked == ["death.respawn"]
