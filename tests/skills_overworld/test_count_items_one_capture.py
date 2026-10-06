"""Micro-bench T1 (2026-10-06): counting the six log kinds took six full captures (~1 s of
in-game time) per check, and the drop collection checks after every step. One capture now."""

from types import SimpleNamespace

from rsg.skills.overworld.kit import LOG_IDS, count_items


async def test_count_items_sums_every_item_from_one_capture():
    snaps = []
    hotbar = {"minecraft:birch_log": 2, "minecraft:oak_log": None}

    async def snap(*need):
        snaps.append(need)
        return SimpleNamespace(hotbar_count=lambda item, variant=None: hotbar.get(item, 0) if item in hotbar else 0)

    ledger = {"minecraft:oak_log": 3}
    run = SimpleNamespace(snap=snap, view=SimpleNamespace(inventory=SimpleNamespace(count=lambda item, variant=None: ledger.get(item))))
    assert await count_items(run, list(LOG_IDS)) == 5  # birch 2 (hotbar) + oak 3 (verified ledger)
    assert len(snaps) == 1
