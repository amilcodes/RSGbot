import json
import os
import zipfile
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from rsg.core.assets import FONT_PAGE_PATH, JarAssetSource, SyntheticAssetSource, glyph_advances_from_page
from rsg.core.config import ENABLEMENT, Settings
from rsg.core.errors import AssetVersionMismatch, NotConfigured

REPO = Path(__file__).resolve().parents[2]
SKIP_DIRS = {".venv", ".git", "node_modules", "__pycache__", ".pytest_cache", "runs", "calibration", ".gradle", "build", "run"}  # gradle caches and mod dev-run dirs are local, gitignored downloads


def test_settings_defaults_and_env_override(tmp_path):
    s = Settings.load(path=tmp_path / "missing.yaml", env={})
    assert s.models.anthropic_model == "claude-opus-5-5"
    # Claude is the default top level: Opus strategist via the Claude Code login, the Claude skill
    # picker at every decision, the vision spotter; coded stays the fallback / comparison arm.
    assert s.models.arbiter == "llm" and s.models.strategist_provider == "claude_code" and s.models.knowledge_mode == "phase_cards"
    assert s.models.claude_code_model == "claude-opus-5-5" and s.models.claude_code_effort == "high"
    assert s.models.llm_arbiter.model == "claude-sonnet-5-5" and s.models.llm_arbiter.consult_on == ["every"] and s.models.llm_arbiter.include_frame
    assert s.models.strategist_cadence.every_n_decisions == 10 and not s.models.strategist_cadence.periodic_in_pause_tier and s.models.strategist_cadence.on_alarm and s.models.strategist_cadence.on_failure
    assert s.vision.enabled and s.vision.model == "claude-sonnet-5-5" and s.vision.max_calls_per_decision >= 1 and s.vision.frame_width == 768
    assert Settings.load(path=tmp_path / "missing.yaml", env={"RSG__MODELS__ARBITER": "coded"}).models.arbiter == "coded"
    # the commander's own variables are not core settings (2026-10-22: RSG__COMMANDER__JSON stopped every live run)
    assert Settings.load(path=tmp_path / "missing.yaml", env={"RSG__COMMANDER__JSON": '{"direct2": {"pie_render_distance": 0}}'}).models.arbiter
    assert s.client.gamma == 5.0 and s.client.entity_distance_scaling == 5.0 and not s.client.auto_jump
    assert s.client.fov_alignment == 30 and s.client.subtitles and s.client.f3_open
    assert s.run.calculator_mode.value == "strict_pixel"
    assert s.run.igt_cap_minutes_pause == 90 and s.run.igt_cap_minutes_realtime == 60
    jar = tmp_path / "x.jar"
    s2 = Settings.load(path=tmp_path / "missing.yaml", env={"RSG__PATHS__CLIENT_JAR_PATH": str(jar), "RSG__MODELS__ARBITER": "random"})
    assert s2.paths.client_jar_path == jar and s2.models.arbiter == "random"
    assert s.config_hash() != s2.config_hash()


def test_settings_refuse_secrets_in_yaml(tmp_path):
    cfg = tmp_path / "rsg.yaml"
    cfg.write_text(yaml.safe_dump({"models": {"anthropic_api_key": "sk-ant-123"}}))
    with pytest.raises(ValueError):
        Settings.load(path=cfg, env={})
    cfg.write_text(yaml.safe_dump({"models": {"anthropic_api_key_env": "MY_KEY_VAR"}}))
    assert Settings.load(path=cfg, env={}).models.anthropic_api_key_env == "MY_KEY_VAR"


def test_require_and_secret_raise_not_configured(tmp_path):
    s = Settings.load(path=tmp_path / "missing.yaml", env={})
    with pytest.raises(NotConfigured) as ei:
        s.require("paths.client_jar_path", component="assets.client_jar")
    assert "paths.client_jar_path" in str(ei.value) and "ENABLING.md" in str(ei.value)
    with pytest.raises(NotConfigured):
        s.secret("ANTHROPIC_API_KEY", component="strategist.anthropic", env={})
    assert s.secret("ANTHROPIC_API_KEY", component="x", env={"ANTHROPIC_API_KEY": "k"}) == "k"


