"""Import items, blocks, foods and entity sizes from PrismarineJS minecraft-data (MIT) for 1.16.1.

``paths.mc_data_dir`` points at a minecraft-data checkout (the repository root, or its
``data/`` directory; the npm package's inner ``minecraft-data/`` folder also works). The
1.16.1 file locations come from ``data/dataPaths.json``.

Output (``data/facts/``): ``items.yaml`` (``item.<name>``: stack size), ``blocks.yaml``
(``block.<name>``: hardness, blast resistance, harvest tools), ``foods.yaml``
(``food.item.<name>``: hunger and saturation; replaces the research-cited seed) and
``entities.yaml`` (``entity.<name>``: width and height). Imported numbers are compared
with the core facts and with the previous foods file; differences are reported, never
silently resolved.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from rsg.core.config import Settings
from rsg.core.errors import NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import CapabilityToken
from rsg.core.version import GAME_VERSION

from ..schema import BlockValue, EntityValue, FoodValue, ItemValue, block_fact_id, entity_fact_id, food_fact_id, item_fact_id, ns
from . import FactDraft, FactFileWriter, ImportReport, commit_import, provenance_block, require_fact_write

IMPORTER = "rsg.knowledge.importers.minecraft_data"
COMPONENT = "knowledge.importers.minecraft_data"
REPO_URL = "https://github.com/PrismarineJS/minecraft-data/blob/master/data"
KEYS = ("items", "blocks", "foods", "entities")


def _data_root(settings: Settings, root: Path | str | None) -> Path:
    path = root if root is not None else settings.paths.mc_data_dir
    if path is None or str(path) == "":
        raise NotConfigured(
            COMPONENT,
            "set paths.mc_data_dir to a checkout of https://github.com/PrismarineJS/minecraft-data",
            env_var="RSG__PATHS__MC_DATA_DIR",
            config_key="paths.mc_data_dir",
        )
    p = Path(path).expanduser()
    for cand in (p / "data", p, p / "minecraft-data" / "data"):
        if (cand / "dataPaths.json").is_file():
            return cand
    raise NotConfigured(COMPONENT, f"no dataPaths.json under {p}", config_key="paths.mc_data_dir")


def locate(data_root: Path) -> dict[str, str]:
    """``{key: relative dir}`` for 1.16.1 from ``dataPaths.json`` (raises NotConfigured when absent)."""
    paths = json.loads((data_root / "dataPaths.json").read_text(encoding="utf-8"))
    entry = (paths.get("pc") or {}).get(GAME_VERSION)
    if not entry:
        raise NotConfigured(COMPONENT, f"minecraft-data checkout has no pc/{GAME_VERSION} entry; update the checkout")
    missing = [k for k in KEYS if k not in entry]
    if missing:
        raise NotConfigured(COMPONENT, f"minecraft-data pc/{GAME_VERSION} lacks {missing}")
    return {k: str(entry[k]) for k in KEYS}


def _load(data_root: Path, rel: str, key: str) -> list[dict[str, Any]]:
    return json.loads((data_root / rel / f"{key}.json").read_text(encoding="utf-8"))


def build_drafts(data_root: Path, where: dict[str, str]) -> dict[str, list[FactDraft]]:
    """Fact drafts per output file, validated against the family schemas."""
    items = _load(data_root, where["items"], "items")
    id_to_name = {int(i["id"]): str(i["name"]) for i in items}
    out: dict[str, list[FactDraft]] = {"items.yaml": [], "blocks.yaml": [], "foods.yaml": [], "entities.yaml": []}

    url = f"{REPO_URL}/{where['items']}/items.json"
    for i in sorted(items, key=lambda x: x["name"]):
        v = ItemValue(stack_size=int(i["stackSize"]))
        out["items.yaml"].append(
            FactDraft(id=item_fact_id(i["name"]), title=f"Item {i['name']}: stack size", value=v.model_dump(mode="json"), source_url=url)
        )

    url = f"{REPO_URL}/{where['blocks']}/blocks.json"
    for b in sorted(_load(data_root, where["blocks"], "blocks"), key=lambda x: x["name"]):
        tools = b.get("harvestTools")
        harvest = None if not tools else tuple(sorted(ns(id_to_name[int(t)]) for t in tools if int(t) in id_to_name))
        v = BlockValue(
            hardness=None if b.get("hardness") is None else float(b["hardness"]),
            blast_resistance=None if b.get("resistance") is None else float(b["resistance"]),
            diggable=bool(b.get("diggable", True)),
            harvest_tools=harvest,
        )
        out["blocks.yaml"].append(
            FactDraft(
                id=block_fact_id(b["name"]),
                title=f"Block {b['name']}: hardness, blast resistance, harvest tools",
                value=v.model_dump(mode="json"),
                source_url=url,
            )
        )

    url = f"{REPO_URL}/{where['foods']}/foods.json"
    for f in sorted(_load(data_root, where["foods"], "foods"), key=lambda x: x["name"]):
        v = FoodValue(hunger=int(f["foodPoints"]), saturation=round(float(f["saturation"]), 4))
        out["foods.yaml"].append(
            FactDraft(
                id=food_fact_id(f["name"]),
                title=f"Food {f['name']}: hunger and saturation restored",
                value=v.model_dump(mode="json"),
                unit="points",
                source_url=url,
            )
        )

    url = f"{REPO_URL}/{where['entities']}/entities.json"
    for e in sorted(_load(data_root, where["entities"], "entities"), key=lambda x: x["name"]):
        v = EntityValue(
            width=None if e.get("width") is None else float(e["width"]),
            height=None if e.get("height") is None else float(e["height"]),
        )
        out["entities.yaml"].append(
            FactDraft(
                id=entity_fact_id(e["name"]),
                title=f"Entity {e['name']}: hitbox width and height",
                value=v.model_dump(mode="json"),
                unit="blocks",
                source_url=url,
            )
        )
    return out


def _previous_foods(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {f["id"]: f["value"] for f in doc.get("facts", []) if isinstance(f, dict) and "id" in f}


def cross_check(drafts: dict[str, list[FactDraft]], core: FactBase) -> list[str]:
    """Imported numbers that contradict a core fact (these block the write unless accepted)."""
    out: list[str] = []
    ents = {d.id: d.value for d in drafts["entities.yaml"]}
    for core_id, ent in (("enderman.height", "enderman"), ("wither_skeleton.height", "wither_skeleton")):
        v = ents.get(entity_fact_id(ent))
        if v is not None and core_id in core and v.get("height") is not None:
            if abs(float(v["height"]) - core.num(core_id)) > 1e-6:
                out.append(f"entity {ent} height {v['height']} != core {core_id} {core.num(core_id)}")
    blocks = {d.id: d.value for d in drafts["blocks.yaml"]}
    cobble = blocks.get(block_fact_id("cobblestone"))
    if cobble is not None and "ghast.min_unbreakable_blast_resistance" in core and cobble.get("blast_resistance") is not None:
        if float(cobble["blast_resistance"]) < core.num("ghast.min_unbreakable_blast_resistance"):
            out.append("cobblestone blast resistance below the ghast threshold: the portal-wall rule would be wrong")
    return out


def food_differences(drafts: dict[str, list[FactDraft]], previous_foods: dict[str, dict[str, Any]]) -> list[str]:
    """Imported food values that differ from the previous foods file (warnings for the reviewer)."""
    out: list[str] = []
    for d in drafts["foods.yaml"]:
        old = previous_foods.get(d.id)
        if old is not None and (old.get("hunger") != d.value["hunger"] or abs(float(old.get("saturation", -1)) - d.value["saturation"]) > 1e-6):
            out.append(f"{d.id}: previous {old} -> imported {d.value}")
    return out


def run(
    settings: Settings,
    token: CapabilityToken,
    *,
    root: Path | str | None = None,
    out_dir: Path | str | None = None,
    core_facts: FactBase | None = None,
    accept_mismatches: bool = False,
) -> ImportReport:
    """Import from ``root`` (default ``paths.mc_data_dir``) into ``out_dir`` (default ``data/facts``).

    All four files are staged and linted first; core-fact mismatches raise ``ImportMismatch``
    before anything is written unless ``accept_mismatches``. Food differences from the
    previous ``foods.yaml`` and foods without a reviewed safety class are warnings: such
    foods load as *risky* (rsg.knowledge.foods fails closed) until ``food_safety.yaml`` lists them.
    """
    require_fact_write(token)
    data_root = _data_root(settings, root)
    where = locate(data_root)
    out = Path(out_dir) if out_dir is not None else Path(settings.paths.data_dir) / "facts"
    writer = FactFileWriter(token, out)
    drafts = build_drafts(data_root, where)
    report = ImportReport(importer=IMPORTER, source=f"dir:{data_root}")
    report.cross_checks = cross_check(drafts, core_facts or FactBase.load_core())
    report.warnings += food_differences(drafts, _previous_foods(out / "foods.yaml"))
    reviewed = _reviewed_foods(out)
    unreviewed = sorted(d.id for d in drafts["foods.yaml"] if d.id[len("food.item.") :] not in reviewed)
    if unreviewed:
        report.warnings.append(
            f"{len(unreviewed)} imported foods have no reviewed safety class and load as risky "
            f"(add them to food_safety.yaml or food_effects.yaml after review): {', '.join(unreviewed)}"
        )
    prov = provenance_block(IMPORTER, f"minecraft-data {where}")
    header = (
        "Imported from PrismarineJS minecraft-data (MIT) for 1.16.1 by rsg.knowledge.importers.minecraft_data.\n"
        "Do not edit by hand; re-run the importer."
    )
    staged = [writer.stage(filename, rows, header=header, provenance=prov) for filename, rows in drafts.items()]
    return commit_import(report, writer, staged, accept_mismatches=accept_mismatches)


def _reviewed_foods(facts_dir: Path) -> set[str]:
    """Bare names of foods classified in ``food_safety.yaml`` / ``food_effects.yaml`` beside the output."""
    out: set[str] = set()
    for name in ("food_safety.yaml", "food_effects.yaml"):
        path = facts_dir / name
        if not path.is_file():
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for f in doc.get("facts", []) or []:
            if not isinstance(f, dict):
                continue
            fid = str(f.get("id", ""))
            if fid.startswith("food.effect."):
                out.add(fid[len("food.effect.") :])
            elif fid in ("food.safe_items", "food.reserved_items") and isinstance(f.get("value"), list):
                out |= {str(i).split(":", 1)[-1] for i in f["value"]}
    return out

