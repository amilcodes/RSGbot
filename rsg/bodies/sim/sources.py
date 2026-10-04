"""SIM-provenance observation sources, one per channel (``CHANNEL_PAYLOAD`` types).

Each source reads the world as the player perceives it (see :mod:`.perception`). A
payload that is not perceivable right now (F3 hidden, pause menu, no boss bar on screen)
is an UNKNOWN reading with a ``detail``; nothing is ever invented. Optional per-channel
dropout (``SimConfig.perception_dropout``) turns readings UNKNOWN with a seeded
probability so dependents can test their handling of perception gaps.
"""

from typing import Any, Callable

from rsg.core.observation import Frame, ObsChannel, Reading
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp

from . import perception as P
from .world import SimWorld

__all__ = ["SimSource", "make_sources", "SIM_CHANNELS"]

SIM_CHANNELS: tuple[ObsChannel, ...] = (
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

_UNKNOWN_DETAIL = {
    ObsChannel.F3: "f3 not readable (hidden, pause menu, death screen or credits)",
    ObsChannel.PIE_CHART: "pie chart not shown",
    ObsChannel.HUD: "hud not visible",
    ObsChannel.DETECTIONS: "no 3D view (pause menu, dead or credits)",
    ObsChannel.HAZARDS: "no 3D view (pause menu, dead or credits)",
    ObsChannel.SUBTITLES: "subtitles not readable",
    ObsChannel.BOSSBAR: "no boss bar on screen",
    ObsChannel.EYE_TRACK: "no thrown eye tracked",
}


class SimSource:
    """One channel of the simulator."""

    provenance = Provenance.SIM

    def __init__(self, world: SimWorld, channel: ObsChannel, fn: Callable[[Stamp], Any]) -> None:
        self.world = world
        self.channel = channel
        self.source_id = f"sim.{channel.value}"
        self._fn = fn

    async def read(self, frame: Frame | None, stamp: Stamp) -> Reading[Any]:
        drop = float(self.world.config.perception_dropout.get(self.channel.value, 0.0))
        if drop > 0 and self.world.rng.stream(f"perception.{self.channel.value}").random() < drop:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail="simulated perception dropout")
        value = self._fn(stamp)
        if value is None:
            return Reading.unknown(provenance=self.provenance, stamp=stamp, source=self.source_id, detail=_UNKNOWN_DETAIL.get(self.channel, "not perceivable"))
        return Reading.ok(value, provenance=self.provenance, stamp=stamp, source=self.source_id)


def make_sources(world: SimWorld) -> list[SimSource]:
    eye_state = P.EyeTrackState()
    fns: dict[ObsChannel, Callable[[Stamp], Any]] = {
        ObsChannel.F3: lambda s: P.f3_readout(world),
        ObsChannel.PIE_CHART: lambda s: P.pie_chart(world),
        ObsChannel.HUD: lambda s: P.hud_state(world),
        ObsChannel.SCREEN: lambda s: P.screen_state(world),
        ObsChannel.DETECTIONS: lambda s: P.detections(world),
        ObsChannel.HAZARDS: lambda s: P.hazards(world),
        ObsChannel.SUBTITLES: lambda s: P.subtitles(world),
        ObsChannel.CHAT: lambda s: P.chat_lines(world),
        ObsChannel.BOSSBAR: lambda s: P.bossbar(world),
        ObsChannel.EYE_TRACK: lambda s: P.eye_track(world, eye_state, s),
        ObsChannel.DEATH: lambda s: P.death_info(world),
    }
    return [SimSource(world, ch, fns[ch]) for ch in SIM_CHANNELS]
