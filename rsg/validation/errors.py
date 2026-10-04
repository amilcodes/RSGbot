"""Errors raised by the validation world (M20).

All of them derive from the core hierarchy so callers can keep catching
:class:`~rsg.core.errors.NotConfigured` / :class:`~rsg.core.errors.Unavailable`:

* :class:`DriverCapabilityMissing` -- the configured driver cannot do what a scenario needs
  (for example V20 needs a single-player client; RCON only reaches dedicated servers). It is
  a ``NotConfigured`` because the fix is to enable another driver, never to fake the data.
* :class:`RconError` / :class:`RconAuthError` -- the RCON link failed (transient) or the
  password was refused.
* :class:`CommandFailed` -- the server answered a command with an error message.
* :class:`ReplyParseError` -- a reply did not have the expected 1.16.1 shape.
* :class:`ScenarioAborted` -- a procedure stopped early (operator abort, setup failure).
* :class:`GameVersionUnverified` -- the driver cannot prove the world it reaches runs
  Minecraft 1.16.1 (a ``NotConfigured``: point it at a verified 1.16.1 server jar).
* :class:`RemoteRconRefused` -- RCON was configured for a non-loopback host.
"""

from rsg.core.errors import NotConfigured, RsgError, Unavailable


class DriverCapabilityMissing(NotConfigured):
    """A scenario needs a driver capability the active driver does not have."""

    def __init__(self, scenario: str, capability: str, driver: str, hint: str) -> None:
        self.scenario = scenario
        self.capability = capability
        self.driver = driver
        super().__init__(
            f"validation.{scenario}",
            f"driver {driver!r} lacks capability {capability!r}: {hint}",
            doc="docs/modules/validation.md#drivers",
        )


class GameVersionUnverified(NotConfigured):
    """The driver cannot verify that its world runs the pinned game version (1.16.1).

    Runs are stamped with the version a verified source reported (the server jar's
    ``version.json``, the server's start-up log line, or the rsg-practice result document);
    without one nothing is measured, because a 1.16.2+ world would yield wrong facts.
    """

    def __init__(self, driver: str, detail: str) -> None:
        self.driver = driver
        super().__init__(
            f"validation.driver.{driver}",
            f"cannot verify the game version: {detail}",
            config_key="bridge.server_jar_path",
            doc="docs/modules/validation.md#game-version",
        )


class RemoteRconRefused(NotConfigured):
    """RCON may only reach a server on this machine (the password travels in clear text)."""

    def __init__(self, host: str) -> None:
        self.host = host
        super().__init__(
            "validation.rcon",
            f"bridge.rcon_host {host!r} is not a loopback address: the validation server must run locally (127.0.0.1, ::1 or localhost)",
            config_key="bridge.rcon_host",
            doc="docs/modules/validation.md#rcon",
        )


class RconError(Unavailable):
    """The RCON connection failed or timed out."""


class RconAuthError(RconError):
    """The server refused the RCON password."""


class CommandFailed(RsgError):
    """A server command answered with an error (unknown command, bad selector, no entity ...)."""

    def __init__(self, command: str, reply: str) -> None:
        self.command = command
        self.reply = reply
        super().__init__(f"command {command!r} failed: {reply!r}")


class ReplyParseError(RsgError, ValueError):
    """A command reply did not match the expected 1.16.1 feedback text."""

    def __init__(self, what: str, reply: str) -> None:
        self.what = what
        self.reply = reply
        super().__init__(f"cannot parse {what} from reply {reply!r}")


class ScenarioAborted(RsgError):
    """A validation procedure stopped before it produced its samples."""
