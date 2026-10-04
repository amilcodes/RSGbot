"""Provenance tags carried by every reading, world-view field and piece of evidence.

Provenance is how the privileged boundary is enforced at the data level: a WorldView
built under a RULESET run mode refuses any field whose provenance is not
human-analogous (pixels/audio) or derived from such readings (see
``rsg.core.ruleset.provenance_allowed``), and a skill outcome can only be credited as
SUCCEEDED with evidence whose provenance the run mode accepts as observational.
"""

from enum import StrEnum


class Provenance(StrEnum):
    # --- human-analogous channels (allowed in ruleset runs) ---
    PIXEL_OVERLAY = "pixel_overlay"  # parsed F3 / pie chart / subtitles / chat / action bar / boss bar text
    PIXEL_HUD = "pixel_hud"  # hearts, hunger, air, armour, hotbar, offhand, effects, overlays
    PIXEL_GUI = "pixel_gui"  # opened screens: inventory, crafting, furnace, chest, recipe book, menus
    PIXEL_DETECTOR = "pixel_detector"  # learned or classical detector over the rendered 3D view
    AUDIO = "audio"  # game audio (optional channel)
    # --- derived from the above by code (allowed in ruleset runs, never evidence) ---
    DEAD_RECKONED = "dead_reckoned"  # integrated from earlier pixel readings (position, despawn timers)
    LEDGER = "ledger"  # code-owned ledger entry that was committed from pixel evidence
    CALCULATED = "calculated"  # output of a calculator over other readings/facts
    ASSUMED = "assumed"  # prediction, never observation (e.g. a skill's proposed ledger delta)
    # --- non-human channels (never allowed in ruleset runs) ---
    STATE_LOS = "state_los"  # StateBody: line-of-sight-filtered Mineflayer state (rehearsal)
    SIM = "sim"  # SimBody toy simulator
    PRIVILEGED = "privileged"  # unfiltered server / world-file state (teacher, eval, validation)


PIXEL_PROVENANCES: frozenset[Provenance] = frozenset(
    {
        Provenance.PIXEL_OVERLAY,
        Provenance.PIXEL_HUD,
        Provenance.PIXEL_GUI,
        Provenance.PIXEL_DETECTOR,
        Provenance.AUDIO,
    }
)

DERIVED_PROVENANCES: frozenset[Provenance] = frozenset(
    {Provenance.DEAD_RECKONED, Provenance.LEDGER, Provenance.CALCULATED, Provenance.ASSUMED}
)

NON_EVIDENCE_PROVENANCES: frozenset[Provenance] = DERIVED_PROVENANCES
"""Provenances that can never serve as evidence for SUCCEEDED / PARTIAL or a ledger commit."""
