"""``python -m rsg.practice.oracle_cli``: ad-hoc queries of the rsg-practice oracle (loopback TCP; any
process, no Terminal or macOS permission needed). The package home of the lost ``ops/oracle.py``.

    hello                         handshake: versions, gates, world loaded, ops this build lacks
    status                        the mod's ``status``
    player [--no-inv]             state.player (pos, yaw/pitch, health, food, inventory ...)
    world                         state.world
    snapshot                      state.snapshot (player, world, nearby entities, tick)
    tick                          tick.status (TRAINING only)
    stopcheck [--unfreeze]        tick.status + status: is the game frozen / paused / in a world?
                                  ``--unfreeze`` sends tick.unfreeze when frozen (not while the operator pause is on)
    wait [--timeout S]            poll until the oracle accepts a connection (after a relaunch)
    cmd "/time set day"           world.command (a mutation; refused while the operator pause is on)
    call OP ['{json args}']       any op of PROTOCOL.md. Mutating ops need ``--mutate``; remote-input ops
                                  (input.*) need ``--input`` (only the live driver sends game input).
                                  ``input.release_all`` / ``input.disengage`` are always allowed.

Common options: ``--mode training|validation`` (default training: TRAINING / TRAINER, the tick channel
is minted through TrainingMode), ``--port N``, ``--game-dir DIR`` (default: the practice instance),
``--operator-log FILE`` (mutations append one line there). Output: one JSON object. Exit: 0 ok,
2 refused / usage, 4 not configured, 5 unavailable.

The client reads its token from the mod's config (or ``RSG_PRACTICE_TOKEN``); it is never printed.
The oracle scores and sets up; nothing read here may reach the agent (docs/LIVE_RULES.md).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsg.core.errors import NotConfigured, RulesetViolation
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset

from .errors import PracticeOracleError
from .protocol import OP_TABLE, GateLevel, op_spec

EXIT_OK, EXIT_REFUSED, EXIT_NOT_CONFIGURED, EXIT_UNAVAILABLE = 0, 2, 4, 5
PRACTICE_GAME_DIR = Path.home() / "Library" / "Application Support" / "minecraft-rsg-practice"
SAFE_INPUT_OPS = frozenset({"input.release_all", "input.disengage", "input.status"})
"""Input ops that never press anything: always allowed (releasing keys is the safe direction)."""

MODES: dict[str, tuple[RunMode, ProcessRole]] = {
    "training": (RunMode.TRAINING, ProcessRole.TRAINER),
    "validation": (RunMode.VALIDATION, ProcessRole.VALIDATOR),
}


class Refused(Exception):
    """The CLI will not send this op (gate, flag or operator pause)."""


def is_input_op(op: str) -> bool:
    return op.startswith("input.") or op_spec(op).level is GateLevel.REMOTE_INPUT


def check_op(op: str, *, mutate: bool, allow_input: bool, operator_paused: bool) -> None:
    """Raise :class:`Refused` unless the flags allow ``op`` (pure; tested)."""
    if op in SAFE_INPUT_OPS:
        return
    spec = op_spec(op)
    if is_input_op(op):
        if not allow_input:
            raise Refused(f"{op} sends game input; pass --input (only the live driver sends input)")
        if operator_paused:
            raise Refused(f"the operator pause is on; {op} is not sent")
        return
    if spec.mutates:
        if not mutate:
            raise Refused(f"{op} changes the game; pass --mutate")
        if operator_paused:
            raise Refused(f"the operator pause is on; {op} is not sent")


def operator_paused() -> bool:
    try:
        from rsg.shell.operator_pause import OperatorPause

        return OperatorPause().is_paused()
    except Exception:  # noqa: BLE001 - unreadable flag: treat as paused (never override the operator)
        return True


def make_client(args: argparse.Namespace, env: Mapping[str, str] | None) -> Any:
    from .client import PracticeOracleClient
    from .config import PracticeClientConfig

    mode, role = MODES[args.mode]
    rs = install_ruleset(Ruleset.for_mode(mode, role, run_id="oracle-cli"))
    overrides: dict[str, Any] = {}
    if args.port is not None:
        overrides["port"] = args.port
    from .config import GAME_DIR_ENV

    e = os.environ if env is None else env
    gd = args.game_dir if args.game_dir is not None else (None if e.get(GAME_DIR_ENV) else PRACTICE_GAME_DIR)
    if getattr(args, "instance", None) is not None:
        from .instances import game_dir_for

        gd = game_dir_for(int(args.instance))  # its oracle port and token come from that directory's mod config
    if gd is not None:
        overrides["game_dir"] = gd
    cfg_env = env
    if getattr(args, "instance", None) is not None or args.game_dir is not None:
        # an explicitly named instance takes its port from its own mod config, never from a process-wide
        # RSG_PRACTICE_PORT (both instances share one token: `--instance 2 call client.quit` would quit
        # instance 1). Same rule as PracticeInstance.client_config; `--port` still overrides.
        from .config import PORT_ENV

        cfg_env = {k: v for k, v in e.items() if k != PORT_ENV}
    cfg = PracticeClientConfig.from_settings(None, env=cfg_env, **overrides)
    chans = [Channel.MINEFLAYER_STATE_FULL, Channel.COMMANDS, Channel.TEACHER_LABELS, Channel.FRAME_MOD]
    if getattr(args, "input", False) or getattr(args, "op", "") in SAFE_INPUT_OPS:
        chans.append(Channel.INPUT_MOD)
    client = PracticeOracleClient(*(rs.require(c) for c in chans if rs.allows(c)), config=cfg, env=env)
    if rs.allows(Channel.SYNC_STEPPING):
        from .training import grant_tick_control

        grant_tick_control(rs, client)
    return client


def _dump(v: Any) -> Any:
    if hasattr(v, "model_dump"):
        return v.model_dump(mode="json")
    return v


async def run(args: argparse.Namespace, client: Any, paused: Callable[[], bool]) -> dict[str, Any]:
    cmd = args.cmd
    if cmd == "cmd":
        check_op("world.command", mutate=True, allow_input=False, operator_paused=paused())
    elif cmd == "call":
        check_op(args.op, mutate=args.mutate, allow_input=args.input, operator_paused=paused())
    hello = await client.connect()
    try:
        if cmd in ("hello", "wait"):
            declared = {n for n, s in OP_TABLE.items() if s.level is not GateLevel.SESSION}
            return {"hello": _dump(hello), "missing_ops": sorted(declared - set(hello.ops))}
        if cmd == "status":
            return {"status": await client.status()}
        if cmd == "player":
            return {"player": await client.state_player(inventory=not args.no_inv)}
        if cmd == "world":
            return {"world": await client.state_world()}
        if cmd == "snapshot":
            return {"snapshot": await client.snapshot()}
        if cmd == "tick":
            return {"tick": await client.call("tick.status")}
        if cmd == "stopcheck":
            out: dict[str, Any] = {"world_loaded": hello.world_loaded}
            try:
                out["tick"] = await client.call("tick.status")
            except PracticeOracleError as exc:
                out["tick"] = {"error": f"{type(exc).__name__}: {exc}"}
            out["status"] = await client.status()
            frozen = isinstance(out["tick"], dict) and out["tick"].get("frozen") is True
            out["frozen"] = frozen
            if frozen and args.unfreeze:
                if paused():
                    out["unfreeze"] = "not sent: the operator pause is on"
                else:
                    out["unfreeze"] = await client.call("tick.unfreeze")
                    out["tick_after"] = await client.call("tick.status")
            return out
        if cmd == "cmd":
            r = await client.world_command(args.command)
            return {"command": r.command, "result": r.result, "feedback": list(r.feedback)}
        if cmd == "call":
            a = json.loads(args.args) if args.args else {}
            if not isinstance(a, dict):
                raise Refused("call args must be a JSON object")
            return {"op": args.op, "result": await client.call(args.op, a)}
        raise Refused(f"unknown command {cmd}")
    finally:
        await client.close()


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m rsg.practice.oracle_cli", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--mode", choices=sorted(MODES), default="training")
    common.add_argument("--port", type=int)
    common.add_argument("--game-dir", type=Path)
    common.add_argument("--instance", type=int, default=None, help="practice instance N (rsg.practice.instances); overrides --game-dir")
    common.add_argument("--operator-log", type=Path, help="append one line per mutation here (e.g. ../live/operator_log.md)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("hello", "status", "world", "snapshot", "tick"):
        sub.add_parser(name, parents=[common])
    p = sub.add_parser("player", parents=[common])
    p.add_argument("--no-inv", action="store_true")
    p = sub.add_parser("stopcheck", parents=[common])
    p.add_argument("--unfreeze", action="store_true")
    p = sub.add_parser("wait", parents=[common])
    p.add_argument("--timeout", type=float, default=180.0)
    p.add_argument("--interval", type=float, default=2.0)
    p = sub.add_parser("cmd", parents=[common])
    p.add_argument("command")
    p = sub.add_parser("call", parents=[common])
    p.add_argument("op")
    p.add_argument("args", nargs="?")
    p.add_argument("--mutate", action="store_true", help="allow an op that changes the game")
    p.add_argument("--input", action="store_true", help="allow a remote-input op (live driver only)")
    return ap


def _log(path: Path | None, args: argparse.Namespace, ok: bool, detail: str) -> None:
    if path is None:
        return
    what = f"world.command {args.command}" if args.cmd == "cmd" else f"{args.op} {args.args or ''}".strip()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"- {time.strftime('%Y-%m-%d %H:%M:%S')} [oracle] {what[:200]} -> {'ok' if ok else detail[:200]}\n".replace("\r", " "))
    except OSError:
        pass


def main(
    argv: Sequence[str] | None = None,
    env: Mapping[str, str] | None = None,
    *,
    client_factory: Callable[[argparse.Namespace, Mapping[str, str] | None], Any] | None = None,
    paused: Callable[[], bool] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> int:
    try:
        args = parser().parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return EXIT_REFUSED if exc.code else EXIT_OK
    factory = client_factory or make_client
    is_paused = paused or operator_paused

    def once() -> tuple[dict[str, Any], int]:
        try:
            out = asyncio.run(run(args, factory(args, env), is_paused))
            out["ok"] = True
            return out, EXIT_OK
        except Refused as exc:
            return {"ok": False, "refused": str(exc)}, EXIT_REFUSED
        except (NotConfigured, RulesetViolation) as exc:
            return {"ok": False, "error": f"not configured: {exc}"}, EXIT_NOT_CONFIGURED
        except (PracticeOracleError, OSError, ValueError) as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, EXIT_UNAVAILABLE

    if args.cmd == "wait":
        t0 = time.monotonic()
        while True:
            out, rc = once()
            if rc in (EXIT_OK, EXIT_NOT_CONFIGURED, EXIT_REFUSED) or time.monotonic() - t0 >= args.timeout:
                out["waited_s"] = round(time.monotonic() - t0, 1)
                break
            sleep(args.interval)
    else:
        out, rc = once()
    mutation = args.cmd == "cmd" or (args.cmd == "call" and (op_spec(args.op).mutates or is_input_op(args.op)))
    if mutation:
        _log(args.operator_log, args, rc == EXIT_OK, str(out.get("refused") or out.get("error") or ""))
    print(json.dumps(out, indent=1, default=str))
    return rc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
