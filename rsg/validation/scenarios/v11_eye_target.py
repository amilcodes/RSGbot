"""V11 eye target and sink rule (``eye.target_chunk_offset``, ``eye.sink_distance_blocks``).

Procedure (RCON + bot): 1.16.1's ``/locate stronghold`` and the eye of ender call the same
generator method (``locateStructure(STRONGHOLD, pos, 100, false)``), so ``locate`` positioned at
the throw point gives the eye's target exactly. From throw points at ``distances`` (and
``bearings`` around the target) the bot throws an eye; its flight is tracked by its ``Pos``
until it pops. Rising/sinking is read from the track; sinking eyes must end within a block or so
of the located target, which cross-checks that the eye really flies to it.

Sample keys follow the rsg-practice ``eye_target`` experiment: measured ``target_chunk_offset,
horizontal_distance_at_throw, rose, sank, outcome, end_pos``.

Pass criterion: the target within 1 block of chunk-relative (8, 8) over 20 throws, and the sink
distance recorded. In 1.16.1 ``/locate`` returns ``(chunk << 4) + 8`` by construction, so the
located offset alone proves nothing about the eye: the offset is validated only when at least
``MIN_SINKING_CONFIRMATIONS`` sinking eyes ended within ``END_TOLERANCE_BLOCKS`` of the located
target (the eye really flies there), is conflicting when any sinking eye ended farther away,
and inconclusive with too few sinking throws. The sink distance is validated only when the
recorded value lies between the farthest sinking and the nearest rising throw.
"""

from __future__ import annotations

import math
from typing import Any, ClassVar, Mapping, Sequence

from rsg.core.knowledge import FactBase
from rsg.core.units import Dimension

from .. import commands as C
from ..driver import DriverCapability
from ..errors import ReplyParseError
from ..results import FactDecision, ScenarioRun, ScenarioVerdict
from . import _common as K
from .base import FactScenario, ScenarioContext

RISE_SINK_BLOCKS = 0.5
"""Vertical change that counts as rising or sinking (filters the eye's bobbing)."""

END_TOLERANCE_BLOCKS = 1.5
"""A sinking eye must end this close (horizontally) to the located target to confirm it."""

MIN_SINKING_CONFIRMATIONS = 5
"""Sinking throws needed before the located offset is accepted as the eye's target."""


