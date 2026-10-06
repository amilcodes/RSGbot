"""The FOV slider click on the real client: ``options.fov.<value>`` resolved inside the
``options.fov`` rectangle (rsg.perception.gui.sliders) by the pixel actuator."""

from __future__ import annotations

import pytest

from rsg.bodies.pixel.actuator import PixelActuator
from rsg.core.input_policy import InputPolicy
from rsg.core.observation import ScreenRect, ScreenState, ScreenType
from rsg.perception.gui.sliders import SLIDERS, parse_slider_target, slider_target_px, value_at_px
from rsg.perception.gui.widgets import known_widgets

FOV = SLIDERS["options.fov"]


@pytest.mark.parametrize("scale", [2, 3])
def test_every_fov_value_lands_on_itself(scale: int) -> None:
    # Options screen at 960x582 GUI (2880x1744 px at scale 3): the slider at (width/2 - 155, height/6 - 12), 150 x 20
    gw, gh = 2880 // scale, 1744 // scale
    rect = ScreenRect(x=(gw // 2 - 155) * scale, y=(gh // 6 - 12) * scale, w=150 * scale, h=20 * scale)
    for v in range(30, 111):
        px, py = slider_target_px(rect, FOV, v)
        assert value_at_px(rect, FOV, px) == v
        assert rect.x <= px <= rect.x + rect.w and rect.y <= py <= rect.y + rect.h
        # half a degree of margin either side for inner values (a degree is 142/80 GUI units)
        if 30 < v < 110:
            step = (150 - 8) / 80 * scale
            assert value_at_px(rect, FOV, px - 0.45 * step) == v and value_at_px(rect, FOV, px + 0.45 * step) == v
    # the ends are clicked past the track (clamped), inside the widget
    assert slider_target_px(rect, FOV, 30)[0] < rect.x + 4 * scale
    assert slider_target_px(rect, FOV, 110)[0] > rect.x + rect.w - 4 * scale


def test_slider_targets_parse() -> None:
    assert parse_slider_target("options.fov.110") == (FOV, 110.0)
    assert parse_slider_target("options.fov.29") is None and parse_slider_target("options.fov.x") is None
    assert parse_slider_target("options.difficulty.3") is None


def test_actuator_resolves_the_slider_click_and_the_policy_allows_it() -> None:
    rect = ScreenRect(x=975, y=252, w=450, h=60)
    st = ScreenState(screen=ScreenType.OPTIONS, widgets={"options.fov": rect, "options.done": ScreenRect(x=1140, y=1000, w=600, h=60)}, values={"options.fov": "Normal"})
    centre = PixelActuator._widget_centre(None, st, "options.fov.110")  # type: ignore[arg-type]
    assert centre is not None and value_at_px(rect, FOV, centre[0]) == 110 and centre[1] == pytest.approx(282.0)
    assert PixelActuator._widget_centre(None, st, "options.done") == (1440.0, 1030.0)  # type: ignore[arg-type]
    assert PixelActuator._widget_centre(None, ScreenState(screen=ScreenType.PAUSE_MENU), "options.fov.30") is None  # type: ignore[arg-type]
    known = known_widgets()
    assert {"options.fov.30", "options.fov.70", "options.fov.110"} <= known
    policy = InputPolicy(enforce=True)
    for w in ("options.fov.30", "options.fov.110"):
        policy.check_widget(w, "options", known)  # does not raise
