"""Download the ROCKET-3-1.5x checkpoint and the SAM 2.1-tiny checkpoint from their official hosts.

* ROCKET-3-1.5x (MIT, CraftJarvis): Hugging Face ``CraftJarvis/ROCKET-3-1.5x``, pinned to
  revision ``91a3bd12...`` (last modified 2026-09-28). Hugging Face publishes the LFS sha256,
  which is checked here.
* SAM 2.1 hiera-tiny (Apache-2.0, Meta): ``dl.fbaipublicfiles.com``, the URL that
  ``facebookresearch/sam2`` ``checkpoints/download_ckpts.sh`` links. Meta publishes no
  checksum, so the size is checked against the host's Content-Length (HEAD, 2026-10-06) and a
  sha256 is recorded at download time.

Reuses the manifest/hash helpers of :mod:`rsg.policy_vpt.fetch`; records go into the same
``models/MANIFEST.json``. Nothing is unpickled here.

Usage: ``python -m rsg.policy_rocket.fetch [--only NAME ...] [--models-dir DIR]``.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from rsg.policy_vpt.fetch import DEFAULT_MODELS_DIR, _hashes, _save_manifest, load_manifest

ROCKET3_REVISION = "91a3bd12115befb210158d37ab302265deff4f5d"
ROCKET3_HF = "https://huggingface.co/CraftJarvis/ROCKET-3-1.5x"
SAM2_BASE = "https://dl.fbaipublicfiles.com/segment_anything_2/092824/"
SAM2_REPO = "https://github.com/facebookresearch/sam2"
ALLOWED_PREFIXES = (ROCKET3_HF + "/resolve/", SAM2_BASE)


@dataclass(frozen=True)
class RocketAsset:
    name: str  # path under models/
    url: str
    size: int
    licence: str
    linked_from: str
    sha256: str | None = None  # published checksum, when one exists


ASSETS: tuple[RocketAsset, ...] = (
    RocketAsset(
        "rocket3/rocket3.ckpt",
        f"{ROCKET3_HF}/resolve/{ROCKET3_REVISION}/rocket3.ckpt",
        749_922_987,
        "MIT (CraftJarvis, Hugging Face model card)",
        ROCKET3_HF,
        sha256="e484da8c417f5fa18767e669222575d8c61ee135e022de3953cad12a226dc259",
    ),
    RocketAsset(
        "sam2/sam2.1_hiera_tiny.pt",
        SAM2_BASE + "sam2.1_hiera_tiny.pt",
        156_008_466,
        "Apache-2.0 (Meta, facebookresearch/sam2)",
        SAM2_REPO,
    ),
)


def fetch_one(asset: RocketAsset, models_dir: Path, client: httpx.Client) -> dict:
    if not asset.url.startswith(ALLOWED_PREFIXES):
        raise ValueError(f"{asset.name}: refusing a non-official URL {asset.url}")
    dest = models_dir / asset.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    n = 0
    with client.stream("GET", asset.url) as r:
        r.raise_for_status()
        if "text/html" in r.headers.get("content-type", ""):
            raise RuntimeError(f"{asset.name}: host returned HTML, not the file")
        with part.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                fh.write(chunk)
                n += len(chunk)
    if n != asset.size:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{asset.name}: got {n} bytes, expected {asset.size}")
    sha, md5 = _hashes(part)
    if asset.sha256 and sha != asset.sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{asset.name}: sha256 {sha} != published {asset.sha256}")
    part.replace(dest)
    return {
        "url": asset.url,
        "linked_from": asset.linked_from,
        "licence": asset.licence,
        "bytes": n,
        "sha256": sha,
        "sha256_published": asset.sha256,
        "sha256_verified": bool(asset.sha256),
        "md5": md5,
        "size_verified_against": "Hugging Face LFS metadata" if asset.sha256 else "Content-Length (HEAD 2026-10-06)",
        "downloaded_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }


def _cached_ok(asset: RocketAsset, models_dir: Path, manifest: dict) -> bool:
    rec = manifest["files"].get(asset.name)
    dest = models_dir / asset.name
    if rec is None or not dest.exists() or dest.stat().st_size != rec["bytes"]:
        return False
    return _hashes(dest)[0] == rec["sha256"]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--only", nargs="*", default=None, help="asset names (paths under models/)")
    ap.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR)
    args = ap.parse_args(argv)
    models_dir: Path = args.models_dir
    models_dir.mkdir(parents=True, exist_ok=True)
    chosen = [a for a in ASSETS if not args.only or a.name in args.only]
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0, read=300.0)) as client:
        for a in chosen:
            if _cached_ok(a, models_dir, load_manifest(models_dir)):
                print(f"ok (cached) {a.name}", flush=True)
                continue
            print(f"fetching {a.name} ...", flush=True)
            rec = fetch_one(a, models_dir, client)
            manifest = load_manifest(models_dir)  # re-read: other fetchers share this file
            manifest["files"][a.name] = rec
            _save_manifest(models_dir, manifest)
            print(f"  {rec['bytes']} bytes sha256={rec['sha256']}" + (" (matches published)" if rec["sha256_verified"] else ""), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
