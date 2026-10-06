"""Option sliders: where to click so a 1.16.1 ``SliderWidget`` lands on a value.

A click sets the value at once (``SliderWidget.onClick`` -> ``setValueFromMouse``):

    ratio = clamp((mouseX - (x + 4)) / (width - 8), 0, 1)
    value = adjust(min + ratio * (max - min))      # DoubleOption: rounded to the step

in GUI units (the knob is 8 wide, so the track runs from ``x + 4`` to ``x + width - 4``). The
FOV slider (``Option.FOV``) is 150 wide on the Options screen at ``(width / 2 - 155,
height / 6 - 12)``, range 30..110, step 1: one degree is 142 / 80 = 1.78 GUI units (5.3 px at GUI
scale 3). The two end values are clicked *past* the end of the track (the ratio clamps), which
is exact whatever the rounding; inner values are clicked at their exact ratio (half a step of
margin either side).

Widget ids ``<slider>.<value>`` (``options.fov.110``) name such a click; the pixel actuator
resolves them inside the slider's rectangle with :func:`slider_target_px`.
"""

from __future__ import annotations

from dataclasses import dataclass

from rsg.core.observation import ScreenRect


@dataclass(frozen=True)
class SliderSpec:
    widget: str
    lo: float
    hi: float
    step: float
    gui_width: int  # the widget's width in GUI units (its rectangle's px width / GUI scale)
    knob: int = 8

    def ratio(self, value: float) -> float:
        return (float(value) - self.lo) / (self.hi - self.lo)


SLIDERS: dict[str, SliderSpec] = {
    "options.fov": SliderSpec("options.fov", 30.0, 110.0, 1.0, 150),
}


def parse_slider_target(widget_id: str) -> tuple[SliderSpec, float] | None:
    """``options.fov.110`` -> (the FOV slider, 110.0); None for any other id or an off-range value."""
    base, _, raw = widget_id.rpartition(".")
    spec = SLIDERS.get(base)
    if spec is None:
        return None
    try:
        v = float(raw)
    except ValueError:
        return None
    if not spec.lo <= v <= spec.hi:
        return None
    return spec, v


def slider_target_px(rect: ScreenRect, spec: SliderSpec, value: float, *, end_margin_gui: float = 1.0) -> tuple[float, float]:
    """Frame-pixel point to click inside the slider ``rect`` (frame px) so the slider shows ``value``."""
    scale = rect.w / float(spec.gui_width)
    track = spec.gui_width - spec.knob
    r = spec.ratio(value)
    if r <= 0.0:
        gx = end_margin_gui  # left of the track start: clamps to the minimum
    elif r >= 1.0:
        gx = spec.gui_width - end_margin_gui  # right of the track end: clamps to the maximum
    else:
        gx = spec.knob / 2.0 + r * track
    return rect.x + gx * scale, rect.y + rect.h / 2.0


def value_at_px(rect: ScreenRect, spec: SliderSpec, px: float) -> float:
    """The value the client sets for a click at frame x ``px`` (the inverse, for checks)."""
    scale = rect.w / float(spec.gui_width)
    gx = (px - rect.x) / scale
    r = min(1.0, max(0.0, (gx - spec.knob / 2.0) / (spec.gui_width - spec.knob)))
    v = spec.lo + r * (spec.hi - spec.lo)
    return round(v / spec.step) * spec.step


__all__ = ["SLIDERS", "SliderSpec", "parse_slider_target", "slider_target_px", "value_at_px"]
