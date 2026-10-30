"""What the player can perceive, as core channel payloads (SIM provenance).

The simulator reports only what a human could see or hear at that moment:

* F3: values at overlay precision (XYZ to 3 decimals, facing to 0.1 degree), the 1.16.1
  ``Chunk:`` line, ``E: a/b`` (a = entities in the view frustum within entity render
  distance, b = entities in loaded chunks; persistent bastion entities count in both, the
  spawn-cap counters M/C count only non-persistent mobs, which is what makes the
  ``b - (M + C)`` bastion signal work), light (sky and block parts), biome and day,
  targeted block and fluid within 20 blocks. Values the simulator does not model (local
  difficulty, FPS, XP level) are None - never a made-up constant. Hidden (UNKNOWN) when F3
  is off, behind the pause menu, on the death screen and during the credits.
* Detections: entities, eyes, crystals, breath clouds, dropped items, route-relevant blocks
  and structures, each only when inside the FOV and in line of sight, with perspective
  pixel geometry for the configured window; the dragon head hitbox only with F3+B. Under
  the default ``SimConfig.perception_profile = "pixel"`` they carry only what a pixel
  detector could: a seeded, quantised distance estimate whose error grows as the object
  shrinks on screen, a confidence from apparent size and the visible fraction, no world
  coordinates, no classifier-impossible labels (a thrown eye is just ``eye_of_ender``) and
  water surfaces without a source/flowing distinction (``sim.perception``). ``"oracle"``
  (OracleDriver, test kits) keeps exact distances, confidence 1 and ``pos:`` block tags.
* Hazards: visible lava / fire / magma in range and drop or void edges next to the feet.
* Under an F3+Esc pause (no menu) the frozen 3D view stays readable: detections, hazards
  and subtitles are known there and UNKNOWN only behind the Esc pause menu.
* Eye track: behaviour (rising/sinking) is derived from the visible samples only and the
  outcome only from a sighting near the end or the shatter subtitle; otherwise UNKNOWN.
* Subtitles and chat carry language KEYS (``Subtitle.key``; ``GameText.source =
  "lang:<key>"``); the rendered text comes from ``SimConfig.lang`` when provided (e.g. a
  SyntheticAssetSource language table) and is otherwise the key itself.
"""

import math
from typing import TYPE_CHECKING, Any, Collection

import numpy as np

from rsg.core.items import ItemStack, SlotReading
from rsg.core.observation import (
    BossBar,
    ChatKind,
    ChatLine,
    DeathInfo,
    Detection,
    EffectReading,
    EyeBehaviour,
    EyeOutcome,
    EyeSample,
    EyeThrow,
    F3Readout,
    GameText,
    HazardKind,
    HazardObservation,
    HudState,
    PieChart,
    PieEntry,
    ScreenRect,
    ScreenState,
    ScreenType,
    Subtitle,
    SubtitleDirection,
    subtitle_key_stem,
)
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, cardinal_from_yaw, wrap_degrees, yaw_delta

from .chunks import META_EYE
from .entities import AreaCloud, Entity, EyeOfEnder, ItemEntity, Projectile
from .inventory import SimStack
from .mobs import Mob
from .physics import raycast_blocks
from .rng import hash_ints, unit_from_hash
from .terrain import NETHER_BIOMES

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = [
    "Camera",
    "EyeTrackState",
    "bossbar",
    "chat_lines",
    "death_info",
    "detections",
    "eye_track",
    "f3_readout",
    "hazards",
    "hud_state",
    "pie_chart",
    "pie_children",
    "screen_state",
    "subtitle_arrow",
    "subtitle_arrow_model",
    "subtitles",
    "INTERESTING_BLOCKS",
]

INTERESTING_BLOCKS: tuple[str, ...] = (
    "minecraft:oak_log",
    "minecraft:birch_log",
    "minecraft:spruce_log",
    "minecraft:warped_stem",
    "minecraft:iron_ore",
    "minecraft:coal_ore",
    "minecraft:gold_ore",
    "minecraft:nether_gold_ore",
    "minecraft:gravel",
    "minecraft:obsidian",
    "minecraft:crying_obsidian",
    "minecraft:crafting_table",
    "minecraft:furnace",
    "minecraft:chest",
    "minecraft:white_bed",
    "minecraft:gold_block",
    "minecraft:spawner",
    "minecraft:end_portal_frame",
    "minecraft:end_portal",
    "minecraft:nether_portal",
    "minecraft:hay_block",
    "minecraft:warped_fungus",
    "minecraft:bookshelf",
    "minecraft:stone_bricks",
    "minecraft:iron_bars",
    "minecraft:sand",
)

_PROJECTILE_CLS = {"ghast_fireball": "entity.minecraft.fireball", "small_fireball": "entity.minecraft.small_fireball"}


def _lang(world: "SimWorld", key: str, args: tuple[str, ...] = ()) -> str:
    text = world.config.lang.get(key)
    if text is None:
        return key if not args else key + "[" + ",".join(a for a in args if a) + "]"
    try:
        return text % tuple(args) if "%" in text else text
    except (TypeError, ValueError):
        return text


# --- camera --------------------------------------------------------------------------------------------------------


class Camera:
    """Perspective camera at the player's eye (vertical FOV = the FOV setting)."""

    def __init__(self, world: "SimWorld") -> None:
        p = world.player
        self.eye = p.eye()
        self.yaw = p.yaw
        self.pitch = p.pitch
        self.f = p.look_vec()
        fx, fy, fz = self.f
        if abs(fy) > 0.999:
            yr = math.radians(p.yaw)
            r = (-math.cos(yr), 0.0, -math.sin(yr))
        else:
            r = (fy * 0 - fz * 1, fz * 0 - fx * 0, fx * 1 - fy * 0)  # f x up
            n = math.sqrt(r[0] ** 2 + r[1] ** 2 + r[2] ** 2)
            r = (r[0] / n, r[1] / n, r[2] / n)
        self.r = r
        self.u = (r[1] * fz - r[2] * fy, r[2] * fx - r[0] * fz, r[0] * fy - r[1] * fx)
        self.w, self.h = world.config.window
        vf = math.radians(world.client.fov)
        self.tv = math.tan(vf / 2)
        self.th = self.tv * self.w / self.h

    def project(self, x: float, y: float, z: float) -> tuple[float, float, float] | None:
        """(px, py, depth) or None when behind the camera."""
        dx, dy, dz = x - self.eye[0], y - self.eye[1], z - self.eye[2]
        depth = dx * self.f[0] + dy * self.f[1] + dz * self.f[2]
        if depth <= 1e-6:
            return None
        sx = (dx * self.r[0] + dy * self.r[1] + dz * self.r[2]) / depth / self.th
        sy = (dx * self.u[0] + dy * self.u[1] + dz * self.u[2]) / depth / self.tv
        return (self.w / 2 * (1 + sx), self.h / 2 * (1 - sy), depth)

    def in_view(self, x: float, y: float, z: float, margin: float = 0.0) -> bool:
        pr = self.project(x, y, z)
        if pr is None:
            return False
        return -margin <= pr[0] <= self.w + margin and -margin <= pr[1] <= self.h + margin

    def offsets(self, x: float, y: float, z: float) -> tuple[float, float, float]:
        """(yaw offset, pitch offset, world yaw) of a point, F3 convention."""
        dx, dz = x - self.eye[0], z - self.eye[2]
        dy = y - self.eye[1]
        wyaw = wrap_degrees(math.degrees(math.atan2(-dx, dz))) if (dx or dz) else self.yaw
        wpitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
        return yaw_delta(self.yaw, wyaw), wpitch - self.pitch, wyaw


