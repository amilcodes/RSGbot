"""HybridBody: Mineflayer actuator, per-channel state or pixel sources, and the ladder."""

import numpy as np
import pytest

from rsg.core.clock import GameClock
from rsg.core.config import BridgeConfig, Settings
from rsg.core.errors import ContractViolation, NotConfigured
from rsg.core.events import EventBus
from rsg.core.observation import F3Readout, Frame, ObsChannel
from rsg.core.provenance import Provenance
from rsg.core.testing import ScriptedSource
from rsg.core.units import Vec3
from rsg.bodies.hybrid import (
    LADDER_ORDER,
    MIRROR_GUI_CHANNELS,
    PIXEL_SWAPPABLE,
    SPECTATE_LADDER_ORDER,
    SPECTATOR_VISIBLE,
    RungResult,
    build_hybrid_body,
    drop_interval,
    evaluate_ladder,
    ladder_plan,
    rung_holds,
    wilson_interval,
)
from rsg.core.observation import HudState
from rsg.bodies.state import BridgeTickSource, parts_of
from rsg.bodies.state.fake_bridge import FakeBridge
from rsg.bodies.state.sources import STATE_CHANNELS
from rsg.bodies.state.testing import core_facts, rehearsal_tokens, synthetic_subtitle_catalog
from rsg.bodies.state.transport import MemoryTransport

MIRROR = Settings(bridge=BridgeConfig(mirror_client=True))


class Frames:
    def __init__(self) -> None:
        self.n = 0

    async def grab(self) -> Frame:
        self.n += 1
        return Frame(frame_id=self.n, pixels=np.zeros((8, 8, 3), np.uint8), wall=0.0)


def pixel_f3() -> ScriptedSource:
    return ScriptedSource(ObsChannel.F3, Provenance.PIXEL_OVERLAY, value=F3Readout(xyz=Vec3(1.0, 2.0, 3.0)), source_id="pixel.f3")


def _build(pixel_channels, settings=MIRROR, **kw):
    rs, tokens = rehearsal_tokens()
    clock = GameClock(tick_source=BridgeTickSource())
    return build_hybrid_body(settings, rs, clock, EventBus(), pixel_channels, *tokens, transport=MemoryTransport(FakeBridge()),
                             facts=core_facts(), subtitles=synthetic_subtitle_catalog, **kw)


async def test_rung_zero_is_the_state_body_under_the_hybrid_kind():
    body = _build([], settings=Settings())
    assert body.kind.value == "hybrid" and not body.capabilities.has_frames
    await body.start()
    obs = await body.capture()
    assert all(obs.readings[ch].provenance is Provenance.STATE_LOS for ch in STATE_CHANNELS)


async def test_swapping_f3_to_pixels_mixes_provenance_per_channel():
    body = _build([ObsChannel.F3], pixel_sources=[pixel_f3()], frame_source=Frames())
    assert body.capabilities.has_frames
    await body.start()
    obs = await body.capture()
    assert obs.f3.provenance is Provenance.PIXEL_OVERLAY and obs.f3.value.xyz == Vec3(1.0, 2.0, 3.0)
    assert obs.frame_id == 1
    assert obs.hud.provenance is Provenance.STATE_LOS
    r = await body.look(45.0, 0.0)  # actions still go through the bridge
    assert r.ok and parts_of(body).client.latest is not None


def test_pixel_channels_need_the_mirror_client():
    with pytest.raises(NotConfigured):
        _build([ObsChannel.F3], settings=Settings(), pixel_sources=[pixel_f3()], frame_source=Frames())


def test_pixel_sources_must_have_pixel_provenance():
    bad = ScriptedSource(ObsChannel.F3, Provenance.STATE_LOS, value=F3Readout())
    with pytest.raises(ContractViolation):
        _build([ObsChannel.F3], pixel_sources=[bad], frame_source=Frames())


def test_missing_injected_source_is_not_configured():
    with pytest.raises(NotConfigured):
        _build([ObsChannel.F3, ObsChannel.BOSSBAR], pixel_sources=[pixel_f3()], frame_source=Frames())


def pixel_hud() -> ScriptedSource:
    return ScriptedSource(ObsChannel.HUD, Provenance.PIXEL_HUD, value=HudState(health=20.0), source_id="pixel.hud")


@pytest.mark.parametrize("channel", sorted(MIRROR_GUI_CHANNELS, key=lambda c: c.value))
def test_a_spectate_mirror_cannot_swap_hud_screen_or_death(channel):
    src = ScriptedSource(channel, Provenance.PIXEL_GUI, value=None, source_id="pixel.x")
    with pytest.raises(NotConfigured) as err:
        _build([channel], pixel_sources=[src], frame_source=Frames())
    assert err.value.component == "hybrid.mirror_protocol"
    assert channel not in SPECTATOR_VISIBLE and channel not in SPECTATE_LADDER_ORDER


