"""Score every DROP AHEAD stop of a run against its saved world (offline; nothing talks to the game).

    PYTHONPATH=. .venv/bin/python scripts/drop_truth.py <attempt dir> <out.json> [world name]

For each stop: the true pose from the oracle samples at the action's IGT, then (a) the terrain truth along the path
(is there a drop of more than PROBE_DROP within the stop distance?) and (b) the probe's own decision procedure re-run
with exact rays through the true blocks. Live stop + simulated pass = a read problem; both stop on safe ground = a
logic problem; terrain drop = a correct stop.
"""
import bisect
import collections
import json
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, ".")
from rsg.live.world_files import WorldReader  # noqa: E402
from rsg.commander.direct_skill import PROBE_COARSE, PROBE_PITCHES, PROBE_DROP, PROBE_MARGIN, EYE  # noqa: E402

A = Path(sys.argv[1])
W = WorldReader(Path.home() / "Library/Application Support/minecraft-rsg-practice", sys.argv[3] if len(sys.argv) > 3 else "RSG-2")
PASS = re.compile(r"(^|:)(air|cave_air|void_air|water|lava|bubble_column)$")
PLANT = re.compile(r"(grass|fern|flower|tulip|orchid|allium|bluet|daisy|poppy|dandelion|cornflower|lily_of_the_valley|rose_bush|lilac|peony|sunflower|dead_bush|sapling|sugar_cane|sweet_berry_bush|mushroom|vine|snow)$")


def bid(x, y, z):
    b = W.block(x, y, z)
    return None if b is None else b[0].removeprefix("minecraft:")


def solid(i):
    return i is not None and not PASS.search(i) and not (PLANT.search(i) and not i.endswith("grass_block") and i != "snow_block")


def ray(eye, yaw, pitch, maxd=20.0):
    """First non-passable block along the ray (plants count: the crosshair outline hits them). DDA, exact."""
    ry, rp = math.radians(yaw), math.radians(pitch)
    d = (-math.sin(ry) * math.cos(rp), -math.sin(rp), math.cos(ry) * math.cos(rp))
    p = list(eye)
    cell = [math.floor(c) for c in p]
    step = [1 if v > 0 else -1 for v in d]
    tmax, tdel = [], []
    for i in range(3):
        if abs(d[i]) < 1e-12:
            tmax.append(math.inf); tdel.append(math.inf)
        else:
            nb = cell[i] + (1 if d[i] > 0 else 0)
            tmax.append((nb - p[i]) / d[i]); tdel.append(abs(1 / d[i]))
    t = 0.0
    while t < maxd:
        i = min(range(3), key=lambda k: tmax[k])
        t = tmax[i]
        cell[i] += step[i]
        tmax[i] += tdel[i]
        b = bid(*cell)
        if b is None:
            return None, None, "unsaved"
        if not PASS.search(b):
            hit = (p[0] + d[0] * t, p[1] + d[1] * t, p[2] + d[2] * t)
            face = ("top" if step[1] < 0 else "bottom") if i == 1 else "side"
            return tuple(cell), b, face
    return None, None, "none"


def sim_probe(pos, yaw):
    """The probe's decision (direct_skill._near_ground + _ground_ahead) on exact rays. Returns (stop?, near, why)."""
    lvl = math.floor(pos[1] + 1e-6) - 1
    eye = (pos[0], pos[1] + EYE, pos[2])
    ok = True
    d = None
    for pt in PROBE_COARSE:
        c, b, face = ray(eye, yaw, pt)
        on_plant = c is not None and c[1] == lvl + 1 and PLANT.search(b or "")
        if c is None or not (on_plant or (c[1] == lvl and face == "top")):
            ok = False
            break
        d = math.hypot(c[0] + .5 - pos[0], c[2] + .5 - pos[2])
    if ok:
        return False, d, "coarse ok"
    near, prev, side = None, None, None
    why = ""
    for pt in PROBE_PITCHES:
        c, b, face = ray(eye, yaw, pt)
        if c is None:
            why = f"no target at {pt}"; break
        dd = math.hypot(c[0] + .5 - pos[0], c[2] + .5 - pos[2])
        if c[1] == lvl + 1 and PLANT.search(b):
            near = max(near or 0, dd); prev = 0; continue
        if c[1] == lvl + 1:
            if face == "top":
                return False, max(near or 0, dd + .5), "step"
            side = side if side is not None else dd
            continue
        if c[1] > lvl or side is not None:
            return False, max(near or 0, (side if side is not None else dd) - .5), "wall"
        drop = lvl - c[1]
        if drop > PROBE_DROP:
            why = f"drop {drop} at {pt} ({b})"; break
        if face != "top":
            why = f"side face of {b} at pitch {pt} (y {c[1]}, lvl {lvl})"; break
        if prev is not None and drop > prev:
            near = max(near or 0, min(dd, (near or 0) + 1.5)); why = f"step down at {pt}"; break
        near = max(near or 0, dd); prev = drop
    if side is not None:
        return False, max(near or 0, side - .5), "wall"
    stop = not (near is not None and near >= PROBE_MARGIN + 0.6)
    return stop, near, why


