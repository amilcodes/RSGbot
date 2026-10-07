"""Client settings profiles and their 1.16.1 options.txt encodings (rsg.core.client_options)."""

from __future__ import annotations

import pytest

from rsg.core.client_options import (
    DATA_VERSION_1_16_1,
    GameRunning,
    apply_profile,
    clients_using,
    fov_from_file,
    fov_to_file,
    merge_options,
    parse_options,
    profile_options,
    verify_options,
    verify_options_file,
)
from rsg.core.config import CLIENT_PROFILE_PRESETS, ClientSettingsProfile

PRACTICE = ClientSettingsProfile.preset("practice")
RULESET = ClientSettingsProfile.preset("ruleset")
NO_PROCS = lambda: []  # noqa: E731


def test_fov_is_stored_normalised() -> None:
    assert fov_to_file(110) == 1.0 and fov_to_file(30) == -1.0 and fov_to_file(70) == 0.0
    assert fov_from_file(1.0) == 110 and fov_from_file(-1.0) == 30
    assert profile_options(PRACTICE)["fov"] == "1.0"


def test_presets_differ_only_in_pause_on_lost_focus() -> None:
    assert set(CLIENT_PROFILE_PRESETS) == {"practice", "practice_lean", "ruleset"}  # practice_lean: tests/live/test_instances.py
    a, b = PRACTICE.model_dump(), RULESET.model_dump()
    assert {k for k in a if a[k] != b[k]} == {"pause_on_lost_focus"}
    assert PRACTICE.pause_on_lost_focus is False and RULESET.pause_on_lost_focus is True
    assert PRACTICE.calibration_key() != RULESET.calibration_key()
    # the verified target values
    p = PRACTICE
    assert (p.fov_normal, p.fov_alignment, p.fov_precise) == (110, 30, 70)
    assert (p.gui_scale, p.window_width, p.window_height, p.render_distance, p.mouse_sensitivity) == (3, 2880, 1744, 12, 0.5)
    assert p.attack_indicator == "hotbar" and p.text_background_opacity == 1.0 and not p.background_for_chat_only
    with pytest.raises(ValueError):
        ClientSettingsProfile.preset("speedrun")
    assert ClientSettingsProfile.preset("practice", render_distance=16).render_distance == 16


def test_profile_encodings() -> None:
    o = profile_options(PRACTICE)
    assert next(iter(o)) == "version" and o["version"] == str(DATA_VERSION_1_16_1)
    want = {
        "gamma": "5.0", "bobView": "false", "graphicsMode": "0", "renderClouds": "false", "mipmapLevels": "0",
        "biomeBlendRadius": "0", "entityShadows": "false", "particles": "0", "textBackgroundOpacity": "1.0",
        "backgroundForChatOnly": "false", "chatOpacity": "1.0", "chatScale": "1.0", "chatWidth": "1.0", "chatLineSpacing": "0.0",
        "guiScale": "3", "advancedItemTooltips": "true", "attackIndicator": "2", "entityDistanceScaling": "5.0", "renderDistance": "12",
        "showSubtitles": "true", "autoJump": "false", "rawMouseInput": "true", "forceUnicodeFont": "false", "reducedDebugInfo": "false",
        "key_key.smoothCamera": "key.keyboard.unknown", "tutorialStep": "none", "pauseOnLostFocus": "false", "lang": "en_us",
        "mouseSensitivity": "0.5", "heldItemTooltips": "true", "narrator": "0",
    }  # fmt: skip
    assert {k: o[k] for k in want} == want
    assert profile_options(RULESET)["pauseOnLostFocus"] == "true"
    # undeclared render distance / sensitivity are not written
    bare = profile_options(ClientSettingsProfile())
    assert "renderDistance" not in bare and "mouseSensitivity" not in bare


