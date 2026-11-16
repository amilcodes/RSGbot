"""Parallel A/B over practice instances: ``rsg segment ab SEGMENT --arms commander,direct --instances 1,2 --n 4``.

One arm per instance, all arms of a round at the same time, on the same scenario variant (a paired
round). Between rounds the arm -> instance assignment rotates, so a slower or differently placed
instance does not bias one arm, and the variant moves on through the pool:

    round 0: commander@i1  direct@i2  variant 1
    round 1: commander@i2  direct@i1  variant 2
    round 2: commander@i1  direct@i2  variant 3
    round 3: commander@i2  direct@i1  variant 1

An even ``n`` gives each arm the same number of rounds on each instance (an odd ``n`` is allowed and
reported as unbalanced). Each slot is one ordinary ``python -m rsg.live run SEGMENT --instance N
--background --mode training`` process (the director, scoring, evidence under
``<live>/attempts/i<N>``, the row in the shared ``results.json``), so an A/B attempt is the same
attempt a single run makes.

Refusals (nothing is started): an instance without a game directory or not running; instances on
different settings profiles (``practice`` vs ``practice_lean``: switch the odd one at its next
restart with ``rsg instances set-profile``) or different framebuffer sizes; the memory guard
(``rsg.live.instances.memory_guard``) before every round. The shared operator pause holds every
round (and every child waits for it too). A usage limit stops the batch. The plan, every slot's
row and a per-arm summary are written to ``<live>/attempts/ab/<ab id>.json``.
"""

from __future__ import annotations

import concurrent.futures as cf
import json
import os
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsg.practice.instances import PracticeInstance, resolve_instance

POLICY_ARMS = ("commander", "direct", "direct2")
"""Arms that take ``--knowledge none --commander-config`` (the Commander family)."""

