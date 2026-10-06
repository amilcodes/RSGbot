"""sounds.json from the launcher asset index (the 1.16.1 jar carries none).

A synthetic launcher layout (invented strings, no Mojang data):
``<root>/versions/1.16.1/1.16.1.jar`` + ``1.16.1.json``, ``<root>/assets/indexes/1.16.json`` ->
``<root>/assets/objects/<hh>/<sha1>``.
"""

import hashlib
import json
import os
import zipfile
from pathlib import Path

import pytest

from rsg.bodies.state.subtitles import SubtitleCatalog
from rsg.core.assets import launcher_assets_dir_for_jar, launcher_sounds_json
from rsg.core.errors import NotConfigured
from rsg.perception.overlay import sound_events_from_jar

LANG = {"subtitles.entity.creeper.primed": "Green fizzer", "subtitles.entity.magma_cube.squish": "Ember jelly splats"}
SOUNDS = {
    "entity.creeper.primed": {"subtitle": "subtitles.entity.creeper.primed", "sounds": []},
    "entity.magma_cube.jump": {"subtitle": "subtitles.entity.magma_cube.squish", "sounds": []},
    "entity.magma_cube.squish": {"subtitle": "subtitles.entity.magma_cube.squish", "sounds": []},
    "entity.piglin_brute.angry": {"subtitle": "subtitles.entity.piglin_brute.angry", "sounds": []},  # 1.16.2+
    "music.game": {"sounds": []},
}


def _launcher(root: Path, *, sounds: dict = SOUNDS, index_id: str = "1.16", corrupt: bool = False, with_assets: bool = True) -> Path:
    vdir = root / "versions" / "1.16.1"
    vdir.mkdir(parents=True)
    jar = vdir / "1.16.1.jar"
    with zipfile.ZipFile(jar, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1"}))
        z.writestr("assets/minecraft/lang/en_us.json", json.dumps(LANG))
    (vdir / "1.16.1.json").write_text(json.dumps({"id": "1.16.1", "assetIndex": {"id": index_id}, "assets": index_id}))
    if with_assets:
        data = json.dumps(sounds).encode()
        h = hashlib.sha1(data).hexdigest()
        (root / "assets" / "indexes").mkdir(parents=True)
        (root / "assets" / "indexes" / f"{index_id}.json").write_text(json.dumps({"objects": {"minecraft/sounds.json": {"hash": h, "size": len(data)}}}))
        (root / "assets" / "objects" / h[:2]).mkdir(parents=True)
        (root / "assets" / "objects" / h[:2] / h).write_bytes(data + (b" " if corrupt else b""))
    return jar


def test_index_is_found_next_to_the_jar_and_filtered_to_1161(tmp_path: Path) -> None:
    jar = _launcher(tmp_path / "mc")
    assert launcher_assets_dir_for_jar(jar) == tmp_path / "mc" / "assets"
    idx = sound_events_from_jar(jar)
    assert idx is not None
    assert idx.for_stem("entity.creeper.primed") == ("entity.creeper.primed",)
    assert idx.for_stem("entity.magma_cube.squish") == ("entity.magma_cube.jump", "entity.magma_cube.squish")
    assert idx.for_stem("entity.piglin_brute.angry") == ()  # not in the 1.16.1 language table: ignored
    cat = SubtitleCatalog.from_jar(jar)
    assert cat.lookup("entity.creeper.primed") == ("subtitles.entity.creeper.primed", "Green fizzer")
    assert cat.lookup("entity.piglin_brute.angry") is None


def test_configured_assets_dir_and_index_id(tmp_path: Path) -> None:
    src = _launcher(tmp_path / "launcher", index_id="1.16")
    jar_dir = tmp_path / "elsewhere" / "1.16.1"
    jar_dir.mkdir(parents=True)
    jar = jar_dir / "1.16.1.jar"
    jar.write_bytes(src.read_bytes())  # no version json beside it: the index id falls back to 1.16
    assert sound_events_from_jar(jar) is None  # nothing at the derived location
    idx = sound_events_from_jar(jar, assets_dir=tmp_path / "launcher" / "assets")
    assert idx is not None and idx.for_stem("entity.creeper.primed") == ("entity.creeper.primed",)
    assert SubtitleCatalog.from_jar(jar, tmp_path / "launcher" / "assets").lookup("entity.creeper.primed") is not None


def test_fails_closed_without_or_with_a_bad_index(tmp_path: Path) -> None:
    bare = _launcher(tmp_path / "a", with_assets=False)
    assert sound_events_from_jar(bare) is None and launcher_sounds_json(bare) is None
    with pytest.raises(NotConfigured):
        SubtitleCatalog.from_jar(bare)
    bad = _launcher(tmp_path / "b", corrupt=True)  # object does not match its SHA-1
    assert launcher_sounds_json(bad) is None and sound_events_from_jar(bad) is None
    assert launcher_sounds_json(None) is None


def test_jar_sounds_json_still_wins(tmp_path: Path) -> None:
    jar = _launcher(tmp_path / "mc")
    with zipfile.ZipFile(jar, "a") as z:
        z.writestr("assets/minecraft/sounds.json", json.dumps({"entity.creeper.hurt": {"subtitle": "subtitles.entity.creeper.primed"}}))
    idx = sound_events_from_jar(jar)
    assert idx is not None and idx.for_stem("entity.creeper.primed") == ("entity.creeper.hurt",)


def test_real_launcher_index() -> None:
    jar = os.environ.get("RSG__PATHS__CLIENT_JAR_PATH")
    if not jar or not Path(jar).expanduser().is_file():
        pytest.skip("needs the user's own 1.16.1 client jar (RSG__PATHS__CLIENT_JAR_PATH)")
    if launcher_sounds_json(jar) is None:
        pytest.skip("no launcher asset index next to the jar")
    idx = sound_events_from_jar(jar)
    assert idx is not None
    assert "entity.creeper.primed" in idx.for_stem("entity.creeper.primed")
    assert "entity.magma_cube.jump" in idx.for_stem("entity.magma_cube.squish")
    assert not any("piglin_brute" in ev for evs in idx.events.values() for ev in evs)
    assert SubtitleCatalog.from_jar(jar).lookup("entity.creeper.primed") is not None
