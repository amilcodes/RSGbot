"""``rsg``: the command line (typer ``app``; ``python -m rsg`` is the same).

    rsg run --tier pause|realtime --mode ruleset|rehearsal|offline --body pixel|state|sim|hybrid
    rsg doctor [--live] [--json]
    rsg ruleset [--tier ...] [--mode ...] [--run-id ...]       prints RULESET.md
    rsg selftest [--calibrate-aim]                            the PixelBody self-test
    rsg lessons <args>                                        python -m rsg.knowledge.promote (REVIEWER process)
    rsg eval <args>                                           python -m rsg.eval (EVALUATOR process)
    rsg sim-campaign --seeds N                                the offline SimBody campaign report
    rsg segment list|run|results|ab                           live practice segments (rsg.live; practice instances only)
    rsg instances status|measure|guard|estimate|set-profile    practice instances side by side (rsg.live.instances)
    rsg bench list|run|report                                 oracle-scored micro-task batches (rsg.live.bench)
    rsg commander segments|run|cost|report|sim                the Commander loop (docs/COMMANDER.md)
    rsg operator pause|resume|status|start|stop|daemon        operator pause (hotkey Ctrl+Alt+Shift+P; K = kill switch)
    rsg settings apply|verify|show --profile practice|ruleset --game-dir DIR   client options.txt profiles (game closed)

Imports are local to each command: importing this module (or ``rsg.runner``) imports no
body, no evaluator and no privileged package, so a ruleset AGENT process can still install
its import guard after the CLI started (a test checks this).
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer

from rsg.core.ruleset import TimingTier

app = typer.Typer(add_completion=False, no_args_is_help=True, help="rsg-agent: Minecraft 1.16.1 RSG under a declared AI ruleset.")

PASSTHROUGH = {"allow_extra_args": True, "ignore_unknown_options": True, "help_option_names": []}


def _settings(config: Optional[Path]):  # noqa: ANN202 - local import keeps the CLI import light
    from rsg.core.config import Settings

    return Settings.load(config)


def _echo(text: str) -> None:
    typer.echo(text)


@app.command()
def run(
    tier: str = typer.Option("pause", help="pause | realtime"),
    mode: str = typer.Option("ruleset", help="ruleset | rehearsal | offline"),
    body: str = typer.Option("pixel", help="pixel | state | sim | hybrid (a ruleset run accepts only pixel)"),
    run_id: Optional[str] = typer.Option(None, help="run id (default: generated)"),
    scenario: Optional[str] = typer.Option(None, help="SimBody scenario reference, e.g. fresh_spawn:3 (offline only)"),
    arbiter: Optional[str] = typer.Option(None, help="coded | random | jev | openjev | llm (default: models.arbiter)"),
    knowledge: str = typer.Option("phase_cards", help="none | phase_cards (B4 knowledge ablation)"),
    max_steps: Optional[int] = typer.Option(None, help="stop after this many decision cycles"),
    world_dir: Optional[Path] = typer.Option(None, help="the run's world folder for the post-run evaluator"),
    no_evaluator: bool = typer.Option(False, "--no-evaluator", help="do not spawn the evaluator processes (rehearsal / offline only)"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """Run one attempt and write events.jsonl, manifest.json, RULESET.md and attempt.json.

    Exit codes: 0 completed (verified, for a ruleset run), 1 ended without completing,
    2 refused (bad options, ruleset policy, failed preflight), 3 completed but the post-run
    verdict is not "verified", 4 NOT_CONFIGURED.
    """
    from pydantic import ValidationError

    from rsg.core.errors import RulesetViolation
    from rsg.core.registry import check_body_allowed
    from rsg.runner.wiring import EXIT_REFUSED, RunOptions, check_cli_body_policy, check_run_options, exit_code_for, resolve_ruleset, run_agent

    if tier not in ("pause", "realtime") or mode not in ("ruleset", "rehearsal", "offline") or body not in ("pixel", "state", "sim", "hybrid"):
        _echo("invalid --tier, --mode or --body (see rsg run --help)")
        raise typer.Exit(EXIT_REFUSED)
    if knowledge not in ("none", "phase_cards", "large_static_kb"):
        _echo(f"invalid --knowledge {knowledge!r} (none | phase_cards)")
        raise typer.Exit(EXIT_REFUSED)
    try:
        check_cli_body_policy(mode, body)  # type: ignore[arg-type]
        opts = RunOptions(
            tier=TimingTier(tier),
            mode=mode,  # type: ignore[arg-type]
            body=body,  # type: ignore[arg-type]
            run_id=run_id,
            scenario=scenario,
            arbiter=arbiter,
            knowledge_mode=knowledge,  # type: ignore[arg-type]
            max_steps=max_steps,
            world_dir=world_dir,
            evaluator=not no_evaluator,
        )
        settings = _settings(config)
        # the same refusals run_agent makes first, here so they never surface as a traceback
        rs = resolve_ruleset(opts, settings)
        check_body_allowed(body, rs)
        check_run_options(opts, rs)
        if run_id is not None:
            from rsg.runner.manifest import RunDirectory

            RunDirectory.for_run(settings.paths.runs_dir, run_id)
        result = asyncio.run(run_agent(opts, settings))
    except (RulesetViolation, ValueError, ValidationError) as exc:
        _echo(f"refused: {exc}")
        raise typer.Exit(EXIT_REFUSED)
    _echo(f"run {result.run_id}: {result.outcome.value} ({result.detail or 'no detail'})")
    _echo(f"artefacts: {result.run_dir}")
    if result.postrun is not None:
        code, verdict = result.postrun
        _echo(f"post-run verdict: {verdict}" + (f" (exit {code})" if code is not None else ""))
    if result.attempt.not_configured:
        _echo("not configured:")
        for nc in result.attempt.not_configured:
            _echo(f"  - {nc}")
    raise typer.Exit(exit_code_for(result))


@app.command()
def doctor(
    live: bool = typer.Option(False, help="grab one frame of the game window"),
    as_json: bool = typer.Option(False, "--json", help="machine-readable output"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """Walk ENABLEMENT and every module's health check."""
    from rsg.runner.doctor import run_doctor, summarise

    report = run_doctor(_settings(config), live=live)
    if as_json:
        _echo(json.dumps([r.model_dump(mode="json") for r in report.all], indent=2))
    else:
        _echo(summarise(report))


