"""Errors of the rsg-practice oracle client.

Every error a mod reply or the session can produce carries the protocol's ``code``
(PROTOCOL.md section 4) as an attribute, so the dependency modules' error translation
(``rsg.training.label_source.raise_for_oracle_error``) and callers can branch on it. They
all derive from the core hierarchy:

* :class:`PracticeNotEnabled` (a ``NotConfigured``): the feature is switched off or absent
  in this game instance: a gate refusal (``dev_mode_off``, ``cheats_disabled``,
  ``tick_disabled``, ``not_integrated``, ``lan_open``, ``ruleset_run``), a missing op
  (``unknown_op``, ``not_implemented``, ``not_available``), a refused hello
  (``unauthorized``, ``protocol_mismatch``) or no game answering at all (``not_running``).
  The fix is a configuration change, never a retry, and nothing is fabricated meanwhile.
* :class:`PracticeOracleError` (an ``Unavailable``): configured, but this request failed:
  ``conflict``, ``busy``, ``no_world``, ``internal``, ``bad_request``, timeouts and lost
  sessions. Subclasses narrow the common cases.

``error_from_wire`` is the single mapping from a code to a class.
"""

from __future__ import annotations

from typing import Any

from rsg.core.errors import NotConfigured, Unavailable

COMPONENT = "practice.oracle"
DOC = "docs/PRACTICE_MOD.md"

NOT_ENABLED_CODES: frozenset[str] = frozenset(
    {
        "dev_mode_off",
        "ruleset_run",
        "cheats_disabled",
        "tick_disabled",
        "not_integrated",
        "lan_open",
        "not_available",
        "not_implemented",
        "unknown_op",
        "unauthorized",
        "protocol_mismatch",
        "not_running",
        "version_mismatch",
    }
)
"""Codes meaning "this feature is not enabled in this game instance" (fail closed as NotConfigured)."""

SESSION_FATAL_CODES: frozenset[str] = frozenset({"unauthorized", "protocol_mismatch", "busy", "slow_consumer", "ruleset_run", "shutdown"})
"""Session-level ``error`` frame codes after which the mod closes the connection.

``ruleset_run`` arrives mid-session when the ruleset sentinel appears (the oracle watchdog
stops the server); ``shutdown`` when the game stops the oracle. Both end every session.
"""

ENABLE_HINTS: dict[str, str] = {
    "dev_mode_off": "set \"dev_mode\": true in <gamedir>/config/rsg-practice.json and restart the game",
    "ruleset_run": "the ruleset sentinel rsg-ruleset-run.lock is present: a ruleset run owns this instance and every practice feature is off",
    "cheats_disabled": "use a practice world created with Allow Cheats: ON",
    "tick_disabled": "set \"tick\": {\"enabled\": true} in config/rsg-practice.json (TRAINING setups only) and restart the game",
    "not_integrated": "tick control needs a single-player (integrated) world, not a dedicated server",
    "lan_open": "close Open to LAN: tick control would freeze the other players too",
    "not_available": "this feature is absent in this environment (dedicated server, End not loaded, no client)",
    "not_implemented": "this mod build declares the op but does not implement it; rebuild mods/rsg-practice",
    "unknown_op": "this mod build has no such op; rebuild mods/rsg-practice to the PROTOCOL.md version the client speaks",
    "unauthorized": "the oracle token was refused: export RSG_PRACTICE_TOKEN equal to oracle.token in config/rsg-practice.json",
    "protocol_mismatch": "the mod speaks another oracle protocol major version; rebuild mods/rsg-practice or update rsg.practice",
    "not_running": "start the practice instance with dev_mode and oracle.enabled set in config/rsg-practice.json (it listens on 127.0.0.1 only)",
    "version_mismatch": "the practice instance is not Minecraft 1.16.1",
}


class PracticeNotEnabled(NotConfigured):
    """The practice mod (or the requested feature) is not enabled in this game instance."""

    def __init__(self, code: str, message: str = "", *, op: str | None = None, detail: Any = None) -> None:
        self.code = code
        self.op = op
        self.detail = detail
        self.server_message = message
        hint = ENABLE_HINTS.get(code, "see docs/PRACTICE_MOD.md")
        where = op or "session"
        text = f"{where}: the practice mod answered {code!r}"
        if message:
            text += f" ({message})"
        super().__init__(COMPONENT, f"{text}; {hint}", doc=DOC)


class PracticeOracleError(Unavailable):
    """A request to the practice oracle failed (configured, but not served right now)."""

    def __init__(self, code: str, message: str = "", *, op: str | None = None, detail: Any = None) -> None:
        self.code = code
        self.op = op
        self.detail = detail
        self.server_message = message
        where = op or "session"
        super().__init__(f"{where}: {code}: {message}" if message else f"{where}: {code}")


class PracticeConflict(PracticeOracleError):
    """The mod's state does not allow the request (``conflict``): not frozen, a menu pauses, aborted ..."""


class PracticeBadRequest(PracticeOracleError):
    """The mod rejected the request's arguments (``bad_request``): a client-side bug, never retried."""


class PracticeTimeout(PracticeOracleError, TimeoutError):
    """A request or a wait timed out (``timeout`` from the mod, ``client_timeout`` here).

    Also a ``TimeoutError`` (``asyncio.TimeoutError`` is the same class), so code written
    against the training ``OracleSession`` contract keeps working.
    """


class PracticeDisconnected(PracticeOracleError):
    """The session closed (peer gone, ``slow_consumer``, ``busy``) before the request finished."""


class PracticeProtocolError(PracticeOracleError):
    """The mod sent something the protocol does not allow (bad JSON, oversize line, sequence gap)."""


_ORACLE_CLASSES: dict[str, type[PracticeOracleError]] = {
    "conflict": PracticeConflict,
    "bad_request": PracticeBadRequest,
    "timeout": PracticeTimeout,
    "client_timeout": PracticeTimeout,
    "slow_consumer": PracticeDisconnected,
    "shutdown": PracticeDisconnected,
    "busy": PracticeOracleError,
    "disconnected": PracticeDisconnected,
    "protocol_error": PracticeProtocolError,
    "client_overflow": PracticeProtocolError,
}


def error_from_wire(code: str | None, message: str = "", *, op: str | None = None, detail: Any = None) -> PracticeNotEnabled | PracticeOracleError:
    """The exception for a protocol error ``code`` (PROTOCOL.md section 4)."""
    c = code or "internal"
    if c in NOT_ENABLED_CODES:
        return PracticeNotEnabled(c, message, op=op, detail=detail)
    cls = _ORACLE_CLASSES.get(c, PracticeOracleError)
    return cls(c, message, op=op, detail=detail)
