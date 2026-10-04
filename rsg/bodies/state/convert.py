"""Wire snapshot -> core ``CHANNEL_PAYLOAD`` types, at the precision a player could read.

This is the StateBody boundary: Mineflayer radians become F3 degrees here
(``facing_from_mineflayer``) and nowhere else. Every converter reproduces what the vanilla 1.16.1
client would show the same player, and leaves ``None`` whatever a pixel reader could not observe:

* F3: XYZ printed as ``%.3f / %.5f / %.3f`` and facing as ``%.1f`` (half-up), Block = floor(XYZ),
  the 1.16.1 Chunk line (in-chunk x y z, chunk x y z), ``E: a/b``; server-only fields stay None.
* HUD: hearts are half-heart sprites (health rounded up to whole HP), air as bubbles, saturation is
  never displayed (None), effect timers and amplifiers only while the inventory screen shows them.
* Detections: only line-of-sight entities, projected through the client's camera model.
* Hazards: clustered visible lava / fire / magma / water surfaces, visible drops deeper than the
  first damaging fall (from the fall-damage fact, read conservatively), void rays.
* Eye tracking: the throw position and aligned facing at F3 precision (what a reader triangulates
  from), never Mineflayer's exact values.
"""

import ast
import math
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Iterable

from rsg.core.items import SlotReading
from rsg.core.knowledge import FactBase
from rsg.core.observation import (
    BossBar,
    ChatKind,
    ChatLine,
    DeathCause,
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
    ScreenState,
    ScreenType,
)
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Facing, Vec3, cardinal_from_yaw, facing_from_mineflayer, yaw_to
from rsg.core.version import TICKS_PER_SECOND

from .constants import StateBodyTuning, fact_num
from .cursor import GuiGeometry
from .projection import CameraModel, angular_offsets, box_corners, project, project_box
from .protocol import WireBlock, WireEntity, WireSlot, WireSnapshot

# --- numbers and units ---------------------------------------------------------------------------


def half_up(value: float, places: int) -> float:
    """Round like Java's ``String.format("%.Nf")`` (HALF_UP on the decimal expansion)."""
    q = Decimal(1).scaleb(-places)
    return float(Decimal(repr(value)).quantize(q, rounding=ROUND_HALF_UP))


def player_facing(snap: WireSnapshot) -> Facing:
    assert snap.player is not None
    return facing_from_mineflayer(snap.player.yaw, snap.player.pitch)


def player_eye(snap: WireSnapshot) -> Vec3:
    assert snap.player is not None
    x, y, z = snap.player.pos
    return Vec3(x, y + snap.player.eye_height, z)


def camera_of(snap: WireSnapshot) -> CameraModel:
    return CameraModel(snap.camera.fov_deg, snap.camera.width, snap.camera.height)


def slot_reading(slot: WireSlot | None) -> SlotReading:
    """A slot the state body can see: a stack, or definitely empty (never UNKNOWN)."""
    if slot is None:
        return SlotReading.empty()
    return SlotReading.of(slot.item, slot.count, variant=slot.variant)


def _dimension(raw: str | None) -> Dimension | None:
    if raw is None:
        return None
    try:
        return Dimension(raw)
    except ValueError:
        return None


# --- F3 --------------------------------------------------------------------------------------------


def to_f3(snap: WireSnapshot) -> F3Readout | None:
    """F3 readout, or None when the overlay is closed or the player has not spawned."""
    if snap.player is None or snap.f3 is None or not snap.f3.open:
        return None
    f3 = snap.f3
    x, y, z = snap.player.pos
    raw = facing_from_mineflayer(snap.player.yaw, snap.player.pitch)
    block = BlockPos(math.floor(x), math.floor(y), math.floor(z))
    return F3Readout(
        xyz=Vec3(half_up(x, 3), half_up(y, 5), half_up(z, 3)),
        block=block,
        chunk_relative=(block.x & 15, block.y & 15, block.z & 15),
        chunk=(block.x >> 4, block.y >> 4, block.z >> 4),
        facing=Facing(half_up(raw.yaw, 1), half_up(raw.pitch, 1)),
        facing_cardinal=cardinal_from_yaw(raw.yaw),
        dimension=_dimension(snap.dimension),
        entities_rendered=f3.entities_rendered,
        entities_loaded=f3.entities_loaded,
        mob_counts=dict(f3.mob_counts) if f3.mob_counts is not None else None,
        spawn_chunks=f3.spawn_chunks,
        render_distance=f3.render_distance,
        light_client=f3.light_client,
        light_sky=f3.light_sky,
        light_block=f3.light_block,
        biome=f3.biome,
        local_difficulty=f3.local_difficulty,
        day=f3.day if f3.local_difficulty is not None else None,  # one overlay line: both or neither
        targeted_block=BlockPos(*f3.targeted_block.pos) if f3.targeted_block else None,
        targeted_block_id=f3.targeted_block.name if f3.targeted_block else None,
        targeted_fluid=BlockPos(*f3.targeted_fluid.pos) if f3.targeted_fluid else None,
        targeted_fluid_id=f3.targeted_fluid.name if f3.targeted_fluid else None,
        fps=None,  # a protocol client renders no frames
    )


