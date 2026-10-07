"""Make practice instance N (N >= 2) from instance 1: ``scripts/make_instance.py --n 2 --profile practice_lean``.

Reads instance 1's game directory only (never writes there, never touches its running game):

* copies ``mods/``, ``config/`` (without ``*.bak-*`` backups), ``resourcepacks/``, ``usercache.json``,
  ``options.txt`` and ``saves/<world>`` (without ``session.lock``) to
  ``~/Library/Application Support/minecraft-rsg-practice-N``; skips ``logs``, ``screenshots``,
  ``crash-reports``, ``mods-backup``, the mod's output folder and its marker (the mod writes them).
  The world is copied while instance 1 may be saving it, so files are compared after the copy and
  the changed ones copied again (up to ``passes``) until source and copy are byte-identical;
  files still changing after the last pass are reported as ``unstable`` (Minecraft regenerates a
  chunk it cannot read; 1.16.1 does not pad region files to whole sectors, so their size proves nothing);
* writes the settings profile into the new ``options.txt`` (:func:`rsg.core.client_options.apply_profile`);
* sets the copy's ``config/rsg-practice.json`` to oracle port ``47615 + 10 (N - 1)`` and frame port
  oracle + 1 (everything else unchanged, the token included; the token is never printed);
* writes the launcher installation for the user to add (``<live>/instance<N>_launcher_entry.json``)
  and the UI steps (``<live>/INSTANCE<N>_SETUP.md``). ``launcher_profiles.json`` is NOT edited: the
  launcher rewrites it from memory while it runs.
"""

from __future__ import annotations

import filecmp
import json
import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .instances import LEAN_JVM_ARGS, game_dir_for, ports_for

FABRIC_VERSION_ID = "fabric-loader-0.19.5-1.16.1"
COPY_DIRS = ("mods", "config", "resourcepacks")
COPY_FILES = ("usercache.json", "options.txt")
SKIP_NAMES = frozenset({"session.lock", ".DS_Store"})


class MakeInstanceError(RuntimeError):
    pass


@dataclass
class CopyReport:
    files: int = 0
    bytes: int = 0
    passes: int = 0
    recopied: list[str] = field(default_factory=list)
    unstable: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {"files": self.files, "mb": round(self.bytes / 1e6, 1), "passes": self.passes, "recopied": len(self.recopied), "unstable": self.unstable[:20]}


def _skip(p: Path) -> bool:
    return p.name in SKIP_NAMES or ".bak-" in p.name


def _walk(src: Path) -> Iterable[Path]:
    for root, dirs, files in os.walk(src):
        dirs[:] = [d for d in dirs if d not in SKIP_NAMES]
        for f in files:
            p = Path(root) / f
            if not _skip(p):
                yield p


def copy_tree_stable(src: Path, dst: Path, *, passes: int = 3, report: CopyReport | None = None, sleep: Callable[[float], Any] = time.sleep) -> CopyReport:
    """Copy ``src`` to ``dst``; then re-copy what changed underneath (size / mtime / content) until
    a pass changes nothing or ``passes`` ran. Files still changing are listed as ``unstable``."""
    rep = report or CopyReport()
    pending = list(_walk(src))
    for i in range(max(1, passes)):
        rep.passes += 1
        for f in pending:
            rel = f.relative_to(src)
            t = dst / rel
            t.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(f, t)
            except FileNotFoundError:
                continue  # deleted meanwhile (a temp file of the save)
            if i == 0:
                rep.files += 1
                rep.bytes += t.stat().st_size
            else:
                rep.recopied.append(str(rel))
        sleep(0.5)
        changed = []
        for f in _walk(src):
            t = dst / f.relative_to(src)
            if not t.exists() or not filecmp.cmp(f, t, shallow=False):
                changed.append(f)
        if not changed:
            break
        pending = changed
    else:
        rep.unstable = [str(f.relative_to(src)) for f in pending]
    return rep


