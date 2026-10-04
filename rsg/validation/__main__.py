"""``python -m rsg.validation`` -- the validation world's command line (VALIDATION role).

Commands::

    list                         the 21 scenarios: facts, required capabilities, sample targets
    plan V03                     what a scenario measures and how (JSON)
    status                       recorded vs effective status of every validation fact
    lint                         check data/validation_results/ against the fact base
    evaluate V03 RUN.json...     apply the pass criterion to stored runs (--write for overlays)
    ingest DIR                   evaluate rsg-practice validation-result@1 files under DIR
    run V03 [--runs N]           run a scenario live on the RCON driver (needs the local server)

``evaluate``, ``ingest`` and ``run`` install the VALIDATION / VALIDATOR ruleset in this process;
overlays are written only with ``--write``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Sequence

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.events import EventBus, JsonlSink
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset

from .overlays import lint_overlays, status_table
from .results import ScenarioRun
from .scenarios import load_scenarios
from .spec import ValidationCatalog


def _out(text: str) -> None:
    sys.stdout.write(text + "\n")


def _facts(settings: Settings):  # type: ignore[no-untyped-def]
    from rsg.knowledge.facts import load_fact_base

    return load_fact_base(settings)


def _harness(settings: Settings, *, write: bool, live: bool, with_bridge: bool = False, with_server: bool = False):  # type: ignore[no-untyped-def]
    from .driver import OfflineDriver
    from .harness import build_validation_harness

    rs = install_ruleset(Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR))
    chans = [Channel.RCON, Channel.COMMANDS]
    if write:
        chans.append(Channel.FACT_WRITE)
    if with_bridge:
        chans += [Channel.MINEFLAYER_STATE_LOS, Channel.INPUT_PROTOCOL, Channel.MINEFLAYER_STATE_FULL]
    tokens = [rs.require(c) for c in chans]
    bus = EventBus(run_id="validation")
    driver = None if live else OfflineDriver()
    harness = build_validation_harness(settings, rs, bus, *tokens, driver=driver, with_bridge=with_bridge, with_server=with_server)
    bus.add_sink(JsonlSink(Path(settings.paths.runs_dir) / "validation" / "events.jsonl"))
    return harness


def _report(rep) -> None:  # type: ignore[no-untyped-def]
    _out(f"{rep.validation_id} {rep.status}: {rep.detail or ''}".rstrip())
    if rep.verdict is not None:
        for f in rep.verdict.facts:
            _out(f"  {f.fact_id}: {f.decision.value} value={f.measured_value!r} ({f.reason})")
        _out(f"  pass criterion met: {rep.verdict.passed}")
    if rep.overlay_path:
        _out(f"  overlay: {rep.overlay_path}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rsg.validation", description="Validation world (VALIDATION role)")
    parser.add_argument("--config", default=None, help="rsg.yaml path (default: RSG_CONFIG or ./rsg.yaml)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_plan = sub.add_parser("plan")
    p_plan.add_argument("scenario")
    sub.add_parser("status")
    sub.add_parser("lint")
    p_eval = sub.add_parser("evaluate")
    p_eval.add_argument("scenario")
    p_eval.add_argument("runs", nargs="+")
    p_eval.add_argument("--write", action="store_true")
    p_ing = sub.add_parser("ingest")
    p_ing.add_argument("directory")
    p_ing.add_argument("--write", action="store_true")
    p_run = sub.add_parser("run")
    p_run.add_argument("scenario")
    p_run.add_argument("--runs", type=int, default=None)
    p_run.add_argument("--write", action="store_true")
    p_run.add_argument("--with-bridge", action="store_true")
    p_run.add_argument("--with-server", action="store_true")
    args = parser.parse_args(argv)
    settings = Settings.load(args.config)
    catalog = ValidationCatalog.load()

    if args.cmd == "list":
        for vid, sc in load_scenarios(catalog).items():
            _out(f"{vid} {sc.experiment}: {sc.spec.title} | facts {', '.join(sc.fact_ids)} | needs {', '.join(sorted(c.value for c in sc.requires))} | target {sc.spec.test.sample_size}")
        return 0
    if args.cmd == "plan":
        sc = load_scenarios(catalog)[catalog.get(args.scenario).id]
        _out(json.dumps(sc.plan(), indent=2, default=str))
        return 0
    if args.cmd == "status":
        for row in status_table(_facts(settings), catalog, settings.paths.validation_results_dir):
            flag = " (conservative)" if row.used_conservative else ""
            _out(f"{row.validation_id} {row.fact_id}: recorded {row.recorded_status}, effective {row.effective_status}, in use {row.value_in_use!r}{flag}")
        return 0
    if args.cmd == "lint":
        problems = lint_overlays(settings.paths.validation_results_dir, _facts(settings), catalog)
        for p in problems:
            _out(f"PROBLEM {p}")
        _out(f"{len(problems)} problems")
        return 1 if problems else 0
    try:
        if args.cmd == "evaluate":
            h = _harness(settings, write=args.write, live=False)
            runs = [ScenarioRun.load(p) for p in args.runs]
            _report(h.evaluate(args.scenario, runs, run_files=list(args.runs), write=args.write))
            return 0
        if args.cmd == "ingest":
            h = _harness(settings, write=args.write, live=False)
            for rep in h.ingest_practice_results(args.directory, write=args.write):
                _report(rep)
            return 0
        if args.cmd == "run":
            h = _harness(settings, write=args.write, live=True, with_bridge=args.with_bridge, with_server=args.with_server)

            async def go():  # type: ignore[no-untyped-def]
                await h.driver.start()
                try:
                    return await h.run(args.scenario, runs=args.runs, write=args.write)
                finally:
                    await h.driver.stop()

            _report(asyncio.run(go()))
            return 0
    except NotConfigured as exc:
        _out(f"NOT CONFIGURED: {exc}")
        return 2
    return 1


if __name__ == "__main__":  # pragma: no cover - CLI shim
    raise SystemExit(main())