def _point_visible(world: "SimWorld", cam: Camera, pt: tuple[float, float, float], target_block: tuple[int, int, int] | None = None) -> bool:
    x, y, z = pt
    if not cam.in_view(x, y, z):
        return False
    st = world.store(world.player.dim)
    opaque = world.blocks.OPAQUE
    dx, dy, dz = x - cam.eye[0], y - cam.eye[1], z - cam.eye[2]
    d = math.sqrt(dx * dx + dy * dy + dz * dz)
    if d < 1e-6:
        return True
    if target_block is not None:
        hit = raycast_blocks(st, cam.eye, (dx, dy, dz), d + 0.5, lambda b, m: b != 0 and (opaque[b] or world.blocks.SOLID[b]))
        return hit is not None and (hit.x, hit.y, hit.z) == tuple(target_block)
    return raycast_blocks(st, cam.eye, (dx, dy, dz), d - 0.05, lambda b, m: opaque[b]) is None


def _visible(world: "SimWorld", cam: Camera, pts: list[tuple[float, float, float]], *, target_block: tuple[int, int, int] | None = None) -> bool:
    """True when any of ``pts`` is in the view frustum with a clear line of sight."""
    return any(_point_visible(world, cam, pt, target_block) for pt in pts)


def _visible_fraction(world: "SimWorld", cam: Camera, pts: list[tuple[float, float, float]], *, target_block: tuple[int, int, int] | None = None) -> float:
    """Fraction of ``pts`` that are in view with a clear line of sight (occlusion proxy)."""
    if not pts:
        return 0.0
    return sum(1 for pt in pts if _point_visible(world, cam, pt, target_block)) / len(pts)


def _box_points(box: Any) -> list[tuple[float, float, float]]:
    """Centre plus the eight corners (slightly inset) of an AABB."""
    ix = (box.maxx - box.minx) * 0.1
    iy = (box.maxy - box.miny) * 0.1
    iz = (box.maxz - box.minz) * 0.1
    pts = [((box.minx + box.maxx) / 2, (box.miny + box.maxy) / 2, (box.minz + box.maxz) / 2)]
    for x in (box.minx + ix, box.maxx - ix):
        for y in (box.miny + iy, box.maxy - iy):
            for z in (box.minz + iz, box.maxz - iz):
                pts.append((x, y, z))
    return pts


# --- F3 ------------------------------------------------------------------------------------------------------------


def _f3_visible(world: "SimWorld") -> tuple[bool, str]:
    p = world.player
    if not world.client.f3:
        return False, "f3 overlay hidden"
    if world.paused and world.pause_variant == "esc_menu":
        return False, "pause menu covers the overlay"
    if not p.alive:
        return False, "death screen"
    if p.screen_special == "credits":
        return False, "credits"
    return True, ""


def entity_counts(world: "SimWorld", cam: Camera | None = None) -> tuple[int, int, dict[str, int]]:
    """(rendered a, loaded b, spawn-cap counts) as the F3 lines show them."""
    p = world.player
    cam = cam or Camera(world)
    rd = world.client.render_distance * 16
    erd = min(rd, 64.0 * world.config.entity_distance_scaling)
    loaded = 1  # the player
    rendered = 0
    caps = {"monster": 0, "creature": 0, "ambient": 0, "water": 0, "misc": 0}
    for e in world.entities.values():
        if e.removed or e.dim is not p.dim:
            continue
        if abs(e.x - p.x) > rd or abs(e.z - p.z) > rd:
            continue
        loaded += 1
        if isinstance(e, Mob) and not e.persistent and e.category in caps:
            caps[e.category] += 1
        if math.dist(e.center(), cam.eye) <= erd and cam.in_view(*e.center()):
            rendered += 1
    for rec in world.structures.records:
        if rec.kind != "bastion" or rec.dim is not p.dim or not rec.built:
            continue
        cx, cy, cz = rec.center
        if abs(cx - p.x) > rd or abs(cz - p.z) > rd:
            continue
        alive = sum(1 for i in rec.mob_ids if i in world.entities and not world.entities[i].removed)
        extra = max(0, int(rec.attrs.get("signal_entities", 0)) - len(rec.mob_ids))
        _ = alive
        loaded += extra
        if math.dist((cx, cy + 4, cz), cam.eye) <= erd and cam.in_view(cx, cy + 4, cz, margin=200):
            rendered += extra
    return rendered, loaded, caps


