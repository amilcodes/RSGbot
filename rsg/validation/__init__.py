"""rsg.validation (M20): the validation world -- build B1 and the B3 set pieces.

VALIDATION role only (commands allowed, never in a ruleset run; the AGENT import guard refuses
this package). It settles the 21 facts of ``rsg/core/data/validation_facts.yaml`` in a real
1.16.1 world and writes the outcome as fact status overlays, runs the five set pieces with
pass-rate targets, and runs the recovery drills.

Layout:

* :mod:`.driver` -- the :class:`ValidationDriver` interface (capabilities, commands, subject
  player, frames, pausing, world rotation, in-game experiments). Implementations:
  :class:`~rsg.validation.rcon_driver.RconBridgeDriver` (local dedicated server over RCON, the
  M08 Mineflayer bot as subject) here; the rsg-practice mod driver in ``practice_client``.
* :mod:`.rcon`, :mod:`.commands`, :mod:`.lab`, :mod:`.server` -- the RCON client, exact 1.16.1
  command builders and reply parsers, the logged and restorable lab operations, and world
  rotation of the user's server.
* :mod:`.scenarios` -- one module per validation fact (``v01_bucket_portal`` ...
  ``v21_loot_tables``): procedure plus pass criterion.
* :mod:`.results`, :mod:`.overlays`, :mod:`.evidence` -- runs (also converted from the mod's
  ``validation-result@1`` files), verdicts, ``data/validation_results/<V-id>.yaml`` overlays
  (``FACT_WRITE`` token) and per-run evidence.
* :mod:`.harness` -- :class:`ValidationHarness` and :func:`build_validation_harness`.
* :mod:`.trials`, :mod:`.checks`, :mod:`.set_pieces`, :mod:`.drills` -- the trial engine with
  ground-truth judging, the five set pieces (>= 99% after retries) and the seven recovery drills.
* ``python -m rsg.validation`` -- ``list``, ``plan``, ``status``, ``lint``, ``evaluate``,
  ``ingest``, ``run``.

Nothing here fabricates a measurement: missing dependencies raise ``NotConfigured`` (or a
:class:`~rsg.validation.errors.DriverCapabilityMissing`), and only consistent, sufficiently sampled
measurements become ``validated`` overlays.
"""

from .driver import CAPABILITY_HINTS, BodyAction, DriverCapability, OfflineDriver, PlayerProbe, ValidationDriver
from .errors import CommandFailed, DriverCapabilityMissing, GameVersionUnverified, RconAuthError, RconError, RemoteRconRefused, ReplyParseError, ScenarioAborted
from .harness import ScenarioReport, ValidationHarness, build_validation_harness, require_validation_ruleset
from .overlays import OverlayWriter, lint_overlays, read_overlays, status_table
from .results import FactDecision, FactVerdict, Sample, ScenarioRun, ScenarioVerdict, WorldInfo
from .spec import ValidationCatalog, parse_sample_target

__all__ = [
    "BodyAction",
    "CAPABILITY_HINTS",
    "CommandFailed",
    "DriverCapability",
    "DriverCapabilityMissing",
    "FactDecision",
    "FactVerdict",
    "GameVersionUnverified",
    "OfflineDriver",
    "OverlayWriter",
    "PlayerProbe",
    "RconAuthError",
    "RconError",
    "RemoteRconRefused",
    "ReplyParseError",
    "Sample",
    "ScenarioAborted",
    "ScenarioReport",
    "ScenarioRun",
    "ScenarioVerdict",
    "ValidationCatalog",
    "ValidationDriver",
    "ValidationHarness",
    "WorldInfo",
    "build_validation_harness",
    "lint_overlays",
    "parse_sample_target",
    "read_overlays",
    "require_validation_ruleset",
    "status_table",
]
