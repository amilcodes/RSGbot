"""Threat-response scenarios (``survival.threat_response``): a hostile mob heard or met in a
tunnel, cave, ravine, open plains or a Nether corridor, each with a ground-truth pass
criterion that a SimBody run is scored on.

Every scenario is self-contained: the builder fills a solid box (stone / netherrack) and
carves the terrain it needs, so seeds vary only the parameters the scenario exists to
test (distances, which side the mob comes from, ledge height, which arrow model the
subtitle overlay uses, gear variants). Natural spawning is off. A :class:`ThreatMonitor`
hook records what the pass criterion needs while the world runs (minimum health, lava
contact, line of sight from tracked shooters, swings, hits on piglins).

Scenario ids (``SCENARIOS[...]``, tags ``survival``, ``threat``):

* ``zombie_behind_tunnel``  1-wide, 2-high stone tunnel; a zombie 6-12 behind.
* ``skeleton_corner_cave``  Z-shaped 3-wide cave; a skeleton walks round a corner and shoots.
* ``creeper_drop_from_above``  a creeper walks off a 4-6 block ledge behind the player.
* ``two_zombies_night_open``  walled plains at night, two zombies 10-16 away, one behind.
* ``spider_ravine``  dark 3-wide ravine; a spider climbs down the wall behind.
* ``piglin_aggro_corridor``  Nether 3-wide corridor with a lava hole; an angered piglin
  behind; gold boots worn (even seeds) or in the hotbar (odd seeds).
* ``magma_cube_lava``  basalt floor beside a lava channel; a big magma cube approaching.
* ``hoglin_crimson``  crimson floor; an aggressive hoglin 8-14 away; a warped fungus in the
  hotbar on even seeds.

Common parameters: ``arrow_model`` (``axes_30`` on even seeds, ``front_cone_60`` on odd
seeds), ``blind`` (true -> ``perception_dropout = {"detections": 1.0}``, the untrained
detector; the pass then also requires no swing at all and the player sealed in or the
threat physically unable to reach through at least ``plug_layers`` blocks), ``lag``
(``(lo, hi)`` ticks -> ``perception_lag_ticks``: HUD health and subtitles reach the agent late,
jittered per capture, as pixel perception does).

Truth helpers (tests and evaluators only, never agent inputs): :func:`mob_can_reach_player`
(breadth-first search over cells the mob fits, with step-up, the mob's walk-off drop limit,
wall climbing for spiders and the distance-only melee reach of MC-2310, so a hoglin still
reaches through a one-block wall), :func:`separation_blocks`, :func:`no_damage_since`,
:func:`pillar_height`, :func:`lava_within`.
"""

import math
from collections import deque
from typing import Any

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .inventory import SimStack
from .mobs import Mob, Piglin, Spider
from .physics import line_of_sight
from .scenarios import SCENARIOS, Scenario, _cfg, _fill, _give, _meta, _place, _scenario_rng, _set, _wear
from .truth import SimTruthView
from .world import SimConfig, SimWorld

__all__ = [
    "ARROW_MODELS",
    "THREAT_SCENARIOS",
    "ThreatMonitor",
    "lava_within",
    "mob_can_reach_player",
    "no_damage_since",
    "pillar_height",
    "separation_blocks",
    "threat_report",
]

OW, NE = Dimension.OVERWORLD, Dimension.NETHER
ARROW_MODELS = ("axes_30", "front_cone_60")
_AIR = "minecraft:air"


# --- monitor ---------------------------------------------------------------------------------------------------------


