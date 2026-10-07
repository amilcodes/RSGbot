"""The coded long-horizon search policy (rsg/worldmodel/search_policy.py) and its offline bench
(rsg/commander/search_bench.py): region awareness, never re-searching, unsafe / failed bearings,
give-up rules, persistence, and the bench comparison on simulated worlds."""

import math

import pytest

from rsg.commander.search_bench import Agent, World, run_bench, summarize
from rsg.worldmodel.search_policy import NETHER, NETHER_PROBE, OVERWORLD, SURVEY, TARGETS, SearchState, decide, state_for, target_spec
from rsg.worldmodel.spatial import SpatialLandmark, SpatialMemory


def _mem(dim=NETHER, x=10.0, z=10.0, portal=True):
    m = SpatialMemory()
    m.observe_position(0.0, x, 70.0, z, dim, yaw=0.0)
    if portal:
        m.landmarks.append(SpatialLandmark("nether_portal" if dim == NETHER else "ow_portal", x, 70.0, z, dim, "coords", 0.0, "p0"))
    return m


def _walk(m, frm, to, t0):
    d = math.hypot(to[0] - frm[0], to[1] - frm[1])
    n = max(1, int(d / 2))
    for i in range(1, n + 1):
        m.observe_position(t0 + i * 0.5, frm[0] + (to[0] - frm[0]) * i / n, 70.0, frm[1] + (to[1] - frm[1]) * i / n, m.dim, yaw=0.0)
    return t0 + n * 0.5


def _run(m, st, spec, steps, here, *, on_probe=None):
    """Drive decide(): walk each leg, probe where asked. Returns (decisions, probe points, here)."""
    ds, probes, t = [], [], 1.0
    for _ in range(steps):
        d = decide(m, st, spec, here=here)
        ds.append(d)
        if d.kind != "go":
            break
        t = _walk(m, here, d.waypoint, t)
        st.leg_done(here, d.waypoint)
        here = d.waypoint
        if d.probe:
            m.record_probe(spec.probe, *here, t=t)
            st.probes += 1
            probes.append(here)
            if on_probe:
                on_probe(here)
    return ds, probes, here


def test_target_table_is_consistent():
    for name, t in TARGETS.items():
        assert t.name == name and t.dim in (NETHER, OVERWORLD) and t.kinds
        assert t.slot_factor * (2 / 3) * (2 ** 0.5) / 2 <= 1.0, "a probe at a slot's centre must still cover its inner samples"
        assert t.leg > 0 and t.max_radius > t.reach
        if t.grid is not None:
            assert 0 < t.grid.p_target <= 1 and t.grid.span <= t.grid.size


def test_found_short_circuits_and_new_only_ignores_what_was_known():
    m = _mem()
    m.sight(NETHER, 120.0, 40.0, "structure:bastion", t=1.0)
    st = state_for(m, "bastion")
    d = decide(m, st)
    assert d.kind == "found" and d.found.kind == "structure:bastion" and abs(d.found.distance - math.hypot(110, 30)) < 1
    m2 = _mem()
    m2.sight(NETHER, 120.0, 40.0, "structure:bastion", t=1.0)
    st2 = state_for(m2, "bastion", new_only=True)
    assert decide(m2, st2).kind == "go", "an instance known at the start does not end a new_only search"
    m2.sight(NETHER, -300.0, 40.0, "structure:bastion", t=5.0)
    assert decide(m2, st2).kind == "found"


def test_first_nether_leg_heads_into_the_nearest_start_box():
    m = _mem(x=10.0, z=10.0)
    st = state_for(m, "fortress")
    assert st.origin == (10.0, 10.0)
    d = decide(m, st)
    assert d.kind == "go" and d.region == (0, 0), d.detail  # the ++ region's start box [0, 368) holds the origin side
    assert 0 <= d.slot[0] < 368 and 0 <= d.slot[1] < 368


def test_probed_ground_is_never_searched_again():
    m = _mem()
    spec = TARGETS["nether_structure"]
    st = state_for(m, "nether_structure")
    ds, probes, _ = _run(m, st, spec, 30, (10.0, 10.0))
    assert all(d.kind == "go" for d in ds) and len(probes) >= 15
    for i, p in enumerate(probes):
        assert all(math.hypot(p[0] - q[0], p[1] - q[1]) >= 0.5 * spec.reach for q in probes[:i]), (i, p)
    # open slots only shrink as the search proceeds
    opens = [d.open_slots for d in ds]
    assert opens[-1] < opens[0]


def test_a_region_holding_the_other_structure_is_not_searched_for_this_one():
    m = _mem()
    m.sight(NETHER, 200.0, 180.0, "structure:fortress", t=1.0)  # region (0, 0) holds a fortress: no bastion there
    st = state_for(m, "bastion")
    ds, _probes, _ = _run(m, st, TARGETS["bastion"], 6, (10.0, 10.0))
    assert all(d.region != (0, 0) for d in ds if d.kind == "go"), [d.detail for d in ds]
    rep = {r.region: r for r in ds[0].regions}
    assert rep[(0, 0)].resolved_by == "structure:fortress" and rep[(0, 0)].posterior == 0.0