def f3_readout(world: "SimWorld") -> F3Readout | None:
    ok, _ = _f3_visible(world)
    if not ok:
        return None
    p = world.player
    st = world.store(p.dim)
    bx, by, bz = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    yaw = round(wrap_degrees(p.yaw), 1)
    if yaw == -180.0:
        yaw = 180.0
    cam = Camera(world)
    a, b, caps = entity_counts(world, cam)
    sky, blk = world.light_parts(p.dim, p.x, p.eye()[1], p.z)
    light = max(sky, blk)
    tb = world.target_block(float(world.rules.player["f3_target_range"]))
    reg = world.blocks
    tf = raycast_blocks(st, p.eye(), p.look_vec(), float(world.rules.player["f3_target_range"]), lambda bb, m: bb != 0 and (reg.FLUID[bb] is not None or not reg.REPLACEABLE[bb]), fluid_shapes=True)
    # 1.16.1 DebugHud: "Targeted Fluid" names the block the fluid ray (fluids included) stops at, with
    # "minecraft:empty" when that block holds no fluid; the live overlay does exactly that (and the
    # motor's floor probe relies on it: an empty fluid line ending on the floor proves no fluid on it)
    fluid_hit = tf
    if p.dim is Dimension.OVERWORLD:
        biome = world.ow_gen.biome_at(p.x, p.z)
    elif p.dim is Dimension.NETHER:
        biome = world.nether_gen.biome_at(p.x, p.z)
    else:
        biome = "the_end"
    rd = world.client.render_distance
    return F3Readout(
        xyz=Vec3(round(p.x, 3), round(p.y, 3), round(p.z, 3)),
        block=BlockPos(bx, by, bz),
        chunk_relative=(bx & 15, by & 15, bz & 15),
        chunk=(bx >> 4, by >> 4, bz >> 4),
        facing=Facing(yaw, round(p.pitch, 1)),
        facing_cardinal=cardinal_from_yaw(p.yaw),
        dimension=p.dim,
        entities_rendered=a,
        entities_loaded=b,
        mob_counts=caps,
        spawn_chunks=(2 * min(rd, 8) + 1) ** 2,
        render_distance=rd,
        light_client=light,
        light_sky=sky,
        light_block=blk,
        biome=f"minecraft:{biome}",
        local_difficulty=None,  # not modelled by the simulator: unknown, not a made-up value
        day=world.total_days,
        targeted_block=BlockPos(tb.x, tb.y, tb.z) if tb else None,
        targeted_block_id=reg.name(tb.block) if tb else None,
        targeted_fluid=BlockPos(fluid_hit.x, fluid_hit.y, fluid_hit.z) if fluid_hit else None,
        targeted_fluid_id=(reg.name(fluid_hit.block) if reg.FLUID[fluid_hit.block] else "minecraft:empty") if fluid_hit else None,
        fps=None,  # the simulator renders no frames
    )


# --- HUD -----------------------------------------------------------------------------------------------------------


def slot_reading(st: SimStack | None, unreadable: Collection[str] = ()) -> SlotReading:
    if st is None:
        return SlotReading.empty()
    if st.item in unreadable:
        return SlotReading.unknown()
    return SlotReading(state="stack", stack=ItemStack(item=st.item, count=max(1, min(64, st.count)), variant=st.variant, damage=st.damage or None))


def lagged_health(world: "SimWorld") -> float:
    """The health the HUD shows to a lagging capture (``SimConfig.perception_lag_ticks``): the value at
    the end of the tick ``perceived_lag`` ticks ago (the current one without lag or history)."""
    lag = int(getattr(world, "perceived_lag", 0) or 0)
    if lag <= 0 or not world.health_history:
        return world.player.health
    want = world.tick - lag
    for t, h in reversed(world.health_history):
        if t <= want:
            return h
    return world.health_history[0][1]


def hud_state(world: "SimWorld") -> HudState | None:
    p = world.player
    if not p.alive or p.screen_special == "credits":
        return None
    if world.paused and world.pause_variant == "esc_menu":
        return None
    inv = p.inventory
    in_water, in_lava, eye_water = world._fluid_state()
    st = world.store(p.dim)
    eb = st.get(math.floor(p.x), math.floor(p.eye()[1]), math.floor(p.z))
    maxair = int(world.rules.player["max_air_ticks"])
    air = 10 if (not eye_water and p.air >= maxair) else max(0, min(10, math.ceil(max(0, p.air) * 10 / maxair)))
    held = inv.held
    tool = world.items.get(held.item).tool if held else None
    spd = tool.attack_speed if tool else float(world.rules.combat["hand_speed"])
    period = world.rules.tps / spd
    cooldown = min(1.0, (p.since_swing + 0.5) / period)
    effects = tuple(EffectReading(effect=f"minecraft:{name}", remaining_s=round(t / world.rules.tps, 1), amplifier=amp) for name, (t, amp) in sorted(p.effects.items()))
    armor, _ = inv.armor_points()
    health = lagged_health(world)
    return HudState(
        health=float(math.ceil(health)) if health > 0 else 0.0,
        absorption=float(math.ceil(p.absorption)),
        hunger=int(p.hunger),
        saturation_estimate=None,
        air=air,
        armor=int(armor),
        xp_level=None,  # the simulator has no XP model
        selected_slot=inv.selected,
        hotbar=tuple(slot_reading(s, world.config.unreadable_items) for s in inv.main[:9]),
        offhand=slot_reading(inv.offhand, world.config.unreadable_items),
        effects=effects,
        on_fire=p.fire_ticks > 0,
        in_lava_overlay=world.blocks.FLUID[eb] == "lava",
        underwater=eye_water,
        attack_cooldown=round(cooldown, 3),
        mounted=p.mounted is not None,
    )


# --- screen --------------------------------------------------------------------------------------------------------

_WINDOW_TYPES = {"inventory": ScreenType.INVENTORY, "crafting_table": ScreenType.CRAFTING_TABLE, "furnace": ScreenType.FURNACE, "chest_small": ScreenType.CHEST_SMALL}
_TITLES = {"inventory": "container.inventory", "crafting_table": "container.crafting", "furnace": "container.furnace", "chest_small": "container.chest"}