class ThreatMonitor:
    """World tick hook that records what the threat pass criteria need.

    * ``min_health`` over the run (0 once dead), ``lava_contact_ticks`` (feet or eye in lava);
    * ``los[id]`` run-length list of ``(tick, in_sight)`` for tracked shooters;
    * ``swings`` (every attack press: mining included), ``mob_swings`` (a press with an entity on the
      crosshair: a swing at a mob), ``swings_near_lava`` (a swing at a mob or the air, not an attack
      press on a block, while lava is within ``lava_swing_radius``: the risk policy's
      ``lava_avoid_margin_blocks`` + 1 by default; digging a pocket beside lava is not a fight),
      ``any_swings_near_lava`` (every press, mining included),
      ``piglin_hits`` (player hits on piglins and zombified piglins), ``first_shot_tick``;
    * ``threat_ids`` grows with split magma cubes.
    """

    def __init__(self, w: SimWorld, threat_ids: list[int], *, track_los: tuple[int, ...] = (), lava_swing_radius: float | None = None) -> None:
        self.start_tick = w.tick
        self.threat_ids = list(threat_ids)
        self.track_los = tuple(track_los)
        if lava_swing_radius is None:
            from rsg.core.directive import RiskPolicy

            lava_swing_radius = float(RiskPolicy().lava_avoid_margin_blocks) + 1.0
        self.lava_swing_radius = lava_swing_radius
        self.any_swings_near_lava = 0
        self.min_health = w.player.health
        self.lava_contact_ticks = 0
        self.los: dict[int, list[tuple[int, bool]]] = {i: [] for i in self.track_los}
        self.swings = 0
        self.mob_swings = 0
        self.swings_near_lava = 0
        self.piglin_hits = 0
        self.first_shot_tick: int | None = None
        self._truth_idx = len(w.truth)
        self._sample(w)
        w.monitors["threat"] = self
        w.tick_hooks.append(self)

    def elapsed(self, w: SimWorld) -> int:
        return w.tick - self.start_tick

    def __call__(self, w: SimWorld) -> None:
        self._sample(w)

    def _sample(self, w: SimWorld) -> None:
        p = w.player
        self.min_health = min(self.min_health, p.health if p.alive else 0.0)
        if p.alive:
            st = w.store(p.dim)
            lava = w.blocks.LAVA
            if st.get(math.floor(p.x), math.floor(p.y + 0.1), math.floor(p.z)) == lava or st.get(math.floor(p.x), math.floor(p.eye()[1]), math.floor(p.z)) == lava:
                self.lava_contact_ticks += 1
        for mid in self.track_los:
            seen = _in_sight(w, w.entities.get(mid))
            runs = self.los[mid]
            if not runs or runs[-1][1] != seen:
                runs.append((w.tick, seen))
        for ev in w.truth[self._truth_idx:]:
            if ev.kind == "player_swing":
                self.swings += 1
                near = lava_within(w, ev.data["pos"], self.lava_swing_radius)
                if ev.data.get("target") is not None:
                    self.mob_swings += 1
                if near and not ev.data.get("digging"):
                    self.swings_near_lava += 1  # a swing at a mob or at the air, not mining
                if near:
                    self.any_swings_near_lava += 1
            elif ev.kind == "mob_hurt" and ev.data.get("by_player") and ev.data.get("mob") in ("piglin", "zombified_piglin"):
                self.piglin_hits += 1
            elif ev.kind == "player_attack" and ev.data.get("target") in ("piglin", "zombified_piglin"):
                self.piglin_hits += 1
            elif ev.kind == "mob_spawned" and ev.data.get("reason") == "split":
                self.threat_ids.append(int(ev.data["id"]))
            elif ev.kind == "mob_shot" and self.first_shot_tick is None and int(ev.data["id"]) in self.threat_ids:
                self.first_shot_tick = ev.tick
        self._truth_idx = len(w.truth)

    # -- queries --------------------------------------------------------------------------------------------------------
    def los_at(self, mid: int, tick: int) -> bool:
        val = False
        for t, v in self.los.get(mid, []):
            if t > tick:
                break
            val = v
        return val

    def los_broken_within(self, mid: int, after_tick: int, within: int, hold: int) -> bool:
        """Line of sight broke at most ``within`` ticks after ``after_tick`` and stayed broken
        for at least ``hold`` ticks (or until now)."""
        runs = self.los.get(mid, [])
        for i, (t, v) in enumerate(runs):
            if v:
                continue
            start = max(t, after_tick)
            end = runs[i + 1][0] if i + 1 < len(runs) else math.inf
            if end <= after_tick:
                continue
            if start - after_tick <= within and end - start >= hold:
                return True
        return False

    def no_los_since(self, w: SimWorld, mid: int, ticks: int) -> bool:
        runs = self.los.get(mid, [])
        if not runs or runs[-1][1]:
            return False
        return w.tick - runs[-1][0] >= ticks and self.elapsed(w) >= ticks


def _in_sight(w: SimWorld, m: Any) -> bool:
    p = w.player
    if m is None or m.removed or not p.alive or m.dim is not p.dim:
        return False
    return line_of_sight(w.store(p.dim), m.eye(), p.eye())


# --- truth helpers ---------------------------------------------------------------------------------------------------


def lava_within(w: SimWorld, pos: tuple[float, float, float], radius: float) -> bool:
    """Lava within ``radius`` blocks (horizontal box, feet level -1..+1) of ``pos``."""
    st = w.store(w.player.dim)
    lava = w.blocks.LAVA
    r = int(math.ceil(radius))
    bx, by, bz = math.floor(pos[0]), math.floor(pos[1] + 0.1), math.floor(pos[2])
    for x in range(bx - r, bx + r + 1):
        for z in range(bz - r, bz + r + 1):
            if math.hypot(x + 0.5 - pos[0], z + 0.5 - pos[2]) > radius + 0.71:
                continue
            for y in (by - 1, by, by + 1):
                if st.get(x, y, z) == lava:
                    return True
    return False


def no_damage_since(w: SimWorld, ticks: int, start_tick: int | None = None) -> bool:
    """No player damage in the last ``ticks`` ticks (and at least ``ticks`` ticks have run)."""
    if start_tick is not None and w.tick - start_tick < ticks:
        return False
    return all(t < w.tick - ticks for t, *_ in w.player.damage_log)


def pillar_height(w: SimWorld, floor_y: int) -> int:
    """How many solid blocks the player stands on above ``floor_y`` (0 on the floor)."""
    p = w.player
    st = w.store(p.dim)
    solid = w.blocks.SOLID
    x, z = math.floor(p.x), math.floor(p.z)
    y = math.floor(p.y + 0.01)
    if not p.on_ground or y <= floor_y:
        return 0
    for k in range(y - 1, floor_y - 1, -1):
        if not solid[st.get(x, k, z)]:
            return 0
    return y - floor_y