def test_an_unsafe_bearing_and_failed_legs_steer_the_choice_then_give_up():
    m = _mem(dim=OVERWORLD, portal=False)
    st = state_for(m, "lava")
    assert decide(m, st, here=(10.0, 10.0)).slot == (10.0, 10.0), "a disc search probes where it starts first"
    m.record_probe(SURVEY, 10.0, 10.0, t=1.0)
    first = decide(m, st, here=(10.0, 10.0))
    assert first.kind == "go" and first.slot != (10.0, 10.0)
    # lava right next to us along the chosen bearing: the frontier marks that sector unsafe
    dx, dz = first.slot[0] - 10.0, first.slot[1] - 10.0
    k = 6.0 / math.hypot(dx, dz)
    m.mark(OVERWORLD, 10.0 + dx * k, 10.0 + dz * k, "lava", t=1.0)
    second = decide(m, st, here=(10.0, 10.0))
    assert second.slot != first.slot
    st2 = state_for(SpatialMemory(), "lava", here=(0.0, 0.0))
    for i in range(3):
        st2.leg_failed((0.0, 0.0), (50.0, 0.0), (5.0, 0.0), t=float(i))
    m3 = _mem(dim=OVERWORLD, x=0.0, z=0.0, portal=False)
    m3.searches[st2.key] = st2
    d = decide(m3, st2, here=(0.0, 0.0))
    assert d.kind == "give_up" and d.reason == "legs_failing" and "find_lava cave=true" in d.detail


def test_a_failed_leg_penalises_its_bearing():
    m = _mem(dim=OVERWORLD, portal=False)
    st = state_for(m, "lava")
    m.record_probe(SURVEY, 10.0, 10.0, t=1.0)
    first = decide(m, st, here=(10.0, 10.0))
    st.leg_failed((10.0, 10.0), first.waypoint, (12.0, 12.0), t=1.0)
    st.consecutive_failures = 0
    again = decide(m, st, here=(10.0, 10.0))
    assert again.slot != first.slot


def test_exhausted_budget_and_wrong_dimension():
    m = _mem(dim=OVERWORLD, portal=False)
    spec = target_spec("lava", max_radius=80.0)
    st = state_for(m, "lava")
    ds, _probes, _ = _run(m, st, spec, 40, (10.0, 10.0))
    assert ds[-1].kind == "give_up" and ds[-1].reason == "exhausted", ds[-1]
    st.travelled = 99999.0
    m2 = _mem(dim=OVERWORLD, portal=False)
    st_b = state_for(m2, "village")
    st_b.travelled = TARGETS["village"].max_travel
    assert decide(m2, st_b).reason == "budget_spent"
    st_n = state_for(m2, "bastion")  # asked for a Nether target in the Overworld
    assert st_n.dim == NETHER and decide(m2, st_n).reason == "wrong_dimension"


def test_bearing_hint_favours_its_wedge():
    m = _mem(dim=OVERWORLD, portal=False)
    st = state_for(m, "lava")
    st.hints.append((10.0, 10.0, 90.0))  # west (-X)
    m.record_probe(SURVEY, 10.0, 10.0, t=1.0)
    d = decide(m, st, here=(10.0, 10.0))
    assert d.slot[0] < 10.0 - 20.0, d.detail


def test_search_state_and_probes_survive_the_spatial_json():
    m = _mem()
    st = state_for(m, "bastion")
    _run(m, st, TARGETS["bastion"], 4, (10.0, 10.0))
    data = m.to_json()
    assert data["searches"]["bastion@the_nether"]["legs"] == st.legs and data["dims"][NETHER]["probes"]
    m2 = SpatialMemory.from_json(data)
    st2 = state_for(m2, "bastion")
    assert isinstance(st2, SearchState) and st2.legs == st.legs and st2.origin == st.origin
    assert len(m2.probes_in(NETHER, (NETHER_PROBE,))) == st.probes
    nxt = decide(m2, st2, here=(m.pos[0], m.pos[2]))
    assert nxt.kind == "go" and all(math.hypot(nxt.slot[0] - p[1], nxt.slot[1] - p[2]) > 0.5 * TARGETS["bastion"].reach for p in m2.probes_in(NETHER))


def test_bench_agent_sees_only_what_probes_and_paths_reveal():
    from rsg.commander import search_bench as sb

    w = World(1, NETHER, (0.0, 0.0), [sb.Thing("structure:bastion", 300.0, 0.0)], 1.0)
    a = Agent(w, TARGETS["bastion"], 3)
    a.probe()
    assert not a.found(), "300 blocks away is out of sight"
    sb_p = sb.P_LEG_FAIL
    sb.P_LEG_FAIL = 0.0
    try:
        a.walk((295.0, 0.0))  # walking past within WALK_DETECT always reveals it
    finally:
        sb.P_LEG_FAIL = sb_p
    assert a.found() and a.travelled == pytest.approx(295.0)
    assert not a.mem.probes_in(NETHER, ("survey",)) and len(a.mem.probes_in(NETHER, (NETHER_PROBE,))) == 1


@pytest.mark.parametrize("interrupt", [0, 4])
def test_bench_coded_policy_is_not_worse_than_the_baselines_on_nether_structures(interrupt):
    rows = run_bench(12, ["nether_structure"], seed0=101, interrupt=interrupt)
    s = summarize(rows)["nether_structure"]
    assert s["coded"]["reprobe_rate"] == 0.0
    for other in ("frontier", "spiral", "quadrant"):
        assert s["coded"]["success"] >= s[other]["success"], s
