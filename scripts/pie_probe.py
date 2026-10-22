"""Live pie-ray probe (practice instance, dev only): does our reader read the 1.16.1 profiler pie chart, and do its
block-entity slices point at real structures?

One oracle session holds the remote-input lease. Optionally starts a scenario (e.g. nether.structure_search, whose
scoring anchors give the nearest bastion and fortress), then:
1. opens the pie chart (Shift+F3) and reads the root legend;
2. the TICK path tick > level > entities > blockEntities: which ticking block entities are loaded (spawners, chests);
3. the RENDER path gameRenderer > level: the ``blockentities`` share while the camera turns 360 degrees in steps
   (block entities in the view frustum are drawn, so the share rises toward them);
4. closes the chart, releases the lease, and prints the readings next to the true bearings of the anchors.

    PYTHONPATH=. .venv/bin/python scripts/pie_probe.py --out ../live/checks/pie/probe1 [--scenario nether.structure_search
        --variant 1 --kit portal_cast] [--step 30] [--pitch 0]

Writes frames (pie region crops), probe.json and prints a summary. Never used by the agent.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import time
from pathlib import Path
from typing import Any

import numpy as np

F3, LSHIFT = 292, 340
DIGIT = {d: 48 + d for d in range(10)}


def bearing(px: float, pz: float, tx: float, tz: float) -> float:
    """F3 yaw from (px, pz) toward (tx, tz): 0 = +Z (south), 90 = -X (west)."""
    return math.degrees(math.atan2(-(tx - px), tz - pz))


def wrap(a: float) -> float:
    return (a + 180.0) % 360.0 - 180.0


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--scenario", default=None)
    ap.add_argument("--variant", type=int, default=0)
    ap.add_argument("--kit", default=None)
    ap.add_argument("--step", type=float, default=30.0)
    ap.add_argument("--pitch", type=float, default=0.0)
    ap.add_argument("--settle", type=float, default=0.6)
    ap.add_argument("--rd-steps", type=int, default=0, help="Shift+F3+F this many times on the tick path, then back")
    ap.add_argument("--rd-settle", type=float, default=2.5)
    ap.add_argument("--no-sweep", action="store_true")
    ap.add_argument("--freeze", action="store_true", help="tick.freeze the world before opening the chart")
    ap.add_argument("--reopen", action="store_true", help="close and reopen the chart before each sweep reading (the chart averages since it opened)")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)

    from rsg.core.assets import JarAssetSource
    from rsg.core.config import Settings
    from rsg.perception.overlay.base import OverlayContext
    from rsg.perception.overlay.pie import PieReader, parse_pie
    from rsg.practice.instances import resolve_instance
    from rsg.practice.oracle_cli import make_client
    from rsg.practice.scenarios import PracticeScenarios
    from rsg.shell.mod_frames import ModFrameClient

    octx = OverlayContext.from_assets(JarAssetSource(Settings.load().paths.client_jar_path))
    pie_reader = PieReader(octx.reader, octx.layout.pie)
    inst = resolve_instance(a.instance)
    frames = ModFrameClient(inst.frame_endpoint(), client_name="pie_probe/0.1", connect_timeout_s=3.0, io_timeout_s=10.0)
    frames.connect()
    client = make_client(argparse.Namespace(mode="training", port=None, game_dir=None, instance=a.instance, input=True, op="input.engage"), None)
    await client.connect()
    out: dict[str, Any] = {"t": time.strftime("%Y-%m-%d %H:%M:%S"), "args": {k: str(v) for k, v in vars(a).items()}}
    if a.scenario:
        rec = await PracticeScenarios(client).start(a.scenario, variant=a.variant, kit=a.kit, params=None, wait_setup=True)
        out["scenario"] = rec
        await asyncio.sleep(6.0)  # chunks load around the arrival
    eng = await client.call("input.engage", {"heartbeat_timeout_ms": 5000, "client": "pie_probe"})
    lease = eng["lease"]
    out["engage"] = {k: eng.get(k) for k in ("fb", "gui_scale", "deg_per_count", "mouse_sensitivity", "screen", "focused")}
    seq = 0

    async def beat() -> None:
        while True:
            await asyncio.sleep(1.0)
            try:
                await client.call("input.heartbeat", {"lease": lease, "held": [], "held_buttons": []})
            except Exception:  # noqa: BLE001
                return

    hb = asyncio.create_task(beat())

    async def send(events: list[dict[str, Any]]) -> None:
        nonlocal seq
        seq += 1
        await client.call("input.events", {"lease": lease, "seq": seq, "events": events})

    async def tap(code: int, *mods: int) -> None:
        ev = [{"t": "key", "code": m, "action": "down"} for m in mods] + [{"t": "key", "code": code, "action": "down"}, {"t": "key", "code": code, "action": "up"}]
        ev += [{"t": "key", "code": m, "action": "up"} for m in reversed(mods)]
        await send(ev)
        await asyncio.sleep(0.35)

    def grab(tag: str) -> tuple[np.ndarray, Any]:
        f = frames.get(max_age_ms=150, timeout_ms=3000)
        px = f.pixels
        pie = parse_pie(pie_reader.read(px))
        h, w = px.shape[:2]
        crop = px[max(0, h - 560):h, max(0, w - 520):w]
        try:
            from PIL import Image

            Image.fromarray(crop[..., ::-1]).save(a.out / f"{tag}.png")
        except Exception:  # noqa: BLE001
            pass
        return px, pie

    def show(pie: Any) -> dict[str, Any] | None:
        if pie is None:
            return None
        return {"path": list(pie.path), "entries": [{"i": e.index, "name": e.name, "parent": e.pct_of_parent, "total": e.pct_of_total} for e in pie.entries]}

    async def descend(path: tuple[str, ...]) -> Any:
        """From root, step into each name; the order of entries changes with their percentages, so check the path
        after every press and back out (0) and retry on a wrong one."""
        pie = None
        for depth, name in enumerate(path):
            for _attempt in range(8):
                _, pie = grab(f"nav_{name}")
                idx = None
                if pie is not None:
                    for e in pie.entries:
                        if e.index is not None and e.name.lower() == name.lower():
                            idx = e.index
                if idx is None or idx not in DIGIT:  # only [1]-[9] have a digit key
                    if idx is not None:
                        out.setdefault("nav_fail", []).append({"want": name, "unreachable_index": idx, "chart": show(pie)})
                        return None
                    await asyncio.sleep(0.6)
                    continue
                await tap(DIGIT[idx])
                _, pie = grab(f"chk_{name}")
                if pie is not None and pie.path and pie.path[-1].lower() == name.lower():
                    break
                await tap(DIGIT[0])
            else:
                out.setdefault("nav_fail", []).append({"want": name, "chart": show(pie)})
                return None
        _, pie = grab("at_" + "_".join(path))
        return pie

    async def player() -> dict[str, Any]:
        p = await client.state_player(inventory=False) or {}
        p = p.get("player", p)
        return {"pos": p.get("pos"), "yaw": p.get("yaw"), "pitch": p.get("pitch"), "dimension": p.get("dimension")}

    try:
        out["player0"] = await player()
        if a.freeze:
            out["freeze"] = await client.request("tick.freeze", {})
        _, pie = grab("before")
        out["before"] = show(pie)
        await tap(F3, LSHIFT)
        _, pie = grab("open")
        if pie is None:  # maybe the debug screen was closed (the chart draws on it): F3 then Shift+F3 again
            await tap(F3, LSHIFT)
            await tap(F3)
            await tap(F3, LSHIFT)
            _, pie = grab("open_f3")
        for _ in range(6):  # the chart reopens where it was left: back up to root
            if pie is not None and list(pie.path) == ["root"]:
                break
            await tap(DIGIT[0])
            _, pie = grab("to_root")
        out["root"] = show(pie)
        tick = await descend(("tick", "level", "entities", "blockEntities"))
        out["tick_blockEntities"] = show(tick)
        if tick is not None and a.rd_steps > 0:
            FKEY = 70
            rd_log = []
            for k in range(a.rd_steps):
                await tap(FKEY, LSHIFT, F3)  # Shift+F3+F: render distance -1
                await asyncio.sleep(a.rd_settle)
                _, pie = grab(f"rd_down_{k + 1}")
                rd_log.append({"down": k + 1, "chart": show(pie)})
            for k in range(a.rd_steps):
                await tap(FKEY, F3)  # F3+F: render distance +1
            await asyncio.sleep(a.rd_settle)
            _, pie = grab("rd_restored")
            rd_log.append({"restored": True, "chart": show(pie)})
            out["rd_steps"] = rd_log
        for _ in range(5):
            await tap(DIGIT[0])
        _, pie = grab("back_root")
        out["back_root"] = show(pie)
        lvl = None if a.no_sweep else await descend(("gameRenderer", "level", "entities"))
        out["render_level"] = show(lvl)
        # sweep: absolute yaw steps via look counts
        dpc = float(eng.get("deg_per_count") or 0.15)
        p0 = await player()
        y0, pt0 = float(p0["yaw"]), float(p0["pitch"])
        dy_counts = int(round((a.pitch - pt0) / dpc))
        await send([{"t": "look", "dx": 0, "dy": dy_counts}])
        samples = []
        n = 0 if a.no_sweep else int(round(360.0 / a.step))
        for k in range(n):
            if a.reopen:
                await tap(F3, LSHIFT)  # debug off
                await tap(F3, LSHIFT)  # on again with the chart: its averages restart
            await asyncio.sleep(a.settle)
            pk = await player()
            vals = []
            extra: list = []
            for r in range(3):
                _, pie = grab(f"sweep_{k:02d}_{r}" if r == 0 else f"_tmp")
                be = None
                if pie is not None:
                    row = {e.name.lower(): (e.pct_of_parent, e.pct_of_total) for e in pie.entries}
                    if "blockentities" in row:
                        be = row["blockentities"][0]
                        extra.append({"be_total": row["blockentities"][1], "ent_parent": (row.get("entities") or (None, None))[0], "ent_total": (row.get("entities") or (None, None))[1]})
                vals.append(be)
                await asyncio.sleep(0.15)
            good = [v for v in vals if v is not None]
            samples.append({"yaw": pk["yaw"], "blockentities_pct": float(np.median(good)) if good else None, "reads": vals, "extra": extra})
            await send([{"t": "look", "dx": int(round(a.step / dpc)), "dy": 0}])
        out["sweep"] = samples
    finally:
        try:
            await tap(F3, LSHIFT)  # close the chart
        except Exception:  # noqa: BLE001
            pass
        hb.cancel()
        if a.freeze:
            try:
                await client.request("tick.unfreeze", {})
            except Exception:  # noqa: BLE001
                pass
        try:
            await client.call("input.disengage", {"lease": lease})
        except Exception:  # noqa: BLE001
            pass
        out["player1"] = await player()
        (a.out / "_tmp.png").unlink(missing_ok=True)
        (a.out / "probe.json").write_text(json.dumps(out, indent=1, default=str))
        frames.close()
        await client.close()
    # summary
    print(json.dumps({"root": out.get("root"), "tick_blockEntities": out.get("tick_blockEntities"), "render_level": out.get("render_level"), "nav_fail": out.get("nav_fail")}, indent=1)[:4000])
    sc = out.get("scenario") or {}
    anchors = (sc.get("setup") or {}).get("anchors") or sc.get("anchors") or {}
    pos = (out.get("player0") or {}).get("pos")
    if pos and anchors:
        for k, v in anchors.items():
            if isinstance(v, dict) and v.get("pos") and k in ("bastion", "fortress", "structure"):
                tx, _, tz = v["pos"]
                print(f"anchor {k}: {v['pos']} bearing {bearing(pos[0], pos[2], tx, tz):.0f} distance {math.hypot(tx - pos[0], tz - pos[2]):.0f}")
    for s in out.get("sweep", []):
        ex = s.get("extra") or [{}]
        med = lambda k: (float(np.median([x[k] for x in ex if x.get(k) is not None])) if any(x.get(k) is not None for x in ex) else None)
        print(f"yaw {s['yaw']:7.1f}  be/parent {s['blockentities_pct']}  be/total {med('be_total')}  entities/parent {med('ent_parent')}  entities/total {med('ent_total')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
