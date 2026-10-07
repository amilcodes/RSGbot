"""Spawn anchors (2026-10-07 16:48, the user watching both games): fresh-spawn segments started at
``spawn.structureless`` v0 (world spawn, ON the lava pool portal.lava_pool_cast generated there) or v1 (a
snowy peak at y 120), in worlds every terrain-changing scenario and every earlier S1 attempt had edited.

These tests pin the fix: S1 / S1b / the chop smoke default to the audited ``s1_clean`` set, far from every
terrain-changing scenario site; the arena teleports there after the scenario starts and restores the
anchor's site from its golden snapshot; the offline world reader and the audit classify what they see."""

from __future__ import annotations

import asyncio
import io
import math
import re
import zlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import nbtlib
import numpy as np
import pytest

from rsg.live import anchors as A
from rsg.live.arena import PracticeArena
from rsg.live.spec import ScenarioSetup, get_segment
from rsg.live.world_files import WorldReader, unpack_states

# -- the sets -------------------------------------------------------------------------------------------------------


def test_the_clean_set_has_at_least_eight_typical_anchors_with_a_dev_and_held_out_split() -> None:
    s = A.get_set("s1_clean")
    assert s.kind == "clean" and len(s.anchors) >= 8
    assert sorted(s.dev + s.held_out) == list(range(len(s.anchors)))
    assert set(s.default_for) >= {"S1_wood_to_stone", "S1b_iron_kit", "smoke.chop_tree"}
    typical = {"plains", "forest", "birch_forest", "wooded_hills", "sunflower_plains", "flower_forest"}
    assert {a.biome for a in s.anchors} <= typical
    assert len({a.id for a in s.anchors}) == len(s.anchors)
    for a in s.anchors:
        assert a.pos[1] - 1 < A.MAX_SURFACE_Y


def test_clean_anchors_are_far_from_every_terrain_changing_scenario_and_from_each_other() -> None:
    clean = A.get_set("s1_clean").anchors
    for a in clean:
        d, why = A.nearest_terrain_site(a.pos[0], a.pos[2])
        assert d >= A.MIN_TERRAIN_DISTANCE, f"{a.id} is {d:.0f} b from {why}"
        for name, p in A.LEGACY_SPAWNS.items():  # the old variants carry earlier attempts' leftovers
            assert math.hypot(a.pos[0] - p[0], a.pos[2] - p[2]) >= A.MIN_TERRAIN_DISTANCE, (a.id, name)
    for i, a in enumerate(clean):
        for b in clean[i + 1 :]:
            assert math.hypot(a.pos[0] - b.pos[0], a.pos[2] - b.pos[2]) >= 250, (a.id, b.id)


def test_stress_set_is_separate_and_never_a_default() -> None:
    s = A.get_set("s1_stress")
    assert s.kind == "stress" and s.default_for == ()
    assert {a.id for a in s.anchors} >= {"snowy_peak", "desert", "jungle", "swamp", "ocean_shore"}
    for a in s.anchors:
        for c in A.get_set("s1_clean").anchors:
            assert math.hypot(a.pos[0] - c.pos[0], a.pos[2] - c.pos[2]) >= 500, (a.id, c.id)


def test_full_runs_build_portals_away_from_the_clean_anchors_and_not_on_the_lava_pool() -> None:
    from rsg.live.spec import FULL_SPAWN_VARIANT

    assert FULL_SPAWN_VARIANT != 0
    v = A.LEGACY_SPAWNS[f"structureless.v{FULL_SPAWN_VARIANT}"]
    for c in A.get_set("s1_clean").anchors:
        assert math.hypot(v[0] - c.pos[0], v[2] - c.pos[2]) >= A.MIN_TERRAIN_DISTANCE
    for sid in ("FULL_from_spawn", "FULL_to_nether"):
        assert get_segment(sid).setup.variant == FULL_SPAWN_VARIANT and get_segment(sid).setup.anchor_set is None


def test_variant_origin_matches_the_mods_place_variant_origin() -> None:
    # Place.variantOrigin: variant 0 is world spawn; variant n is n * spacing out on bearing n * 137.5 deg
    assert A._variant_origin((-80, -16), 0, 400) == (-80.0, -16.0)
    x, z = A._variant_origin((0, 0), 1, 100)
    yaw = math.radians(137.50776405)
    assert (x, z) == pytest.approx((-math.sin(yaw) * 100, math.cos(yaw) * 100))
    assert A.nearest_terrain_site(-78, -15)[0] < 0  # the v0 lava pool site is AT world spawn


