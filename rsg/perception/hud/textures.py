"""Texture and item-model access for HUD / GUI perception.

The core :class:`~rsg.core.assets.AssetSource` protocol exposes the font page, item
textures (``textures/item`` then ``textures/block``) and GUI sheets
(``textures/gui/<name>.png``). HUD and GUI perception also need the status-effect
icons (``textures/mob_effect``), explicit block textures and the item *models*
(``models/item/<name>.json``) that say whether an item's inventory icon is a flat
sprite, a tinted layered sprite or a 3-D block. :class:`TextureSource` is that wider
read-only view:

* :class:`JarTextureSource` reads the user's own 1.16.1 client jar
  (``paths.client_jar_path``). The jar's version is checked through
  :class:`~rsg.core.assets.JarAssetSource` first; nothing is ever copied into the
  repository. Unset path -> ``NotConfigured``.
* :class:`AssetTextureSource` adapts any core ``AssetSource`` (item and GUI textures
  only, no models), for example :class:`~rsg.core.assets.SyntheticAssetSource`.
* Tests use :class:`rsg.perception.hud.synth.SyntheticHudAssets`, which generates every
  sheet procedurally at the vanilla sheet coordinates (no Mojang content).

All arrays are RGBA ``uint8`` (H, W, 4). Paths are relative to
``assets/minecraft/textures`` without the ``.png`` suffix (``"gui/icons"``,
``"item/ender_pearl"``, ``"mob_effect/fire_resistance"``, ``"block/obsidian"``); model
names are relative to ``assets/minecraft/models`` (``"item/ender_pearl"``,
``"block/cube_all"``).
"""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import cv2
import numpy as np

from rsg.core.assets import AssetSource, JarAssetSource
from rsg.core.errors import NotConfigured

TEXTURE_ROOT = "assets/minecraft/textures"
MODEL_ROOT = "assets/minecraft/models"


def decode_png(data: bytes) -> np.ndarray:
    """PNG bytes -> RGBA uint8 (H, W, 4)."""
    arr = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    if arr is None:
        raise ValueError("could not decode PNG")
    if arr.ndim == 2:
        arr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGRA)
    elif arr.shape[2] == 3:
        arr = cv2.cvtColor(arr, cv2.COLOR_BGR2BGRA)
    return cv2.cvtColor(arr, cv2.COLOR_BGRA2RGBA)


def bare(item_id: str) -> str:
    """``minecraft:ender_pearl`` -> ``ender_pearl``."""
    return item_id.split(":", 1)[1] if ":" in item_id else item_id


def _strip_ns(ref: str) -> str:
    return ref.split(":", 1)[1] if ":" in ref else ref


@runtime_checkable
class TextureSource(Protocol):
    def texture(self, path: str) -> np.ndarray | None:
        """RGBA texture at ``assets/minecraft/textures/<path>.png``, or None when absent."""
        ...

    def model(self, name: str) -> dict[str, Any] | None:
        """Parsed ``assets/minecraft/models/<name>.json``, or None when absent / unsupported."""
        ...

    def describe(self) -> str: ...


class JarTextureSource:
    """Textures and models from the user's 1.16.1 client jar (read at run time, never copied)."""

    def __init__(self, jar_path: Path | str | None) -> None:
        # Version check and NotConfigured handling live in the core jar source.
        self._assets = JarAssetSource(jar_path)
        self.jar_path = self._assets.jar_path
        self._zip = zipfile.ZipFile(self.jar_path)
        self._tex: dict[str, np.ndarray | None] = {}
        self._models: dict[str, dict[str, Any] | None] = {}

    @property
    def assets(self) -> AssetSource:
        """The core asset source over the same jar (font page, language table)."""
        return self._assets

    def _read(self, member: str) -> bytes | None:
        try:
            return self._zip.read(member)
        except KeyError:
            return None

    def texture(self, path: str) -> np.ndarray | None:
        path = _strip_ns(path)
        if path not in self._tex:
            data = self._read(f"{TEXTURE_ROOT}/{path}.png")
            self._tex[path] = None if data is None else decode_png(data)
        tex = self._tex[path]
        return None if tex is None else tex.copy()

    def model(self, name: str) -> dict[str, Any] | None:
        name = _strip_ns(name)
        if name not in self._models:
            data = self._read(f"{MODEL_ROOT}/{name}.json")
            self._models[name] = None if data is None else json.loads(data)
        m = self._models[name]
        return None if m is None else dict(m)

    def describe(self) -> str:
        return f"jar:{self.jar_path}"


class AssetTextureSource:
    """Adapter from a core ``AssetSource`` (item and GUI textures; no models, no effect icons)."""

    def __init__(self, assets: AssetSource) -> None:
        self.assets = assets

    def texture(self, path: str) -> np.ndarray | None:
        path = _strip_ns(path)
        if path.startswith("gui/"):
            return self.assets.gui_texture(path[len("gui/") :])
        if path.startswith("item/") or path.startswith("block/"):
            return self.assets.item_texture(path.split("/", 1)[1])
        return None

    def model(self, name: str) -> dict[str, Any] | None:
        return None

    def describe(self) -> str:
        return f"assets:{self.assets.describe()}"


def require_jar_textures(jar_path: Path | str | None) -> JarTextureSource:
    """A jar texture source, or ``NotConfigured`` naming ``paths.client_jar_path``."""
    if jar_path is None or str(jar_path) == "":
        raise NotConfigured(
            "perception.hud_gui",
            "set paths.client_jar_path to your own Minecraft 1.16.1 client jar (HUD sprites, item icons, GUI sheets)",
            env_var="RSG__PATHS__CLIENT_JAR_PATH",
            config_key="paths.client_jar_path",
        )
    return JarTextureSource(jar_path)


def to_rgba(arr: np.ndarray) -> np.ndarray:
    """Ensure (H, W, 4) uint8."""
    if arr.ndim == 2:
        arr = np.stack([arr, arr, arr, np.full_like(arr, 255)], axis=-1)
    elif arr.shape[2] == 3:
        arr = np.concatenate([arr, np.full(arr.shape[:2] + (1,), 255, dtype=arr.dtype)], axis=-1)
    return arr.astype(np.uint8, copy=False)
