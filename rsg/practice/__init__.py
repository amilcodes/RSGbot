"""rsg.practice: the Python client of the rsg-practice Fabric mod (privileged; never in a ruleset run).

The rsg-practice mod (``mods/rsg-practice``) exposes ground truth, scenarios, detector
labels, tick control and validation experiments over a token-protected NDJSON socket on
127.0.0.1 (``mods/rsg-practice/PROTOCOL.md``). Everything here is a privileged channel:

* :mod:`rsg.practice.client`: :class:`PracticeOracleClient`, a ``PrivilegedAdapter`` that
  checks every op against the capability tokens it holds before anything is sent;
* :mod:`rsg.practice.scenarios`: scenario and kit control over the oracle API, plus
  ``/rsgp`` command builders;
* :mod:`rsg.practice.validation_driver`: the ``ValidationDriver`` of the validation module
  (in-game experiments through ``validate.run``);
* :mod:`rsg.practice.eval_source`: the eval module's ``OracleSource`` over the client;
* :mod:`rsg.practice.training`: label source, sync stepper and scenario control for the
  training module;
* :mod:`rsg.practice.detect`: finds the mod's jar or marker files so a ruleset run can
  refuse to start (``python -m rsg.practice.detect --game-dir DIR``, stdlib-only checks);
* :mod:`rsg.practice.testing`: an in-process fake server speaking the protocol (tests only).

This package must never be imported by a ruleset AGENT (or a ruleset-run EVALUATOR)
process. Until ``rsg.practice`` is on ``rsg.core.guards.AGENT_FORBIDDEN_MODULES`` (core
change request in ``docs/modules/practice_client.md``), importing it while a ruleset-mode
ruleset is installed raises ``PrivilegedImportForbidden`` here; constructing any client
needs tokens that ``Ruleset.require`` never mints in ruleset modes anyway.
"""

from __future__ import annotations

from rsg.core.errors import PrivilegedImportForbidden
from rsg.core.ruleset import active_ruleset


def refuse_in_ruleset_process() -> None:
    """Raise ``PrivilegedImportForbidden`` if a RULESET_* ruleset is installed in this process."""
    rs = active_ruleset()
    if rs is not None and rs.mode.is_ruleset:
        raise PrivilegedImportForbidden(
            f"rsg.practice is a privileged channel and may not be used by {rs.role.value} in {rs.mode.value}",
            name="rsg.practice",
        )


refuse_in_ruleset_process()

from .client import ClientStats, PracticeOracleClient  # noqa: E402
from .config import ModConfigView, PracticeClientConfig  # noqa: E402
from .errors import (  # noqa: E402
    PracticeBadRequest,
    PracticeConflict,
    PracticeDisconnected,
    PracticeNotEnabled,
    PracticeOracleError,
    PracticeProtocolError,
    PracticeTimeout,
    error_from_wire,
)
from .protocol import (  # noqa: E402
    DEFAULT_PORT,
    PROTOCOL_VERSION,
    ClockReading,
    CommandResult,
    GateState,
    HelloInfo,
    OracleEvent,
    PushChannel,
)

__all__ = [
    "ClientStats",
    "ClockReading",
    "CommandResult",
    "DEFAULT_PORT",
    "GateState",
    "HelloInfo",
    "ModConfigView",
    "OracleEvent",
    "PROTOCOL_VERSION",
    "PracticeBadRequest",
    "PracticeClientConfig",
    "PracticeConflict",
    "PracticeDisconnected",
    "PracticeNotEnabled",
    "PracticeOracleClient",
    "PracticeOracleError",
    "PracticeProtocolError",
    "PracticeTimeout",
    "PushChannel",
    "error_from_wire",
    "refuse_in_ruleset_process",
]
