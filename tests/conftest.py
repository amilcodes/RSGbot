"""Shared pytest configuration.

The process-global installed ruleset (rsg.core.ruleset.install_ruleset) is reset after
every test so tests stay independent. Process guards (import / filesystem audit hooks)
are NEVER installed in the pytest process: guard tests spawn a child interpreter.
"""

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from rsg.core import ruleset as _ruleset  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_installed_ruleset():
    yield
    _ruleset._unsafe_reset_active_ruleset_for_tests()


@pytest.fixture
def project_root() -> Path:
    return ROOT
