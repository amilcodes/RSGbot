"""Client configuration: environment, the mod's config file, token resolution."""

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.practice.config import GAME_DIR_ENV, MOD_CONFIG_RELPATH, PORT_ENV, TOKEN_ENV, ModConfigView, PracticeClientConfig

TOKEN = "ab" * 32


def write_mod_config(game_dir: Path, **over) -> Path:
    doc = {
        "schema": "rsg-practice/config@1",
        "dev_mode": True,
        "oracle": {"enabled": True, "port": 47999, "token": TOKEN, "max_line_bytes": 4096},
        "labels": {"enabled": True},
        "tick": {"enabled": False, "max_step": 600},
        "output_dir": "rsg-practice",
    }
    for k, v in over.items():
        doc[k] = v
    p = game_dir / MOD_CONFIG_RELPATH
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")
    return p


def test_mod_config_view_parses_and_hides_token(tmp_path):
    p = write_mod_config(tmp_path)
    mc = ModConfigView.load(p)
    assert mc is not None
    assert mc.dev_mode and mc.oracle_enabled and mc.oracle_listening
    assert mc.port == 47999 and mc.token == TOKEN and mc.tick_max_step == 600 and mc.labels_enabled and not mc.tick_enabled
    assert TOKEN not in repr(mc) and "token" not in mc.model_dump()
    assert mc.output_root(tmp_path) == (tmp_path / "rsg-practice").resolve()


def test_mod_config_view_mirrors_the_mods_sanitising(tmp_path):
    p = write_mod_config(tmp_path, oracle={"enabled": True, "port": 80, "token": "short"}, dev_mode="yes")
    mc = ModConfigView.load(p)
    assert mc is not None
    assert mc.port == 47615  # out of 1024..65535 -> default, as PracticeConfig.sanitize does
    assert mc.token is None  # not 64 hex chars
    assert mc.dev_mode is False  # only a JSON true counts
    assert ModConfigView.load(tmp_path / "missing.json") is None
    (tmp_path / "bad.json").write_text("[1]")
    assert ModConfigView.load(tmp_path / "bad.json") is None


def test_config_is_loopback_only():
    with pytest.raises(ValidationError):
        PracticeClientConfig(host="192.168.1.5")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        PracticeClientConfig(port=80)
    with pytest.raises(ValidationError):
        PracticeClientConfig(unknown=1)  # type: ignore[call-arg]


def test_token_from_env_then_game_config(tmp_path):
    cfg = PracticeClientConfig(game_dir=tmp_path)
    with pytest.raises(NotConfigured) as ei:
        cfg.resolve_token({})
    assert TOKEN_ENV in str(ei.value)
    write_mod_config(tmp_path)
    assert cfg.resolve_token({}) == TOKEN
    other = "cd" * 32
    assert cfg.resolve_token({TOKEN_ENV: other}) == other
    with pytest.raises(NotConfigured):
        cfg.resolve_token({TOKEN_ENV: "not-hex"})
    no_file = PracticeClientConfig(game_dir=tmp_path, read_token_from_game_config=False)
    with pytest.raises(NotConfigured):
        no_file.resolve_token({})
    no_dir = PracticeClientConfig()
    with pytest.raises(NotConfigured) as ei2:
        no_dir.resolve_token({})
    assert GAME_DIR_ENV in str(ei2.value)


def test_from_settings_reads_env_and_mod_config(tmp_path):
    write_mod_config(tmp_path)
    s = Settings(paths={"minecraft_dir": tmp_path})
    cfg = PracticeClientConfig.from_settings(s, env={})
    assert cfg.game_dir == tmp_path and cfg.port == 47999
    env_dir = tmp_path / "other"
    env_dir.mkdir()
    cfg2 = PracticeClientConfig.from_settings(s, env={GAME_DIR_ENV: str(env_dir), PORT_ENV: "48001"})
    assert cfg2.game_dir == env_dir and cfg2.port == 48001
    with pytest.raises(NotConfigured):
        PracticeClientConfig.from_settings(None, env={PORT_ENV: "abc"})
    for bad in ("80", "70000", "-1"):  # out of the mod's port range: NotConfigured, not a ValidationError traceback
        with pytest.raises(NotConfigured, match=PORT_ENV):
            PracticeClientConfig.from_settings(None, env={PORT_ENV: bad})
    assert PracticeClientConfig.from_settings(None, env={}, request_timeout_s=3.0).request_timeout_s == 3.0


def test_not_running_hints(tmp_path):
    assert "start the practice instance" in PracticeClientConfig().not_running_hint()
    cfg = PracticeClientConfig(game_dir=tmp_path, port=47999)
    assert "never started" in cfg.not_running_hint()
    write_mod_config(tmp_path, dev_mode=False)
    assert "dev_mode=false" in cfg.not_running_hint()
    write_mod_config(tmp_path, oracle={"enabled": False, "port": 47999})
    assert "oracle.enabled=false" in cfg.not_running_hint()
    write_mod_config(tmp_path, oracle={"enabled": True, "port": 48000})
    assert "48000" in cfg.not_running_hint()
    write_mod_config(tmp_path)
    assert "read at startup" in cfg.not_running_hint()
