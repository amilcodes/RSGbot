"""Site hygiene: a reused scenario site is cleared of what earlier attempts built (night 05:03, P1 found a lit
portal from an earlier run at the portal.lava_pool_cast pool and planned to walk into it)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from rsg.live.arena import PracticeArena, residue_commands
from rsg.live.spec import ScenarioSetup, get_segment

REC = {"run_id": "r1", "anchors": {"pool": {"pos": [-78, 68, -15], "dimension": "minecraft:overworld"}}}


def test_s2_portal_clears_portal_residue_around_the_pool() -> None:
    cmds = residue_commands(get_segment("S2_portal").setup, REC)
    assert cmds[0] == "/fill -88 65 -25 -68 76 -5 minecraft:air replace minecraft:nether_portal"
    assert [c.rsplit(" ", 1)[1] for c in cmds] == ["minecraft:nether_portal", "minecraft:fire", "minecraft:obsidian"]


def test_no_anchor_or_no_declaration_means_no_commands() -> None:
    assert residue_commands(ScenarioSetup(scenario="spawn.structureless"), REC) == []
    assert residue_commands(get_segment("S2_portal").setup, {"anchors": {}}) == []
    assert residue_commands(get_segment("S2_portal").setup, None) == []


class _Client:
    def __init__(self) -> None:
        self.lines: list[str] = []

    async def world_command(self, line: str) -> Any:
        self.lines.append(line)
        return SimpleNamespace(result=1, feedback=())


class _Scenarios:
    async def start(self, *a: Any, **k: Any) -> dict[str, Any]:
        return dict(REC)

    def close(self) -> None:
        pass


def test_arena_runs_residue_commands_after_start_and_before_post_commands() -> None:
    client = _Client()
    arena = PracticeArena(client, scenarios=_Scenarios())
    setup = get_segment("S2_portal").setup.model_copy(update={"post_commands": ("/time set 1000",)})
    out = asyncio.run(arena.setup(setup))
    assert [l.split()[0] for l in client.lines] == ["/fill", "/fill", "/fill", "/time"]
    assert len(out["residue_commands"]) == 3