# --- HUD -------------------------------------------------------------------------------------------


def air_bubbles(air_ticks: int | None, facts: FactBase | None) -> int | None:
    """Bubbles the air bar shows (full bar when hidden at full air), as InGameHud computes them."""
    if air_ticks is None:
        return None
    max_air = fact_num(facts, "player.max_air_ticks")
    bubbles = int(fact_num(facts, "hud.air_bubbles"))
    if air_ticks >= max_air:
        return bubbles
    full = math.ceil((air_ticks - 2) * bubbles / max_air)
    return max(0, min(bubbles, full))


def attack_cooldown(ticks_since: int | None, attack_speed: float | None) -> float | None:
    """Crosshair attack indicator progress (0..1); 1.0 when no swing was seen since the bridge started."""
    if attack_speed is None or attack_speed <= 0:
        return None
    if ticks_since is None:
        return 1.0
    per_tick = 1.0 / attack_speed * TICKS_PER_SECOND
    return max(0.0, min(1.0, ticks_since / per_tick))


def to_hud(snap: WireSnapshot, facts: FactBase | None) -> HudState | None:
    p = snap.player
    if p is None:
        return None
    inventory_screen = snap.screen is not None and snap.screen.type == "inventory"
    effects: tuple[EffectReading, ...] | None = None
    if p.effects is not None:
        effects = tuple(
            EffectReading(
                effect=e.id,
                remaining_s=(e.duration_ticks / TICKS_PER_SECOND) if (inventory_screen and e.duration_ticks is not None) else None,
                amplifier=e.amplifier if inventory_screen else None,
            )
            for e in p.effects
        )
    hotbar = tuple(slot_reading(s) for s in snap.hotbar) if snap.hotbar is not None and len(snap.hotbar) == 9 else ()
    return HudState(
        health=float(math.ceil(p.health)) if p.health is not None else None,
        absorption=float(math.ceil(p.absorption)) if p.absorption is not None else None,
        hunger=p.food,
        saturation_estimate=None,  # never displayed by the game
        air=air_bubbles(p.air_ticks, facts),
        armor=p.armor,
        xp_level=p.xp_level,
        selected_slot=p.selected_slot,
        hotbar=hotbar,
        offhand=slot_reading(snap.offhand) if snap.hotbar is not None else None,
        effects=effects,
        on_fire=p.on_fire,
        in_lava_overlay=p.eye_in_lava,
        underwater=p.eye_in_water,
        attack_cooldown=attack_cooldown(p.attack_ticks_since, p.attack_speed),
        mounted=p.vehicle is not None,
    )


# --- screens ---------------------------------------------------------------------------------------

_SCREEN_TYPES: dict[str, ScreenType] = {
    "in_game": ScreenType.IN_GAME,
    "inventory": ScreenType.INVENTORY,
    "crafting_table": ScreenType.CRAFTING_TABLE,
    "furnace": ScreenType.FURNACE,
    "chest_small": ScreenType.CHEST_SMALL,
    "chest_large": ScreenType.CHEST_LARGE,
    "death": ScreenType.DEATH,
    "pause_menu": ScreenType.PAUSE_MENU,
    "pause_f3esc": ScreenType.PAUSE_F3ESC,
    "unknown": ScreenType.UNKNOWN,
}


def screen_type(snap: WireSnapshot) -> ScreenType | None:
    return None if snap.screen is None else _SCREEN_TYPES[snap.screen.type]


