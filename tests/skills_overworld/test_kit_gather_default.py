"""craft_kit gathers by default: a Claude strategist directive naming the skill without params
must still get logs (live S1 attempt 20261006-110322-llm failed kit_incomplete in 5 s)."""

from rsg.skills.overworld.kit import CraftKitParams


def test_craft_kit_gathers_by_default():
    assert CraftKitParams().gather is True
    assert CraftKitParams(gather=False).gather is False