def test_enablement_table_covers_every_external_dependency():
    comps = {e.component for e in ENABLEMENT}
    for c in [
        "assets.client_jar",
        "guards.game_dir",
        "shell.os_permissions",
        "strategist.anthropic",
        "strategist.openai",
        "arbiter.jev",
        "arbiter.openjev",
        "perception.detector",
        "motor.policy",
        "bridge.mineflayer",
        "bridge.server",
        "eval.mods",
        "audio.capture",
    ]:
        assert c in comps, c
    enabling = (REPO / "docs" / "ENABLING.md").read_text()
    for e in ENABLEMENT:
        assert f'id="{e.anchor}"' in enabling or f"#{e.anchor}" in enabling or f"{{#{e.anchor}}}" in enabling or e.anchor in enabling, e.anchor


def test_jar_asset_source_not_configured_and_version_checked(tmp_path):
    with pytest.raises(NotConfigured):
        JarAssetSource(None)
    with pytest.raises(NotConfigured):
        JarAssetSource(tmp_path / "nope.jar")
    bad = tmp_path / "bad.jar"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.20.1"}))
    with pytest.raises(AssetVersionMismatch):
        JarAssetSource(bad)


def test_jar_asset_source_reads_synthetic_jar(tmp_path):
    """A jar built in tmp from the SYNTHETIC atlas (no Mojang data) exercises the loader."""
    synth = SyntheticAssetSource(seed=3)
    page = synth.font_page()
    ok, png = cv2.imencode(".png", cv2.cvtColor(page, cv2.COLOR_RGBA2BGRA))
    assert ok
    jar = tmp_path / "1.16.1.jar"
    with zipfile.ZipFile(jar, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1", "name": "1.16.1"}))
        z.writestr(FONT_PAGE_PATH, png.tobytes())
        z.writestr("assets/minecraft/lang/en_us.json", json.dumps({"subtitles.entity.creeper.primed": "Synthetic hiss"}))
        z.writestr("data/minecraft/loot_tables/gameplay/piglin_bartering.json", json.dumps({"pools": []}))
    src = JarAssetSource(jar)
    assert np.array_equal(src.font_page(), page)
    assert src.glyph_advances() == synth.glyph_advances()
    assert src.lang()["subtitles.entity.creeper.primed"] == "Synthetic hiss"
    assert src.loot_table("gameplay/piglin_bartering") == {"pools": []}
    assert src.item_texture("minecraft:ender_pearl") is None


def test_synthetic_atlas_is_deterministic_and_distinct():
    a, b = SyntheticAssetSource(seed=7), SyntheticAssetSource(seed=7)
    assert np.array_equal(a.font_page(), b.font_page())
    assert not np.array_equal(a.font_page(), SyntheticAssetSource(seed=8).font_page())
    adv = a.glyph_advances()
    assert len(adv) == 256 and adv[32] == 4 and all(adv[c] >= 2 for c in range(33, 127))
    page = a.font_page()
    cells = {page[(c // 16) * 8 : (c // 16) * 8 + 8, (c % 16) * 8 : (c % 16) * 8 + 8, 3].tobytes() for c in range(33, 127)}
    assert len(cells) == 126 - 33 + 1  # every printable glyph unique
    assert glyph_advances_from_page(page) == adv


def test_no_mojang_assets_are_vendored():
    offenders = []
    for dirpath, dirnames, filenames in os.walk(REPO):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        rel = Path(dirpath).relative_to(REPO).as_posix()
        for f in filenames:
            p = f"{rel}/{f}"
            low = p.lower()
            if (
                ("assets/minecraft" in low and low.endswith((".png", ".json", ".ogg")))
                or f in ("ascii.png", "en_us.json", "piglin_bartering.json")
                or (f.endswith(".jar") and "minecraft" in low)
                or f in ("server.jar", "1.16.1.jar")
            ):
                offenders.append(p)
    assert offenders == []


def test_example_config_loads_and_has_no_secrets():
    s = Settings.load(path=REPO / "rsg.example.yaml", env={})
    assert s.models.anthropic_model == "claude-opus-5-5"
    assert s.run.preferred_pause_variant.value == "esc_menu"