def to_screen(snap: WireSnapshot, geometry: GuiGeometry | None) -> ScreenState | None:
    s = snap.screen
    if s is None:
        return None
    st = _SCREEN_TYPES[s.type]
    slots = {int(k): slot_reading(v) for k, v in (s.slots or {}).items()}
    widgets = geometry.widgets(st, bool(s.recipe_book_open)) if geometry is not None else {}
    return ScreenState(
        screen=st,
        slots=slots,
        cursor=slot_reading(s.cursor) if s.slots is not None else None,
        recipe_book_open=s.recipe_book_open,
        widgets=widgets,
        title=GameText(text=s.title, source="screen_title") if s.title else None,
    )


# --- detections ------------------------------------------------------------------------------------


def detection_class(e: WireEntity) -> str:
    if e.name == "item" and e.item is not None:
        bare = e.item.item.split(":", 1)[-1]
        return f"item.minecraft.{bare}"
    if e.name == "eye_of_ender":
        return "eye_of_ender"
    return f"entity.minecraft.{e.name}"


@dataclass
class TrackIds:
    """Track ids that survive only short visibility gaps (as an IoU tracker would)."""

    gap_ticks: int
    _last: dict[int, tuple[int, int]] = field(default_factory=dict)
    _next: int = 1

    def assign(self, entity_id: int, tick: int) -> int:
        prev = self._last.get(entity_id)
        if prev is not None and tick - prev[1] <= self.gap_ticks + 1:
            track = prev[0]
        else:
            track = self._next
            self._next += 1
        self._last[entity_id] = (track, tick)
        return track


def _entity_center(e: WireEntity) -> Vec3:
    return Vec3(e.pos[0], e.pos[1] + e.height / 2.0, e.pos[2])


def to_detections(snap: WireSnapshot, tracks: TrackIds | None = None) -> tuple[Detection, ...]:
    if snap.player is None:
        return ()
    cam = camera_of(snap)
    eye = player_eye(snap)
    facing = player_facing(snap)
    tick = snap.tick if snap.tick is not None else snap.seq
    out: list[Detection] = []
    for e in sorted(snap.entities, key=lambda ent: ent.id):
        w = e.width / 2.0
        corners = box_corners(e.pos[0] - w, e.pos[1], e.pos[2] - w, e.pos[0] + w, e.pos[1] + e.height, e.pos[2] + w)
        center = _entity_center(e)
        cpx = project(cam, eye, facing, center)
        yaw_off, pitch_off = angular_offsets(eye, facing, center)
        try:
            world_yaw: float | None = yaw_to(eye, center)
        except ValueError:
            world_yaw = None
        tags = list(e.tags)
        if snap.hitboxes:
            tags.append("hitbox_visible")
        out.append(
            Detection(
                cls=detection_class(e),
                bbox_px=project_box(cam, eye, facing, corners),
                center_px=cpx,
                yaw_offset_deg=yaw_off,
                pitch_offset_deg=pitch_off,
                world_yaw=world_yaw,
                distance_est=eye.distance(center),
                confidence=1.0,
                track_id=tracks.assign(e.id, tick) if tracks is not None else None,
                tags=tuple(tags),
            )
        )
    return tuple(out)


# --- hazards ---------------------------------------------------------------------------------------

_HAZARD_BLOCKS: dict[str, HazardKind] = {
    "lava": HazardKind.LAVA,
    "fire": HazardKind.FIRE,
    "soul_fire": HazardKind.FIRE,
    "magma_block": HazardKind.MAGMA,
    "water": HazardKind.WATER,
}

_FORMULA_FUNCS = {"floor": math.floor, "ceil": math.ceil}


def eval_fall_formula(formula: str, d: float) -> float:
    """Evaluate a fact formula such as ``floor(d - 3)`` (names: d, floor, ceil; + - * /)."""
    tree = ast.parse(formula, mode="eval")

    def ev(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return float(node.value)
        if isinstance(node, ast.Name) and node.id == "d":
            return d
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            a, b = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Add):
                return a + b
            if isinstance(node.op, ast.Sub):
                return a - b
            if isinstance(node.op, ast.Mult):
                return a * b
            return a / b
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
            return -ev(node.operand)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FORMULA_FUNCS and len(node.args) == 1:
            return float(_FORMULA_FUNCS[node.func.id](ev(node.args[0])))
        raise ValueError(f"unsupported expression in fall formula {formula!r}")

    return ev(tree)


def conservative_fall_damage(formula: str, d: float) -> float:
    """Fall damage for planning and hazard reporting: never below the cited formula.

    The fact's note says to budget with ``ceil(d - 3)`` (the vanilla client-side reading of
    ``fallDistance - 3``); the larger of the cited formula and that reading is used, so a hazard
    detector errs towards reporting a drop.
    """
    cited = eval_fall_formula(formula, d)
    budget = eval_fall_formula(formula.replace("floor(", "ceil("), d) if "floor(" in formula else cited
    return max(cited, budget)


