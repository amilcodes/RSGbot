"""Exception hierarchy shared by every module.

Rules (enforced by tests/core/test_placeholder_lint.py and review):

* A component whose external dependency is missing (API key, model weights, the client
  jar, a running game, a server) raises :class:`NotConfigured`. It never returns a
  fabricated observation, a canned plan or a SUCCEEDED outcome.
* A component that is configured but cannot produce a reading right now returns a
  ``Reading`` with status UNKNOWN/UNAVAILABLE (see rsg.core.observation) rather than
  raising, so the world model can carry "unknown" explicitly.
* Any attempt to use a privileged channel outside its grant raises
  :class:`PrivilegedChannelForbidden` (or one of its subclasses).
"""


class RsgError(Exception):
    """Base class for all rsg errors."""


class NotConfigured(RsgError):
    """An external dependency has not been enabled. Says exactly what to set.

    Parameters
    ----------
    component:
        Dotted component name, e.g. ``"strategist.anthropic"``.
    what_to_set:
        Human-readable instruction, e.g. ``"export ANTHROPIC_API_KEY"``.
    env_var / config_key:
        The environment variable and/or ``rsg.yaml`` key that enables it.
    doc:
        Where the enabling procedure is documented (docs/ENABLING.md anchor).
    """

    def __init__(
        self,
        component: str,
        what_to_set: str,
        *,
        env_var: str | None = None,
        config_key: str | None = None,
        doc: str = "docs/ENABLING.md",
    ) -> None:
        self.component = component
        self.what_to_set = what_to_set
        self.env_var = env_var
        self.config_key = config_key
        self.doc = doc
        parts = [f"{component} is not configured: {what_to_set}"]
        if env_var:
            parts.append(f"env var: {env_var}")
        if config_key:
            parts.append(f"config key: {config_key}")
        parts.append(f"see {doc}")
        super().__init__("; ".join(parts))


class Unavailable(RsgError):
    """Configured, but unable to serve this request right now (transient)."""


class PrivilegedChannelForbidden(RsgError):
    """A privileged channel was requested outside its grant (see rsg.core.ruleset)."""


class PrivilegedImportForbidden(ImportError, PrivilegedChannelForbidden):
    """Raised by the import guard for modules the AGENT role may not import in a ruleset run."""


class PrivilegedFileAccessForbidden(PermissionError, PrivilegedChannelForbidden):
    """Raised by the filesystem audit guard for paths the AGENT role may not read."""


class CapabilityError(RsgError):
    """A capability token was missing, forged, for the wrong channel or for another ruleset."""


class RulesetViolation(RsgError):
    """An action would break the declared ruleset (e.g. pausing in the realtime tier)."""


class InputDenied(RulesetViolation):
    """An input event is on the ruleset input denylist (chat/commands, F3+C, Save and Quit ...)."""


class WorldPausedError(RsgError):
    """A world-time primitive was invoked while the game is paused."""


class BodyLockLost(RsgError):
    """The caller's body lease was revoked (preempted by a higher-priority owner)."""


class StaleDirective(RsgError):
    """A strategist directive was produced for an earlier stage epoch and must be dropped."""


class DirectiveRejected(RsgError):
    """A strategist directive failed validation (bounds, unknown skills, forbidden fields)."""


class FactLintError(RsgError):
    """A fact file violates the fact schema (missing source, wrong version, ...)."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("fact lint failed:\n  - " + "\n  - ".join(self.problems))


class FactNotFound(RsgError):
    """A fact id is not present in the loaded fact base."""


class ContractViolation(RsgError):
    """A core contract was violated (programming error in a module)."""


class LedgerWriteForbidden(ContractViolation):
    """A ledger write was attempted without the ledger owner's writer key."""


class EvidenceRequired(ContractViolation):
    """A success / commit was reported without observational evidence."""


class AssetVersionMismatch(RsgError):
    """The configured client jar is not Minecraft 1.16.1."""
