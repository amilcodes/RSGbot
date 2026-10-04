"""Import recipes, item tags and loot summaries from a misode mcmeta ``1.16.1-data`` checkout.

``paths.mcmeta_dir`` points at the checkout root (the directory that contains
``data/minecraft/``). The version pin fails closed: the checkout's ``version.json`` must say
1.16.1. A checkout without one is refused unless the reviewer passes ``trust_version=True``
(CLI ``--trust-version``), and even then the data pack must match the 1.16.1 fingerprint
(:func:`.datapack.fingerprint_problems`: barter table weight, no piglin brute).
"""

from __future__ import annotations

import json
from pathlib import Path

from rsg.core.config import Settings
from rsg.core.errors import AssetVersionMismatch, NotConfigured
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import CapabilityToken
from rsg.core.version import GAME_VERSION

from . import FactFileWriter, ImportReport, require_fact_write
from .datapack import DATA_ROOT, DirectoryDataPack, fingerprint_problems, import_datapack

IMPORTER = "rsg.knowledge.importers.mcmeta"
COMPONENT = "knowledge.importers.mcmeta"


def _checkout(settings: Settings, root: Path | str | None, *, trust_version: bool = False) -> Path:
    path = root if root is not None else settings.paths.mcmeta_dir
    if path is None or str(path) == "":
        raise NotConfigured(
            COMPONENT,
            "set paths.mcmeta_dir to a checkout of https://github.com/misode/mcmeta at tag 1.16.1-data",
            env_var="RSG__PATHS__MCMETA_DIR",
            config_key="paths.mcmeta_dir",
        )
    p = Path(path).expanduser()
    if not (p / DATA_ROOT).is_dir():
        raise NotConfigured(COMPONENT, f"{p} has no {DATA_ROOT}/ (is it the 1.16.1-data checkout?)", config_key="paths.mcmeta_dir")
    meta = p / "version.json"
    if meta.is_file():
        doc = json.loads(meta.read_text(encoding="utf-8"))
        if doc.get("id") != GAME_VERSION and doc.get("name") != GAME_VERSION:
            raise AssetVersionMismatch(f"{p} is version {doc.get('id')!r}, expected {GAME_VERSION}")
    elif not trust_version:
        raise AssetVersionMismatch(
            f"{p} has no version.json, so its version cannot be checked; check out the {GAME_VERSION}-data tag "
            "or pass --trust-version (the 1.16.1 fingerprint is still verified)"
        )
    return p


def run(
    settings: Settings,
    token: CapabilityToken,
    *,
    root: Path | str | None = None,
    out_dir: Path | str | None = None,
    core_facts: FactBase | None = None,
    trust_version: bool = False,
    accept_mismatches: bool = False,
) -> ImportReport:
    """Import from ``root`` (default ``paths.mcmeta_dir``) into ``out_dir`` (default ``data/facts``).

    Raises ``AssetVersionMismatch`` for a non-1.16.1 checkout, for a checkout without
    ``version.json`` (unless ``trust_version``) and for a trusted checkout that fails the
    1.16.1 fingerprint; :class:`ImportMismatch` (nothing written) on core-fact mismatches
    unless ``accept_mismatches``.
    """
    require_fact_write(token)
    checkout = _checkout(settings, root, trust_version=trust_version)
    core = core_facts or FactBase.load_core()
    reader = DirectoryDataPack(checkout)
    trusted = not (checkout / "version.json").is_file()
    if trusted:
        problems = fingerprint_problems(reader, core)
        if problems:
            raise AssetVersionMismatch(f"{checkout} does not look like {GAME_VERSION}: " + "; ".join(problems))
    out = Path(out_dir) if out_dir is not None else Path(settings.paths.data_dir) / "facts"
    report = import_datapack(
        reader, FactFileWriter(token, out), importer=IMPORTER, core_facts=core, accept_mismatches=accept_mismatches
    )
    if trusted:
        report.warnings.append("no version.json in the checkout; accepted on --trust-version after the 1.16.1 fingerprint matched")
    return report