def first_damaging_fall(facts: FactBase) -> float:
    """Smallest fall (half-block steps) that may deal damage, read conservatively (see above)."""
    formula = str(facts.value("fall.damage_formula").value)
    lethal = facts.num("fall.lethal_distance")
    d = 0.0
    while d <= lethal:
        if conservative_fall_damage(formula, d) >= 1:
            return d
        d += 0.5
    return lethal


def _clusters(blocks: list[WireBlock]) -> list[list[WireBlock]]:
    """26-connected clusters of block positions (deterministic order)."""
    index = {b.pos: b for b in blocks}
    seen: set[tuple[int, int, int]] = set()
    out: list[list[WireBlock]] = []
    for b in blocks:
        if b.pos in seen:
            continue
        stack = [b.pos]
        seen.add(b.pos)
        group: list[WireBlock] = []
        while stack:
            p = stack.pop()
            group.append(index[p])
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        q = (p[0] + dx, p[1] + dy, p[2] + dz)
                        if q in index and q not in seen:
                            seen.add(q)
                            stack.append(q)
        out.append(sorted(group, key=lambda g: (g.distance, g.pos)))
    return out


def to_hazards(snap: WireSnapshot, facts: FactBase, tuning: StateBodyTuning) -> tuple[HazardObservation, ...]:
    if snap.player is None:
        return ()
    eye = player_eye(snap)
    facing = player_facing(snap)
    feet = Vec3(*snap.player.pos)
    out: list[HazardObservation] = []
    by_kind: dict[HazardKind, list[WireBlock]] = {}
    for b in snap.blocks:
        kind = _HAZARD_BLOCKS.get(b.name)
        if kind is not None:
            by_kind.setdefault(kind, []).append(b)
    for kind in sorted(by_kind, key=lambda k: k.value):
        for group in _clusters(by_kind[kind]):
            near = group[0]
            centre = BlockPos(*near.pos).center()
            out.append(
                HazardObservation(
                    kind=kind,
                    yaw_offset_deg=angular_offsets(eye, facing, centre)[0],
                    distance_est=near.distance,
                    position=centre,
                    confidence=1.0,
                )
            )
    threshold = first_damaging_fall(facts)
    drops = [
        b
        for b in snap.blocks
        if b.face == "up"
        and feet.y - (b.pos[1] + 1) >= threshold
        and math.hypot(b.pos[0] + 0.5 - feet.x, b.pos[2] + 0.5 - feet.z) <= tuning.drop_scan_radius + 0.5
    ]
    for group in _clusters(drops):
        near = min(group, key=lambda g: (math.hypot(g.pos[0] + 0.5 - feet.x, g.pos[2] + 0.5 - feet.z), g.pos))
        top = Vec3(near.pos[0] + 0.5, near.pos[1] + 1.0, near.pos[2] + 0.5)
        out.append(
            HazardObservation(
                kind=HazardKind.DROP,
                yaw_offset_deg=angular_offsets(eye, facing, top)[0],
                distance_est=math.hypot(top.x - feet.x, top.z - feet.z),
                position=top,
                depth_blocks=max(feet.y - (g.pos[1] + 1) for g in group),
                confidence=1.0,
            )
        )
    if snap.void_rays:
        nearest = min(snap.void_rays, key=lambda r: r.distance)
        d = nearest.dir
        point = Vec3(eye.x + d[0] * nearest.distance, eye.y + d[1] * nearest.distance, eye.z + d[2] * nearest.distance)
        out.append(
            HazardObservation(
                kind=HazardKind.VOID,
                yaw_offset_deg=angular_offsets(eye, facing, point)[0],
                distance_est=math.hypot(point.x - feet.x, point.z - feet.z),
                position=None,
                depth_blocks=None,
                confidence=1.0,
            )
        )
    return tuple(out)


# --- chat, boss bar, death, pie ---------------------------------------------------------------------

_CHAT_KINDS = {"chat": ChatKind.CHAT, "system": ChatKind.SYSTEM, "actionbar": ChatKind.ACTIONBAR, "title": ChatKind.TITLE}