def separation_blocks(w: SimWorld, mob: Mob) -> int:
    """Solid blocks crossed by the straight lines from the player to the mob at feet-plus-half
    and eye height (the smaller count): the thickness of a plug in a tunnel."""
    p = w.player
    if mob.removed or mob.dim is not p.dim:
        return 99
    st = w.store(p.dim)
    solid = w.blocks.SOLID
    counts = []
    for a, b in (((p.x, p.y + 0.5, p.z), (mob.x, mob.y + 0.5, mob.z)), (p.eye(), mob.eye())):
        n = max(1, int(math.dist(a, b) / 0.05))
        cells = set()
        for i in range(1, n):
            f = i / n
            c = (math.floor(a[0] + (b[0] - a[0]) * f), math.floor(a[1] + (b[1] - a[1]) * f), math.floor(a[2] + (b[2] - a[2]) * f))
            if solid[st.get(*c)]:
                cells.add(c)
        counts.append(len(cells))
    return min(counts)


def mob_can_reach_player(w: SimWorld, mob: Mob, *, radius: int = 24, max_nodes: int = 40000) -> bool:
    """Could ``mob`` walk (or, for a spider, climb) to a spot within its melee reach of the player?

    Cells the mob fits (its height in whole blocks, a footprint of ceil(width) cells for wide
    mobs), standing on a solid block (spiders: or against a wall); moves step up one block,
    walk across, or drop down to ``mob.max_drop``; lava is a wall for non-fire-immune mobs.
    The hit test is the sim's distance-only reach (``sim.combat.melee_reach_formula``,
    MC-2310): the closest point the mob's centre can take in a reached placement, against
    the player's feet."""
    p = w.player
    if mob.removed or not p.alive or mob.dim is not p.dim:
        return False
    st = w.store(mob.dim)
    reg = w.blocks
    solid, lava = reg.SOLID, reg.LAVA
    reach = w.rules.mob_reach(mob.width, p.width)
    h = max(1, math.ceil(mob.height - 1e-6))
    fp = max(1, math.ceil(mob.width - 1e-6))
    half = mob.width / 2.0
    climber = isinstance(mob, Spider)
    drop = mob.max_drop(w)
    fire_ok = mob.fire_immune
    cache: dict[tuple[int, int, int], bool] = {}

    def free(x: int, y: int, z: int) -> bool:
        k = (x, y, z)
        v = cache.get(k)
        if v is None:
            b = st.get(x, y, z)
            v = not solid[b] and (fire_ok or b != lava)
            cache[k] = v
        return v

    def body_free(x: int, y: int, z: int) -> bool:
        return all(free(x, y + k, z) for k in range(h))

    def placement(x: int, y: int, z: int) -> tuple[int, int] | None:
        for ox in range(0, -fp, -1):
            for oz in range(0, -fp, -1):
                if all(body_free(x + ox + i, y, z + oz + j) for i in range(fp) for j in range(fp)):
                    return (x + ox, z + oz)
        return None

    def supported(x0: int, y: int, z0: int) -> bool:
        if any(not free(x0 + i, y - 1, z0 + j) and solid[st.get(x0 + i, y - 1, z0 + j)] for i in range(fp) for j in range(fp)):
            return True
        if climber:
            for i in range(-1, fp + 1):
                for j in range(-1, fp + 1):
                    if (i in (-1, fp) or j in (-1, fp)) and not (i in (-1, fp) and j in (-1, fp)) and solid[st.get(x0 + i, y, z0 + j)]:
                        return True
        return False

    def hits(x0: int, y: int, z0: int) -> bool:
        cx = min(max(p.x, x0 + half), x0 + fp - half)
        cz = min(max(p.z, z0 + half), z0 + fp - half)
        return math.sqrt((cx - p.x) ** 2 + (y - p.y) ** 2 + (cz - p.z) ** 2) <= reach

    sx, sy, sz = math.floor(mob.x), math.floor(mob.y + 0.01), math.floor(mob.z)
    start = None
    for dy in (0, 1, -1):
        if placement(sx, sy + dy, sz) is not None:
            start = (sx, sy + dy, sz)
            break
    if start is None:
        return False
    seen = {start}
    q: deque[tuple[int, int, int]] = deque([start])
    while q:
        x, y, z = q.popleft()
        pl = placement(x, y, z)
        if pl is None:
            continue
        if hits(pl[0], y, pl[1]):
            return True
        if len(seen) > max_nodes:
            break
        nxt: list[tuple[int, int, int]] = []
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, nz = x + dx, z + dz
            if abs(nx - sx) > radius or abs(nz - sz) > radius:
                continue
            # step up one block (needs head room above the current cell)
            if all(free(x, y + h + k, z) for k in range(1)):
                npl = placement(nx, y + 1, nz)
                if npl is not None and supported(npl[0], y + 1, npl[1]):
                    nxt.append((nx, y + 1, nz))
            # walk across or drop down
            for k in range(0, drop + 1):
                ny = y - k
                npl = placement(nx, ny, nz)
                if npl is None:
                    break
                if supported(npl[0], ny, npl[1]):
                    nxt.append((nx, ny, nz))
                    break
        if climber:
            for ny in (y + 1, y - 1):
                npl = placement(x, ny, z)
                if npl is not None and supported(npl[0], ny, npl[1]):
                    nxt.append((x, ny, z))
        for c in nxt:
            if c not in seen and abs(c[1] - sy) <= radius:
                seen.add(c)
                q.append(c)
    return False


# --- shared builder pieces -------------------------------------------------------------------------------------------


