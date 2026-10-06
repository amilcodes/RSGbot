"""Client-settings profiles on disk: ``rsg settings apply|show|verify|rekey-aim`` and the
options.txt preflight of a run.

* ``apply`` writes a named profile (:data:`rsg.core.config.CLIENT_PROFILE_PRESETS`: ``practice``
  or ``ruleset``) into ``<game dir>/options.txt`` through :func:`rsg.core.client_options.apply_profile`:
  only while no client uses the directory, old file backed up, ``version:2567`` first.
* ``verify`` compares the file with the profile's encodings (exit 0 match, 1 mismatch, 2 usage).
* :func:`options_preflight` runs ``verify`` in a CHILD process (``python -m
  rsg.runner.client_settings verify --json``) before the guards are installed, like the
  practice-mod scan: the agent process never opens the game directory. A mismatch refuses the
  run (``RulesetViolation``); the pixel settings check (options screens) still runs in the
  self-test.
* ``rekey-aim`` copies a calibrated aim gain to a new profile's key. The gain depends on the
  mouse sensitivity, the OS and the display, not on the FOV or the rendering options
  (1.16.1 ``Mouse.updateMouse``: 0.15 degrees per count at sensitivity 0.5 is 6.667 counts per
  degree), so a profile change that keeps ``mouse_sensitivity`` and ``raw_input`` can reuse it.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from rsg.core.client_options import (
    GameRunning,
    OptionsVerification,
    apply_profile,
    profile_options,
    verify_options_file,
)
from rsg.core.config import CLIENT_PROFILE_PRESETS, ClientSettingsProfile, Settings
from rsg.core.errors import RulesetViolation

EXIT_OK = 0
EXIT_MISMATCH = 1
EXIT_USAGE = 2
EXIT_GAME_RUNNING = 3
MODULE = "rsg.runner.client_settings"

Runner = Callable[..., subprocess.CompletedProcess[str]]


def resolve_profile(name: str, settings: Settings | None = None, *, profile_json: str | None = None) -> ClientSettingsProfile:
    """A preset by name, ``"active"`` (the loaded settings' ``client`` section), or an explicit
    profile (``profile_json``: what a run hands its child preflight)."""
    if profile_json:
        return ClientSettingsProfile.model_validate_json(profile_json)
    if name == "active":
        return (settings or Settings.load()).client
    return ClientSettingsProfile.preset(name)


def _profile_of(args: argparse.Namespace) -> ClientSettingsProfile:
    pj = getattr(args, "profile_json", None)
    return resolve_profile(args.profile, _settings(args.config) if (args.profile == "active" and not pj) else None, profile_json=pj)


# -- rekeying the aim gain -------------------------------------------------------------------------------------------


@dataclass
class RekeyResult:
    source: str
    target: str
    written: bool
    detail: str = ""
    data: dict[str, Any] = field(default_factory=dict)


def rekey_aim_gain(calibration_dir: Path | str, machine_id: str, from_key: str, profile: ClientSettingsProfile, *, overwrite: bool = False) -> RekeyResult:
    """Copy ``aim_gain_<from_key>.json`` to the profile's key (same machine). Refuses a
    provisional gain and an existing target unless ``overwrite``."""
    from rsg.bodies.pixel.aim import AimGain, AimGainStore

    store = AimGainStore(calibration_dir, machine_id)
    src = store.root / machine_id / "pixel" / f"aim_gain_{from_key}.json"
    dst = store.path_for(profile)
    if not src.is_file():
        return RekeyResult(str(src), str(dst), False, "no such aim gain")
    gain = AimGain.model_validate(json.loads(src.read_text(encoding="utf-8")))
    if gain.provisional:
        return RekeyResult(str(src), str(dst), False, "the source gain is provisional (from facts), not calibrated")
    if dst.exists() and not overwrite:
        return RekeyResult(str(src), str(dst), False, "the target already exists (pass overwrite)")
    path = store.save(gain.model_copy(update={"profile_key": profile.calibration_key()}), profile)
    return RekeyResult(str(src), str(path), True, f"rekeyed from {from_key}", gain.model_dump(mode="json"))


# -- the run preflight ----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class OptionsPreflight:
    ok: bool
    exit_code: int
    report: Mapping[str, Any] = field(default_factory=dict)
    stderr: str = ""

    def summary(self) -> str:
        if self.ok:
            return f"options.txt matches the profile ({self.report.get('checked')} options)"
        bad = self.report.get("mismatches") or []
        if self.report.get("missing_file"):
            return f"no options.txt in {self.report.get('path')}"
        return "options.txt differs from the profile: " + "; ".join(f"{m.get('key')} expected {m.get('expected')!r} found {m.get('observed')!r}" for m in bad[:12])


def _verify_command(game_dir: Path, profile: str | ClientSettingsProfile, python: str = sys.executable, config: Path | None = None) -> list[str]:
    cmd = [python, "-m", MODULE, "verify", "--game-dir", str(game_dir), "--json"]
    if isinstance(profile, ClientSettingsProfile):
        cmd += ["--profile", "active", "--profile-json", profile.model_dump_json()]
    else:
        cmd += ["--profile", profile]
    if config is not None:
        cmd += ["--config", str(config)]
    return cmd


def options_preflight(
    game_dir: Path | str,
    profile: str | ClientSettingsProfile = "active",
    *,
    run: Runner = subprocess.run,
    timeout_s: float = 60.0,
    config: Path | None = None,
    refuse: bool = True,
) -> OptionsPreflight:
    """Verify ``<game_dir>/options.txt`` in a child process; refuse (``RulesetViolation``) unless it matches."""
    cmd = _verify_command(Path(game_dir), profile, config=config)
    try:
        r = run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        if refuse:
            raise RulesetViolation(f"options.txt preflight could not run ({exc!r})") from exc
        return OptionsPreflight(False, -1, {}, repr(exc))
    try:
        report = json.loads(r.stdout) if (r.stdout or "").strip() else {}
    except ValueError:
        report = {"unparsed_stdout": (r.stdout or "")[-2000:]}
    res = OptionsPreflight(r.returncode == EXIT_OK, r.returncode, report, (r.stderr or "")[-2000:])
    if refuse and not res.ok:
        raise RulesetViolation(f"client settings preflight: {res.summary()} (fix with: rsg settings apply --profile <name> --game-dir {game_dir}, game closed)")
    return res


# -- CLI (also the child-process entry point) ------------------------------------------------------------------------


def _settings(config: str | None) -> Settings:
    return Settings.load(Path(config) if config else None)


def cmd_apply(args: argparse.Namespace) -> int:
    prof = _profile_of(args)
    try:
        res = apply_profile(Path(args.game_dir), prof, dry_run=args.dry_run)
    except GameRunning as exc:
        print(json.dumps({"ok": False, "error": str(exc)}) if args.json else f"refused: {exc}")
        return EXIT_GAME_RUNNING
    except (FileNotFoundError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}) if args.json else f"error: {exc}")
        return EXIT_USAGE
    out = {"ok": True, "profile": args.profile, "calibration_key": prof.calibration_key(), **res.as_dict()}
    if args.json:
        print(json.dumps(out, indent=1))
    else:
        verb = "would change" if res.dry_run else "changed"
        print(f"{res.path}: {verb} {len(res.changed)} option(s): {', '.join(res.changed) or 'none'}")
        if res.backup:
            print(f"backup: {res.backup}")
        print(f"profile {args.profile}: calibration key {prof.calibration_key()}")
    return EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    prof = _profile_of(args)
    v: OptionsVerification = verify_options_file(Path(args.game_dir), prof)
    if args.json:
        print(json.dumps({**v.as_dict(), "profile": args.profile, "calibration_key": prof.calibration_key()}))
    else:
        print(v.summary())
    return EXIT_OK if v.ok else EXIT_MISMATCH


def cmd_show(args: argparse.Namespace) -> int:
    prof = _profile_of(args)
    if args.json:
        print(json.dumps({"profile": args.profile, "calibration_key": prof.calibration_key(), "options": profile_options(prof), "settings": prof.model_dump(mode="json")}, indent=1))
    else:
        print(f"# profile {args.profile} (calibration key {prof.calibration_key()})")
        for k, val in profile_options(prof).items():
            print(f"{k}:{val}")
    return EXIT_OK


def cmd_rekey(args: argparse.Namespace) -> int:
    from rsg.perception.calibration.store import default_machine_id

    settings = _settings(args.config)
    prof = resolve_profile(args.profile, settings)
    res = rekey_aim_gain(settings.paths.calibration_dir, args.machine_id or default_machine_id(), args.from_key, prof, overwrite=args.overwrite)
    print(json.dumps({"written": res.written, "source": res.source, "target": res.target, "detail": res.detail}))
    return EXIT_OK if res.written else EXIT_MISMATCH


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="rsg settings", description="Client settings profiles in options.txt (1.16.1).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    names = sorted(CLIENT_PROFILE_PRESETS) + ["active"]
    for name, fn, need_dir in (("apply", cmd_apply, True), ("verify", cmd_verify, True), ("show", cmd_show, False)):
        p = sub.add_parser(name)
        p.add_argument("--profile", required=True, choices=names)
        if need_dir:
            p.add_argument("--game-dir", required=True)
        p.add_argument("--config", default=None)
        p.add_argument("--profile-json", default=None, help="an explicit ClientSettingsProfile (JSON); overrides --profile")
        p.add_argument("--json", action="store_true")
        if name == "apply":
            p.add_argument("--dry-run", action="store_true")
        p.set_defaults(fn=fn)
    p = sub.add_parser("rekey-aim")
    p.add_argument("--from-key", required=True)
    p.add_argument("--profile", required=True, choices=names)
    p.add_argument("--machine-id", default=None)
    p.add_argument("--overwrite", action="store_true")
    p.add_argument("--config", default=None)
    p.set_defaults(fn=cmd_rekey)
    return ap


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return EXIT_USAGE if exc.code not in (0, None) else EXIT_OK
    return int(args.fn(args))


__all__ = ["OptionsPreflight", "RekeyResult", "main", "options_preflight", "rekey_aim_gain", "resolve_profile"]

if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