ARM_VARIANTS: dict[str, dict[str, Any]] = {
    "advisory": {"control": "advisory"},
    "advisory-pure": {"control": "advisory", "advisory": {"interlocks": False}},
    "capture": {"incident_capture": True},
    "early": {"progress_stop": True, "collect_loop": True, "pending_drops": True, "layered_stuck": True, "incident_capture": True},
    # the user's "pure harness" (2026-10-09): the model decides everything (advisory control, no interlocks) with every
    # assistance-context block on (progression NEXT, objective TREE, spatial MAP) and the early-game skill fixes
    "pure": {
        "control": "advisory", "advisory": {"interlocks": False, "slice_s": 60.0, "danger_leash": False, "motor_safety": "none", "check_turns": False},  # 20 s slices: 24 hand-backs while digging (live 024230)
        # the game-time budget ends an attempt, not a model-call count (live 115245: Fable stopped at 381 of 500 calls, 44 min IGT)
        "direct2": {"calls_per_attempt": 5000, "lean": True, "scan_thumb_px": 768, "scan_stitch": True, "summary_chars": 6000, "notes_chars": 3000, "story_chapters": 6},
        "progression_context": True, "objective_tree": True, "spatial_memory": True, "route_guide": True, "tree_deadlines": False,
        "direct": {"usd_per_attempt": 1_000_000.0},  # shadow $ only (API-equivalent; Max / ChatGPT plans are not billed per token): no cap (live 2026-10-13 04:49 ended at $60)
        "log_calls": False,  # commander/calls was ~160 MB per attempt (images twice); decisions.md / model_calls.jsonl stay
        "progress_stop": True, "collect_loop": True, "pending_drops": True, "layered_stuck": True, "incident_capture": True,
        # player slots the icon library cannot name do not keep the inventory unknown (live 2026-10-24: every carry-restarted
        # attempt had it unknown, the NEXT / TREE context asking for a reread each step; the rereads, once they named the
        # slots, failed on 7 and 3: beds, the offhand shield and others, also after templates captured from x11grab
        # screenshots, which evidently differ from the mod's frames the harness reads)
        "full_read_max_unread": 8,
    },
}
# the same harness with Fable 5.1 as the deciding model (Direct v2's session and the escalation role); the user,
# 2026-10-09: "didn't we wire Fable to control this system?" (Opus 5.5 has been the default since DECISIONS 22:35 [models])
ARM_VARIANTS["pure-fable"] = {
    **ARM_VARIANTS["pure"],
    "direct2": {"model": "claude-fable-5-1", "calls_per_attempt": 5000, "lean": True, "scan_thumb_px": 768, "scan_stitch": True, "summary_chars": 6000, "notes_chars": 3000, "story_chapters": 6},
    "escalation": {"model": "claude-fable-5-1", "effort": "medium", "timeout_s": 180.0},
}
# the same lean harness decided by OpenAI's GPT Sol through the Codex CLI on the user's ChatGPT login (the user 2026-10-11)
ARM_VARIANTS["pure-sol"] = {
    **ARM_VARIANTS["pure"],
    "direct2": {"session_provider": "codex", "model": "gpt-6-sol", "effort": "high", "calls_per_attempt": 5000, "lean": True, "scan_thumb_px": 768, "scan_stitch": True, "summary_chars": 6000, "notes_chars": 3000, "story_chapters": 6, "step_timeout_s": 300.0},
}
# the same lean harness decided by OpenAI's GPT-6-Astra through the Codex CLI on the user's ChatGPT login (the user
# 2026-10-15: "kick off a run with astra wired in as the model"; no API key: the subscription login only)
ARM_VARIANTS["pure-astra"] = {
    **ARM_VARIANTS["pure"],
    "direct2": {**ARM_VARIANTS["pure-sol"]["direct2"], "model": "gpt-6-astra", "effort": "high", "step_timeout_s": 400.0},
}
# GPT-6-Sol at xhigh reasoning (the user 2026-10-23: "swap to 6.1 sol xhigh due to claude usage limits getting a bit
# tight"; Codex 0.158.0 on the ChatGPT login offered no 6.1 Sol, see pure-sol61-xhigh below); on the
# cloud machine `codex` is scripts/codex_bridge.py to the Mac's login. A longer step timeout for the deeper reasoning
ARM_VARIANTS["pure-sol-xhigh"] = {
    **ARM_VARIANTS["pure-sol"],
    "direct2": {**ARM_VARIANTS["pure-sol"]["direct2"], "effort": "xhigh", "step_timeout_s": 600.0},
}
# GPT-6.1-Sol at xhigh (the user 2026-10-24: "yeah upgrade codex and check for 6.1 sol"): Codex CLI 0.164.0 lists it on the
# ChatGPT login (0.158.0 did not: the server answered model_not_found, as for a made-up name)
ARM_VARIANTS["pure-sol61-xhigh"] = {
    **ARM_VARIANTS["pure-sol-xhigh"],
    "direct2": {**ARM_VARIANTS["pure-sol-xhigh"]["direct2"], "model": "gpt-6.1-sol"},
}
# the same arms in lockstep (TAS-style) game time (rsg/live/lockstep.py; the user 2026-10-18: "lets really hillclimb to
# tickspeed harness"): the world runs only for the ticks an action asks for
# GPT-6.1-Sol at high (the user 2026-10-24: "yeah drop to high"): at xhigh a decision took ~36-41 s (median), 2.5 times GPT-6-Sol's
ARM_VARIANTS["pure-sol61-high"] = {
    **ARM_VARIANTS["pure-sol61-xhigh"],
    # 400 s (240 s on 2026-10-24 from 1720 answers, p99 85 s; on 2026-10-25 ordinary turns hit 240 s 4% of the time and
    # seed turns far more often; the bridge now kills stalled calls itself): seed turns get 2x (direct2.SEED_TIMEOUT_FACTOR)
    "direct2": {**ARM_VARIANTS["pure-sol61-xhigh"]["direct2"], "effort": "high", "step_timeout_s": 400.0},
}
# GPT-6.1-Terra at high (the user 2026-10-28: "try out 6.1 terra high as the pilots"): Codex CLI 0.165.0 on the ChatGPT
# login lists it with the same efforts as 6.1 Sol; Sol's step timeout until its own latencies are measured
ARM_VARIANTS["pure-terra61-high"] = {
    **ARM_VARIANTS["pure-sol61-high"],
    "direct2": {**ARM_VARIANTS["pure-sol61-high"]["direct2"], "model": "gpt-6.1-terra"},
}
# GPT-6.1-Sol at medium (the user 2026-11-16: "set sol 6.1 med as the pilot for i2, continue that overnight"): the
# low-death stretch of 10-24..10-28 was mostly Sol (docs/RUN_REVIEW_2026-11-16.md); medium answers faster than high
ARM_VARIANTS["pure-sol61-med"] = {
    **ARM_VARIANTS["pure-sol61-high"],
    "direct2": {**ARM_VARIANTS["pure-sol61-high"]["direct2"], "effort": "medium", "step_timeout_s": 300.0},
}
for _base in ("pure", "pure-fable", "pure-astra", "pure-sol-xhigh", "pure-sol61-xhigh", "pure-sol61-high", "pure-sol61-med", "pure-terra61-high"):
    ARM_VARIANTS[f"{_base}-lockstep"] = {**ARM_VARIANTS[_base], "lockstep": True}