class Scenario(FactScenario):
    validation_id: ClassVar[str] = "V11"
    requires = frozenset({DriverCapability.COMMANDS, DriverCapability.PLAYER_STATE, DriverCapability.BODY_ACTIONS, DriverCapability.GROUND_TRUTH})
    sample_target: ClassVar[int | None] = 20
    default_params: ClassVar[Mapping[str, Any]] = {"distances": [4, 8, 11, 12, 13, 16, 24, 64, 200, 1000], "bearings": 2, "track_ticks": 80, "poll_ticks": 2}
    procedure_summary = "throws from known offsets around a located stronghold; the eye is tracked by its position"

    async def procedure(self, ctx: ScenarioContext) -> None:
        lab = ctx.lab
        ow = Dimension.OVERWORLD
        await lab.set_difficulty("easy")
        await lab.prepare_subject()
        first = await lab.locate("stronghold", at=(0.0, 64.0, 0.0), dimension=ow)
        if first is None:
            raise lab.abort("no stronghold found from the origin")
        eye_sel = C.selector("@e", type="eye_of_ender", limit=1, sort="nearest")
        for d in ctx.p("distances"):
            for b in range(int(ctx.p("bearings"))):
                ang = 2 * math.pi * (b + 0.25) / max(1, int(ctx.p("bearings")))
                px, pz = first.x + float(d) * math.cos(ang), first.z + float(d) * math.sin(ang)
                await lab.cmd(C.spreadplayers(px, pz, lab.player, dimension=ow))
                pos = await lab.position()
                target = await lab.locate("stronghold", at=pos, dimension=ow)
                if target is None:
                    ctx.sample({"distance": d, "bearing": b}, {"reason": "locate failed at the throw point"}, "error")
                    continue
                await lab.give("ender_eye", 1)
                await lab.select_slot(0)
                await lab.cmd(C.replaceitem(lab.player, "hotbar.0", "ender_eye", 1))
                await lab.look(0.0, -10.0)
                await lab.use(1)
                track: list[tuple[float, float, float]] = []
                for _ in range(0, int(ctx.p("track_ticks")), int(ctx.p("poll_ticks"))):
                    await lab.wait_ticks(int(ctx.p("poll_ticks")))
                    try:
                        track.append(C.parse_entity_vec3(await lab.text(f"execute positioned {C.xyz(*pos)} run {C.data_get_entity(eye_sel, 'Pos')}")))
                    except ReplyParseError:
                        break
                hd = math.hypot(target.x - pos[0], target.z - pos[2])
                measured: dict[str, Any] = {
                    "throw_pos": list(pos), "target": [target.x, target.z],
                    "target_chunk_offset": [target.x & 15, target.z & 15],
                    "horizontal_distance_at_throw": round(hd, 6),  # the sink boundary sits at a whole distance: keep precision
                }
                if not track:
                    ctx.sample({"distance": d, "bearing": b}, {**measured, "reason": "no eye entity was seen"}, "invalid")
                    continue
                y0 = pos[1] + ctx.fact_num("player.eye_height")
                ymax = max(p[1] for p in track)
                end = track[-1]
                measured.update({
                    "end_pos": list(end), "max_y": round(ymax, 2),
                    "rose": ymax > y0 + RISE_SINK_BLOCKS,
                    "sank": end[1] < y0 - RISE_SINK_BLOCKS and ymax <= y0 + RISE_SINK_BLOCKS,
                    "end_to_target": round(math.hypot(end[0] - target.x, end[2] - target.z), 2),
                })
                drops = await lab.count(C.selector("@e", type="item", distance="..3", nbt={"Item": {"id": "minecraft:ender_eye"}}))
                measured["outcome"] = "drop" if drops else "shatter"
                ctx.sample({"distance": d, "bearing": b}, measured)
                await lab.kill(C.selector("@e", type="item", nbt={"Item": {"id": "minecraft:ender_eye"}}))

    def evaluate(self, runs: Sequence[ScenarioRun], facts: FactBase) -> ScenarioVerdict:
        runs = self.own_runs(runs)
        need = self.sample_target or 0
        rows = [s for s in K.ok(runs) if isinstance(s.measured.get("target_chunk_offset"), (list, tuple))]
        verdicts = []
        offsets = {tuple(int(v) for v in s.measured["target_chunk_offset"]) for s in rows}
        fid = "eye.target_chunk_offset"
        rec = facts.get(fid).value
        within = None
        sinking_rows = [s for s in rows if s.measured.get("sank") is True and isinstance(s.measured.get("end_to_target"), (int, float))]
        ends = [float(s.measured["end_to_target"]) for s in sinking_rows]
        off_target = [e for e in ends if e > END_TOLERANCE_BLOCKS]
        if len(rows) < need:
            verdicts.append(self.inconclusive(fid, f"{len(rows)} throws < {need}", n=len(rows)))
        elif len(offsets) != 1:
            verdicts.append(self.refute(facts, fid, f"targets at several chunk offsets {sorted(offsets)}", n=len(rows)))
        elif off_target:
            verdicts.append(self.refute(facts, fid, f"{len(off_target)} of {len(ends)} sinking eyes ended more than {END_TOLERANCE_BLOCKS} blocks from the located target (up to {max(off_target):.1f})", n=len(ends)))
        elif len(ends) < MIN_SINKING_CONFIRMATIONS:
            verdicts.append(self.inconclusive(fid, f"{len(ends)} sinking throws < {MIN_SINKING_CONFIRMATIONS}: /locate alone returns the chunk centre by construction", n=len(ends)))
        else:
            off = list(next(iter(offsets)))
            within = isinstance(rec, list) and all(abs(off[i] - int(rec[i])) <= 1 for i in range(2))
            verdicts.append(self.decide(
                fid, FactDecision.VALIDATED,
                f"every target at chunk-relative {off} over {len(rows)} throws; {len(ends)} sinking eyes ended within {END_TOLERANCE_BLOCKS} blocks of it",
                value=off, n=len(rows), agrees=within,
            ))
        sank = [float(s.measured["horizontal_distance_at_throw"]) for s in rows if s.measured.get("sank") is True and isinstance(s.measured.get("horizontal_distance_at_throw"), (int, float))]
        rose = [float(s.measured["horizontal_distance_at_throw"]) for s in rows if s.measured.get("rose") is True and isinstance(s.measured.get("horizontal_distance_at_throw"), (int, float))]
        fid = "eye.sink_distance_blocks"
        srec = float(facts.get(fid).value)
        details: dict[str, Any] = {"offsets": sorted(offsets), "max_sinking_distance": max(sank) if sank else None, "min_rising_distance": min(rose) if rose else None}
        if len(rows) < need or not sank or not rose:
            verdicts.append(self.inconclusive(fid, "need throws that both sink and rise", n=len(sank) + len(rose)))
        elif max(sank) >= min(rose):
            verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"sinking and rising throws overlap ({max(sank)} >= {min(rose)})", value=None, n=len(sank) + len(rose)))
        elif max(sank) <= srec < min(rose):
            verdicts.append(self.decide(fid, FactDecision.VALIDATED, f"eyes sink up to {max(sank)} and rise from {min(rose)} blocks", value=facts.get(fid).value, n=len(sank) + len(rose), agrees=True))
        else:
            verdicts.append(self.decide(fid, FactDecision.CONFLICTING, f"boundary in [{max(sank)}, {min(rose)}) excludes the recorded {srec:g}", value=None, n=len(sank) + len(rose), agrees=False))
        details["sinking_end_to_target"] = ends
        passed = None if len(rows) < need else bool(within)
        return self.verdict(runs, verdicts, passed=passed, details=details)