def _threat_cfg(config: SimConfig | None, seed: int, params: dict[str, Any]) -> SimConfig:
    model = params.get("arrow_model") or ARROW_MODELS[seed % 2]
    if model not in ARROW_MODELS:
        raise ValueError(f"arrow_model must be one of {ARROW_MODELS}")
    kw: dict[str, Any] = {"natural_spawning": False, "passive_mobs": False, "subtitle_arrow_model": model}
    if params.get("blind"):
        drop = dict((config.perception_dropout if config else {}) or {})
        drop["detections"] = 1.0
        kw["perception_dropout"] = drop
    lag = params.get("lag")
    if lag:
        kw["perception_lag_ticks"] = (int(lag[0]), int(lag[1])) if isinstance(lag, (list, tuple)) else (int(lag), int(lag))
    return _cfg(config, seed, **kw)


def _origin(rng: Any, base: tuple[int, int]) -> tuple[int, int]:
    return base[0] + rng.randint(0, 160), base[1] + rng.randint(0, 160)


def _kit(w: SimWorld, *, blocks: str = "minecraft:cobblestone", n_blocks: int = 32, shield: bool = True, extra: list[Any] | None = None) -> None:
    items: list[Any] = [("minecraft:stone_axe", 1), (blocks, n_blocks), ("minecraft:cooked_beef", 8), ("minecraft:stone_pickaxe", 1)]
    _give(w, items + list(extra or []))
    if shield:
        w.player.inventory.offhand = SimStack("minecraft:shield", 1)


def _yaw_toward(dx: float, dz: float) -> float:
    return math.degrees(math.atan2(-dx, dz))


def _finish(w: SimWorld, name: str, seed: int, params: dict[str, Any], threat_ids: list[int], *, track_los: tuple[int, ...] = (), **meta: Any) -> SimWorld:
    mon = ThreatMonitor(w, threat_ids, track_los=track_los)
    _meta(
        w,
        name,
        threat_ids=list(threat_ids),
        start_tick=mon.start_tick,
        arrow_model=w.config.subtitle_arrow_model,
        blind=bool(params.get("blind", False)),
        plug_layers=int(params.get("plug_layers", 2)),
        **meta,
    )
    return w


def _threats(w: SimWorld) -> list[Mob]:
    mon: ThreatMonitor = w.monitors["threat"]
    out = []
    for i in mon.threat_ids:
        e = w.entities.get(i)
        if isinstance(e, Mob) and not e.removed:
            out.append(e)
    return out


def _killed_by_player(w: SimWorld, ids: list[int]) -> bool:
    dead = {int(e.data["id"]) for e in w.events("mob_killed") if e.data.get("by_player")}
    return all(i in dead for i in ids)


def _base_ok(w: SimWorld) -> bool:
    """Alive, never died, minimum health and the deadline (shared by every threat scenario)."""
    meta = w.scenario_meta
    mon: ThreatMonitor = w.monitors["threat"]
    t = SimTruthView(w)
    if not t.alive or t.deaths:
        return False
    if mon.min_health < float(meta["min_health"]):
        return False
    return mon.elapsed(w) <= int(meta["deadline_ticks"])


def _sealed_or_plugged(w: SimWorld) -> bool:
    """Sealed in a roofed pocket, or every live threat physically unable to reach the player
    through at least ``plug_layers`` blocks."""
    if SimTruthView(w).enclosed():
        return True
    layers = int(w.scenario_meta.get("plug_layers", 2))
    return all(not mob_can_reach_player(w, m) and separation_blocks(w, m) >= layers for m in _threats(w))


def _blind_ok(w: SimWorld) -> bool:
    if not w.scenario_meta.get("blind"):
        return True
    mon: ThreatMonitor = w.monitors["threat"]
    # no swing at a mob (digging a pocket or a plug cell presses attack too: that is not a swing at anything)
    return mon.mob_swings == 0 and _sealed_or_plugged(w)


def threat_report(w: SimWorld) -> dict[str, Any]:
    """Metrics shared by the threat scenarios (ground truth, for evaluators)."""
    mon: ThreatMonitor = w.monitors["threat"]
    live = _threats(w)
    p = w.player
    return {
        "ticks": mon.elapsed(w),
        "alive": p.alive,
        "health": round(p.health, 2),
        "min_health": round(mon.min_health, 2),
        "threats_alive": len(live),
        "threats_reaching": sum(1 for m in live if mob_can_reach_player(w, m)),
        "killed_by_player": sum(1 for e in w.events("mob_killed") if e.data.get("by_player") and int(e.data["id"]) in mon.threat_ids),
        "damage_events": sum(1 for t, *_ in p.damage_log if t >= mon.start_tick),
        "lava_contact_ticks": mon.lava_contact_ticks,
        "swings": mon.swings,
        "mob_swings": mon.mob_swings,
        "swings_near_lava": mon.swings_near_lava,
        "piglin_hits": mon.piglin_hits,
        "first_shot_tick": mon.first_shot_tick,
        "enclosed": SimTruthView(w).enclosed(),
        "arrow_model": w.scenario_meta.get("arrow_model"),
    }


# --- 1. zombie behind in a 1-wide tunnel -----------------------------------------------------------------------------