def write_mod_config(path: Path, oracle_port: int, frame_port: int) -> dict[str, Any]:
    """Set ``oracle.port`` and ``frame_export.port`` (atomic; key order and the token kept)."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise MakeInstanceError(f"{path} is not a JSON object")
    raw.setdefault("oracle", {})["port"] = int(oracle_port)
    raw.setdefault("frame_export", {})["port"] = int(frame_port)
    fd, tmp = tempfile.mkstemp(prefix=".rsg-practice.", suffix=".json", dir=path.parent)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(raw, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    oracle = raw.get("oracle") or {}
    return {"oracle_port": oracle.get("port"), "frame_port": raw["frame_export"]["port"], "dev_mode": raw.get("dev_mode"), "oracle_enabled": oracle.get("enabled"),
            "frame_export_enabled": raw["frame_export"].get("enabled"), "remote_input_enabled": (raw.get("remote_input") or {}).get("enabled"), "autoload_world": raw.get("autoload_world"), "token_set": bool(oracle.get("token"))}


def launcher_entry(n: int, game_dir: Path, *, profile: str, window_pt: tuple[int, int] | None, now: Callable[[], float] = time.time) -> dict[str, Any]:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(now()))
    e: dict[str, Any] = {
        "created": stamp,
        "gameDir": str(game_dir),
        "icon": "Furnace",
        "lastUsed": stamp,
        "lastVersionId": FABRIC_VERSION_ID,
        "name": f"RSG Practice {n} (Fabric)",
        "type": "custom",
    }
    if profile == "practice_lean":
        e["javaArgs"] = LEAN_JVM_ARGS
    if window_pt is not None:
        e["resolution"] = {"width": int(window_pt[0]), "height": int(window_pt[1])}
    return e


def setup_markdown(n: int, entry: dict[str, Any], *, oracle_port: int, frame_port: int, profile: str, entry_path: Path) -> str:
    repo = Path(__file__).resolve().parents[2]
    res = entry.get("resolution")
    jvm = entry.get("javaArgs")
    return f"""# Starting practice instance {n}

Instance {n} lives in `{entry['gameDir']}` (made by `scripts/make_instance.py --n {n} --profile {profile}`).
Its mod listens on oracle port {oracle_port} and frame port {frame_port}; instance 1 keeps 47615 / 47616.
The same entry as JSON: `{entry_path}`.

Commands below run in `{repo}` (the rsg-agent folder).

## Before you click Play

1. Check memory: `.venv/bin/python -m rsg instances guard`. It must print `"ok": true`
   (memory free at least 20 % and swap free at least 1.5 GB). If it does not, close something first
   (Chrome tabs, Discord, PyCharm), or wait until instance 1 is idle.
2. Do not edit `launcher_profiles.json` by hand while the launcher is open (it rewrites the file).

## Add the installation (once)

In the Minecraft Launcher:

1. **Installations** (top tab) > **New installation**.
2. **Name**: `{entry['name']}`.
3. **Version**: `fabric-loader-0.19.5-1.16.1`, the same one "RSG Practice (Fabric)" uses (the list may show it as
   "release fabric-loader-0.19.5-1.16.1" or under modded versions).
4. **Game directory**: click **Browse** and choose `{entry['gameDir']}`
   (or paste the path).
5. {"**Resolution**: width `%d`, height `%d` (the same window size as instance 1: an A/B needs both windows the same size)." % (res['width'], res['height']) if res else "**Resolution**: leave it, then make the window the same size as instance 1."}
6. Click **More options**. In **JVM arguments**, replace the whole line with:

   ```
   {jvm or '(keep the default)'}
   ```

7. Click **Create**.

## Start it

1. Do this on a different desktop (Space) from instance 1's window: open Mission Control (Ctrl+Up),
   drag the launcher window onto another desktop at the top (or add one with +), switch to that
   desktop, then continue. A run on instance 1 without `--instance`
   finds its window by title on the current desktop and refuses the attempt when it sees two
   Minecraft windows there, so instance {n}'s window must open on another desktop.
2. Select **{entry['name']}** and click **Play** (on the Play tab, pick it in the installation list next to the Play button).
   If the launcher says the game is already running, choose to start another one (instance 1 keeps running).
3. Do not click into the new window. The mod opens "New World" by itself (`autoload_world`); it is a
   copy of instance 1's world, so the same seed and the same scenarios.
4. Once the world is loaded, run `.venv/bin/python -m rsg instances status` and check instance {n}'s fps.
   It should be close to its cap. Below 20 fps, macOS is throttling the hidden window (App Nap)
   and the agent's input guard will stop runs on it. In that case, keep a corner of the window visible
   on a desktop that is not instance 1's.

## Check it (no game input)

```
.venv/bin/python -m rsg instances status          # both instances, profile, heap, fps, memory
.venv/bin/python -m rsg.practice.oracle_cli --game-dir "{entry['gameDir']}" hello
.venv/bin/python -m rsg instances measure         # the footprint measurement (once instance {n} runs)
```

## Parallel A/B

