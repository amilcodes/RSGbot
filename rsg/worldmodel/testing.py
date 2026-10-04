"""Observation builders and a WorldModel test rig (tests of this and other modules).

Never used at run time. Everything is synthetic: no Mojang data. The respawn message is
delivered with the ``lang:<key>`` source convention or through a synthetic lang table.
"""

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from rsg.core.clock import GameClock
from rsg.core.events import EventBus, MemorySink
from rsg.core.items import SlotReading
from rsg.core.knowledge import FactBase
from rsg.core.ledger import MilestoneLedger, WriterKey
from rsg.core.observation import (
    ChatKind,
    ChatLine,
    DeathCause,
    DeathInfo,
    EyeThrow,
    F3Readout,
    GameText,
    HudState,
    ObsChannel,
    Observation,
    Reading,
    ScreenState,
    ScreenType,
)
from rsg.core.provenance import Provenance
from rsg.core.ruleset import Ruleset, RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import ManualTickSource, sim_ruleset
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.core.version import TICKS_PER_SECOND

from .config import WorldModelConfig
from .inventory import SCREEN_PLAYER_SLOTS
from .model import WorldModel

Stack = tuple[str, int] | tuple[str, int, str | None] | None


def stamp_at(tick: int) -> Stamp:
    return Stamp(tick=tick, wall=tick / TICKS_PER_SECOND)


def reading(value: Any, *, tick: int, provenance: Provenance = Provenance.SIM, source: str = "test", confidence: float = 1.0) -> Reading[Any]:
    return Reading.ok(value, provenance=provenance, stamp=stamp_at(tick), source=source, confidence=confidence)


def slot(s: Stack) -> SlotReading:
    if s is None:
        return SlotReading.empty()
    item, count, *rest = s
    return SlotReading.of(item if ":" in item else f"minecraft:{item}", count, variant=rest[0] if rest else None)


def f3(pos: Vec3 | tuple[float, float, float] | None, dim: Dimension | None = Dimension.OVERWORLD, *, yaw: float | None = 0.0,
       pitch: float = 0.0, targeted_block: BlockPos | None = None, targeted_block_id: str | None = None,
       block_only: bool = False) -> F3Readout:
    p = Vec3(*pos) if isinstance(pos, tuple) else pos
    return F3Readout(
        xyz=None if (p is None or block_only) else p,
        block=None if p is None else p.block(),
        facing=None if yaw is None else Facing(yaw, pitch),
        dimension=dim,
        targeted_block=targeted_block,
        targeted_block_id=targeted_block_id,
    )


def hud(hotbar: Sequence[Stack] | None = None, *, offhand: Stack | str = "unread", health: float = 20.0, hunger: int = 20,
        in_lava: bool | None = False, armor: int | None = None) -> HudState:
    hb = () if hotbar is None else tuple(slot(s) for s in list(hotbar) + [None] * (9 - len(hotbar)))
    off = None if offhand == "unread" else slot(offhand)  # type: ignore[arg-type]
    return HudState(health=health, hunger=hunger, hotbar=hb, offhand=off, in_lava_overlay=in_lava, armor=armor)


def inventory_screen(contents: Mapping[str, Stack] | None = None, *, cursor: Stack | str = None, unknown: Sequence[str] = ()) -> ScreenState:
    """Full player inventory screen. ``contents`` maps player slots ("hotbar.0", "main.9",
    "armor.feet", "offhand", "craft.1") to stacks; everything else is empty."""
    contents = dict(contents or {})
    slots: dict[int, SlotReading] = {}
    for sid, pslot in SCREEN_PLAYER_SLOTS[ScreenType.INVENTORY].items():
        slots[sid] = SlotReading.unknown() if pslot in unknown else slot(contents.get(pslot))
    cur = None if cursor == "unread" else slot(cursor)  # type: ignore[arg-type]
    return ScreenState(screen=ScreenType.INVENTORY, slots=slots, cursor=cur)


def chest_screen(chest: Mapping[int, Stack] | None = None, player: Mapping[str, Stack] | None = None, *, large: bool = False,
                 cursor: Stack = None) -> ScreenState:
    st = ScreenType.CHEST_LARGE if large else ScreenType.CHEST_SMALL
    n = 54 if large else 27
    chest = dict(chest or {})
    player = dict(player or {})
    slots = {i: slot(chest.get(i)) for i in range(n)}
    for sid, pslot in SCREEN_PLAYER_SLOTS[st].items():
        slots[sid] = slot(player.get(pslot))
    return ScreenState(screen=st, slots=slots, cursor=slot(cursor))


def chat(*lines: str | tuple[str, str], age_s: float | None = None) -> tuple[ChatLine, ...]:
    """Chat lines; a ``(text, key)`` tuple sets the ``lang:<key>`` source convention."""
    out = []
    for ln in lines:
        if isinstance(ln, tuple):
            text, key = ln
            out.append(ChatLine(text=GameText(text=text, source=f"lang:{key}"), kind=ChatKind.SYSTEM, age_s=age_s))
        else:
            out.append(ChatLine(text=GameText(text=ln), kind=ChatKind.SYSTEM, age_s=age_s))
    return tuple(out)


def death(cause: DeathCause | None = DeathCause.FALL, dead: bool = True) -> DeathInfo:
    return DeathInfo(dead=dead, cause=cause if dead else None)


