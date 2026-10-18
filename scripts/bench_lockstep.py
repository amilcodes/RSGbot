"""Live micro-bench of the lockstep (TAS-style) harness on an idle practice instance (TRAINING only).

Under tick.freeze it measures what costs game ticks and what does not: a camera turn, a key held over a stepped
tick.step N, a 1-tick attack click, F5 (perspective), and the wall time of each.
Usage: PYTHONPATH=. .venv/bin/python scripts/bench_lockstep.py --instance 1 [--explore]
"""
from __future__ import annotations

import argparse, asyncio, json, time
from types import SimpleNamespace

from rsg.practice.oracle_cli import make_client

GLFW = {"w": 87, "f5": 294, "space": 32, "tab": 258, "enter": 257}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--explore", action="store_true")
    a = ap.parse_args()
    client = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=a.instance, input=True, op=""), None)
    await client.connect()
    out: dict = {}
    lease = None
    try:
        eng = await client.call("input.engage", {})
        lease = eng.get("lease")
        async def ev(*events):
            return await client.call("input.events", {"lease": lease, "events": list(events)})

        async def beat():  # the lease lapses after 500 ms without input
            while True:
                await asyncio.sleep(0.2)
                try:
                    await client.call("input.heartbeat", {"lease": lease, "held": held, "held_buttons": held_buttons})
                except Exception:  # noqa: BLE001
                    pass
        held: list = []
        held_buttons: list = []
        hb = asyncio.create_task(beat())
        st = await client.call("input.status", {})
        if st.get("screen") == "class_418":  # the death screen: Tab to Respawn, Enter
            for k in ("tab", "enter"):
                await ev({"t": "key", "code": GLFW[k], "action": "down"}, {"t": "key", "code": GLFW[k], "action": "up"})
                await asyncio.sleep(0.4)
            await asyncio.sleep(1.5)
            out["respawn"] = (await client.call("input.status", {})).get("screen")
        async def ticks():
            s = await client.call("tick.status")
            return s.get("server_tick"), s.get("client_tick")
        async def player():
            p = await client.state_player(inventory=False)
            p = p if isinstance(p, dict) else p.model_dump()
            return p
        await client.call("tick.freeze")
        await asyncio.sleep(0.3)
        out["frozen"] = await client.call("tick.status")
        if a.explore:
            out["frame_status"] = await client.call("frame.status")
            p0 = await player(); t0 = await ticks()
            await ev({"t": "look", "dx": 300, "dy": 0})
            await asyncio.sleep(0.5)
            p1 = await player(); t1 = await ticks()
            out["look_frozen"] = {"yaw_before": p0.get("yaw"), "yaw_after_0.5s": p1.get("yaw"), "ticks_before": t0, "ticks_after": t1,
                                  "screen": p1.get("screen"), "input_status": await client.call("input.status", {})}
            r = await client.call("tick.step", {"n": 1, "wait": True, "lockstep": True, "await_frame": True})
            p2 = await player()
            out["after_1_step"] = {"yaw": p2.get("yaw"), "step": r}
            return
        from pathlib import Path
        import numpy as np
        from PIL import Image
        from rsg.practice.instances import game_dir_for
        from rsg.shell.mod_frames import ModFrameClient, endpoint_from_config, read_mod_config
        fc = ModFrameClient(endpoint_from_config(read_mod_config(game_dir_for(a.instance))))
        await asyncio.to_thread(fc.connect)
        shots: list = []

        async def grab(label):
            f = await asyncio.to_thread(fc.get, scale=4)
            shots.append((label, f.pixels))
            return f.frame

        async def frame_no():
            return (await client.call("input.status", {})).get("frame")

        async def wait_frames(k, timeout=3.0):
            f0 = await frame_no(); t = time.monotonic()
            while time.monotonic() - t < timeout:
                if (await frame_no() or 0) >= (f0 or 0) + k:
                    return (time.monotonic() - t) * 1000
                await asyncio.sleep(0.01)
            return None

        # steps on their own session: a long tick.step blocks its session, and the input lease lapses after 500 ms
        stepper = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=a.instance, input=False, op=""), None)
        await stepper.connect()

        async def step(n):
            return await stepper.call("tick.step", {"n": n, "wait": True, "lockstep": True, "await_frame": True})

        async def key(name, action):
            await ev({"t": "key", "code": GLFW[name], "action": action})

        # 1. a camera turn while frozen: game ticks used, and how long until a frame shows it
        t0 = await ticks(); await grab("turn: before")
        tw = time.monotonic()
        await ev({"t": "look", "dx": 600, "dy": 0})
        ms = await wait_frames(2)
        await grab("turn: +90 yaw, frozen, 2 frames later")
        out["1_frozen_turn"] = {"ticks_used": [x - y for x, y in zip(await ticks(), t0)], "ms_until_2_frames": ms, "total_ms": (time.monotonic() - tw) * 1000}
        # 2. F5 while frozen, then with one stepped tick (key bindings are read on the client tick)
        t0 = await ticks()
        await key("f5", "down"); await key("f5", "up")
        await wait_frames(2); await grab("F5 pressed, frozen (no tick)")
        r = await step(1); await grab("F5 + 1 tick (third person, back)")
        await key("f5", "down"); await key("f5", "up"); r2 = await step(1); await grab("F5 again + 1 tick (front view: behind you)")
        await key("f5", "down"); await key("f5", "up"); r3 = await step(1); await grab("F5 again + 1 tick (first person)")
        out["2_f5"] = {"ticks_used": [x - y for x, y in zip(await ticks(), t0)], "step_wall_ms": [r.get("wall_ms_elapsed"), r2.get("wall_ms_elapsed"), r3.get("wall_ms_elapsed")]}
        # 3. walk: W held over one 20-tick stepped request
        p0 = await player(); t0 = await ticks()
        held[:] = [GLFW["w"]]; await key("w", "down"); r = await step(20); await key("w", "up"); held[:] = []
        p1 = await player()
        d = sum((u - v) ** 2 for u, v in zip(p1["pos"], p0["pos"])) ** 0.5
        out["3_walk_20"] = {"ticks_used": [x - y for x, y in zip(await ticks(), t0)], "moved_blocks": round(d, 3), "expected_walk_blocks": round(20 * 0.21585, 2), "wall_ms": r.get("wall_ms_elapsed"), "degraded": r.get("degraded_ticks")}
        await grab("after the 20-tick walk")
        # 4. a per-tick control loop: twenty 1-tick steps
        ws = []
        for _ in range(20):
            r = await step(1); ws.append(r.get("wall_ms_elapsed"))
        out["4_twenty_1tick_steps_wall_ms"] = {"median": sorted(ws)[10], "max": max(ws), "all": ws}
        # 5. attack: look straight down, hold attack over stepped ticks, see the block below break
        await ev({"t": "look", "dx": 0, "dy": 2000}); await wait_frames(2)
        p0 = await player(); x, y, z = (int(__import__("math").floor(v)) for v in p0["pos"])
        b0 = await client.call("state.blocks", {"min": [x, y - 1, z], "max": [x, y - 1, z], "limit": 2})
        t0 = await ticks()
        held_buttons.append(0); await ev({"t": "button", "button": 0, "action": "down"})
        broke_at = None
        for k in range(1, 61):
            await step(1)
            b = await client.call("state.blocks", {"min": [x, y - 1, z], "max": [x, y - 1, z], "limit": 2})
            if not b.get("blocks") or b["blocks"][0].get("id") != (b0.get("blocks") or [{}])[0].get("id"):
                broke_at = k; break
        held_buttons.clear(); await ev({"t": "button", "button": 0, "action": "up"})
        out["5_break_block_below"] = {"block": (b0.get("blocks") or [{}])[0].get("id"), "broke_after_ticks": broke_at, "ticks_used": [x2 - y2 for x2, y2 in zip(await ticks(), t0)]}
        await ev({"t": "look", "dx": 0, "dy": -2000})
        await wait_frames(2)
        # contact sheet for the operator
        outdir = Path("../live/bench"); outdir.mkdir(exist_ok=True)
        from PIL import ImageDraw
        tiles = []
        for label, px in shots:
            im = Image.fromarray(px[..., ::-1] if px.shape[-1] == 3 else px).convert("RGB")
            im = im.resize((480, int(480 * im.height / im.width)))
            ImageDraw.Draw(im).rectangle([0, 0, 480, 18], fill=(0, 0, 0)); ImageDraw.Draw(im).text((4, 3), label, fill=(255, 255, 0))
            tiles.append(im)
        cols = 2; rows = (len(tiles) + 1) // 2; h = tiles[0].height
        sheet = Image.new("RGB", (480 * cols, h * rows))
        for i, im in enumerate(tiles):
            sheet.paste(im, ((i % cols) * 480, (i // cols) * h))
        sheet.save(outdir / "lockstep_bench.png")
        out["sheet"] = str(outdir / "lockstep_bench.png")
        fc.close()
        await stepper.close()
    finally:
        try:
            if lease:
                hb.cancel()
                await client.call("input.release_all", {})
            await client.call("tick.unfreeze")
        finally:
            print(json.dumps(out, indent=1, default=str)[:6000])
            await client.close()


if __name__ == "__main__":
    asyncio.run(main())
