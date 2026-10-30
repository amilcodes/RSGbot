"""Subtitles synthesised from heard sound events, with the vanilla direction arrows.

A sound event shows a subtitle only when the client's ``sounds.json`` gives it a ``subtitle``
key; the rendered text is that key's value in ``en_us.json``. Both files are read at run time from
the user's own 1.16.1 client jar (never vendored), exactly like the pixel subtitle parser's reverse
map, so the state body and the pixel body agree on which sounds produce which lines.

Direction follows SubtitlesHud: no arrow when the sound lies within the front cone
(cos > ``subtitles.front_cone_cos``), otherwise ``>`` / ``<`` by the side of the view it lies on.
Lines with the same text merge, keeping the most recent position and age.
"""

import json
import math
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from rsg.core.assets import JarAssetSource, launcher_sounds_json
from rsg.core.errors import NotConfigured
from rsg.core.observation import Subtitle, SubtitleDirection, subtitle_key_stem
from rsg.core.units import Facing, Vec3

SOUNDS_JSON = "assets/minecraft/sounds.json"


@dataclass(frozen=True)
class SubtitleCatalog:
    """sound event (``entity.creeper.primed``) -> (subtitle key, rendered text)."""

    entries: Mapping[str, tuple[str, str]]

    @classmethod
    def from_mappings(cls, sounds: Mapping[str, object], lang: Mapping[str, str]) -> "SubtitleCatalog":
        """Build from a parsed ``sounds.json`` and ``en_us.json``."""
        out: dict[str, tuple[str, str]] = {}
        for event, spec in sounds.items():
            if not isinstance(spec, dict):
                continue
            key = spec.get("subtitle")
            if not isinstance(key, str):
                continue
            text = lang.get(key)
            if text is None:
                continue
            out[event] = (key, text)
        return cls(out)

    @classmethod
    def from_jar(cls, jar_path: Path | str | None, assets_dir: Path | str | None = None) -> "SubtitleCatalog":
        """Read sounds.json and en_us.json from the user's client jar (raises NotConfigured without it).

        The 1.16.1 jar has no sounds.json: it is then read from the launcher asset index next to
        the jar (or under ``assets_dir``); events newer than 1.16.1 drop out in :meth:`from_mappings`
        (their subtitle keys are not in the jar's en_us.json). NotConfigured when neither has it."""
        src = JarAssetSource(jar_path)
        lang = src.lang()
        try:
            with zipfile.ZipFile(Path(jar_path).expanduser()) as z:  # type: ignore[arg-type]
                sounds = json.loads(z.read(SOUNDS_JSON))
        except KeyError as exc:
            sounds = launcher_sounds_json(jar_path, assets_dir)
            if sounds is None:
                raise NotConfigured(
                    "bridge.subtitles",
                    f"{SOUNDS_JSON} is missing from the client jar and from the launcher asset index next to it",
                    config_key="paths.launcher_assets_dir",
                ) from exc
        return cls.from_mappings(sounds, lang)

    def lookup(self, event: str | None) -> tuple[str, str] | None:
        if event is None:
            return None
        bare = event.split(":", 1)[1] if ":" in event else event
        return self.entries.get(bare)


def subtitle_direction(eye: Vec3, facing: Facing, source: Vec3, front_cos: float) -> SubtitleDirection:
    """Arrow the vanilla subtitle overlay draws for a sound at ``source``."""
    v = (source.x - eye.x, source.y - eye.y, source.z - eye.z)
    n = math.sqrt(v[0] ** 2 + v[1] ** 2 + v[2] ** 2)
    if n == 0:
        return SubtitleDirection.NONE
    v = (v[0] / n, v[1] / n, v[2] / n)
    f = facing.direction()
    if f.x * v[0] + f.y * v[1] + f.z * v[2] > front_cos:
        return SubtitleDirection.NONE
    yaw = math.radians(facing.yaw)
    right = (-math.cos(yaw), 0.0, -math.sin(yaw))
    side = right[0] * v[0] + right[2] * v[2]
    if side > 0:
        return SubtitleDirection.RIGHT
    if side < 0:
        return SubtitleDirection.LEFT
    return SubtitleDirection.NONE


@dataclass(frozen=True)
class HeardSound:
    event: str | None
    position: Vec3
    age_s: float


def synthesize(
    sounds: list[HeardSound],
    catalog: SubtitleCatalog,
    eye: Vec3,
    facing: Facing,
    *,
    display_s: float,
    front_cos: float,
) -> tuple[Subtitle, ...]:
    """Subtitle lines on screen now, newest first, one per distinct text."""
    best: dict[str, Subtitle] = {}
    for s in sorted(sounds, key=lambda h: h.age_s):
        if s.age_s > display_s:
            continue
        hit = catalog.lookup(s.event)
        if hit is None:
            continue
        key, text = hit
        if text in best:
            continue
        best[text] = Subtitle(
            text=text,
            key=(s.event.split(":", 1)[1] if s.event and ":" in s.event else s.event),
            direction=subtitle_direction(eye, facing, s.position, front_cos),
            age_s=s.age_s,
            stem=subtitle_key_stem(key),
        )
    return tuple(best.values())
