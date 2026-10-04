"""rsg.worldmodel (M06): fusion, dead reckoning, ledgers, coordinate book, death point, digest.

The :class:`WorldModel` is the single writer of :class:`~rsg.core.worldview.WorldView`
snapshots, the :class:`~rsg.core.ledger.InventoryLedger` and the
:class:`~rsg.core.ledger.CoordinateBook`. It implements
:class:`~rsg.core.skill.WorldViewProvider`.

Wiring (runner)::

    sup_key = WriterKey("supervisor")
    milestones = MilestoneLedger(sup_key, ruleset.mode)
    wm = WorldModel(ruleset, clock, bus, facts, milestones=milestones, supervisor_key=sup_key,
                    lang=asset_source.lang())       # bind the supervisor here, before any update
    view = wm.update(await body.capture())          # every perception tick
    wm.set_phase("portal", epoch, key=sup_key)       # supervisor only
    digest = wm.digest()                             # strategist / arbiter
"""

from .chat import ChatDeduper, ChatKeyResolver
from .config import ChannelFreshness, WorldModelConfig
from .death import RECOVERABLE_UNCERTAIN, DeathRecord, DeathTracker, DespawnPolicy, PlayerState
from .digest import (
    DEATH_POINT_EXTRA,
    DIGEST_KEYS,
    PHASE_CLOCK_EXTRA,
    POSITION_UNCERTAINTY_EXTRA,
    VERTICAL_UNCERTAINTY_EXTRA,
    build_digest,
    digest_json,
)
from .events import DeathItemsDespawned, DimensionChanged, PhaseSet, PortalRecorded, PositionJump, ProposalResolved, ReadingRefused
from .freshness import FreshnessTracker, age_ticks
from .inventory import ARMOR_WORN_EXTRA, SCREEN_PLAYER_SLOTS, ArmorTracker, InventoryTracker, key_label
from .model import FIX_AGE_EXTRA, WorldModel
from .reckoning import Fix, FixHistory, PositionFusion, resolve_speed_bound, resolve_vertical_speed_bound

__all__ = [
    "ARMOR_WORN_EXTRA",
    "ArmorTracker",
    "ChannelFreshness",
    "ChatDeduper",
    "ChatKeyResolver",
    "DEATH_POINT_EXTRA",
    "DIGEST_KEYS",
    "DeathItemsDespawned",
    "DeathRecord",
    "DeathTracker",
    "DespawnPolicy",
    "DimensionChanged",
    "FIX_AGE_EXTRA",
    "Fix",
    "FixHistory",
    "FreshnessTracker",
    "InventoryTracker",
    "PHASE_CLOCK_EXTRA",
    "POSITION_UNCERTAINTY_EXTRA",
    "PhaseSet",
    "PlayerState",
    "PortalRecorded",
    "PositionFusion",
    "PositionJump",
    "ProposalResolved",
    "RECOVERABLE_UNCERTAIN",
    "ReadingRefused",
    "SCREEN_PLAYER_SLOTS",
    "VERTICAL_UNCERTAINTY_EXTRA",
    "WorldModel",
    "WorldModelConfig",
    "age_ticks",
    "build_digest",
    "digest_json",
    "key_label",
    "resolve_speed_bound",
    "resolve_vertical_speed_bound",
]
