"""Voxel storage: lazily generated chunk columns per dimension.

Each chunk is a ``bytearray`` of block ids plus a parallel ``bytearray`` of metadata
(fluid level, bed part and facing, frame eye bit ...), indexed ``(y * 16 + lz) * 16 + lx``.
Scalar access stays in pure Python (fast); numpy views (``chunk.np_blocks``, shape
``(height, 16, 16)`` = ``[y, z, x]``) serve vectorised generation and scans.

A chunk is generated the first time any block in it is read or written, by the
dimension's terrain generator followed by every structure piece that intersects it.
Generation is a pure function of (seed, dimension, cx, cz), so exploration order never
changes the world.

Metadata conventions (``meta`` byte):

* fluids: ``0`` = source; ``1..7`` = flowing level (distance from a source); ``8 | lvl`` =
  falling column.
* bed: bits 0-1 facing (0 south, 1 west, 2 north, 3 east), bit 2 = head part.
* end_portal_frame: bit 2 = eye inserted, bits 0-1 facing.
* nether_portal: bit 0 = axis (0 = x-aligned, 1 = z-aligned).
"""

from dataclasses import dataclass, field
from typing import Any, Callable, Iterator, Protocol

import numpy as np

from rsg.core.units import Dimension

from .registry import BlockRegistry

__all__ = ["BlockEntity", "Chunk", "ChunkGenerator", "DimStore", "META_EYE", "META_HEAD", "FALLING"]

FALLING = 8
META_HEAD = 4
META_EYE = 4


class ChunkGenerator(Protocol):
    """Terrain generator for one dimension."""

    height: int

    def generate(self, blocks: np.ndarray, meta: np.ndarray, cx: int, cz: int) -> None:
        """Fill ``blocks`` / ``meta`` (shape ``(height, 16, 16)``, ``[y, z, x]``) for chunk (cx, cz)."""
        ...


@dataclass
class BlockEntity:
    """Data attached to one block: chest/furnace inventories, spawner state, bed colour."""

    kind: str
    pos: tuple[int, int, int]
    data: dict[str, Any] = field(default_factory=dict)


class Chunk:
    __slots__ = ("cx", "cz", "height", "blocks", "meta", "np_blocks", "np_meta", "version", "heightmap")

    def __init__(self, cx: int, cz: int, height: int) -> None:
        self.cx = cx
        self.cz = cz
        self.height = height
        self.blocks = bytearray(height * 256)
        self.meta = bytearray(height * 256)
        self.np_blocks = np.frombuffer(self.blocks, dtype=np.uint8).reshape(height, 16, 16)
        self.np_meta = np.frombuffer(self.meta, dtype=np.uint8).reshape(height, 16, 16)
        self.version = 0
        self.heightmap: list[int] = [-1] * 256  # top opaque block y per column (z * 16 + x)


ChunkHook = Callable[["DimStore", Chunk], None]