def obs(tick: int, *, provenance: Provenance = Provenance.SIM, confidence: float = 1.0, extras: Mapping[str, Reading[Any]] | None = None,
        unknown: Sequence[ObsChannel] = (), **channels: Any) -> Observation:
    """Observation at ``tick``. Keyword names: f3, hud, screen, chat, death, eye, detections,
    hazards, subtitles, bossbar, pie (values are payloads; a Reading is used as-is)."""
    names = {
        "f3": ObsChannel.F3, "hud": ObsChannel.HUD, "screen": ObsChannel.SCREEN, "chat": ObsChannel.CHAT,
        "death": ObsChannel.DEATH, "eye": ObsChannel.EYE_TRACK, "detections": ObsChannel.DETECTIONS,
        "hazards": ObsChannel.HAZARDS, "subtitles": ObsChannel.SUBTITLES, "bossbar": ObsChannel.BOSSBAR,
        "pie": ObsChannel.PIE_CHART,
    }
    st = stamp_at(tick)
    readings: dict[ObsChannel, Reading[Any]] = {}
    for k, v in channels.items():
        ch = names[k]
        if v is None:
            continue
        readings[ch] = v if isinstance(v, Reading) else Reading.ok(v, provenance=provenance, stamp=st, source=f"test.{ch.value}", confidence=confidence)
    for ch in unknown:
        readings[ch] = Reading.unknown(provenance=provenance, stamp=st, source=f"test.{ch.value}")
    return Observation(frame_id=tick, stamp=st, body_kind="sim", readings=readings, extras=dict(extras or {}))


@dataclass
class Rig:
    """A WorldModel with a manual tick clock, an event sink and a bound supervisor key."""

    wm: WorldModel
    ticks: ManualTickSource
    clock: GameClock
    bus: EventBus
    sink: MemorySink
    supervisor_key: WriterKey
    milestones: MilestoneLedger
    ruleset: Ruleset

    def at(self, tick: int) -> None:
        self.ticks.tick = tick

    def feed(self, tick: int, **kw: Any) -> Any:
        self.at(tick)
        return self.wm.update(obs(tick, **kw))

    def events(self, cls: type) -> list[Any]:
        return self.sink.of(cls)

    def die(self, tick: int, cause: DeathCause | None = DeathCause.FALL, **kw: Any) -> Any:
        """Feed the ``death_confirm_frames`` death frames (all at ``tick``) that confirm a death edge."""
        view = None
        for _ in range(self.wm.config.death_confirm_frames):
            view = self.feed(tick, death=death(cause), **kw)
        return view

    def respawn(self, tick: int, **kw: Any) -> Any:
        """Feed the ``respawn_confirm_frames`` alive frames (all at ``tick``; ``death=dead False``
        unless given) that confirm a respawn. Pass ``f3=`` / ``hud=`` for the fresh read it needs."""
        kw.setdefault("death", death(dead=False))
        view = None
        for _ in range(self.wm.config.respawn_confirm_frames):
            view = self.feed(tick, **kw)
        return view


def make_rig(*, ruleset: Ruleset | None = None, mode: RunMode | None = None, facts: FactBase | None = None,
             config: WorldModelConfig | None = None, lang: Mapping[str, str] | None = None, strict: bool = True) -> Rig:
    rs = ruleset or (sim_ruleset() if mode in (None, RunMode.OFFLINE_SIM) else Ruleset.for_mode(mode, _role_for(mode)))
    ticks = ManualTickSource()
    # wall time tracks the manual ticks so clock stamps and observation stamps agree
    clock = GameClock(tick_source=ticks, wall=lambda: ticks.tick / TICKS_PER_SECOND)
    clock.start()
    bus = EventBus(run_id="test")
    sink = MemorySink()
    bus.add_sink(sink)
    key = WriterKey("supervisor")
    ms = MilestoneLedger(key, rs.mode)
    cfg = config or WorldModelConfig(strict=strict)
    if strict and not cfg.strict:
        cfg = cfg.model_copy(update={"strict": True})
    wm = WorldModel(rs, clock, bus, facts if facts is not None else FactBase.load_core(), config=cfg, milestones=ms,
                    supervisor_key=key, lang=lang)
    return Rig(wm=wm, ticks=ticks, clock=clock, bus=bus, sink=sink, supervisor_key=key, milestones=ms, ruleset=rs)


def _role_for(mode: RunMode) -> Any:
    from rsg.core.ruleset import ProcessRole

    return {
        RunMode.RULESET_PAUSE: ProcessRole.AGENT,
        RunMode.RULESET_REALTIME: ProcessRole.AGENT,
        RunMode.REHEARSAL: ProcessRole.AGENT,
        RunMode.TEACHER: ProcessRole.TEACHER,
        RunMode.TRAINING: ProcessRole.TRAINER,
        RunMode.VALIDATION: ProcessRole.VALIDATOR,
        RunMode.EVAL_POSTRUN: ProcessRole.EVALUATOR,
    }.get(mode, ProcessRole.TEST)


__all__ = ["Rig", "chat", "chest_screen", "death", "f3", "hud", "inventory_screen", "make_rig", "obs", "reading", "slot", "stamp_at", "EyeThrow"]
