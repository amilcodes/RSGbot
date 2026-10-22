"""Live action-mix bench: the game ticks each body action costs through the whole live stack, lockstep on or off.

A scripted Direct v2 pilot (no model calls; vision off) plays one action per decision from a fixed list on a
practice instance already in a world (segment FULL_rsg_lives: the 'continue' setup, nothing teleported), then
idles until the IGT budget ends the attempt. The attempt folder's commander.jsonl carries each action's measured
IGT (the same numbers as the 2026-10-18 time-leak analysis).

    PYTHONPATH=. .venv/bin/python scripts/bench_action_mix.py --instance 1 --lockstep on|off
    PYTHONPATH=. .venv/bin/python scripts/bench_action_mix.py --report <attempt dir> [<attempt dir> ...]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import statistics
import sys
from pathlib import Path
from typing import Any

MIX = [
    ("scan", "views=8 pitch=10"),
    ("look", "dyaw=90 dpitch=0"),
    ("look_at", "target=bearing:0"),
    ("move", "keys=forward ticks=20"),
    ("wait_ticks", "ticks=5"),
    ("use", "ticks=1"),
    ("attack", "ticks=1"),
    ("hotbar", "slot=2"),
    ("hit", "n=3 gap=12"),
    ("move", "keys=forward,sprint ticks=40"),
    ("inventory", "action=open"),
    ("click_slot", "slot=36"),
    ("click_slot", "slot=36"),
    ("inventory", "action=close"),
    ("hotbar", "slot=1"),
    ("look", "dyaw=-90 dpitch=20"),
    ("wait_ticks", "ticks=20"),
    ("move", "keys=back ticks=20"),
]
TAIL = ("wait_ticks", "ticks=40")
MIXES = {
    "all": MIX,
    # walking checked against the oracle's positions: away from whatever is ahead, then each direction
    # BENCH_fight_<mob> segments build the arena: the sword is in hand, the mob ahead under the crosshair
    "fight": [("fight", "style=shield ticks=400")],
    "walk": [("look", "dyaw=180 dpitch=0"), ("move", "keys=forward ticks=20"), ("move", "keys=back ticks=20"), ("move", "keys=left ticks=10"),
             ("move", "keys=right ticks=10"), ("move", "keys=forward,sprint ticks=30"), ("wait_ticks", "ticks=5")],
    # the forward look-ahead over natural terrain: 60 walks on spread bearings (RSG_PROBE_TRACE records each probe;
    # scripts/probe_truth.py scores them against the blocks)
    "probe": [x for i in range(60) for x in (("look_at", f"target=bearing:{(i * 137) % 360 - 180}"), ("move", "keys=forward ticks=40"))],
    # pie-ray on a Nether start (segment S3_nether_find: its scenario records the true bastion / fortress as anchors):
    # a scan, a 24-block tunnel west for a second viewpoint (a walk was blocked by the terrain), and a scan that crosses
    # the two bearings
    "pie": [("pie_scan", "directions=8"), ("look_at", "target=bearing:90"), ("tunnel", "n=24"), ("pie_scan", "directions=8")],
    # one scan where the player stands (a bench world with the player boxed in at a chosen spot: two runs from two
    # spots give two bearings to cross offline)
    "pie1": [("pie_scan", "directions=8")],
    "pie3": [("pie_scan", "directions=8")] * 3,  # repeatability at one spot
}


SEEN: dict = {}  # the poller's latest oracle view: "mob" (pos), "player" (pos, yaw, pitch)


def _aim_then_fight(script: Any, sess: Any, content: Any) -> dict:
    """The scripted pilot points at the mob like a model would (a skeleton walks off its summon spot before the first
    decision): absolute bearing and a pitch change onto its chest, from the oracle, then fight."""
    import math

    acts = []
    mob, pl = SEEN.get("mob"), SEEN.get("player")
    if mob and pl:
        dx, dz = mob[0] - pl["pos"][0], mob[2] - pl["pos"][2]
        dy = (mob[1] + 1.2) - (pl["pos"][1] + 1.62)
        yaw = math.degrees(math.atan2(-dx, dz))
        pitch = -math.degrees(math.atan2(dy, math.hypot(dx, dz)))
        acts += [{"do": "look_at", "args": f"target=bearing:{yaw:.1f}", "why": "bench aim"},
                 {"do": "look", "args": f"dyaw=0 dpitch={pitch - pl['pitch']:.1f}", "why": "bench aim"}]
    acts.append({"do": "fight", "args": "style=shield ticks=400", "why": "bench"})
    return {"observation": "bench", "reasoning": "bench", "plan": "aim and fight", "actions": acts, "notes": None, "summary": None}


def answers(mix: list[tuple[str, str]] = MIX) -> list[dict]:
    if mix and mix[0][0] == "fight":
        return [_aim_then_fight, {"observation": "bench", "reasoning": "bench", "plan": "idle", "actions": [{"do": TAIL[0], "args": TAIL[1], "why": "end"}], "notes": None, "summary": None}]
    out = [{"observation": "bench", "reasoning": "bench", "plan": "action mix", "actions": [{"do": d, "args": a, "why": "bench"}], "notes": None, "summary": None} for d, a in mix]
    tail = TAIL  # after a fight bench's one fight: waits until the IGT budget (a 0-tick "no mob" fight never ends it)
    out.append({"observation": "bench", "reasoning": "bench", "plan": "idle", "actions": [{"do": tail[0], "args": tail[1], "why": "end"}], "notes": None, "summary": None})
    return out


async def _poll_mob(instance: int, mob: str, out: list, stop: "asyncio.Event") -> None:
    """The oracle's view of the fight (score only; the agent never sees it): the mob's and the player's health."""
    from rsg.core.ruleset import Channel, active_ruleset
    from rsg.practice import PracticeOracleClient
    from rsg.practice.instances import resolve_instance

    for _ in range(100):  # the run installs the ruleset as it starts
        rs = active_ruleset()
        if rs is not None:
            break
        await asyncio.sleep(0.1)
    c = PracticeOracleClient(rs.require(Channel.MINEFLAYER_STATE_FULL), config=resolve_instance(instance, None).client_config())
    await c.connect()
    try:
        while not stop.is_set():
            try:
                ents = await c.call("state.entities", {"radius": 40, "include_items": False})
                pl = await c.state_player(inventory=False)
                pl = pl if isinstance(pl, dict) else pl.model_dump()
                st = await c.call("state.world")
                mobs = [e for e in (ents.get("entities") or []) if e.get("type") == mob]
                alive = [e for e in mobs if (e.get("health") or 0) > 0]
                if alive:
                    SEEN["mob"] = alive[0].get("pos")
                SEEN["player"] = {"pos": pl.get("pos"), "yaw": pl.get("yaw") or 0.0, "pitch": pl.get("pitch") or 0.0}
                out.append({"server_tick": (st.get("world") or st).get("server_tick") if isinstance(st, dict) else None, "mob_health": [e.get("health") for e in mobs], "player_health": pl.get("health")})
            except Exception as exc:  # noqa: BLE001
                out.append({"error": str(exc)[:120]})
            await asyncio.sleep(0.25)
    finally:
        await c.close()