"""``<policy>@<variant>`` arms (e.g. ``direct2@advisory``): the same ``--arbiter`` with these CommanderConfig overrides
merged over the run's ``commander_config`` (docs/ADVISORY_CONTROL.md section 6). A plain arm name is unchanged."""


def split_arm(arm: str) -> tuple[str, dict[str, Any]]:
    """``direct2@advisory`` -> (``direct2``, its overrides); a plain arm -> (arm, {})."""
    base, _, var = arm.partition("@")
    if not var:
        return arm, {}
    if var not in ARM_VARIANTS or base not in POLICY_ARMS:
        raise ValueError(f"unknown arm {arm!r}: variants {', '.join(sorted(ARM_VARIANTS))} of {', '.join(POLICY_ARMS)}")
    return base, ARM_VARIANTS[var]


@dataclass(frozen=True)
class Slot:
    round: int
    arm: str
    instance: int
    variant: int | None


def plan_rounds(arms: Sequence[str], instances: Sequence[int], n: int, variants: Sequence[int | None]) -> list[list[Slot]]:
    """``n`` rounds; round ``r`` puts arm ``i`` on ``instances[(i + r) % k]`` and every arm on
    ``variants[r % len(variants)]``."""
    arms, instances = list(arms), list(instances)
    if len(arms) < 2:
        raise ValueError("an A/B needs at least two arms")
    if len(arms) != len(instances):
        raise ValueError(f"one arm per instance: {len(arms)} arms, {len(instances)} instances")
    if len(set(arms)) != len(arms) or len(set(instances)) != len(instances):
        raise ValueError("arms and instances must be distinct")
    if n < 1:
        raise ValueError("--n must be >= 1")
    pool = list(variants) or [None]
    k = len(instances)
    return [[Slot(r, arm, instances[(i + r) % k], pool[r % len(pool)]) for i, arm in enumerate(arms)] for r in range(n)]


def balance(plan: Sequence[Sequence[Slot]]) -> dict[str, dict[int, int]]:
    """Rounds per arm per instance (equal counts: no instance bias)."""
    out: dict[str, dict[int, int]] = {}
    for rnd in plan:
        for s in rnd:
            out.setdefault(s.arm, {}).setdefault(s.instance, 0)
            out[s.arm][s.instance] += 1
    return out


def is_balanced(plan: Sequence[Sequence[Slot]]) -> bool:
    return all(len(set(per.values())) == 1 for per in balance(plan).values())


# -- preflight -------------------------------------------------------------------------------------------------


@dataclass
class Preflight:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    profile: str | None = None
    fb: list[int] | None = None
    instances: list[dict[str, Any]] = field(default_factory=list)


