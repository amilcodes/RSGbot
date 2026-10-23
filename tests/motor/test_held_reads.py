"""The held-slot read before a use or throw (rsg/motor/primitives/items.py): an unreadable selected slot is read again
a few ticks later before the call is refused (live 2026-10-23 FULL_rsg_village: 20 uses refused right after hotbar
switches, the slot read fine a moment later)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from rsg.core.items import SlotState
from rsg.motor.context import MotorAbort
from rsg.motor.primitives.items import HELD_READS, _read_held


def _snap(state: SlotState, item: str | None = None):
    slot = SimpleNamespace(state=state, stack=SimpleNamespace(item=item) if item else None)
    return SimpleNamespace(slot_known=lambda: True, held=lambda: slot)


class Mc:
    def __init__(self, reads):
        self.reads = list(reads)
        self.waits = 0

    async def snap(self, *need):
        return self.reads.pop(0)

    async def wait(self, n: int) -> None:
        self.waits += 1


async def test_an_unreadable_slot_is_read_again_before_the_use_is_refused():
    mc = Mc([_snap(SlotState.UNKNOWN), _snap(SlotState.STACK, "minecraft:cobblestone")])
    _s, held = await _read_held(mc)
    assert held == "minecraft:cobblestone" and mc.waits == 1


async def test_a_slot_that_stays_unreadable_still_refuses():
    mc = Mc([_snap(SlotState.UNKNOWN)] * HELD_READS)
    with pytest.raises(MotorAbort):
        await _read_held(mc)
    assert mc.waits == HELD_READS - 1