@app.command()
def ruleset(
    tier: str = typer.Option("pause", help="pause | realtime"),
    mode: str = typer.Option("ruleset", help="ruleset | rehearsal | offline"),
    run_id: Optional[str] = typer.Option(None, help="run id to declare (default: unassigned)"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """Print the RULESET.md declaration for this configuration."""
    from rsg.core.records import source_tree_hash
    from rsg.core.config import PROJECT_ROOT
    from rsg.runner.wiring import RunOptions, resolve_ruleset

    settings = _settings(config)
    rs = resolve_ruleset(RunOptions(tier=TimingTier(tier), mode=mode, body="pixel" if mode == "ruleset" else "sim", run_id=run_id or "unassigned"), settings)  # type: ignore[arg-type]
    _echo(rs.declaration_markdown(source_hash=source_tree_hash(PROJECT_ROOT), config_hash=settings.config_hash()))


@app.command()
def selftest(
    calibrate_aim: bool = typer.Option(False, "--calibrate-aim", help="measure and store the aim gain"),
    phase: str = typer.Option("auto", help="auto | title | world"),
    machine_id: Optional[str] = typer.Option(None, help="calibration key (default: this machine)"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """The PixelBody self-test against the running 1.16.1 client (pause tier ruleset settings)."""
    from rsg.runner.selftest import run_selftest

    code, text = asyncio.run(run_selftest(_settings(config), calibrate_aim=calibrate_aim, phase=phase, machine_id=machine_id))
    _echo(text)
    raise typer.Exit(code)


@app.command(context_settings=PASSTHROUGH, add_help_option=False)
def lessons(ctx: typer.Context) -> None:
    """Offline lesson review in a REVIEWER process: python -m rsg.knowledge.promote <args>."""
    r = subprocess.run([sys.executable, "-m", "rsg.knowledge.promote", *ctx.args])
    raise typer.Exit(r.returncode)


@app.command(name="eval", context_settings=PASSTHROUGH, add_help_option=False)
def eval_(ctx: typer.Context) -> None:
    """The evaluator in its own EVALUATOR process: python -m rsg.eval during|postrun <args>."""
    r = subprocess.run([sys.executable, "-m", "rsg.eval", *ctx.args])
    raise typer.Exit(r.returncode)


@app.command(name="sim-campaign")
def sim_campaign(
    seeds: int = typer.Option(10, help="number of SimBody seeds"),
    start_seed: int = typer.Option(1, help="first seed"),
    arms: str = typer.Option("none,scripted_llm", help="comma list of strategist arms: none | scripted_llm"),
    skills: str = typer.Option("drivers", help="drivers (upper-stack campaign with SimBody phase drivers) | real (registered skills only)"),
    tier: str = typer.Option("pause", help="pause | realtime"),
    arbiter: str = typer.Option("coded", help="coded | random"),
    max_steps: int = typer.Option(4000, help="decision-cycle limit per run"),
    death_drill: bool = typer.Option(True, help="force one recoverable death in every third seed"),
    think_pauses: bool = typer.Option(False, help="pause tier: strategist calls inside think pauses (between decision cycles)"),
    workers: int = typer.Option(1, help="attempts run in this many separate processes"),
    out: Optional[Path] = typer.Option(None, help="write report.json and REPORT.md here"),
    as_json: bool = typer.Option(False, "--json", help="print the report as JSON"),
) -> None:
    """Offline SimBody campaign: completion rate, IGT and deaths by phase, per strategist arm."""
    from rsg.runner.sim_campaign import CampaignConfig, render_report, run_campaign

    cfg = CampaignConfig(
        seeds=tuple(range(start_seed, start_seed + seeds)),
        arms=tuple(a.strip() for a in arms.split(",") if a.strip()),  # type: ignore[arg-type]
        skills=skills,  # type: ignore[arg-type]
        tier=TimingTier(tier),
        arbiter=arbiter,
        max_steps=max_steps,
        death_drill=death_drill,
        think_in_pause_tier=think_pauses,
    )
    report = asyncio.run(run_campaign(cfg, out_dir=out, workers=max(1, workers)))
    _echo(json.dumps(report.model_dump(mode="json"), indent=2) if as_json else render_report(report))


segment_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Live practice segments on the real 1.16.1 client (rsg-practice instance only).")
app.add_typer(segment_app, name="segment")


@segment_app.command("list")
def segment_list() -> None:
    """The segment catalogue (id, scenario, phase, IGT budget, exit gate)."""
    from rsg.live.spec import CATALOGUE

    for k, s in sorted(CATALOGUE.items()):
        _echo(f"{k:28s} {s.setup.scenario}:v{s.setup.variant:<3d} phase={s.start_phase.value:14s} igt<={s.igt_budget_s:.0f}s  gate: {s.exit_gate.describe()}")


@segment_app.command("run")
def segment_run(
    segment: str = typer.Argument(..., help="segment id (rsg segment list)"),
    arbiter: str = typer.Option("commander", help="commander (default) | direct2 | direct | llm (legacy comparison arm) | coded (fallback as comparison arm) | random"),
    knowledge: Optional[str] = typer.Option(None, help="phase_cards | none (default: models.knowledge_mode, phase_cards: the Claude strategist runs)"),
    strategist_provider: Optional[str] = typer.Option(None, help="claude_code (default) | anthropic | openai | none"),
    picker_model: Optional[str] = typer.Option(None, help="skill picker model (default claude-sonnet-5-5; or claude-opus-5-5)"),
    strategist_model: Optional[str] = typer.Option(None, help="strategist model (default claude-opus-5-5)"),
    vision: Optional[str] = typer.Option(None, help="on | off (default: vision.enabled, on)"),
    variant: Optional[int] = typer.Option(None, help="scenario variant (default: the segment's); with a spawn-anchor set, the anchor index"),
    anchor_set: Optional[str] = typer.Option(None, help="spawn-anchor set (s1_clean | s1_stress | none; default: the segment's, S1 / S1b: s1_clean)"),
    igt_budget: Optional[float] = typer.Option(None, help="IGT seconds for this attempt (default: the segment's)"),
    out: Optional[Path] = typer.Option(None, help="evidence root (default: <paths.live_dir>/attempts); results.json lives there"),
    operator_log: Optional[Path] = typer.Option(None, help="append start/setup/end lines to this operator log"),
    fix_note: Optional[str] = typer.Option(None, help="the fix applied before this attempt (recorded in results.json)"),
    here: bool = typer.Option(False, "--here", help="run in this process even without Screen Recording permission"),
    force: bool = typer.Option(False, help="run even after 3 recorded game crashes for this segment"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
    no_video: bool = typer.Option(False, "--no-video", help="do not record <attempt>/video.mp4 (live.video is ON by default)"),
) -> None:
    """One live attempt: oracle setup, the real stack on the PixelBody (pause tier), oracle scoring.

    Runs through Terminal.app (which holds the macOS permissions) unless this process has them
    or --here is given. Exit codes: 0 passed, 1 not passed, 2 refused, 3 crashed.
    """
    import os

    from rsg.live.__main__ import crash_count, default_out
    from rsg.live.macos import permissions
    from rsg.live.profile import live_env, live_settings
    from rsg.live.spec import get_segment
    from rsg.live.terminal import in_terminal, run_in_terminal

    try:
        spec = get_segment(segment)
    except KeyError as exc:
        _echo(f"refused: {exc}")
        raise typer.Exit(2)
    settings = live_settings(config)
    root = out or default_out(settings)
    if not force and crash_count(root / "results.json", segment) >= 3:
        _echo(f"refused: {segment} already has 3 recorded game crashes (use --force after fixing the cause)")
        raise typer.Exit(2)
    argv = [sys.executable, "-m", "rsg.live", "run", segment, "--arbiter", arbiter, "--out", str(root)]
    for flag, val in (("--knowledge", knowledge), ("--strategist-provider", strategist_provider), ("--picker-model", picker_model), ("--strategist-model", strategist_model), ("--vision", vision), ("--variant", variant), ("--anchor-set", anchor_set), ("--igt-budget", igt_budget), ("--operator-log", operator_log), ("--fix-note", fix_note), ("--config", config)):
        if val is not None:
            argv += [flag, str(val)]
    if no_video:
        argv.append("--no-video")
    perms = permissions()
    if here or in_terminal() or (perms.get("screen_recording") and perms.get("accessibility")):
        r = subprocess.run(argv, env=live_env())
        raise typer.Exit(r.returncode)
    wall = (igt_budget or spec.igt_budget_s) * 6.0 + 60.0 if spec.wall_budget_s is None else spec.wall_budget_s
    env = {k: v for k, v in live_env().items() if k.startswith("RSG") or k in ("RSG_CONFIG",)}
    res = run_in_terminal(argv, jobs_dir=root / "jobs", timeout_s=wall + 300.0, env=env, cwd=Path(os.getcwd()), echo=False)
    if res["stdout"]:
        _echo(res["stdout"].rstrip())
    if res["timed_out"]:
        _echo(f"the Terminal job timed out ({res['job']}); its process was terminated (keys released on SIGTERM)")
        raise typer.Exit(3)
    if res["rc"] not in (0, 1) and res["stderr"]:
        _echo(res["stderr"][-3000:])
    raise typer.Exit(res["rc"] if res["rc"] is not None else 3)


@segment_app.command("results")
def segment_results(
    out: Optional[Path] = typer.Option(None, help="evidence root (default: <paths.live_dir>/attempts)"),
    as_json: bool = typer.Option(False, "--json", help="print results.json"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """Pass statistics per segment and arbiter from results.json."""
    from rsg.live.__main__ import default_out
    from rsg.live.evidence import load_results
    from rsg.live.profile import live_settings

    root = out or default_out(live_settings(config))
    data = load_results(root / "results.json")
    if as_json:
        _echo(json.dumps(data, indent=1))
        return
    for seg, entry in sorted(data.get("segments", {}).items()):
        _echo(f"{seg}: {json.dumps(entry.get('summary', {}))}")
        for a in entry.get("attempts", [])[-5:]:
            _echo(f"  {a.get('attempt_id')} {a.get('arbiter')} {a.get('outcome')} igt={a.get('igt_s')}s rta={a.get('rta_s')}s cause={str(a.get('failure_cause'))[:120]}")


@segment_app.command("ab")
def segment_ab(
    segment: str = typer.Argument(..., help="segment id (rsg segment list)"),
    arms: str = typer.Option("commander,direct", help="comma list, one arm per instance (llm | coded | commander | direct)"),
    instances: str = typer.Option("1,2", help="comma list of practice instances (rsg instances status)"),
    n: int = typer.Option(4, help="rounds; every round runs all arms at once on one variant, instances swap between rounds (even n: balanced)"),
    variants: Optional[str] = typer.Option(None, help="comma list of scenario variants (default: the anchor set's / Commander segment's dev split)"),
    anchor_set: Optional[str] = typer.Option(None, help="spawn-anchor set for every slot (s1_clean | s1_stress | none; default: the segment's, S1 / S1b: s1_clean)"),
    igt_budget: Optional[float] = typer.Option(None, help="IGT seconds per attempt (default: the segment's)"),
    escalation: str = typer.Option("opus", help="top-level model of commander / direct (opus, the default again since DECISIONS 22:35 [models]; fable | off)"),
    commander_config: Optional[str] = typer.Option(None, help="JSON CommanderConfig overrides for both arms (replaces the defaults built from --escalation)"),
    operator_log: Optional[Path] = typer.Option(None, help="plain-English progress lines (default <live>/operator_log.md)"),
    stagger_s: float = typer.Option(5.0, help="seconds between the starts of the slots of one round"),
    dry_run: bool = typer.Option(False, help="print the plan, the preflight and the per-slot commands, start nothing"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """Parallel A/B: one arm per practice instance, concurrently, swapping instances between rounds (rsg.live.parallel).

    Refuses when an instance is missing or not running, when the instances run different settings
    profiles or window sizes, or when the memory guard fails (checked before every round).
    """
    from rsg.commander.cli import build_overrides
    from rsg.live import parallel as par
    from rsg.live.paths import live_paths
    from rsg.live.profile import live_settings
    from rsg.live.spec import get_segment

    try:
        from rsg.commander import segments as _segs  # noqa: F401 - registers S2..S6

        spec = get_segment(segment)
    except KeyError as exc:
        _echo(f"refused: {exc}")
        raise typer.Exit(2)
    arm_list = [x.strip() for x in arms.split(",") if x.strip()]
    inst_list = [int(x) for x in instances.split(",") if x.strip()]
    pool = par.variant_pool(segment, [int(v) for v in variants.split(",")] if variants else None, anchor_set=anchor_set)
    try:
        plan = par.plan_rounds(arm_list, inst_list, n, pool)
        ov = json.loads(commander_config) if commander_config else build_overrides(commander="sonnet", effort="medium", escalation=escalation, glance="advisory", checkin_s=None, critic="on", provider="claude_code", budget_usd=None, mode="training", budget_profile="max")
    except (ValueError, Exception) as exc:  # noqa: BLE001
        _echo(f"refused: {exc}")
        raise typer.Exit(2)
    lp = live_paths(live_settings(config))
    wall = spec.model_copy(update={"igt_budget_s": igt_budget}).wall_budget() if igt_budget is not None and spec.wall_budget_s is None else spec.wall_budget()
    cfg = par.AbConfig(segment=segment, arms=arm_list, instances=inst_list, n=n, variants=pool, wall_s=float(wall), igt_budget=igt_budget, commander_config=ov, operator_log=operator_log or lp.operator_log, stagger_s=stagger_s, anchor_set=anchor_set)
    if dry_run:
        from rsg.practice.instances import resolve_instance

        pf = par.preflight([resolve_instance(i) for i in inst_list])
        _echo(json.dumps({"plan": [[f"{s.arm}@i{s.instance} v{s.variant}" for s in rnd] for rnd in plan], "balanced": par.is_balanced(plan), "preflight": {"ok": pf.ok, "reasons": pf.reasons, "profile": pf.profile, "fb": pf.fb}}, indent=1))
        for s in plan[0]:
            _echo(" ".join(par.slot_argv(s, segment, commander_config={"...": "..."}, igt_budget=igt_budget, results=lp.results, anchor_set=anchor_set)[1:]))
        return
    rec = par.run_ab(cfg, out_dir=lp.ab, results=lp.results, launcher=par.default_launcher(lp.jobs))
    _echo(json.dumps({"ab_id": rec["ab_id"], "stopped": rec.get("stopped"), "summary": rec.get("summary"), "record": rec.get("path")}, indent=1, default=str))
    raise typer.Exit(0 if not rec.get("stopped") or rec.get("rounds") else 2)


instances_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Practice instances side by side: status, measure, memory guard, settings profile (rsg.live.instances).")
app.add_typer(instances_app, name="instances")


def _instances(args: list[str]) -> None:
    from rsg.live.instances import main as instances_main

    raise typer.Exit(instances_main(args))


@instances_app.command("status")
def instances_status(
    as_json: bool = typer.Option(False, "--json"),
    no_query: bool = typer.Option(False, "--no-query", help="do not open the frame sockets (no fps)"),
) -> None:
    """Per instance: profile, render distance, max fps, java pid, RSS, heap flag, fps; system memory; the guard."""
    _instances(["status"] + (["--json"] if as_json else []) + (["--no-query"] if no_query else []))


@instances_app.command("measure")
def instances_measure(
    as_json: bool = typer.Option(False, "--json"),
    no_query: bool = typer.Option(False, "--no-query", help="do not open the frame sockets (no fps)"),
) -> None:
    """Status plus each running game's physical footprint against the per-profile estimate (appends to <live>/night/instances_measure.jsonl)."""
    _instances(["measure"] + (["--json"] if as_json else []) + (["--no-query"] if no_query else []))


@instances_app.command("guard")
def instances_guard(operator_log: Optional[Path] = typer.Option(None, help="log a refusal here")) -> None:
    """Exit 0 when another instance may be started or driven now (memory free >= 20 %, swap free >= 1.5 GB), else 4."""
    _instances(["guard"] + (["--operator-log", str(operator_log)] if operator_log else []))


@instances_app.command("estimate")
def instances_estimate(
    profile: Optional[str] = typer.Option(None, help="practice | practice_lean"),
    xmx: Optional[float] = typer.Option(None, help="heap cap in MB"),
    render_distance: Optional[int] = typer.Option(None),
) -> None:
    """The expected physical footprint of one instance (method in rsg.live.instances)."""
    args = ["estimate"]
    for flag, val in (("--profile", profile), ("--xmx", xmx), ("--render-distance", render_distance)):
        if val is not None:
            args += [flag, str(val)]
    _instances(args)


@instances_app.command("set-profile")
def instances_set_profile(
    profile: str = typer.Option(..., help="practice | practice_lean"),
    instance: Optional[int] = typer.Option(None),
    game_dir: Optional[Path] = typer.Option(None),
    dry_run: bool = typer.Option(False),
) -> None:
    """Write a settings profile into an instance's options.txt (refused while that game runs)."""
    args = ["set-profile", "--profile", profile] + (["--instance", str(instance)] if instance is not None else []) + (["--game-dir", str(game_dir)] if game_dir else []) + (["--dry-run"] if dry_run else [])
    _instances(args)


bench_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Micro-bench: oracle-set-up, oracle-scored micro-task batches on the real client (rsg.live.bench).")
app.add_typer(bench_app, name="bench")


@bench_app.command("list")
def bench_list() -> None:
    """The micro-task catalogue."""
    from rsg.live.bench import main as bench_main

    raise typer.Exit(bench_main(["list"]))


@bench_app.command("report")
def bench_report(
    out: Optional[Path] = typer.Option(None, help="bench root (default: <paths.live_dir>/bench)"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """Rewrite and print dashboard.md from results.jsonl."""
    from rsg.live.bench import main as bench_main

    argv = ["report"] + (["--out", str(out)] if out else []) + (["--config", str(config)] if config else [])
    raise typer.Exit(bench_main(argv))


@bench_app.command("run")
def bench_run(
    task: str = typer.Argument(..., help="task id (rsg bench list), e.g. T1"),
    n: int = typer.Option(10, "--n", help="trials in this batch"),
    executor: str = typer.Option("scripted", help="scripted (the coded skill) | rocket (ROCKET-3 on the target under the crosshair)"),
    variant: Optional[str] = typer.Option(None, help="task variant (T1: random | facing); default: the task's first"),
    version: str = typer.Option("", help="label of the code version / fix under test (dashboard rows group by it)"),
    fix_note: str = typer.Option("", help="free text recorded with every trial"),
    anchors: str = typer.Option("0,1,2,3,4,5,6,7", help="spawn.structureless variants used as anchors"),
    seed: Optional[int] = typer.Option(None),
    vision: Optional[str] = typer.Option(None, help="on | off (default: vision.enabled)"),
    dist: Optional[str] = typer.Option(None, help="tree tasks: target trunk distance band DMIN-DMAX blocks (e.g. 6-15)"),
    woods: Optional[str] = typer.Option(None, help="tree tasks: only these woods, comma-separated (e.g. oak,birch,dark_oak)"),
    out: Optional[Path] = typer.Option(None, help="bench root (default: <paths.live_dir>/bench): results.jsonl, dashboard.md, trials/"),
    operator_log: Optional[Path] = typer.Option(None),
    background: bool = typer.Option(False, "--background", help="play through the practice mod's remote input; frames from the mod's own framebuffer when frame_export is on (capture_path mod), else the window image; never activates the game window (use it while you use the Mac)"),
    mode: str = typer.Option("validation", help="validation | training (TRAINING / TRAINER: oracle tick freeze for think and operator pauses)"),
    think_pause: Optional[str] = typer.Option(None, help="tick_freeze | menu (default: tick_freeze in training, menu otherwise)"),
    arbiter: str = typer.Option("llm", help="llm (default): the Claude skill picker; coded: the comparison arm"),
    tier: str = typer.Option("pause", help="pause (default): the world is frozen while Claude thinks; realtime: no think pauses"),
    wall_budget: Optional[float] = typer.Option(None, help="wall seconds per trial (default: the task's)"),
    here: bool = typer.Option(False, "--here", help="run in this process even without Screen Recording permission"),
    config: Optional[Path] = typer.Option(None, help="rsg.yaml path"),
) -> None:
    """A batch of oracle-scored trials (dispatched through Terminal like ``rsg segment run``)."""
    import os

    from rsg.live.bench import default_out, get_task
    from rsg.live.macos import permissions
    from rsg.live.profile import live_env, live_settings
    from rsg.live.terminal import in_terminal, run_in_terminal

    try:
        t = get_task(task)
    except KeyError as exc:
        _echo(f"refused: {exc}")
        raise typer.Exit(2)
    root = out or default_out(live_settings(config))
    argv = [sys.executable, "-m", "rsg.live.bench", "run", t.id, "--n", str(n), "--executor", executor, "--out", str(root), "--anchors", anchors, "--mode", mode, "--arbiter", arbiter, "--tier", tier]
    if background:
        argv.append("--background")
    for flag, val in (("--think-pause", think_pause), ("--variant", variant), ("--version", version or None), ("--fix-note", fix_note or None), ("--seed", seed), ("--wall-budget", wall_budget), ("--vision", vision), ("--dist", dist), ("--woods", woods), ("--operator-log", operator_log), ("--config", config)):
        if val is not None:
            argv += [flag, str(val)]
    perms = permissions()
    if here or in_terminal() or (perms.get("screen_recording") and perms.get("accessibility")):
        r = subprocess.run(argv, env=live_env())
        raise typer.Exit(r.returncode)
    per_trial = max(180.0, t.igt_budget_s * 5.0 + 60.0) + 120.0
    env = {k: v for k, v in live_env().items() if k.startswith("RSG")}
    res = run_in_terminal(argv, jobs_dir=root / "jobs", timeout_s=n * per_trial + 300.0, env=env, cwd=Path(os.getcwd()), echo=False)
    if res["stdout"]:
        _echo(res["stdout"].rstrip())
    if res["timed_out"]:
        _echo(f"the Terminal job timed out ({res['job']}); its process was terminated (keys released on SIGTERM)")
        raise typer.Exit(3)
    if res["rc"] not in (0, 1) and res["stderr"]:
        _echo(res["stderr"][-3000:])
    raise typer.Exit(res["rc"] if res["rc"] is not None else 3)


@app.command(name="settings", context_settings=PASSTHROUGH, add_help_option=False)
def settings_(ctx: typer.Context) -> None:
    """Client settings profiles: apply|verify|show --profile practice|ruleset [--game-dir DIR], rekey-aim.

    ``apply`` writes options.txt only while the game is closed (old file backed up).
    """
    from rsg.runner.client_settings import main as settings_main

    raise typer.Exit(settings_main(list(ctx.args)))


from rsg.commander.cli import commander_app  # noqa: E402 - imports only typer at module level

app.add_typer(commander_app, name="commander")

operator_app = typer.Typer(add_completion=False, no_args_is_help=True, help="Operator pause: Ctrl+Alt+Shift+P pauses / resumes the agent (K is the kill switch).")
app.add_typer(operator_app, name="operator")


def _operator_status() -> dict:
    from rsg.shell.operator_daemon import running_daemon_pid
    from rsg.shell.operator_pause import OperatorPause, SessionHeartbeat, pause_path

    from rsg.shell.operator_pause import heartbeat_paths

    st = OperatorPause().read()
    hb = SessionHeartbeat()
    others = {p.name: SessionHeartbeat(p).read() for p in heartbeat_paths()[1:]}  # practice instances N >= 2 (agent_session.i<N>.json)
    return {"paused": st.paused, "state": st.as_dict(), "file": str(pause_path()), "agent_session_active": hb.active(), "heartbeat": hb.read(), "instance_heartbeats": others, "daemon_pid": running_daemon_pid()}


@operator_app.command("pause")
def operator_pause() -> None:
    """Pause the agent now (input released and blocked, world frozen where possible)."""
    from rsg.shell.operator_pause import OperatorPause

    OperatorPause().set_paused("cli", by="rsg operator pause")
    _echo(json.dumps(_operator_status(), indent=1, default=str))


@operator_app.command("resume")
def operator_resume() -> None:
    """Resume: the run re-activates Minecraft, re-primes the mouse, re-captures and continues."""
    from rsg.shell.operator_pause import OperatorPause

    OperatorPause().clear(by="rsg operator resume")
    _echo(json.dumps(_operator_status(), indent=1, default=str))


@operator_app.command("status")
def operator_status() -> None:
    """The pause flag, the agent session heartbeat and the hotkey daemon."""
    _echo(json.dumps(_operator_status(), indent=1, default=str))


@operator_app.command("daemon")
def operator_daemon(
    no_auto_pause: bool = typer.Option(False, "--no-auto-pause", help="hotkey only (no pause on real input)"),
) -> None:
    """Run the hotkey / auto-pause daemon in THIS process (it needs Input Monitoring: run it in Terminal)."""
    from rsg.shell.operator_daemon import main as daemon_main

    raise typer.Exit(daemon_main(["--no-auto-pause"] if no_auto_pause else []))


@operator_app.command("start")
def operator_start(
    no_auto_pause: bool = typer.Option(False, "--no-auto-pause", help="hotkey only (no pause on real input)"),
) -> None:
    """Start the daemon inside Terminal.app (which holds Input Monitoring), in the background (open -g)."""
    import os
    import shlex

    from rsg.shell.operator_daemon import running_daemon_pid
    from rsg.shell.operator_pause import STATE_DIR_ENV, state_dir

    pid = running_daemon_pid()
    if pid is not None:
        _echo(json.dumps({"ok": True, "already_running": pid}))
        return
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    script = d / "operator_daemon.command"
    env = f"export {STATE_DIR_ENV}={shlex.quote(str(d))}\n" if os.environ.get(STATE_DIR_ENV) else ""
    argv = [sys.executable, "-m", "rsg.shell.operator_daemon"] + (["--no-auto-pause"] if no_auto_pause else [])
    script.write_text(f"#!/bin/zsh\n{env}cd {shlex.quote(str(Path(__file__).resolve().parents[1]))}\nexec {' '.join(shlex.quote(a) for a in argv)}\n")
    script.chmod(0o700)
    subprocess.run(["open", "-g", "-a", "Terminal", str(script)], check=True)
    _echo(json.dumps({"ok": True, "started": str(script), "note": "a Terminal window runs the daemon; close it or `rsg operator stop` to end it"}))


@operator_app.command("stop")
def operator_stop() -> None:
    """Stop the running daemon (SIGTERM to the pid holding its lock)."""
    import os
    import signal

    from rsg.shell.operator_daemon import running_daemon_pid

    pid = running_daemon_pid()
    if pid is None:
        _echo(json.dumps({"ok": True, "running": False}))
        return
    os.kill(pid, signal.SIGTERM)
    _echo(json.dumps({"ok": True, "stopped": pid}))


def main() -> None:  # pragma: no cover - console script shim
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
