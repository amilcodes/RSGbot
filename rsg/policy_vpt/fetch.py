"""Download the VPT / STEVE-1 / MineCLIP weights from their official sources only.

Every URL below is the one the official repository links:

* VPT (MIT, OpenAI): github.com/openai/Video-Pre-Training README ->
  ``openaipublic.blob.core.windows.net/minecraft-rl/...``
* STEVE-1 (no licence; private research use only, never redistributed):
  github.com/Shalev-Lifshitz/STEVE-1 ``download_weights.sh`` -> Google Drive ids
* MineCLIP ``attn.pth`` (MIT, MineDojo): the Drive id STEVE-1's ``download_weights.sh``
  links, checked against the md5 STEVE-1 publishes in ``steve1/config.py``.

Sizes are the ``Content-Length`` the hosts reported (HEAD, 2026-10-05). No publisher gives
a sha256, so we record one per file in ``models/MANIFEST.json`` at download time. Nothing
here is ever unpickled; loading is ``rsg.policy_vpt.loader``'s job.

Usage: ``python -m rsg.policy_vpt.fetch [--tier 1] [--only NAME ...] [--models-dir DIR]``.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import sys
import zipfile
from dataclasses import dataclass
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODELS_DIR = REPO_ROOT / "models"
VPT_BASE = "https://openaipublic.blob.core.windows.net/minecraft-rl/"
DRIVE = "https://drive.usercontent.google.com/download?id={id}&export=download&confirm=t"
VPT_REPO = "https://github.com/openai/Video-Pre-Training"
STEVE1_REPO = "https://github.com/Shalev-Lifshitz/STEVE-1"


@dataclass(frozen=True)
class Asset:
    name: str  # path under models/
    url: str
    size: int
    tier: int
    licence: str
    linked_from: str
    md5: str | None = None  # published checksum, when one exists


ASSETS: tuple[Asset, ...] = (
    Asset("vpt/foundation-model-1x.model", VPT_BASE + "models/foundation-model-1x.model", 0, 1, "MIT", VPT_REPO),
    Asset("vpt/foundation-model-1x.weights", VPT_BASE + "models/foundation-model-1x.weights", 284_045_685, 1, "MIT", VPT_REPO),
    Asset("vpt/2x.model", VPT_BASE + "models/2x.model", 0, 1, "MIT", VPT_REPO),
    Asset("vpt/rl-from-early-game-2x.weights", VPT_BASE + "models/rl-from-early-game-2x.weights", 994_042_155, 1, "MIT", VPT_REPO),
    Asset("vpt/rl-from-foundation-2x.weights", VPT_BASE + "models/rl-from-foundation-2x.weights", 994_042_155, 1, "MIT", VPT_REPO),
    Asset("mineclip/attn.pth", DRIVE.format(id="1uaZM1ZLBz2dZWcn85rZmjP7LV6Sg5PZW"), 634_321_445, 1, "MIT (MineDojo)", STEVE1_REPO, md5="b5ece9198337cfd117a3bfbd921e56da"),
    Asset("steve1/steve1.weights", DRIVE.format(id="1E3fd_-H1rRZqMkUKHfiMhx-ppLLehQPI"), 998_232_471, 1, "none (all rights reserved; private research only)", STEVE1_REPO),
    Asset("steve1/steve1_prior.pt", DRIVE.format(id="1OdX5wiybK8jALVfP5_dEo0CWm9BQbDES"), 9_474_805, 1, "none (all rights reserved; private research only)", STEVE1_REPO),
    Asset("steve1/visual_prompt_embeds.zip", DRIVE.format(id="1K--DOHMDKjtklTK6SbpH11wrI2j_61mu"), 25_589, 1, "none (all rights reserved; private research only)", STEVE1_REPO),
    Asset("vpt/bc-early-game-2x.weights", VPT_BASE + "models/bc-early-game-2x.weights", 994_032_309, 2, "MIT", VPT_REPO),
)
"""size 0 means "small; size taken from the HEAD response" (the .model pickles are a few KB)."""

ALLOWED_PREFIXES = (VPT_BASE, "https://drive.usercontent.google.com/download?id=")


def _hashes(path: Path) -> tuple[str, str]:
    sha, md5 = hashlib.sha256(), hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 22), b""):
            sha.update(chunk)
            md5.update(chunk)
    return sha.hexdigest(), md5.hexdigest()


def load_manifest(models_dir: Path = DEFAULT_MODELS_DIR) -> dict:
    p = models_dir / "MANIFEST.json"
    if not p.exists():
        return {"files": {}}
    return json.loads(p.read_text())


def _save_manifest(models_dir: Path, manifest: dict) -> None:
    p = models_dir / "MANIFEST.json"
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    tmp.replace(p)


def fetch_one(asset: Asset, models_dir: Path, client: httpx.Client) -> dict:
    if not asset.url.startswith(ALLOWED_PREFIXES):
        raise ValueError(f"{asset.name}: refusing a non-official URL {asset.url}")
    dest = models_dir / asset.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    with client.stream("GET", asset.url) as r:
        r.raise_for_status()
        ctype = r.headers.get("content-type", "")
        if "text/html" in ctype:
            raise RuntimeError(f"{asset.name}: host returned HTML ({ctype}), not the file")
        declared = int(r.headers.get("content-length", "0") or 0)
        expected = asset.size or declared
        if asset.size and declared and declared != asset.size:
            raise RuntimeError(f"{asset.name}: host declares {declared} bytes, catalogue says {asset.size}")
        n = 0
        with part.open("wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                fh.write(chunk)
                n += len(chunk)
    if expected and n != expected:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{asset.name}: got {n} bytes, expected {expected}")
    sha, md5 = _hashes(part)
    if asset.md5 and md5 != asset.md5:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"{asset.name}: md5 {md5} != published {asset.md5}")
    part.replace(dest)
    return {
        "url": asset.url,
        "linked_from": asset.linked_from,
        "licence": asset.licence,
        "bytes": n,
        "sha256": sha,
        "md5": md5,
        "md5_published": asset.md5,
        "md5_verified": bool(asset.md5),
        "size_verified_against": "catalogue (HEAD 2026-10-05)" if asset.size else "Content-Length",
        "tier": asset.tier,
        "downloaded_utc": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
    }


def verify_existing(asset: Asset, models_dir: Path, manifest: dict) -> bool:
    """True when the file exists and matches the sha256 already recorded."""
    rec = manifest["files"].get(asset.name)
    dest = models_dir / asset.name
    if rec is None or not dest.exists() or dest.stat().st_size != rec["bytes"]:
        return False
    return _hashes(dest)[0] == rec["sha256"]


def unzip_visual_prompts(models_dir: Path) -> list[str]:
    z = models_dir / "steve1/visual_prompt_embeds.zip"
    out = models_dir / "steve1"
    names: list[str] = []
    with zipfile.ZipFile(z) as zf:
        for info in zf.infolist():
            target = (out / info.filename).resolve()
            if not str(target).startswith(str(out.resolve())):
                raise RuntimeError(f"zip entry escapes target dir: {info.filename}")
            names.append(info.filename)
        zf.extractall(out)
    return names


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tier", type=int, default=1, help="download every asset with tier <= this")
    ap.add_argument("--only", nargs="*", default=None, help="asset names (paths under models/)")
    ap.add_argument("--models-dir", type=Path, default=DEFAULT_MODELS_DIR)
    args = ap.parse_args(argv)
    models_dir: Path = args.models_dir
    models_dir.mkdir(parents=True, exist_ok=True)
    manifest = load_manifest(models_dir)
    chosen = [a for a in ASSETS if (a.name in args.only if args.only else a.tier <= args.tier)]
    with httpx.Client(follow_redirects=True, timeout=httpx.Timeout(60.0, read=300.0)) as client:
        for a in chosen:
            if verify_existing(a, models_dir, manifest):
                print(f"ok (cached) {a.name}", flush=True)
                continue
            print(f"fetching {a.name} ...", flush=True)
            manifest["files"][a.name] = fetch_one(a, models_dir, client)
            _save_manifest(models_dir, manifest)
            rec = manifest["files"][a.name]
            print(f"  {rec['bytes']} bytes sha256={rec['sha256']}" + (" md5 verified" if rec["md5_verified"] else ""), flush=True)
    if (models_dir / "steve1/visual_prompt_embeds.zip").exists():
        manifest["visual_prompt_embeds"] = unzip_visual_prompts(models_dir)
        _save_manifest(models_dir, manifest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