def _fb_of(inst: PracticeInstance) -> list[int] | None:
    """The framebuffer size in the frame socket's hello (authentication only: no capture, no input)."""
    try:
        from rsg.shell.mod_frames import ModFrameClient

        cl = ModFrameClient(inst.frame_endpoint(), client_name="rsg.live.parallel/0.1", connect_timeout_s=3.0, io_timeout_s=5.0)
        try:
            fb = cl.connect().get("fb")
        finally:
            cl.close()
        return [int(fb[0]), int(fb[1])] if isinstance(fb, (list, tuple)) and len(fb) == 2 else None
    except Exception:  # noqa: BLE001
        return None


def preflight(
    instances: Sequence[PracticeInstance],
    *,
    pid_of: Callable[[PracticeInstance], int | None] | None = None,
    profile_of: Callable[[PracticeInstance], str | None] | None = None,
    fb_of: Callable[[PracticeInstance], list[int] | None] | None = None,
) -> Preflight:
    """Every instance exists and runs; all on ONE settings profile and one framebuffer size."""
    pid_of = pid_of or (lambda i: i.java_pid())
    profile_of = profile_of or (lambda i: i.profile())
    fb_of = fb_of or _fb_of
    res = Preflight(ok=True)
    profiles: dict[int, str | None] = {}
    fbs: dict[int, list[int] | None] = {}
    for inst in instances:
        row: dict[str, Any] = {"instance": inst.n, "game_dir": str(inst.game_dir)}
        if not inst.exists():
            res.reasons.append(f"instance {inst.n}: no game directory {inst.game_dir} (scripts/make_instance.py --n {inst.n})")
            res.instances.append(row)
            continue
        pid = pid_of(inst)
        row["java_pid"] = pid
        if pid is None:
            res.reasons.append(f"instance {inst.n}: the game is not running (nothing listens on oracle port {inst.oracle_port}); start it from the launcher ('{installation_name(inst.n)}')")
        profiles[inst.n] = row["profile"] = profile_of(inst)
        if pid is not None:
            fbs[inst.n] = row["fb"] = fb_of(inst)
        res.instances.append(row)
    names = set(profiles.values())
    if None in names:
        bad = [n for n, p in profiles.items() if p is None]
        res.reasons.append(f"instance(s) {bad}: options.txt matches neither practice nor practice_lean (rsg instances set-profile, game closed)")
    elif len(names) > 1:
        detail = ", ".join(f"i{n}={p}" for n, p in sorted(profiles.items()))
        res.reasons.append(
            f"the instances run different settings profiles ({detail}); an A/B needs one profile on every instance. "
            "Switch the odd one at its next restart: quit it (oracle_cli call client.quit --mutate), "
            "`rsg instances set-profile --instance N --profile practice_lean`, relaunch"
        )
    elif names:
        res.profile = next(iter(names))
    sizes = {tuple(v) for v in fbs.values() if v}
    if len(sizes) > 1:
        res.reasons.append(f"the game windows differ in framebuffer size ({ {f'i{n}': v for n, v in fbs.items()} }); calibration and perception are keyed by size: make the windows the same size")
    elif sizes:
        res.fb = list(next(iter(sizes)))
    res.ok = not res.reasons
    return res


def installation_name(n: int) -> str:
    return "RSG Practice (Fabric)" if n == 1 else f"RSG Practice {n} (Fabric)"


# -- one slot ----------------------------------------------------------------------------------------------------


