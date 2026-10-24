"""A toy client for offline PixelBody tests. Never used at run time.

:class:`FakeClient` stands in for the window server, the screen and the game at once: it
is the :class:`~rsg.shell.input.InputBackend` the InputController injects into, and it renders
the frames the capture grabs with the perception modules' synthetic renderers (F3 text, HUD,
pause menu, F3+Esc title, inventory), so the REAL F3Source and ScreenSource read them.

It reacts like the 1.16.1 client where the tests need it:

* Escape: in game -> pause menu (F3 held: the menu-free F3+Esc pause); on a pause screen ->
  back to the game; on the inventory or chat -> closes it;
* the inventory key toggles the inventory; hotbar digits select a slot;
* relative mouse counts turn the camera only in game (``deg_per_count``), clamping the pitch;
* F3 toggles the debug overlay on release unless another key was pressed while it was held;
* the world advances one tick per rendered frame while it runs; a bright block moves across
  the view with it, so running frames differ and paused frames are identical
  (``freeze_on_pause=False`` simulates a world that keeps running behind the menu);
  ``drift_per_tick`` moves the player every running tick (drifting in water, falling).

Default key bindings are assumed (the body's KeyMap must use the defaults).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from rsg.core.body import ObservationSource
from rsg.core.clock import GameClock, PauseController
from rsg.core.config import Settings
from rsg.core.events import EventBus, MemorySink
from rsg.core.latency import LatencyMonitor
from rsg.core.ruleset import Ruleset
from rsg.core.observation import ScreenType
from rsg.core.units import Facing, Vec3, wrap_degrees
from rsg.perception.gui import synth as gs
from rsg.perception.gui.source import ScreenSource
from rsg.perception.hud.context import HudGuiContext
from rsg.perception.hud.icons import IconLibrary
from rsg.perception.hud.synth import HudScene, SyntheticHudAssets, make_library, render_hud
from rsg.perception.overlay.base import OverlayContext
from rsg.perception.overlay.f3 import F3Source
from rsg.perception.overlay.synth import F3Scene, render_f3, scene
from rsg.perception.text import BitmapFont, LangLexicon
from rsg.shell.fakes import CallableGrabber, ManualHotkeyListener, RecordingBackend, StaticFocusProbe, StaticWindowLister, game_window
from rsg.shell.pause import FreezeTuning
from rsg.shell.window import WindowInfo

from .actuator import PixelTuning
from .aim import AimGain


@dataclass
class SyntheticKit:
    """Synthetic assets, font, language table and icon library shared by fake clients."""

    assets: SyntheticHudAssets
    font: BitmapFont
    lang: dict[str, str]
    library: IconLibrary

    @classmethod
    def create(cls, seed: int = 11) -> "SyntheticKit":
        assets = SyntheticHudAssets(seed=seed)
        return cls(assets=assets, font=assets.font(), lang=assets.lang(), library=make_library(assets))

    def fast_path(self) -> Any:
        """The motor fast path (real F3, HUD and death readers pinned to GUI scale 1) over the synthetic assets."""
        from rsg.perception.calibration.store import CalibrationRecord
        from rsg.perception.fast import MotorFastPath, pinned_gui_record
        from rsg.perception.hud.source import HudSource
        from rsg.perception.overlay.death import DeathSource
        from rsg.perception.overlay.geometry import GeometryState

        lex = LangLexicon(self.lang)
        rec = pinned_gui_record(CalibrationRecord.default())
        geo = GeometryState()
        octx = OverlayContext(self.font, rec, lexicon=lex, geometry=geo)
        hctx = HudGuiContext(self.font, self.assets, lexicon=lex, library=self.library, calibration=rec, geometry=geo)
        return MotorFastPath([F3Source(octx), HudSource(hctx), DeathSource(octx)])

    def sources(self) -> list[ObservationSource]:
        """The real F3 and SCREEN sources over the synthetic assets."""
        lex = LangLexicon(self.lang)
        f3 = F3Source(OverlayContext(self.font, lexicon=lex))
        screen = ScreenSource(HudGuiContext(self.font, self.assets, lexicon=lex, library=self.library))
        return [f3, screen]


@dataclass
class FakeClient:
    kit: SyntheticKit
    size: tuple[int, int] = (1280, 720)
    scale: int = 2
    yaw: float = 0.0
    pitch: float = 0.0
    position: Vec3 = field(default_factory=lambda: Vec3(100.5, 64.0, -200.5))
    screen: str = "in_game"
    f3: bool = True
    hotbar_slot: int = 0
    deg_per_count_yaw: float = 0.15
    deg_per_count_pitch: float = 0.15
    freeze_on_pause: bool = True
    drift_per_tick: Vec3 | None = None
    world_tick: int = 0
    cursor_pt: tuple[float, float] | None = None
    keys_down: set[str] = field(default_factory=set)
    recipes: list[tuple[str, bool, bool]] | None = None  # recipe book open on the inventory: (item, craftable, multiple)
    contents: dict[int, Any] = field(default_factory=dict)  # inventory screen slots (synthetic Stack tuples), e.g. {0: ("stick", 4)} = a crafting result
    log: list[str] = field(default_factory=list)
    _f3_combo: bool = False
    _base: np.ndarray | None = None

    def __post_init__(self) -> None:
        self.backend = RecordingBackend(listener=self.on_event)

    # -- input --------------------------------------------------------------------------------------------
    @property
    def paused(self) -> bool:
        return self.screen in ("pause_menu", "pause_f3esc")

    @property
    def facing(self) -> Facing:
        return Facing(self.yaw, self.pitch)

    def on_event(self, kind: str, args: tuple[Any, ...]) -> None:
        if kind == "key_down":
            self._key_down(str(args[0]))
        elif kind == "key_up":
            self._key_up(str(args[0]))
        elif kind == "move_relative" and self.screen == "in_game":
            dx, dy = int(args[0]), int(args[1])
            self.yaw = wrap_degrees(self.yaw + dx * self.deg_per_count_yaw)
            self.pitch = max(-90.0, min(90.0, self.pitch + dy * self.deg_per_count_pitch))
        elif kind == "move_to":
            self.cursor_pt = (float(args[0]), float(args[1]))

    def _key_down(self, key: str) -> None:
        if "f3" in self.keys_down and key != "f3":
            self._f3_combo = True
        self.keys_down.add(key)
        if key == "escape":
            if self.screen == "in_game":
                self.screen = "pause_f3esc" if "f3" in self.keys_down else "pause_menu"
            elif self.screen in ("pause_menu", "pause_f3esc", "inventory", "chat", "merchant", "credits"):
                self.screen = "in_game"
            self.log.append(f"escape -> {self.screen}")
        elif key == "e":
            if self.screen == "in_game":
                self.screen = "inventory"
            elif self.screen == "inventory":
                self.screen = "in_game"
            self.log.append(f"inventory -> {self.screen}")
        elif key.isdigit() and key != "0" and self.screen == "in_game":
            self.hotbar_slot = int(key) - 1
        elif key == "t" and self.screen == "in_game":
            self.screen = "chat"

    def _key_up(self, key: str) -> None:
        self.keys_down.discard(key)
        if key == "f3":
            if not self._f3_combo:
                self.f3 = not self.f3
            self._f3_combo = False

    # -- rendering --------------------------------------------------------------------------------------------
    def _background(self) -> np.ndarray:
        if self._base is None:
            px = scene(self.size[0], self.size[1], seed=3, kind="gradient")
            render_hud(px, self.kit.assets, self.kit.library, HudScene(hotbar=[("bread", 3)] + [None] * 8), self.scale)
            self._base = px
        return self._base.copy()

    def render(self, region_pt: tuple[float, float, float, float] | None = None) -> np.ndarray:
        running = self.screen != "title" and (not self.paused or not self.freeze_on_pause)
        if running:
            self.world_tick += 1
            if self.drift_per_tick is not None:
                d = self.drift_per_tick
                self.position = Vec3(self.position.x + d.x, self.position.y + d.y, self.position.z + d.z)
        px = self._background()
        w, h = self.size
        x0 = (self.world_tick * 37) % max(1, w - 80)
        px[460:520, x0 : x0 + 60] = 255  # a moving bright block: the "world"
        if self.f3:
            f3 = F3Scene(self.position, yaw=self.yaw, pitch=self.pitch)
            render_f3(px, self.kit.font, self.scale, f3.left_lines(), f3.right_lines())
        k = self.kit
        if self.screen == "pause_menu":
            gs.render_pause_menu(px, k.assets, k.font, k.lang, self.scale)
        elif self.screen == "pause_f3esc":
            gs.render_f3esc(px, k.font, k.lang, self.scale)
        elif self.screen == "inventory":
            gs.render_container(px, k.assets, k.library, k.font, k.lang, ScreenType.INVENTORY, self.scale, dict(self.contents), recipes=self.recipes)
        elif self.screen == "chat":
            gs.render_chat_screen(px, self.scale)
        elif self.screen == "merchant":  # a screen no reader knows (a villager's trades): the dim and a plain panel
            px[:] = (px * 0.4).astype(px.dtype)
            ph, pw = px.shape[0] // 2, px.shape[1] // 2
            px[ph // 2 : ph // 2 + ph, pw // 2 : pw // 2 + pw] = 198
        elif self.screen == "credits":  # what an inventory under an item tooltip read as on EC2 (green lines on a dark frame)
            gs.render_credits(px, k.font, self.scale, ["The player woke up.", "Attack Damage", "Attack Speed", "Durability", "It dreamed"])
        elif self.screen == "title":
            px = scene(self.size[0], self.size[1], seed=5, kind="gradient")
            gs.render_title_screen(px, k.assets, k.font, k.lang, self.scale)
        return px


@dataclass
class FakeRig:
    """A PixelBody over a :class:`FakeClient` with its fakes, bus and clock."""

    body: Any
    client: FakeClient
    window: WindowInfo
    lister: StaticWindowLister
    focus: StaticFocusProbe
    hotkeys: ManualHotkeyListener
    grabber: CallableGrabber
    ruleset: Ruleset
    clock: GameClock
    bus: EventBus
    sink: MemorySink
    latency: LatencyMonitor
    settings: Settings

    def pause_controller(self, **kw: Any) -> PauseController:
        return PauseController(self.ruleset, self.clock, self.body, publish=self.bus.publish, **kw)


FAST_FREEZE = FreezeTuning(frame_interval_s=0.03, min_span_ticks=1.0, settle_s=0.0)
"""Freeze test timings for tests (real sleeps, but short)."""

FAST_TUNING = PixelTuning(turn_settle_s=0.0, key_tap_s=0.0, key_settle_s=0.0, recipe_output_wait_s=0.05, cursor_settle_s=0.0, click_hold_s=0.0, recipe_click_gap_s=0.0, screen_settle_s=0.0)
"""Actuator timings for tests (the fake client reacts instantly)."""


def gain_for(dpc_yaw: float = 0.15, dpc_pitch: float | None = None) -> AimGain:
    """A calibrated gain matching a FakeClient's degrees per count."""
    p = dpc_yaw if dpc_pitch is None else dpc_pitch
    return AimGain(counts_per_degree_yaw=1.0 / dpc_yaw, counts_per_degree_pitch=1.0 / p, source="calibrated")