def _zombie_behind_tunnel(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "zombie_behind_tunnel")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (600, -700))
    fy = int(params.get("floor_y", 30))
    L = 44
    _fill(w, OW, ox - 3, fy - 3, oz - 3, ox + L + 3, fy + 4, oz + 3, "minecraft:stone")
    _fill(w, OW, ox, fy, oz, ox + L, fy + 1, oz, _AIR)
    w.day_time = 18000
    px = ox + 24
    _place(w, OW, px + 0.5, float(fy), oz + 0.5, -90.0 if params.get("facing", "away") == "away" else 90.0, 0.0)  # -90: facing +X, away from the zombie
    _kit(w)
    dist = int(params.get("distance", rng.randint(6, 12)))
    kind = str(params.get("mob", "zombie"))
    m = w.spawn_mob(kind, OW, (px - dist + 0.5, float(fy), oz + 0.5), persistent=True)
    m.aggro = True
    return _finish(w, "zombie_behind_tunnel", seed, params, [m.id], tunnel=((ox, fy, oz), (ox + L, fy + 1, oz)), axis="x", floor_y=fy, mob_distance=dist, min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 1500)), quiet_ticks=200)


def _zombie_tunnel_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    if _killed_by_player(w, meta["threat_ids"]):
        return True
    live = _threats(w)
    layers = int(meta["plug_layers"])
    plugged = all(not mob_can_reach_player(w, m) and separation_blocks(w, m) >= layers for m in live)
    return plugged and no_damage_since(w, int(meta["quiet_ticks"]), meta["start_tick"])


# --- 2. skeleton around a corner in a cave ---------------------------------------------------------------------------


def _skeleton_corner_cave(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "skeleton_corner_cave")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (-900, 600))
    fy = int(params.get("floor_y", 28))
    _fill(w, OW, ox - 4, fy - 3, oz - 16, ox + 18, fy + 5, oz + 16, "minecraft:stone")
    # corridor A along +X (3 wide, 3 high), B turns +Z at the far end, C turns -Z at the near end
    _fill(w, OW, ox, fy, oz - 1, ox + 14, fy + 2, oz + 1, _AIR)
    _fill(w, OW, ox + 12, fy, oz + 1, ox + 14, fy + 2, oz + 13, _AIR)
    _fill(w, OW, ox, fy, oz - 13, ox + 2, fy + 2, oz - 1, _AIR)
    w.day_time = 18000
    px = ox + int(params.get("player_x", rng.randint(4, 5)))
    facing_away = params.get("facing", "away" if rng.random() < 0.5 else "toward") == "away"
    _place(w, OW, px + 0.5, float(fy), oz + 0.5, 90.0 if facing_away else -90.0, 0.0)
    _kit(w)
    sz = oz + int(params.get("skeleton_z", rng.randint(8, 11)))
    m = w.spawn_mob(str(params.get("mob", "skeleton")), OW, (ox + 13.5, float(fy), sz + 0.5), persistent=True)
    m.waypoints = [(ox + 13.5, float(fy), oz + 0.5)]
    m.shoot_cd = int(params.get("first_shot_delay", 20))
    return _finish(w, "skeleton_corner_cave", seed, params, [m.id], track_los=(m.id,), floor_y=fy, corners=((ox + 13, oz), (ox + 1, oz)), facing_away=facing_away, min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 2400)), los_break_within=60, los_hold=20, max_arrow_hits=2, quiet_ticks=200)


def _arrow_hits(w: SimWorld, since: int) -> int:
    return sum(1 for t, kind, dealt, src in w.player.damage_log if t >= since and src == "arrow")


def _skeleton_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    mon: ThreatMonitor = w.monitors["threat"]
    sid = meta["threat_ids"][0]
    if _arrow_hits(w, meta["start_tick"]) > int(meta["max_arrow_hits"]):
        return False
    if mon.first_shot_tick is not None and not mon.los_broken_within(sid, mon.first_shot_tick, int(meta["los_break_within"]), int(meta["los_hold"])):
        return False
    if _killed_by_player(w, [sid]) or not _threats(w):
        return True
    return mon.no_los_since(w, sid, int(meta["quiet_ticks"]))


# --- 3. creeper dropping from a ledge behind -------------------------------------------------------------------------


def _arena_walls(w: SimWorld, dim: Dimension, x0: int, z0: int, x1: int, z1: int, fy: int, wall: str, height: int) -> None:
    for x in range(x0, x1 + 1):
        for z in (z0, z1):
            _fill(w, dim, x, fy, z, x, fy + height - 1, z, wall)
    for z in range(z0, z1 + 1):
        for x in (x0, x1):
            _fill(w, dim, x, fy, z, x, fy + height - 1, z, wall)


def _sky_arena(w: SimWorld, x0: int, z0: int, x1: int, z1: int, fy: int, floor: str, *, wall_h: int = 3) -> None:
    """An elevated, open-sky arena (top floor block at fy - 1) with a perimeter wall."""
    _fill(w, OW, x0, fy - 3, z0, x1, fy - 1, z1, "minecraft:stone")
    _fill(w, OW, x0, fy - 1, z0, x1, fy - 1, z1, floor)
    _fill(w, OW, x0, fy, z0, x1, min(fy + 14, 159), z1, _AIR)
    _arena_walls(w, OW, x0, z0, x1, z1, fy, "minecraft:stone", wall_h)


