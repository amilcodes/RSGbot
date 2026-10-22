"""``python -m rsg.live.gamelaunch``: start a practice instance from the terminal, with no Minecraft Launcher and no clicks.

The user 2026-10-15: relaunching through the launcher needed their click whenever another window covered its Play button.
This builds the launch the launcher would make for the "RSG Practice (Fabric)" profiles from the installed files (version
JSONs ``fabric-loader-0.19.5-1.16.1`` -> ``1.16.1``, ``libraries/``, ``assets/``, the ``jre-legacy`` runtime), in offline mode
(``--accessToken 0``): singleplayer practice worlds need no account, and no credential is read or written. The LWJGL natives
are extracted once into ``<game dir>/.rsg-natives``.

    python -m rsg.live.gamelaunch --instance 1 [--world PieTest-1] [--wait 180] [--dry-run]

``--world`` sets the mod's ``autoload_world`` first (the world opens as soon as the title screen is up). Refuses while that
instance's game runs. The game's output goes to ``<live dir>/logs/game-i<N>-<time>.log``. Window: 1496 x 900 points, a
2992 x 1800 framebuffer on this Mac's 2x screen (what the live director expects).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

MAC = sys.platform == "darwin"
MC = Path(os.environ["RSG_MC_DIR"]) if os.environ.get("RSG_MC_DIR") else (
    Path.home() / "Library" / "Application Support" / "minecraft" if MAC else Path.home() / ".minecraft")
VERSION = "fabric-loader-0.19.5-1.16.1"
if not (MC / "versions" / VERSION).exists() and (MC / "versions" / "fabric-1.16.1-0.19.5").exists():
    VERSION = "fabric-1.16.1-0.19.5"  # the same loader installed by portablemc (the Linux machine)
JAVA = Path(os.environ["RSG_JAVA"]) if os.environ.get("RSG_JAVA") else (
    MC / "runtime" / "jre-legacy" / "mac-os" / "jre-legacy" / "jre.bundle" / "Contents" / "Home" / "bin" / "java" if MAC
    else Path("/usr/lib/jvm/java-8-openjdk-amd64/bin/java"))
OS_NAME = "osx" if MAC else "linux"  # Mojang's rule / natives key for this machine
DEFAULT_JVM = ["-Xmx2G", "-XX:+UnlockExperimentalVMOptions", "-XX:+UseG1GC", "-XX:G1NewSizePercent=20", "-XX:G1ReservePercent=20",
               "-XX:MaxGCPauseMillis=50", "-XX:G1HeapRegionSize=32M"]
"""The launcher's default JVM arguments for a profile without its own (instance 1)."""
WINDOW = (1496, 900) if MAC else (1280, 720)  # Linux (Xvfb, software GL): no 2x screen, fewer pixels to draw
USERNAME = "Sh1ftKey"


def _rules_ok(rules: list[dict[str, Any]] | None) -> bool:
    """Mojang library / argument rules for this OS (macOS or Linux) with no optional features."""
    if not rules:
        return True
    ok = False
    for r in rules:
        if "features" in r:
            continue  # demo / custom resolution: handled explicitly
        os_ = r.get("os") or {}
        match = (not os_ or os_.get("name") in (None, OS_NAME)) and os_.get("arch") in (None, "x86_64") and "version" not in os_
        if match:
            ok = r.get("action") == "allow"
    return ok


def _version(vid: str) -> dict[str, Any]:
    return json.loads((MC / "versions" / vid / f"{vid}.json").read_text(encoding="utf-8"))


def _maven_path(name: str) -> str:
    group, art, ver = name.split(":")[:3]
    return f"{group.replace('.', '/')}/{art}/{ver}/{art}-{ver}.jar"