def _rect(i: int, cols: int = 9, x0: int = 400, y0: int = 200) -> ScreenRect:
    return ScreenRect(x=x0 + (i % cols) * 36, y=y0 + (i // cols) * 36, w=32, h=32)


def screen_state(world: "SimWorld") -> ScreenState:
    p = world.player
    if world.paused and world.pause_variant != "tick_freeze":  # the TRAINING tick freeze opens no screen
        stype = ScreenType.PAUSE_F3ESC if world.pause_variant == "f3_esc" else ScreenType.PAUSE_MENU
        widgets = {} if stype is ScreenType.PAUSE_F3ESC else {"pause_menu.back_to_game": _rect(0, 1, 540, 200), "pause_menu.options": _rect(1, 1, 540, 200), "pause_menu.save_and_quit": _rect(3, 1, 540, 200)}
        return ScreenState(screen=stype, widgets=widgets)
    if not p.alive:
        d = p.death
        return ScreenState(
            screen=ScreenType.DEATH,
            widgets={"death.respawn": _rect(0, 1, 540, 360), "death.title_screen": _rect(1, 1, 540, 360)},
            title=GameText(text=_lang(world, d.key, ("Player",)) if d else "death", source=f"lang:{d.key}" if d else "game"),
        )
    if p.screen_special == "credits":
        return ScreenState(screen=ScreenType.CREDITS, widgets={"credits.close": _rect(0, 1, 1200, 20)})
    w = p.window
    if w is None:
        return ScreenState(screen=ScreenType.IN_GAME)
    slots = {sid: slot_reading(w.peek(sid), world.config.unreadable_items) for sid in w.slot_ids()}
    widgets: dict[str, ScreenRect] = {}
    rb_open: bool | None = None
    if w.kind in ("inventory", "crafting_table"):
        widgets["inventory.recipe_book_toggle"] = ScreenRect(x=520, y=300, w=20, h=18)
        rb_open = world.client.recipe_book_open
        if rb_open:
            size = 2 if w.kind == "inventory" else 3
            seen: list[str] = []
            for r in world.recipes.recipes:
                if r.grid_size() <= size and r.result not in seen and world.recipes._plan(p.inventory, r) is not None:
                    seen.append(r.result)
            for i, item in enumerate(seen):
                widgets[f"recipe_book.recipe.{item}"] = _rect(i, 5, 200, 120)
    return ScreenState(
        screen=_WINDOW_TYPES[w.kind],
        slots=slots,
        cursor=slot_reading(p.inventory.cursor, world.config.unreadable_items) if p.inventory.cursor else SlotReading.empty(),
        recipe_book_open=rb_open,
        widgets=widgets,
        title=GameText(text=_lang(world, _TITLES[w.kind]), source=f"lang:{_TITLES[w.kind]}"),
    )


# --- detections ----------------------------------------------------------------------------------------------------


def _bbox_px(cam: Camera, box: Any) -> tuple[int, int, int, int] | None:
    xs, ys = [], []
    for x in (box.minx, box.maxx):
        for y in (box.miny, box.maxy):
            for z in (box.minz, box.maxz):
                pr = cam.project(x, y, z)
                if pr is None:
                    return None
                xs.append(pr[0])
                ys.append(pr[1])
    x0, x1 = max(0, int(min(xs))), min(cam.w, int(max(xs)))
    y0, y1 = max(0, int(min(ys))), min(cam.h, int(max(ys)))
    if x1 <= x0 or y1 <= y0:
        return None
    return (x0, y0, x1, y1)


def _pixel_profile(world: "SimWorld") -> bool:
    return world.config.perception_profile == "pixel"


def _gauss(*key: int | str) -> float:
    """A deterministic standard normal draw keyed by ``key`` (Box-Muller on two hashes);
    it never touches the world's random streams, so reading perception cannot change the
    simulation."""
    u1 = max(1e-12, unit_from_hash(hash_ints(*key, "u1")))
    u2 = unit_from_hash(hash_ints(*key, "u2"))
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def _apparent_px(cam: Camera, point: tuple[float, float, float], bbox: tuple[int, int, int, int] | None, size_blocks: float) -> float:
    """Apparent height in pixels: the projected box, else ``size_blocks`` at the point's depth."""
    if bbox is not None:
        return float(max(1, bbox[3] - bbox[1]))
    pr = cam.project(*point)
    depth = pr[2] if pr else math.dist(cam.eye, point)
    return max(1.0, size_blocks * cam.h / (2.0 * cam.tv * max(depth, 1e-3)))


def _det(
    world: "SimWorld",
    cam: Camera,
    cls: str,
    point: tuple[float, float, float],
    *,
    box: Any = None,
    tags: tuple[str, ...] = (),
    track: int | None = None,
    confidence: float = 1.0,
    vis: float = 1.0,
    size_blocks: float | None = None,
) -> Detection:
    """One detection. ``vis`` is the visible fraction of the object's sample points.

    Pixel profile: the distance gets seeded multiplicative noise whose sigma grows as the
    apparent size shrinks, then is quantised (``sim.perception``); confidence comes from
    apparent size x visible fraction; ``pos:`` world-coordinate tags are removed."""
    yo, po, wy = cam.offsets(*point)
    pr = cam.project(*point)
    bbox = _bbox_px(cam, box) if box is not None else None
    dist = math.dist(cam.eye, point)
    if _pixel_profile(world):
        cfg = world.rules.perception
        size = float(cfg["block_size_blocks"]) if size_blocks is None else size_blocks
        h_px = _apparent_px(cam, point, bbox, size)
        sigma = min(float(cfg["distance_rel_sigma_max"]), float(cfg["distance_rel_sigma_floor"]) + float(cfg["distance_px_coeff"]) / h_px)
        key = track if track is not None else f"{cls}@{math.floor(point[0])},{math.floor(point[1])},{math.floor(point[2])}"
        noisy = dist * max(0.05, 1.0 + sigma * _gauss(world.seed, world.tick, cls, key))
        q = float(cfg["distance_quantum_blocks"])
        dist_est = max(q, round(noisy / q) * q)
        conf = confidence * min(1.0, h_px / float(cfg["full_confidence_px"])) * max(0.0, min(1.0, vis))
        conf = round(max(float(cfg["min_confidence"]), min(1.0, conf)), 3)
        tags = tuple(t for t in tags if not t.startswith("pos:"))
    else:
        dist_est = round(dist, 3)
        conf = confidence
    return Detection(
        cls=cls,
        bbox_px=bbox,
        center_px=(round(pr[0], 2), round(pr[1], 2)) if pr else None,
        yaw_offset_deg=round(yo, 3),
        pitch_offset_deg=round(po, 3),
        world_yaw=round(wy, 3),
        distance_est=dist_est,
        confidence=conf,
        track_id=track,
        tags=tags,
    )


def _menu_paused(world: "SimWorld") -> bool:
    """The Esc pause menu covers the 3D view; an F3+Esc pause leaves the frozen view visible."""
    return world.paused and world.pause_variant == "esc_menu"


def detections(world: "SimWorld") -> tuple[Detection, ...] | None:
    p = world.player
    if not p.alive or _menu_paused(world) or p.screen_special == "credits":
        return None
    cam = Camera(world)
    rd = world.client.render_distance * 16
    erd = min(rd, 64.0 * world.config.entity_distance_scaling)
    out: list[Detection] = []
    hb = ("hitbox_visible",) if world.client.hitboxes else ()
    from .dragon import Dragon

    for e in world.entities_near(p.dim, cam.eye, erd):
        if e.removed:
            continue
        c = e.center()
        if isinstance(e, Dragon):
            pts = [c, e.head_pos()]
            if _visible(world, cam, pts):
                out.append(_det(world, cam, "entity.minecraft.ender_dragon", c, box=e.box(), tags=e.tags(world) + hb, track=e.id, vis=_visible_fraction(world, cam, pts)))
            if world.client.hitboxes and _visible(world, cam, [e.head_pos()]):
                out.append(_det(world, cam, "hitbox.dragon.head", e.head_pos(), box=e.head_box(), tags=e.tags(world) + hb, track=e.id))
            continue
        if isinstance(e, AreaCloud):
            # a breath cloud lies on the ground: sample its middle and rim, line of sight needed
            cy = e.y + 0.3
            pts = [(e.x, cy, e.z)] + [(e.x + e.radius * 0.7 * dx, cy, e.z + e.radius * 0.7 * dz) for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1))]
            if _visible(world, cam, pts):
                out.append(_det(world, cam, e.detection_cls(), (e.x, cy, e.z), tags=(f"radius:{e.radius:g}",), track=e.id, vis=_visible_fraction(world, cam, pts), size_blocks=2.0 * e.radius))
            continue
        pts = [c, e.eye()] if not isinstance(e, (ItemEntity, Projectile, EyeOfEnder)) else [c]
        if not _visible(world, cam, pts):
            continue
        if isinstance(e, Projectile):
            cls = _PROJECTILE_CLS.get(e.kind, f"entity.minecraft.{e.kind}")
        else:
            cls = e.detection_cls()
        vis = _visible_fraction(world, cam, _box_points(e.box())) if _pixel_profile(world) else 1.0
        out.append(_det(world, cam, cls, c, box=e.box(), tags=e.tags(world) + hb, track=e.id, vis=max(vis, 1.0 / 9.0)))
    out += _block_detections(world, cam)
    out += _structure_detections(world, cam)
    held = p.inventory.held
    if held is not None and held.item == "minecraft:filled_map" and held.extra and "target" in held.extra:
        tx, tz = held.extra["target"]
        yo, _, wy = cam.offsets(tx + 0.5, cam.eye[1], tz + 0.5)
        md = math.hypot(tx + 0.5 - p.x, tz + 0.5 - p.z)
        # a treasure map is drawn at 2 blocks per map pixel: that is all a reader can resolve
        md = round(md / 2.0) * 2.0 if _pixel_profile(world) else round(md, 1)
        out.append(Detection(cls="map.treasure_marker", yaw_offset_deg=round(yo, 3), world_yaw=round(wy, 3), distance_est=md, confidence=1.0))
    out.sort(key=lambda d: (d.distance_est if d.distance_est is not None else 1e9, d.cls))
    return tuple(out)