def to_chat(snap: WireSnapshot, facts: FactBase | None) -> tuple[ChatLine, ...]:
    windows = {
        "chat": fact_num(facts, "hud.chat_display_s"),
        "system": fact_num(facts, "hud.chat_display_s"),
        "actionbar": fact_num(facts, "hud.actionbar_display_s"),
        "title": fact_num(facts, "hud.title_display_s"),
    }
    lines: list[ChatLine] = []
    for c in sorted(snap.chat, key=lambda line: line.age_ticks):
        age = c.age_ticks / TICKS_PER_SECOND
        if age > windows[c.kind]:
            continue
        lines.append(ChatLine(text=GameText(text=c.text, source=c.kind), kind=_CHAT_KINDS[c.kind], age_s=age))
    return tuple(lines)


_BOSSBAR_COLORS = ("pink", "blue", "red", "green", "yellow", "purple", "white")


def to_bossbar(snap: WireSnapshot) -> BossBar | None:
    if not snap.bossbars:
        return None
    bar = snap.bossbars[0]
    color = bar.color
    if isinstance(color, int):
        color = _BOSSBAR_COLORS[color] if 0 <= color < len(_BOSSBAR_COLORS) else None
    return BossBar(name=bar.name, fraction=bar.fraction, color=color)


_DEATH_PREFIXES: tuple[tuple[str, DeathCause], ...] = (
    ("death.attack.lava", DeathCause.LAVA),
    ("death.attack.outOfWorld", DeathCause.VOID),
    ("death.fell", DeathCause.FALL),
    ("death.attack.fall", DeathCause.FALL),
    ("death.attack.inFire", DeathCause.FIRE),
    ("death.attack.onFire", DeathCause.FIRE),
    ("death.attack.hotFloor", DeathCause.FIRE),
    ("death.attack.explosion", DeathCause.EXPLOSION),
    ("death.attack.fireworks", DeathCause.EXPLOSION),
    ("death.attack.badRespawnPoint", DeathCause.EXPLOSION),
    ("death.attack.drown", DeathCause.DROWNING),
    ("death.attack.starve", DeathCause.STARVATION),
    ("death.attack.inWall", DeathCause.SUFFOCATION),
    ("death.attack.cramming", DeathCause.SUFFOCATION),
    ("death.attack.dragonBreath", DeathCause.DRAGON),
    ("death.attack.indirectMagic", DeathCause.MAGIC),
    ("death.attack.magic", DeathCause.MAGIC),
    ("death.attack.wither", DeathCause.MAGIC),
    ("death.attack.mob", DeathCause.MOB),
    ("death.attack.player", DeathCause.MOB),
    ("death.attack.arrow", DeathCause.MOB),
    ("death.attack.fireball", DeathCause.MOB),
    ("death.attack.thrown", DeathCause.MOB),
    ("death.attack.trident", DeathCause.MOB),
    ("death.attack.sting", DeathCause.MOB),
    ("death.attack.thorns", DeathCause.MOB),
)


def death_cause(translate: str | None, args: Iterable[str] = ()) -> DeathCause:
    """Cause of death from the death message's translation key (and the killer's key)."""
    if not translate:
        return DeathCause.UNKNOWN
    for prefix, cause in _DEATH_PREFIXES:
        if translate == prefix or translate.startswith(prefix + "."):
            if cause is DeathCause.MOB and any("ender_dragon" in a or a == "Ender Dragon" for a in args):
                return DeathCause.DRAGON
            return cause
    return DeathCause.UNKNOWN


def to_death(snap: WireSnapshot) -> DeathInfo | None:
    if snap.death is None:
        return None
    d = snap.death
    if not d.dead and not (snap.player is not None and snap.player.dead):
        return DeathInfo(dead=False)
    return DeathInfo(
        dead=True,
        message=GameText(text=d.message, source="death") if d.message else None,
        cause=death_cause(d.translate, d.args),
    )


def to_pie(snap: WireSnapshot) -> PieChart | None:
    if snap.pie is None or not snap.pie.open:
        return None
    return PieChart(path=tuple(snap.pie.path), entries=tuple(PieEntry(name=e.name, index=e.index) for e in snap.pie.entries))


# --- eye-of-ender tracking ----------------------------------------------------------------------------


@dataclass
class _Throw:
    throw_id: int
    entity_id: int
    thrown_from: Vec3 | None
    samples: list[EyeSample]
    heights: list[float]
    last_pos: Vec3
    last_seen_tick: int
    aligned: tuple[Facing, float] | None = None
    outcome: EyeOutcome = EyeOutcome.IN_FLIGHT


