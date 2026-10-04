"""The evaluator as separate OS processes: ``python -m rsg.eval during|postrun``.

``during`` (EVALUATOR role, ``RULESET_*`` mode) runs beside the agent:

1. installs its own ruleset and the evaluator process guards (agent internals are
   unimportable; the agent's run-log directory, which is mandatory, is unreadable). What
   was installed is written into the sink so verify-run can show the isolation;
2. samples State Output, optionally starts OBS, appends everything to the write-only sink;
3. stops when the runner creates the stop file (or after ``--max-seconds``), reads the
   SpeedRunIGT record and writes the :class:`~rsg.eval.evaluator.EvaluatorReport`.

``postrun`` (EVALUATOR role, ``EVAL_POSTRUN`` mode) starts after the run terminated. The
run it verifies is the one named on its own command line (``--run-id``), never the one
the agent's files name. It reads the agent's artefacts, verifies the evaluator sink's
hash chain, reads the world files, runs verify-run and appends the verdict and the
evaluated attempt record (seed and official IGT filled) to the sink. A sink that fails
verification is never appended to: the verdict goes to ``postrun.jsonl`` beside it.

Exit codes of ``postrun``: 0 verified, 1 rejected, 2 unverifiable (evidence missing),
3 evaluator sink tampered, 4 evaluator error. ``during`` exits 0, or 4 on an error.

Runner order (M22): spawn ``during`` before the agent's first tick; at ``run_ended``
create the stop file and wait for ``during`` to exit; then save and quit the world (the
one ``leave_game`` verify-run allows); then run ``postrun``. Results go to the sink only;
nothing is printed.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path
from typing import Callable, Sequence

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.guards import install_process_guards
from rsg.core.records import AttemptRecord, source_tree_hash
from rsg.core.ruleset import Channel, ProcessRole, ResetRegime, Ruleset, RunMode, TimingTier, install_ruleset

from .errors import SinkTampered, WorldFileError
from .evaluator import (
    POSTRUN_FILE,
    SINK_FILE,
    EvaluatorReport,
    EvaluatorSession,
    SinkReader,
    SpeedRunIgtRecordReader,
    VideoProbe,
    WriteOnlyResultSink,
    evaluator_report_from_sink,
)
from .logs import RunArtifactReader
from .oracle import WorldFileOracle
from .verify_run import VerifyInputs, VerifyPolicy, VerifyReport, parse_utc, apply_verification, verify_run


UNASSIGNED_RUN_ID = Ruleset.model_fields["run_id"].default
EXIT_VERIFIED, EXIT_REJECTED, EXIT_UNVERIFIABLE, EXIT_SINK_TAMPERED, EXIT_ERROR = 0, 1, 2, 3, 4


def evaluator_ruleset(run_id: str, tier: TimingTier, regime: ResetRegime = ResetRegime.NO_RESET) -> Ruleset:
    """The during-run EVALUATOR ruleset paired with an agent's ruleset run."""
    return Ruleset.ruleset_run(tier, run_id=run_id, reset_regime=regime, role=ProcessRole.EVALUATOR)


def postrun_ruleset(run_id: str) -> Ruleset:
    return Ruleset.for_mode(RunMode.EVAL_POSTRUN, ProcessRole.EVALUATOR, run_id=run_id)


