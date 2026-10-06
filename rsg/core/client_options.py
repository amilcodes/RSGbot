"""1.16.1 ``options.txt``: the encodings of :class:`~rsg.core.config.ClientSettingsProfile`, a
reader / verifier, and a writer that only runs while the game is closed.

Operator tooling (``rsg settings apply|show|verify``), never the agent: in a ruleset run the
game directory is a forbidden root, and the verification against the file runs in a child
process before the guards are installed (:mod:`rsg.runner.client_settings`). The agent itself
verifies the settings through the options screens (:mod:`rsg.perception.gui.settings_check`).

Encodings, from ``GameOptions.load()`` / ``write()`` of the 1.16.1 client:

* ``version:2567`` (the 1.16.1 data version) MUST be present. Without it the client treats the
  file as very old and runs every options upgrade step; one of them overwrites
  ``textBackgroundOpacity`` with ``(chatOpacity * 0.9 + 0.1) / 2`` (1.0 becomes 0.5).
* ``fov`` is stored normalised: ``(FOV - 70) / 40`` (110 -> ``1.0``, 30 -> ``-1.0``, 70 -> ``0.0``).
* ``gamma`` may exceed the slider (5.0); touching the Brightness slider brings it back to <= 1.0.
* ``renderClouds`` is ``true`` / ``false`` / ``fast`` UNQUOTED (later versions quote it; 1.16.1
  ignores the quoted form). ``graphicsMode`` 0 fast, 1 fancy, 2 fabulous. ``particles`` 0 all,
  1 decreased, 2 minimal. ``attackIndicator`` 0 off, 1 crosshair, 2 hotbar.
* ``advancedItemTooltips`` (F3+H) and ``pauseOnLostFocus`` (F3+P) have no menu button.
* Smooth camera is not stored; its key binding is left unbound
  (``key_key.smoothCamera:key.keyboard.unknown``).
* The client rewrites the WHOLE file from memory whenever an options screen closes or F3+H /
  F3+P is pressed: a write while the game runs is lost (or half-applied). :func:`apply_profile`
  therefore refuses while a client process uses the game directory, and backs up the old file.

Keys the profile does not own (sound volumes, other key bindings, resource packs, ...) are kept
as they are; keys from a newer client's file are kept too (1.16.1 ignores unknown keys).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping

from .config import ClientSettingsProfile

DATA_VERSION_1_16_1 = 2567
OPTIONS_FILE = "options.txt"
SMOOTH_CAMERA_KEY = "key_key.smoothCamera"
UNBOUND = "key.keyboard.unknown"

GRAPHICS_MODE = {"fast": 0, "fancy": 1, "fabulous": 2}
PARTICLES = {"all": 0, "decreased": 1, "minimal": 2}
ATTACK_INDICATOR = {"off": 0, "crosshair": 1, "hotbar": 2}
CLOUDS = {"off": "false", "fast": "fast", "fancy": "true"}


def fov_to_file(fov_deg: float) -> float:
    """Degrees -> the normalised options.txt value ((FOV - 70) / 40)."""
    return (float(fov_deg) - 70.0) / 40.0


def fov_from_file(value: float) -> float:
    return float(value) * 40.0 + 70.0


def _b(v: bool) -> str:
    return "true" if v else "false"


def _f(v: float) -> str:
    return repr(float(v))


def profile_options(profile: ClientSettingsProfile) -> dict[str, str]:
    """The ``key -> value`` lines the profile owns (insertion order = write order after ``version``).

    ``render_distance``, ``mouse_sensitivity`` and ``max_fps`` are written only when the profile declares them.
    """
    p = profile
    out: dict[str, str] = {
        "version": str(DATA_VERSION_1_16_1),
        "autoJump": _b(p.auto_jump),
        "entityShadows": _b(p.entity_shadows),
        "forceUnicodeFont": _b(p.force_unicode_font),
        "reducedDebugInfo": _b(p.reduced_debug_info),
        "showSubtitles": _b(p.subtitles),
        "fullscreen": _b(p.fullscreen),
        "bobView": _b(p.view_bobbing),
        "fov": _f(fov_to_file(p.fov_normal)),
        "gamma": _f(p.gamma),
        "entityDistanceScaling": _f(p.entity_distance_scaling),
        "guiScale": str(int(p.gui_scale)),
        "particles": str(PARTICLES[p.particles]),
        "graphicsMode": str(GRAPHICS_MODE[p.graphics]),
        "biomeBlendRadius": str(int(p.biome_blend_radius)),
        "renderClouds": CLOUDS[p.clouds],
        "lang": p.language,
        "chatOpacity": _f(p.chat_opacity),
        "chatLineSpacing": _f(p.chat_line_spacing),
        "textBackgroundOpacity": _f(p.text_background_opacity),
        "backgroundForChatOnly": _b(p.background_for_chat_only),
        "advancedItemTooltips": _b(p.advanced_tooltips),
        "pauseOnLostFocus": _b(p.pause_on_lost_focus),
        "heldItemTooltips": _b(p.held_item_tooltips),
        "chatScale": _f(p.chat_scale),
        "chatWidth": _f(p.chat_width),
        "mipmapLevels": str(int(p.mipmap_levels)),
        "attackIndicator": str(ATTACK_INDICATOR[p.attack_indicator]),
        "narrator": "0",
        "tutorialStep": p.tutorial_step,
        "rawMouseInput": _b(p.raw_input),
    }
    if p.render_distance is not None:
        out["renderDistance"] = str(int(p.render_distance))
    if p.mouse_sensitivity is not None:
        out["mouseSensitivity"] = _f(p.mouse_sensitivity)
    if p.max_fps is not None:
        out["maxFps"] = str(int(p.max_fps))
    if p.smooth_camera_unbound:
        out[SMOOTH_CAMERA_KEY] = UNBOUND
    return out


# -- reading ------------------------------------------------------------------------------------------------------


def parse_options(text: str) -> dict[str, str]:
    """``key:value`` lines (split at the FIRST colon: key-binding values contain dots, not colons)."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip()
    return out


