"""Fixtures for the validation tests (helpers live in rsg.validation.testing)."""

import pytest

from rsg.core.config import Settings
from rsg.knowledge.facts import load_fact_base
from rsg.validation.spec import ValidationCatalog

_FACTS = None


@pytest.fixture
def facts():
    """The real fact base (core + data/facts), without overlays."""
    global _FACTS
    if _FACTS is None:
        _FACTS = load_fact_base(Settings(), include_overlays=False)
    return _FACTS


@pytest.fixture
def catalog():
    return ValidationCatalog.load()


@pytest.fixture
def tmp_settings(tmp_path):
    """Settings whose writable paths all live under tmp_path."""
    s = Settings()
    s.paths.validation_results_dir = tmp_path / "validation_results"
    s.paths.runs_dir = tmp_path / "runs"
    s.paths.calibration_dir = tmp_path / "calibration"
    return s
