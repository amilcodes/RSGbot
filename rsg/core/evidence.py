"""Evidence: an observation that supports an outcome, a ledger commit or a milestone.

Outcomes are derived from what perception saw AFTER the action, never from assumed
state. Evidence whose provenance the run mode does not accept as observational
(``rsg.core.ruleset.evidence_allowed``) cannot support SUCCEEDED/PARTIAL, a ledger
commit or a milestone; DERIVED provenances (dead-reckoned, ledger, calculated, assumed)
are never evidence.
"""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from .provenance import NON_EVIDENCE_PROVENANCES, Provenance
from .ruleset import RunMode, evidence_allowed
from .stamp import Stamp


class EvidenceKind(StrEnum):
    READING = "reading"  # a typed reading changed as expected (e.g. F3 position)
    INVENTORY_READ = "inventory_read"  # hotbar or opened-inventory read
    SCREEN = "screen"  # a screen state (e.g. furnace output slot)
    CHAT_MESSAGE = "chat_message"  # e.g. "Respawn point set"
    SUBTITLE = "subtitle"
    DETECTION = "detection"
    HUD_CHANGE = "hud_change"
    BOSSBAR = "bossbar"
    COUNTER = "counter"  # F3 counters (E: a/b, M/C)
    AUDIO = "audio"
    STATE = "state"  # StateBody / SimBody state (rehearsal / offline only)


class Evidence(BaseModel):
    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    kind: EvidenceKind
    provenance: Provenance
    stamp: Stamp
    source: str
    summary: str  # short, human-readable: "hotbar slot 3: 14x minecraft:ender_pearl"
    before: Any = None
    after: Any = None
    frame_ref: str | None = None  # path or id of a saved frame, when recorded

    @property
    def is_derived(self) -> bool:
        return self.provenance in NON_EVIDENCE_PROVENANCES

    def accepted_in(self, mode: RunMode) -> bool:
        return (not self.is_derived) and evidence_allowed(mode, self.provenance)
