"""Fixtures for the knowledge module tests (no network, no Mojang data, no real jar)."""

from __future__ import annotations

from pathlib import Path

import pytest

from rsg.core.config import PathsConfig, Settings
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset
from rsg.knowledge.facts import load_fact_base
from rsg.knowledge.goal_graph import GoalGraph


@pytest.fixture
def reviewer() -> Ruleset:
    """An installed OFFLINE_SIM / REVIEWER ruleset (reset after the test by tests/conftest.py)."""
    return install_ruleset(Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER, run_id="test-review"))


@pytest.fixture
def fact_token(reviewer: Ruleset):
    return reviewer.require(Channel.FACT_WRITE)


@pytest.fixture
def tmp_settings(tmp_path: Path) -> Settings:
    """Settings whose data, lessons and validation dirs live under ``tmp_path`` (empty)."""
    data = tmp_path / "data"
    (data / "facts").mkdir(parents=True)
    return Settings(
        paths=PathsConfig(
            project_root=tmp_path,
            data_dir=data,
            lessons_dir=data / "lessons",
            validation_results_dir=data / "validation_results",
            runs_dir=tmp_path / "runs",
            calibration_dir=tmp_path / "calibration",
            eval_sink_dir=tmp_path / "runs" / "_eval_sink",
        )
    )


@pytest.fixture(scope="session")
def repo_facts() -> FactBase:
    return load_fact_base()


@pytest.fixture(scope="session")
def graph(repo_facts: FactBase) -> GoalGraph:
    return GoalGraph(repo_facts)
