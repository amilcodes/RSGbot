"""Offline gate for Direct v2 (docs/DIRECT_V2.md section 5): chain saved Direct decision points through ONE
persistent v2 session, with the v2 system prompt, schema, delta packets and frames, and score the answers.

Each saved call (``commander/calls/NNN/request.json`` + ``image_0.jpg`` of a v1 Direct attempt) becomes one v2
turn: the STEP header, an EFFECTS line (from the v1 DIRECT block's newest action lines), the packet blocks
(all on the first turn, then only those whose text changed), SOUND (from the GAME_TEXT 'heard' lines), the
previous frame as a 320 px thumbnail, and image 0. ``probe`` in the call list inserts a memory turn: what the
model answered two steps earlier and what that frame showed at a cell. Measured per turn: latency, tokens
(uncached / cache read / cache write / output), context size, the actions and whether they parse and target the
trunk (``mine_at`` / ``clear_path_to`` rather than ``gather``). Offline only: no game input.

    .venv/bin/python -m rsg.commander.direct2_replay ATTEMPT_DIR --calls 026,027,028,probe,033 --out OUT [--effort medium]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
from pathlib import Path
from typing import Any

from .direct2_actions import DIRECT2_SYSTEM, direct2_wire_schema, parse_direct2

DROP_BLOCKS = {"DIRECT", "TRIGGER", "GAME_TEXT"}


def _jpeg_b64(path: Path, width: int) -> str:
    import cv2

    from .packet import encode_bgr, prepare_frame

    img = cv2.imread(str(path), cv2.IMREAD_COLOR)
    px = prepare_frame(img, width)
    enc = encode_bgr(px, quality=80) if px is not None else None
    if enc is None:
        raise RuntimeError(f"cannot read {path}")
    return enc.data_b64


def _image(path: Path, width: int) -> dict[str, Any]:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": _jpeg_b64(path, width)}}


def _effects(direct: str, seen: set[str]) -> list[str]:
    out = []
    for ln in direct.splitlines():
        ln = ln.strip()
        if re.match(r"^#\d+ ", ln) and ln not in seen:
            seen.add(ln)
            out.append(ln)
    return out[-3:]


def _sound(game_text: str) -> str:
    rows = [ln.split(":", 1)[1].strip() for ln in game_text.splitlines() if ln.startswith("heard")]
    return " | ".join(rows) if rows else "nothing heard since the last step"


def build_turns(att: Path, calls: list[str]) -> list[dict[str, Any]]:
    """The v2 turns for ``calls`` (call numbers as in commander/calls, or 'probe')."""
    turns: list[dict[str, Any]] = []
    sent: dict[str, str] = {}
    seen: set[str] = set()
    prev_img: Path | None = None
    step_calls: list[str] = []
    for i, c in enumerate(calls):
        if c == "probe":
            if len(step_calls) < 2:
                raise ValueError("probe needs two earlier steps")
            two_ago = step_calls[-2]
            text = (
                "MEMORY CHECK (nothing runs; answer this step normally with actions = one wait_ticks ticks=1). "
                f"In `observation`, write (a) the actions you chose two steps ago (the step that showed call {two_ago}) exactly as you wrote them, and "
                "(b) what was at cell e1 and at cell c3 of THAT step's image 0. In `reasoning`, say whether you are reading this from the conversation above or guessing."
            )
            turns.append({"call": "probe", "two_ago": two_ago, "content": [{"type": "text", "text": text}]})
            continue
        d = att / "commander" / "calls" / c
        req = json.loads((d / "request.json").read_text())
        blocks = [b for b in req["blocks"] if b["name"] not in DROP_BLOCKS]
        by = {b["name"]: b["text"] for b in req["blocks"]}
        trig = by.get("TRIGGER", "next")
        full = not sent
        parts = []
        same = []
        for b in blocks:
            if full or sent.get(b["name"]) != b["text"]:
                parts.append(f"## {b['name']}\n{b['text']}")
                sent[b["name"]] = b["text"]
            else:
                same.append(b["name"])
        if same:
            parts.append("unchanged since your last step: " + ", ".join(same))
        eff = _effects(by.get("DIRECT", ""), seen)
        n = len(step_calls) + 1
        gap = ""
        if step_calls and int(c) != int(step_calls[-1]) + 1:
            gap = f" (replay: saved steps {int(step_calls[-1]) + 1:03d}-{int(c) - 1:03d} are not replayed; the EFFECTS and packet below are as recorded)"
        head = f"STEP {n} (saved call {c}){gap} | trigger {trig[:200]}"
        body = "\n\n".join([
            head,
            ("EFFECTS of your last actions (measured by code):\n" + "\n".join(f"  {e}" for e in eff)) if eff else "EFFECTS: (first step)",
            ("CURRENT PACKET (full):\n" if full else "PACKET (changed blocks):\n") + "\n\n".join(parts),
            "SOUND: " + _sound(by.get("GAME_TEXT", "")),
        ])
        content: list[dict[str, Any]] = [{"type": "text", "text": body}]
        if prev_img is not None:
            content.append({"type": "text", "text": "previous frame (the step before), 320 px"})
            content.append(_image(prev_img, 320))
        label = (req.get("images") or [{}])[0].get("label") or "image 0: the current frame"
        content.append({"type": "text", "text": label})
        content.append(_image(d / "image_0.jpg", 1280))
        turns.append({"call": c, "content": content, "v1_answer": json.loads((d / "response.json").read_text()).get("text")})
        prev_img = d / "image_0.jpg"
        step_calls.append(c)
    return turns


def score(ans: Any) -> dict[str, Any]:
    acts = [a.do for a in ans.actions]
    return {"valid": ans.ok, "errors": ans.errors[:4], "actions": [a.text() for a in ans.actions], "targets_block": any(a in ("mine_at", "clear_path_to") for a in acts), "uses_gather": "gather" in acts}


async def replay(att: Path, calls: list[str], out: Path, *, effort: str = "medium", model: str = "claude-fable-5-1", timeout_s: float = 180.0) -> dict[str, Any]:
    from rsg.core.config import Settings
    from rsg.llm.claude_session import ClaudeSessionProvider

    out.mkdir(parents=True, exist_ok=True)
    settings = Settings.load()
    prov = ClaudeSessionProvider.from_settings(settings, None, model=model, effort=effort)
    turns = build_turns(att, calls)
    sess = await prov.open(DIRECT2_SYSTEM, direct2_wire_schema(), name="replay")
    rows = []
    try:
        for t in turns:
            r = await sess.turn(t["content"], timeout_s=timeout_s)
            ans = parse_direct2(r.structured) if r.structured is not None else None
            u = r.usage
            row = {
                "call": t["call"], "ok": r.ok, "error": r.error, "detail": r.detail[:200], "latency_s": round(r.latency_s, 1), "api_ms": r.api_ms,
                "uncached_in": u.input_tokens, "cache_read": u.cache_read_tokens, "cache_write": u.cache_write_tokens, "out": u.output_tokens,
                "context_tokens": r.context_tokens, "images": sum(1 for b in t["content"] if b.get("type") == "image"),
                "answer": r.structured, **(score(ans) if ans is not None else {}),
            }
            if "two_ago" in t:
                prev = next((x for x in rows if x["call"] == t["two_ago"]), None)
                row["two_ago_actions"] = prev.get("actions") if prev else None
            if t.get("v1_answer"):
                row["v1_answer"] = t["v1_answer"][:400]
            rows.append(row)
            print(json.dumps({k: v for k, v in row.items() if k not in ("answer", "v1_answer")}), flush=True)
    finally:
        await sess.close()
    lat = [r["latency_s"] for r in rows if r["ok"]]
    report = {
        "attempt": str(att), "calls": calls, "model": model, "effort": effort, "connect_s": round(sess.connect_s or 0.0, 2),
        "latency_p50_s": statistics.median(lat) if lat else None, "latency_max_s": max(lat) if lat else None,
        "tokens_per_step": {k: round(statistics.mean([r[k] for r in rows if r["ok"]])) for k in ("uncached_in", "cache_read", "cache_write", "out")} if lat else None,
        "rows": rows,
    }
    (out / f"direct2_replay_{effort}.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m rsg.commander.direct2_replay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("attempt")
    ap.add_argument("--calls", default="026,027,028,probe,033")
    ap.add_argument("--out", required=True)
    ap.add_argument("--effort", default="medium", choices=["low", "medium", "high"])
    ap.add_argument("--model", default="claude-fable-5-1")
    a = ap.parse_args(argv)
    rep = asyncio.run(replay(Path(a.attempt), [c.strip() for c in a.calls.split(",") if c.strip()], Path(a.out), effort=a.effort, model=a.model))
    print(json.dumps({k: v for k, v in rep.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
