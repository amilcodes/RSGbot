"""Fixtures: a PixelBody over the toy client (rsg.bodies.pixel.testing), stopped after each test."""

from typing import Any, AsyncIterator, Callable

import pytest

from rsg.core.config import PathsConfig, Settings
from rsg.bodies.pixel.testing import FAST_FREEZE, FAST_TUNING, FakeRig, build_fake_rig, gain_for


@pytest.fixture
async def make_rig(tmp_path) -> AsyncIterator[Callable[..., Any]]:
    """``await make_rig(ruleset=None, settings=None, client=None, start=True, **build_kw)``.

    Defaults: fast timings, a calibrated gain matching the FakeClient, calibration under tmp_path.
    """
    rigs: list[FakeRig] = []

    async def _make(*, start: bool = True, settings: Settings | None = None, **kw: Any) -> FakeRig:
        kw.setdefault("freeze_tuning", FAST_FREEZE)
        kw.setdefault("tuning", FAST_TUNING)
        kw.setdefault("aim_gain", gain_for())
        st = settings or Settings(paths=PathsConfig(calibration_dir=tmp_path / "calibration"))
        r = build_fake_rig(settings=st, **kw)
        rigs.append(r)
        if start:
            await r.body.start()
        return r

    yield _make
    for r in rigs:
        await r.body.stop()
