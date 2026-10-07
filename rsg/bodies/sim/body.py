"""``build_sim_body``: the SimBody factory registered in ``rsg.core.registry``.

The body is a :class:`~rsg.core.body.ComposedBody` (kind SIM) of eleven SIM-provenance
observation sources and the :class:`~rsg.bodies.sim.actuator.SimActuator`. It is
refused outside OFFLINE_SIM / TRAINING by ``check_body_allowed`` and needs a
``Channel.SIM_STATE`` capability token (so a ruleset process can never build one; the
import guard refuses the package there anyway).

Clock: the GameClock must count the simulator's exact ticks. Build it over a
:class:`SimTickSource` (``make_sim_clock()``) or pass a clock that has no tick source yet
and has not started; the factory then attaches one (workaround for core change request
CR-1 in docs/modules/body_sim.md). A clock over an unbound SimTickSource that was started
before the world existed recorded no start tick; the factory re-anchors it so ``igt_ticks``
stays exact and continuous instead of silently falling back to the wall-time estimate.

Ground truth: the bus only receives ``SimScenarioLoaded(scenario, seed, profile_hash)``.
``SimTruth`` events go to ``truth_sink`` (an evaluator's :class:`~rsg.core.events.EventSink`,
which ``EventBus.subscribe`` handlers never see) and onto the shared bus only when
``SimConfig.publish_truth`` is explicitly True (eval logging; agent code must never
subscribe to ``sim.truth``).
"""

import hashlib
import json
import logging
from typing import Any

from rsg.core.body import BodyCapabilities, BodyKind, ComposedBody
from rsg.core.clock import GameClock, PauseVariant
from rsg.core.config import Settings
from rsg.core.errors import ContractViolation
from rsg.core.events import EventBus, EventSink
from rsg.core.input_policy import Chord, InputPolicy
from rsg.core.observation import Observation
from rsg.core.registry import check_body_allowed
from rsg.core.ruleset import Channel, Ruleset, RunMode

from .actuator import SimActuator, SimTickSource
from .reasons import SimScenarioLoaded
from .scenarios import SCENARIOS, build_scenario, parse_scenario_ref
from .sources import SIM_CHANNELS, make_sources
from .world import SimConfig, SimWorld

__all__ = ["SIM_CHORDS", "SIM_WIDGETS", "SimComposedBody", "build_sim_body", "make_sim_clock", "profile_hash", "sim_config_from_settings"]

log = logging.getLogger(__name__)

SIM_CHORDS: frozenset[Chord] = frozenset(
    {Chord.F3, Chord.F3_B, Chord.F3_G, Chord.F3_H, Chord.F3_F, Chord.F3_SHIFT_F, Chord.F3_D, Chord.SHIFT_F3, *[Chord(f"pie+{i}") for i in range(10)]}
)

SIM_WIDGETS: frozenset[str] = frozenset(
    {
        "death.respawn",
        "death.title_screen",
        "pause_menu.back_to_game",
        "pause_menu.options",
        "pause_menu.save_and_quit",
        "inventory.recipe_book_toggle",
        "credits.close",
        "options.done",
    }
)


class SimComposedBody(ComposedBody):
    """ComposedBody over a SimWorld. Exposes ``world`` and advances idle ticks per capture."""

    def __init__(self, *, world: SimWorld, **kw: Any) -> None:
        super().__init__(**kw)
        self.world = world

    async def capture(self) -> Observation:
        n = self.world.config.idle_ticks_per_capture
        if n and not self.world.paused:
            self.world.run(n, stop_on_death=False)
        lag = self.world.config.perception_lag_ticks
        if lag is not None:
            lo, hi = int(lag[0]), int(lag[1])
            self.world.perceived_lag = self.world.rng.stream("perception_lag").randint(min(lo, hi), max(lo, hi))
        if self.world.paused:
            # a capture while paused takes real time: subtitles age (wall clock), the game does not
            self.world.advance_wall(int(self.world.rules.sound.get("paused_capture_wall_ticks", 0)))
        obs = await super().capture()
        lag = int(self.world.perceived_lag or 0) if lag is not None else 0
        if lag > 0 and obs.stamp is not None and obs.stamp.tick is not None:
            # a real capture is stamped when the frame was rendered and read a few ticks later: the
            # lagged HUD and subtitles carry the tick they show
            obs = obs.model_copy(update={"stamp": obs.stamp.model_copy(update={"tick": max(0, int(obs.stamp.tick) - lag)})})
        return obs


def make_sim_clock(world: SimWorld | None = None) -> tuple[GameClock, SimTickSource]:
    """A GameClock counting simulator ticks (bind the world later with ``source.bind``)."""
    src = SimTickSource(world)
    return GameClock(tick_source=src), src