def _unquote(v: str) -> tuple[str, bool]:
    if len(v) >= 2 and v[0] == v[-1] == '"':
        return v[1:-1], True
    return v, False


@dataclass(frozen=True)
class OptionMismatch:
    key: str
    expected: str
    observed: str | None
    detail: str = ""


@dataclass(frozen=True)
class OptionsVerification:
    path: str
    ok: bool
    mismatches: tuple[OptionMismatch, ...] = ()
    checked: int = 0
    missing_file: bool = False

    def summary(self) -> str:
        if self.missing_file:
            return f"{self.path}: no options.txt (the client would start on defaults)"
        if self.ok:
            return f"{self.path}: {self.checked} profile options match"
        bad = "; ".join(f"{m.key}: expected {m.expected!r}, found {m.observed!r}{' (' + m.detail + ')' if m.detail else ''}" for m in self.mismatches)
        return f"{self.path}: {len(self.mismatches)} of {self.checked} profile options differ: {bad}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "ok": self.ok,
            "checked": self.checked,
            "missing_file": self.missing_file,
            "mismatches": [{"key": m.key, "expected": m.expected, "observed": m.observed, "detail": m.detail} for m in self.mismatches],
        }


def _same(key: str, expected: str, observed: str) -> bool:
    if expected == observed:
        return True
    try:
        return abs(float(expected) - float(observed)) <= 1e-6
    except ValueError:
        return False


def verify_options(options: Mapping[str, str], profile: ClientSettingsProfile, *, path: str = OPTIONS_FILE) -> OptionsVerification:
    """Compare a parsed options.txt with the profile's encodings (exact, floats to 1e-6)."""
    want = profile_options(profile)
    bad: list[OptionMismatch] = []
    for k, v in want.items():
        got = options.get(k)
        if got is None:
            detail = "missing: the client upgrades the file from an old version and resets textBackgroundOpacity" if k == "version" else "missing (client default applies)"
            bad.append(OptionMismatch(k, v, None, detail))
            continue
        raw, quoted = _unquote(got)
        if quoted and k != "lang":
            bad.append(OptionMismatch(k, v, got, "quoted value: 1.16.1 ignores it"))
            continue
        if not _same(k, v, raw):
            detail = f"FOV {fov_from_file(float(raw)):g}" if k == "fov" and _is_float(raw) else ""
            bad.append(OptionMismatch(k, v, got, detail))
    return OptionsVerification(path=path, ok=not bad, mismatches=tuple(bad), checked=len(want))


def _is_float(s: str) -> bool:
    try:
        float(s)
    except ValueError:
        return False
    return True


def verify_options_file(game_dir: Path | str, profile: ClientSettingsProfile) -> OptionsVerification:
    path = Path(game_dir).expanduser() / OPTIONS_FILE
    if not path.is_file():
        return OptionsVerification(path=str(path), ok=False, missing_file=True)
    return verify_options(parse_options(path.read_text(encoding="utf-8", errors="replace")), profile, path=str(path))


def merge_options(existing_text: str | None, profile: ClientSettingsProfile) -> str:
    """The new file: ``version`` first, existing lines kept in order (profile keys replaced),
    profile keys the file lacked appended."""
    want = profile_options(profile)
    lines = (existing_text or "").splitlines()
    out: list[str] = [f"version:{want['version']}"]
    seen = {"version"}
    for line in lines:
        if ":" not in line:
            if line.strip():
                out.append(line)
            continue
        k = line.split(":", 1)[0].strip()
        if k == "version":
            continue
        if k in want:
            if k in seen:
                continue  # a duplicated key: keep the first, which we rewrite
            out.append(f"{k}:{want[k]}")
            seen.add(k)
        else:
            out.append(line)
    out += [f"{k}:{v}" for k, v in want.items() if k not in seen]
    return "\n".join(out) + "\n"


# -- is the client running? ---------------------------------------------------------------------------------------