def test_fresh_spawn_segments_default_to_the_clean_set() -> None:
    for sid in ("S1_wood_to_stone", "S1b_iron_kit", "smoke.chop_tree"):
        assert get_segment(sid).setup.anchor_set == "s1_clean", sid


def test_ab_variant_pool_and_commander_split_follow_the_anchor_set() -> None:
    from rsg.commander.segments import SEGMENTS
    from rsg.live.parallel import variant_pool

    s = A.get_set("s1_clean")
    assert variant_pool("S1_wood_to_stone") == list(s.dev)
    assert variant_pool("S1b_iron_kit") == list(s.dev)
    assert variant_pool("S1_wood_to_stone", [8]) == [8]
    sp = SEGMENTS["S1_wood_to_stone"]
    assert sp.dev == s.dev and sp.held_out == s.held_out


# -- classification ----------------------------------------------------------------------------------------------------


def test_classify_flags_leftovers_surface_blocks_fluids_and_counts_trunks() -> None:
    pos = (0, 65, 0)
    blocks = [
        ((30, 65, 0), "minecraft:crafting_table"),
        ((70, 65, 0), "minecraft:obsidian"),  # beyond 64: ignored
        ((5, 64, 5), "minecraft:cobblestone"),  # at the surface: placed
        ((5, 40, 5), "minecraft:cobblestone"),  # deep: natural
        ((0, 64, 13), "minecraft:water"),  # 13 b: outside the fluid radius
        ((10, 65, 0), "minecraft:oak_log"), ((10, 66, 0), "minecraft:oak_log"),  # one trunk
        ((0, 65, 20), "minecraft:birch_log"),
    ]
    a = A.classify(pos, blocks, surface_y=64, ground="minecraft:grass_block", heights={(0, 0): 64, (3, 3): 66})
    assert [b["id"] for b in a.leftovers] == ["minecraft:crafting_table"]
    assert [b["pos"] for b in a.surface_placed] == [[5, 64, 5]]
    assert a.fluids == []
    assert [t["pos"] for t in a.trunks] == [[10, 65, 0], [0, 65, 20]]
    assert a.slope == 2 and a.contaminated and not a.clean
    assert any("leftover" in p for p in a.problems) and any("trees within" in p for p in a.problems)


def test_classify_clean_spot() -> None:
    logs = [((x, 65, 8), "minecraft:oak_log") for x in (-8, 0, 8)]
    a = A.classify((0, 65, 0), logs, surface_y=64, ground="minecraft:grass_block", heights={(0, 0): 64, (1, 0): 65})
    assert a.clean and a.as_dict()["nearest_tree"] == 8.0


def test_standing_on_water_or_lava_is_a_problem() -> None:
    a = A.classify((0, 69, 0), [((0, 68, 0), "minecraft:lava")], surface_y=68, ground="minecraft:lava")
    assert any("lava" in p for p in a.problems)


# -- the offline world reader -----------------------------------------------------------------------------------------


def _pack(indices: list[int], palette_len: int) -> list[int]:
    bits = max(4, math.ceil(math.log2(max(2, palette_len))))
    per = 64 // bits
    out = []
    for i in range(0, len(indices), per):
        v = 0
        for k, idx in enumerate(indices[i : i + per]):
            v |= idx << (k * bits)
        out.append(v - (1 << 64) if v >= 1 << 63 else v)
    return out


@pytest.mark.parametrize("n", [3, 17, 40])
def test_unpack_states_inverts_the_116_packing(n: int) -> None:
    rng = np.random.default_rng(n)
    idx = [int(v) for v in rng.integers(0, n, 4096)]
    assert unpack_states(_pack(idx, n), n).tolist() == idx


