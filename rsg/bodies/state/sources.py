"""StateSources: one ``ObservationSource`` per channel over the latest line-of-sight snapshot.

All sources share a :class:`SnapshotHub`, which holds the bridge client and the stateful
converters (track ids, the eye tracker) so each snapshot is converted once per channel. Readings
carry ``Provenance.STATE_LOS`` and exactly the ``CHANNEL_PAYLOAD`` type. Unknown stays explicit:

* client never connected -> ``NotConfigured`` (ComposedBody turns it into an UNAVAILABLE reading);
* connection lost -> UNAVAILABLE, even though a last snapshot is still held (fail closed: a lost
  bridge never keeps serving old health, mobs or a pause screen);
* bot not spawned, F3 closed, pie closed, no boss bar, no eye thrown yet -> UNKNOWN;
* snapshot older than ``StateBodyTuning.snapshot_stale_s`` -> STALE (value kept, confidence
  lowered); older than ``snapshot_max_age_s`` -> UNAVAILABLE.
"""

from typing import Any, Callable

from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.observation import Frame, ObsChannel, Reading, ReadingStatus
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import Vec3
from rsg.core.version import TICKS_PER_SECOND

from . import convert
from .client import StateBridgeClient
from .constants import StateBodyTuning, fact_num
from .cursor import GuiGeometry
from .protocol import WireSnapshot
from .subtitles import HeardSound, SubtitleCatalog, synthesize

STALE_CONFIDENCE = 0.5

STATE_CHANNELS: tuple[ObsChannel, ...] = (
    ObsChannel.F3,
    ObsChannel.PIE_CHART,
    ObsChannel.HUD,
    ObsChannel.SCREEN,
    ObsChannel.DETECTIONS,
    ObsChannel.HAZARDS,
    ObsChannel.SUBTITLES,
    ObsChannel.CHAT,
    ObsChannel.BOSSBAR,
    ObsChannel.EYE_TRACK,
    ObsChannel.DEATH,
)
"""Channels the state body serves (AUDIO is never produced: Observation.get reports it UNAVAILABLE)."""


