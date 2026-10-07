"""Asset and game-data sources. Mojang assets are NEVER vendored in this repository.

* :class:`JarAssetSource` reads, at run time, from the user's own Minecraft 1.16.1
  client jar (``paths.client_jar_path``): the bitmap font page
  ``assets/minecraft/textures/font/ascii.png``, item/block textures, the English
  language file ``assets/minecraft/lang/en_us.json`` (subtitle and message strings, so
  perception never relies on recalled text), and the bundled 1.16.1 data pack
  (``data/minecraft/loot_tables``, ``data/minecraft/recipes``). Unset path ->
  ``NotConfigured``; a jar that is not 1.16.1 -> ``AssetVersionMismatch``.
* :class:`SyntheticAssetSource` procedurally generates a font page, glyph widths, item
  icons and a tiny language table from a seed, for tests. It contains no Mojang data.

tests/core/test_config_assets.py fails if any PNG under an ``assets/minecraft`` path,
any ``ascii.png`` or any ``en_us.json`` is committed to the repository.
"""

import hashlib
import json
import zipfile
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import cv2
import numpy as np

from .errors import AssetVersionMismatch, NotConfigured
from .version import GAME_VERSION

FONT_PAGE_PATH = "assets/minecraft/textures/font/ascii.png"
LANG_PATH = "assets/minecraft/lang/en_us.json"
ITEM_TEXTURE_DIR = "assets/minecraft/textures/item"
BLOCK_TEXTURE_DIR = "assets/minecraft/textures/block"
GUI_TEXTURE_DIR = "assets/minecraft/textures/gui"
LOOT_TABLE_DIR = "data/minecraft/loot_tables"
RECIPE_DIR = "data/minecraft/recipes"

GLYPH_GRID = 16  # the font page is a 16 x 16 grid of cells
SPACE_ADVANCE = 4


@runtime_checkable
class AssetSource(Protocol):
    def font_page(self) -> np.ndarray:
        """RGBA uint8 array (H, W, 4) of the 16x16-cell bitmap font page."""
        ...

    def glyph_advances(self) -> list[int]:
        """256 horizontal advances in font pixels (glyph width + 1 spacing; space = 4)."""
        ...

    def item_texture(self, item_id: str) -> np.ndarray | None: ...

    def gui_texture(self, name: str) -> np.ndarray | None: ...

    def lang(self) -> dict[str, str]: ...

    def describe(self) -> str: ...


@runtime_checkable
class GameDataSource(Protocol):
    def loot_table(self, path: str) -> dict[str, Any]:
        """e.g. 'gameplay/piglin_bartering', 'chests/buried_treasure'."""
        ...

    def recipe(self, name: str) -> dict[str, Any]: ...


def glyph_advances_from_page(page: np.ndarray) -> list[int]:
    """Advance per code point from a font page, computed the way bitmap fonts are measured:
    rightmost column with any non-transparent pixel, +1 for the glyph, +1 spacing."""
    h, w = page.shape[:2]
    cw, ch = w // GLYPH_GRID, h // GLYPH_GRID
    alpha = page[..., 3]
    out = []
    for code in range(GLYPH_GRID * GLYPH_GRID):
        cx, cy = (code % GLYPH_GRID) * cw, (code // GLYPH_GRID) * ch
        cell = alpha[cy : cy + ch, cx : cx + cw]
        cols = np.where(cell.max(axis=0) > 0)[0]
        if code == 32:
            out.append(SPACE_ADVANCE)
        elif cols.size == 0:
            out.append(0)
        else:
            width_px = int(cols.max()) + 1
            out.append(int(round(width_px * 8 / cw)) + 1)
    return out


def _decode_png(data: bytes) -> np.ndarray:
    arr = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if arr is None:
        raise ValueError("could not decode PNG")
    if arr.ndim == 2:
        arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGRA)
    elif arr.shape[2] == 3:
        arr = cv2.cvtColor(arr, cv2.COLOR_BGR2BGRA)
    return cv2.cvtColor(arr, cv2.COLOR_BGRA2RGBA)


def _bare(item_id: str) -> str:
    return item_id.split(":", 1)[1] if ":" in item_id else item_id


