"""Offline 1.16.1 Nether complex starts from a world seed: which region holds a fortress or a bastion, and where it starts.

For choosing test worlds only (the agent never sees this). Java 1.16.1: fortresses and bastions share one placement
(spacing 27 chunks, separation 4, salt 30084232, uniform); in each region the start chunk's carver seed decides
fortress (nextInt(5) < 2) or bastion (>= 2). Bastions also need a non-basalt-delta biome there, which this does not
check, so a "bastion" here may be absent; fortresses have no biome check.

    python scripts/nether_structures.py <seed> [--radius 2]            # starts within N regions of the origin
    python scripts/nether_structures.py --screen 2000 --near 160      # random seeds whose nearest fortress start is
                                                                      # within --near blocks of the Nether origin
"""

from __future__ import annotations

import argparse
import math
import random

MASK = (1 << 48) - 1
SPACING, SEPARATION, SALT = 27, 4, 30084232


def _s64(v: int) -> int:
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= 1 << 63 else v


class JavaRandom:
    def __init__(self, seed: int) -> None:
        self.set_seed(seed)

    def set_seed(self, seed: int) -> None:
        self.seed = (seed ^ 0x5DEECE66D) & MASK

    def next(self, bits: int) -> int:
        self.seed = (self.seed * 0x5DEECE66D + 0xB) & MASK
        r = self.seed >> (48 - bits)
        return r - (1 << bits) if r >= 1 << (bits - 1) else r

    def next_int(self, bound: int) -> int:
        if bound & -bound == bound:
            return (bound * (self.next(31) & 0x7FFFFFFF)) >> 31
        while True:
            bits = self.next(31) & 0x7FFFFFFF
            val = bits % bound
            if bits - val + (bound - 1) < (1 << 31):
                return val

    def next_long(self) -> int:
        return _s64((self.next(32) << 32) + self.next(32))


def region_start(seed: int, rx: int, rz: int) -> tuple[int, int]:
    r = JavaRandom(_s64(rx * 341873128712 + rz * 132897987541 + seed + SALT))
    return rx * SPACING + r.next_int(SPACING - SEPARATION), rz * SPACING + r.next_int(SPACING - SEPARATION)


def is_fortress(seed: int, cx: int, cz: int) -> bool:
    r = JavaRandom(seed)
    a, b = r.next_long(), r.next_long()
    r.set_seed(_s64((cx * a) ^ (cz * b) ^ seed))
    return r.next_int(5) < 2


def starts(seed: int, radius: int = 2) -> list[tuple[str, int, int, float]]:
    out = []
    for rx in range(-radius, radius + 1):
        for rz in range(-radius, radius + 1):
            cx, cz = region_start(seed, rx, rz)
            x, z = cx * 16, cz * 16
            out.append(("fortress" if is_fortress(seed, cx, cz) else "bastion?", x, z, math.hypot(x, z)))
    return sorted(out, key=lambda t: t[3])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("seed", nargs="?", type=int)
    ap.add_argument("--radius", type=int, default=2)
    ap.add_argument("--screen", type=int, default=0)
    ap.add_argument("--near", type=float, default=160.0)
    ap.add_argument("--far", type=float, default=60.0, help="nearest fortress at least this far (not on the doorstep)")
    a = ap.parse_args()
    if a.seed is not None:
        for kind, x, z, d in starts(a.seed, a.radius):
            print(f"{kind:9s} start chunk {x // 16},{z // 16}  pos {x},{z}  {d:.0f} blocks from the Nether origin")
        return 0
    rng = random.SystemRandom()
    for _ in range(a.screen):
        s = rng.randrange(-(2**63), 2**63)
        f = [t for t in starts(s, 1) if t[0] == "fortress"]
        if f and a.far <= f[0][3] <= a.near:
            print(s, f"nearest fortress start {f[0][1]},{f[0][2]} at {f[0][3]:.0f} blocks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