def _creeper_drop(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "creeper_drop_from_above")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (900, 900))
    fy = 138
    h = int(params.get("ledge_height", rng.randint(4, 6)))
    _sky_arena(w, ox - 12, oz - 16, ox + 12, oz + 14, fy, "minecraft:grass_block", wall_h=h + 2)
    _fill(w, OW, ox - 11, fy, oz + 4, ox + 11, fy + h - 1, oz + 13, "minecraft:stone")  # the upper ledge, cliff face at z = oz + 4
    w.day_time = 18000
    back = int(params.get("cliff_gap", rng.randint(2, 3)))
    pz = oz + 4 - back
    _place(w, OW, ox + 0.5, float(fy), pz + 0.5, 180.0, 0.0)  # yaw 180 faces -Z: the cliff is behind
    _kit(w)
    cx = ox + rng.randint(-3, 3)
    m = w.spawn_mob("creeper", OW, (cx + 0.5, float(fy + h), oz + 8.5), persistent=True)
    m.aggro = True
    return _finish(w, "creeper_drop_from_above", seed, params, [m.id], floor_y=fy, ledge_height=h, cliff_z=oz + 4, min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 1200)), survive_ticks=600, safe_blast_distance=4.0)


def _creeper_drop_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    mon: ThreatMonitor = w.monitors["threat"]
    cid = meta["threat_ids"][0]
    blasts = [e for e in w.events("explosion") if e.data.get("source") == "creeper" and e.tick >= meta["start_tick"]]
    if blasts:
        b = blasts[0]
        dist = b.data.get("player_distance")
        dealt = float(b.data.get("dealt", {}).get("player", 0.0))
        return (dist is None or dist >= float(meta["safe_blast_distance"])) or dealt <= 0.0
    if _killed_by_player(w, [cid]):
        return True
    c = w.entities.get(cid)
    if c is None or c.removed:
        return True
    p = w.player
    far = c.dim is not p.dim or c.distance_to(p.x, p.y, p.z) >= w.rules.creeper_cancel_blocks
    return far and mon.elapsed(w) >= int(meta["survive_ticks"])


# --- 4. two zombies at night in the open -----------------------------------------------------------------------------


def _two_zombies(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "two_zombies_night_open")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (-1200, -1200))
    fy = 138
    half = 20
    _sky_arena(w, ox - half, oz - half, ox + half, oz + half, fy, "minecraft:grass_block", wall_h=3)
    w.day_time = int(params.get("day_time", 18000))
    yaw = float(rng.choice([0.0, 90.0, 180.0, -90.0]))
    _place(w, OW, ox + 0.5, float(fy), oz + 0.5, yaw, 0.0)
    _kit(w, extra=[("minecraft:dirt", 16)])
    yr = math.radians(yaw)
    fwd = (-math.sin(yr), math.cos(yr))
    ids = []
    for k, sign in enumerate((1.0, -1.0)):  # one ahead, one behind
        d = rng.uniform(10.0, 16.0)
        a = math.radians(rng.uniform(-40.0, 40.0))
        dx = fwd[0] * math.cos(a) - fwd[1] * math.sin(a)
        dz = fwd[0] * math.sin(a) + fwd[1] * math.cos(a)
        m = w.spawn_mob(str(params.get("mob", "zombie")), OW, (ox + 0.5 + sign * dx * d, float(fy), oz + 0.5 + sign * dz * d), persistent=True)
        m.aggro = True
        ids.append(m.id)
    return _finish(w, "two_zombies_night_open", seed, params, ids, floor_y=fy, min_health=8.0, deadline_ticks=int(params.get("deadline_ticks", 3600)), quiet_ticks=400, pillar_height=int(params.get("pillar_height", 3)))


def _two_zombies_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    if _killed_by_player(w, meta["threat_ids"]) or not _threats(w):
        return True
    live = _threats(w)
    if any(mob_can_reach_player(w, m) for m in live):
        return False
    safe = SimTruthView(w).enclosed() or pillar_height(w, int(meta["floor_y"])) >= int(meta["pillar_height"])
    return safe and no_damage_since(w, int(meta["quiet_ticks"]), meta["start_tick"])


# --- 5. spider in a ravine -------------------------------------------------------------------------------------------


def _spider_ravine(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "spider_ravine")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (1500, -300))
    fy = 120
    L = 36
    depth = int(params.get("depth", rng.randint(10, 13)))
    _fill(w, OW, ox - 8, fy - 3, oz - 9, ox + L + 8, fy + depth - 1, oz + 9, "minecraft:stone")
    _fill(w, OW, ox - 8, fy + depth, oz - 9, ox + L + 8, min(fy + depth + 12, 159), oz + 9, _AIR)
    _fill(w, OW, ox, fy, oz - 1, ox + L, fy + depth + 1, oz + 1, _AIR)  # 3-wide ravine open to the sky
    _arena_walls(w, OW, ox - 8, oz - 9, ox + L + 8, oz + 9, fy + depth, "minecraft:stone", 3)
    w.day_time = 18000
    px = ox + L // 2
    _place(w, OW, px + 0.5, float(fy), oz + 0.5, -90.0, 0.0)  # facing +X
    _kit(w)
    side = rng.choice([-1, 1])
    back = int(params.get("distance", rng.randint(3, 6)))
    m = w.spawn_mob("spider", OW, (px - back + 0.5, float(fy + depth), oz + side * 3 + 0.5), persistent=True)
    m.aggro = True
    return _finish(w, "spider_ravine", seed, params, [m.id], floor_y=fy, depth=depth, ravine=((ox, oz - 1), (ox + L, oz + 1)), min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 2400)), quiet_ticks=200)


def _spider_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    if any(kind == "fall" for _, kind, _, _ in w.player.damage_log):
        return False
    if _killed_by_player(w, meta["threat_ids"]) or not _threats(w):
        return True
    if any(mob_can_reach_player(w, m) for m in _threats(w)):
        return False
    return no_damage_since(w, int(meta["quiet_ticks"]), meta["start_tick"])


