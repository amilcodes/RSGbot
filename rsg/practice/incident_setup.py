"""Incident fixtures as practice-mod setups (docs/STUDY_EARLY_GAME.md section 9.4, F1). Offline: nothing is sent.

    out = compile_practice(fixture)        # {"scenario": {...}, "kit": {...}, "commands": [...], "notes": [...]}
    write_practice(out, Path("../live/checks/study_early/practice/<id>"))

* ``scenario``: a ``static`` scenario override (mods/rsg-practice/DESIGN.md section 3) with the fixture's dimension,
  day time, health, food and saturation, the kit below, a death fail predicate and a time limit from the task budget;
* ``kit``: the inventory slot by slot (``hotbar.N`` / ``main.N`` / ``offhand`` / ``armor.*``), durability as SNBT
  ``{Damage:N}`` where the fixture knows it;
* ``commands``: the ``world.command`` lines for a later live run, in order: start the scenario, build the terrain
  (``/fill`` in tiles of at most 32768 blocks, ``/setblock``), teleport the player to the start with its facing.

Every token is validated (ids, numbers, the one selector ``@p``, a fixed verb set) and every line must need no
channel beyond ``COMMANDS`` (:func:`rsg.practice.command_policy.required_channels`), so no fixture text can smuggle
another command. The override files are read at mod init: copy ``scenarios/`` and ``kits/`` into
``<gamedir>/config/rsg-practice/`` before the game starts. Setup only arranges the start of a trial, like the
anchors; the fixture and its verdicts stay judge-only data.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Mapping

from .command_policy import required_channels
from .errors import PracticeBadRequest
from .scenarios import KIT_ID_RE, SCENARIO_ID_RE, rsgp_scenario_start

__all__ = ["check_command", "compile_practice", "fill_tiles", "write_practice"]

ID_RE = re.compile(r"^minecraft:[a-z0-9_]+(\[[a-z0-9_]+=[a-z0-9_]+(,[a-z0-9_]+=[a-z0-9_]+)*\])?$")
NUM_RE = re.compile(r"^-?\d+(\.\d+)?$")
VERBS = {"tp", "setblock", "fill"}
WORDS = {"replace", "@p"}
SLOT_RE = re.compile(r"^(hotbar\.[0-8]|main\.([0-9]|1[0-9]|2[0-6])|offhand|armor\.(head|chest|legs|feet))$")
FILL_MAX = 32768  # /fill's block limit in 1.16


def _bad(msg: str) -> PracticeBadRequest:
    return PracticeBadRequest("bad_request", msg, op="incident_setup")


def check_command(cmd: str) -> str:
    """``cmd`` when it is one of the allowed shapes with valid tokens and needs no gated channel, else raises."""
    if not cmd.startswith("/") or "\n" in cmd or "\r" in cmd:
        raise _bad(f"not a single command line: {cmd!r}")
    toks = cmd[1:].split(" ")
    if toks[0] == "rsgp":
        if toks[1:3] != ["scenario", "start"] or len(toks) != 4 or not SCENARIO_ID_RE.match(toks[3]):
            raise _bad(f"only '/rsgp scenario start <id>' is emitted: {cmd!r}")
    elif toks[0] in VERBS:
        for t in toks[1:]:
            if not (NUM_RE.match(t) or ID_RE.match(t) or t in WORDS):
                raise _bad(f"invalid token {t!r} in {cmd!r}")
        shape = {"tp": 6, "setblock": 5, "fill": 8}[toks[0]]
        if len(toks) - 1 not in (shape, shape - 2 if toks[0] == "tp" else shape):
            raise _bad(f"wrong argument count for {toks[0]}: {cmd!r}")
        if toks[0] == "tp" and toks[1] != "@p":
            raise _bad(f"tp targets @p only: {cmd!r}")
    else:
        raise _bad(f"verb {toks[0]!r} is not emitted by incident setups")
    need = required_channels(cmd)
    if need:
        raise _bad(f"{cmd!r} needs channels {sorted(c.value for c in need)} beyond COMMANDS")
    return cmd


def _num(v: float) -> str:
    if float(v).is_integer():
        return str(int(v))
    return f"{float(v):.3f}".rstrip("0").rstrip(".")


def fill_tiles(x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, max_blocks: int = FILL_MAX) -> list[tuple[int, int, int, int, int, int]]:
    """Split a box into ``/fill`` boxes of at most ``max_blocks`` (whole y layers first, then x strips)."""
    lx, hx, ly, hy, lz, hz = min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1), min(z0, z1), max(z0, z1)
    area = (hx - lx + 1) * (hz - lz + 1)
    out: list[tuple[int, int, int, int, int, int]] = []
    if area <= max_blocks:
        layers = max(1, max_blocks // area)
        y = ly
        while y <= hy:
            out.append((lx, y, lz, hx, min(hy, y + layers - 1), hz))
            y += layers
        return out
    strip = max(1, max_blocks // (hz - lz + 1))
    for y in range(ly, hy + 1):
        x = lx
        while x <= hx:
            out.append((x, y, lz, min(hx, x + strip - 1), y, hz))
            x += strip
    return out


def _doc(fx: Any) -> dict[str, Any]:
    if isinstance(fx, Mapping):
        return dict(fx)
    return fx.doc()


def compile_practice(fx: Any) -> dict[str, Any]:
    """The practice setup for a fixture (a :class:`rsg.live.incident.IncidentFixture` or its JSON document)."""
    d = _doc(fx)
    fid = str(d["id"])
    sid, kid = f"incident.{fid}", f"incident_{fid}"
    if not SCENARIO_ID_RE.match(sid) or not KIT_ID_RE.match(kid):
        raise _bad(f"fixture id {fid!r} does not make a valid scenario / kit id")
    start, ter, site, task = d["start"], d.get("terrain") or {}, d.get("site") or {}, d.get("task") or {}
    inc = d.get("incident") or {}
    notes: list[str] = []
    items = []
    for s in start.get("inventory") or []:
        slot, item = str(s["slot"]), str(s["item"])
        if not SLOT_RE.match(slot) or not ID_RE.match(item):
            raise _bad(f"invalid kit entry {slot!r} {item!r}")
        e: dict[str, Any] = {"slot": slot, "item": item}
        if int(s.get("count", 1)) != 1:
            e["count"] = int(s["count"])
        if s.get("damage") is not None:
            e["nbt"] = f"{{Damage:{int(s['damage'])}}}"
        items.append(e)
    if any(s.get("damage") is None and any(str(s["item"]).endswith(t) for t in ("_pickaxe", "_axe", "_shovel", "_sword", "_hoe")) for s in start.get("inventory") or []):
        notes.append("tool durability unknown in the fixture: the kit gives new tools")
    day = start.get("day_time")
    scenario = {
        "id": sid,
        "phase": "overworld_kit" if str(site.get("dimension", "minecraft:overworld")).endswith("overworld") else "survival",
        "title": f"incident {fid}"[:80],
        "procedure": "static",
        "dimension": str(site.get("dimension") or "minecraft:overworld"),
        "difficulty": "easy",
        "day_time": int(day) % 24000 if day is not None else 1000,
        "weather": "clear",
        "kit": kid,
        "effects": [],
        "player": {"health": float(start.get("health", 20.0)), "food": int(start.get("food", 20)), "saturation": float(start["saturation"]) if start.get("saturation") is not None else 5.0, "gamemode": "survival", "clear_inventory": True, "set_spawn": False},
        "params": {},
        "variants": 1,
        "success": [],
        "fail": [{"kind": "event", "event": "death"}],
        "time_limit_s": int(math.ceil(int(task.get("budget_ticks", 2400)) / 20.0)) + 60,
        "notes": f"F1 incident fixture {fid}: {inc.get('date')} {inc.get('attempt') or ''}: {inc.get('what')}"[:400],
    }
    if day is None:
        notes.append("day time unknown: the scenario sets 1000")
    kit = {"id": kid, "description": f"F1 incident {fid}: the inventory at the moment, slot by slot"[:200], "items": items}
    cmds = [check_command(rsgp_scenario_start(sid))]
    ox, oy, oz = (int(v) for v in ter.get("origin") or (0, 0, 0))
    src = ter.get("source", "none")
    if src in ("capture", "synthetic"):
        base = ter.get("base") or {}
        if base.get("kind", "flat") == "flat":
            h, clear = int(base.get("half", 16)), int(base.get("clear", 24))
            for box, block in (((ox - h, oy - 3, oz - h, ox + h, oy - 2, oz + h), base.get("under", "minecraft:dirt")),
                               ((ox - h, oy - 1, oz - h, ox + h, oy - 1, oz + h), base.get("floor", "minecraft:grass_block")),
                               ((ox - h, oy, oz - h, ox + h, oy + clear - 1, oz + h), "minecraft:air")):
                for t in fill_tiles(*box):
                    cmds.append(check_command("/fill " + " ".join(str(v) for v in t) + f" {block} replace"))
        for x0, y0, z0, x1, y1, z1, name in ter.get("fills") or []:
            for t in fill_tiles(ox + int(x0), oy + int(y0), oz + int(z0), ox + int(x1), oy + int(y1), oz + int(z1)):
                cmds.append(check_command("/fill " + " ".join(str(v) for v in t) + f" {name} replace"))
        for dx, dy, dz, name in ter.get("blocks") or []:
            cmds.append(check_command(f"/setblock {ox + int(dx)} {oy + int(dy)} {oz + int(dz)} {name} replace"))
        if src == "synthetic":
            notes.append("synthetic terrain: these commands build a stand-in scene at the site, not the recorded one")
    elif src == "golden":
        notes.append("terrain from the anchor golden: restore the anchor first (the arena's anchor restore), no block commands")
    else:
        notes.append("no terrain: the site is used as it is now (needs a live capture to be faithful)")
    x, y, z = (float(v) for v in start["pos"])
    cmds.append(check_command(f"/tp @p {_num(x)} {_num(y)} {_num(z)} {_num(float(start.get('yaw', 0.0)))} {_num(float(start.get('pitch', 0.0)))}"))
    return {"fixture": fid, "scenario": scenario, "kit": kit, "commands": cmds, "notes": notes,
            "install": "copy scenarios/ and kits/ into <gamedir>/config/rsg-practice/ before the game starts; send the commands in order through world.command (the oracle CLI), never from this tool"}


def write_practice(out: Mapping[str, Any], directory: Path) -> dict[str, str]:
    """Write ``scenarios/<kit id>.json``, ``kits/<kit id>.json`` and ``commands.txt`` under ``directory``."""
    directory = Path(directory)
    kid = str(out["kit"]["id"])
    paths = {"scenario": directory / "scenarios" / f"{kid}.json", "kit": directory / "kits" / f"{kid}.json", "commands": directory / "commands.txt"}
    for p in paths.values():
        p.parent.mkdir(parents=True, exist_ok=True)
    paths["scenario"].write_text(json.dumps(out["scenario"], indent=1) + "\n")
    paths["kit"].write_text(json.dumps(out["kit"], indent=1) + "\n")
    paths["commands"].write_text("".join(c + "\n" for c in out["commands"]))
    return {k: str(v) for k, v in paths.items()}