def _block_detections(world: "SimWorld", cam: Camera) -> list[Detection]:
    p = world.player
    st = world.store(p.dim)
    R = world.config.block_detect_radius
    ids = world.blocks.ids(*INTERESTING_BLOCKS)
    bx, by, bz = math.floor(cam.eye[0]), math.floor(cam.eye[1]), math.floor(cam.eye[2])
    r = int(R)
    found = st.find_blocks(ids, range((bx - r) >> 4, ((bx + r) >> 4) + 1), range((bz - r) >> 4, ((bz + r) >> 4) + 1), by - 16, by + 16, generate=False)
    water_src = st.find_blocks({world.blocks.WATER}, range((bx - 12) >> 4, ((bx + 12) >> 4) + 1), range((bz - 12) >> 4, ((bz + 12) >> 4) + 1), by - 8, by + 4, generate=False)
    out: list[Detection] = []
    cand: list[tuple[float, int, int, int, str]] = []
    if len(found):
        c = found.astype(np.float64) + 0.5
        v = c - np.array(cam.eye)
        d = np.sqrt((v**2).sum(axis=1))
        # frustum pre-filter (vectorised) so blocks behind the camera or off screen do not
        # use up the line-of-sight budget below
        depth = v @ np.array(cam.f)
        with np.errstate(divide="ignore", invalid="ignore"):
            sx = (v @ np.array(cam.r)) / depth / cam.th
            sy = (v @ np.array(cam.u)) / depth / cam.tv
        keep = (depth > 1e-6) & (np.abs(sx) <= 1.1) & (np.abs(sy) <= 1.1) & (d <= R)
        idx = np.nonzero(keep)[0]
        order = idx[np.argsort(d[idx])]
        for i in order[: 4 * world.config.max_block_detections]:
            if d[i] > R:
                break
            x, y, z = (int(v) for v in found[i])
            cand.append((float(d[i]), x, y, z, world.blocks.name(st.get(x, y, z))))
    pixel = _pixel_profile(world)
    for (x, y, z) in water_src[:64]:
        x, y, z = int(x), int(y), int(z)
        # oracle profile: exact source blocks; pixel profile: any open water surface (a
        # detector cannot tell a source from a flowing cell reliably)
        if (pixel or st.get_meta(x, y, z) == 0) and st.get(x, y + 1, z) == 0:
            cand.append((math.dist(cam.eye, (x + 0.5, y + 0.5, z + 0.5)), x, y, z, "minecraft:water"))
    cand.sort()
    for dist, x, y, z, name in cand:
        if len(out) >= world.config.max_block_detections:
            break
        pts = [(x + 0.5, y + 0.5, z + 0.5), (x + 0.5, y + 0.99, z + 0.5)]
        if name == "minecraft:water":
            wpts = [(x + 0.5, y + 0.9, z + 0.5)]
            if not _visible(world, cam, wpts):
                continue
            vis = 1.0
        else:
            if not _visible(world, cam, pts, target_block=(x, y, z)):
                continue
            vis = _visible_fraction(world, cam, pts, target_block=(x, y, z)) if pixel else 1.0
        tags: tuple[str, ...] = ()
        if name == "minecraft:end_portal_frame":
            tags = ("filled",) if st.get_meta(x, y, z) & META_EYE else ("empty",)
        out.append(_det(world, cam, "block." + name.replace(":", ".", 1), (x + 0.5, y + 0.5, z + 0.5), tags=tags + (f"pos:{x},{y},{z}",), vis=vis))
    return out


_STRUCT_RANGE = {"village": 192.0, "shipwreck": 96.0, "ruined_portal": 128.0, "lava_pool": 96.0, "bastion": 160.0, "fortress": 160.0}