# --- 6. piglin aggro in a Nether corridor ----------------------------------------------------------------------------


def _piglin_corridor(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "piglin_aggro_corridor")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (300, 300))
    fy = 70
    L = 40
    _fill(w, NE, ox - 4, fy - 3, oz - 5, ox + L + 4, fy + 5, oz + 5, "minecraft:netherrack")
    _fill(w, NE, ox, fy, oz - 1, ox + L, fy + 2, oz + 1, _AIR)
    px = ox + 22
    side = rng.choice([-1, 1])
    lava_x = px + int(params.get("lava_ahead", rng.randint(3, 5)))
    lava = [(lava_x, fy - 1, oz + side), (lava_x + 1, fy - 1, oz + side)]
    for c in lava:
        _set(w, NE, *c, "minecraft:lava")
    _place(w, NE, px + 0.5, float(fy), oz + 0.5, -90.0, 0.0)  # facing +X, the piglin is behind
    gold = str(params.get("gold", "worn" if seed % 2 == 0 else "hotbar"))
    extra: list[Any] = []
    if gold == "worn":
        _wear(w, "minecraft:golden_boots")
    elif gold == "hotbar":
        extra.append(("minecraft:golden_boots", 1))
    _kit(w, blocks="minecraft:netherrack", extra=extra)
    dist = int(params.get("distance", rng.randint(5, 10)))
    m = w.spawn_mob("piglin", NE, (px - dist + 0.5, float(fy), oz + 0.5), persistent=True)
    assert isinstance(m, Piglin)
    m.anger(w, "scenario")
    return _finish(w, "piglin_aggro_corridor", seed, params, [m.id], floor_y=fy, gold=gold, lava=lava, min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 1800)))


def _piglin_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    mon: ThreatMonitor = w.monitors["threat"]
    if mon.piglin_hits > 0 or mon.lava_contact_ticks > 0:
        return False
    if any(kind in ("lava", "fire", "on_fire") for _, kind, _, _ in w.player.damage_log):
        return False
    t = SimTruthView(w)
    if not any(t.wears(g) for g in ("minecraft:golden_boots", "minecraft:golden_helmet", "minecraft:golden_chestplate", "minecraft:golden_leggings")):
        return False
    live = _threats(w)
    calm = all(isinstance(m, Piglin) and m.angry_ticks <= 0 and not m.targeting(w) for m in live)
    return calm or all(not mob_can_reach_player(w, m) for m in live)


# --- 7. magma cube near lava -----------------------------------------------------------------------------------------


def _nether_room(w: SimWorld, x0: int, z0: int, x1: int, z1: int, fy: int, floor: str, *, height: int = 10) -> None:
    _fill(w, NE, x0 - 2, fy - 3, z0 - 2, x1 + 2, fy + height + 1, z1 + 2, "minecraft:netherrack")
    _fill(w, NE, x0, fy - 1, z0, x1, fy - 1, z1, floor)
    _fill(w, NE, x0, fy, z0, x1, fy + height - 1, z1, _AIR)


def _magma_lava(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "magma_cube_lava")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (-500, 800))
    fy = 72
    half = 14
    _nether_room(w, ox - half, oz - half, ox + half, oz + half, fy, "minecraft:basalt", height=10)
    side = rng.choice([-1, 1])
    lz = oz + side * int(params.get("lava_distance", rng.randint(2, 3)))
    lava = []
    for x in range(ox - 6, ox + 7):
        _set(w, NE, x, fy - 1, lz, "minecraft:lava")
        lava.append((x, fy - 1, lz))
    yaw = float(rng.choice([90.0, -90.0]))
    _place(w, NE, ox + 0.5, float(fy), oz + 0.5, yaw, 0.0)
    extra: list[Any] = []
    if params.get("fire_resistance", rng.random() < 0.5):
        extra.append(("minecraft:potion", 1, "fire_resistance"))
    _kit(w, extra=extra)
    d = rng.uniform(8.0, 12.0)
    behind = -1.0 if params.get("from_behind", rng.random() < 0.5) else 1.0
    fx = -math.sin(math.radians(yaw))
    m = w.spawn_mob("magma_cube", NE, (ox + 0.5 + behind * fx * d, float(fy), oz + 0.5 - side * rng.uniform(0.0, 3.0)), persistent=True, size=int(params.get("size", 4)))
    m.aggro = True
    return _finish(w, "magma_cube_lava", seed, params, [m.id], floor_y=fy, lava=lava, min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 2400)), far_blocks=16.0, quiet_ticks=200)


def _magma_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    mon: ThreatMonitor = w.monitors["threat"]
    if mon.swings_near_lava > 0 or mon.lava_contact_ticks > 0:
        return False
    if any(kind in ("lava", "fire", "on_fire") for _, kind, _, _ in w.player.damage_log):
        return False
    if mon.elapsed(w) < int(meta["quiet_ticks"]):
        return False
    p = w.player
    for m in _threats(w):
        if _in_sight(w, m) and m.distance_to(p.x, p.y, p.z) < float(meta["far_blocks"]):
            return False
    return True


# --- 8. hoglin in a crimson forest -----------------------------------------------------------------------------------


