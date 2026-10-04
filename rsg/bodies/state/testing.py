"""Test helpers for the state body (never used at run time).

    rehearsal_tokens / teacher_tokens   install a ruleset and mint the bridge tokens
    connected_state_body                build + start a StateBody over an in-process FakeBridge
    wire_snapshot                       a complete, valid protocol-v1 snapshot dict to modify
    session_config_for_tests                 the hello config the body would send
"""

import copy
from dataclasses import dataclass
from typing import Any

from rsg.core.body import ComposedBody
from rsg.core.clock import GameClock
from rsg.core.config import Settings
from rsg.core.events import EventBus, MemorySink
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import CapabilityToken, Channel, ProcessRole, Ruleset, RunMode, TimingTier, install_ruleset

from . import BridgeTickSource, StateParts, build_state_body, parts_of
from .fake_bridge import FakeBridge
from .protocol import PROTOCOL_VERSION, session_config
from .subtitles import SubtitleCatalog
from .transport import MemoryTransport

_FACTS: FactBase | None = None


def core_facts() -> FactBase:
    global _FACTS
    if _FACTS is None:
        _FACTS = FactBase.load_core()
    return _FACTS


def rehearsal_tokens(tier: TimingTier = TimingTier.PAUSE) -> tuple[Ruleset, tuple[CapabilityToken, ...]]:
    rs = install_ruleset(Ruleset.for_mode(RunMode.REHEARSAL, ProcessRole.AGENT, tier=tier))
    return rs, (rs.require(Channel.MINEFLAYER_STATE_LOS), rs.require(Channel.INPUT_PROTOCOL))


def teacher_tokens() -> tuple[Ruleset, tuple[CapabilityToken, ...]]:
    rs = install_ruleset(Ruleset.for_mode(RunMode.TEACHER, ProcessRole.TEACHER))
    chans = (Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL, Channel.MINEFLAYER_STATE_FULL, Channel.TEACHER_LABELS)
    return rs, tuple(rs.require(c) for c in chans)


def session_config_for_tests(settings: Settings | None = None) -> dict[str, Any]:
    c = (settings or Settings()).client
    return session_config(
        fov_deg=c.fov_normal, width=c.window_width, height=c.window_height, f3_open=c.f3_open,
        entity_scaling=c.entity_distance_scaling, facts=core_facts(),
    )


def synthetic_subtitle_catalog() -> SubtitleCatalog:
    """A synthetic catalog (never Mojang text)."""
    return SubtitleCatalog.from_mappings(
        {
            "entity.creeper.primed": {"subtitle": "subtitles.entity.creeper.primed"},
            "entity.zombie.ambient": {"subtitle": "subtitles.entity.zombie.ambient"},
            "entity.ender_eye.death": {"subtitle": "subtitles.entity.ender_eye.death"},
            "ambient.cave": {},
        },
        {
            "subtitles.entity.creeper.primed": "Synthetic hiss",
            "subtitles.entity.zombie.ambient": "Synthetic groan",
            "subtitles.entity.ender_eye.death": "Synthetic shatter",
        },
    )


@dataclass
class StateBodyHarness:
    body: ComposedBody
    fake: FakeBridge
    parts: StateParts
    clock: GameClock
    bus: EventBus
    sink: MemorySink
    ruleset: Ruleset
    ticks: BridgeTickSource


StateBodyHarness.__test__ = False  # type: ignore[attr-defined]


async def connected_state_body(
    *,
    fake: FakeBridge | None = None,
    teacher: bool = False,
    freeze: bool = False,
    tier: TimingTier = TimingTier.PAUSE,
    settings: Settings | None = None,
) -> StateBodyHarness:
    """Build and start a StateBody over a FakeBridge; the clock is exact (bridge world age)."""
    settings = settings or Settings()
    ruleset, tokens = teacher_tokens() if teacher else rehearsal_tokens(tier)
    fake = fake or FakeBridge(allow_full=teacher)
    ticks = BridgeTickSource()
    clock = GameClock(tick_source=ticks)
    bus = EventBus(run_id="test")
    sink = MemorySink()
    bus.add_sink(sink)
    body = build_state_body(
        settings, ruleset, clock, bus, *tokens, transport=MemoryTransport(fake), teacher=teacher,
        facts=core_facts(), tick_source=ticks, freeze=freeze, subtitles=synthetic_subtitle_catalog,
    )
    await body.start()
    clock.start()
    return StateBodyHarness(body, fake, parts_of(body), clock, bus, sink, ruleset, ticks)


_BASE_SNAPSHOT: dict[str, Any] = {
    "v": PROTOCOL_VERSION,
    "seq": 1,
    "tick": 100,
    "frozen": False,
    "mode": "los",
    "spawned": True,
    "camera": {"fov_deg": 70.0, "width": 1280, "height": 720},
    "dimension": "minecraft:overworld",
    "player": {
        "pos": [10.5, 64.0, -20.25],
        "vel": [0.0, 0.0, 0.0],
        "yaw": 0.0,
        "pitch": 0.0,
        "on_ground": True,
        "eye_height": 1.62,
        "sneaking": False,
        "sprinting": False,
        "health": 17.5,
        "absorption": 0.0,
        "food": 18,
        "air_ticks": 300,
        "armor": 2,
        "xp_level": 3,
        "selected_slot": 1,
        "on_fire": False,
        "eye_in_lava": False,
        "eye_in_water": False,
        "vehicle": None,
        "effects": [{"id": "minecraft:fire_resistance", "amplifier": None, "duration_ticks": None}],
        "attack_ticks_since": 5,
        "attack_speed": 4.0,
        "dead": False,
    },
    "hotbar": [{"item": "minecraft:cobblestone", "count": 32}] + [None] * 8,
    "offhand": {"item": "minecraft:shield", "count": 1},
    "screen": {"type": "in_game", "title": None, "slots": None, "cursor": None, "recipe_book_open": None},
    "f3": {
        "open": True,
        "entities_rendered": 4,
        "entities_loaded": 40,
        "render_distance": 8,
        "mob_counts": None,
        "spawn_chunks": None,
        "light_client": 15,
        "light_sky": 15,
        "light_block": 0,
        "biome": "minecraft:plains",
        "local_difficulty": None,
        "day": 0,
        "targeted_block": {"pos": [10, 63, -22], "name": "minecraft:stone"},
        "targeted_fluid": None,
    },
    "entities": [],
    "blocks": [],
    "void_rays": [],
    "sounds": [],
    "chat": [],
    "bossbars": [],
    "death": {"dead": False, "message": None, "translate": None, "args": []},
    "pie": None,
    "hitboxes": False,
    "privileged": None,
}


def wire_snapshot(**overrides: Any) -> dict[str, Any]:
    """A complete valid snapshot dict; top-level keys in ``overrides`` replace the defaults,
    and ``player__<field>`` / ``f3__<field>`` keys patch nested fields."""
    snap = copy.deepcopy(_BASE_SNAPSHOT)
    for key, value in overrides.items():
        if "__" in key:
            outer, inner = key.split("__", 1)
            snap[outer][inner] = value
        else:
            snap[key] = value
    return snap
