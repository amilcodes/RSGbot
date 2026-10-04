"""Coordinates, angles, dimensions and time units. ONE convention for the whole project.

Coordinates
    ``Vec3``      block-space floats; for the player it is the FEET position exactly as
                  the F3 ``XYZ:`` line prints it. Axes: +X east, +Y up, +Z south.
    ``BlockPos``  integer block coordinates (``floor`` of a Vec3), as the F3 ``Block:`` line.
    ``ChunkPos``  chunk x/z (``floor(x) >> 4``); chunk-relative offsets are ``floor(x) & 15``.

Angles (the F3 / "Notchian" convention, used everywhere above the body boundary)
    yaw   degrees, normalised to (-180, 180]; 0 = facing +Z (south), 90 = facing -X (west),
          180 = facing -Z (north), -90 = facing +X (east). Increases clockwise seen from above.
    pitch degrees in [-90, 90]; positive = looking DOWN, -90 = straight up.
    Direction vector: dx = -sin(yaw)cos(pitch), dy = -sin(pitch), dz = cos(yaw)cos(pitch).

    The two-ray triangulation formula of the safe-completion report uses exactly this
    convention: a throw at (x, z) with yaw t points along (-sin t, cos t).

Mineflayer (StateBody boundary only; mineflayer lib/conversions.js)
    yaw_mf   = (pi - radians(yaw_f3)) mod 2*pi      -> 0 = north (-Z), pi/2 = west, counter-clockwise
    pitch_mf = -radians(pitch_f3)                   -> positive = looking UP
    Positions are the same world coordinates (feet). StateBody converts at its boundary
    with :func:`facing_from_mineflayer` / :func:`facing_to_mineflayer`; nothing above the
    body ever sees radians or the Mineflayer zero.

Time
    Game ticks (20 per second). Every observation carries both the agent's IGT tick
    estimate and a monotonic wall clock (see rsg.core.clock.Stamp).
"""

import math
from dataclasses import dataclass
from enum import StrEnum

from .version import TICKS_PER_SECOND


class Dimension(StrEnum):
    OVERWORLD = "minecraft:overworld"
    NETHER = "minecraft:the_nether"
    END = "minecraft:the_end"


class Cardinal(StrEnum):
    SOUTH = "south"
    WEST = "west"
    NORTH = "north"
    EAST = "east"


def wrap_degrees(angle: float) -> float:
    """Wrap an angle in degrees to (-180, 180]."""
    a = math.fmod(angle, 360.0)
    if a <= -180.0:
        a += 360.0
    elif a > 180.0:
        a -= 360.0
    return a + 0.0  # normalise -0.0


def yaw_delta(from_yaw: float, to_yaw: float) -> float:
    """Signed shortest rotation (degrees) taking ``from_yaw`` to ``to_yaw``; positive = clockwise."""
    return wrap_degrees(to_yaw - from_yaw)


def floor_int(v: float) -> int:
    return int(math.floor(v))


def chunk_coord(v: float) -> int:
    """Chunk index of a block-space coordinate (``floor(v) >> 4``)."""
    return floor_int(v) >> 4


def chunk_offset(v: float) -> int:
    """In-chunk offset 0..15 of a block-space coordinate (``floor(v) & 15``)."""
    return floor_int(v) & 15


@dataclass(frozen=True, slots=True)
class Vec3:
    x: float
    y: float
    z: float

    def __post_init__(self) -> None:
        for name in ("x", "y", "z"):
            v = float(getattr(self, name))
            if not math.isfinite(v):
                raise ValueError("Vec3 components must be finite")
            object.__setattr__(self, name, v)

    def __add__(self, o: "Vec3") -> "Vec3":
        return Vec3(self.x + o.x, self.y + o.y, self.z + o.z)

    def __sub__(self, o: "Vec3") -> "Vec3":
        return Vec3(self.x - o.x, self.y - o.y, self.z - o.z)

    def scale(self, k: float) -> "Vec3":
        return Vec3(self.x * k, self.y * k, self.z * k)

    def length(self) -> float:
        return math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)

    def distance(self, o: "Vec3") -> float:
        return (self - o).length()

    def horizontal_distance(self, o: "Vec3") -> float:
        return math.hypot(self.x - o.x, self.z - o.z)

    def block(self) -> "BlockPos":
        return BlockPos(floor_int(self.x), floor_int(self.y), floor_int(self.z))

    def chunk(self) -> "ChunkPos":
        return ChunkPos(chunk_coord(self.x), chunk_coord(self.z))

    def chunk_relative(self) -> tuple[int, int]:
        """In-chunk (x, z) offsets, as shown on the 1.16.1 F3 ``Chunk:`` line."""
        return chunk_offset(self.x), chunk_offset(self.z)


@dataclass(frozen=True, slots=True)
class BlockPos:
    x: int
    y: int
    z: int

    def __post_init__(self) -> None:
        for name in ("x", "y", "z"):
            v = getattr(self, name)
            if isinstance(v, float):
                if not v.is_integer():
                    raise ValueError("BlockPos components must be integers (use Vec3.block())")
                object.__setattr__(self, name, int(v))
            elif not isinstance(v, int):
                raise TypeError("BlockPos components must be integers")

    def center(self) -> Vec3:
        return Vec3(self.x + 0.5, self.y + 0.5, self.z + 0.5)

    def feet_center(self) -> Vec3:
        """Where a player standing on top of this block would have its feet."""
        return Vec3(self.x + 0.5, self.y + 1.0, self.z + 0.5)

    def offset(self, dx: int = 0, dy: int = 0, dz: int = 0) -> "BlockPos":
        return BlockPos(self.x + dx, self.y + dy, self.z + dz)

    def chunk(self) -> "ChunkPos":
        return ChunkPos(self.x >> 4, self.z >> 4)

    def chunk_relative(self) -> tuple[int, int]:
        return self.x & 15, self.z & 15