def _write_region(root: Path, cx: int, cz: int, sections: dict[int, dict[tuple[int, int, int], str]], biome: int) -> None:
    secs = []
    for sy, blocks in sections.items():
        names = ["minecraft:air"] + sorted(set(blocks.values()))
        idx = [0] * 4096
        for (x, y, z), b in blocks.items():
            idx[(y << 8) | (z << 4) | x] = names.index(b)
        secs.append(nbtlib.Compound({"Y": nbtlib.Byte(sy), "Palette": nbtlib.List[nbtlib.Compound]([nbtlib.Compound({"Name": nbtlib.String(n)}) for n in names]), "BlockStates": nbtlib.LongArray(_pack(idx, len(names)))}))
    level = nbtlib.Compound({"xPos": nbtlib.Int(cx), "zPos": nbtlib.Int(cz), "Status": nbtlib.String("full"), "Sections": nbtlib.List[nbtlib.Compound](secs), "Biomes": nbtlib.IntArray([biome] * 1024)})
    buf = io.BytesIO()
    nbtlib.File({"Level": level}).write(buf)
    payload = zlib.compress(buf.getvalue())
    root.mkdir(parents=True, exist_ok=True)
    data = bytearray(8192)
    idx = (cx & 31) + (cz & 31) * 32
    data[idx * 4 : idx * 4 + 4] = (2).to_bytes(3, "big") + bytes([1 + len(payload) // 4096])
    body = (len(payload) + 1).to_bytes(4, "big") + bytes([2]) + payload
    data += body + bytes(-len(body) % 4096)
    (root / f"r.{cx >> 5}.{cz >> 5}.mca").write_bytes(bytes(data))


def test_world_reader_reads_blocks_biomes_and_finds_ids(tmp_path: Path) -> None:
    gd = tmp_path / "game"
    root = gd / "saves" / "New World" / "region"
    # chunk (-1, -1): world x -16..-1, z -16..-1; section 4 = y 64..79
    _write_region(root, -1, -1, {4: {(0, 0, 0): "minecraft:grass_block", (5, 1, 6): "minecraft:crafting_table"}}, biome=27)
    w = WorldReader(gd)
    assert w.block(-16, 64, -16) == ("minecraft:grass_block", {})
    assert w.block(-11, 65, -10)[0] == "minecraft:crafting_table"
    assert w.block(-11, 90, -10) == ("minecraft:air", {})
    assert w.block(100, 64, 100) is None  # never saved
    assert w.biome(-11, 65, -10) == "birch_forest"
    assert list(w.find((-16, 60, -16), (-1, 70, -1), {"minecraft:crafting_table"})) == [((-11, 65, -10), "minecraft:crafting_table")]
    assert w.surface_y(-16, -16) == 64
    assert w.missing_chunks((-16, 0, -16), (-1, 0, -1)) == 0 and w.missing_chunks((0, 0, 0), (1, 0, 1)) == 1


# -- the site restore and the arena -------------------------------------------------------------------------------------


class _World:
    """A fake oracle: a block dict, /setblock /tp /kill /effect commands, state.blocks over loaded chunks."""

    def __init__(self, blocks: dict[tuple[int, int, int], str]) -> None:
        self.blocks = dict(blocks)
        self.lines: list[str] = []
        self.pos = [0.5, 70.0, 0.5]

    async def world_command(self, line: str, **_: Any) -> Any:
        self.lines.append(line)
        m = re.match(r"/setblock (-?\d+) (-?\d+) (-?\d+) ([a-z_:]+)", line)
        if m:
            p = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
            if m.group(4) == "minecraft:air":
                self.blocks.pop(p, None)
            else:
                self.blocks[p] = m.group(4)
        m = re.match(r"/tp @p (-?[\d.]+) (-?[\d.]+) (-?[\d.]+)", line)
        if m:
            self.pos = [float(m.group(i)) for i in (1, 2, 3)]
        return SimpleNamespace(result=1, feedback=())

    async def state_blocks(self, *, min: Any = None, max: Any = None, center: Any = None, radius: int = 0, ids: Any = None, limit: int = 4096, **_: Any) -> dict[str, Any]:
        if center is not None:
            min = [center[0] - radius, center[1] - radius, center[2] - radius]
            max = [center[0] + radius, center[1] + radius, center[2] + radius]
        lo, hi = [min_(a, b) for a, b in zip(min, max)], [max_(a, b) for a, b in zip(min, max)]
        hits = [{"pos": list(p), "id": b, "state": {}} for p, b in sorted(self.blocks.items()) if all(lo[i] <= p[i] <= hi[i] for i in range(3)) and (not ids or b in ids)]
        return {"blocks": hits[:limit], "truncated": len(hits) > limit, "unloaded_chunks": 0}

    async def state_player(self, **_: Any) -> dict[str, Any]:
        return {"pos": list(self.pos), "on_ground": True, "in_water": False, "in_lava": False, "health": 20.0, "name": "p"}


min_, max_ = min, max


def _forest(anchor: A.Anchor) -> dict[tuple[int, int, int], str]:
    x, y, z = anchor.pos
    b = {(x + dx, y - 1, z + dz): "minecraft:grass_block" for dx in range(-10, 11) for dz in range(-10, 11)}
    for tx, tz in ((x + 6, z), (x - 6, z + 3), (x, z + 8)):
        for h in range(4):
            b[(tx, y + h, tz)] = "minecraft:oak_log"
    return b


ANCHOR = A.Anchor(id="t0", pos=(100, 65, 100), yaw=10.0, biome="forest")


def test_first_use_takes_the_golden_then_later_uses_restore_the_site(tmp_path: Path) -> None:
    w = _World(_forest(ANCHOR))
    golden = tmp_path / "i2" / "s" / "t0.json.gz"

    async def cmd(line: str) -> Any:
        return await w.world_command(line)

    first = asyncio.run(A.place_at_anchor(w, cmd, ANCHOR, "s", golden=golden))
    assert first["golden"]["taken"] and golden.is_file() and first["audit"]["clean"]
    assert w.lines[0] == ANCHOR.tp_command() and w.lines[-1] == ANCHOR.tp_command()
    # an attempt chops a trunk and leaves a crafting table
    w.blocks.pop((106, 65, 100))
    w.blocks[(103, 65, 101)] = "minecraft:crafting_table"
    second = asyncio.run(A.place_at_anchor(w, cmd, ANCHOR, "s", golden=golden))
    assert second["restore"]["changed"] == 2 and second["restore"]["failed"] == 0
    assert w.blocks == _forest(ANCHOR) and second["audit"]["clean"]


def test_a_contaminated_site_gets_no_golden_and_a_foreign_golden_is_never_applied(tmp_path: Path) -> None:
    blocks = _forest(ANCHOR)
    blocks[(110, 65, 100)] = "minecraft:obsidian"
    w = _World(blocks)
    golden = tmp_path / "g.json.gz"

    async def cmd(line: str) -> Any:
        return await w.world_command(line)

    out = asyncio.run(A.place_at_anchor(w, cmd, ANCHOR, "s", golden=golden))
    assert out["golden"]["taken"] is False and not golden.is_file()
    lo, hi = A.site_box(ANCHOR.pos)
    huge = {(x, 60, z): "minecraft:stone" for x in range(lo[0], hi[0] + 1) for z in range(lo[2], hi[2] + 1)}
    huge.update({(x, 61, z): "minecraft:stone" for x in range(lo[0], hi[0] + 1) for z in range(lo[2], hi[2] + 1)})
    A.write_golden(golden, A.encode_golden(ANCHOR, "s", lo, hi, huge, {}))
    out = asyncio.run(A.place_at_anchor(w, cmd, ANCHOR, "s", golden=golden))
    assert "skipped" in out["restore"] and (110, 65, 100) in w.blocks


def test_golden_round_trip_keeps_states(tmp_path: Path) -> None:
    ids = {(1, 2, 3): "minecraft:oak_log", (1, 3, 3): "minecraft:oak_leaves"}
    states = {(1, 2, 3): {"axis": "y"}, (1, 3, 3): {"distance": "1", "persistent": "false"}}
    p = tmp_path / "x.json.gz"
    A.write_golden(p, A.encode_golden(ANCHOR, "s", (0, 0, 0), (4, 4, 4), ids, states))
    lo, hi, ids2, states2 = A.decode_golden(A.read_golden(p))
    assert (lo, hi, ids2, states2) == ((0, 0, 0), (4, 4, 4), ids, states)


class _Scenarios:
    def __init__(self) -> None:
        self.started: list[tuple[str, int]] = []

    async def start(self, sid: str, *, variant: int, **_: Any) -> dict[str, Any]:
        self.started.append((sid, variant))
        return {"run_id": "r1", "anchors": {"spawn": {"pos": [-181, 72, 80]}}}

    def close(self) -> None:
        pass


def test_arena_starts_on_the_staging_variant_then_teleports_to_the_anchor(tmp_path: Path) -> None:
    s = A.get_set("s1_clean")
    an = s.anchors[3]
    w = _World(_forest(an))
    sc = _Scenarios()
    arena = PracticeArena(w, scenarios=sc, game_dir=tmp_path / "minecraft-rsg-practice-2", anchor_root=tmp_path / "anchors")
    setup = get_segment("S1_wood_to_stone").setup.model_copy(update={"variant": 3})
    out = asyncio.run(arena.setup(setup))
    assert sc.started == [("spawn.structureless", s.staging_variant)]
    assert out["anchor"]["id"] == an.id and out["anchor"]["set"] == "s1_clean"
    assert (tmp_path / "anchors" / "i2" / "s1_clean" / f"{an.id}.json.gz").is_file()
    assert w.lines[0] == an.tp_command()
    assert w.lines[-1] == "/time set 1000"  # post-commands after the anchor


def test_arena_refuses_an_out_of_range_anchor_before_touching_the_game(tmp_path: Path) -> None:
    sc = _Scenarios()
    w = _World({})
    arena = PracticeArena(w, scenarios=sc, game_dir=tmp_path, anchor_root=tmp_path)
    with pytest.raises(KeyError):
        asyncio.run(arena.setup(ScenarioSetup(scenario="spawn.structureless", variant=99, anchor_set="s1_clean")))
    assert sc.started == [] and w.lines == []


def test_a_setup_without_an_anchor_set_is_unchanged() -> None:
    sc = _Scenarios()
    w = _World({})
    out = asyncio.run(PracticeArena(w, scenarios=sc).setup(ScenarioSetup(scenario="spawn.structureless", variant=5)))
    assert sc.started == [("spawn.structureless", 5)] and "anchor" not in out and w.lines == []


def test_survey_never_leaves_the_player_on_water() -> None:
    w = _World({(50, 62, 50): "minecraft:water", (50, 61, 50): "minecraft:sand"})
    w.pos = [0.5, 70.0, 0.5]
    out = asyncio.run(A._survey(w, 50, 50))
    tps = [l for l in w.lines if l.startswith("/tp")]
    assert tps[-1] == "/tp @p 0.5 70.0 0.5"  # back home, not onto the water at y 63
    assert out["ground_id"] == "minecraft:water" and not out["clean"]


def test_compare_goldens_counts_differences() -> None:
    lo, hi = (0, 0, 0), (2, 2, 2)
    a = A.encode_golden(ANCHOR, "s", lo, hi, {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:dirt"}, {})
    b = A.encode_golden(ANCHOR, "s", lo, hi, {(0, 0, 0): "minecraft:stone", (1, 0, 0): "minecraft:grass_block"}, {})
    r = A.compare_goldens(a, b)
    assert r["differ"] == 1 and r["examples"][0] == [[1, 0, 0], "minecraft:dirt", "minecraft:grass_block"]
    assert A.compare_goldens(a, a)["differ"] == 0


def test_anchor_set_override_reaches_the_director_and_the_ab_slots() -> None:
    from rsg.live.director import DirectorOptions
    from rsg.live.parallel import Slot, slot_argv, variant_pool

    assert variant_pool("S1_wood_to_stone", anchor_set="s1_stress") == list(A.get_set("s1_stress").dev)
    assert variant_pool("S1_wood_to_stone", anchor_set="none") == [0]  # the spec's own structureless variant
    argv = slot_argv(Slot(0, "direct", 2, 3), "S1_wood_to_stone", anchor_set="s1_stress")
    assert argv[argv.index("--anchor-set") + 1] == "s1_stress" and argv[argv.index("--variant") + 1] == "3"
    assert "--anchor-set" not in slot_argv(Slot(0, "direct", 2, 3), "S1_wood_to_stone")
    assert DirectorOptions(out_root=Path("x"), anchor_set="none").anchor_set == "none"


def test_from_ruleset_keeps_the_instance_game_dir(tmp_path: Path) -> None:
    from rsg.core.ruleset import ProcessRole, Ruleset, RunMode
    from rsg.practice import PracticeClientConfig

    gd = tmp_path / "minecraft-rsg-practice-2"
    cfg = PracticeClientConfig(port=47625, game_dir=gd, read_token_from_game_config=False)
    rs = Ruleset.for_mode(RunMode.VALIDATION, ProcessRole.VALIDATOR, run_id="t")
    arena = PracticeArena.from_ruleset(rs, config=cfg)
    assert arena.game_dir == gd
    assert arena._golden("s1_clean", "x") is None or "/i2/" in str(arena._golden("s1_clean", "x"))