class DimStore:
    """All chunks and block entities of one dimension."""

    def __init__(self, dim: Dimension, generator: ChunkGenerator, blocks: BlockRegistry) -> None:
        self.dim = dim
        self.gen = generator
        self.height = int(generator.height)
        self.reg = blocks
        self.chunks: dict[tuple[int, int], Chunk] = {}
        self.block_entities: dict[tuple[int, int, int], BlockEntity] = {}
        self.post_generate: list[ChunkHook] = []
        self._last_key: tuple[int, int] | None = None
        self._last: Chunk | None = None
        self.change_listeners: list[Callable[[int, int, int, int, int], None]] = []
        self._opaque = blocks.OPAQUE

    # -- chunks ---------------------------------------------------------------------------------------------------
    def chunk(self, cx: int, cz: int) -> Chunk:
        key = (cx, cz)
        if key == self._last_key and self._last is not None:
            return self._last
        c = self.chunks.get(key)
        if c is None:
            c = self._generate(cx, cz)
        self._last_key, self._last = key, c
        return c

    def has_chunk(self, cx: int, cz: int) -> bool:
        return (cx, cz) in self.chunks

    def _generate(self, cx: int, cz: int) -> Chunk:
        c = Chunk(cx, cz, self.height)
        self.chunks[(cx, cz)] = c  # register first: hooks may read neighbouring blocks of this chunk
        self.gen.generate(c.np_blocks, c.np_meta, cx, cz)
        for hook in self.post_generate:
            hook(self, c)
        self._recompute_heightmap(c)
        return c

    def _recompute_heightmap(self, c: Chunk) -> None:
        opaque = self.reg.opaque_np[c.np_blocks]  # (h, 16, 16)
        any_op = opaque.any(axis=0)
        top = c.height - 1 - np.argmax(opaque[::-1], axis=0)
        hm = np.where(any_op, top, -1)
        c.heightmap = [int(v) for v in hm.reshape(-1)]

    # -- scalar access ------------------------------------------------------------------------------------------
    def get(self, x: int, y: int, z: int) -> int:
        if y < 0 or y >= self.height:
            return 0  # air (registry id 0 is minecraft:air)
        c = self.chunk(x >> 4, z >> 4)
        return c.blocks[(y * 16 + (z & 15)) * 16 + (x & 15)]

    def get_meta(self, x: int, y: int, z: int) -> int:
        if y < 0 or y >= self.height:
            return 0
        c = self.chunk(x >> 4, z >> 4)
        return c.meta[(y * 16 + (z & 15)) * 16 + (x & 15)]

    def get_full(self, x: int, y: int, z: int) -> tuple[int, int]:
        if y < 0 or y >= self.height:
            return 0, 0
        c = self.chunk(x >> 4, z >> 4)
        i = (y * 16 + (z & 15)) * 16 + (x & 15)
        return c.blocks[i], c.meta[i]

    def set(self, x: int, y: int, z: int, block: int, meta: int = 0) -> int:
        """Set a block; returns the previous id. Out-of-range heights are ignored."""
        if y < 0 or y >= self.height:
            return 0
        c = self.chunk(x >> 4, z >> 4)
        lx, lz = x & 15, z & 15
        i = (y * 16 + lz) * 16 + lx
        old = c.blocks[i]
        c.blocks[i] = block
        c.meta[i] = meta
        c.version += 1
        col = lz * 16 + lx
        if self._opaque[block]:
            if y > c.heightmap[col]:
                c.heightmap[col] = y
        elif c.heightmap[col] == y:
            yy = y - 1
            while yy >= 0 and not self._opaque[c.blocks[(yy * 16 + lz) * 16 + lx]]:
                yy -= 1
            c.heightmap[col] = yy
        if old != block:
            for fn in self.change_listeners:
                fn(x, y, z, old, block)
        return old

    def set_meta(self, x: int, y: int, z: int, meta: int) -> None:
        if 0 <= y < self.height:
            c = self.chunk(x >> 4, z >> 4)
            c.meta[(y * 16 + (z & 15)) * 16 + (x & 15)] = meta
            c.version += 1

    def top_opaque(self, x: int, z: int) -> int:
        c = self.chunk(x >> 4, z >> 4)
        return c.heightmap[(z & 15) * 16 + (x & 15)]

    def sky_exposed(self, x: int, y: int, z: int) -> bool:
        """No opaque block above (x, y, z)."""
        return self.top_opaque(x, z) < y

    def surface_y(self, x: int, z: int) -> int:
        """Y of the first non-solid cell above the highest solid block (feet height), >= 0."""
        c = self.chunk(x >> 4, z >> 4)
        lx, lz = x & 15, z & 15
        solid = self.reg.SOLID
        for y in range(self.height - 1, -1, -1):
            if solid[c.blocks[(y * 16 + lz) * 16 + lx]]:
                return y + 1
        return 0

    # -- block entities --------------------------------------------------------------------------------------------
    def entity_at(self, x: int, y: int, z: int) -> BlockEntity | None:
        self.chunk(x >> 4, z >> 4)
        return self.block_entities.get((x, y, z))

    def put_entity(self, be: BlockEntity) -> None:
        self.block_entities[be.pos] = be

    def remove_entity(self, x: int, y: int, z: int) -> BlockEntity | None:
        return self.block_entities.pop((x, y, z), None)

    def entities_of(self, kind: str) -> Iterator[BlockEntity]:
        for be in list(self.block_entities.values()):
            if be.kind == kind:
                yield be

    # -- vectorised helpers -----------------------------------------------------------------------------------------
    def find_blocks(
        self, ids: frozenset[int] | set[int], cx_range: range, cz_range: range, y_lo: int, y_hi: int, *, generate: bool = True
    ) -> np.ndarray:
        """World coordinates (N, 3) of blocks with an id in ``ids`` in the chunk window and y range."""
        if not ids:
            return np.zeros((0, 3), dtype=np.int64)
        lo = max(0, y_lo)
        hi = min(self.height, y_hi + 1)
        if lo >= hi:
            return np.zeros((0, 3), dtype=np.int64)
        idarr = np.fromiter(ids, dtype=np.uint8)
        out: list[np.ndarray] = []
        for cx in cx_range:
            for cz in cz_range:
                if not generate and (cx, cz) not in self.chunks:
                    continue
                c = self.chunk(cx, cz)
                sub = c.np_blocks[lo:hi]
                mask = np.isin(sub, idarr)
                if not mask.any():
                    continue
                ys, zs, xs = np.nonzero(mask)
                out.append(np.stack([xs + cx * 16, ys + lo, zs + cz * 16], axis=1))
        if not out:
            return np.zeros((0, 3), dtype=np.int64)
        return np.concatenate(out).astype(np.int64)
