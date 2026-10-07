"""Offline replay of saved attempts through the spatial memory (rsg/worldmodel/spatial_replay.py):
the memory is fed agent-side rows only; the oracle labels stalls and judges the warnings."""

import json
import math

from rsg.worldmodel.spatial import SpatialConfig
from rsg.worldmodel.spatial_replay import attempt_dirs, main, replay_attempt, summarize, true_episodes


def _attempt(tmp_path, name, track, *, gain_at=None, agent_offset=0.0):
    """An evidence dir: 1 row / s along ``track`` (list of (x, z)); the oracle sees the same path
    (+ ``agent_offset`` drift on the agent side) and gains a log at ``gain_at`` seconds."""
    d = tmp_path / name
    d.mkdir()
    rows, orc = [], []
    for i, (x, z) in enumerate(track):
        wall = 1000.0 + i
        inv = {"minecraft:oak_log": 1} if gain_at is not None and i >= gain_at else {}
        rows.append({"t": wall, "seq": i + 1, "phase": "overworld_kit", "igt_est": 20 * i,
                     "dimension": {"v": "minecraft:overworld", "s": "ok", "c": 1.0},
                     "position": {"v": f"Vec3(x={x + agent_offset}, y=64.0, z={z})", "s": "ok", "c": 1.0},
                     "facing": {"v": "Facing(yaw=0.0, pitch=0.0)", "s": "ok", "c": 1.0},
                     "death": {"v": {"dead": False}, "s": "ok", "c": 0.95}, "inventory": {"known": True, "counts": inv}})
        orc.append({"wall": wall, "igt_ticks": 5000 + 20 * i, "pos": [x, 64.0, z], "inventory": inv, "scenario_deaths": 0})
    (d / "agent_view.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (d / "oracle.jsonl").write_text("\n".join(json.dumps(r) for r in orc))
    (d / "decisions.jsonl").write_text("")
    (d / "summary.json").write_text(json.dumps({"outcome": "timeout", "igt_s": len(track)}))
    return d


def _shuffle(n, *, amp=4.0, period=6.0):
    return [(4.0 * math.sin(i / period) * amp / 4.0, 0.0) for i in range(n)]


def test_a_confined_shuffle_is_labelled_and_caught(tmp_path):
    d = _attempt(tmp_path, "a1", _shuffle(150))
    rep = replay_attempt(d, SpatialConfig())
    assert rep is not None and [e.kind for e in rep.episodes] == ["confined"]
    assert rep.hits >= 1 and rep.false_alarms == 0 and rep.caught == 1
    assert rep.drift["median"] == 0.0 and rep.map_tokens_max <= 120


def test_a_straight_walk_and_productive_shuffling_raise_nothing(tmp_path):
    straight = _attempt(tmp_path, "a2", [(i * 1.5, 0.0) for i in range(150)])
    rep = replay_attempt(straight, SpatialConfig())
    assert rep is not None and rep.warnings == [] and all(e.kind != "confined" for e in rep.episodes)
    # the same shuffle, but a log every 20 s (gathering): progress keeps resetting the clock
    d = tmp_path / "a3"
    base = _attempt(tmp_path, "a3_src", _shuffle(150))
    d.mkdir()
    rows = [json.loads(x) for x in (base / "agent_view.jsonl").read_text().splitlines()]
    orc = [json.loads(x) for x in (base / "oracle.jsonl").read_text().splitlines()]
    for i, (r, o) in enumerate(zip(rows, orc)):
        inv = {"minecraft:oak_log": i // 20}
        r["inventory"]["counts"] = inv
        o["inventory"] = inv
    (d / "agent_view.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (d / "oracle.jsonl").write_text("\n".join(json.dumps(r) for r in orc))
    rep2 = replay_attempt(d, SpatialConfig())
    assert rep2 is not None and rep2.warnings == [] and rep2.episodes == []


def test_true_episodes_split_at_gains_and_classify():
    orc = [{"igt_ticks": 20 * i, "pos": [0.0 if i < 100 else (i - 100) * 2.0, 64, 0.0], "inventory": {"a": 1} if i >= 100 else {}} for i in range(200)]
    eps, gains = true_episodes(orc, 0)
    assert gains == [100.0]
    assert [e.kind for e in eps] == ["stationary", "roaming"]


def test_cli_and_summary(tmp_path, capsys):
    _attempt(tmp_path, "b1", _shuffle(150))
    _attempt(tmp_path, "b2", [(i * 1.5, 0.0) for i in range(100)])
    assert len(attempt_dirs([tmp_path])) == 2
    out = tmp_path / "r.json"
    assert main([str(tmp_path), "--json", str(out), "--quiet"]) == 0
    data = json.loads(out.read_text())
    assert data["summary"]["attempts"] == 2 and data["summary"]["recall"] == 1.0 and data["summary"]["false_alarms"] == 0
    s = summarize([])
    assert s["attempts"] == 0 and s["recall"] is None
