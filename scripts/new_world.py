"""Make a fresh practice world with a new seed from an existing world's level.dat (no terrain, no player data).

The game generates every chunk on first load, so a level.dat whose WorldGenSettings carry a new seed and whose
``initialized`` flag is cleared is a brand-new world: the server picks a spawn point for the seed, and the player
(no ``Player`` tag) starts there. Settings the template carries (game rules, difficulty, allowCommands, data packs)
are kept.

Usage: python scripts/new_world.py <game dir> <template world> <new name> [--seed N]
Prints the seed. Refuses to overwrite an existing world folder.
"""

from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

import nbtlib
from nbtlib.tag import Byte, Int, Long, String

VANILLA_RULES = {"doMobSpawning": "true", "doDaylightCycle": "true", "doWeatherCycle": "true", "doFireTick": "true", "mobGriefing": "true",
                 "keepInventory": "false", "doImmediateRespawn": "false", "naturalRegeneration": "true", "doTileDrops": "true",
                 "doMobLoot": "true", "doEntityDrops": "true", "doInsomnia": "true", "doPatrolSpawning": "true", "doTraderSpawning": "true",
                 "randomTickSpeed": "3", "fallDamage": "true", "fireDamage": "true", "drowningDamage": "true", "disableRaids": "false",
                 "doLimitedCrafting": "false", "spawnRadius": "10", "maxEntityCramming": "24", "forgiveDeadPlayers": "true",
                 "universalAnger": "false"}
"""1.16.1 defaults, written over whatever the template world carries."""

DROP = ("Player", "DragonFight", "CustomBossEvents", "ScheduledEvents", "WanderingTraderSpawnDelay", "WanderingTraderSpawnChance")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("game_dir", type=Path)
    ap.add_argument("template")
    ap.add_argument("name")
    ap.add_argument("--seed", type=int, default=None)
    a = ap.parse_args()
    saves = a.game_dir / "saves"
    src, dst = saves / a.template / "level.dat", saves / a.name
    if dst.exists():
        print(f"refused: {dst} exists", file=sys.stderr)
        return 2
    seed = a.seed if a.seed is not None else random.SystemRandom().randrange(-(2**63), 2**63)
    f = nbtlib.load(src)
    d = f["Data"]
    wg = d["WorldGenSettings"]
    wg["seed"] = Long(seed)
    for dim in wg["dimensions"].values():
        g = dim["generator"]
        if "seed" in g:
            g["seed"] = Long(seed)
        bs = g.get("biome_source")
        if bs is not None and "seed" in bs:
            bs["seed"] = Long(seed)
    for k in DROP:
        d.pop(k, None)
    # vanilla game rules (the user 2026-10-16: "we shouldn't be simulating a false world"): the practice template had
    # doMobSpawning and doDaylightCycle off, and every clone inherited them
    gr = d.get("GameRules")
    if gr is not None:
        for k, v in VANILLA_RULES.items():
            if k in gr:
                gr[k] = String(v)
    d["initialized"] = Byte(0)
    d["LevelName"] = String(a.name)
    d["Time"] = Long(0)
    d["DayTime"] = Long(1000)
    d["SpawnX"], d["SpawnY"], d["SpawnZ"] = Int(0), Int(64), Int(0)
    dst.mkdir(parents=True)
    f.save(dst / "level.dat")
    print(seed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
