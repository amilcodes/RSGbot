"""``endgame.respawn_and_reenter``: after a death in the End, respawn at the stronghold bed,
restock from the spare-kit chest and go back through the End portal.

1. the death screen's Respawn button (``survival``'s :func:`respawn_if_dead`); a player who is
   alive in the Overworld (the supervisor resumed after a respawn) carries on from step 2, one
   alive in the End fails ``endgame.not_dead``;
2. the nearest accepted spare-kit chest within the restock radius is opened and emptied (a
   failed restock is noted, never fatal: the fight is retried with what is held);
3. walk back to the recorded portal room (``PORTAL_ROOM`` in the coordinate book; none fails
   ``endgame.no_portal_room``), stopping outside the lava margin;
4. read the frame ring; an unlit portal with one empty frame gets the last eye;
5. step over a frame into the portal; the End's F3 is the evidence.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from rsg.core.ledger import CoordKind
from rsg.core.outcome import Outcome
from rsg.core.skill import RiskClass
from rsg.core.units import Dimension, Vec3
from rsg.motor.context import F3
from rsg.skills.survival.chests import retrieve_from
from rsg.skills.survival.common import respawn_if_dead
from rsg.skills.survival.items import labels

from .base import EndgameRun, EndgameSkill, SkillFailure, endgame_spec
from .common import ENDER_EYE, inventory_counts, position
from .portal_room import _enter_portal, fill_frames, portal_active, read_ring, refresh_states
from .signals import entries, latest_entry

NAME_RESPAWN_REENTER = "endgame.respawn_and_reenter"


class RespawnParams(BaseModel):
    """``restock``: empty the nearest spare-kit chest on the way (default on)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    restock: bool = True


async def _restock(run: EndgameRun, pos: Vec3) -> dict[str, int]:
    """Empty the nearest accepted spare-kit chest in the Overworld within the restock radius."""
    chests = [e for e in entries(run.view, CoordKind.SPARE_KIT_CHEST, Dimension.OVERWORLD) if e.pos.horizontal_distance(pos) <= run.cfg.restock_radius_blocks]
    if not chests:
        run.note("no spare-kit chest recorded near the respawn point")
        return {}
    entry = min(chests, key=lambda c: c.pos.horizontal_distance(pos))
    try:
        taken = await retrieve_from(run, entry, None, reseal=False)
    except SkillFailure as f:
        if f.reason in ("core.death",):
            raise
        run.note(f"restock failed: {f.reason} ({f.detail})")
        return {}
    return labels(taken)


async def _walk_to_room(run: EndgameRun, room: Vec3) -> None:
    """Walk toward the portal room's centre; the lava under the portal stops the walk at the
    risk policy's margin, which is close enough to read the ring."""
    s, pos = await position(run)
    if pos.horizontal_distance(room) <= 6.0:
        return
    r = await run.m.move.walk_to(Vec3(room.x, pos.y, room.z), 4.0)
    run.keep(r)
    if not r.ok and r.reason not in ("motor.lava_ahead", "motor.drop_ahead", "motor.no_progress", "motor.blocked"):
        s, pos = await position(run)
        if pos.horizontal_distance(room) > 12.0:
            raise SkillFailure("endgame.travel_failed", f"walk to the portal room stopped: {r.reason}", partial=bool(run.evidence))


async def _respawn_and_reenter(run: EndgameRun, p: RespawnParams) -> Outcome:
    respawned = await respawn_if_dead(run)
    s, pos = await position(run)
    if s.dimension is not Dimension.OVERWORLD:
        if s.dimension is Dimension.END and not respawned:
            raise SkillFailure("endgame.not_dead", "alive in the End: nothing to re-enter")
        raise SkillFailure("endgame.wrong_dimension", f"respawned in {s.dimension.value if s.dimension else 'an unknown dimension'}")
    run.data["respawned"] = respawned
    view = await run.fresh_view()
    room_entry = latest_entry(view, CoordKind.PORTAL_ROOM, Dimension.OVERWORLD)
    if room_entry is None:
        raise SkillFailure("endgame.no_portal_room", "no portal room in the coordinate book", partial=bool(run.evidence))
    if p.restock:
        run.data["restocked"] = await _restock(run, pos)
    await _walk_to_room(run, room_entry.pos)
    c = room_entry.attrs.get("center")
    hint = (float(c[0]) + 0.5, float(c[2]) + 0.5) if isinstance(c, (list, tuple)) and len(c) == 3 else (room_entry.pos.x, room_entry.pos.z)
    ring = await read_ring(run, hint=hint)
    act = await portal_active(run, ring)
    if act is None:
        await refresh_states(run, ring)  # read_ring leaves every eye state unknown
        if ring.empty and (await inventory_counts(run)).get(ENDER_EYE, 0) > 0:
            await fill_frames(run, ring, leave=0)
            act = await portal_active(run, ring)
        if act is None:
            raise SkillFailure("endgame.portal_not_active", f"portal unlit ({ring.filled} frames read filled, {len(ring.unknown)} unread)", partial=bool(run.evidence))
    s = await _enter_portal(run, ring)
    run.add_evidence([s.f3_evidence("back in the End")])
    s2 = await run.snap(F3)
    return run.succeeded(f"respawned, restocked {run.data.get('restocked') or {}}, re-entered the End at {s2.position}")


RESPAWN_AND_REENTER = EndgameSkill(
    endgame_spec(
        NAME_RESPAWN_REENTER,
        "Respawn at the stronghold bed, restock from the spare chest, re-enter the End",
        RespawnParams,
        2400,
        9600,
        tags=('open_chest', 'lava_adjacent', 'melee', 'combat'),
        risk=RiskClass.MEDIUM,
        phases=("dragon",),
    ),
    _respawn_and_reenter,
)

__all__ = ["NAME_RESPAWN_REENTER", "RESPAWN_AND_REENTER", "RespawnParams"]