async def test_the_protocol_mirror_needs_its_frames_injected():
    with pytest.raises(NotConfigured) as err:
        _build([ObsChannel.HUD], pixel_sources=[pixel_hud()], mirror="protocol")
    assert err.value.component == "hybrid.mirror_protocol"
    body = _build([ObsChannel.HUD], pixel_sources=[pixel_hud()], frame_source=Frames(), mirror="protocol")
    await body.start()
    assert (await body.capture()).hud.provenance is Provenance.PIXEL_HUD
    with pytest.raises(ValueError):
        _build([ObsChannel.HUD], pixel_sources=[pixel_hud()], frame_source=Frames(), mirror="protocol", mirror_player="cam")


def test_lazy_pixel_families_fail_closed():
    # The overlay family exists (M03) but needs the user's client jar.
    with pytest.raises(NotConfigured):
        _build([ObsChannel.F3], frame_source=Frames())
    # HUD/GUI perception is resolved by name; unbuilt or unconfigured -> NotConfigured, never a fake source.
    with pytest.raises(NotConfigured):
        _build([ObsChannel.HUD], frame_source=Frames())


def test_mirror_frames_are_required_for_pixel_channels():
    with pytest.raises(NotConfigured):
        _build([ObsChannel.F3], pixel_sources=[pixel_f3()])


def test_unknown_channels_are_rejected():
    with pytest.raises(ValueError):
        _build(["not_a_channel"])
    assert ObsChannel.AUDIO in PIXEL_SWAPPABLE


async def test_mirror_attach_runs_after_connect_when_commands_are_allowed():
    rs, tokens = rehearsal_tokens()
    fake = FakeBridge(allow_commands=True)
    body = build_hybrid_body(MIRROR, rs, GameClock(), EventBus(), [ObsChannel.F3], *tokens, transport=MemoryTransport(fake),
                             pixel_sources=[pixel_f3()], frame_source=Frames(), facts=core_facts(), mirror_player="mirror_cam")
    await body.start()
    assert ("spectate", "mirror_cam") in fake.log


def test_ladder_plan_and_statistical_verdicts():
    plan = ladder_plan()
    assert plan[0] == frozenset() and plan[-1] == frozenset(LADDER_ORDER) and len(plan) == len(LADDER_ORDER) + 1
    with pytest.raises(ValueError):
        ladder_plan([ObsChannel.F3, ObsChannel.F3])
    base = RungResult(pixel_channels=frozenset(), attempts=2000, completions=1840)  # 92 %
    ok = RungResult(pixel_channels=plan[1], attempts=2000, completions=1830)  # 91.5 %: shown within 3 points
    bad = RungResult(pixel_channels=plan[2], attempts=2000, completions=1500)  # 75 %: shown beyond
    assert rung_holds(base, ok) is True and rung_holds(base, bad) is False
    assert rung_holds(base, RungResult(pixel_channels=plan[1], attempts=0, completions=0)) is None
    v = evaluate_ladder([base, ok, bad])
    assert v.highest_passing == plan[1] and v.blocked_by is LADDER_ORDER[1] and not v.needs_data
    v2 = evaluate_ladder([base, ok])
    assert v2.next_rung == plan[2] and v2.needs_data
    assert evaluate_ladder([]).needs_data
    with pytest.raises(ValueError):
        RungResult(pixel_channels=frozenset(), attempts=1, completions=2)


def test_small_samples_and_straddling_intervals_are_inconclusive():
    plan = ladder_plan()
    tiny_base = RungResult(pixel_channels=frozenset(), attempts=2, completions=2)
    tiny = RungResult(pixel_channels=plan[1], attempts=2, completions=0)
    assert rung_holds(tiny_base, tiny) is None, "two attempts decide nothing"
    assert evaluate_ladder([tiny_base, tiny]).needs_data and evaluate_ladder([tiny_base, tiny]).next_rung == plan[0]
    base = RungResult(pixel_channels=frozenset(), attempts=100, completions=92)
    close = RungResult(pixel_channels=plan[1], attempts=100, completions=90)
    lo, hi = drop_interval(base, close)
    assert lo * 100 < 3.0 < hi * 100, "a 2-point drop at n=100 straddles a 3-point tolerance"
    assert rung_holds(base, close) is None
    v = evaluate_ladder([base, close])
    assert v.needs_data and v.next_rung == plan[1] and v.blocked_by is None
    assert rung_holds(base, close, min_attempts=10, confidence=0.5, tolerance_points=10.0) is True
    w = wilson_interval(92, 100)
    assert w is not None and w[0] < 0.92 < w[1] and wilson_interval(0, 0) is None
    assert SPECTATE_LADDER_ORDER == tuple(c for c in LADDER_ORDER if c not in MIRROR_GUI_CHANNELS)
