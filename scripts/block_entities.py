"""List chests and spawners in a world's Nether region files within <radius> of (x, z), with distance and yaw (offline truth for
the pie-ray bench; never used by the agent). Usage: python scripts/block_entities.py <world dir> <x> <z> <radius>"""
import io, math, os, struct, sys, zlib
import nbtlib
world, cx, cz, radius = sys.argv[1], float(sys.argv[2]), float(sys.argv[3]), float(sys.argv[4])
reg = os.path.join(world, "DIM-1", "region")
found = []
for fn in os.listdir(reg):
    if not fn.endswith(".mca"):
        continue
    data = open(os.path.join(reg, fn), "rb").read()
    if len(data) < 8192:
        continue
    for i in range(1024):
        off = int.from_bytes(data[i * 4:i * 4 + 3], "big")
        if off == 0:
            continue
        p = off * 4096
        length = struct.unpack(">I", data[p:p + 4])[0]
        comp = data[p + 4]
        raw = data[p + 5:p + 4 + length]
        try:
            blob = zlib.decompress(raw) if comp == 2 else None
        except zlib.error:
            continue
        if blob is None:
            continue
        nbt = nbtlib.File.parse(io.BytesIO(blob))
        level = nbt.get("Level") or nbt[""].get("Level") if hasattr(nbt, "get") else None
        if level is None:
            continue
        for te in level.get("TileEntities", []):
            tid = str(te.get("id"))
            if "chest" in tid or "spawner" in tid:
                x, y, z = int(te["x"]), int(te["y"]), int(te["z"])
                d = math.hypot(x + 0.5 - cx, z + 0.5 - cz)
                if d <= radius:
                    yaw = math.degrees(math.atan2(-(x + 0.5 - cx), z + 0.5 - cz))
                    found.append((round(d), round(yaw), tid, x, y, z))
for row in sorted(found):
    print(row)
print("count", len(found))
