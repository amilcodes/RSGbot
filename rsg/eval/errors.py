"""Eval-specific errors. All derive from the core hierarchy (rsg.core.errors)."""

from rsg.core.errors import ContractViolation, RsgError, RulesetViolation, Unavailable


class BenchmarkDataError(RsgError):
    """``benchmarks.yaml`` (core data) does not have the shape the eval package expects."""


class RegimeMixError(RulesetViolation):
    """Results from the no-reset and the seed-selection regimes (or two tiers) were mixed in one table."""


class CampaignIntegrityError(ContractViolation):
    """A campaign ledger rule was broken: wrong campaign, non-consecutive index, unfrozen build, reset in no-reset ..."""


class OracleFeatureUnavailable(Unavailable):
    """An :class:`~rsg.eval.sources.OracleSource` does not provide the requested ground-truth feature."""


class WorldFileError(RsgError):
    """A world file (level.dat, region file, player data) is missing or malformed."""


class SinkTampered(RsgError):
    """The evaluator's hash-chained result sink failed verification."""
