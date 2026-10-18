"""Debug: does holding attack over stepped (lockstep) ticks break the block under the crosshair? TRAINING only."""
import asyncio, json, math
from types import SimpleNamespace
from rsg.practice.oracle_cli import make_client

async def main():
    mk = lambda inp: make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=1, input=inp, op=""), None)
    c, s = mk(True), mk(False)
    await c.connect(); await s.connect()
    lease = (await c.call("input.engage", {}))["lease"]
    held_b = []
    async def beat():
        while True:
            await asyncio.sleep(0.15)
            try: await c.call("input.heartbeat", {"lease": lease, "held": [], "held_buttons": held_b})
            except Exception as e: print("hb", e)
    hb = asyncio.create_task(beat())
    ev = lambda *e: c.call("input.events", {"lease": lease, "events": list(e)})
    step = lambda n: s.call("tick.step", {"n": n, "wait": True, "lockstep": True, "await_frame": True})
    out = {}
    try:
        await s.call("tick.freeze"); await asyncio.sleep(0.2)
        await ev({"t": "look", "dx": 0, "dy": 2000}); await asyncio.sleep(0.3); await step(1)
        p = await c.state_player(inventory=False); p = p if isinstance(p, dict) else p.model_dump()
        x, y, z = (math.floor(v) for v in p["pos"])
        out["pitch_after_look"] = p.get("pitch"); out["pos"] = p["pos"]
        blk = lambda: c.call("state.blocks", {"min": [x, y - 1, z], "max": [x, y - 1, z], "limit": 2})
        out["block_before"] = (await blk()).get("blocks")
        held_b.append(0); await ev({"t": "button", "button": 0, "action": "down"}); await asyncio.sleep(0.2)
        st = await c.call("input.status", {})
        out["after_press"] = {k: st.get(k) for k in ("held_buttons", "applied_held", "screen", "focused")} | {"counters": st.get("counters")}
        for k in range(40):
            await step(1)
        out["block_after_40"] = (await blk()).get("blocks")
        out["player_after"] = {k: (p2 := await c.state_player(inventory=False)) and (p2 if isinstance(p2, dict) else p2.model_dump()).get(k) for k in ("pitch", "pos")}
        held_b.clear(); await ev({"t": "button", "button": 0, "action": "up"})
        await ev({"t": "look", "dx": 0, "dy": -1000}); await asyncio.sleep(0.2)
    finally:
        hb.cancel()
        await c.call("input.release_all", {}); await s.call("tick.unfreeze")
        print(json.dumps(out, indent=1, default=str))
        await c.close(); await s.close()

asyncio.run(main())