class SnapshotHub:
    """Shared conversion state for all state sources of one body."""

    def __init__(
        self,
        client: StateBridgeClient,
        *,
        facts: FactBase,
        tuning: StateBodyTuning,
        geometry: GuiGeometry | None,
        subtitles: Callable[[], SubtitleCatalog] | None = None,
    ) -> None:
        self.client = client
        self.facts = facts
        self.tuning = tuning
        self.geometry = geometry
        self._subtitle_loader = subtitles
        self._subtitles: SubtitleCatalog | None = None
        self.tracks = convert.TrackIds(tuning.track_gap_ticks)
        self.eyes = convert.EyeTracker(tuning)
        self._cache: dict[tuple[int, ObsChannel], Any] = {}
        self._cache_seq: int | None = None

    def subtitle_catalog(self) -> SubtitleCatalog:
        if self._subtitles is None:
            if self._subtitle_loader is None:
                raise NotConfigured(
                    "bridge.subtitles",
                    "subtitle text comes from the client jar's sounds.json and en_us.json: set paths.client_jar_path",
                    config_key="paths.client_jar_path",
                    env_var="RSG__PATHS__CLIENT_JAR_PATH",
                )
            self._subtitles = self._subtitle_loader()
        return self._subtitles

    def current(self) -> WireSnapshot:
        """The latest snapshot of a live connection.

        Raises ``NotConfigured`` before the first connection, :class:`BridgeLost` when the
        connection is gone (whatever snapshot is still held) or the newest snapshot is older than
        ``snapshot_max_age_s``, and ``_NoSnapshotYet`` while connected without a snapshot.
        """
        snap = self.client.latest
        if not self.client.connected:
            if snap is None and self.client.hello_result is None:
                raise NotConfigured(
                    "bridge.mineflayer",
                    "the state body is not connected to a Mineflayer bridge (body.start() connects it)",
                    config_key="bridge.bridge_port",
                    doc="docs/ENABLING.md#mineflayer-bridge",
                )
            raise BridgeLost(f"bridge connection lost ({self.client.closed_reason or 'not connected'})")
        if snap is None:
            raise _NoSnapshotYet()
        age = self.client.snapshot_age_s()
        if age is not None and age > self.tuning.snapshot_max_age_s:
            raise BridgeLost(f"no snapshot for {age:.1f} s (limit {self.tuning.snapshot_max_age_s:.1f} s)")
        return snap

    def convert(self, channel: ObsChannel, snap: WireSnapshot, stamp: Stamp) -> Any:
        if self._cache_seq != snap.seq:
            self._cache.clear()
            self._cache_seq = snap.seq
        key = (snap.seq, channel)
        if key not in self._cache:
            self._cache[key] = self._convert(channel, snap, stamp)
        return self._cache[key]

    def _convert(self, channel: ObsChannel, snap: WireSnapshot, stamp: Stamp) -> Any:
        if channel is ObsChannel.F3:
            return convert.to_f3(snap)
        if channel is ObsChannel.PIE_CHART:
            return convert.to_pie(snap)
        if channel is ObsChannel.HUD:
            return convert.to_hud(snap, self.facts)
        if channel is ObsChannel.SCREEN:
            return convert.to_screen(snap, self.geometry)
        if channel is ObsChannel.DETECTIONS:
            return convert.to_detections(snap, self.tracks) if snap.player is not None else None
        if channel is ObsChannel.HAZARDS:
            return convert.to_hazards(snap, self.facts, self.tuning) if snap.player is not None else None
        if channel is ObsChannel.SUBTITLES:
            if snap.player is None:
                return None
            catalog = self.subtitle_catalog()
            heard = [
                HeardSound(event=s.name, position=Vec3(*s.pos), age_s=s.age_ticks / TICKS_PER_SECOND)
                for s in snap.sounds
            ]
            return synthesize(
                heard,
                catalog,
                convert.player_eye(snap),
                convert.player_facing(snap),
                display_s=fact_num(self.facts, "hud.subtitle_display_s"),
                front_cos=fact_num(self.facts, "subtitles.front_cone_cos"),
            )
        if channel is ObsChannel.CHAT:
            return convert.to_chat(snap, self.facts)
        if channel is ObsChannel.BOSSBAR:
            return convert.to_bossbar(snap)
        if channel is ObsChannel.EYE_TRACK:
            return self.eyes.update(snap, stamp)
        if channel is ObsChannel.DEATH:
            return convert.to_death(snap)
        raise ValueError(f"the state body does not serve {channel.value}")


class _NoSnapshotYet(Exception):
    pass


class BridgeLost(Exception):
    """The bridge connection is gone or silent: readings are UNAVAILABLE, never the last values."""


class StateSource:
    """ObservationSource for one channel of the state body (provenance STATE_LOS)."""

    provenance = Provenance.STATE_LOS

    def __init__(self, hub: SnapshotHub, channel: ObsChannel) -> None:
        if channel not in STATE_CHANNELS:
            raise ValueError(f"the state body does not serve {channel.value}")
        self.hub = hub
        self.channel = channel
        self.source_id = f"state.{channel.value}"

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        try:
            snap = self.hub.current()
        except _NoSnapshotYet:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="no snapshot yet")
        except BridgeLost as exc:
            return Reading.unavailable(provenance=self.provenance, stamp=stamp, source=self.source_id, detail=str(exc))
        if not snap.spawned:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="bot not spawned")
        value = self.hub.convert(self.channel, snap, stamp)
        if value is None:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="not visible now")
        age = self.hub.client.snapshot_age_s()
        if age is not None and age > self.hub.tuning.snapshot_stale_s:
            return Reading(
                value=value,
                status=ReadingStatus.STALE,
                confidence=STALE_CONFIDENCE,
                provenance=self.provenance,
                stamp=stamp,
                source=self.source_id,
                detail=f"snapshot {age:.2f} s old",
            )
        return Reading.ok(value, provenance=self.provenance, stamp=stamp, source=self.source_id)


def build_state_sources(hub: SnapshotHub, channels: tuple[ObsChannel, ...] = STATE_CHANNELS) -> list[StateSource]:
    return [StateSource(hub, ch) for ch in channels]