def _structure_detections(world: "SimWorld", cam: Camera) -> list[Detection]:
    p = world.player
    out: list[Detection] = []
    for rec in world.structures.records:
        rng = _STRUCT_RANGE.get(rec.kind)
        if rng is None or rec.dim is not p.dim:
            continue
        cx, cy, cz = rec.center
        if math.hypot(cx - p.x, cz - p.z) > rng:
            continue
        x0, z0, x1, z1 = rec.bbox
        top = cy + (12 if rec.kind in ("bastion", "fortress") else 4)
        pts = [(cx, top, cz), (x0 + 0.5, cy + 2, z0 + 0.5), (x1 + 0.5, cy + 2, z1 + 0.5), (x0 + 0.5, cy + 2, z1 + 0.5), (x1 + 0.5, cy + 2, z0 + 0.5)]
        if not _visible(world, cam, pts):
            continue
        tags: list[str] = []
        if rec.kind == "bastion":
            bt = rec.attrs.get("bastion_type")
            tags.append({"bridge": "rampart_count:2", "stables": "rampart_count:3"}.get(bt, "rampart_count:1"))
            if bt == "bridge":
                tags.append("bridge")
        out.append(_det(world, cam, f"structure.{rec.kind}", (cx, cy + 2, cz), tags=tuple(tags), confidence=0.9, vis=_visible_fraction(world, cam, pts), size_blocks=float(max(x1 - x0, z1 - z0, 8))))
    if p.dim is Dimension.NETHER:
        best: tuple[float, tuple[float, float, float]] | None = None
        # the sample columns of every ray in one noise evaluation (biome_at / floor_at per point,
        # vectorised: the per-point calls dominated a Nether scenario's run time)
        dists = (12, 24, 40, 64)
        cols = [(p.x - math.sin(math.radians(p.yaw + k * 8)) * d, p.z + math.cos(math.radians(p.yaw + k * 8)) * d) for k in range(-6, 7) for d in dists]
        gx = np.array([[math.floor(x) for x, _z in cols]], float)
        gz = np.array([[math.floor(z) for _x, z in cols]], float)
        gen = world.nether_gen
        warped = NETHER_BIOMES.index("warped_forest")
        is_warped = gen.biomes(gx, gz)[0] == warped
        floors = gen.floors(gx, gz)[0] if is_warped.any() else None
        for i, (x, z) in enumerate(cols):
            if not is_warped[i] or floors is None:
                continue
            dist = dists[i % len(dists)]
            if best is not None and dist >= best[0]:
                continue
            y = int(floors[i]) + 0.5
            if _visible(world, cam, [(x, y, z)]):
                best = (dist, (x, y, z))
        if best is not None:
            out.append(_det(world, cam, "biome.warped_forest", best[1], confidence=0.8, size_blocks=8.0))
    return out


# --- hazards -------------------------------------------------------------------------------------------------------


def hazards(world: "SimWorld") -> tuple[HazardObservation, ...] | None:
    p = world.player
    if not p.alive or _menu_paused(world) or p.screen_special == "credits":
        return None
    cam = Camera(world)
    st = world.store(p.dim)
    reg = world.blocks
    R = world.config.hazard_radius
    r = int(R)
    bx, by, bz = math.floor(p.x), math.floor(p.y), math.floor(p.z)
    out: list[HazardObservation] = []
    kinds = ((HazardKind.LAVA, {reg.LAVA}), (HazardKind.FIRE, {reg.FIRE}), (HazardKind.MAGMA, reg.ids("minecraft:magma_block")))
    for kind, ids in kinds:
        found = st.find_blocks(ids, range((bx - r) >> 4, ((bx + r) >> 4) + 1), range((bz - r) >> 4, ((bz + r) >> 4) + 1), by - 8, by + 8, generate=False)
        if not len(found):
            continue
        c = found.astype(np.float64) + np.array([0.5, 0.9, 0.5])
        d = np.sqrt(((c - np.array(cam.eye)) ** 2).sum(axis=1))
        n = 0
        for i in np.argsort(d)[:48]:
            if d[i] > R or n >= 8:
                break
            pt = (float(c[i][0]), float(c[i][1]), float(c[i][2]))
            if not _visible(world, cam, [pt]):
                continue
            yo, _, _ = cam.offsets(*pt)
            out.append(HazardObservation(kind=kind, yaw_offset_deg=round(yo, 2), distance_est=round(float(d[i]), 2), position=Vec3(*pt), confidence=1.0))
            n += 1
    # drop / void edges around the feet
    for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
        x, z = bx + dx, bz + dz
        if reg.SOLID[st.get(x, by, z)] or reg.SOLID[st.get(x, by - 1, z)]:
            continue
        depth = 1
        while depth < 64 and by - 1 - depth >= 0 and not reg.SOLID[st.get(x, by - 1 - depth, z)] and not reg.FLUID[st.get(x, by - 1 - depth, z)]:
            depth += 1
        void = by - 1 - depth < 0 or depth >= 64
        if void or depth >= 2:
            out.append(HazardObservation(kind=HazardKind.VOID if void and p.dim is Dimension.END else HazardKind.DROP, position=Vec3(x + 0.5, float(by), z + 0.5), distance_est=round(math.hypot(dx, dz), 2), depth_blocks=None if void else float(depth), confidence=1.0))
    return tuple(out)


# --- sound, chat, boss bar, eye, death ---------------------------------------------------------------------------


def subtitle_arrow_model(world: "SimWorld") -> str:
    """The configured arrow geometry: ``SimConfig.subtitle_arrow_model`` or ``sim.sound.arrow_model``."""
    return str(world.config.subtitle_arrow_model or world.rules.sound.get("arrow_model", "axes_30"))


