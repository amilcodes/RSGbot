"""The user 2026-10-10: "continue with the fixed program from where it stopped". ``CONTINUE_to_nether`` sets nothing up:
no scenario.start (no teleport, no kit), nothing declared, and the director neither samples nor stops an earlier
attempt's scenario record."""

from __future__ import annotations

from typing import Any

from rsg.live.arena import CONTINUE_SCENARIO, PracticeArena
from rsg.live.spec import CATALOGUE, declared_inventory


class FakeScenarios:
    def __init__(self) -> None:
        self.started: list[Any] = []
        self.stopped: list[str] = []

    async def start(self, *a: Any, **kw: Any) -> dict[str, Any]:
        self.started.append((a, kw))
        return {"run_id": "sc-x"}

    async def status(self) -> dict[str, Any]:
        return {"run_id": "sc-earlier", "outcome": None, "stats": {"deaths": 3}}

    async def stop(self, reason: str) -> dict[str, Any]:
        self.stopped.append(reason)
        return {}


async def test_continue_starts_no_scenario_and_stops_none() -> None:
    sc = FakeScenarios()
    arena = PracticeArena(object(), scenarios=sc)
    spec = CATALOGUE["CONTINUE_to_nether"]
    out = await arena.setup(spec.setup)
    assert sc.started == [] and out["record"]["scenario"] == CONTINUE_SCENARIO
    assert await arena.stop_scenario("ended") == {"run_id": "sc-earlier", "outcome": None, "stats": {"deaths": 3}}
    assert sc.stopped == []  # the earlier attempt's record is not this attempt's
    assert declared_inventory(spec) is None and not spec.setup.stop_scenario_after
