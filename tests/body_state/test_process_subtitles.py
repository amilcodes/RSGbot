"""Bridge launcher checks, doctor reports, and subtitle synthesis."""

import json
import zipfile

import pytest

from rsg.core.availability import Availability
from rsg.core.config import BridgeConfig, Settings
from rsg.core.errors import NotConfigured
from rsg.core.observation import SubtitleDirection
from rsg.core.units import Facing, Vec3
from rsg.bodies.state.process import BridgeProcess, bridge_doctor, check_bridge_installed, node_major_version, registries_path
from rsg.bodies.state.subtitles import HeardSound, SubtitleCatalog, subtitle_direction, synthesize
from rsg.bodies.state.testing import rehearsal_tokens, synthetic_subtitle_catalog


def test_missing_node_or_install_is_not_configured(tmp_path):
    with pytest.raises(NotConfigured):
        check_bridge_installed(Settings(bridge=BridgeConfig(node_executable="definitely-not-node-xyz")))
    assert node_major_version("definitely-not-node-xyz") is None
    if node_major_version("node") is not None:
        with pytest.raises(NotConfigured):
            check_bridge_installed(Settings(bridge=BridgeConfig(bridge_dir=tmp_path)))
        (tmp_path / "bridge.mjs").write_text("// stub")
        with pytest.raises(NotConfigured, match="npm install"):
            check_bridge_installed(Settings(bridge=BridgeConfig(bridge_dir=tmp_path)))


def test_doctor_reports_each_dependency(tmp_path):
    reports = {r.component: r for r in bridge_doctor(Settings(bridge=BridgeConfig(node_executable="definitely-not-node-xyz")))}
    assert reports["bridge.mineflayer"].availability is Availability.NOT_CONFIGURED
    assert reports["bridge.server"].availability is Availability.NOT_CONFIGURED
    assert reports["bridge.sound_registry"].availability is Availability.DEGRADED
    reg = tmp_path / "generated" / "reports" / "registries.json"
    reg.parent.mkdir(parents=True)
    reg.write_text("{}")
    jar = tmp_path / "server.jar.stub"
    jar.write_text("stub")
    s = Settings(bridge=BridgeConfig(server_dir=tmp_path, server_jar_path=jar))
    assert registries_path(s) == reg
    reports = {r.component: r for r in bridge_doctor(s)}
    assert reports["bridge.sound_registry"].availability is Availability.AVAILABLE
    assert reports["bridge.server"].availability is Availability.UNTESTED


def test_bridge_argv(tmp_path):
    _, tokens = rehearsal_tokens()
    reg = tmp_path / "generated" / "reports" / "registries.json"
    reg.parent.mkdir(parents=True)
    reg.write_text("{}")
    s = Settings(bridge=BridgeConfig(server_dir=tmp_path, server_port=25570, bot_username="bot1"))
    argv = BridgeProcess(*tokens, settings=s, port=0).argv()
    assert argv[1] == "bridge.mjs"
    assert argv[argv.index("--server-port") + 1] == "25570" and argv[argv.index("--username") + 1] == "bot1"
    assert argv[argv.index("--port") + 1] == "0" and argv[argv.index("--registries") + 1] == str(reg)
    assert "--allow-full" not in argv and "--allow-commands" not in argv
    with pytest.raises(ValueError):
        BridgeProcess(*tokens, settings=s, world="moon")


def test_catalog_from_mappings_and_lookup():
    cat = synthetic_subtitle_catalog()
    assert cat.lookup("minecraft:entity.creeper.primed") == ("subtitles.entity.creeper.primed", "Synthetic hiss")
    assert cat.lookup("ambient.cave") is None and cat.lookup(None) is None


def test_catalog_from_a_synthetic_jar(tmp_path):
    jar = tmp_path / "client.jar"
    with zipfile.ZipFile(jar, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1"}))
        z.writestr("assets/minecraft/lang/en_us.json", json.dumps({"subtitles.block.lava.pop": "Synthetic pop"}))
        z.writestr("assets/minecraft/sounds.json", json.dumps({"block.lava.pop": {"subtitle": "subtitles.block.lava.pop", "sounds": []}}))
    cat = SubtitleCatalog.from_jar(jar)
    assert cat.lookup("block.lava.pop") == ("subtitles.block.lava.pop", "Synthetic pop")
    with pytest.raises(NotConfigured):
        SubtitleCatalog.from_jar(None)
    bare = tmp_path / "bare.jar"
    with zipfile.ZipFile(bare, "w") as z:
        z.writestr("version.json", json.dumps({"id": "1.16.1"}))
        z.writestr("assets/minecraft/lang/en_us.json", "{}")
    with pytest.raises(NotConfigured):
        SubtitleCatalog.from_jar(bare)


@pytest.mark.parametrize(
    ("source", "direction"),
    [
        (Vec3(0, 1.62, 10), SubtitleDirection.NONE),  # ahead (facing south)
        (Vec3(-10, 1.62, 0), SubtitleDirection.RIGHT),  # west is the right hand when facing south
        (Vec3(10, 1.62, 0), SubtitleDirection.LEFT),
        (Vec3(-1, 1.62, -10), SubtitleDirection.RIGHT),  # behind and slightly right
        (Vec3(0, 1.62, 0), SubtitleDirection.NONE),
    ],
)
def test_subtitle_arrows(source, direction):
    assert subtitle_direction(Vec3(0, 1.62, 0), Facing(0.0, 0.0), source, 0.5) is direction


def test_synthesize_merges_by_text_and_ages_out():
    heard = [
        HeardSound("entity.zombie.ambient", Vec3(5, 64, 0), 2.0),
        HeardSound("entity.zombie.ambient", Vec3(-5, 64, 0), 0.5),
        HeardSound("entity.creeper.primed", Vec3(0, 64, 5), 3.5),
        HeardSound(None, Vec3(0, 64, 5), 0.1),
    ]
    subs = synthesize(heard, synthetic_subtitle_catalog(), Vec3(0, 65.62, 0), Facing(0.0, 0.0), display_s=3.0, front_cos=0.5)
    assert [(s.text, s.age_s, s.direction) for s in subs] == [("Synthetic groan", 0.5, SubtitleDirection.RIGHT)]
