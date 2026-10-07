"""``rsg commander ...`` (docs/COMMANDER.md section 12).

    rsg commander segments
    rsg commander run SEGMENT [--n 1] [--variant N|dev|held_out|random] [--mode training|validation]
                      [--commander sonnet|opus] [--effort low|medium|high] [--escalation opus|off]
                      [--glance advisory|full|off] [--checkin-s 4] [--critic on|off]
                      [--provider claude_code|anthropic] [--budget-usd X] [--background/--foreground]
                      [--out DIR] [--fix-note TEXT] [--dry-run]
    rsg commander cost [--igt-min 60] [--profile lean|default|heavy]
    rsg commander report [--out DIR]
    rsg commander sim [--seed 1] [--steps 120]          # offline: the policy fake Commander on SimBody

``run`` drives the real game (one ``python -m rsg.live run SEGMENT --arbiter commander`` per
attempt, through Terminal when this process lacks the macOS permissions); it is never started by
tests. A usage limit ends the batch ([R11]: no retry loop on the limit).
"""

from __future__ import annotations

import json
import random
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

import typer

commander_app = typer.Typer(add_completion=False, no_args_is_help=True, help="The Commander: Claude writes short verified programs (docs/COMMANDER.md).")

MODELS = {"sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5", "fable": "claude-fable-5-1", "haiku": "claude-haiku-4-5"}


BUDGET_PROFILES: dict[str, dict[str, Any]] = {
    "default": {},
    # the user's Max plan, "do not ration" (2026-10-07): caps only stop runaway loops; shadow $ is reported, not enforced
    "max": {"usd_per_hour": 60.0, "calls_per_hour": {"commander": 150, "escalation": 120, "glance": 400, "critic": 80}, "min_calls": 12},
}


def build_overrides(*, commander: str, effort: str, escalation: str, glance: str, checkin_s: float | None, critic: str, provider: str, budget_usd: float | None, mode: str, budget_profile: str = "default") -> dict[str, Any]:
    """CommanderConfig overrides from the CLI flags (validated by the config model)."""
    o: dict[str, Any] = {"provider": provider, "commander": {"model": MODELS.get(commander, commander), "effort": effort, "timeout_s": 120.0 if commander == "opus" else 60.0}}
    if BUDGET_PROFILES.get(budget_profile):
        o["budget"] = dict(BUDGET_PROFILES[budget_profile])
    o["escalation"] = None if escalation == "off" else {"model": MODELS.get(escalation, escalation), "effort": "medium", "timeout_s": 120.0}
    if glance == "off":
        o["glance"] = None
    else:
        o["checkin"] = {"authority": "full" if glance == "full" else "advisory", "cadence_s": checkin_s}
    if mode == "validation" and glance == "full":
        o["checkin"]["authority"] = "advisory"  # [R3] advisory in VALIDATION until the pause soak passes
    o["critic_cfg"] = {"enabled": critic == "on"}
    if budget_usd is not None:
        o["budget"] = {**o.get("budget", {}), "usd_per_hour": budget_usd, "scale_by_igt": False}
    if mode == "training":
        o["pause_health"] = {"enabled": True, "max_leaks": 2}
    from .config import load_config

    load_config(overrides=o)  # fail fast on a bad flag combination
    return o


def pick_variant(variant: str, segment: str, i: int) -> int | None:
    from .segments import SEGMENTS

    sp = SEGMENTS.get(segment)
    if variant.isdigit():
        return int(variant)
    if sp is None:
        return None
    pool = {"dev": sp.dev, "held_out": sp.held_out}.get(variant) or (*sp.dev, *sp.held_out)
    if variant == "random":
        return random.choice(pool)
    return pool[i % len(pool)]


@commander_app.command("segments")
def segments() -> None:
    """S1..S6: scenarios, kits, exit gates, IGT budgets, dev / held-out variants."""
    from .segments import describe

    for line in describe():
        typer.echo(line)