def run(instance: int, lockstep: bool, igt_budget: float, mix: str = "all", segment: str = "FULL_rsg_lives", variant: int = 0) -> dict:
    os.environ.setdefault("RSG__VISION__ENABLED", "false")
    from rsg.commander.testing import FakeSessionScript, FixedCritic, FixedGlance, ScriptedCommander, fake_session_provider
    from rsg.live import __main__ as live_main
    from rsg.live import director as D
    from rsg.live.parallel import ARM_VARIANTS

    script = FakeSessionScript(answers(MIXES[mix]))
    v1 = ScriptedCommander([{"observation": "v1", "plan": "v1", "actions": [{"do": "wait_ticks", "args": "ticks=2", "why": "t"}], "notes": None, "escalate": False}])
    clients = {"direct2": fake_session_provider(script), "commander": v1, "escalation": v1, "critic": FixedCritic(), "critic_opus": FixedCritic(), "glance": FixedGlance()}
    orig = D.DirectorOptions

    def with_clients(**kw):  # run_one imports DirectorOptions at call time
        kw["commander_clients"] = clients
        return orig(**kw)

    D.DirectorOptions = with_clients  # type: ignore[assignment]
    cfg = {**ARM_VARIANTS["pure"], "provider": "scripted", "lockstep": lockstep}
    cfg["direct2"] = {**cfg["direct2"], "max_actions": 1} if "max_actions" in cfg["direct2"] else dict(cfg["direct2"])
    a = live_main.parser().parse_args(["run", segment, "--arbiter", "direct2", "--mode", "training", "--background", "--instance", str(instance),
                                       "--knowledge", "none", "--igt-budget", str(igt_budget), "--variant", str(variant), "--commander-config", json.dumps(cfg)])
    poll: list = []

    async def both() -> dict:
        stop = asyncio.Event()
        mob = "minecraft:" + segment.rsplit("_", 1)[-1] if segment.startswith("BENCH_fight_") else None
        task = asyncio.create_task(_poll_mob(instance, mob, poll, stop)) if mob else None
        try:
            return await live_main.run_one(a)
        finally:
            stop.set()
            if task is not None:
                await task

    try:
        out = asyncio.run(both())
    finally:
        D.DirectorOptions = orig  # type: ignore[assignment]
    if poll:
        out["fight_score"] = fight_score(poll)
        ev = out.get("evidence_dir")
        if ev:
            (Path(ev) / "fight_poll.json").write_text(json.dumps(poll))
    return out


