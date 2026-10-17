"""rsg.live.open_floor: the open-spot pick over a state.blocks answer."""

from rsg.live.open_floor import OpenFloor, pick_spot


def _slab(floor_y=40, x0=-12, x1=12, z0=-12, z1=12, extra=()):
    out = [{"pos": [x, floor_y, z], "id": "minecraft:warped_nylium"} for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)]
    out += [{"pos": list(p), "id": i} for p, i in extra]
    return out


def test_it_picks_the_open_middle_away_from_lava_and_walls():
    # a wall of netherrack along x=-12..-6 (3 high) and a lava pool at x=10..12: the pick is open nylium, 10+ from lava
    wall = [((x, y, z), "minecraft:netherrack") for x in range(-12, -5) for y in (41, 42, 43) for z in range(-12, 13)]
    lava = [((x, 40, z), "minecraft:lava") for x in (10, 11, 12) for z in range(-2, 3)]
    spot = pick_spot(_slab(extra=wall + lava), (-9.5, 41.0, 0.5), OpenFloor(around=4))
    assert spot is not None
    x, y, z = spot["floor"]
    assert y == 40 and -5 <= x and min(abs(x - lx) for lx in (10, 11, 12)) >= 0
    assert spot["lava_distance"] >= 10 and spot["open_share"] >= 0.6


def test_roots_do_not_block_and_a_roofed_floor_is_refused():
    roots = [((x, 41, z), "minecraft:warped_roots") for x in range(-12, 13) for z in range(-12, 13)]
    roof = [((x, 43, z), "minecraft:warped_wart_block") for x in range(-12, 13) for z in range(-12, 13)]
    assert pick_spot(_slab(extra=roots), (0.5, 41.0, 0.5), OpenFloor()) is not None
    assert pick_spot(_slab(extra=roof), (0.5, 41.0, 0.5), OpenFloor()) is None  # 2 air above, not 3


def test_nothing_open_returns_none():
    assert pick_spot([{"pos": [0, 40, 0], "id": "minecraft:warped_nylium"}], (0.5, 41.0, 0.5), OpenFloor()) is None


def test_dense_places_ranks_the_thick_floor_first_and_keeps_them_apart():
    from rsg.live.open_floor import dense_places

    thick = [{"pos": [x, 80, z]} for x in range(100, 116) for z in range(0, 16)]
    thin = [{"pos": [x, 40, z]} for x in range(-20, -16) for z in range(0, 4)]
    places = dense_places(thick + thin, 3)
    assert 100 <= places[0][0] <= 116 and 76 <= places[0][1] <= 84
    assert any(p[1] < 50 for p in places)


async def test_biome_start_locates_force_loads_picks_and_releases():
    from rsg.live.open_floor import BiomeStart, move_to_biome

    cmds: list[str] = []

    async def command(line):
        cmds.append(line)
        if "positioned" in line and "locatebiome" in line:
            return {"feedback": ["The nearest minecraft:nether_wastes is at [100, ~, -50] (0 blocks away)"]}
        if "locatebiome" in line:
            return {"feedback": ["The nearest minecraft:nether_wastes is at [100, ~, -50] (73 blocks away)"]}
        return {"feedback": []}

    class C:
        async def state_blocks(self, **a):
            if a.get("limit") == 1:
                return {"matched": 5000, "blocks": [], "dimension": "minecraft:the_nether"}
            if a["max"][1] - a["min"][1] == 2:  # the body cells re-read before the teleport
                x, y, z = a["min"]
                return {"blocks": [{"pos": [x, y, z], "id": "minecraft:netherrack"}], "dimension": "minecraft:the_nether"}
            y0 = a["min"][1] + 6
            if y0 != 60:
                return {"blocks": [], "dimension": "minecraft:the_nether"}
            return {"blocks": [{"pos": [x, 59, z], "id": "minecraft:netherrack"} for x in range(68, 133) for z in range(-82, -17)],
                    "dimension": "minecraft:the_nether"}

    out = await move_to_biome(C(), command, BiomeStart(load_s=0.0))
    assert out["spot"]["floor"][1] == 59
    assert out["spot"]["roofed"] is False  # no roof anywhere: the open floor is taken, not the start failed (Wastes-10)
    assert any(c.startswith("/execute in minecraft:the_nether run tp @a") for c in cmds)
    assert any("forceload add" in c for c in cmds) and any("forceload remove" in c for c in cmds)
    # the search runs in spectator mode (the world runs meanwhile: WastesB-6 died to a ghast before its first decision)
    assert cmds[0] == "/gamemode spectator @a" and cmds[-1] == "/gamemode survival @a"
    assert cmds.index(next(c for c in cmds if "forceload remove" in c)) < cmds.index(next(c for c in cmds if " tp @a" in c))
    assert sum("run locatebiome" in c and "positioned ~" in c for c in cmds) == 4  # four more origins, one area (same point)


def test_a_ceiling_requirement_prefers_roofed_floor():
    floor = [{"pos": [x, 40, z], "id": "minecraft:netherrack"} for x in range(-12, 13) for z in range(-12, 13)]
    roof = [{"pos": [x, 45, z], "id": "minecraft:netherrack"} for x in range(0, 13) for z in range(-12, 13)]  # east half roofed
    cfg = OpenFloor(floors=("minecraft:netherrack",), min_open=0.5)
    spot = pick_spot(floor + roof, (0.5, 41.0, 0.5), cfg, ceiling=6)
    assert spot is not None and spot["floor"][0] >= 0  # x=-1 has only 10 of 25 cells roofed
    assert pick_spot(floor, (0.5, 41.0, 0.5), cfg, ceiling=6) is None


async def test_a_roofed_floor_in_a_later_area_beats_an_open_one():
    from rsg.live.open_floor import BiomeStart, move_to_biome

    cmds: list[str] = []

    async def command(line):
        cmds.append(line)
        if "positioned" in line and "locatebiome" in line and "positioned ~" not in line:
            return {"feedback": ["The nearest minecraft:nether_wastes is at [0, ~, 0] (0 blocks away)"]}
        if "positioned ~128 ~ ~0" in line:
            return {"feedback": ["The nearest minecraft:nether_wastes is at [300, ~, 0] (200 blocks away)"]}
        if "locatebiome" in line:
            return {"feedback": ["The nearest minecraft:nether_wastes is at [0, ~, 0] (73 blocks away)"]}
        return {"feedback": []}

    class C:
        async def state_blocks(self, **a):
            if a.get("limit") == 1:
                return {"matched": 5000, "blocks": [], "dimension": "minecraft:the_nether"}
            x0 = a["min"][0]
            if a["max"][1] - a["min"][1] == 2:
                x, y, z = a["min"]
                return {"blocks": [{"pos": [x, y, z], "id": "minecraft:netherrack"}], "dimension": "minecraft:the_nether"}
            if a["min"][1] + 6 != 60:
                return {"blocks": [], "dimension": "minecraft:the_nether"}
            cx = 0 if x0 < 150 else 300
            floor = [{"pos": [x, 59, z], "id": "minecraft:netherrack"} for x in range(cx - 32, cx + 33) for z in range(-32, 33)]
            roof = [{"pos": [x, 64, z], "id": "minecraft:netherrack"} for x in range(cx - 32, cx + 33) for z in range(-32, 33)] if cx == 300 else []
            return {"blocks": floor + roof, "dimension": "minecraft:the_nether"}

    out = await move_to_biome(C(), command, BiomeStart(load_s=0.0))
    assert out["spot"]["roofed"] is True and out["spot"]["floor"][0] > 150, out["spot"]
    assert sum(" tp @a" in c for c in cmds) == 1
