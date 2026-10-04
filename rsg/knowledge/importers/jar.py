"""Import recipes, item tags and loot summaries from the user's own 1.16.1 client jar.

The jar is opened through :class:`rsg.core.assets.JarAssetSource`, which raises
``NotConfigured`` when ``paths.client_jar_path`` is unset and ``AssetVersionMismatch``
when the jar is not 1.16.1. Nothing from the jar is copied into the repository: the
output is derived counts (docs/LICENSING.md).
"""

from __future__ import annotations

from pathlib import Path

from rsg.core.assets import JarAssetSource
from rsg.core.config import Settings
from rsg.core.knowledge import FactBase
from rsg.core.ruleset import CapabilityToken

from . import FactFileWriter, ImportReport, require_fact_write, sha256_of
from .datapack import ZipDataPack, import_datapack

IMPORTER = "rsg.knowledge.importers.jar"


def run(
    settings: Settings,
    token: CapabilityToken,
    *,
    jar_path: Path | str | None = None,
    out_dir: Path | str | None = None,
    core_facts: FactBase | None = None,
    accept_mismatches: bool = False,
) -> ImportReport:
    """Import from ``jar_path`` (default ``paths.client_jar_path``) into ``out_dir`` (default ``data/facts``).

    Raises ``NotConfigured`` without a jar and ``CapabilityError`` / ``PrivilegedChannelForbidden``
    without a valid ``FACT_WRITE`` token. The token is checked before the jar is touched.
    Core-fact mismatches raise ``ImportMismatch`` before anything is written unless
    ``accept_mismatches``.
    """
    require_fact_write(token)
    path = jar_path if jar_path is not None else settings.paths.client_jar_path
    jar = JarAssetSource(path)  # NotConfigured / AssetVersionMismatch
    out = Path(out_dir) if out_dir is not None else Path(settings.paths.data_dir) / "facts"
    writer = FactFileWriter(token, out)
    reader = ZipDataPack(jar.jar_path)
    try:
        return import_datapack(
            reader,
            writer,
            importer=IMPORTER,
            source_sha256=sha256_of(jar.jar_path),
            core_facts=core_facts,
            accept_mismatches=accept_mismatches,
        )
    finally:
        reader.close()
