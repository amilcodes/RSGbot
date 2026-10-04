"""Teacher block and entity knowledge -> 2D ``DetectorLabel``s on recorded frames.

Projection uses the runtime's own camera model (``rsg.perception.detector.camera.CameraModel``:
vertical FOV, frame size, crosshair at the viewport centre) and the shared label schema
(``rsg.perception.detector.labels``), so training boxes and inference bearings agree by
construction.

Pipeline for one frame (:meth:`LabelProjector.project`):

1. Camera pose. The teacher's exact eye position when known (the practice mod's
   ``eye_pos``/camera ``pos``); otherwise the feet position plus the player eye height read
   through the shared ``rsg.perception.detector.entity_sizes.EntitySizeTable``
   (``entity.player.eye_height`` / ``entity.player.sneak_eye_height`` and their aliases).
   No literal eye height is used, and an unknown sneaking state is not guessed: without
   the facts the frame gets no labels.
2. Classes come from the ONE vocabulary of ``rsg.training.label_classes`` (the mod's
   ``label_classes.json``), so teacher-projected and practice-stream labels agree. Entities
   become boxes from the teacher AABB (or, without one, from the entity's width and height
   in the same size table). Blocks of labelled categories become unit cubes, merged into
   6-connected components per class (``merge_blocks``) and split so no merged box spans
   more than ``max_merge_extent`` blocks; obsidian counts only as part of a portal frame,
   by the mod's rule (:func:`obsidian_frame_cells`).
3. Occlusion. With a :class:`VoxelOcclusion` (the teacher's solid blocks), a box's visible
   fraction is the share of sample rays (centre plus shrunken corners) from the eye that
   reach it through air (Amanatides-Woo voxel traversal). Fully occluded boxes and boxes
   under ``min_visible_fraction`` are dropped; the fraction is stored on the label.
   Without occlusion data a box's visibility is UNKNOWN and, by default
   (``require_visibility``), it is dropped and the frame is marked not labelled, unless the
   state itself was line-of-sight checked (STATE_LOS provenance or an occlusion-checked
   :func:`los_filter`), in which case the label carries the ``los_checked`` tag.
4. Boxes are clipped to the viewport; tiny or distant ones are dropped.

:func:`los_filter` reuses the same geometry to restrict a full-state teacher to what the
player could see (in view and not fully occluded), the design's mitigation for
privileged-teacher distribution shift.

Known limits, stated in ``docs/modules/training.md``: view bobbing, sprint FOV changes and
hurt tilt are not modelled here (the practice mod's own label stream projects with the
rendered matrices and is preferred when available), and the voxel occlusion treats every
listed block as a full cube.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Callable, Iterable, Mapping

from pydantic import BaseModel, ConfigDict, Field

from rsg.core.knowledge import FactBase
from rsg.core.provenance import Provenance
from rsg.core.units import Vec3, floor_int
from rsg.perception.detector.camera import AABB, CameraModel
from rsg.perception.detector.class_map import validate_cls_name
from rsg.perception.detector.entity_sizes import EntitySizeTable
from rsg.perception.detector.labels import DetectorLabel, project_label

from .label_classes import OBSIDIAN_BLOCKS, PRACTICE_LABEL_CLASSES, block_category, detector_class, entity_category
from .teacher import TeacherBlock, TeacherEntity, TeacherState

Cell = tuple[int, int, int]

LOS_CHECKED_TAG = "los_checked"
"""Tag on a label of unknown visibility that comes from a line-of-sight-checked teacher state."""

DRAGON_PART_CATEGORIES: tuple[str, ...] = ("dragon_head", "dragon_part")
"""Mod categories a teacher state cannot reproduce (the dragon's part hitboxes)."""

TAG_ATTRS: frozenset[str] = frozenset({"baby", "charged", "angry", "caged", "perched", "admiring", "source"})
"""Boolean teacher attributes copied onto label ``tags`` when true."""


class LabelClassPolicy(BaseModel):
    """Which teacher entities and blocks become which detector classes.

    ``table`` is the mod's wire-class table (``rsg.training.label_classes``); a teacher
    entity or block is first given the mod's wire category and then mapped through it, so
    both label paths use one vocabulary. ``extra_block_classes`` (block id -> class) adds
    classes the mod does not label; it is empty by default because a class labelled by
    only one path is a false negative in the other path's frames.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    table: dict[str, str | None] = Field(default_factory=lambda: dict(PRACTICE_LABEL_CLASSES))
    extra_block_classes: dict[str, str] = Field(default_factory=dict)
    include_entities: frozenset[str] | None = None  # type ids to label; None = every entity type
    exclude_entities: frozenset[str] = frozenset({"minecraft:player"})  # the camera's own player
    label_items: bool = True  # item entities -> "item.<ns>.<item>"
    label_obsidian_frames: bool = True  # obsidian in portal frames -> the mod's obsidian_frame class

    def entity_cls(self, entity: TeacherEntity) -> str | None:
        t = entity.type_id
        if t in self.exclude_entities:
            return None
        if self.include_entities is not None and t not in self.include_entities:
            return None
        if t == "minecraft:item" and not self.label_items:
            return None
        return detector_class(entity_category(t, entity.attrs), attrs=entity.attrs, table=self.table)[0]

    def block_cls(self, block: TeacherBlock) -> str | None:
        """Class of a block on its own (obsidian needs its neighbours: see :meth:`classify_blocks`)."""
        extra = self.extra_block_classes.get(block.block_id)
        if extra is not None:
            return validate_cls_name(extra)
        cat = block_category(block.block_id)
        if cat is None:
            return None
        return detector_class(cat, block=block.block_id, attrs=block.attrs, table=self.table)[0]

    def classify_blocks(self, blocks: Iterable[TeacherBlock]) -> dict[str, list[TeacherBlock]]:
        """Blocks grouped by class, with obsidian labelled only where it forms a portal frame."""
        blks = list(blocks)
        out: dict[str, list[TeacherBlock]] = defaultdict(list)
        for b in blks:
            cls = self.block_cls(b)
            if cls is not None:
                out[cls].append(b)
        if self.label_obsidian_frames and _has_obsidian(blks):
            frame_cls = detector_class("obsidian_frame", table=self.table)[0]
            if frame_cls is not None:
                cells = obsidian_frame_cells(blks)
                out[frame_cls].extend(b for b in blks if b.pos in cells and b.block_id not in self.extra_block_classes)
        return dict(out)

    @property
    def labels_dragon_parts(self) -> bool:
        return any(self.table.get(c) is not None for c in DRAGON_PART_CATEGORIES)


def _has_obsidian(blocks: Iterable[TeacherBlock]) -> bool:
    return any(b.block_id in OBSIDIAN_BLOCKS for b in blocks)


def obsidian_frame_cells(blocks: Iterable[TeacherBlock]) -> frozenset[Cell]:
    """Obsidian cells that belong to a portal frame, by the mod's ``obsidian_frame`` rule.

    A cell counts when it is next to a nether portal block, or when its 6-connected
    obsidian group is one block thin along a horizontal axis, at least 3 tall and at least
    2 wide (lit, unlit, partial and ruined frames).
    """
    blks = list(blocks)
    obsidian = {b.pos for b in blks if b.block_id in OBSIDIAN_BLOCKS}
    portal = {b.pos for b in blks if b.block_id == "minecraft:nether_portal"}
    out: set[Cell] = set()
    for comp in merge_cells(obsidian, max_extent=1 << 30):
        xs = {c[0] for c in comp}
        ys = {c[1] for c in comp}
        zs = {c[2] for c in comp}
        height = max(ys) - min(ys) + 1
        thin_x, thin_z = len(xs) == 1, len(zs) == 1
        width = (max(zs) - min(zs) + 1) if thin_x else (max(xs) - min(xs) + 1) if thin_z else 0
        if (thin_x or thin_z) and height >= 3 and width >= 2:
            out.update(comp)
            continue
        for c in comp:
            if any((c[0] + dx, c[1] + dy, c[2] + dz) in portal for dx, dy, dz in _NEIGHBOURS):
                out.add(c)
    return frozenset(out)


_NEIGHBOURS: tuple[Cell, ...] = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))


class ProjectionSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    min_size_px: float = Field(default=2.0, ge=0.0)
    min_visible_fraction: float = Field(default=0.0, ge=0.0, le=1.0)  # fully occluded (0) is always dropped
    require_visibility: bool = True  # unknown visibility -> dropped (frame not labelled) unless LOS-checked
    max_distance: float | None = Field(default=None, gt=0.0)
    merge_blocks: bool = True
    max_merge_extent: int = Field(default=8, ge=1)  # blocks per axis in one merged box
    drop_truncated: bool = False


class ProjectedFrame(BaseModel):
    """The labels of one frame and whether they are complete ground truth for it."""

    model_config = ConfigDict(frozen=True)

    labels: tuple[DetectorLabel, ...]
    labelled: bool  # False: some object may be on screen without a label (do not use as a negative)
    reason: str | None = None  # why the frame is not labelled
    dropped: dict[str, int] = Field(default_factory=dict)


# --- occlusion ---------------------------------------------------------------------------------------------


class VoxelOcclusion:
    """Line-of-sight over a set of solid (opaque, full-cube) block cells."""

    def __init__(self, solid: Iterable[Cell]) -> None:
        self._solid: frozenset[Cell] = frozenset((int(x), int(y), int(z)) for x, y, z in solid)

    @classmethod
    def from_blocks(cls, blocks: Iterable[TeacherBlock], transparent: Iterable[str] = ()) -> "VoxelOcclusion":
        skip = set(transparent)
        return cls(b.pos for b in blocks if b.block_id not in skip)

    def __contains__(self, cell: Cell) -> bool:
        return cell in self._solid

    def __len__(self) -> int:
        return len(self._solid)

    def segment_blocked(self, a: Vec3, b: Vec3, ignore: frozenset[Cell] = frozenset()) -> bool:
        """True when a solid cell (other than ``ignore`` and the start cell) lies on segment a->b."""
        x, y, z = floor_int(a.x), floor_int(a.y), floor_int(a.z)
        start = (x, y, z)
        d = (b.x - a.x, b.y - a.y, b.z - a.z)
        steps: list[int] = []
        t_max: list[float] = []
        t_delta: list[float] = []
        for i, (p, di, c) in enumerate(zip((a.x, a.y, a.z), d, (x, y, z))):
            if di > 0:
                steps.append(1)
                t_max.append((c + 1 - p) / di)
                t_delta.append(1.0 / di)
            elif di < 0:
                steps.append(-1)
                t_max.append((p - c) / -di)
                t_delta.append(-1.0 / di)
            else:
                steps.append(0)
                t_max.append(math.inf)
                t_delta.append(math.inf)
        cell = [x, y, z]
        while True:
            here = (cell[0], cell[1], cell[2])
            if here != start and here in self._solid and here not in ignore:
                return True
            axis = min(range(3), key=lambda i: t_max[i])
            if t_max[axis] > 1.0:
                return False
            cell[axis] += steps[axis]
            t_max[axis] += t_delta[axis]

    def visible_fraction(self, eye: Vec3, box: AABB, ignore: frozenset[Cell] = frozenset(), shrink: float = 0.8) -> float:
        """Share of sample points (centre + 8 corners shrunk toward it) reachable from ``eye``."""
        c = box.center()
        pts = [c] + [Vec3(c.x + (p.x - c.x) * shrink, c.y + (p.y - c.y) * shrink, c.z + (p.z - c.z) * shrink) for p in box.corners()]
        clear = sum(0 if self.segment_blocked(eye, p, ignore) else 1 for p in pts)
        return clear / len(pts)


# --- block merging -----------------------------------------------------------------------------------------


def merge_cells(cells: Iterable[Cell], max_extent: int) -> list[list[Cell]]:
    """6-connected components of ``cells``, each split into tiles of at most ``max_extent`` per axis."""
    remaining = set(cells)
    groups: list[list[Cell]] = []
    while remaining:
        seed = min(remaining)
        stack = [seed]
        remaining.discard(seed)
        comp: list[Cell] = []
        while stack:
            cx, cy, cz = stack.pop()
            comp.append((cx, cy, cz))
            for dx, dy, dz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                n = (cx + dx, cy + dy, cz + dz)
                if n in remaining:
                    remaining.discard(n)
                    stack.append(n)
        x0 = min(p[0] for p in comp)
        y0 = min(p[1] for p in comp)
        z0 = min(p[2] for p in comp)
        tiles: dict[Cell, list[Cell]] = defaultdict(list)
        for p in comp:
            tiles[((p[0] - x0) // max_extent, (p[1] - y0) // max_extent, (p[2] - z0) // max_extent)].append(p)
        groups.extend(sorted(t) for _, t in sorted(tiles.items()))
    return groups


def cells_aabb(cells: Iterable[Cell]) -> AABB:
    cs = list(cells)
    return AABB(
        Vec3(min(c[0] for c in cs), min(c[1] for c in cs), min(c[2] for c in cs)),
        Vec3(max(c[0] for c in cs) + 1, max(c[1] for c in cs) + 1, max(c[2] for c in cs) + 1),
    )


# --- eye height ----------------------------------------------------------------------------------------------


def player_eye_height(facts: FactBase | None, sneaking: bool | None) -> float | None:
    """Camera height above the feet from facts (via ``EntitySizeTable``); None when unknown.

    ``sneaking=True`` uses only the sneaking eye height (never the standing value);
    ``sneaking=False`` the standing one; ``sneaking=None`` is not guessed and gives None.
    """
    if facts is None or sneaking is None:
        return None
    sizes = EntitySizeTable(facts)
    return sizes.sneak_eye_height() if sneaking else sizes.standing_eye_height()


# --- the projector -------------------------------------------------------------------------------------------


class LabelProjector:
    """Projects one :class:`TeacherState` into ``DetectorLabel``s for one recorded frame."""

    def __init__(
        self,
        camera: CameraModel,
        *,
        policy: LabelClassPolicy | None = None,
        settings: ProjectionSettings | None = None,
        facts: FactBase | None = None,
    ) -> None:
        self.camera = camera
        self.policy = policy or LabelClassPolicy()
        self.settings = settings or ProjectionSettings()
        self.facts = facts
        self.sizes = EntitySizeTable(facts) if facts is not None else None

    def eye_position(self, state: TeacherState) -> Vec3 | None:
        """Exact camera position if the teacher has it, else feet + eye-height fact, else None."""
        eye = state.eye_vec()
        if eye is not None:
            return eye
        feet = state.feet_vec()
        if feet is None:
            return None
        h = player_eye_height(self.facts, state.sneaking)
        return None if h is None else Vec3(feet.x, feet.y + h, feet.z)

    def entity_box(self, entity: TeacherEntity) -> AABB | None:
        bounds = entity.box_bounds()
        if bounds is not None:
            return AABB(*bounds)
        feet = entity.feet()
        if feet is None:
            return None
        if self.sizes is None:
            return None
        w, h = self.sizes.width(entity.name), self.sizes.height(entity.name)
        if w is None or h is None:
            return None
        return AABB.entity(feet, w, h)

    def _keep(self, label: DetectorLabel | None, los_checked: bool, dropped: dict[str, int]) -> DetectorLabel | None:
        if label is None:
            return None
        s = self.settings
        if s.max_distance is not None and label.distance is not None and label.distance > s.max_distance:
            _bump(dropped, "too_far")
            return None
        if label.visible_fraction is None:
            if s.require_visibility and not los_checked:
                _bump(dropped, "visibility_unknown")
                return None
            if los_checked:
                label = label.model_copy(update={"tags": tuple(sorted({*label.tags, LOS_CHECKED_TAG}))})
        elif label.visible_fraction <= 0.0 or label.visible_fraction < s.min_visible_fraction:
            _bump(dropped, "occluded")
            return None
        if s.drop_truncated and label.truncated:
            _bump(dropped, "truncated")
            return None
        return label

    def project(
        self,
        state: TeacherState,
        *,
        frame_id: int,
        occlusion: VoxelOcclusion | None = None,
        camera: CameraModel | None = None,
    ) -> list[DetectorLabel]:
        """All kept labels for one frame, nearest first. Empty when the pose is unknown.

        Use :meth:`project_frame` when the result is stored as detector ground truth: it
        also says whether the frame's labels are complete.
        """
        return list(self.project_frame(state, frame_id=frame_id, occlusion=occlusion, camera=camera).labels)

    def project_frame(
        self,
        state: TeacherState,
        *,
        frame_id: int,
        occlusion: VoxelOcclusion | None = None,
        camera: CameraModel | None = None,
    ) -> ProjectedFrame:
        """Labels for one frame plus whether they are complete ground truth.

        ``camera`` overrides the projector's camera for this frame (a frame recorded at a
        different FOV, e.g. the FOV-30 eye-alignment view). The frame is NOT labelled when
        the pose is unknown, when some box was dropped for unknown visibility, or when an
        ender dragon is present and the class table labels its part hitboxes (a teacher
        state has no part boxes).
        """
        cam = camera or self.camera
        eye = self.eye_position(state)
        facing = state.facing_obj()
        if eye is None or facing is None:
            return ProjectedFrame(labels=(), labelled=False, reason="pose_unknown")
        los_checked = state.provenance is Provenance.STATE_LOS or state.los_filtered
        dropped: dict[str, int] = {}
        out: list[DetectorLabel] = []
        reason: str | None = None
        for ent in state.entities:
            if ent.type_id == "minecraft:ender_dragon" and self.policy.labels_dragon_parts:
                reason = "dragon_parts_unknown"
            cls = self.policy.entity_cls(ent)
            box = self.entity_box(ent) if cls is not None else None
            if cls is None:
                continue
            if box is None:
                _bump(dropped, "size_unknown")
                reason = reason or "size_unknown"
                continue
            vis = occlusion.visible_fraction(eye, box) if occlusion is not None else None
            lab = project_label(
                cam, eye, facing, box,
                frame_id=frame_id, cls=cls, provenance=state.provenance, min_size_px=self.settings.min_size_px,
                visible_fraction=vis, entity_ref=ent.ref, tags=_tags(ent.attrs),
            )
            kept = self._keep(lab, los_checked, dropped)
            if kept is not None:
                out.append(kept)
        for cls, blks in sorted(self.policy.classify_blocks(state.blocks).items()):
            index = {b.pos: b for b in blks}
            groups = merge_cells(index, self.settings.max_merge_extent) if self.settings.merge_blocks else [[p] for p in sorted(index)]
            for cells in groups:
                box = cells_aabb(cells)
                vis = None
                if occlusion is not None:
                    vis = _group_visibility(occlusion, eye, cells)
                attrs: dict[str, object] = {}
                for c in cells:
                    attrs.update(index[c].attrs)
                lab = project_label(
                    cam, eye, facing, box,
                    frame_id=frame_id, cls=cls, provenance=state.provenance, min_size_px=self.settings.min_size_px,
                    visible_fraction=vis, entity_ref=None, tags=_tags(attrs),
                )
                kept = self._keep(lab, los_checked, dropped)
                if kept is not None:
                    out.append(kept)
        out.sort(key=lambda lb: (lb.distance if lb.distance is not None else math.inf, lb.cls))
        if reason is None and dropped.get("visibility_unknown"):
            reason = "visibility_unknown"
        return ProjectedFrame(labels=tuple(out), labelled=reason is None, reason=reason, dropped=dropped)


def _bump(d: dict[str, int], k: str) -> None:
    d[k] = d.get(k, 0) + 1


def _group_visibility(occ: VoxelOcclusion, eye: Vec3, cells: list[Cell]) -> float:
    """Visible fraction of a merged block group: mean over member blocks (each ignores itself)."""
    if len(cells) == 1:
        c = cells[0]
        return occ.visible_fraction(eye, AABB(Vec3(*c), Vec3(c[0] + 1, c[1] + 1, c[2] + 1)), ignore=frozenset(cells))
    group = frozenset(cells)
    clear = 0
    for c in cells:
        centre = Vec3(c[0] + 0.5, c[1] + 0.5, c[2] + 0.5)
        if not occ.segment_blocked(eye, centre, ignore=group):
            clear += 1
    return clear / len(cells)


def _tags(attrs: Mapping[str, object]) -> tuple[str, ...]:
    return tuple(sorted(k for k, v in attrs.items() if k in TAG_ATTRS and v is True))


def los_filter(
    state: TeacherState,
    camera: CameraModel,
    *,
    eye: Vec3 | None = None,
    occlusion: VoxelOcclusion | None = None,
    max_distance: float | None = None,
    min_visible_fraction: float = 1e-9,
    projector: LabelProjector | None = None,
) -> TeacherState:
    """Restrict a teacher state to what the player could see this frame.

    An entity (or block) survives when its box projects into the viewport, is within
    ``max_distance`` (render or entity distance), and (with ``occlusion``) at least
    ``min_visible_fraction`` of its sample rays are clear. The provenance is unchanged (a
    filtered PRIVILEGED state is still privileged data, just narrower).

    ``los_filtered`` is set True ONLY when ``occlusion`` was used (or when no pose is
    known and everything was removed): frustum culling alone keeps entities behind walls,
    so it is never reported as a line-of-sight restriction.
    """
    proj = projector or LabelProjector(camera)
    eye = eye or proj.eye_position(state)
    facing = state.facing_obj()
    if eye is None or facing is None:
        return state.model_copy(update={"entities": (), "blocks": (), "los_filtered": True})
    kept_e: list[TeacherEntity] = []
    for ent in state.entities:
        box = proj.entity_box(ent)
        if box is None:
            continue
        if max_distance is not None and eye.distance(box.center()) > max_distance:
            continue
        if camera.project_aabb(eye, facing, box) is None:
            continue
        if occlusion is not None and occlusion.visible_fraction(eye, box) < min_visible_fraction:
            continue
        kept_e.append(ent)
    kept_b: list[TeacherBlock] = []
    for blk in state.blocks:
        box = AABB(Vec3(*blk.pos), Vec3(blk.pos[0] + 1, blk.pos[1] + 1, blk.pos[2] + 1))
        if max_distance is not None and eye.distance(box.center()) > max_distance:
            continue
        if camera.project_aabb(eye, facing, box) is None:
            continue
        if occlusion is not None and _group_visibility(occlusion, eye, [blk.pos]) < min_visible_fraction:
            continue
        kept_b.append(blk)
    return state.model_copy(update={"entities": tuple(kept_e), "blocks": tuple(kept_b), "los_filtered": occlusion is not None})


OcclusionProvider = Callable[[TeacherState], "VoxelOcclusion | None"]


class LosFilter:
    """A verified line-of-sight filter for a full-state teacher (what DAgger accepts).

    ``occlusion`` is a fixed :class:`VoxelOcclusion` or a callable building one per state
    (for example from a full block dump). Without one, the state's own ``blocks`` are used
    as the solid set only when ``blocks_are_solids`` is True (a teacher that lists every
    solid block near the player). When no occlusion is available the returned state has
    ``los_filtered=False`` and callers must treat the teacher as abstaining.
    """

    def __init__(
        self,
        camera: CameraModel,
        *,
        occlusion: VoxelOcclusion | OcclusionProvider | None = None,
        blocks_are_solids: bool = False,
        transparent: Iterable[str] = (),
        max_distance: float | None = None,
        min_visible_fraction: float = 1e-9,
        projector: LabelProjector | None = None,
    ) -> None:
        self.camera = camera
        self._occlusion = occlusion
        self.blocks_are_solids = blocks_are_solids
        self.transparent = frozenset(transparent)
        self.max_distance = max_distance
        self.min_visible_fraction = min_visible_fraction
        self.projector = projector

    def occlusion_for(self, state: TeacherState) -> VoxelOcclusion | None:
        if isinstance(self._occlusion, VoxelOcclusion):
            return self._occlusion
        if self._occlusion is not None:
            return self._occlusion(state)
        if self.blocks_are_solids and state.blocks:
            return VoxelOcclusion.from_blocks(state.blocks, self.transparent)
        return None

    def __call__(self, state: TeacherState) -> TeacherState:
        occ = self.occlusion_for(state)
        if occ is None:
            return state.model_copy(update={"los_filtered": False})
        return los_filter(
            state, self.camera, occlusion=occ, max_distance=self.max_distance,
            min_visible_fraction=self.min_visible_fraction, projector=self.projector,
        )