def slot_argv(slot: Slot, segment: str, *, python: str = sys.executable, commander_config: Mapping[str, Any] | None = None, igt_budget: float | None = None, operator_log: Path | None = None, results: Path | None = None, fix_note: str = "", out_root: Path | None = None, anchor_set: str | None = None) -> list[str]:
    arbiter, extra = split_arm(slot.arm)
    argv = [python, "-m", "rsg.live", "run", segment, "--arbiter", arbiter, "--mode", "training", "--background", "--instance", str(slot.instance)]
    if anchor_set is not None:
        argv += ["--anchor-set", anchor_set]
    if arbiter in POLICY_ARMS:
        argv += ["--knowledge", "none"]
        merged = _merge(dict(commander_config or {}), extra)
        if merged:
            argv += ["--commander-config", json.dumps(merged, separators=(",", ":"))]
    if slot.variant is not None:
        argv += ["--variant", str(slot.variant)]
    if igt_budget is not None:
        argv += ["--igt-budget", str(igt_budget)]
    if operator_log is not None:
        argv += ["--operator-log", str(operator_log)]
    if results is not None:
        argv += ["--results", str(results)]
    if out_root is not None:
        argv += ["--out", str(out_root / f"i{slot.instance}")]
    if fix_note:
        argv += ["--fix-note", fix_note]
    return argv