@dataclass
class EyeTracker:
    """Builds ``EyeThrow`` tracks from visible eye-of-ender entities, as the pixel tracker would.

    Behaviour comes from the eye's height trend; the outcome from what is visible when it vanishes
    (a dropped ``ender_eye`` item nearby, or the shatter sound nearby); otherwise UNKNOWN.
    """

    tuning: StateBodyTuning
    current: _Throw | None = None
    next_id: int = 1

    def update(self, snap: WireSnapshot, stamp: Stamp) -> EyeThrow | None:
        if snap.player is None:
            return self._emit()
        tick = snap.tick if snap.tick is not None else snap.seq
        eyes = [e for e in snap.entities if e.name == "eye_of_ender"]
        if self.current is not None and self.current.outcome is EyeOutcome.IN_FLIGHT:
            mine = [e for e in eyes if e.id == self.current.entity_id]
            if mine:
                self._sample(snap, stamp, mine[0], tick)
            elif tick - self.current.last_seen_tick >= 1:
                self._maybe_finish(snap, tick)
        finished = self.current is None or self.current.outcome is not EyeOutcome.IN_FLIGHT
        new = [e for e in eyes if finished or e.id != self.current.entity_id]  # type: ignore[union-attr]
        if new and finished:
            e = new[0]
            px, py, pz = snap.player.pos
            self.current = _Throw(
                throw_id=self.next_id,
                entity_id=e.id,
                # what the F3 XYZ line shows, not Mineflayer's full-precision position
                thrown_from=Vec3(half_up(px, 3), half_up(py, 5), half_up(pz, 3)),
                samples=[],
                heights=[],
                last_pos=Vec3(*e.pos),
                last_seen_tick=tick,
            )
            self.next_id += 1
            self._sample(snap, stamp, e, tick)
        return self._emit()

    def _sample(self, snap: WireSnapshot, stamp: Stamp, e: WireEntity, tick: int) -> None:
        assert self.current is not None
        cam, eye, facing = camera_of(snap), player_eye(snap), player_facing(snap)
        center = _entity_center(e)
        yaw_off, pitch_off = angular_offsets(eye, facing, center)
        self.current.samples.append(
            EyeSample(stamp=stamp, center_px=project(cam, eye, facing, center), yaw_offset_deg=yaw_off, pitch_offset_deg=pitch_off)
        )
        self.current.heights.append(e.pos[1])
        self.current.last_pos = Vec3(*e.pos)
        self.current.last_seen_tick = tick
        err = math.hypot(yaw_off, pitch_off)
        if abs(yaw_off) <= self.tuning.eye_align_tolerance_deg and (self.current.aligned is None or err < self.current.aligned[1]):
            # the facing a player reads off F3 (0.1 degree, half-up), not the exact Mineflayer angle
            self.current.aligned = (Facing(half_up(facing.yaw, 1), half_up(facing.pitch, 1)), err)

    def _maybe_finish(self, snap: WireSnapshot, tick: int) -> None:
        assert self.current is not None
        last = self.current.last_pos
        for e in snap.entities:
            if e.name == "item" and e.item is not None and e.item.item == "minecraft:ender_eye" and Vec3(*e.pos).distance(last) <= self.tuning.eye_near_blocks:
                self.current.outcome = EyeOutcome.DROPPED
                return
        for s in snap.sounds:
            if s.name and s.name.endswith("entity.ender_eye.death") and Vec3(*s.pos).distance(last) <= self.tuning.eye_near_blocks:
                self.current.outcome = EyeOutcome.SHATTERED
                return
        if tick - self.current.last_seen_tick > self.tuning.eye_vanish_ticks:
            self.current.outcome = EyeOutcome.UNKNOWN

    def _behaviour(self) -> EyeBehaviour:
        assert self.current is not None
        h = self.current.heights
        if len(h) < 2:
            return EyeBehaviour.UNKNOWN
        window = h[-self.tuning.eye_trend_samples :]
        dy = window[-1] - window[0]
        if dy > 1e-3:
            return EyeBehaviour.RISING
        if dy < -1e-3:
            return EyeBehaviour.SINKING
        return EyeBehaviour.UNKNOWN

    def _emit(self) -> EyeThrow | None:
        c = self.current
        if c is None:
            return None
        return EyeThrow(
            throw_id=c.throw_id,
            thrown_from=c.thrown_from,
            aligned_facing=c.aligned[0] if c.aligned else None,
            alignment_error_deg=c.aligned[1] if c.aligned else None,
            samples=tuple(c.samples),
            behaviour=self._behaviour(),
            outcome=c.outcome,
        )
