"""``rsg segment ab``: the parallel A/B runner over practice instances, with fake launchers (no game)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from rsg.live import parallel as par
from rsg.practice.instances import PracticeInstance

OK_MACHINE = lambda: {"mem_free_pct": 35.0, "swap_free_gb": 2.5}  # noqa: E731


def insts(tmp_path: Path) -> dict[int, PracticeInstance]:
    out = {}
    for n in (1, 2):
        gd = tmp_path / ("minecraft-rsg-practice" if n == 1 else f"minecraft-rsg-practice-{n}")
        gd.mkdir(exist_ok=True)
        out[n] = PracticeInstance(n, gd)
    return out


def ok_check(profile: str = "practice_lean", fb: list[int] | None = None):
    def check(instances):
        return par.Preflight(ok=True, profile=profile, fb=fb or [2992, 1800])

    return check


def cfg(**kw: Any) -> par.AbConfig:
    base = dict(segment="S1_wood_to_stone", arms=["commander", "direct"], instances=[1, 2], n=4, variants=[1, 2, 3], wall_s=60.0, stagger_s=0.0, pause_poll_s=1.0, pause_max_wait_s=5.0)
    base.update(kw)
    return par.AbConfig(**base)


def row(outcome: str = "passed", **kw: Any) -> str:
    return json.dumps({"outcome": outcome, "attempt_id": "x", "igt_s": 300.0, **kw})


# -- the plan -------------------------------------------------------------------------------------------------------


def test_rounds_rotate_instances_and_alternate_variants():
    plan = par.plan_rounds(["commander", "direct"], [1, 2], 4, [1, 2, 3])
    assert [[(s.arm, s.instance, s.variant) for s in r] for r in plan] == [
        [("commander", 1, 1), ("direct", 2, 1)],
        [("commander", 2, 2), ("direct", 1, 2)],
        [("commander", 1, 3), ("direct", 2, 3)],
        [("commander", 2, 1), ("direct", 1, 1)],
    ]
    assert par.is_balanced(plan) and par.balance(plan) == {"commander": {1: 2, 2: 2}, "direct": {2: 2, 1: 2}}
    assert not par.is_balanced(par.plan_rounds(["a", "b"], [1, 2], 3, [1]))
    for bad in ((["a"], [1], 1), (["a", "b"], [1], 1), (["a", "a"], [1, 2], 1), (["a", "b"], [1, 2], 0)):
        with pytest.raises(ValueError):
            par.plan_rounds(*bad, [1])


def test_slot_command_and_env(tmp_path, monkeypatch):
    monkeypatch.delenv("RSG__CLIENT__RENDER_DISTANCE", raising=False)
    s = par.Slot(0, "direct", 2, 3)
    argv = par.slot_argv(s, "S1_wood_to_stone", python="py", commander_config={"provider": "claude_code"}, results=tmp_path / "results.json", fix_note="ab 1")
    assert argv[:5] == ["py", "-m", "rsg.live", "run", "S1_wood_to_stone"]
    for pair in (["--arbiter", "direct"], ["--instance", "2"], ["--variant", "3"], ["--mode", "training"], ["--knowledge", "none"]):
        i = argv.index(pair[0])
        assert argv[i + 1] == pair[1]
    assert "--background" in argv and json.loads(argv[argv.index("--commander-config") + 1]) == {"provider": "claude_code"}
    inst = PracticeInstance(2, tmp_path / "minecraft-rsg-practice-2")
    env = par.slot_env(inst, "practice_lean", [2992, 1800], base={"RSG__CLIENT__RENDER_DISTANCE": "12", "PATH": "/bin"})
    assert env["RSG__CLIENT__RENDER_DISTANCE"] == "8" and env["RSG__CLIENT__MAX_FPS"] == "60"
    assert env["RSG_PRACTICE_GAME_DIR"] == str(inst.game_dir) and (env["RSG__CLIENT__WINDOW_WIDTH"], env["RSG__CLIENT__WINDOW_HEIGHT"]) == ("2992", "1800")


# -- preflight --------------------------------------------------------------------------------------------------------


def test_preflight_refuses_mixed_profiles_missing_or_stopped_games_and_size_mismatch(tmp_path):
    i = insts(tmp_path)
    prof = {1: "practice", 2: "practice_lean"}
    pf = par.preflight(list(i.values()), pid_of=lambda x: 100 + x.n, profile_of=lambda x: prof[x.n], fb_of=lambda x: [2992, 1800])
    assert not pf.ok and "different settings profiles" in pf.reasons[0] and "set-profile" in pf.reasons[0]
    pf = par.preflight(list(i.values()), pid_of=lambda x: None if x.n == 2 else 101, profile_of=lambda x: "practice_lean", fb_of=lambda x: [2992, 1800])
    assert not pf.ok and "RSG Practice 2 (Fabric)" in pf.reasons[0]
    pf = par.preflight(list(i.values()), pid_of=lambda x: 1, profile_of=lambda x: "practice_lean", fb_of=lambda x: [2992, 1800] if x.n == 1 else [1708, 960])
    assert not pf.ok and "framebuffer size" in pf.reasons[0]
    missing = PracticeInstance(3, tmp_path / "minecraft-rsg-practice-3")
    pf = par.preflight([missing], pid_of=lambda x: 1, profile_of=lambda x: "practice_lean", fb_of=lambda x: None)
    assert not pf.ok and "make_instance" in pf.reasons[0]
    pf = par.preflight(list(i.values()), pid_of=lambda x: 1, profile_of=lambda x: "practice_lean", fb_of=lambda x: [2992, 1800])
    assert pf.ok and pf.profile == "practice_lean" and pf.fb == [2992, 1800]


def test_a_refused_preflight_starts_nothing(tmp_path):
    launched = []
    rec = par.run_ab(cfg(), out_dir=tmp_path / "ab", results=tmp_path / "r.json", launcher=lambda *a: launched.append(a) or {}, machine=OK_MACHINE, paused=lambda: False,
                     instances=insts(tmp_path), check=lambda xs: par.Preflight(ok=False, reasons=["the instances run different settings profiles"]), log=lambda s: None)
    assert launched == [] and rec["stopped"].startswith("preflight") and Path(rec["path"]).is_file()


# -- running ----------------------------------------------------------------------------------------------------------


def test_slots_of_a_round_run_concurrently_and_rows_are_recorded(tmp_path):
    active, peak, calls = [0], [0], []
    lock = threading.Lock()

    def launcher(argv, env, inst, wall):
        with lock:
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            calls.append((argv[argv.index("--arbiter") + 1], inst.n, argv[argv.index("--variant") + 1], env["RSG__CLIENT__PARTICLES"]))
        time.sleep(0.05)
        with lock:
            active[0] -= 1
        arm = argv[argv.index("--arbiter") + 1]
        return {"stdout": "log line\n" + row("passed" if arm == "commander" else "failed"), "rc": 0}

    rec = par.run_ab(cfg(), out_dir=tmp_path / "ab", results=tmp_path / "r.json", launcher=launcher, machine=OK_MACHINE, paused=lambda: False,
                     instances=insts(tmp_path), check=ok_check(), log=lambda s: None)
    assert rec["stopped"] is None and len(rec["rounds"]) == 4 and peak[0] == 2
    assert [(c[0], c[1]) for c in calls[:2]] in ([("commander", 1), ("direct", 2)], [("direct", 2), ("commander", 1)])
    assert all(c[3] == "minimal" for c in calls)  # every child runs the shared (lean) profile
    assert rec["summary"]["commander"]["passed"] == 4 and rec["summary"]["direct"]["passed"] == 0
    saved = json.loads(Path(rec["path"]).read_text())
    assert saved["balanced"] and saved["rounds"][1]["slots"][0] == {**saved["rounds"][1]["slots"][0], "arm": "commander", "instance": 2, "variant": 2}


def test_memory_guard_stops_between_rounds(tmp_path):
    readings = iter([{"mem_free_pct": 35.0, "swap_free_gb": 2.0}, {"mem_free_pct": 35.0, "swap_free_gb": 1.1}])
    logs: list[str] = []
    rec = par.run_ab(cfg(operator_log=tmp_path / "operator_log.md"), out_dir=tmp_path / "ab", results=tmp_path / "r.json", launcher=lambda *a: {"stdout": row(), "rc": 0},
                     machine=lambda: next(readings), paused=lambda: False, instances=insts(tmp_path), check=ok_check(), log=logs.append)
    assert len(rec["rounds"]) == 1 and "swap free 1.10 GB < 1.5 GB" in rec["stopped"]
    assert any("refused to start or drive" in l for l in logs) and "swap free" in (tmp_path / "operator_log.md").read_text()


def test_operator_pause_holds_a_round_and_usage_limit_stops(tmp_path):
    flags = iter([True, True, False] + [False] * 10)
    slept: list[float] = []
    out = iter([row("infra:usage_limit"), row("passed")])
    rec = par.run_ab(cfg(), out_dir=tmp_path / "ab", results=tmp_path / "r.json", launcher=lambda *a: {"stdout": next(out), "rc": 1}, machine=OK_MACHINE,
                     paused=lambda: next(flags), sleep=slept.append, instances=insts(tmp_path), check=ok_check(), log=lambda s: None)
    assert slept[:2] == [1.0, 1.0] and len(rec["rounds"]) == 1 and "usage limit" in rec["stopped"]
    never = par.run_ab(cfg(), out_dir=tmp_path / "ab2", results=tmp_path / "r.json", launcher=lambda *a: pytest.fail("nothing runs under the pause"), machine=OK_MACHINE,
                       paused=lambda: True, sleep=lambda s: None, instances=insts(tmp_path), check=ok_check(), log=lambda s: None)
    assert never["rounds"] == [] and "operator pause" in never["stopped"]


def test_a_profile_switch_mid_batch_stops_it(tmp_path):
    seq = iter([par.Preflight(ok=True, profile="practice_lean", fb=[1, 1]), par.Preflight(ok=True, profile="practice_lean", fb=[1, 1]), par.Preflight(ok=True, profile="practice", fb=[1, 1])])
    rec = par.run_ab(cfg(), out_dir=tmp_path / "ab", results=tmp_path / "r.json", launcher=lambda *a: {"stdout": row(), "rc": 0}, machine=OK_MACHINE, paused=lambda: False,
                     instances=insts(tmp_path), check=lambda xs: next(seq), log=lambda s: None)
    assert len(rec["rounds"]) == 1 and "changed" in rec["stopped"]


def test_variant_pool_defaults():
    assert par.variant_pool("S1_wood_to_stone", [4, 5]) == [4, 5]
    pool = par.variant_pool("S1_wood_to_stone")
    assert pool and all(v is None or isinstance(v, int) for v in pool)


def test_the_terra_arm_is_sol_61_high_with_gpt_61_terra_in_lockstep():
    base, sol = par.split_arm("direct2@pure-sol61-high-lockstep")
    base2, terra = par.split_arm("direct2@pure-terra61-high-lockstep")
    assert base == base2 == "direct2" and terra["lockstep"] is True
    assert terra["direct2"] == {**sol["direct2"], "model": "gpt-6.1-terra"}
    assert terra["direct2"]["session_provider"] == "codex" and terra["direct2"]["effort"] == "high"


def test_the_sol_medium_arm_is_sol_61_high_at_medium_effort_in_lockstep():
    _, high = par.split_arm("direct2@pure-sol61-high-lockstep")
    base, med = par.split_arm("direct2@pure-sol61-med-lockstep")
    assert base == "direct2" and med["lockstep"] is True
    assert med["direct2"] == {**high["direct2"], "effort": "medium", "step_timeout_s": 300.0}
    assert med["direct2"]["model"] == "gpt-6.1-sol" and med["direct2"]["session_provider"] == "codex"