def _merge(base: dict[str, Any], upd: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in upd.items():
        out[k] = _merge(dict(out[k]), v) if isinstance(v, Mapping) and isinstance(out.get(k), Mapping) else v
    return out


def slot_env(inst: PracticeInstance, profile: str, fb: Sequence[int] | None, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """The child's environment: the live settings of ``profile``, the instance's game dir, and the
    window size the mod reports (the calibration key follows the real framebuffer)."""
    from .profile import live_env

    env = live_env(base, profile=profile)
    env.update(inst.env())
    if fb:
        env["RSG__CLIENT__WINDOW_WIDTH"], env["RSG__CLIENT__WINDOW_HEIGHT"] = str(int(fb[0])), str(int(fb[1]))
    return env


Launcher = Callable[[list[str], dict[str, str], PracticeInstance, float], dict[str, Any]]


def default_launcher(jobs_root: Path) -> Launcher:
    """Run in this process's session when it holds the macOS permissions (or is the Terminal job),
    else as a Terminal job (``rsg.live.terminal``, jobs under ``<jobs_root>/i<N>``)."""

    def launch(argv: list[str], env: dict[str, str], inst: PracticeInstance, wall_s: float) -> dict[str, Any]:
        from .macos import permissions
        from .terminal import in_terminal, run_in_terminal

        perms = permissions()
        if in_terminal() or (perms.get("screen_recording") and perms.get("accessibility")):
            r = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=wall_s + 600.0)
            return {"stdout": r.stdout, "stderr": r.stderr[-3000:], "rc": r.returncode}
        env2 = {k: v for k, v in env.items() if k.startswith("RSG")}
        return run_in_terminal(argv, jobs_dir=jobs_root / f"i{inst.n}", timeout_s=wall_s + 300.0, env=env2, cwd=Path(os.getcwd()), echo=False)

    return launch


def last_json(text: str) -> dict[str, Any] | None:
    t = (text or "").strip()
    i = t.find("{")
    if i < 0:
        return None
    try:
        v = json.loads(t[i:])
    except ValueError:
        return None
    return v if isinstance(v, dict) else None


# -- the batch ---------------------------------------------------------------------------------------------------


@dataclass
class AbConfig:
    segment: str
    arms: list[str]
    instances: list[int]
    n: int
    variants: list[int | None]
    wall_s: float
    igt_budget: float | None = None
    commander_config: dict[str, Any] | None = None
    operator_log: Path | None = None
    stagger_s: float = 5.0
    pause_poll_s: float = 30.0
    pause_max_wait_s: float = 3600.0
    anchor_set: str | None = None  # None: the segment's own (S1 / S1b: s1_clean)


def summarize(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    by: dict[str, dict[str, Any]] = {}
    for r in rows:
        arm = r.get("arm", "?")
        d = by.setdefault(arm, {"slots": 0, "passed": 0, "refused": 0, "infra": 0, "igt_s_passed": [], "outcomes": {}})
        d["slots"] += 1
        out = str(r.get("outcome"))
        d["outcomes"][out] = d["outcomes"].get(out, 0) + 1
        if out == "passed":
            d["passed"] += 1
            if r.get("igt_s") is not None:
                d["igt_s_passed"].append(r.get("igt_s"))
        elif out == "refused":
            d["refused"] += 1
        elif out.startswith("infra:"):
            d["infra"] += 1
    return by


def run_ab(
    cfg: AbConfig,
    *,
    out_dir: Path,
    results: Path,
    launcher: Launcher,
    machine: Callable[[], dict[str, Any]] | None = None,
    paused: Callable[[], bool] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
    instances: Mapping[int, PracticeInstance] | None = None,
    check: Callable[[Sequence[PracticeInstance]], Preflight] = preflight,
    log: Callable[[str], Any] = lambda s: print(s, file=sys.stderr),
    now: Callable[[], str] = lambda: time.strftime("%Y%m%d-%H%M%S"),
) -> dict[str, Any]:
    """Plan, preflight and run the rounds; returns (and writes) the A/B record."""
    from .instances import memory_guard

    if machine is None:
        from .probe import machine as _m

        machine = _m
    if paused is None:
        from rsg.shell.operator_pause import OperatorPause

        flag = OperatorPause()
        paused = flag.is_paused
    insts = {n: (instances or {}).get(n) or resolve_instance(n) for n in cfg.instances}
    plan = plan_rounds(cfg.arms, cfg.instances, cfg.n, cfg.variants)
    ab_id = f"{now()}-{cfg.segment}-{'-vs-'.join(cfg.arms)}"
    record: dict[str, Any] = {
        "ab_id": ab_id,
        "segment": cfg.segment,
        "arms": cfg.arms,
        "instances": cfg.instances,
        "n": cfg.n,
        "variants": cfg.variants,
        "anchor_set": cfg.anchor_set if cfg.anchor_set is not None else _segment_anchor_set(cfg.segment),
        "plan": [[asdict(s) for s in rnd] for rnd in plan],
        "balanced": is_balanced(plan),
        "balance": {a: {f"i{k}": v for k, v in per.items()} for a, per in balance(plan).items()},
        "rounds": [],
        "stopped": None,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{ab_id}.json"

    def save() -> None:
        record["summary"] = summarize([r for rnd in record["rounds"] for r in rnd.get("slots", [])])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")
        tmp.replace(path)

    pf = check(list(insts.values()))
    record["preflight"] = asdict(pf)
    if not pf.ok:
        record["stopped"] = "preflight: " + " | ".join(pf.reasons)
        log(f"A/B {ab_id} refused: {record['stopped']}")
        save()
        record["path"] = str(path)
        return record
    profile = pf.profile or "practice"
    record["profile"] = profile
    record["fb"] = pf.fb
    for rnd in plan:
        waited = 0.0
        while paused():
            if waited >= cfg.pause_max_wait_s:
                record["stopped"] = f"operator pause held for {waited:.0f} s before round {rnd[0].round}"
                break
            if waited == 0.0:
                log(f"A/B {ab_id}: operator pause on; round {rnd[0].round} waits (never overriding a pause)")
            sleep(cfg.pause_poll_s)
            waited += cfg.pause_poll_s
        if record["stopped"]:
            break
        g = memory_guard(machine())
        if not g.ok:
            record["stopped"] = f"before round {rnd[0].round}: {g.reason}"
            log(f"A/B {ab_id}: refused to start or drive the instances: {g.reason}")
            if cfg.operator_log is not None:
                from .evidence import operator_log

                operator_log(cfg.operator_log, "ab", f"A/B {ab_id} stopped before round {rnd[0].round}", g.reason)
            break
        pf2 = check(list(insts.values()))
        if not pf2.ok or pf2.profile != pf.profile or pf2.fb != pf.fb:
            record["stopped"] = f"before round {rnd[0].round}: the instances changed: " + (" | ".join(pf2.reasons) or f"profile {pf2.profile} fb {pf2.fb}")
            log(f"A/B {ab_id}: {record['stopped']}")
            break
        rrec: dict[str, Any] = {"round": rnd[0].round, "variant": rnd[0].variant, "started": time.strftime("%Y-%m-%dT%H:%M:%S"), "memory": g.as_dict(), "slots": []}
        with cf.ThreadPoolExecutor(max_workers=len(rnd)) as pool:
            futs: dict[cf.Future[dict[str, Any]], Slot] = {}
            for i, slot in enumerate(rnd):
                if i and cfg.stagger_s > 0:
                    sleep(cfg.stagger_s)  # not both game processes and both first model calls in the same second
                inst = insts[slot.instance]
                argv = slot_argv(slot, cfg.segment, commander_config=cfg.commander_config, igt_budget=cfg.igt_budget, operator_log=cfg.operator_log, results=results, fix_note=f"ab {ab_id} round {slot.round}", anchor_set=cfg.anchor_set)
                env = slot_env(inst, profile, pf.fb)
                futs[pool.submit(launcher, argv, env, inst, cfg.wall_s)] = slot
            for fut in cf.as_completed(futs):
                slot = futs[fut]
                try:
                    res = fut.result()
                except Exception as exc:  # noqa: BLE001 - recorded, the other slot keeps its result
                    res = {"stdout": "", "stderr": f"{type(exc).__name__}: {exc}", "rc": None}
                row = last_json(res.get("stdout", "")) or {}
                rrec["slots"].append({
                    "arm": slot.arm, "instance": slot.instance, "variant": slot.variant, "rc": res.get("rc"),
                    "outcome": row.get("outcome", "unknown"), "attempt_id": row.get("attempt_id"), "igt_s": row.get("igt_s"),
                    "rta_s": row.get("rta_s"), "failure_cause": str(row.get("failure_cause") or row.get("detail") or res.get("stderr") or "")[:300],
                    "evidence_dir": row.get("evidence_dir"),
                })
        rrec["slots"].sort(key=lambda r: cfg.arms.index(r["arm"]))
        record["rounds"].append(rrec)
        save()
        log(f"A/B {ab_id} round {rrec['round']} (variant {rrec['variant']}): " + ", ".join(f"{s['arm']}@i{s['instance']} {s['outcome']}" for s in rrec["slots"]))
        if any(str(s["outcome"]).startswith("infra:usage_limit") for s in rrec["slots"]):
            record["stopped"] = "usage limit reached (no retry loop on the limit)"
            break
    save()
    record["path"] = str(path)
    return record


def _segment_anchor_set(segment: str) -> str | None:
    try:
        from .spec import get_segment

        return get_segment(segment).setup.anchor_set
    except KeyError:
        return None


def variant_pool(segment: str, explicit: Sequence[int] | None = None, *, anchor_set: str | None = None) -> list[int | None]:
    """``explicit``, else the segment's spawn-anchor set's dev split (S1 / S1b: ``s1_clean``), else the
    Commander segment's dev split, else the segment's own variant."""
    if explicit:
        return list(explicit)
    if anchor_set is not None and anchor_set.lower() == "none":
        from .spec import get_segment as _seg

        return [_seg(segment).setup.variant]  # raw scenario variants: name them with --variants
    try:
        from .anchors import get_set
        from .spec import get_segment as _get

        aset_id = _get(segment).setup.anchor_set if anchor_set is None else (None if anchor_set.lower() == "none" else anchor_set)
        if aset_id is not None:
            aset = get_set(aset_id)
            return list(aset.dev) or list(range(len(aset.anchors)))
    except KeyError:
        pass
    try:
        from rsg.commander import segments as _segs  # noqa: F401 - registers S2..S6
        from rsg.commander.segments import SEGMENTS

        sp = SEGMENTS.get(segment)
        if sp is not None and getattr(sp, "dev", None):
            return list(sp.dev)
    except Exception:  # noqa: BLE001
        pass
    from .spec import get_segment

    return [get_segment(segment).setup.variant]


__all__ = ["ARM_VARIANTS", "AbConfig", "POLICY_ARMS", "Preflight", "Slot", "balance", "default_launcher", "installation_name", "is_balanced", "last_json", "plan_rounds", "preflight", "run_ab", "slot_argv", "slot_env", "split_arm", "summarize", "variant_pool"]
