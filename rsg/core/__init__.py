"""rsg.core: the frozen contracts every module builds on. One owner; see docs/MODULES.md.

Import submodules directly (``from rsg.core.body import ComposedBody``). The names
re-exported here are the most used ones.
"""

from .errors import (
    BodyLockLost,
    CapabilityError,
    ContractViolation,
    EvidenceRequired,
    InputDenied,
    NotConfigured,
    PrivilegedChannelForbidden,
    RsgError,
    RulesetViolation,
    Unavailable,
    WorldPausedError,
)
from .provenance import Provenance
from .ruleset import (
    CalculatorMode,
    Channel,
    Difficulty,
    ProcessRole,
    ResetRegime,
    Ruleset,
    RunMode,
    TimingTier,
    active_ruleset,
    install_ruleset,
)
from .stamp import Stamp
from .units import BlockPos, Cardinal, ChunkPos, Dimension, Facing, Vec3
from .version import CORE_CONTRACT_VERSION, GAME_VERSION, TICKS_PER_SECOND

__all__ = [
    "BlockPos",
    "BodyLockLost",
    "CORE_CONTRACT_VERSION",
    "CalculatorMode",
    "CapabilityError",
    "Cardinal",
    "Channel",
    "ChunkPos",
    "ContractViolation",
    "Difficulty",
    "Dimension",
    "EvidenceRequired",
    "Facing",
    "GAME_VERSION",
    "InputDenied",
    "NotConfigured",
    "PrivilegedChannelForbidden",
    "ProcessRole",
    "Provenance",
    "ResetRegime",
    "RsgError",
    "Ruleset",
    "RulesetViolation",
    "RunMode",
    "Stamp",
    "TICKS_PER_SECOND",
    "TimingTier",
    "Unavailable",
    "Vec3",
    "WorldPausedError",
    "active_ruleset",
    "install_ruleset",
]
