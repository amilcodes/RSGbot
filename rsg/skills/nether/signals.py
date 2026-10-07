"""The extras signals the Nether module produces for the gates and the supervisor.

Skills cannot write WorldView extras (only the WorldModel builds views), so what a Nether
skill verified is published as ``nether.*`` events and :class:`NetherSignals` turns them into
extras readings for whoever builds the view (the same pattern as the survival module's
``ShelterTracker``; see the core change request in docs/modules/skills_nether.md):

    key                       payload (contract owner)                         read by
    nether.blaze_bunker       gates BlazeBunker (rsg.gates.signals)            gates.not_in_blaze_bunker
    nether.bastion_type       str, a bastion.types value (rsg.gates.signals)   gates / supervisor bastion_is_stables
    nether.search_progress    supervisor NetherSearch                          supervisor.inner_quadrants_exhausted
    nether.bastion_gold       supervisor BastionGold                           supervisor.gold_gone_short_of_target

Payloads are plain dicts that validate against those models (tested). Every reading is
CALCULATED: fused from what the skills verified, never assumed. A bastion type is published
with the confidence of the detections it rests on (the event's pooled confidence; a call made
without one counts as confident only when the skill called it so): a reading under the risk
policy's perception floor never opens a gate, and any Stables reading closes them. An undecided
bastion publishes nothing, so the gates stay closed (fail closed).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from rsg.core.events import Event, EventBus
from rsg.core.observation import Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Vec3
from rsg.core.worldview import WorldView

from .events import BarterProgress, BastionClassified, BunkerBuilt, BunkerLeft, GoldMined, SearchProgress

EXTRA_BLAZE_BUNKER = "nether.blaze_bunker"
EXTRA_BASTION_TYPE = "nether.bastion_type"
EXTRA_SEARCH_PROGRESS = "nether.search_progress"
EXTRA_BASTION_GOLD = "nether.bastion_gold"
"""Same keys as ``rsg.gates.signals`` / ``rsg.supervisor.signals`` (the skills may not import the supervisor)."""
SOURCE = "nether.signals"
CONFIDENT = 0.9
UNSURE = 0.3


@dataclass
class _Bunker:
    event: BunkerBuilt
    left: bool = False

    def cells(self) -> set[BlockPos]:
        out = {BlockPos(*self.event.fight_cell)}
        if self.event.nook is not None:
            out.add(BlockPos(*self.event.nook))
        return out


class NetherSignals:
    """Turns ``nether.*`` events into the four extras readings (see the module docstring)."""

    def __init__(self) -> None:
        self._bunkers: list[_Bunker] = []
        self._bastion: BastionClassified | None = None
        self._search: SearchProgress | None = None
        self._gold: dict[str, Any] | None = None

    def attach(self, bus: EventBus) -> None:
        bus.subscribe(self.on_event)

    def on_event(self, event: Event) -> None:
        if isinstance(event, BunkerBuilt):
            self._bunkers = [b for b in self._bunkers if b.event.fight_cell != event.fight_cell]
            self._bunkers.append(_Bunker(event))
        elif isinstance(event, BunkerLeft):
            for b in self._bunkers:
                if b.event.fight_cell == event.fight_cell:
                    b.left = True
        elif isinstance(event, BastionClassified):
            self._bastion = event
        elif isinstance(event, SearchProgress):
            self._search = event
        elif isinstance(event, GoldMined):
            self._gold = {"exhausted": bool(event.exhausted), "ingots_remaining_est": event.ingots_remaining_est}
        elif isinstance(event, BarterProgress) and event.exhausted:
            self._gold = {"exhausted": True, "ingots_remaining_est": 0}

    # -- payloads ----------------------------------------------------------------------------------------
    def bunker_payload(self, feet: Vec3 | None, dimension: Dimension | None) -> dict[str, Any] | None:
        """The ``BlazeBunker`` payload for a player at ``feet`` (None when no bunker is known)."""
        if feet is None or dimension is None:
            return None
        cell = feet.block()
        for b in reversed(self._bunkers):
            if b.event.dimension != dimension.value:
                continue
            inside = (not b.left) and cell in b.cells()
            return {
                "in_bunker": inside,
                "doorway_width_blocks": int(b.event.doorway_width_blocks),
                "doorway_height_blocks": float(b.event.doorway_height_blocks),
                "spawner_distance_blocks": float(b.event.spawner_distance_blocks),
            }
        return None

    def bastion_type(self) -> str | None:
        """The last classified type (any confidence; see :meth:`bastion_confidence`), else None."""
        e = self._bastion
        if e is None or e.bastion_type == "unknown":
            return None
        return e.bastion_type

    def bastion_confidence(self) -> float:
        """The confidence the ``nether.bastion_type`` reading carries: the pooled detection
        confidence of the call; without one, :data:`CONFIDENT` for a call the skill made
        confidently and :data:`UNSURE` otherwise."""
        e = self._bastion
        if e is None:
            return 0.0
        if e.confidence is not None:
            return max(0.0, min(1.0, float(e.confidence)))
        return CONFIDENT if e.confident else UNSURE

    def search_payload(self) -> dict[str, Any] | None:
        e = self._search
        if e is None:
            return None
        return {"exhausted": bool(e.exhausted), "quadrants_searched": int(e.quadrants_searched)}

    def gold_payload(self) -> dict[str, Any] | None:
        return dict(self._gold) if self._gold is not None else None

    # -- readings ------------------------------------------------------------------------------------------
    def readings(self, feet: Vec3 | None, dimension: Dimension | None, stamp: Stamp) -> dict[str, Reading[Any]]:
        out: dict[str, Reading[Any]] = {}

        def ok(value: Any, conf: float = CONFIDENT) -> Reading[Any]:
            return Reading.ok(value, provenance=Provenance.CALCULATED, stamp=stamp, source=SOURCE, confidence=conf)

        bunker = self.bunker_payload(feet, dimension)
        if bunker is not None:
            out[EXTRA_BLAZE_BUNKER] = ok(bunker)
        bt = self.bastion_type()
        if bt is not None:
            out[EXTRA_BASTION_TYPE] = ok(bt, self.bastion_confidence())
        sp = self.search_payload()
        if sp is not None:
            out[EXTRA_SEARCH_PROGRESS] = ok(sp)
        gp = self.gold_payload()
        if gp is not None:
            out[EXTRA_BASTION_GOLD] = ok(gp)
        return out

    def readings_for(self, view: WorldView) -> dict[str, Reading[Any]]:
        """Convenience for a view builder: the readings for the view's position and dimension."""
        return self.readings(view.position.value_or_none(), view.dimension.value_or_none(), view.stamp)


__all__ = ["EXTRA_BASTION_GOLD", "EXTRA_BASTION_TYPE", "EXTRA_BLAZE_BUNKER", "EXTRA_SEARCH_PROGRESS", "NetherSignals"]