def subtitle_arrow(world: "SimWorld", pos: tuple[float, float, float]) -> SubtitleDirection:
    """The arrow the overlay draws for a sound at ``pos`` relative to the player's current camera
    (recomputed every frame, so turning re-reads an entry that is still alive).

    * ``axes_30`` (legacy sim): LEFT/RIGHT when the horizontal side component exceeds
      ``axes_30_side_dot``, BOTH (ahead OR behind) within 30 degrees of the forward/back axis.
    * ``front_cone_60`` (vanilla SubtitleOverlay as recalled, V22 unverified): NONE when the look
      vector dot the unit direction exceeds ``front_cone_cos``; otherwise LEFT/RIGHT by the side
      sign, so a sound straight behind still gets an arrow.
    """
    p = world.player
    cfg = world.rules.sound
    ex, ey, ez = p.eye()
    d = math.dist(pos, (ex, ey, ez))
    if d <= 0.5:
        return SubtitleDirection.BOTH if subtitle_arrow_model(world) == "axes_30" else SubtitleDirection.NONE
    yr = math.radians(p.yaw)
    lx, lz = math.cos(yr), math.sin(yr)  # the player's LEFT (yaw 0 faces +Z, left is +X)
    if subtitle_arrow_model(world) == "front_cone_60":
        fx, fy, fz = p.look_vec()
        vx, vy, vz = (pos[0] - ex) / d, (pos[1] - ey) / d, (pos[2] - ez) / d
        if fx * vx + fy * vy + fz * vz > float(cfg.get("front_cone_cos", 0.5)):
            return SubtitleDirection.NONE
        side = vx * lx + vz * lz
        if side > 0:
            return SubtitleDirection.LEFT
        if side < 0:
            return SubtitleDirection.RIGHT
        return SubtitleDirection.NONE
    dx, dz = pos[0] - p.x, pos[2] - p.z
    n = math.hypot(dx, dz) or 1.0
    dot = (dx * lx + dz * lz) / n
    band = float(cfg.get("axes_30_side_dot", 0.5))
    return SubtitleDirection.LEFT if dot > band else (SubtitleDirection.RIGHT if dot < -band else SubtitleDirection.BOTH)


def subtitles(world: "SimWorld") -> tuple[Subtitle, ...] | None:
    """Live subtitle entries: one per key (the latest play refreshes position and age), within
    hearing range, younger than ``subtitle_ttl_ticks`` of WALL-CLOCK time (they age while the
    game is paused), each with the arrow for the current camera."""
    p = world.player
    if not p.alive or _menu_paused(world):
        return None
    cfg = world.rules.sound
    ttl = int(cfg["subtitle_ttl_ticks"])
    out: dict[str, Subtitle] = {}
    now = world.wall_ticks
    lag = int(getattr(world, "perceived_lag", 0) or 0)
    for ev in reversed(world.sounds):
        age = now - (ev.wall if ev.wall is not None else ev.tick)
        if age > ttl:
            break
        if lag > 0 and ev.tick > world.tick - lag:
            continue  # not read yet (SimConfig.perception_lag_ticks)
        if ev.dim is not p.dim or ev.key in out:
            continue
        direction = SubtitleDirection.NONE
        if ev.pos is not None:
            rng = float(cfg["default_range"])
            for frag, r in cfg["ranges"].items():
                if frag in ev.key:
                    rng = float(r)
            d = math.dist(ev.pos, p.eye())
            if d > rng:
                continue
            direction = subtitle_arrow(world, ev.pos)
        out[ev.key] = Subtitle(text=_lang(world, ev.key), key=ev.key, direction=direction, age_s=round(age / world.rules.tps, 2), stem=subtitle_key_stem(ev.key))
    return tuple(sorted(out.values(), key=lambda s: (s.age_s or 0.0, s.key or "")))


def chat_lines(world: "SimWorld") -> tuple[ChatLine, ...]:
    ttl = int(world.rules.sound["chat_ttl_ticks"])
    out = []
    for ev in world.chat_log[-20:]:
        age = world.tick - ev.tick
        if age > ttl:
            continue
        out.append(ChatLine(text=GameText(text=_lang(world, ev.key, ev.args), source=f"lang:{ev.key}"), kind=ChatKind.SYSTEM if ev.kind == "system" else ChatKind.CHAT, age_s=round(age / world.rules.tps, 2)))
    return tuple(out[-10:])


def bossbar(world: "SimWorld") -> BossBar | None:
    p = world.player
    d = world.dragon
    if d is None or p.dim is not Dimension.END or not p.alive or d.phase == "dead":
        return None
    return BossBar(name=_lang(world, "entity.minecraft.ender_dragon"), fraction=max(0.0, min(1.0, d.health / d.max_health)), color="pink")


class EyeTrackState:
    """Per-body memory of what the player saw of each thrown eye (sources keep one)."""

    def __init__(self) -> None:
        self.samples: dict[int, list[EyeSample]] = {}
        # (tick, elevation angle in degrees above the horizontal from the player's eye)
        self.sightings: dict[int, list[tuple[int, float]]] = {}
        self.outcomes: dict[int, EyeOutcome] = {}


def _eye_behaviour(world: "SimWorld", rec: dict[str, Any], sightings: list[tuple[int, float]]) -> EyeBehaviour:
    """RISING / SINKING from the change of the eye's elevation angle over the sightings.

    The eye leaves from the thrower's eye at elevation 0: while the player still stands
    where they threw (their own F3 position, ``thrown_from``) that launch is the baseline;
    after moving, only the trend between the first and last sightings counts."""
    cfg = world.rules.eye
    if len(sightings) < int(cfg["behaviour_min_samples"]):
        return EyeBehaviour.UNKNOWN
    p = world.player
    fx, fy, fz = rec["from"]
    tol = float(cfg["behaviour_baseline_tolerance_blocks"])
    if abs(p.x - fx) <= tol and abs(p.y - fy) <= tol and abs(p.z - fz) <= tol:
        base = (int(rec["start_tick"]), 0.0)
    else:
        base = sightings[0]
    if sightings[-1][0] - base[0] < int(cfg["behaviour_min_span_ticks"]):
        return EyeBehaviour.UNKNOWN
    delta = sightings[-1][1] - base[1]
    margin = float(cfg["behaviour_margin_deg"])
    if delta >= margin:
        return EyeBehaviour.RISING
    if delta <= -margin:
        return EyeBehaviour.SINKING
    return EyeBehaviour.UNKNOWN


def _shatter_heard(world: "SimWorld", end_tick: int) -> bool:
    """Was the eye's shatter subtitle shown (in hearing range, not behind the pause menu)?"""
    subs = subtitles(world)
    if not subs:
        return False
    ttl = int(world.rules.sound["subtitle_ttl_ticks"])
    return world.tick - end_tick <= ttl and any(s.key == "subtitles.entity.ender_eye.death" for s in subs)


