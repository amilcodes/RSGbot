"""Names, specs and tags are contracts: the phase cards, gates and phase table name these skills."""

from pathlib import Path

import yaml

from rsg.core.knowledge import load_phase_table
from rsg.core.outcome import reason_registered
from rsg.core.skill import SkillRegistry
from rsg.gates.signals import GATE_TAG_VOCABULARY
from rsg.skills.overworld import OVERWORLD_SKILL_NAMES, OVERWORLD_SKILLS, get_skill, register
from rsg.skills.overworld.reasons import OVERWORLD_REASONS, PORTAL_REASONS, overworld_reason, portal_reason
from rsg.skills.portal import PORTAL_SKILL_NAMES, PORTAL_SKILLS
from rsg.skills.portal import get_skill as portal_skill

ALL = OVERWORLD_SKILLS + PORTAL_SKILLS


def test_register_everything_once():
    reg = SkillRegistry()
    names = register(reg)
    assert names == list(OVERWORLD_SKILL_NAMES) + list(PORTAL_SKILL_NAMES)
    assert len(set(names)) == len(names) == 16
    reg2 = SkillRegistry()
    assert register(reg2, with_portal=False) == list(OVERWORLD_SKILL_NAMES)
    assert get_skill("overworld.craft_kit").spec.name == "overworld.craft_kit"
    assert portal_skill("portal.cast").spec.name == "portal.cast"


def test_required_names_from_core_data():
    names = set(OVERWORLD_SKILL_NAMES) | set(PORTAL_SKILL_NAMES)
    # phases.yaml fallback skill owned by this namespace
    fb = load_phase_table().fallback("ow.staircase_y40_50")
    assert fb.target in names
    # gates.yaml exception owned by this namespace
    gates = yaml.safe_load((Path(__file__).resolve().parents[2] / "rsg" / "core" / "data" / "gates.yaml").read_text())["gates"]
    owned = {e for g in gates for e in g.get("exceptions", []) if e.startswith(("overworld.", "portal."))}
    assert owned <= names and "overworld.enderman_cell_hunt" in owned


def test_every_card_skill_of_this_namespace_exists(project_root):
    names = set(OVERWORLD_SKILL_NAMES) | set(PORTAL_SKILL_NAMES)
    wanted: set[str] = set()
    for p in (project_root / "data" / "cards").glob("*.yaml"):
        doc = yaml.safe_load(p.read_text())
        for s in doc["card"].get("allowed_skills", []):
            if s.startswith(("overworld.", "portal.")):
                wanted.add(s)
        for skills in (doc.get("routes") or {}).values():
            wanted |= {s for s in skills if s.startswith(("overworld.", "portal."))}
    assert wanted, "the cards name overworld and portal skills"
    assert wanted <= names, wanted - names


def test_specs_follow_the_conventions():
    for s in ALL:
        spec = s.spec
        assert spec.name.split(".")[0] in ("overworld", "portal")
        assert spec.realtime_safe_idle
        assert set(spec.gate_tags) <= GATE_TAG_VOCABULARY, spec.name
        assert spec.default_tick_budget <= spec.max_tick_budget
        assert any(p.name == "core.in_dimension" and p.args == {"dimension": "minecraft:overworld"} for p in spec.preconditions)
        assert "sword" not in spec.gate_tags
        if spec.name != "overworld.gather":
            spec.validate_params({})  # forced calls send no params


def test_tags_the_gate_catalog_needs():
    tags = {s.spec.name: set(s.spec.gate_tags) for s in ALL}
    assert "place_lava_frame_cell" in tags["portal.cast"]
    assert "attack_golem" in tags["overworld.kill_golem"] and "melee" in tags["overworld.kill_golem"]
    assert "attack_golem" not in tags["overworld.golem_pillar"] and "attack_golem" not in tags["overworld.loot_village"]
    assert "look_at_enderman" in tags["overworld.enderman_cell_hunt"]
    assert "uses_bed" in tags["portal.set_base"]
    for name in ("overworld.loot_village", "overworld.loot_shipwreck", "overworld.buried_treasure", "overworld.ruined_portal_look", "portal.set_base"):
        assert "open_chest" in tags[name]
    # scaffold is never flammable, so no skill needs the flammable-near-lava tag
    assert not any("place_flammable_near_lava" in t for t in tags.values())


def test_reason_codes_registered():
    for name in OVERWORLD_REASONS:
        assert reason_registered(overworld_reason(name))
    for name in PORTAL_REASONS:
        assert reason_registered(portal_reason(name))