async def run_during(
    session: EvaluatorSession,
    *,
    stop: Callable[[], bool],
    poll_s: float = 0.5,
    max_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> EvaluatorReport:
    """The evaluator's main loop (testable without a subprocess)."""
    session.start()
    await session.start_video()
    t0 = clock()
    reason = "stop_requested"
    while not stop():
        session.poll()
        if max_seconds is not None and clock() - t0 >= max_seconds:
            reason = "max_seconds"
            break
        await asyncio.sleep(poll_s)
    session.poll()
    return await session.finalize(reason)


class PostRunResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    report: VerifyReport
    attempt: AttemptRecord | None
    sink_problems: tuple[str, ...] = ()
    unavailable: dict[str, str] = Field(default_factory=dict)
    verdict_file: str | None = None  # where the verdict was appended (None: not written)

    @property
    def sink_tampered(self) -> bool:
        return bool(self.sink_problems)


async def evaluate_postrun(
    settings: Settings,
    ruleset: Ruleset,
    *,
    run_dir: Path | str,
    world_dir: Path | str | None,
    previous_seeds: frozenset[str] = frozenset(),
    source_root: Path | str | None = None,
    expected_config_hash: str | None = None,
    declaration_path: Path | str | None = None,
    policy: VerifyPolicy | None = None,
    write_sink: bool = True,
) -> PostRunResult:
    """Verify one terminated run from every independent source available (EVAL_POSTRUN).

    The run is ``ruleset.run_id`` (the evaluator's own command line). The agent's
    manifest and attempt record must name the same run, or verify-run rejects it.
    """
    if ruleset.mode is not RunMode.EVAL_POSTRUN or ruleset.role is not ProcessRole.EVALUATOR:
        raise RulesetViolation("post-run evaluation needs the EVALUATOR role in EVAL_POSTRUN")
    if not ruleset.run_id or ruleset.run_id == UNASSIGNED_RUN_ID:
        raise RulesetViolation("post-run evaluation needs the run id it verifies (postrun_ruleset(run_id))")
    run_id = ruleset.run_id
    unavailable: dict[str, str] = {}
    artifacts = RunArtifactReader(run_dir, ruleset.require(Channel.RUN_LOG_READ))
    manifest = attempt = None
    events = None
    log_problems: list[str] = []
    try:
        manifest = artifacts.manifest()
    except (WorldFileError, ValueError) as exc:
        unavailable["manifest"] = str(exc)
    try:
        attempt = artifacts.attempt()
    except (WorldFileError, ValueError) as exc:
        unavailable["attempt"] = str(exc)
    try:
        evs, log_problems = artifacts.event_log()
        events = tuple(evs)
    except WorldFileError as exc:
        unavailable["event_log"] = str(exc)

    sink_problems: tuple[str, ...] | None = None
    ev_report: EvaluatorReport | None = None
    sink_reader = SinkReader(settings.paths.eval_sink_dir, run_id, ruleset.require(Channel.RUN_LOG_READ))
    ok, probs = sink_reader.verify()
    if sink_reader.path.is_file():
        problems = list(probs)
        if ok:
            records = sink_reader.read()
            started = [r for r in records if r.kind == "evaluator_started"]
            if not started:
                problems.append("sink has no evaluator_started record")
            elif any(r.payload.get("run_id") != run_id for r in started):
                problems.append(f"evaluator_started names {sorted({str(r.payload.get('run_id')) for r in started})}, not {run_id!r}")
            if not problems:
                ev_report = evaluator_report_from_sink(records)
        sink_problems = tuple(problems)
        if ev_report is None:
            unavailable["evaluator_report"] = "sink failed verification" if problems else "no evaluator_report in the sink"
    else:
        unavailable["evaluator_sink"] = f"no sink at {sink_reader.path}"

    world = player = advancements = stats = None
    if world_dir is not None:
        oracle = WorldFileOracle(world_dir, ruleset.require(Channel.WORLD_FILES), ruleset.require(Channel.SEED))
        for name in ("world", "player", "advancements", "stats"):
            try:
                value = await getattr(oracle, name)()
            except (WorldFileError, ValueError, OSError) as exc:
                unavailable[f"world.{name}"] = str(exc)
                continue
            if name == "world":
                world = value
            elif name == "player":
                player = value
            elif name == "advancements":
                advancements = value
            else:
                stats = value
    else:
        unavailable["world_files"] = "no world directory given"

    igt_record = ev_report.igt_record if ev_report is not None else None
    if igt_record is None:
        try:
            reader = SpeedRunIgtRecordReader.from_settings(settings, ruleset.require(Channel.SPEEDRUN_IGT_RECORD))
            created = parse_utc(manifest.created_utc) if manifest is not None else None
            igt_record = reader.latest(modified_after=created.timestamp() if created else None)
        except NotConfigured as exc:
            unavailable["speedrunigt"] = str(exc)

    video = None
    probe = VideoProbe(ruleset.require(Channel.VIDEO_RECORD))
    candidate: Path | None = None
    if ev_report is not None and ev_report.video is not None and ev_report.video.output_path:
        candidate = Path(ev_report.video.output_path)
    elif settings.eval.video_dir is not None:
        candidate = VideoProbe.find_recording(settings.eval.video_dir, run_id)
    if candidate is not None:
        video = probe.probe(candidate)
    if video is None:
        unavailable["video"] = "no decodable recording" if candidate else "no recording configured"

    declaration = None
    if declaration_path is not None and Path(declaration_path).is_file():
        declaration = Path(declaration_path).read_text(encoding="utf-8")

    inputs = VerifyInputs(
        manifest=manifest,
        attempt=attempt,
        events=events,
        event_log_problems=tuple(log_problems),
        world=world,
        player=player,
        advancements=advancements,
        stats=stats,
        evaluator_report=ev_report,
        igt_record=igt_record,
        sink_chain_problems=sink_problems,
        video=video,
        expected_source_hash=source_tree_hash(source_root) if source_root is not None else None,
        expected_config_hash=expected_config_hash,
        declaration_markdown=declaration,
        previous_seeds=previous_seeds,
        expected_run_id=run_id,
        agent_run_log_dir=str(run_dir),
    )
    report = verify_run(inputs, policy)
    evaluated = None
    if attempt is not None:
        paused = ev_report.timeline.paused_seconds if ev_report is not None and ev_report.timeline is not None else None
        evaluated = apply_verification(attempt, report, igt_record=igt_record, paused_seconds=paused)
    verdict_file = None
    if write_sink:
        # a tampered sink is evidence: never append to it; the verdict starts its own chain
        file_name = POSTRUN_FILE if sink_problems else SINK_FILE
        sink = WriteOnlyResultSink(settings.paths.eval_sink_dir, run_id, ruleset.require(Channel.RESULT_SINK_WRITE), file_name=file_name)
        sink.append("postrun_verification", report)
        if evaluated is not None:
            sink.append("evaluated_attempt", evaluated)
        verdict_file = str(sink.path)
    return PostRunResult(report=report, attempt=evaluated, sink_problems=tuple(sink_problems or ()), unavailable=unavailable, verdict_file=verdict_file)


# --- command line -----------------------------------------------------------------------------------------


def evaluator_command(run_id: str, tier: TimingTier, stop_file: Path | str, *, agent_run_log_dir: Path | str, poll_s: float = 0.5, regime: ResetRegime = ResetRegime.NO_RESET) -> list[str]:
    """The during-run evaluator. ``agent_run_log_dir`` is mandatory: it is made unreadable to the evaluator."""
    if agent_run_log_dir is None or not str(agent_run_log_dir):
        raise RulesetViolation("the during-run evaluator needs the agent's run-log directory to guard")
    return [
        sys.executable, "-m", "rsg.eval", "during",
        "--run-id", run_id, "--tier", tier.value, "--regime", regime.value,
        "--stop-file", str(stop_file), "--poll-s", str(poll_s),
        "--agent-run-log-dir", str(agent_run_log_dir),
    ]


def postrun_command(
    run_id: str,
    run_dir: Path | str,
    world_dir: Path | str,
    *,
    source_root: Path | str | None = None,
    previous_seeds_file: Path | str | None = None,
    config_hash: str | None = None,
    declaration: Path | str | None = None,
) -> list[str]:
    """The post-run evaluator. Without ``config_hash`` / ``declaration`` the run stays unverifiable."""
    cmd = [sys.executable, "-m", "rsg.eval", "postrun", "--run-id", run_id, "--run-dir", str(run_dir), "--world-dir", str(world_dir)]
    if source_root is not None:
        cmd += ["--source-root", str(source_root)]
    if previous_seeds_file is not None:
        cmd += ["--previous-seeds", str(previous_seeds_file)]
    if config_hash is not None:
        cmd += ["--config-hash", config_hash]
    if declaration is not None:
        cmd += ["--declaration", str(declaration)]
    return cmd


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m rsg.eval", description="rsg-agent evaluator process")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("during", help="EVALUATOR beside a ruleset run")
    d.add_argument("--run-id", required=True)
    d.add_argument("--tier", choices=[t.value for t in TimingTier], default=TimingTier.PAUSE.value)
    d.add_argument("--regime", choices=[r.value for r in ResetRegime], default=ResetRegime.NO_RESET.value)
    d.add_argument("--stop-file", required=True)
    d.add_argument("--agent-run-log-dir", required=True, help="the agent's run-log directory (made unreadable to this process)")
    d.add_argument("--poll-s", type=float, default=0.5)
    d.add_argument("--max-seconds", type=float)
    d.add_argument("--config")
    q = sub.add_parser("postrun", help="EVAL_POSTRUN verification of a terminated run")
    q.add_argument("--run-id", required=True)
    q.add_argument("--run-dir", required=True)
    q.add_argument("--world-dir")
    q.add_argument("--source-root")
    q.add_argument("--previous-seeds", help="file with one seed per line (seeds already played in the campaign)")
    q.add_argument("--declaration", help="the RULESET.md published with this attempt (or its campaign)")
    q.add_argument("--config-hash", help="Settings.config_hash() of the agent's configuration, computed by the runner")
    q.add_argument("--config")
    return p


def _during(args: argparse.Namespace) -> int:
    settings = Settings.load(args.config)
    if not args.agent_run_log_dir:
        raise RulesetViolation("the during-run evaluator needs --agent-run-log-dir")
    ruleset = evaluator_ruleset(args.run_id, TimingTier(args.tier), ResetRegime(args.regime))
    install_ruleset(ruleset)
    guards = install_process_guards(ruleset, agent_run_log_dir=args.agent_run_log_dir)
    session = EvaluatorSession.from_settings(settings, ruleset, args.run_id, guards=guards)
    stop_file = Path(args.stop_file)
    asyncio.run(run_during(session, stop=stop_file.exists, poll_s=args.poll_s, max_seconds=args.max_seconds))
    return EXIT_VERIFIED


def _postrun(args: argparse.Namespace) -> int:
    settings = Settings.load(args.config)
    ruleset = postrun_ruleset(args.run_id)
    install_ruleset(ruleset)
    seeds: frozenset[str] = frozenset()
    if args.previous_seeds:
        seeds = frozenset(s.strip() for s in Path(args.previous_seeds).read_text(encoding="utf-8").splitlines() if s.strip())
    try:
        result = asyncio.run(
            evaluate_postrun(
                settings,
                ruleset,
                run_dir=args.run_dir,
                world_dir=args.world_dir,
                previous_seeds=seeds,
                source_root=args.source_root,
                expected_config_hash=args.config_hash,
                declaration_path=args.declaration,
            )
        )
    except SinkTampered:
        return EXIT_SINK_TAMPERED
    if result.sink_tampered:
        return EXIT_SINK_TAMPERED
    return {True: EXIT_VERIFIED, None: EXIT_UNVERIFIABLE, False: EXIT_REJECTED}[result.report.verified]


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point; see the module docstring for the exit codes."""
    args = _parser().parse_args(argv)
    try:
        return _during(args) if args.cmd == "during" else _postrun(args)
    except Exception as exc:  # never let an evaluator crash read as "rejected" (exit 1)
        print(f"rsg.eval {args.cmd}: {type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_ERROR


__all__ = [
    "EXIT_ERROR",
    "EXIT_REJECTED",
    "EXIT_SINK_TAMPERED",
    "EXIT_UNVERIFIABLE",
    "EXIT_VERIFIED",
    "PostRunResult",
    "evaluate_postrun",
    "evaluator_command",
    "evaluator_ruleset",
    "main",
    "postrun_command",
    "postrun_ruleset",
    "run_during",
]

