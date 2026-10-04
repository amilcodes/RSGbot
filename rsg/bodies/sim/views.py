"""SimViews: a minimal WorldViewProvider over a SimBody, for offline tests.

NOT the WorldModel (module worldmodel owns fusion, dead reckoning and the ledgers at run
time). This is the smallest faithful stand-in so skill, gate, supervisor and strategist
tests can run on SimBody before (or without) the WorldModel:

* position, dimension and facing come from the F3 reading (UNKNOWN when F3 is unreadable);
* every channel reading is passed through unchanged (SIM provenance);
* inventory: ``"observed"`` (the default) commits a full read only when the inventory
  screen is open (unknown before that, as the ledger contract requires), so skills
  exercise the same read-the-inventory path a pixel body needs; ``"truth"`` is an explicit
  opt-in that commits the simulator inventory on every refresh with SIM evidence (oracle,
  set-piece and supervisor/arbiter tests that do not exercise reading the inventory);
* coordinate-book proposals are accepted on refresh (``auto_accept``);
* phase, stage epoch and milestones are supplied by the caller.
"""

from typing import Any, Callable, Literal

from rsg.core.body import ComposedBody
from rsg.core.clock import GameClock
from rsg.core.evidence import Evidence, EvidenceKind
from rsg.core.ledger import CoordinateBook, EntryStatus, InventoryLedger, MilestoneLedger, MilestoneSnapshot, WriterKey
from rsg.core.observation import ObsChannel, Observation, Reading, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.worldview import WorldView

from .world import SimWorld

__all__ = ["SimViews"]


class SimViews:
    def __init__(
        self,
        body: ComposedBody,
        world: SimWorld,
        clock: GameClock,
        mode: RunMode,
        *,
        writer: WriterKey,
        inventory: InventoryLedger,
        coords: CoordinateBook,
        milestones: MilestoneLedger | None = None,
        inventory_mode: Literal["observed", "truth"] = "observed",
        auto_accept: bool = True,
        phase: Callable[[], tuple[str | None, int]] | None = None,
    ) -> None:
        self.body = body
        self.world = world
        self.clock = clock
        self.mode = mode
        self.writer = writer
        self.inventory = inventory
        self.coords = coords
        self.milestones = milestones
        self.inventory_mode = inventory_mode
        self.auto_accept = auto_accept
        self.phase = phase or (lambda: (None, 0))
        self._seq = 0
        self._view = WorldView.unavailable(mode, seq=0)
        self.last_observation: Observation | None = None

    def latest(self) -> WorldView:
        return self._view

    async def next_view(self, after_seq: int, timeout_s: float | None = None) -> WorldView:
        return await self.refresh()

    async def refresh(self) -> WorldView:
        obs = await self.body.capture()
        self.last_observation = obs
        self._commit_inventory(obs)
        if self.auto_accept:
            for e in self.coords.snapshot().entries:
                if e.status is EntryStatus.PROPOSED:
                    self.coords.accept(e.entry_id, key=self.writer)
        self._seq += 1
        self._view = self._build(obs)
        return self._view

    def _commit_inventory(self, obs: Observation) -> None:
        stamp = obs.stamp
        if self.inventory_mode == "truth":
            counts = self.world.player.inventory.counts()
            ev = Evidence(kind=EvidenceKind.STATE, provenance=Provenance.SIM, stamp=stamp, source="sim.views", summary=f"{len(counts)} item kinds (sim truth)")
            self.inventory.commit_full(counts, [ev], key=self.writer, stamp=stamp)
            return
        scr = obs.screen.value_or_none()
        if scr is None or scr.screen is not ScreenType.INVENTORY:
            return
        counts: dict[tuple[str, str | None], int] = {}
        for sid, sr in scr.slots.items():
            if sid == 0 or sr.stack is None:
                continue
            k = (sr.stack.item, sr.stack.variant)
            counts[k] = counts.get(k, 0) + sr.stack.count
        if scr.cursor is not None and scr.cursor.stack is not None:
            k = (scr.cursor.stack.item, scr.cursor.stack.variant)
            counts[k] = counts.get(k, 0) + scr.cursor.stack.count
        ev = Evidence(kind=EvidenceKind.INVENTORY_READ, provenance=Provenance.SIM, stamp=stamp, source="sim.screen", summary=f"inventory screen: {sum(counts.values())} items")
        self.inventory.commit_full(counts, [ev], key=self.writer, stamp=stamp)

    def _build(self, obs: Observation) -> WorldView:
        f3r = obs.f3
        f3 = f3r.value_or_none()

        def derived(value: Any) -> Reading[Any]:
            if f3 is None or value is None:
                return Reading.unknown(provenance=Provenance.SIM, stamp=obs.stamp, source="sim.views", detail="f3 unreadable")
            return Reading.ok(value, provenance=Provenance.SIM, stamp=obs.stamp, source="sim.views")

        phase, epoch = self.phase()
        return WorldView(
            mode=self.mode,
            seq=self._seq,
            stamp=obs.stamp,
            clock=self.clock.snapshot(),
            phase=phase,
            stage_epoch=epoch,
            position=derived(f3.xyz if f3 else None),
            dimension=derived(f3.dimension if f3 else None),
            facing=derived(f3.facing if f3 else None),
            f3=f3r,
            pie=obs.get(ObsChannel.PIE_CHART),
            hud=obs.hud,
            screen=obs.screen,
            detections=obs.get(ObsChannel.DETECTIONS),
            hazards=obs.get(ObsChannel.HAZARDS),
            subtitles=obs.get(ObsChannel.SUBTITLES),
            chat=obs.get(ObsChannel.CHAT),
            bossbar=obs.get(ObsChannel.BOSSBAR),
            eye=obs.get(ObsChannel.EYE_TRACK),
            death=obs.get(ObsChannel.DEATH),
            inventory=self.inventory.snapshot(),
            coords=self.coords.snapshot(),
            milestones=self.milestones.snapshot() if self.milestones is not None else MilestoneSnapshot(),
        )