def sim_config_from_settings(settings: Settings | None, seed: int = 0) -> SimConfig:
    if settings is None:
        return SimConfig(seed=seed)
    c = settings.client
    return SimConfig(
        seed=seed,
        render_distance=int(c.render_distance or 10),
        entity_distance_scaling=float(c.entity_distance_scaling),
        fov=float(c.fov_normal),
        window=(int(c.window_width), int(c.window_height)),
        gui_scale=int(c.gui_scale),
    )


def _resolve_world(scenario: Any, settings: Settings | None) -> SimWorld:
    if isinstance(scenario, SimWorld):
        return scenario
    if scenario is None:
        return build_scenario("fresh_spawn", 0, config=sim_config_from_settings(settings, 0))
    if isinstance(scenario, str):
        name, seed, params = parse_scenario_ref(scenario)
        return build_scenario(name, seed, config=sim_config_from_settings(settings, seed), **params)
    if isinstance(scenario, dict):
        name = scenario["name"]
        seed = int(scenario.get("seed", 0))
        params = dict(scenario.get("params", {}))
        return build_scenario(name, seed, config=sim_config_from_settings(settings, seed), **params)
    raise TypeError(f"unsupported scenario specification: {scenario!r}")


def _bind_clock(clock: GameClock, world: SimWorld) -> None:
    """Make ``clock`` count ``world`` ticks exactly (CR-1 workaround; see the module doc)."""
    src = getattr(clock, "_tick_source", None)
    if isinstance(src, SimTickSource):
        if clock.started and src.world is not world:
            # The clock started before this world was bound (no start tick recorded, so
            # igt_ticks() would be a wall-time estimate while igt_exact claims True) or it
            # counted another world: re-anchor so IGT continues from its current value.
            if not hasattr(clock, "_start_tick"):
                raise ContractViolation("GameClock internals changed: cannot re-anchor a started clock onto the SimBody world; build the body before clock.start()")
            igt = clock.igt_ticks()
            src.bind(world)
            clock._start_tick = world.tick - igt  # type: ignore[attr-defined]  # CR-1 workaround
            log.warning("GameClock was started before the SimBody bound its tick source; re-anchored at igt=%d", igt)
            return
        src.bind(world)
        return
    if src is None and not clock.started:
        clock._tick_source = SimTickSource(world)  # type: ignore[attr-defined]  # CR-1 workaround
        return
    raise ContractViolation("SimBody needs a GameClock over a SimTickSource (use rsg.bodies.sim.make_sim_clock) or an unstarted clock without a tick source")


def build_sim_body(
    settings: Settings | None,
    ruleset: Ruleset,
    clock: GameClock,
    bus: EventBus | None,
    scenario: Any = None,
    *,
    truth_sink: EventSink | None = None,
) -> SimComposedBody:
    """Build the SimBody. ``scenario``: None (fresh world, seed 0), a scenario name or
    ``"name:seed?k=v"`` reference, a ``{"name", "seed", "params"}`` dict, or a SimWorld.

    ``truth_sink`` receives ``SimTruth`` ground-truth events directly (never through the
    bus's subscribers); pass it from an evaluator or :class:`SimHarness` only."""
    check_body_allowed("sim", ruleset)
    token = ruleset.require(Channel.SIM_STATE)
    world = _resolve_world(scenario, settings)
    _bind_clock(clock, world)
    actuator = SimActuator(token, world=world, clock=clock, publish=bus.publish if bus is not None else None, truth_sink=truth_sink)
    sources = make_sources(world)
    caps = BodyCapabilities(
        kind=BodyKind.SIM,
        channels=frozenset(SIM_CHANNELS),
        has_frames=False,
        has_audio=False,
        aim_at_screen=False,
        can_pause=True,
        pause_variants=frozenset({PauseVariant.ESC_MENU, PauseVariant.F3_ESC}),
        exact_ticks=True,
        sync_stepping=ruleset.mode is RunMode.TRAINING,
        real_cursor_gui=False,
        recipe_book=True,
        chords=SIM_CHORDS,
        max_actions_per_tick=1,
    )
    body = SimComposedBody(
        world=world,
        kind=BodyKind.SIM,
        capabilities=caps,
        actuator=actuator,
        sources=sources,
        clock=clock,
        input_policy=InputPolicy.for_ruleset(ruleset),
        known_widgets=SIM_WIDGETS,
    )
    if bus is not None:
        bus.publish(SimScenarioLoaded(scenario=world.scenario_name, seed=world.seed, profile_hash=profile_hash(world)))
    return body


def profile_hash(world: SimWorld) -> str:
    """A short digest of the world's seed profile: lets a run log tell two worlds apart
    without putting stronghold, portal-room or End-arrival ground truth on the bus."""
    blob = json.dumps(_jsonable(world.profile.summary()), sort_keys=True, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _jsonable(v: Any) -> Any:
    if isinstance(v, dict):
        return {str(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    return v