_KIT: SyntheticKit | None = None


def shared_kit() -> SyntheticKit:
    """One SyntheticKit per process (building the icon library takes a moment)."""
    global _KIT
    if _KIT is None:
        _KIT = SyntheticKit.create()
    return _KIT


def build_fake_rig(
    ruleset: Ruleset | None = None,
    *,
    settings: Settings | None = None,
    client: FakeClient | None = None,
    sources: list[ObservationSource] | None = None,
    **body_kw: Any,
) -> FakeRig:
    """``build_pixel_body`` over a FakeClient (no window server, no OS input)."""
    from . import build_pixel_body

    kit = shared_kit()
    rs = ruleset or Ruleset.ruleset_run()
    st = settings or Settings()
    cl = client or FakeClient(kit)
    win = game_window(content_px=cl.size)
    lister = StaticWindowLister([win])
    focus = StaticFocusProbe()
    focus.focus(win)
    hot = ManualHotkeyListener()
    grabber = CallableGrabber(cl.render)
    clock = GameClock()
    clock.start()
    bus = EventBus(run_id="fake")
    sink = MemorySink()
    bus.add_sink(sink)
    lat = LatencyMonitor(publish=bus.publish)
    body = build_pixel_body(
        st,
        rs,
        clock,
        bus,
        sources=sources if sources is not None else kit.sources(),
        backend=cl.backend,
        lister=lister,
        focus_probe=focus,
        grabber=grabber,
        hotkey_listener=hot,
        latency=lat,
        machine_id="test-machine",
        **body_kw,
    )
    return FakeRig(body, cl, win, lister, focus, hot, grabber, rs, clock, bus, sink, lat, st)


__all__ = ["FAST_FREEZE", "FAST_TUNING", "FakeClient", "FakeRig", "SyntheticKit", "build_fake_rig", "gain_for", "shared_kit"]