class JarAssetSource:
    """Reads assets and the data pack from the user's 1.16.1 client jar (never copied)."""

    def __init__(self, jar_path: Path | str | None) -> None:
        if jar_path is None or str(jar_path) == "":
            raise NotConfigured(
                "assets.client_jar",
                "set paths.client_jar_path to your own Minecraft 1.16.1 client jar (e.g. ~/.minecraft/versions/1.16.1/1.16.1.jar)",
                env_var="RSG__PATHS__CLIENT_JAR_PATH",
                config_key="paths.client_jar_path",
            )
        self.jar_path = Path(jar_path).expanduser()
        if not self.jar_path.is_file():
            raise NotConfigured("assets.client_jar", f"client jar not found at {self.jar_path}", config_key="paths.client_jar_path")
        self._zip = zipfile.ZipFile(self.jar_path)
        try:
            meta = json.loads(self._zip.read("version.json"))
        except KeyError as exc:
            raise AssetVersionMismatch(f"{self.jar_path} has no version.json; cannot verify it is {GAME_VERSION}") from exc
        if meta.get("id") != GAME_VERSION and meta.get("name") != GAME_VERSION:
            raise AssetVersionMismatch(f"{self.jar_path} is version {meta.get('id')!r}, expected {GAME_VERSION}")
        self._lang: dict[str, str] | None = None
        self._advances: list[int] | None = None

    def _read(self, member: str) -> bytes | None:
        try:
            return self._zip.read(member)
        except KeyError:
            return None

    def font_page(self) -> np.ndarray:
        data = self._read(FONT_PAGE_PATH)
        if data is None:
            raise AssetVersionMismatch(f"{FONT_PAGE_PATH} missing from {self.jar_path}")
        return _decode_png(data)

    def glyph_advances(self) -> list[int]:
        if self._advances is None:
            self._advances = glyph_advances_from_page(self.font_page())
        return self._advances

    def item_texture(self, item_id: str) -> np.ndarray | None:
        name = _bare(item_id)
        for d in (ITEM_TEXTURE_DIR, BLOCK_TEXTURE_DIR):
            data = self._read(f"{d}/{name}.png")
            if data is not None:
                return _decode_png(data)
        return None

    def gui_texture(self, name: str) -> np.ndarray | None:
        data = self._read(f"{GUI_TEXTURE_DIR}/{name}.png")
        return None if data is None else _decode_png(data)

    def lang(self) -> dict[str, str]:
        if self._lang is None:
            data = self._read(LANG_PATH)
            if data is None:
                raise AssetVersionMismatch(f"{LANG_PATH} missing from {self.jar_path}")
            self._lang = json.loads(data)
        return self._lang

    def loot_table(self, path: str) -> dict[str, Any]:
        data = self._read(f"{LOOT_TABLE_DIR}/{path}.json")
        if data is None:
            raise KeyError(f"loot table {path!r} not in {self.jar_path}")
        return json.loads(data)

    def recipe(self, name: str) -> dict[str, Any]:
        data = self._read(f"{RECIPE_DIR}/{_bare(name)}.json")
        if data is None:
            raise KeyError(f"recipe {name!r} not in {self.jar_path}")
        return json.loads(data)

    def describe(self) -> str:
        return f"jar:{self.jar_path}"