@commander_app.command("run")
def run(
    segment: str = typer.Argument(..., help="segment id (rsg commander segments)"),
    n: int = typer.Option(1, help="attempts in this batch"),
    variant: str = typer.Option("dev", help="N | dev | held_out | random (dev/held_out cycle through the split)"),
    mode: str = typer.Option("training", help="training (tick freeze, mod input) | validation (Esc / F3+Esc pauses)"),
    commander: str = typer.Option("sonnet", help="sonnet | opus (the default planner)"),
    effort: str = typer.Option("medium", help="low | medium | high (the routine planner's effort; 2026-10-07 default medium)"),
    escalation: str = typer.Option("opus", help="opus | off"),
    glance: str = typer.Option("advisory", help="advisory | full | off"),
    checkin_s: Optional[float] = typer.Option(None, help="periodic glance cadence (A/B arm; default: salience only)"),
    critic: str = typer.Option("on", help="on | off"),
    provider: str = typer.Option("claude_code", help="claude_code (default, the Max login) | anthropic (needs RSG__COMMANDER__API_ENABLED=1 and a key)"),
    budget_usd: Optional[float] = typer.Option(None, help="shadow $ budget per attempt (default: $5 per 60 IGT min, scaled)"),
    budget: str = typer.Option("max", help="max (Max plan, no rationing: high call caps) | default (the spec's caps)"),
    background: bool = typer.Option(True, "--background/--foreground", help="input through the practice mod (default) / OS input"),
    out: Optional[Path] = typer.Option(None, help="evidence root (default <paths.live_dir>/attempts)"),
    fix_note: Optional[str] = typer.Option(None, help="recorded in results.json"),
    operator_log: Optional[Path] = typer.Option(None, help="plain-English progress lines (operator_log.md)"),
    igt_budget: Optional[float] = typer.Option(None, help="override the segment's IGT budget (smokes)"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
    dry_run: bool = typer.Option(False, help="print the per-attempt command lines and exit"),
) -> None:
    """Live segment attempts with the Commander (drives the real game: never run while another session uses it)."""
    from . import segments as _segs  # noqa: F401 - registers S2..S6

    from rsg.live.spec import get_segment

    try:
        spec = get_segment(segment)
    except KeyError as exc:
        typer.echo(f"refused: {exc}")
        raise typer.Exit(2)
    try:
        ov = build_overrides(commander=commander, effort=effort, escalation=escalation, glance=glance, checkin_s=checkin_s, critic=critic, provider=provider, budget_usd=budget_usd, mode=mode, budget_profile=budget)
    except Exception as exc:  # noqa: BLE001
        typer.echo(f"refused: bad flags ({exc})")
        raise typer.Exit(2)
    from rsg.live.__main__ import default_out
    from rsg.live.profile import live_env, live_settings

    settings = live_settings(config)
    root = out or default_out(settings)
    for i in range(n):
        v = pick_variant(variant, segment, i)
        argv = [sys.executable, "-m", "rsg.live", "run", segment, "--arbiter", "commander", "--knowledge", "none", "--mode", mode, "--out", str(root), "--commander-config", json.dumps(ov, separators=(",", ":"))]
        if v is not None:
            argv += ["--variant", str(v)]
        if background:
            argv.append("--background")
        if fix_note:
            argv += ["--fix-note", fix_note]
        if operator_log is not None:
            argv += ["--operator-log", str(operator_log)]
        if igt_budget is not None:
            argv += ["--igt-budget", str(igt_budget)]
        if config is not None:
            argv += ["--config", str(config)]
        if dry_run:
            typer.echo(" ".join(argv[1:]))
            continue
        wall = spec.model_copy(update={"igt_budget_s": igt_budget}).wall_budget() if igt_budget is not None and spec.wall_budget_s is None else spec.wall_budget()
        res = _run_attempt(argv, root, wall, live_env())
        row = _last_json(res.get("stdout", ""))
        outcome = row.get("outcome", "unknown") if row else "unknown"
        typer.echo(f"attempt {i + 1}/{n} variant {v}: {outcome} (igt {row.get('igt_s') if row else '?'}s)")
        if str(outcome).startswith("infra:usage_limit"):
            typer.echo("usage limit reached: batch stopped (no retry loop on the limit)")
            raise typer.Exit(1)


def _run_attempt(argv: list[str], root: Path, wall: float, env: dict[str, str]) -> dict[str, Any]:
    import os

    from rsg.live.macos import permissions
    from rsg.live.terminal import in_terminal, run_in_terminal

    perms = permissions()
    if in_terminal() or (perms.get("screen_recording") and perms.get("accessibility")):
        r = subprocess.run(argv, env=env, capture_output=True, text=True)
        return {"stdout": r.stdout, "stderr": r.stderr, "rc": r.returncode}
    env2 = {k: v for k, v in env.items() if k.startswith("RSG")}
    return run_in_terminal(argv, jobs_dir=root / "jobs", timeout_s=wall + 300.0, env=env2, cwd=Path(os.getcwd()), echo=False)


def _last_json(text: str) -> dict[str, Any] | None:
    t = (text or "").strip()
    i = t.find("{")
    if i < 0:
        return None
    try:
        return json.loads(t[i:])
    except ValueError:
        return None


@commander_app.command("cost")
def cost(igt_min: float = typer.Option(60.0), profile: str = typer.Option("default", help="lean | default | heavy")) -> None:
    """The section 13 cost model at API prices (claude_code bills $0 within plan limits)."""
    from .meter import cost_profile

    typer.echo(json.dumps(cost_profile(igt_min, profile), indent=1))


@commander_app.command("report")
def report(out: Optional[Path] = typer.Option(None), config: Optional[Path] = typer.Option(None)) -> None:
    """Per segment and arm: attempts, passed, infra (excluded), mean shadow $, mean calls."""
    from rsg.live.__main__ import default_out
    from rsg.live.evidence import load_results
    from rsg.live.profile import live_settings

    root = out or default_out(live_settings(config))
    path = root / "results.json"
    if not path.exists():
        typer.echo(f"no results at {path}")
        raise typer.Exit(1)
    data = load_results(path)
    for sid, seg in sorted(data.get("segments", {}).items()):
        rows: dict[str, dict[str, Any]] = {}
        for a in seg.get("attempts", []):
            arm = a.get("arbiter", "?")
            r = rows.setdefault(arm, {"n": 0, "passed": 0, "infra": 0, "usd": 0.0, "calls": 0})
            if str(a.get("outcome", "")).startswith("infra:"):
                r["infra"] += 1
                continue
            r["n"] += 1
            r["passed"] += a.get("outcome") == "passed"
            c = a.get("commander") or {}
            r["usd"] += float(c.get("usd_shadow") or 0.0)
            r["calls"] += sum((c.get("calls_by_role") or {}).values())
        for arm, r in rows.items():
            n = max(1, r["n"])
            flag = " NOT MEASURED (>20% infra)" if r["infra"] > 0.2 * (r["n"] + r["infra"]) else ""
            typer.echo(f"{sid:22s} {arm:10s} {r['passed']}/{r['n']} passed, infra {r['infra']}, shadow ${r['usd'] / n:.2f}/attempt, {r['calls'] / n:.0f} calls/attempt{flag}")


@commander_app.command("replay")
def replay_cmd(
    evidence: Path = typer.Option(..., help="an attempt directory (agent_view.jsonl, decisions.jsonl, frames/)"),
    limit: int = typer.Option(4, help="decision points (failure-enriched first)"),
    role: str = typer.Option("commander", help="commander | escalation | glance"),
    model: Optional[str] = typer.Option(None, help="sonnet | opus | haiku | a model id (default: the role's)"),
    effort: str = typer.Option("low"),
    wire_form: str = typer.Option("compact", help="compact | typed (the A/B arm)"),
    out: Optional[Path] = typer.Option(None, help="where replay.json and the call log go"),
    config: Optional[Path] = typer.Option(None),
) -> None:
    """Offline: re-ask saved decision points (real model calls on the claude_code login; no game)."""
    import asyncio

    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode, TimingTier

    from .config import load_config
    from .replay import replay

    ov: dict[str, Any] = {"wire_form": wire_form}
    if model:
        key = "glance" if role == "glance" else role
        ov[key] = {"model": MODELS.get(model, model), "effort": None if role == "glance" else effort, "timeout_s": 120.0}
    cfg = load_config(overrides=ov)
    from rsg.live.profile import live_settings

    settings = live_settings(config)
    rs = Ruleset.for_mode(RunMode.TRAINING, ProcessRole.TRAINER, tier=TimingTier.PAUSE, run_id="commander-replay")
    res = asyncio.run(replay(evidence, limit=limit, role=role, cfg=cfg, settings=settings, ruleset=rs, out=out))
    typer.echo(json.dumps({k: v for k, v in res.items() if k != "results"}, indent=1, default=str))
    for r in res["results"]:
        typer.echo(json.dumps(r, default=str)[:600])


@commander_app.command("sim")
def sim(seed: int = typer.Option(1), steps: int = typer.Option(120), out: Optional[Path] = typer.Option(None)) -> None:
    """Offline: the deterministic policy Commander drives the full stack on a SimBody world (no model calls)."""
    import asyncio

    from .config import CommanderConfig
    from .simrun import run_sim_commander
    from .testing import FixedCritic, FixedGlance, PolicyCommander

    cfg = CommanderConfig(provider="scripted", escalation=None)
    clients = {"commander": PolicyCommander(), "glance": FixedGlance(), "critic": FixedCritic(), "critic_opus": FixedCritic()}
    r = asyncio.run(run_sim_commander(seed, cfg, clients, max_steps=steps, wall_timeout_s=max(60.0, steps * 1.5), out_dir=out))
    s = r.summary
    typer.echo(json.dumps({"outcome": r.outcome, "steps": r.steps, "igt_s": round(r.igt_s), "wall_s": round(r.wall_s, 1), "phases": r.phases, "milestones": len(r.milestones), "programs": s.get("programs"), "verified": s.get("verified"), "failed": s.get("failed"), "replans": s.get("replans_by_trigger"), "tiers": s.get("arbiter_tiers")}, indent=1, default=str))


__all__ = ["build_overrides", "commander_app", "pick_variant"]
