"""Collect auto-labelled frames of mobs for the fight detector (TRAINING, bench worlds only: it runs commands).

Each episode: a random surface spot near the player (spreadplayers), a random time of day, the old mobs cleared, 1-5
random mobs summoned 2-20 blocks away, the player immune to damage (resistance) so mobs behave naturally (zombies
walk in, skeletons shoot). Then ~12 shots: the camera turned (frozen, through the mod's input) toward a mob with
jitter or at random, a few ticks stepped so mobs move, then the mod's label snapshot (boxes projected with the
frame's own matrices, visibility by ray sampling) and the frame itself (the mod's frame socket). Saved as
<out>/images/<ep>_<k>.jpg and <out>/labels/<ep>_<k>.txt (class x0 y0 x1 y1, normalised), plus classes.json.

    PYTHONPATH=. .venv/bin/python scripts/collect_mob_frames.py --instance 1 --out ../live/datasets/mobs_v1 --episodes 200
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np

CLASSES = ["zombie", "skeleton", "spider", "creeper", "enderman", "witch", "passive"]
POOL = {
    "zombie": ["zombie", "husk", "drowned", "zombie_villager"],
    "skeleton": ["skeleton", "stray"],
    "spider": ["spider", "cave_spider"],
    "creeper": ["creeper"],
    "enderman": ["enderman"],
    "witch": ["witch"],
    "passive": ["pig", "cow", "sheep", "chicken", "villager", "horse", "wolf"],
}
WEIGHTS = {"zombie": 3, "skeleton": 3, "spider": 2, "creeper": 2, "enderman": 1, "witch": 1, "passive": 2}
TYPE2CLS = {f"minecraft:{t}": c for c, ts in POOL.items() for t in ts}
DEG_PER_COUNT = 0.15  # look counts at the default sensitivity (bench 2026-10-18: 300 counts = 45 degrees)
WIDTH = 640


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--out", required=True)
    ap.add_argument("--episodes", type=int, default=200)
    ap.add_argument("--shots", type=int, default=12)
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    rng = random.Random(a.seed)
    out = Path(a.out)
    (out / "images").mkdir(parents=True, exist_ok=True)
    (out / "labels").mkdir(parents=True, exist_ok=True)
    (out / "classes.json").write_text(json.dumps(CLASSES))

    from rsg.practice.instances import game_dir_for
    from rsg.practice.oracle_cli import make_client
    from rsg.shell.mod_frames import ModFrameClient, endpoint_from_config, read_mod_config
    from rsg.training.practice_labels import PracticeLabelFrame

    c = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=a.instance, input=True, op=""), None)
    await c.connect()
    st = make_client(SimpleNamespace(mode="training", port=None, game_dir=None, instance=a.instance, input=False, op=""), None)
    await st.connect()
    fc = ModFrameClient(endpoint_from_config(read_mod_config(game_dir_for(a.instance))))
    await asyncio.to_thread(fc.connect)
    lease = (await c.call("input.engage", {}))["lease"]
    stop = asyncio.Event()

    async def beat() -> None:
        while not stop.is_set():
            await asyncio.sleep(0.2)
            try:
                await c.call("input.heartbeat", {"lease": lease, "held": [], "held_buttons": []})
            except Exception:  # noqa: BLE001
                pass

    hb = asyncio.create_task(beat())
    cmd = lambda line: c.world_command(line)  # noqa: E731
    stats = {"frames": 0, "boxes": {k: 0 for k in CLASSES}, "empty": 0}
    t_start = time.time()
    try:
        await c.call("labels.configure", {"categories": ["entity"], "every_n_frames": 1, "max_entity_distance": 48.0, "occlusion_samples": 9})
        for line in ("/gamerule doMobSpawning false", "/gamerule mobGriefing false", "/weather clear",
                     "/effect give @a minecraft:resistance 1000000 255 true", "/effect give @a minecraft:saturation 1000000 1 true",
                     "/effect give @a minecraft:regeneration 1000000 2 true"):
            await cmd(line)
        await st.call("tick.unfreeze")
        for ep in range(a.episodes):
            await st.call("tick.unfreeze")
            for line in ("execute as @a at @a run kill @e[type=!minecraft:player,distance=..80]",
                         "execute as @a at @a run spreadplayers ~ ~ 0 40 false @s",
                         f"/time set {rng.choice([1000, 3000, 6000, 9000, 12500, 13500, 16000, 18000, 21000, 23500])}"):
                await cmd(line)
            await asyncio.sleep(1.5)  # chunks around the new spot
            k = rng.randint(1, 5)
            for _ in range(k):
                cls = rng.choices(list(WEIGHTS), weights=list(WEIGHTS.values()))[0]
                typ = rng.choice(POOL[cls])
                d, ang = rng.uniform(2.0, 20.0), rng.uniform(0, 2 * math.pi)
                nbt = "{PersistenceRequired:1b}" if cls == "passive" else "{PersistenceRequired:1b,IsBaby:0b}"
                await cmd(f"execute as @a at @a run summon minecraft:{typ} ~{d * math.cos(ang):.1f} ~1 ~{d * math.sin(ang):.1f} {nbt}")
            await asyncio.sleep(0.6)
            await st.call("tick.freeze")
            for shot in range(a.shots):
                await st.call("tick.step", {"n": rng.randint(3, 15), "wait": True, "lockstep": True, "await_frame": True})
                pl = await c.state_player(inventory=False)
                pl = pl if isinstance(pl, dict) else pl.model_dump()
                ents = [e for e in ((await c.call("state.entities", {"radius": 40, "include_items": False})).get("entities") or []) if e.get("type") in TYPE2CLS]
                yaw0, pitch0 = float(pl.get("yaw") or 0.0), float(pl.get("pitch") or 0.0)
                if ents and rng.random() < 0.75:
                    e = rng.choice(ents)
                    eye = [pl["pos"][0], pl["pos"][1] + 1.62, pl["pos"][2]]
                    dx, dz = e["pos"][0] - eye[0], e["pos"][2] - eye[2]
                    dy = e["pos"][1] + 0.9 - eye[1]
                    yaw = math.degrees(math.atan2(-dx, dz)) + rng.gauss(0, 12)
                    pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz))) + rng.gauss(0, 6)
                else:
                    yaw, pitch = yaw0 + rng.uniform(-180, 180), rng.uniform(-30, 40)
                dyaw = ((yaw - yaw0 + 180) % 360) - 180
                dpitch = max(-89.0, min(89.0, pitch)) - pitch0
                await c.call("input.events", {"lease": lease, "events": [{"t": "look", "dx": int(round(dyaw / DEG_PER_COUNT)), "dy": int(round(dpitch / DEG_PER_COUNT))}]})
                await asyncio.sleep(0.25)  # frozen: the render thread turns the camera on the next frames
                lab = PracticeLabelFrame.from_push(await c.call("labels.snapshot", {"categories": ["entity"]}))
                fr = await asyncio.to_thread(fc.get, scale=1)
                if fr.frame is not None and lab.frame is not None and fr.frame < lab.frame:
                    await asyncio.sleep(0.15)
                    fr = await asyncio.to_thread(fc.get, scale=1)
                img = fr.pixels
                h, w = img.shape[:2]
                fbw, fbh = (lab.fb or [w, h])[:2] if getattr(lab, "fb", None) else (w, h)
                sx, sy = w / float(fbw), h / float(fbh)
                rows = []
                for b in lab.boxes or []:
                    cls = TYPE2CLS.get(str(getattr(b, "cls", "")).removeprefix("entity:"))
                    vis = getattr(b, "vis", None)
                    bb = getattr(b, "bbox_clipped", None)
                    if cls is None or bb is None or (vis is not None and vis < 0.25):
                        continue
                    x0, y0, x1, y1 = bb[0] * sx, bb[1] * sy, bb[2] * sx, bb[3] * sy
                    if (x1 - x0) * (y1 - y0) < 64:
                        continue
                    rows.append(f"{CLASSES.index(cls)} {x0 / w:.5f} {y0 / h:.5f} {x1 / w:.5f} {y1 / h:.5f}")
                    stats["boxes"][cls] += 1
                import cv2

                small = cv2.resize(img, (WIDTH, int(round(h * WIDTH / w))), interpolation=cv2.INTER_AREA)
                name = f"{a.seed:02d}{ep:04d}_{shot:02d}"
                cv2.imwrite(str(out / "images" / f"{name}.jpg"), small if small.shape[-1] == 3 else small[..., :3], [cv2.IMWRITE_JPEG_QUALITY, 90])
                (out / "labels" / f"{name}.txt").write_text("\n".join(rows))
                stats["frames"] += 1
                stats["empty"] += not rows
            await st.call("tick.unfreeze")
            if ep % 10 == 0:
                print(json.dumps({"episode": ep, "elapsed_s": round(time.time() - t_start), **stats}), flush=True)
    finally:
        stop.set()
        hb.cancel()
        try:
            await st.call("tick.unfreeze")
            await c.call("input.release_all", {})
            await c.call("labels.configure", {"reset": True})
        finally:
            fc.close()
            await c.close()
            await st.close()
    (out / "stats.json").write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats))


if __name__ == "__main__":
    asyncio.run(main())
