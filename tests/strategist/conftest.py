"""Fixtures for the strategist tests (no network, no keys: every provider is mocked)."""

from __future__ import annotations

import copy
from typing import Any, Callable

import pytest

from rsg.core.gates import OfferedOption, OptionSet
from rsg.core.knowledge import load_phase_table
from rsg.core.ruleset import Channel
from rsg.core.testing import sim_ruleset
from rsg.knowledge import KnowledgeBase
from rsg.strategist.context import ContextAssembler


@pytest.fixture(scope="session")
def kb() -> KnowledgeBase:
    return KnowledgeBase.load()


@pytest.fixture(scope="session")
def phase_table():
    return load_phase_table()


@pytest.fixture
def ruleset():
    return sim_ruleset()


@pytest.fixture
def options() -> OptionSet:
    return OptionSet(
        view_seq=7,
        stage_epoch=2,
        phase="pearls",
        offered=(
            OfferedOption(skill="nether.booth_barter", summary="barter from a sealed booth"),
            OfferedOption(skill="nether.enderman_cell_hunt", summary="hunt endermen from a roofed cell"),
            OfferedOption(skill="survival.eat", summary="eat the best food"),
        ),
        removed=(("nether.loot_bastion", "gate.bastion.no_loot"),),
    )


@pytest.fixture
def digest() -> dict[str, Any]:
    return {
        "seq": 7,
        "phase": "pearls",
        "stage_epoch": 2,
        "igt": {"minutes": 31.5, "exact": True, "paused": False, "day_time_ticks": 4000},
        "position": {"xyz": [120.5, 70.0, -40.2], "status": "ok"},
        "dimension": {"value": "nether", "status": "ok"},
        "vitals": {"health": 18, "hunger": 17},
        "inventory": {"known": True, "items": {"gold_ingot": 40, "ender_pearl": 6, "bread": 5}, "pending": [], "last_full_read_tick": 1200},
        "milestones": {"reached": ["pearls.booth_built"], "count": 1},
        "threats": [],
        "hazards": [],
        "coords": {},
        "death": None,
        "screen": None,
        "bossbar": None,
        "channels": {"ok": ["f3", "hud"]},
    }


@pytest.fixture
def assembler(kb) -> ContextAssembler:
    return ContextAssembler(kb.retriever, kb.phases)


BASE_WIRE: dict[str, Any] = {
    "stage": "pearls",
    "objectives": [
        {"kind": "milestone", "target": "pearls.pearls_14", "priority": 9, "params": []},
        {"kind": "route", "target": "pearls.barter", "priority": 7, "params": [{"key": "max_ingots", "value": 64}]},
    ],
    "risk_policy": None,
    "deadline_adjustments": [],
    "preferred_skills": ["nether.booth_barter"],
    "option_bias": [{"skill": "survival.eat", "bias": 0.3}],
    "lesson_notes": [],
    "rationale": "Barter from the booth until 14 pearls; eat before hunger drops under 18.",
}


@pytest.fixture
def wire() -> Callable[..., dict[str, Any]]:
    def make(**over: Any) -> dict[str, Any]:
        d = copy.deepcopy(BASE_WIRE)
        d.update(over)
        return d

    return make


@pytest.fixture
def lesson_tokens(ruleset):
    return ruleset.require(Channel.LESSON_CANDIDATE_WRITE), ruleset.require(Channel.LESSONS_READ)