Both instances must run the same settings profile. Instance {n} runs `{profile}`. If instance 1 still runs
`practice`, switch it at its next restart: quit it (`oracle_cli call client.quit --mutate`), then
`.venv/bin/python -m rsg instances set-profile --instance 1 --profile {profile}`, set its launcher
installation's JVM arguments to the same line as above, and start it again. Then:

```
.venv/bin/python -m rsg segment ab S1_wood_to_stone --arms commander,direct --instances 1,{n} --n 4 --dry-run
.venv/bin/python -m rsg segment ab S1_wood_to_stone --arms commander,direct --instances 1,{n} --n 4
```

## Stop it

`.venv/bin/python -m rsg.practice.oracle_cli --game-dir "{entry['gameDir']}" call client.quit '{{}}' --mutate`
(a clean exit; a SIGTERM makes the launcher show a crash screen). The operator pause hotkey pauses both instances.
"""


def make_instance(
    n: int,
    profile: str,
    *,
    src: Path | None = None,
    dst: Path | None = None,
    live_dir: Path,
    world: str | None = None,
    window_pt: tuple[int, int] | None = None,
    force: bool = False,
    passes: int = 3,
    processes: Callable[[], Iterable[str]] | None = None,
    sleep: Callable[[float], Any] = time.sleep,
) -> dict[str, Any]:
    from rsg.core.client_options import apply_profile
    from rsg.core.config import ClientSettingsProfile

    from .config import MOD_CONFIG_RELPATH, ModConfigView

    if int(n) < 2:
        raise MakeInstanceError("instance 1 is the original; make N >= 2")
    src = src or game_dir_for(1)
    dst = dst or game_dir_for(n)
    prof = ClientSettingsProfile.preset(profile)
    if not (src / MOD_CONFIG_RELPATH).is_file():
        raise MakeInstanceError(f"{src} has no {MOD_CONFIG_RELPATH}: not a practice instance")
    mc = ModConfigView.load(src / MOD_CONFIG_RELPATH)
    world = world or (mc.autoload_world if mc is not None else None) or "New World"
    if not (src / "saves" / world / "level.dat").is_file():
        raise MakeInstanceError(f"{src}/saves/{world} has no level.dat")
    if dst.exists():
        if not force:
            raise MakeInstanceError(f"{dst} exists; pass --force to refresh it (refused while its game runs)")
        from rsg.core.client_options import clients_using, list_processes

        if clients_using(dst, (processes or list_processes)()):
            raise MakeInstanceError(f"a game uses {dst}; quit it first")
        shutil.rmtree(dst / "saves" / world, ignore_errors=True)
    dst.mkdir(parents=True, exist_ok=True)
    rep = CopyReport()
    for d in COPY_DIRS:
        if (src / d).is_dir():
            copy_tree_stable(src / d, dst / d, passes=1, report=rep, sleep=lambda s: None)
    for f in COPY_FILES:
        if (src / f).is_file():
            shutil.copy2(src / f, dst / f)
            rep.files += 1
    world_rep = copy_tree_stable(src / "saves" / world, dst / "saves" / world, passes=passes, sleep=sleep)
    oracle_port, frame_port = ports_for(n)
    cfg = write_mod_config(dst / MOD_CONFIG_RELPATH, oracle_port, frame_port)
    applied = apply_profile(dst, prof, processes=processes)
    entry = launcher_entry(n, dst, profile=profile, window_pt=window_pt)
    live_dir.mkdir(parents=True, exist_ok=True)
    entry_path = live_dir / f"instance{n}_launcher_entry.json"
    entry_path.write_text(json.dumps({"profile_id_suggestion": f"rsg-practice-{n}", "profile": entry, "note": "add through the launcher UI (INSTANCE%d_SETUP.md); do not edit launcher_profiles.json while the launcher runs" % n}, indent=2) + "\n", encoding="utf-8")
    setup_path = live_dir / f"INSTANCE{n}_SETUP.md"
    setup_path.write_text(setup_markdown(n, entry, oracle_port=oracle_port, frame_port=frame_port, profile=profile, entry_path=entry_path), encoding="utf-8")
    return {
        "instance": n,
        "game_dir": str(dst),
        "source": str(src),
        "world": world,
        "copied": rep.as_dict(),
        "world_copy": world_rep.as_dict(),
        "mod_config": cfg,
        "options": {"profile": profile, "calibration_key": prof.calibration_key(), "changed": applied.changed},
        "launcher_entry": str(entry_path),
        "setup": str(setup_path),
    }


__all__ = ["CopyReport", "MakeInstanceError", "copy_tree_stable", "launcher_entry", "make_instance", "setup_markdown", "write_mod_config"]
