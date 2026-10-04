"""Evidence capture for validation runs.

Every run gets a directory ``<root>/<V-id>/<run_id>/`` (default root
``<paths.runs_dir>/validation``) holding:

* ``run.json`` -- the :class:`~rsg.validation.results.ScenarioRun` (samples, marks, summary);
* ``log.jsonl`` -- one line per command and reply, body action, sample and note, in order;
* ``frames/<n>-<label>.png`` -- captured frames when the driver can capture them (V20).

The overlay rows written for a verdict cite ``run.json`` (and the run id) in
``evidence_refs``. Paths are stored relative to the project root when they lie under it.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from rsg.core.config import PROJECT_ROOT

from .results import ScenarioRun


def relative_ref(path: Path | str, base: Path | str = PROJECT_ROOT) -> str:
    p = Path(path).resolve()
    try:
        return str(p.relative_to(Path(base).resolve()))
    except ValueError:
        return str(p)


class RunEvidence:
    """Evidence directory of one run."""

    def __init__(self, directory: Path | str) -> None:
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._log = (self.dir / "log.jsonl").open("a", encoding="utf-8")
        self._frames = 0
        self.closed = False

    def log(self, kind: str, **data: Any) -> None:
        if self.closed:
            return
        rec = {"t": round(time.time(), 3), "kind": kind, **data}
        self._log.write(json.dumps(rec, default=str, separators=(",", ":")) + "\n")
        self._log.flush()

    def save_frame(self, pixels: Any, label: str) -> str:
        """Write a BGR uint8 frame as PNG; returns its evidence reference."""
        import cv2  # local import: only frame-capturing drivers need it

        self._frames += 1
        d = self.dir / "frames"
        d.mkdir(exist_ok=True)
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in label)[:40]
        path = d / f"{self._frames:05d}-{safe}.png"
        if not cv2.imwrite(str(path), pixels):
            raise OSError(f"could not write frame {path}")
        return relative_ref(path)

    def write_run(self, run: ScenarioRun) -> str:
        path = self.dir / "run.json"
        path.write_text(run.to_json(), encoding="utf-8")
        return relative_ref(path)

    @property
    def log_ref(self) -> str:
        return relative_ref(self.dir / "log.jsonl")

    def close(self) -> None:
        if not self.closed:
            self._log.close()
            self.closed = True


class EvidenceStore:
    """Factory of per-run evidence directories under one root."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def for_run(self, validation_id: str, run_id: str) -> RunEvidence:
        return RunEvidence(self.root / validation_id / run_id)

    def runs(self, validation_id: str) -> list[Path]:
        d = self.root / validation_id
        return sorted(p / "run.json" for p in d.iterdir() if (p / "run.json").exists()) if d.is_dir() else []
