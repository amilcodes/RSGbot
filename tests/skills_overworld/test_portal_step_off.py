"""Stepping off a pillar into the next column (``portal.prepare_pool``'s scaffold pillar, the
End climb's descent into its water column; DEBT P0-2 a, 2026-10-07).

The scaffold's high wall is placed from a 2-block pillar; the skill then walks to the centre of the
next cell to drop off it. The walk's arrival tolerance was 0.4, which accepts end points whose
hitbox still overhangs the pillar column: the old gait glided past the goal and dropped anyway,
the continuous gait of 2026-10-06 brakes on it and left the player standing on the pillar's edge,
so every later dig ran at the wrong height and ended ``motor.refused_underfoot`` (19 portal set
pieces red). The full behaviour is covered by ``test_portal_scenario.py`` / ``test_portal_failures.py``;
this pins the geometry that decides it.
"""

from __future__ import annotations

import math

from rsg.core.units import BlockPos, Vec3
from rsg.motor.geometry import column_fit_tol, underfoot_cells

WIDTH = 0.6  # vanilla player hitbox width (facts player_width)
PILLAR_TOP = BlockPos(0, 65, 0)  # the pillar column x in [0, 1), z in [0, 1); feet at y 66 on top
OFF_CENTRE = (1.5, 0.5)  # centre of the cell the walk steps off to


def _end_points(r: float, n: int = 72) -> list[Vec3]:
    return [Vec3(OFF_CENTRE[0] + r * math.cos(2 * math.pi * k / n), 66.0, OFF_CENTRE[1] + r * math.sin(2 * math.pi * k / n)) for k in range(n)]


def test_every_accepted_end_point_leaves_the_pillar_column():
    tol = column_fit_tol(WIDTH)
    assert tol > 0.0
    for feet in _end_points(tol):
        assert PILLAR_TOP not in underfoot_cells(feet, WIDTH), feet


def test_the_old_tolerance_accepted_end_points_on_the_pillar():
    """The regression: with 0.4 an arrival short of the centre still stands on the pillar."""
    assert any(PILLAR_TOP in underfoot_cells(feet, WIDTH) for feet in _end_points(0.4))