class SyntheticAssetSource:
    """Procedural stand-in for tests. Deterministic for a given seed; no Mojang content."""

    CELL = 8

    def __init__(self, seed: int = 0, lang: dict[str, str] | None = None) -> None:
        self.seed = seed
        self._rng = np.random.default_rng(seed)
        self._page = self._make_page()
        self._advances = glyph_advances_from_page(self._page)
        self._lang = dict(lang or {})

    def _make_page(self) -> np.ndarray:
        c = self.CELL
        page = np.zeros((GLYPH_GRID * c, GLYPH_GRID * c, 4), dtype=np.uint8)
        seen: set[bytes] = set()
        for code in range(33, 127):
            width = int(self._rng.integers(3, 7))  # 3..6 px wide
            while True:
                bits = self._rng.integers(0, 2, size=(7, width), dtype=np.uint8)
                bits[:, width - 1] |= (np.arange(7) == (code % 7)).astype(np.uint8)  # pin the rightmost column
                key = bits.tobytes() + bytes([width])
                if key not in seen and bits.any():
                    seen.add(key)
                    break
            cx, cy = (code % GLYPH_GRID) * c, (code // GLYPH_GRID) * c
            block = np.zeros((c, c), dtype=np.uint8)
            block[0:7, 0:width] = bits * 255
            page[cy : cy + c, cx : cx + c, 0:3] = block[..., None]
            page[cy : cy + c, cx : cx + c, 3] = block
        return page

    def font_page(self) -> np.ndarray:
        return self._page.copy()

    def glyph_advances(self) -> list[int]:
        return list(self._advances)

    def item_texture(self, item_id: str) -> np.ndarray | None:
        h = int.from_bytes(hashlib.sha256(f"{self.seed}:{item_id}".encode()).digest()[:8], "big")
        rng = np.random.default_rng(h)
        img = rng.integers(0, 256, size=(16, 16, 4), dtype=np.uint8)
        img[..., 3] = 255
        return img

    def gui_texture(self, name: str) -> np.ndarray | None:
        return None

    def lang(self) -> dict[str, str]:
        return dict(self._lang)

    def describe(self) -> str:
        return f"synthetic:{self.seed}"


# --- the launcher's asset index (sounds.json) --------------------------------------------------
# The 1.16.1 client jar carries no ``assets/minecraft/sounds.json``: the launcher serves it from
# the asset index (``<launcher>/assets/indexes/<id>.json`` -> ``objects/<hh>/<hash>``), next to
# the ``versions/<id>/<id>.jar`` the user points ``paths.client_jar_path`` at. Read at run time
# from the user's own launcher directory, never vendored (like the jar).

SOUNDS_JSON_OBJECT = "minecraft/sounds.json"


def launcher_assets_dir_for_jar(jar_path: Path | str) -> Path:
    """``<launcher>/versions/1.16.1/1.16.1.jar`` -> ``<launcher>/assets`` (the vanilla launcher layout)."""
    return Path(jar_path).expanduser().parent.parent.parent / "assets"


def _asset_index_id(jar_path: Path | str) -> str:
    """The asset index the version uses: ``assetIndex.id`` of the version json beside the jar,
    else the major.minor of :data:`GAME_VERSION` (``1.16``)."""
    try:
        meta = json.loads(Path(jar_path).expanduser().with_suffix(".json").read_text(encoding="utf-8"))
        idx = meta.get("assetIndex", {}).get("id") or meta.get("assets")
        if isinstance(idx, str) and idx:
            return idx
    except (OSError, ValueError, AttributeError):
        pass
    return ".".join(GAME_VERSION.split(".")[:2])


def launcher_sounds_json(jar_path: Path | str | None, assets_dir: Path | str | None = None) -> dict[str, Any] | None:
    """``sounds.json`` from the launcher asset index next to the jar (or under ``assets_dir``).

    Returns None (fail closed: callers keep their no-sounds.json behaviour) when the jar path is
    unset, the index or the object is missing or unreadable (including a run-time filesystem guard
    refusing the launcher directory, a ``PermissionError``), or the object's SHA-1 does not match
    the index. The index may list events newer than 1.16.1 (``piglin_brute``, added in 1.16.2):
    callers drop events whose subtitle key is not in the 1.16.1 jar's language table.
    """
    if jar_path is None or str(jar_path) == "":
        return None
    root = Path(assets_dir).expanduser() if assets_dir is not None else launcher_assets_dir_for_jar(jar_path)
    try:
        index = json.loads((root / "indexes" / f"{_asset_index_id(jar_path)}.json").read_text(encoding="utf-8"))
        h = index["objects"][SOUNDS_JSON_OBJECT]["hash"]
        if not isinstance(h, str) or len(h) < 3:
            return None
        data = (root / "objects" / h[:2] / h).read_bytes()
        if hashlib.sha1(data).hexdigest() != h:
            return None
        sounds = json.loads(data)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return sounds if isinstance(sounds, dict) else None
