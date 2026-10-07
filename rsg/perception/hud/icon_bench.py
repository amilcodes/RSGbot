"""Offline icon bench: per-item slot-read accuracy, from the user's client jar and from real game frames.

Two sources, one scoring:

* **synthetic**: every vocabulary item rendered from the jar's own textures and models the way
  the 1.16.1 client draws it (:func:`~rsg.perception.hud.synth.render_hud` for the hotbar over
  world scenes, :func:`~rsg.perception.gui.synth.render_container` for the inventory screen,
  with the hover highlight left on one slot and the mouse parked), at several GUI scales, with stack counts and, for
  damageable items, durability bars from full down to the spent (black-only) bar. The renderer
  and the reader share the block model, so this measures vocabulary, flat-icon, count and
  overlay coverage; real frames measure the rest.
* **real**: game frames (practice-mod captures; never Mojang assets in the repo) named in a labels
  file, read through the same factory the live body uses
  (:func:`~rsg.perception.hud.factory.hud_gui_context_from_settings`). The labels name what
  each scored slot holds; unlisted slots are not scored. ``"half_res": true`` marks a 0.5x
  evidence frame: it is upscaled 2x (exact centre samples at an odd GUI scale), and only flat
  icons are labelled on it (3-D block icons are blurred by the downscale).

Each read is one of: ``ok`` (item and count right), ``unknown`` (UNKNOWN: fail-closed),
``empty`` (an item read as an empty slot) or ``wrong`` (another item or count: the dangerous
outcome). Run::

    python -m rsg.perception.hud.icon_bench --jar CLIENT.jar [--frames ROOT --labels LABELS.json] [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np

from rsg.core.items import SlotReading, SlotState
from rsg.core.observation import Frame, ScreenType

from .icons import IconLibrary, ItemSpec, damageable, default_vocabulary

OUTCOMES = ("ok", "unknown", "empty", "wrong")
SCALES = (2, 3, 4)
SCENES = ("gradient", "dark", "bright")
COUNTS = (1, 7, 16, 64)
DURABILITY = (None, 0.9, 0.5, 0.2, 0.05, 0.0)  # remaining fraction; 0.0 draws the spent (black-only) bar
INVENTORY_SLOTS = tuple(range(9, 45))  # main 9..35, hotbar 36..44 of the inventory screen


@dataclass
class Tally:
    n: int = 0
    ok: int = 0
    unknown: int = 0
    empty: int = 0
    wrong: int = 0
    examples: list[str] = field(default_factory=list)

    def add(self, outcome: str, note: str = "") -> None:
        self.n += 1
        setattr(self, outcome, getattr(self, outcome) + 1)
        if outcome != "ok" and note and len(self.examples) < 4:
            self.examples.append(note)

    @property
    def accuracy(self) -> float:
        return self.ok / self.n if self.n else 0.0


@dataclass
class BenchReport:
    """``tallies[source][item]``; ``source`` is ``synthetic`` or ``real``."""

    tallies: dict[str, dict[str, Tally]] = field(default_factory=lambda: defaultdict(lambda: defaultdict(Tally)))
    notes: list[str] = field(default_factory=list)

    def add(self, source: str, item: str, outcome: str, note: str = "") -> None:
        self.tallies[source][item].add(outcome, note)

    def total(self, source: str) -> Tally:
        t = Tally()
        for x in self.tallies.get(source, {}).values():
            t.n += x.n
            t.ok += x.ok
            t.unknown += x.unknown
            t.empty += x.empty
            t.wrong += x.wrong
        return t

    def failing(self, source: str, below: float = 1.0) -> dict[str, Tally]:
        return {k: v for k, v in sorted(self.tallies.get(source, {}).items()) if v.accuracy < below}

    def to_json(self) -> dict[str, Any]:
        return {
            src: {item: {"n": t.n, "ok": t.ok, "unknown": t.unknown, "empty": t.empty, "wrong": t.wrong, "accuracy": round(t.accuracy, 4), "examples": t.examples} for item, t in sorted(items.items())}
            for src, items in self.tallies.items()
        } | {"notes": self.notes}

    def table(self) -> str:
        lines = []
        for src in sorted(self.tallies):
            tot = self.total(src)
            lines.append(f"[{src}] {tot.ok}/{tot.n} ok ({tot.accuracy:.1%}), unknown {tot.unknown}, empty {tot.empty}, wrong {tot.wrong}")
            lines.append(f"  {'item':38s} {'n':>5s} {'ok%':>7s} {'unk':>5s} {'empty':>5s} {'wrong':>5s}")
            for item, t in sorted(self.tallies[src].items(), key=lambda kv: (kv[1].accuracy, kv[0])):
                lines.append(f"  {item:38s} {t.n:5d} {t.accuracy:7.1%} {t.unknown:5d} {t.empty:5d} {t.wrong:5d}" + (f"  e.g. {t.examples[0]}" if t.examples else ""))
        lines += [f"note: {n}" for n in self.notes]
        return "\n".join(lines)


MIN_CONFIDENCE = 0.6
"""A reading below this confidence is scored ``unknown``: the world model's ``min_slot_confidence``
drops it (an EMPTY read behind the translucent hotbar over a dark scene is capped at 0.5)."""


def score(want: tuple[str, int] | None, got: SlotReading, min_confidence: float = MIN_CONFIDENCE) -> str:
    """Outcome of one read against the label ``(item, count)`` (None: the slot is empty)."""
    if got.state is SlotState.UNKNOWN or got.confidence < min_confidence:
        return "unknown"
    if want is None:
        return "ok" if got.state is SlotState.EMPTY else "wrong"
    if got.state is SlotState.EMPTY or got.stack is None:
        return "empty"
    return "ok" if (got.stack.item, got.stack.count) == want else "wrong"


def _describe(got: SlotReading) -> str:
    if got.stack is None:
        return got.state.value
    return f"{got.stack.item.removeprefix('minecraft:')}x{got.stack.count}"


# -- synthetic ------------------------------------------------------------------------------------------------------------


def _conditions(item: str, k: int) -> tuple[int, float | None]:
    """(count, durability) of the ``k``-th rendering of ``item``: damageable items cycle durability, others counts."""
    if damageable(item):
        return 1, DURABILITY[k % len(DURABILITY)]
    return COUNTS[k % len(COUNTS)], None


def synthetic_bench(textures: Any, *, vocabulary: Sequence[ItemSpec] | None = None, scales: Iterable[int] = SCALES,
                    scenes: Iterable[str] = SCENES, report: BenchReport | None = None, inventory: bool = True) -> BenchReport:
    """Render every vocabulary item from ``textures`` (a jar texture source) and read it back."""
    from ..gui import synth as gs
    from ..gui.screen import ScreenReader
    GUI = gs.GUI
    from ..overlay.synth import scene
    from ..text import BitmapFont, LangLexicon
    from .context import HudGuiContext
    from .reader import HudReader
    from .synth import HudScene, render_hud, scaled_size

    rep = report or BenchReport()
    vocab = [s for s in (vocabulary if vocabulary is not None else default_vocabulary()) if s.variant is None]
    lib = IconLibrary.from_textures(textures, vocab)
    if hasattr(textures, "assets"):  # the user's jar
        font, lang = BitmapFont.from_assets(textures.assets), textures.assets.lang()
    else:  # the synthetic texture source of the offline tests
        font, lang = textures.font(), textures.lang()
    ctx = HudGuiContext(font, textures, lexicon=LangLexicon(lang), library=lib)
    items = [s.item for s in vocab if lib.get(s.item) is not None]
    rep.notes.append(f"synthetic: {len(items)} of {len(vocab)} vocabulary items have a jar-derived template ({sorted(s.item for s in vocab if lib.get(s.item) is None)} need a captured one); "
                     f"readings below confidence {MIN_CONFIDENCE} score as unknown")
    scales, scenes = list(scales), list(scenes)
    hud = HudReader(ctx)
    frame_id = 0
    for scale in scales:
        for si, kind in enumerate(scenes):
            for rnd in range(len(DURABILITY)):  # every item gets every count / durability condition once per scale and scene
                for k in range(0, len(items), 8):  # 8 items and one empty slot per hotbar
                    chunk = items[k : k + 8]
                    conds = [_conditions(n, rnd + i) for i, n in enumerate(chunk)]
                    gap = (k // 8 + rnd) % 9
                    slots: list[tuple[str, int, float | None] | None] = [(n, c, d) for n, (c, d) in zip(chunk, conds)]
                    slots.insert(gap, None)
                    slots += [None] * (9 - len(slots))
                    sc = HudScene(hotbar=[(t[0], t[1]) if t else None for t in slots], selected=(k // 8 + 2 * rnd) % 9,
                                  durability={i: t[2] for i, t in enumerate(slots) if t is not None and t[2] is not None})
                    px = scene(1920, 1080, seed=frame_id, kind=kind)
                    render_hud(px, textures, lib, sc, scale, font=font)
                    frame_id += 1
                    p = hud.read(Frame(frame_id=frame_id, pixels=px, wall=0.0, gui_scale=scale))
                    for i, t in enumerate(slots):
                        got = p.hotbar[i].reading if len(p.hotbar) == 9 else SlotReading.unknown()
                        if t is None:
                            rep.add("synthetic", "(empty slot)", score(None, got), f"hotbar s{scale} {kind} -> {_describe(got)}")
                            continue
                        n, c, d = t
                        rep.add("synthetic", n, score((n, c), got), f"hotbar s{scale} {kind} x{c}{'' if d is None else f' dur {d}'} -> {_describe(got)}")
        if not inventory:
            continue
        reader = ScreenReader(ctx)
        layout = GUI.container(ScreenType.INVENTORY)
        assert layout is not None
        for rnd in range(len(DURABILITY)):
            per = len(INVENTORY_SLOTS) - 3  # three empty slots per screen
            for k in range(0, len(items), per):
                chunk = items[k : k + per]
                conds = [_conditions(n, rnd + i) for i, n in enumerate(chunk)]
                contents = {sid: (n, c) for sid, n, (c, _) in zip(INVENTORY_SLOTS, chunk, conds)}
                dur = {sid: d for sid, (_, d) in zip(INVENTORY_SLOTS, conds) if d is not None}
                hovered = INVENTORY_SLOTS[(k + rnd * 7) % len(chunk)]
                px = scene(1920, 1080, seed=frame_id, kind=scenes[rnd % len(scenes)])
                sw, sh = scaled_size(px.shape[1], px.shape[0], scale)
                ox, oy = GUI.container_origins(layout, sw, sh)["centred"]
                sl = layout.slot(hovered)
                assert sl is not None
                mx, my = ox + sl.x + 8, oy + sl.y + 8
                gs.render_container(px, textures, lib, font, lang, ScreenType.INVENTORY, scale, contents, durability=dur, hovered=hovered, cursor=(None, (mx, my)))
                frame_id += 1
                # the pixel body parks the mouse on ``screen.neutral`` after container clicks, so no cursor
                # position is published; the highlight left on one slot (a park that did not happen) is
                # read under both hover hypotheses
                fr = Frame(frame_id=frame_id, pixels=px, wall=0.0, gui_scale=scale)
                st = reader.read(fr).to_state()
                for sid in INVENTORY_SLOTS[len(chunk):]:
                    got = st.slots.get(sid, SlotReading.unknown()) if st.screen is ScreenType.INVENTORY else SlotReading.unknown()
                    rep.add("synthetic", "(empty slot)", score(None, got), f"inventory s{scale} -> {_describe(got)}")
                for sid, n, (c, d) in zip(INVENTORY_SLOTS, chunk, conds):
                    got = st.slots.get(sid, SlotReading.unknown()) if st.screen is ScreenType.INVENTORY else SlotReading.unknown()
                    out = score((n, c), got)
                    rep.add("synthetic", n, out, f"inventory s{scale}{' hover' if sid == hovered else ''} x{c}{'' if d is None else f' dur {d}'} -> {_describe(got)}")
    return rep


# -- real frames ----------------------------------------------------------------------------------------------------------


def _label(v: Any) -> tuple[str, int] | None:
    """``"name"`` / ``"name:count"`` / None -> (item id, count) or None (empty)."""
    if v is None:
        return None
    name, _, n = str(v).removeprefix("minecraft:").partition(":")
    return f"minecraft:{name}", int(n) if n else 1


def load_labels(path: Path | str) -> list[dict[str, Any]]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return list(data["frames"])


def real_bench(root: Path | str, labels: Sequence[dict[str, Any]], settings: Any, *, facts: Any = None, report: BenchReport | None = None) -> BenchReport:
    """Read every labelled frame under ``root`` through the live factory and score the labelled slots."""
    import cv2

    from rsg.core.stamp import Stamp

    from ..gui.source import ScreenSource
    from ..overlay.geometry import GeometryState
    from .factory import hud_gui_context_from_settings
    from .source import HudSource

    rep = report or BenchReport()
    root = Path(root)
    missing = 0
    for i, entry in enumerate(labels):
        p = root / entry["path"]
        if not p.is_file():
            missing += 1
            continue
        px = cv2.imread(str(p))
        if entry.get("half_res"):
            px = cv2.resize(px, (px.shape[1] * 2, px.shape[0] * 2), interpolation=cv2.INTER_NEAREST)
        ctx = hud_gui_context_from_settings(settings, facts=facts, geometry=GeometryState())  # cold, as after a restart
        fr = Frame(frame_id=i + 1, pixels=px, wall=0.0)
        stamp = Stamp(tick=0, wall=0.0, frame_id=i + 1)
        tag = f"{entry['path']}{' (half-res x2)' if entry.get('half_res') else ''}"
        if "hotbar" in entry:
            h = HudSource(ctx).read_frame(fr, stamp).value
            for slot, v in enumerate(entry["hotbar"]):
                if v == "skip":
                    continue
                want = _label(v)
                got = h.hotbar[slot] if h is not None and len(h.hotbar) == 9 else SlotReading.unknown()
                rep.add("real", want[0] if want is not None else "(empty slot)", score(want, got), f"{tag} hotbar[{slot}] -> {_describe(got)} ({got.confidence:.2f})")
        if "screen" in entry:
            st = ScreenSource(ctx).read_frame(fr, stamp).value
            for sid, v in entry["screen"].items():
                want = _label(v)
                got = st.slots.get(int(sid), SlotReading.unknown()) if st is not None else SlotReading.unknown()
                key = want[0] if want is not None else "(empty slot)"
                rep.add("real", key, score(want, got), f"{tag} slot {sid} -> {_describe(got)} ({got.confidence:.2f})")
    if missing:
        rep.notes.append(f"real: {missing} of {len(labels)} labelled frames not found under {root}")
    return rep


# -- CLI ------------------------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--jar", default=os.environ.get("RSG__PATHS__CLIENT_JAR_PATH"), help="the user's own 1.16.1 client jar")
    ap.add_argument("--frames", help="root directory of the labelled real frames")
    ap.add_argument("--labels", default=str(Path(__file__).resolve().parents[3] / "data" / "perception" / "icon_bench_labels.json"))
    ap.add_argument("--scales", default=",".join(map(str, SCALES)))
    ap.add_argument("--no-synthetic", action="store_true")
    ap.add_argument("--json", help="write the per-item report here")
    a = ap.parse_args(argv)
    if not a.jar:
        ap.error("--jar (or RSG__PATHS__CLIENT_JAR_PATH) is required")
    os.environ["RSG__PATHS__CLIENT_JAR_PATH"] = a.jar
    os.environ.setdefault("RSG__CLIENT__GUI_SCALE", "0")  # real frames: the GUI scale is measured, not configured
    from rsg.core.config import Settings
    from rsg.core.knowledge import FactBase

    from .icons import vocabulary_from_facts
    from .textures import require_jar_textures

    facts = FactBase.load_core()
    rep = BenchReport()
    if not a.no_synthetic:
        synthetic_bench(require_jar_textures(a.jar), vocabulary=vocabulary_from_facts(facts), scales=[int(s) for s in a.scales.split(",")], report=rep)
    if a.frames:
        real_bench(a.frames, load_labels(a.labels), Settings.load(env=os.environ), facts=facts, report=rep)
    print(rep.table())
    if a.json:
        Path(a.json).write_text(json.dumps(rep.to_json(), indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