def eye_track(world: "SimWorld", state: "EyeTrackState | dict[int, list[EyeSample]]", stamp: Stamp) -> EyeThrow | None:
    """The latest thrown eye as the player perceived it.

    Samples are added only while the eye is in view with line of sight. ``behaviour`` is
    derived from those samples (UNKNOWN until enough of them span enough time) and
    ``outcome`` is IN_FLIGHT only while the eye is seen, SHATTERED/DROPPED only when the
    player saw the end (a sighting within ``sim.eye.outcome_watch_ticks`` of it, then the
    dropped eye seen or not) or heard the shatter subtitle, and UNKNOWN otherwise."""
    if isinstance(state, dict):  # legacy callers passed the bare sample dict
        legacy = EyeTrackState()
        legacy.samples = state
        state = legacy
    if not world.eye_throws:
        return None
    rec = world.eye_throws[-1]
    end = rec.get("end_tick")
    cfg = world.rules.eye
    if end is not None and world.tick - end > int(cfg["outcome_memory_ticks"]):
        return None
    p = world.player
    tid = rec["throw_id"]
    eye = world.entities.get(rec["entity"])
    lst = state.samples.setdefault(tid, [])
    seen = state.sightings.setdefault(tid, [])
    visible_now = False
    can_see = p.alive and not _menu_paused(world)
    if can_see and isinstance(eye, EyeOfEnder) and not eye.removed and p.dim is eye.dim:
        cam = Camera(world)
        if _visible(world, cam, [eye.center()]):
            visible_now = True
            yo, po, _ = cam.offsets(*eye.center())
            pr = cam.project(*eye.center())
            lst.append(EyeSample(stamp=stamp, center_px=(round(pr[0], 2), round(pr[1], 2)) if pr else None, yaw_offset_deg=round(yo, 3), pitch_offset_deg=round(po, 3)))
            del lst[:-60]
            # elevation above the horizontal = -(own F3 pitch + offset below the crosshair)
            elev = -(cam.pitch + po)
            if not seen or seen[-1][0] != world.tick:
                seen.append((world.tick, elev))
                del seen[:-60]
    outcome = state.outcomes.get(tid)
    if outcome is None:
        if end is None:
            outcome = EyeOutcome.IN_FLIGHT if visible_now else EyeOutcome.UNKNOWN
        else:
            watched = bool(seen) and end - seen[-1][0] <= int(cfg["outcome_watch_ticks"])
            heard = rec.get("outcome") == "shattered" and _shatter_heard(world, end)
            if heard:
                outcome = EyeOutcome.SHATTERED
            elif watched and can_see:
                # the player was watching when it ended: a dropped eye lies there, visible
                drop_seen = False
                ep = rec.get("end_pos")
                if ep is not None:
                    cam = Camera(world)
                    for e in world.entities_near(p.dim, ep, 2.0):
                        if isinstance(e, ItemEntity) and not e.removed and e.stack.item == "minecraft:ender_eye" and _visible(world, cam, [e.center()]):
                            drop_seen = True
                            break
                outcome = EyeOutcome.DROPPED if drop_seen else (EyeOutcome.SHATTERED if rec.get("outcome") == "shattered" else EyeOutcome.UNKNOWN)
            else:
                outcome = EyeOutcome.UNKNOWN
            if outcome is not EyeOutcome.UNKNOWN:
                state.outcomes[tid] = outcome
    fx, fy, fz = rec["from"]
    return EyeThrow(throw_id=tid, thrown_from=Vec3(round(fx, 3), round(fy, 3), round(fz, 3)), samples=tuple(lst), behaviour=_eye_behaviour(world, rec, seen), outcome=outcome)


def death_info(world: "SimWorld") -> DeathInfo:
    p = world.player
    if p.alive:
        return DeathInfo(dead=False)
    d = p.death
    if d is None:
        return DeathInfo(dead=True)
    return DeathInfo(dead=True, message=GameText(text=_lang(world, d.key, ("Player",)), source=f"lang:{d.key}"), cause=d.cause)


# --- pie chart -----------------------------------------------------------------------------------------------------

_BE_WEIGHT = {"spawner": 6.0, "furnace": 2.0, "chest": 1.0, "bed": 0.5}
_BE_NAME = {"spawner": "mob_spawner", "furnace": "furnace", "chest": "chest", "bed": "bed"}


def pie_children(world: "SimWorld", path: tuple[str, ...]) -> list[tuple[str, float]]:
    p = world.player
    rd = world.client.render_distance * 16
    if path == ("root",):
        kids = [("tick", 72.0), ("gameRenderer", 20.0), ("unspecified", 5.0), ("sound", 3.0)]
    elif path == ("root", "tick"):
        kids = [("level", 85.0), ("unspecified", 10.0), ("connection", 5.0)]
    elif path == ("root", "tick", "level"):
        n = sum(1 for e in world.entities.values() if e.dim is p.dim and not e.removed and abs(e.x - p.x) <= rd and abs(e.z - p.z) <= rd)
        ent = min(80.0, 20.0 + n * 0.8)
        kids = [("entities", ent), ("chunkSource", (100 - ent) * 0.6), ("tickPending", (100 - ent) * 0.4)]
    elif path == ("root", "tick", "level", "entities"):
        counts = _be_counts(world)
        be = min(60.0, sum(_BE_WEIGHT.get(k, 1.0) * v for k, v in counts.items()) * 2.0)
        kids = [("regular", 100.0 - be), ("blockEntities", be)] if be > 0 else [("regular", 100.0)]
    elif path == ("root", "tick", "level", "entities", "blockEntities"):
        counts = _be_counts(world)
        tot = sum(_BE_WEIGHT.get(k, 1.0) * v for k, v in counts.items())
        kids = [(_BE_NAME.get(k, k), 100.0 * _BE_WEIGHT.get(k, 1.0) * v / tot) for k, v in counts.items() if v] if tot > 0 else []
    else:
        kids = []
    kids = [(n, round(v, 2)) for n, v in kids if v > 0]
    kids.sort(key=lambda t: (-t[1], t[0]))
    return kids


def _be_counts(world: "SimWorld") -> dict[str, int]:
    p = world.player
    st = world.store(p.dim)
    rd = world.client.render_distance * 16
    out: dict[str, int] = {}
    for be in st.block_entities.values():
        if abs(be.pos[0] - p.x) <= rd and abs(be.pos[2] - p.z) <= rd and st.has_chunk(be.pos[0] >> 4, be.pos[2] >> 4):
            out[be.kind] = out.get(be.kind, 0) + 1
    return out


def pie_chart(world: "SimWorld") -> PieChart | None:
    c = world.client
    if not c.pie or not world.player.alive or (world.paused and world.pause_variant == "esc_menu"):
        return None
    kids = pie_children(world, c.pie_path)
    total = 100.0
    entries = tuple(PieEntry(name=n, pct_of_parent=v, pct_of_total=round(v * total / 100.0, 2), index=i + 1) for i, (n, v) in enumerate(kids))
    return PieChart(path=c.pie_path, entries=entries)