@dataclass(frozen=True, slots=True)
class ChunkPos:
    x: int
    z: int

    def origin_block(self) -> tuple[int, int]:
        """Block x/z of the chunk's north-west corner (chunk-relative 0, 0)."""
        return self.x * 16, self.z * 16

    def relative_block(self, rx: int, rz: int) -> tuple[int, int]:
        """Block x/z at chunk-relative (rx, rz), e.g. (8, 8) eye target in 1.16.1, (3, 3) dig spot."""
        if not (0 <= rx <= 15 and 0 <= rz <= 15):
            raise ValueError("chunk-relative offsets are 0..15")
        return self.x * 16 + rx, self.z * 16 + rz

    def eye_target(self) -> Vec3:
        """1.16.1 eye-of-ender target: the chunk centre (8, 8) (moved to the corner in 1.19)."""
        return Vec3(self.x * 16 + 8.0, 0.0, self.z * 16 + 8.0)


def cardinal_from_yaw(yaw_deg: float) -> Cardinal:
    """Cardinal direction as the F3 ``Facing:`` line names it (floor(yaw*4/360 + 0.5) & 3)."""
    idx = math.floor(wrap_degrees(yaw_deg) * 4.0 / 360.0 + 0.5) & 3
    return (Cardinal.SOUTH, Cardinal.WEST, Cardinal.NORTH, Cardinal.EAST)[idx]


@dataclass(frozen=True, slots=True)
class Facing:
    """Player view direction in the F3 convention. Normalised on construction."""

    yaw: float
    pitch: float

    def __post_init__(self) -> None:
        if not (math.isfinite(self.yaw) and math.isfinite(self.pitch)):
            raise ValueError("facing angles must be finite")
        object.__setattr__(self, "yaw", wrap_degrees(self.yaw))
        object.__setattr__(self, "pitch", max(-90.0, min(90.0, self.pitch + 0.0)))

    def direction(self) -> Vec3:
        y, p = math.radians(self.yaw), math.radians(self.pitch)
        return Vec3(-math.sin(y) * math.cos(p), -math.sin(p), math.cos(y) * math.cos(p))

    def horizontal_direction(self) -> tuple[float, float]:
        y = math.radians(self.yaw)
        return -math.sin(y), math.cos(y)

    def cardinal(self) -> Cardinal:
        return cardinal_from_yaw(self.yaw)

    def rotated(self, d_yaw: float = 0.0, d_pitch: float = 0.0) -> "Facing":
        return Facing(self.yaw + d_yaw, self.pitch + d_pitch)


def yaw_to(origin: Vec3, target: Vec3) -> float:
    """F3 yaw that points from ``origin`` toward ``target`` (horizontal)."""
    dx, dz = target.x - origin.x, target.z - origin.z
    if dx == 0 and dz == 0:
        raise ValueError("yaw undefined for coincident points")
    return wrap_degrees(math.degrees(math.atan2(-dx, dz)))


def pitch_to(origin: Vec3, target: Vec3) -> float:
    """F3 pitch (positive = down) that points from ``origin`` toward ``target``."""
    dy = target.y - origin.y
    h = math.hypot(target.x - origin.x, target.z - origin.z)
    if h == 0 and dy == 0:
        raise ValueError("pitch undefined for coincident points")
    return -math.degrees(math.atan2(dy, h))


def facing_to(origin: Vec3, target: Vec3) -> Facing:
    return Facing(yaw_to(origin, target), pitch_to(origin, target))


# --- Mineflayer boundary ---------------------------------------------------------------------------

_TWO_PI = 2.0 * math.pi


def facing_from_mineflayer(yaw_rad: float, pitch_rad: float) -> Facing:
    """Convert Mineflayer ``entity.yaw/pitch`` (radians, 0 = north, CCW, pitch up-positive)."""
    return Facing(math.degrees(math.pi - yaw_rad), -math.degrees(pitch_rad))


def facing_to_mineflayer(facing: Facing) -> tuple[float, float]:
    """Convert to Mineflayer ``bot.look(yaw, pitch)`` radians."""
    yaw = (math.pi - math.radians(facing.yaw)) % _TWO_PI
    pitch = -math.radians(facing.pitch)
    return yaw, pitch


# --- dimension scaling -----------------------------------------------------------------------------

NETHER_SCALE = 8.0


def overworld_to_nether(v: Vec3) -> Vec3:
    return Vec3(v.x / NETHER_SCALE, v.y, v.z / NETHER_SCALE)


def nether_to_overworld(v: Vec3) -> Vec3:
    return Vec3(v.x * NETHER_SCALE, v.y, v.z * NETHER_SCALE)


def convert_position(v: Vec3, src: Dimension, dst: Dimension) -> Vec3:
    if src is dst:
        return v
    if src is Dimension.OVERWORLD and dst is Dimension.NETHER:
        return overworld_to_nether(v)
    if src is Dimension.NETHER and dst is Dimension.OVERWORLD:
        return nether_to_overworld(v)
    raise ValueError(f"no coordinate mapping between {src.value} and {dst.value}")


# --- time --------------------------------------------------------------------------------------------


def ticks_to_seconds(ticks: float) -> float:
    return ticks / TICKS_PER_SECOND


def seconds_to_ticks(seconds: float) -> int:
    return int(round(seconds * TICKS_PER_SECOND))


def minutes_to_ticks(minutes: float) -> int:
    return seconds_to_ticks(minutes * 60.0)


DAY_LENGTH_TICKS = 24_000
"""Length of a Minecraft day; day time = ticks since the last sunrise reset, mod 24000."""