def terrain_truth(pos, yaw, reach=2.0):
    """Walking the path out to `reach` blocks: the first sample whose standing level is more than PROBE_DROP below."""
    F = math.floor(pos[1] + 1e-6)
    ry = math.radians(yaw)
    for k in range(3, int(reach * 10) + 1):
        t = k / 10
        x, z = math.floor(pos[0] - math.sin(ry) * t), math.floor(pos[2] + math.cos(ry) * t)
        if solid(bid(x, F + 1, z)) or solid(bid(x, F, z)):
            return "wall/step", t
        for dy in range(1, PROBE_DROP + 2):
            b = bid(x, F - dy, z)
            if b is None:
                return "unsaved", t
            if b in ("water",):
                return "water", t
            if b == "lava":
                return "LAVA", t
            if solid(b):
                break
        else:
            return "DROP", t
    return "ground", reach


rows = [json.loads(l) for l in open(A / "commander.jsonl") if '"direct_action"' in l]
orc = []
for l in open(A / "oracle.jsonl"):
    try:
        o = json.loads(l)
    except Exception:
        continue
    if o.get("pos") and o.get("igt_ticks") is not None:
        orc.append(o)
ticks = [o["igt_ticks"] for o in orc]
out = collections.Counter()
why = collections.Counter()
ex = []
for r in rows:
    det = (r.get("detail") or "") + (r.get("effects") or "")
    if "DROP AHEAD" not in det:
        continue
    T = round(float(r.get("igt_s") or 0) * 20)
    i = min(bisect.bisect_left(ticks, T), len(orc) - 1)
    o = orc[i]
    pos, yaw = o["pos"], float(o["yaw"])
    m = re.search(r"facing (-?[\d.]+)/(-?[\d.]+) -> (-?[\d.]+)/", r.get("effects") or "")
    if m:
        yaw = float(m.group(3))  # the move's own yaw (the oracle sample can lag a look)
    tt, td = terrain_truth(pos, yaw)
    stop, near, w = sim_probe(pos, yaw)
    sneak = o.get("sneaking")
    ground = o.get("on_ground")
    key = ("TRUE drop" if tt in ("DROP", "LAVA") else "water" if tt == "water" else "unsaved" if tt == "unsaved"
           else ("logic: sim stops on safe ground" if stop else "read: sim passes"))
    out[key] += 1
    if key.startswith("logic"):
        why[re.sub(r"\d+(\.\d+)?", "N", w)[:70]] += 1
    if len(ex) < 400:
        ex.append({"d": r.get("decision"), "key": key, "pos": [round(v, 2) for v in pos], "yaw": round(yaw), "on_ground": ground, "sneak": sneak,
                   "terrain": (tt, td), "sim": (stop, None if near is None else round(near, 2), w), "label": r.get("label"), "note": (r.get("detail") or "")[:140]})
print(dict(out))
print("logic reasons:", why.most_common(10))
on_ground = collections.Counter((e["key"], e["on_ground"]) for e in ex)
print("by on_ground:", dict(on_ground))
json.dump(ex, open(sys.argv[2], "w"), indent=1)