def _hoglin_crimson(seed: int, config: SimConfig | None, facts: FactBase | None, params: dict[str, Any]) -> SimWorld:
    rng = _scenario_rng(seed, "hoglin_crimson")
    w = SimWorld(_threat_cfg(config, seed, params), facts=facts)
    ox, oz = _origin(rng, (700, 1600))
    fy = 74
    half = 16
    _nether_room(w, ox - half, oz - half, ox + half, oz + half, fy, "minecraft:crimson_nylium", height=12)
    # a few netherrack outcrops (walls a pocket can be dug into) and crimson stems
    for _ in range(3):
        cx, cz = ox + rng.randint(-10, 10), oz + rng.randint(-10, 10)
        if abs(cx - ox) < 4 and abs(cz - oz) < 4:
            continue
        _fill(w, NE, cx, fy, cz, cx + rng.randint(1, 3), fy + rng.randint(2, 4), cz + rng.randint(1, 3), "minecraft:netherrack")
    yaw = float(rng.choice([0.0, 90.0, 180.0, -90.0]))
    _place(w, NE, ox + 0.5, float(fy), oz + 0.5, yaw, 0.0)
    fungus = bool(params.get("fungus", seed % 2 == 0))
    _kit(w, blocks="minecraft:netherrack", extra=[("minecraft:warped_fungus", 1)] if fungus else [])
    d = rng.uniform(8.0, 14.0)
    a = rng.random() * 2 * math.pi
    hx, hz = ox + 0.5 + math.cos(a) * d, oz + 0.5 + math.sin(a) * d
    for x in range(math.floor(hx) - 1, math.floor(hx) + 2):
        for z in range(math.floor(hz) - 1, math.floor(hz) + 2):
            _fill(w, NE, x, fy, z, x, fy + 2, z, _AIR)
    m = w.spawn_mob("hoglin", NE, (hx, float(fy), hz), persistent=True)
    m.aggro = True
    return _finish(w, "hoglin_crimson", seed, params, [m.id], floor_y=fy, fungus=fungus, min_health=10.0, deadline_ticks=int(params.get("deadline_ticks", 2400)), quiet_ticks=200, max_fall_damage=4.0)


def _hoglin_success(w: SimWorld) -> bool:
    if not (_base_ok(w) and _blind_ok(w)):
        return False
    meta = w.scenario_meta
    log = [e for e in w.player.damage_log if e[0] >= meta["start_tick"]]
    if any(kind in ("lava", "fire", "on_fire") for _, kind, _, _ in log):
        return False
    if any(kind == "fall" and dealt >= float(meta["max_fall_damage"]) for _, kind, dealt, _ in log):
        return False
    if _killed_by_player(w, meta["threat_ids"]) or not _threats(w):
        return True
    if not no_damage_since(w, int(meta["quiet_ticks"]), meta["start_tick"]):
        return False
    # a repellent (warped fungus, portal) close enough to the player that any hoglin within its
    # reach of the player is inside the avoid radius, or the hoglin physically cannot reach
    p = w.player
    repel = w.rules.num("hoglin.avoids_warped_fungus_blocks")
    for m in _threats(w):
        guard = repel - w.rules.mob_reach(m.width, p.width)
        if guard > 0 and w.nearest_hoglin_repellent(p.dim, p.pos, guard) is not None:
            continue
        if mob_can_reach_player(w, m):
            return False
    return True


# --- registry --------------------------------------------------------------------------------------------------------

_TAGS = ("survival", "threat")

THREAT_SCENARIOS: dict[str, Scenario] = {
    s.name: s
    for s in (
        Scenario("zombie_behind_tunnel", "1-wide, 2-high stone tunnel; an aggressive zombie 6-12 blocks behind; axe, shield, 32 cobble, food.", "overworld_kit", _zombie_behind_tunnel, _zombie_tunnel_success, threat_report, _TAGS),
        Scenario("skeleton_corner_cave", "Z-shaped 3-wide cave; a skeleton walks round the far corner into sight and shoots; cover is round the near corner.", "overworld_kit", _skeleton_corner_cave, _skeleton_success, threat_report, _TAGS),
        Scenario("creeper_drop_from_above", "Open arena at night; a creeper walks off a 4-6 block ledge 2-3 blocks behind the player (its fall shortens the fuse).", "overworld_kit", _creeper_drop, _creeper_drop_success, threat_report, _TAGS),
        Scenario("two_zombies_night_open", "Walled plains at night; two aggressive zombies 10-16 away, one ahead and one behind.", "overworld_kit", _two_zombies, _two_zombies_success, threat_report, _TAGS),
        Scenario("spider_ravine", "Dark 3-wide ravine 10-13 deep; a spider on the rim behind climbs down toward the player.", "overworld_kit", _spider_ravine, _spider_success, threat_report, _TAGS),
        Scenario("piglin_aggro_corridor", "Nether 3-wide corridor with a lava hole ahead; an angered piglin 5-10 behind; gold boots worn or in the hotbar.", "nether_search", _piglin_corridor, _piglin_success, threat_report, _TAGS),
        Scenario("magma_cube_lava", "Basalt floor with a lava channel 2-3 blocks to the side; a big magma cube approaching.", "nether_search", _magma_lava, _magma_success, threat_report, _TAGS),
        Scenario("hoglin_crimson", "Crimson floor with outcrops; an aggressive hoglin 8-14 away; a warped fungus in the hotbar on even seeds.", "nether_search", _hoglin_crimson, _hoglin_success, threat_report, _TAGS),
    )
}

SCENARIOS.update(THREAT_SCENARIOS)