def fight_score(poll: list) -> dict:
    """From the oracle polls: the mob's health over server ticks, the kill tick, the player's damage."""
    rows = [r for r in poll if "server_tick" in r and r.get("server_tick") is not None]
    if not rows:
        return {}
    alive = [r for r in rows if r["mob_health"]]
    t0 = alive[0]["server_tick"] if alive else rows[0]["server_tick"]
    hp0 = max(alive[0]["mob_health"]) if alive else None
    dead = next((r for r in rows if r["server_tick"] > t0 and (not r["mob_health"] or max(h or 0 for h in r["mob_health"]) <= 0)), None)
    low = min((min(h for h in r["mob_health"] if h is not None) for r in alive if any(h is not None for h in r["mob_health"])), default=None)
    ph = [r["player_health"] for r in rows if r.get("player_health") is not None]
    return {"mob_health_start": hp0, "mob_health_min": low, "killed_at_tick": None if dead is None else dead["server_tick"] - t0,
            "player_health_start": ph[0] if ph else None, "player_health_min": min(ph) if ph else None, "player_health_end": ph[-1] if ph else None}


def exact(d: str) -> None:
    """Exact ticks per action from the lockstep trace (RSG_LOCKSTEP_TRACE=1): the steps between each RUN and END."""
    rows = [json.loads(l) for l in open(Path(d) / "commander.jsonl")]
    tr = (json.loads((Path(d) / "summary.json").read_text()).get("lockstep") or {}).get("trace") or []
    runs, prev = [], 0.0
    for r in rows:  # every step between the previous action's end and this one's belongs to it (thinking is frozen)
        if r.get("kind") == "direct_action":
            runs.append((r["label"][:44], prev, r["t"]))
            prev = r["t"]
    per: dict[str, list[int]] = {}
    for lab, t0, t1 in runs:
        per.setdefault(lab, []).append(sum(n for n, _w, ts in tr if t0 < ts <= t1 + 0.05))
    print(f"== exact ticks per action (lockstep trace) {Path(d).name}")
    for lab, v in per.items():
        print(f"   {lab:44s} n={len(v):2d}  ticks {sorted(v)}")


def report(dirs: list[str]) -> None:
    for d in dirs:
        rows = [json.loads(l) for l in open(Path(d) / "commander.jsonl")]
        summ = json.loads((Path(d) / "summary.json").read_text()) if (Path(d) / "summary.json").exists() else {}
        print(f"== {Path(d).name}  lockstep={summ.get('lockstep')}")
        per: dict[str, list[float]] = {}
        for r in rows:
            if r.get("kind") != "direct_action":
                continue
            m = re.search(r"([\d.]+)s IGT", r.get("effects", ""))
            per.setdefault(r["label"][:44], []).append(float(m.group(1)) * 20 if m else 0.0)
        for lab, v in per.items():
            print(f"   {lab:44s} n={len(v):2d}  ticks median {statistics.median(v):6.1f}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance", type=int, default=1)
    ap.add_argument("--lockstep", choices=("on", "off"), default="on")
    ap.add_argument("--igt-budget", type=float, default=60.0)
    ap.add_argument("--report", nargs="*")
    ap.add_argument("--mix", choices=tuple(MIXES), default="all")
    ap.add_argument("--segment", default="FULL_rsg_lives")
    ap.add_argument("--variant", type=int, default=0, help="the segment scenario's variant (a different start spot)")
    x = ap.parse_args()
    if x.report:
        report(x.report)
        for d in x.report:
            if (json.loads((Path(d) / "summary.json").read_text()).get("lockstep") or {}).get("trace"):
                exact(d)
        sys.exit(0)
    out = run(x.instance, x.lockstep == "on", x.igt_budget, x.mix, x.segment, x.variant)
    print(json.dumps({k: out.get(k) for k in ("outcome", "detail", "igt_s", "rta_s", "evidence_dir", "lockstep", "fight_score")}, default=str))