def test_merge_keeps_foreign_keys_and_puts_version_first() -> None:
    old = "pauseOnLostFocus:true\nsoundCategory_master:0.0\nkey_key.jump:key.keyboard.space\nfov:0.0\nfov:0.5\nversion:1343\n"
    new = merge_options(old, PRACTICE)
    lines = new.splitlines()
    assert lines[0] == "version:2567"
    assert "soundCategory_master:0.0" in lines and "key_key.jump:key.keyboard.space" in lines
    assert lines.count("fov:1.0") == 1 and not any(ln.startswith("fov:0") for ln in lines)
    assert parse_options(new)["pauseOnLostFocus"] == "false"
    assert verify_options(parse_options(new), PRACTICE).ok


def test_verify_reports_missing_version_quoted_and_wrong_values() -> None:
    opts = parse_options(merge_options("", PRACTICE))
    del opts["version"]
    opts["renderClouds"] = '"false"'  # a newer client's quoted form: 1.16.1 ignores it
    opts["fov"] = "0.0"
    v = verify_options(opts, PRACTICE)
    bad = {m.key: m for m in v.mismatches}
    assert not v.ok and set(bad) == {"version", "renderClouds", "fov"}
    assert "textBackgroundOpacity" in bad["version"].detail
    assert "quoted" in bad["renderClouds"].detail and bad["fov"].detail == "FOV 70"
    # floats compare numerically
    opts2 = parse_options(merge_options("", PRACTICE))
    opts2["gamma"] = "5"
    assert verify_options(opts2, PRACTICE).ok


def test_apply_writes_backs_up_and_refuses_while_running(tmp_path) -> None:
    gd = tmp_path / "minecraft-rsg-practice"
    gd.mkdir()
    (gd / "options.txt").write_text("pauseOnLostFocus:true\nguiScale:2\n")
    assert not verify_options_file(gd, PRACTICE).ok
    dry = apply_profile(gd, PRACTICE, dry_run=True, processes=NO_PROCS)
    assert dry.dry_run and not dry.written and "guiScale" in dry.changed and (gd / "options.txt").read_text() == "pauseOnLostFocus:true\nguiScale:2\n"
    res = apply_profile(gd, PRACTICE, processes=NO_PROCS, now=lambda: 0.0)
    assert res.written and res.backup is not None
    assert (tmp_path / "minecraft-rsg-practice" / res.backup.rsplit("/", 1)[1]).read_text() == "pauseOnLostFocus:true\nguiScale:2\n"
    assert verify_options_file(gd, PRACTICE).ok
    again = apply_profile(gd, PRACTICE, processes=NO_PROCS, now=lambda: 0.0)
    assert again.backup != res.backup and again.changed == []  # a second backup never overwrites the first
    java = f"/usr/bin/java -XstartOnFirstThread -cp x.jar net.minecraft.client.main.Main --username Dev --gameDir {gd} --assetsDir /a"
    with pytest.raises(GameRunning):
        apply_profile(gd, RULESET, processes=lambda: [java])
    assert verify_options_file(gd, PRACTICE).ok  # untouched
    with pytest.raises(FileNotFoundError):
        apply_profile(tmp_path / "missing", PRACTICE, processes=NO_PROCS)
    with pytest.raises(ValueError):
        apply_profile(tmp_path / "~" / "x", PRACTICE, processes=NO_PROCS)


def test_running_client_detection(tmp_path) -> None:
    gd = tmp_path / "Application Support" / "minecraft-rsg-practice"
    other = tmp_path / "Application Support" / "minecraft"
    cmd = lambda d: f"/opt/jre/bin/java -Xmx2G net.fabricmc.loader.launch.knot.KnotClient --gameDir {d} --assetsDir /x --version 1.16.1"  # noqa: E731
    assert clients_using(gd, [cmd(gd)]) == [cmd(gd)]
    assert clients_using(gd, [cmd(other)]) == []
    assert clients_using(gd, ["/usr/bin/java -jar gradle-daemon.jar", "zsh"]) == []
    # a client without --gameDir counts (its directory is unknown here)
    assert len(clients_using(gd, ["/usr/bin/java net.minecraft.client.main.Main --username Dev"])) == 1