CLIENT_MARKERS: tuple[str, ...] = ("net.minecraft.client.main.Main", "net.fabricmc.loader.launch.knot.KnotClient", "net.fabricmc.loader.impl.launch.knot.KnotClient", "--gameDir", "minecraft")


def list_processes(runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> list[str]:
    """Command lines of every process (``ps -axww -o command=``); [] when ps is unavailable."""
    try:
        r = runner(["ps", "-axww", "-o", "command="], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    return [ln for ln in (r.stdout or "").splitlines() if ln.strip()]


_GAMEDIR_RE = re.compile(r"--gameDir\s+(\S.*?)(?=\s--|\s*$)")


def clients_using(game_dir: Path | str, commands: Iterable[str]) -> list[str]:
    """Java client command lines that use ``game_dir`` (``--gameDir`` equal to it, or its path on
    the command line), or that run a Minecraft client with no ``--gameDir`` at all (the default
    directory is then unknown here, so they count)."""
    gd = Path(game_dir).expanduser()
    try:
        gd_res = gd.resolve()
    except OSError:
        gd_res = gd
    needles = {str(gd), str(gd_res)}
    hits: list[str] = []
    for cmd in commands:
        if "java" not in cmd.lower():
            continue
        is_client = any(m in cmd for m in CLIENT_MARKERS[:3]) or "--gameDir" in cmd
        if not is_client:
            continue
        m = _GAMEDIR_RE.search(cmd)
        if m is None:
            hits.append(cmd)
            continue
        arg = m.group(1).strip().strip('"').strip("'")
        try:
            arg_res = str(Path(arg).expanduser().resolve())
        except OSError:
            arg_res = arg
        if arg in needles or arg_res in needles or any(_path_in(n, cmd) for n in needles):
            hits.append(cmd)
    return hits


def _path_in(path: str, cmd: str) -> bool:
    """``path`` appears in ``cmd`` as a whole path: not as the prefix of a longer name
    (``.../minecraft-rsg-practice`` is not in a command line that only names ``.../minecraft-rsg-practice-2``)."""
    start = 0
    while True:
        i = cmd.find(path, start)
        if i < 0:
            return False
        end = i + len(path)
        if end == len(cmd) or cmd[end] in " \t/\"'=:":
            return True
        start = i + 1


class GameRunning(RuntimeError):
    """The client uses the game directory: options.txt must not be written now."""


@dataclass
class ApplyResult:
    path: str
    written: bool
    backup: str | None
    changed: list[str] = field(default_factory=list)
    dry_run: bool = False
    text: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "written": self.written, "backup": self.backup, "changed": self.changed, "dry_run": self.dry_run}


def apply_profile(
    game_dir: Path | str,
    profile: ClientSettingsProfile,
    *,
    dry_run: bool = False,
    processes: Callable[[], Iterable[str]] | None = None,
    now: Callable[[], float] = time.time,
) -> ApplyResult:
    """Write the profile into ``<game_dir>/options.txt`` (merge; old file backed up as
    ``options.txt.bak-<YYYYmmdd-HHMMSS>``). Raises :class:`GameRunning` while a client uses the
    directory and ``FileNotFoundError`` when the directory does not exist."""
    gd = Path(game_dir).expanduser()
    if "~" in gd.parts:
        raise ValueError(f"game directory {gd} contains a literal '~' path component (a mis-expanded home path)")
    if not gd.is_dir():
        raise FileNotFoundError(f"game directory {gd} does not exist")
    running = clients_using(gd, (processes or list_processes)())
    if running:
        raise GameRunning(f"a Minecraft client is running ({len(running)} process(es)); quit the game before writing {gd / OPTIONS_FILE}: it rewrites the whole file from memory")
    path = gd / OPTIONS_FILE
    old = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None
    new = merge_options(old, profile)
    before = parse_options(old or "")
    after = parse_options(new)
    changed = sorted(k for k, v in after.items() if before.get(k) != v)
    if dry_run:
        return ApplyResult(str(path), False, None, changed, dry_run=True, text=new)
    backup = None
    if old is not None:
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now()))
        bpath = gd / f"{OPTIONS_FILE}.bak-{stamp}"
        n = 1
        while bpath.exists():
            bpath = gd / f"{OPTIONS_FILE}.bak-{stamp}-{n}"
            n += 1
        shutil.copy2(path, bpath)
        backup = str(bpath)
    tmp = gd / f".{OPTIONS_FILE}.rsg-tmp-{os.getpid()}"
    tmp.write_text(new, encoding="utf-8")
    os.replace(tmp, path)
    return ApplyResult(str(path), True, backup, changed, text=new)


ProfileName = Literal["practice", "practice_lean", "ruleset"]

__all__ = [
    "ApplyResult",
    "DATA_VERSION_1_16_1",
    "GameRunning",
    "OptionMismatch",
    "OptionsVerification",
    "apply_profile",
    "clients_using",
    "fov_from_file",
    "fov_to_file",
    "list_processes",
    "merge_options",
    "parse_options",
    "profile_options",
    "verify_options",
    "verify_options_file",
]
