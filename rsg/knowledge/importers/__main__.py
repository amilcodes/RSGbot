"""``python -m rsg.knowledge.importers <jar|mcmeta|minecraft_data> [--config rsg.yaml] [--source PATH] [--out DIR]``.

Installs an OFFLINE_SIM / REVIEWER ruleset (the only agent-free role holding
``FACT_WRITE`` besides the validator), mints the token and runs one importer. Refuses to
run when another ruleset is already installed in the process.

Exit codes: 0 written; 2 not configured; 3 core-fact cross-check mismatch (nothing written;
``--accept-mismatches`` to override); 4 wrong game version (nothing written).
"""

from __future__ import annotations

import argparse
import sys
from typing import Sequence

from rsg.core.config import Settings
from rsg.core.errors import AssetVersionMismatch, NotConfigured
from rsg.core.ruleset import Channel, ProcessRole, Ruleset, RunMode, install_ruleset

from . import ImportMismatch, jar, mcmeta, minecraft_data


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rsg.knowledge.importers", description="Offline fact importers (REVIEWER role).")
    parser.add_argument("importer", choices=["jar", "mcmeta", "minecraft_data"])
    parser.add_argument("--config", default=None, help="rsg.yaml path (default: RSG_CONFIG or ./rsg.yaml)")
    parser.add_argument("--source", default=None, help="override the configured source path (jar / checkout)")
    parser.add_argument("--out", default=None, help="output directory (default: <paths.data_dir>/facts)")
    parser.add_argument(
        "--accept-mismatches",
        action="store_true",
        help="write even when imported numbers contradict core facts (after reviewing every CROSS-CHECK line)",
    )
    parser.add_argument("--trust-version", action="store_true", help="mcmeta only: accept a checkout without version.json (fingerprint still checked)")
    args = parser.parse_args(argv)

    settings = Settings.load(args.config)
    ruleset = install_ruleset(Ruleset.for_mode(RunMode.OFFLINE_SIM, ProcessRole.REVIEWER, run_id="fact-import"))
    token = ruleset.require(Channel.FACT_WRITE)
    try:
        if args.importer == "jar":
            report = jar.run(settings, token, jar_path=args.source, out_dir=args.out, accept_mismatches=args.accept_mismatches)
        elif args.importer == "mcmeta":
            report = mcmeta.run(
                settings,
                token,
                root=args.source,
                out_dir=args.out,
                trust_version=args.trust_version,
                accept_mismatches=args.accept_mismatches,
            )
        else:
            report = minecraft_data.run(settings, token, root=args.source, out_dir=args.out, accept_mismatches=args.accept_mismatches)
    except NotConfigured as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    except AssetVersionMismatch as exc:
        sys.stderr.write(f"refused: {exc}\n")
        return 4
    except ImportMismatch as exc:
        sys.stdout.write(exc.report.render() + "\n")
        sys.stderr.write("refused: imported numbers contradict core facts; nothing written. Review the CROSS-CHECK lines, "
                         "then re-run with --accept-mismatches to write anyway.\n")
        return 3
    sys.stdout.write(report.render() + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI shim
    raise SystemExit(main())
