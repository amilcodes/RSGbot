"""``python -m rsg.practice``: detection, the ruleset sentinel and a connection doctor.

    detect   --game-dir DIR [--world W] [--title T] [--json]   exit 0 clean, 3 mod found, 2 usage
    sentinel create|remove --game-dir DIR --run-id ID          the ruleset hard-stop lock file
    doctor   [--mode validation|teacher|training] [--port N] [--game-dir DIR] [--json]
             connects with a STATE_FULL token of that mode, prints the hello, the gates and the
             ops this mod build lacks; exit 0 ok, 4 not configured, 5 unavailable

The doctor installs a non-ruleset ruleset for its own process (it is a privileged client).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Mapping, Sequence

from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset

from . import detect
from .client import PracticeOracleClient
from .config import PracticeClientConfig
from .errors import PracticeOracleError
from .protocol import OP_TABLE, GateLevel

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_NOT_CONFIGURED = 4
EXIT_UNAVAILABLE = 5

MODES: dict[str, tuple[RunMode, ProcessRole]] = {
    "validation": (RunMode.VALIDATION, ProcessRole.VALIDATOR),
    "teacher": (RunMode.TEACHER, ProcessRole.TEACHER),
    "training": (RunMode.TRAINING, ProcessRole.TRAINER),
}


async def run_doctor(client: PracticeOracleClient) -> dict[str, Any]:
    """Connect, read ``status`` and compare the mod's op table with PROTOCOL.md's."""
    hello = await client.connect()
    try:
        status = await client.status()
    finally:
        await client.close()
    declared = {name for name, spec in OP_TABLE.items() if spec.level is not GateLevel.SESSION}
    return {
        "session": hello.session,
        "mod_version": hello.mod_version,
        "minecraft_version": hello.minecraft_version,
        "protocol": hello.protocol,
        "world_loaded": hello.world_loaded,
        "gates": hello.gate.model_dump(),
        "missing_ops": sorted(declared - set(hello.ops)),
        "extra_ops": sorted(set(hello.ops) - declared),
        "status": status,
    }


def _doctor(args: argparse.Namespace, env: Mapping[str, str] | None) -> int:
    mode, role = MODES[args.mode]
    rs = install_ruleset(Ruleset.for_mode(mode, role, run_id="practice-doctor"))
    overrides: dict[str, Any] = {}
    if args.port is not None:
        overrides["port"] = args.port
    if args.game_dir is not None:
        overrides["game_dir"] = args.game_dir
    try:
        cfg = PracticeClientConfig.from_settings(None, env=env, **overrides)
        client = PracticeOracleClient(rs.require(Channel.MINEFLAYER_STATE_FULL), config=cfg, env=env)
        report = asyncio.run(run_doctor(client))
    except NotConfigured as exc:
        print(f"not configured: {exc}", file=sys.stderr)
        return EXIT_NOT_CONFIGURED
    except PracticeOracleError as exc:
        print(f"unavailable: {exc}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    if args.json:
        print(json.dumps(report, indent=2, default=str))
    else:
        print(f"session {report['session']}: rsg-practice {report['mod_version']} on Minecraft {report['minecraft_version']} (protocol {report['protocol']})")
        print(f"gates: {report['gates']}  world loaded: {report['world_loaded']}")
        if report["missing_ops"]:
            print(f"ops this build lacks: {', '.join(report['missing_ops'])}")
    return EXIT_OK


def _sentinel(args: argparse.Namespace) -> int:
    s = detect.RulesetSentinel(args.game_dir, args.run_id)
    if args.action == "create":
        try:
            print(s.create())
        except RulesetViolation as exc:
            print(str(exc), file=sys.stderr)
            return EXIT_USAGE
        return EXIT_OK
    path = s.path
    if not path.exists():
        return EXIT_OK
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        doc = None
    if not isinstance(doc, dict) or doc.get("run_id") != args.run_id:
        print(f"{path} belongs to another run ({doc.get('run_id') if isinstance(doc, dict) else 'unreadable'}); not removed", file=sys.stderr)
        return EXIT_USAGE
    path.unlink()
    return EXIT_OK


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    argv = list(argv) if argv is not None else sys.argv[1:]
    if argv and argv[0] == "detect":
        return detect.main(argv[1:])
    ap = argparse.ArgumentParser(prog="python -m rsg.practice")
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("sentinel", help="create or remove the ruleset sentinel lock file")
    s.add_argument("action", choices=["create", "remove"])
    s.add_argument("--game-dir", type=Path, required=True)
    s.add_argument("--run-id", required=True)
    d = sub.add_parser("doctor", help="connect to the practice oracle and report")
    d.add_argument("--mode", choices=sorted(MODES), default="validation")
    d.add_argument("--port", type=int)
    d.add_argument("--game-dir", type=Path)
    d.add_argument("--json", action="store_true")
    sub.add_parser("detect", help="scan a game directory for the rsg-practice mod (see detect --help)")
    try:
        args = ap.parse_args(argv)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code else EXIT_OK
    if args.cmd == "sentinel":
        return _sentinel(args)
    if args.cmd == "doctor":
        return _doctor(args, env)
    ap.print_usage(sys.stderr)
    return EXIT_USAGE


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
