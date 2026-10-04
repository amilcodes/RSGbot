"""Deterministic randomness for the simulator.

Everything random in SimWorld derives from one integer seed through order-independent
hashing, so the world a skill sees does not depend on the order in which chunks were
generated or on how many random draws an unrelated subsystem made:

* :func:`mix` / :func:`hash_ints` - splitmix64 over a tuple of integers (and strings via
  a stable byte hash; Python's salted ``hash()`` is never used).
* :class:`SimRng` - named, independent ``random.Random`` streams (``"barter"``,
  ``"mobs"``, ``"dragon"`` ...) plus keyed one-off generators (``rng.keyed("chunk", 3, -2)``).
* :func:`value_noise_2d` - vectorised smooth value noise for terrain (numpy).
"""

import hashlib
import random
from typing import Iterable

import numpy as np

__all__ = ["MASK64", "SimRng", "hash_ints", "mix", "stable_int", "value_noise_2d", "fbm_2d", "unit_from_hash"]

MASK64 = (1 << 64) - 1


def mix(z: int) -> int:
    """splitmix64 finaliser: a bijective 64-bit mixer."""
    z = (z + 0x9E3779B97F4A7C15) & MASK64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK64
    return z ^ (z >> 31)


def stable_int(value: int | str | bytes) -> int:
    """A process-independent 64-bit integer for ints, strings or bytes."""
    if isinstance(value, int):
        return value & MASK64
    data = value.encode() if isinstance(value, str) else value
    return int.from_bytes(hashlib.blake2b(data, digest_size=8).digest(), "big")


def hash_ints(*parts: int | str) -> int:
    """Order-sensitive 64-bit hash of a tuple of ints/strings."""
    h = 0x84222325CBF29CE4
    for p in parts:
        h = mix(h ^ stable_int(p))
    return h


def unit_from_hash(h: int) -> float:
    """Map a 64-bit hash to [0, 1)."""
    return (h >> 11) * (1.0 / (1 << 53))


class SimRng:
    """Named, independent random streams derived from one seed."""

    def __init__(self, seed: int) -> None:
        self.seed = int(seed)
        self._streams: dict[str, random.Random] = {}

    def stream(self, name: str) -> random.Random:
        """A persistent stream; successive calls return the same generator."""
        r = self._streams.get(name)
        if r is None:
            r = random.Random(hash_ints(self.seed, "stream", name))
            self._streams[name] = r
        return r

    def keyed(self, *key: int | str) -> random.Random:
        """A fresh generator for a fixed key (e.g. one chunk or one structure)."""
        return random.Random(hash_ints(self.seed, "keyed", *key))

    def unit(self, *key: int | str) -> float:
        """A single uniform [0, 1) draw for a fixed key (no generator state)."""
        return unit_from_hash(hash_ints(self.seed, "unit", *key))

    def state_digest(self) -> str:
        """Digest of every stream's state (determinism tests)."""
        h = hashlib.sha256()
        for name in sorted(self._streams):
            h.update(name.encode())
            h.update(repr(self._streams[name].getstate()).encode())
        return h.hexdigest()


# --- value noise -----------------------------------------------------------------------------------------------------


def _lattice(seed: int, ix: np.ndarray, iz: np.ndarray) -> np.ndarray:
    """Per-lattice-point pseudo-random values in [0, 1) (vectorised splitmix over uint64)."""
    with np.errstate(over="ignore"):
        z = (ix.astype(np.uint64) * np.uint64(0x9E3779B97F4A7C15)) ^ (iz.astype(np.uint64) * np.uint64(0xC2B2AE3D27D4EB4F))
        z = z ^ np.uint64(seed & MASK64)
        z = z + np.uint64(0x9E3779B97F4A7C15)
        z = (z ^ (z >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
        z = (z ^ (z >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
        z = z ^ (z >> np.uint64(31))
    return (z >> np.uint64(11)).astype(np.float64) * (1.0 / (1 << 53))


def value_noise_2d(seed: int, xs: np.ndarray, zs: np.ndarray, scale: float) -> np.ndarray:
    """Smooth value noise in [0, 1) sampled at world coordinates ``xs, zs`` (same shape)."""
    fx = xs / scale
    fz = zs / scale
    x0 = np.floor(fx).astype(np.int64)
    z0 = np.floor(fz).astype(np.int64)
    tx = fx - x0
    tz = fz - z0
    sx = tx * tx * (3.0 - 2.0 * tx)
    sz = tz * tz * (3.0 - 2.0 * tz)
    v00 = _lattice(seed, x0, z0)
    v10 = _lattice(seed, x0 + 1, z0)
    v01 = _lattice(seed, x0, z0 + 1)
    v11 = _lattice(seed, x0 + 1, z0 + 1)
    a = v00 + (v10 - v00) * sx
    b = v01 + (v11 - v01) * sx
    return a + (b - a) * sz


def fbm_2d(seed: int, xs: np.ndarray, zs: np.ndarray, scales: Iterable[float], weights: Iterable[float]) -> np.ndarray:
    """Weighted sum of value-noise octaves, normalised to [0, 1)."""
    total = np.zeros(np.broadcast(xs, zs).shape, dtype=np.float64)
    wsum = 0.0
    for i, (s, w) in enumerate(zip(scales, weights)):
        total += w * value_noise_2d(hash_ints(seed, "octave", i), xs, zs, s)
        wsum += w
    return total / wsum if wsum else total
