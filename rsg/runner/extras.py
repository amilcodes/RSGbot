"""Skill-produced WorldView extras: the runner-side ``ExtrasProvider`` hub.

Skills may not write ``WorldView.extras`` (only the WorldModel builds views), so the skill
modules publish typed events and ship small trackers that turn those events (and the views
themselves) into extras readings for "whoever builds the view":

==============================  ==========================================  ===========================
provider                        keys                                        module
==============================  ==========================================  ===========================
``ShelterTracker``              ``survival.enclosure``                      M12 skills_survival
``PillarTracker``               ``survival.pillar``                         M13 skills_overworld
``FrameCellTracker``            ``portal.frame_cell``                       M13 portal
``NetherSignals``               ``nether.blaze_bunker``, ``nether.bastion_type``,
                                ``nether.search_progress``, ``nether.bastion_gold``   M14 skills_nether
``EndgameSignals``              ``endgame.dig`` ... ``endgame.aim_target``  M15 skills_endgame
``DragonTracker``               ``endgame.dragon``                          M15 skills_endgame
==============================  ==========================================  ===========================

Core has no extras path into the WorldModel yet (core change request "ExtrasProvider",
docs/modules/runner.md). Until it lands, :class:`ExtrasHub` computes the readings from the
latest view the WorldModel issued and the runner merges them into the *next* observation's
``extras`` before ``WorldModel.update`` (one capture of lag; every reading keeps the stamp it
was computed with, so freshness checks see its true age). Providers return ``None`` when they
know nothing, and nothing is ever filled in for them (fail closed: an absent extra keeps the
gates that need it closed).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Protocol, runtime_checkable

from rsg.core.events import EventBus
from rsg.core.knowledge import FactBase
from rsg.core.observation import Observation, Reading
from rsg.core.worldview import WorldView

log = logging.getLogger(__name__)

__all__ = ["ExtrasHub", "ExtrasProvider", "MultiExtrasProvider", "build_skill_extras_hub"]


@runtime_checkable
class ExtrasProvider(Protocol):
    """The shape every skill tracker implements (the requested core protocol)."""

    key: str

    def reading_for(self, view: WorldView) -> Reading[Any] | None: ...


@runtime_checkable
class MultiExtrasProvider(Protocol):
    """A tracker that produces several keys at once (``NetherSignals.readings_for``)."""

    def readings_for(self, view: WorldView) -> Mapping[str, Reading[Any]]: ...


@dataclass
class _Keyed:
    """Adapts a tracker with ``reading_for`` but no ``key`` attribute (ShelterTracker ...)."""

    key: str
    fn: Callable[[WorldView], Reading[Any] | None]

    def reading_for(self, view: WorldView) -> Reading[Any] | None:
        return self.fn(view)


@dataclass
class ExtrasHub:
    """Collects extras readings from the skill trackers for the next WorldModel update."""

    providers: list[ExtrasProvider] = field(default_factory=list)
    multi: list[MultiExtrasProvider] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)

    def add(self, provider: ExtrasProvider) -> None:
        self.providers.append(provider)

    def add_keyed(self, key: str, fn: Callable[[WorldView], Reading[Any] | None]) -> None:
        self.providers.append(_Keyed(key, fn))

    def add_multi(self, provider: MultiExtrasProvider) -> None:
        self.multi.append(provider)

    @property
    def keys(self) -> list[str]:
        return sorted({p.key for p in self.providers})

    def readings(self, view: WorldView) -> dict[str, Reading[Any]]:
        """Every reading the providers can give for ``view`` (a failing provider gives nothing)."""
        out: dict[str, Reading[Any]] = {}
        for m in self.multi:
            try:
                out.update({k: r for k, r in m.readings_for(view).items() if r is not None})
            except Exception:  # noqa: BLE001 - a broken tracker must never stop perception
                name = type(m).__name__
                self.errors[name] = self.errors.get(name, 0) + 1
                log.exception("extras provider %s failed", name)
        for p in self.providers:
            try:
                r = p.reading_for(view)
            except Exception:  # noqa: BLE001
                self.errors[p.key] = self.errors.get(p.key, 0) + 1
                log.exception("extras provider %s failed", p.key)
                continue
            if r is not None:
                out[p.key] = r
        return out

    def merge_into(self, obs: Observation, view: WorldView) -> Observation:
        """``obs`` with the providers' readings added (body-produced extras win on a clash)."""
        extra = self.readings(view)
        if not extra:
            return obs
        merged = {**extra, **obs.extras}
        return obs.model_copy(update={"extras": merged})


def build_skill_extras_hub(bus: EventBus, facts: FactBase, *, registered: Iterable[str] = ()) -> ExtrasHub:
    """Attach every skill module's tracker to ``bus`` and return the hub.

    Only the trackers of registered namespaces are attached (``registered`` holds skill
    names; empty means all). Imports are local so that a runner process only imports what
    it registered.
    """
    names = set(registered)

    def wanted(ns: str) -> bool:
        return not names or any(n.startswith(ns + ".") for n in names)

    hub = ExtrasHub()
    if wanted("survival"):
        from rsg.skills.survival.signals import EXTRA_ENCLOSURE, ShelterTracker

        shelter = ShelterTracker()
        shelter.attach(bus)
        hub.add_keyed(EXTRA_ENCLOSURE, shelter.reading_for)
    if wanted("overworld"):
        from rsg.skills.overworld.signals import EXTRA_PILLAR, PillarTracker

        pillar = PillarTracker()
        pillar.attach(bus)
        hub.add_keyed(EXTRA_PILLAR, pillar.reading_for)
    if wanted("portal"):
        from rsg.skills.portal.signals import EXTRA_FRAME_CELL, FrameCellTracker

        frame = FrameCellTracker()
        frame.attach(bus)
        hub.add_keyed(EXTRA_FRAME_CELL, frame.reading_for)
    if wanted("nether"):
        from rsg.skills.nether.signals import NetherSignals

        nether = NetherSignals()
        nether.attach(bus)
        hub.add_multi(nether)
    if wanted("endgame"):
        from rsg.skills.endgame.facts import EndgameFacts
        from rsg.skills.endgame.signals import DragonTracker, EndgameSignals

        endgame = EndgameSignals()
        endgame.attach(bus)
        for p in endgame.providers():
            hub.add(p)
        try:
            hub.add(DragonTracker.from_facts(EndgameFacts(facts)))
        except Exception as exc:  # noqa: BLE001 - a missing fact leaves the dragon state unknown (fail closed)
            log.warning("endgame.dragon tracker unavailable: %r", exc)
            hub.errors["endgame.dragon"] = hub.errors.get("endgame.dragon", 0) + 1
    return hub