def build(game_dir: Path, *, jvm: list[str] | None = None, window: tuple[int, int] = WINDOW) -> tuple[list[str], Path]:
    """The command and the natives directory (extracted on first use)."""
    fab = _version(VERSION)
    van = _version(fab["inheritsFrom"])
    cp: list[str] = []
    seen: set[str] = set()
    natives = game_dir / ".rsg-natives" / van["id"]
    for lib in fab["libraries"] + van["libraries"]:
        if not _rules_ok(lib.get("rules")):
            continue
        key = ":".join(lib["name"].split(":")[:2])
        art = (lib.get("downloads") or {}).get("artifact")
        path = MC / "libraries" / (art["path"] if art else _maven_path(lib["name"]))
        if key not in seen and path.exists():
            seen.add(key)
            cp.append(str(path))
        cl = (lib.get("natives") or {}).get(OS_NAME)
        if cl:
            na = lib["downloads"]["classifiers"][cl]
            jar = MC / "libraries" / na["path"]
            stamp = natives / f".{jar.name}.done"
            if not stamp.exists():
                natives.mkdir(parents=True, exist_ok=True)
                with zipfile.ZipFile(jar) as z:
                    for m in z.namelist():
                        if not m.startswith("META-INF") and not m.endswith("/"):
                            (natives / Path(m).name).write_bytes(z.read(m))
                stamp.touch()
    cp.append(str(MC / "versions" / van["id"] / f"{van['id']}.jar"))
    offline = uuid.uuid3(uuid.NAMESPACE_OID, f"OfflinePlayer:{USERNAME}").hex
    cmd = [str(JAVA), *(["-XstartOnFirstThread"] if MAC else []), f"-Djava.library.path={natives}", "-Dminecraft.launcher.brand=rsg-gamelaunch",
           "-Dminecraft.launcher.version=1", f"-Dlog4j.configurationFile={MC / 'assets' / 'log_configs' / 'client-1.12.xml'}",
           *[a for a in fab.get("arguments", {}).get("jvm", []) if isinstance(a, str)], *(jvm or DEFAULT_JVM),
           "-cp", ":".join(cp), fab["mainClass"],
           "--username", USERNAME, "--version", VERSION, "--gameDir", str(game_dir), "--assetsDir", str(MC / "assets"),
           "--assetIndex", van["assets"], "--uuid", offline, "--accessToken", "0", "--userType", "mojang", "--versionType", "release",
           "--width", str(window[0]), "--height", str(window[1])]
    return cmd, natives


def _running(game_dir: Path) -> bool:
    out = subprocess.run(["pgrep", "-f", f"--gameDir {game_dir}"], capture_output=True, text=True)
    return bool(out.stdout.strip())


def main(argv: list[str] | None = None) -> int:
    from rsg.practice.instances import game_dir_for

    ap = argparse.ArgumentParser(prog="python -m rsg.live.gamelaunch")
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--world", default=None, help="set the mod's autoload_world before launching")
    ap.add_argument("--wait", type=float, default=0.0, help="seconds to wait for the oracle to report a loaded world")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    gd = game_dir_for(a.instance)
    if _running(gd):
        print(json.dumps({"ok": False, "refused": f"instance {a.instance} is running"}))
        return 2
    cfg_path = gd / "config" / "rsg-practice.json"
    if a.world is not None:
        if not (gd / "saves" / a.world / "level.dat").exists():
            print(json.dumps({"ok": False, "refused": f"no world {a.world!r} under {gd / 'saves'}"}))
            return 2
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        cfg["autoload_world"] = a.world
        if not a.dry_run:
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    jvm = None
    if a.instance != 1:
        jvm = ["-Xmx1280M", "-Xms512M", "-XX:+UseG1GC", "-XX:MaxGCPauseMillis=50"]  # the instance-2 profile's own
    cmd, natives = build(gd, jvm=jvm)
    if a.dry_run:
        print(json.dumps({"ok": True, "dry_run": True, "java": cmd[0], "main": cmd[cmd.index("-cp") + 2], "classpath_entries": len(cmd[cmd.index("-cp") + 1].split(":")), "natives": sorted(p.name for p in natives.glob("*.dylib"))}))
        return 0
    from rsg.core.config import Settings

    logs = Path(Settings().paths.live_dir) / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log = logs / f"game-i{a.instance}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    with open(log, "ab") as out:
        env = dict(os.environ)
        if not MAC:
            env.setdefault("DISPLAY", ":1")  # the Xvfb screen (live/overnight/xvfb.sh)
            env.setdefault("ALSOFT_DRIVERS", "null")  # OpenAL with no sound card: sound events (subtitles) still play
        proc = subprocess.Popen(cmd, cwd=gd, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    res: dict[str, Any] = {"ok": True, "pid": proc.pid, "game_dir": str(gd), "world": a.world or json.loads(cfg_path.read_text()).get("autoload_world"), "log": str(log)}
    if a.wait > 0:
        res["world_loaded"] = _wait_world(a.instance, a.wait, proc)
    print(json.dumps(res))
    return 0 if res.get("world_loaded", True) else 3


def _wait_world(instance: int, timeout: float, proc: subprocess.Popen[bytes]) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        r = subprocess.run([sys.executable, "-m", "rsg.practice.oracle_cli", "hello", "--instance", str(instance)], capture_output=True, text=True,
                           env={**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[2])})
        try:
            d = json.loads(r.stdout)
            # oracle_cli prints {"hello": {..., "world_loaded": ...}, ...}: read it there (the top level never has it, so
            # every launch waited out the whole timeout, ~10 min a run on 2026-10-17)
            if d.get("world_loaded") or (d.get("hello") or {}).get("world_loaded"):
                return True
        except (ValueError, AttributeError):
            pass
        time.sleep(3.0)
    return False


if __name__ == "__main__":
    raise SystemExit(main())
