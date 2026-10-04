"""One detector-class vocabulary: the mod's label_classes.json, the practice stream and teacher projection agree."""

from pathlib import Path

import pytest

from rsg.training.label_classes import (
    ENTITY_DEFAULT_TEMPLATE,
    PRACTICE_LABEL_CLASSES,
    block_category,
    detector_class,
    entity_category,
    load_label_classes,
)
from rsg.training.label_projection import LabelClassPolicy
from rsg.training.practice_labels import practice_cls_to_detection
from rsg.training.teacher import TeacherBlock, TeacherEntity

MOD_TABLE = Path(__file__).resolve().parents[2] / "mods" / "rsg-practice" / "src" / "main" / "resources" / "rsg_practice" / "label_classes.json"


@pytest.mark.skipif(not MOD_TABLE.exists(), reason="the rsg-practice mod sources are not in this checkout")
def test_table_equals_the_mods_label_classes_json():
    default, table = load_label_classes(MOD_TABLE)
    assert default == ENTITY_DEFAULT_TEMPLATE
    assert table == PRACTICE_LABEL_CLASSES


def test_load_refuses_other_schemas(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"schema": "something@1", "classes": {}}', encoding="utf-8")
    with pytest.raises(ValueError):
        load_label_classes(p)


def test_templates_and_reasons():
    assert detector_class("entity:minecraft:piglin") == ("entity.minecraft.piglin", None)
    assert detector_class("entity:minecraft:experience_orb") == (None, "excluded")
    assert detector_class("banner") == (None, "unmapped_class")
    assert detector_class("chest", block="minecraft:ender_chest") == ("block.minecraft.ender_chest", None)
    assert detector_class("chest") == (None, "unmapped_class")  # {block} without a block id
    assert block_category("minecraft:white_bed") == "bed" and block_category("minecraft:stone") is None
    assert entity_category("minecraft:eye_of_ender") == "eye_of_ender"
    assert entity_category("minecraft:blaze") == "entity:minecraft:blaze"


@pytest.mark.parametrize(
    "block_id,wire",
    [
        ("minecraft:lava", "lava"), ("minecraft:fire", "fire"), ("minecraft:soul_fire", "fire"), ("minecraft:magma_block", "magma"),
        ("minecraft:nether_portal", "nether_portal"), ("minecraft:end_portal", "end_portal"), ("minecraft:spawner", "spawner"),
        ("minecraft:end_portal_frame", "end_portal_frame"), ("minecraft:chest", "chest"), ("minecraft:barrel", "chest"),
        ("minecraft:red_bed", "bed"),
    ],
)
def test_teacher_projection_uses_the_mods_names_for_blocks(block_id, wire):
    pol = LabelClassPolicy()
    assert pol.block_cls(TeacherBlock(pos=(0, 0, 0), block_id=block_id)) == practice_cls_to_detection(wire, block=block_id)


@pytest.mark.parametrize("type_id", ["minecraft:blaze", "minecraft:eye_of_ender", "minecraft:end_crystal", "minecraft:experience_orb"])
def test_teacher_projection_uses_the_mods_names_for_entities(type_id):
    ent = TeacherEntity(ref="e", type_id=type_id)
    assert LabelClassPolicy().entity_cls(ent) == practice_cls_to_detection(entity_category(type_id))
