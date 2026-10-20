"""The live segment director with ``--arbiter commander``, offline (PixelBody over the toy client,
FakePracticeServer as the oracle, a scripted Commander): no game, no OS input, no model."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from rsg.commander.testing import FixedCritic, FixedGlance, ScriptedCommander, program

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


async def test_director_runs_a_commander_attempt_and_records_it(tmp_path: Path) -> None:
    from tests.live.test_segment_harness import _igt_runs, _run_director, _spec

    async def script(world: Any, server: Any) -> None:
        igt = asyncio.create_task(_igt_runs(world, server))
        try:
            await asyncio.sleep(3.0)
            world.player["inventory"] = [{"slot": 0, "item": "minecraft:oak_log", "count": 1, "damage": 0, "max_damage": 0, "nbt": None}]
            await asyncio.sleep(30)
        finally:
            igt.cancel()

    sc = ScriptedCommander([program({"op": "wait", "args": "seconds=2", "budget_s": 4, "on_fail": "skip"}, intent="look before acting")])
    clients = {"commander": sc, "escalation": sc, "glance": FixedGlance(), "critic": FixedCritic(), "critic_opus": FixedCritic()}
    attempt, director, holder = await _run_director(
        tmp_path, _spec(wall_budget_s=15.0), script=script, arbiter="commander", commander={"provider": "scripted"}, commander_clients=clients
    )
    assert attempt["arbiter"] == "commander"
    assert attempt["directives"]["submitted"] == 0  # the segment goal is the Commander's objective root, not a directive
    cmd = attempt["commander"]
    assert cmd["programs"] >= 1 and cmd["infra"] is None
    assert "calls_by_role" in cmd and cmd["usd_billed"] == 0.0
    d = Path(attempt["evidence_dir"])
    md = (d / "decisions.md").read_text()
    assert "PLAN P1" in md and "STEP 1/1 wait" in md
    rows = [json.loads(x) for x in (d / "commander.jsonl").read_text().splitlines()]
    assert any(r["kind"] == "program" for r in rows)
    goal_block = [b.text for b in sc.requests[0].blocks if b.name == "GOAL"][0]
    assert "exit gate" in goal_block  # the segment goal and its gate have their own block (2026-10-17: the plan reaches the model whole)
    assert not holder["client"].keys_down
