"""Python LOS mirror vs the shared fixture, and exact agreement with the Node implementation."""

import json
import math
import shutil
import subprocess
from pathlib import Path

import pytest

from rsg.bodies.state.los import (
    MARK,
    PASS,
    STOP,
    Cell,
    camera_basis,
    entity_visibility,
    frustum_tangents,
    point_in_frustum,
    raycast,
    segment_clear,
    visible_surface,
)

BRIDGE = Path(__file__).resolve().parents[2] / "bridge" / "mineflayer"
FIXTURE = json.loads((BRIDGE / "test" / "fixtures" / "los_cases.json").read_text())
TAN = frustum_tangents(FIXTURE["camera"]["fov_deg"], FIXTURE["camera"]["aspect"])
MIN_Y = FIXTURE["world"]["min_y"]


def fixture_classifier():
    w = FIXTURE["world"]
    cells = {}
    for b in w["boxes"]:
        for x in range(b["from"][0], b["to"][0] + 1):
            for y in range(b["from"][1], b["to"][1] + 1):
                for z in range(b["from"][2], b["to"][2] + 1):
                    cells[(x, y, z)] = b["name"]
    half = w["loaded_half_extent"]

    def classify(x, y, z):
        if abs(x) > half or abs(z) > half:
            return None
        name = cells.get((x, y, z), "air")
        if name in w["pass"]:
            return Cell(PASS, name)
        if name in w["mark"]:
            return Cell(MARK, name)
        return Cell(STOP, name)

    return classify


CLASSIFY = fixture_classifier()


@pytest.mark.parametrize("case", FIXTURE["raycasts"], ids=lambda c: c["name"])
def test_raycasts(case):
    r = raycast(tuple(case["origin"]), tuple(case["dir"]), case["max"], CLASSIFY, MIN_Y)
    exp = case["expect"]
    assert r.exit == exp["exit"]
    if exp["hit"] is None:
        assert r.hit is None
    else:
        assert [r.hit.x, r.hit.y, r.hit.z] == exp["hit"] and r.hit.name == exp["name"] and r.hit.face == exp["face"]
        assert r.hit.dist == pytest.approx(exp["dist"], abs=1e-9)
    assert [[m.x, m.y, m.z] for m in r.marks] == exp["marks"]
    if exp["exit"] == "below":
        assert r.dist == pytest.approx(exp["dist"])


@pytest.mark.parametrize("case", FIXTURE["frustum"], ids=lambda c: c["name"])
def test_frustum(case):
    assert point_in_frustum(tuple(case["eye"]), camera_basis(case["yaw"], case["pitch"]), tuple(case["point"]), TAN) is case["expect"]


@pytest.mark.parametrize("case", FIXTURE["entities"], ids=lambda c: c["name"])
def test_entities(case):
    render = case.get("render", FIXTURE["render"])
    e = case["entity"]
    v = entity_visibility(tuple(case["eye"]), camera_basis(case["yaw"], case["pitch"]), TAN, tuple(e["pos"]), e["width"], e["height"],
                          render["base"], render["scaling"], CLASSIFY)
    exp = case["expect"]
    assert v.in_frustum is exp["in_frustum"] and v.in_range is exp["in_range"]
    if "fraction_between" in exp:
        lo, hi = exp["fraction_between"]
        assert lo < v.visible_fraction < hi
    else:
        assert v.visible_fraction == exp["fraction"]


def test_segment_clear_fails_closed_on_unloaded():
    assert segment_clear((0.5, 65.62, 0.5), (0.5, 65.62, -4.0), CLASSIFY)
    assert not segment_clear((0.5, 65.62, 0.5), (0.5, 65.62, -9.0), CLASSIFY)
    assert not segment_clear((0.5, 70.5, 0.5), (20.5, 70.5, 0.5), CLASSIFY)


def _node_dump(seed: int, n: int) -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed (the cross-language check needs it)")
    out = subprocess.run([node, "test/dump_los.mjs", str(seed), str(n)], cwd=BRIDGE, capture_output=True, text=True, timeout=60, check=True)
    return json.loads(out.stdout)


def test_python_and_node_agree_on_random_cases():
    dump = _node_dump(seed=11, n=300)
    for ray in dump["rays"]:
        r = raycast(tuple(ray["origin"]), tuple(ray["dir"]), 30, CLASSIFY, MIN_Y)
        assert r.exit == ray["exit"]
        if ray["hit"] is None:
            assert r.hit is None
        else:
            x, y, z, face, dist = ray["hit"]
            assert (r.hit.x, r.hit.y, r.hit.z, r.hit.face) == (x, y, z, face)
            assert r.hit.dist == pytest.approx(dist, abs=1e-9)
        assert [(m.x, m.y, m.z, m.face) for m in r.marks] == [tuple(m[:4]) for m in ray["marks"]]
    disagreements = 0
    for ent in dump["entities"]:
        e = ent["entity"]
        v = entity_visibility(tuple(ent["eye"]), camera_basis(ent["yaw"], ent["pitch"]), TAN, tuple(e["pos"]), e["width"], e["height"],
                              FIXTURE["render"]["base"], FIXTURE["render"]["scaling"], CLASSIFY)
        assert v.in_frustum is ent["in_frustum"] and v.in_range is ent["in_range"]
        disagreements += v.visible_fraction != ent["fraction"]
    assert disagreements == 0
    s = FIXTURE["surface"]
    surf = visible_surface(tuple(s["eye"]), camera_basis(s["yaw"], s["pitch"]), TAN, CLASSIFY, grid_w=s["grid_w"], grid_h=s["grid_h"],
                           max_dist=s["max_dist"], budget=s["budget"], min_y=MIN_Y)
    assert [(*b.pos, b.name, b.face) for b in surf.blocks] == [tuple(b[:5]) for b in dump["surface"]["blocks"]]
    assert all(math.isclose(b.distance, d[5], abs_tol=1e-9) for b, d in zip(surf.blocks, dump["surface"]["blocks"]))
    assert surf.truncated is dump["surface"]["truncated"] and len(surf.void_rays) == dump["surface"]["void_rays"]
