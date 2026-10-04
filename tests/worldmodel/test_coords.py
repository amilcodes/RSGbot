"""Coordinate book: portals on dimension change, bed spawn from the respawn message,
eye throws, F3-anchored proposals, chest contents, world spawn."""

from rsg.core.events import RespawnPointSet
from rsg.core.ledger import CoordKind, EntryStatus
from rsg.core.observation import ChatKind, ChatLine, EyeBehaviour, EyeOutcome, EyeThrow, GameText, ReadingStatus, ScreenState, ScreenType
from rsg.core.provenance import Provenance
from rsg.core.stamp import Stamp
from rsg.core.units import BlockPos, Dimension, Facing, Vec3
from rsg.worldmodel import DimensionChanged, PortalRecorded, ProposalResolved
from rsg.worldmodel.testing import chat, chest_screen, f3, inventory_screen, make_rig, obs, stamp_at

OW, NETHER, END = Dimension.OVERWORLD, Dimension.NETHER, Dimension.END
SET_SPAWN = "block.minecraft.set_spawn"
NOT_VALID = "block.minecraft.spawn.not_valid"


def _q(view, kind, status=EntryStatus.ACCEPTED):
    return [e for e in view.coords.entries if e.kind is kind and (status is None or e.status is status)]


def _loading(rig, tick):
    rig.feed(tick, screen=ScreenState(screen=ScreenType.LOADING))


def test_world_spawn_from_first_fix_only():
    rig = make_rig()
    v = rig.feed(3, f3=f3((100.5, 70.0, -40.5)))
    ws = _q(v, CoordKind.WORLD_SPAWN)
    assert len(ws) == 1 and ws[0].attrs["approximate"] is True
    v = rig.feed(4, f3=f3((101.0, 70.0, -40.0)))
    assert len(_q(v, CoordKind.WORLD_SPAWN)) == 1
    late = make_rig()
    v = late.feed(5000, f3=f3((1.0, 70.0, 1.0)))
    assert _q(v, CoordKind.WORLD_SPAWN) == []  # never guessed late


def test_portal_pair_recorded_linked_and_reused():
    rig = make_rig()
    rig.feed(0, f3=f3((200.0, 64.0, 300.0), OW))
    rig.feed(10, f3=f3((200.4, 64.0, 300.2), OW))
    _loading(rig, 11)
    v = rig.feed(12, f3=f3((25.0, 70.0, 37.5), NETHER))
    ow = _q(v, CoordKind.OW_PORTAL)
    nether = _q(v, CoordKind.NETHER_PORTAL)
    assert len(ow) == 1 and len(nether) == 1
    assert ow[0].pos == Vec3(200.4, 64.0, 300.2) and ow[0].dimension is OW
    assert nether[0].pos == Vec3(25.0, 70.0, 37.5) and nether[0].dimension is NETHER
    assert ow[0].attrs["linked_entry_id"] == nether[0].entry_id
    assert nether[0].attrs["linked_entry_id"] == ow[0].entry_id
    assert len(rig.events(PortalRecorded)) == 2
    # walk away, come back through the same portal pair
    rig.feed(200, f3=f3((60.0, 70.0, 37.5), NETHER))
    rig.feed(400, f3=f3((25.3, 70.0, 37.0), NETHER))
    _loading(rig, 401)
    v = rig.feed(402, f3=f3((200.6, 64.0, 300.0), OW))
    assert len(_q(v, CoordKind.OW_PORTAL)) == 1 and len(_q(v, CoordKind.NETHER_PORTAL)) == 1
    assert _q(v, CoordKind.OW_PORTAL)[0].attrs["uses"] == 2


def test_stale_pre_transit_fix_lowers_portal_confidence():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    v = rig.feed(500, f3=f3((3.0, 70.0, 3.0), NETHER))  # no loading screen seen: a candidate only
    assert _q(v, CoordKind.OW_PORTAL) == []
    v = rig.feed(501, f3=f3((3.1, 70.0, 3.0), NETHER))  # a second fix agrees: the transit is real
    ow = _q(v, CoordKind.OW_PORTAL)[0]
    assert ow.confidence < 1.0 and ow.attrs["fix_gap_ticks"] == 500
    assert _q(v, CoordKind.NETHER_PORTAL)[0].pos == Vec3(3.0, 70.0, 3.0)  # the first fix in the new dimension


def test_end_portal_transit_records_portal_room_and_arrival():
    rig = make_rig()
    rig.feed(0, f3=f3((1500.0, 30.0, -200.0), OW))
    _loading(rig, 2)
    v = rig.feed(3, f3=f3((100.5, 49.0, 0.5), END))
    room = _q(v, CoordKind.PORTAL_ROOM)
    arrival = [e for e in _q(v, CoordKind.WAYPOINT) if e.attrs.get("name") == "end_arrival"]
    assert len(room) == 1 and room[0].dimension is OW and len(arrival) == 1 and arrival[0].dimension is END


def test_a_single_frame_dimension_misread_records_no_portal():
    rig = make_rig()
    for t in range(5):
        rig.feed(t, f3=f3((200.0, 64.0, 300.0), OW))
    v = rig.feed(5, f3=f3((200.0, 64.0, 300.0), NETHER))  # OCR misread of the dimension line
    assert v.dimension.status is ReadingStatus.LOW_CONFIDENCE and v.dimension.value is NETHER
    assert v.position.status is ReadingStatus.LOW_CONFIDENCE
    v = rig.feed(6, f3=f3((200.1, 64.0, 300.0), OW))
    assert v.dimension.value is OW and v.dimension.status is ReadingStatus.OK
    assert _q(v, CoordKind.OW_PORTAL, None) == [] and _q(v, CoordKind.NETHER_PORTAL, None) == []
    assert rig.events(DimensionChanged) == [] and rig.events(PortalRecorded) == []
    assert rig.wm.diagnostics()["stats"]["dimension_misreads_discarded"] == 1
    v = rig.feed(7)
    assert v.position.known and v.position.value.horizontal_distance(Vec3(200.1, 64.0, 300.0)) < 1.0


def test_respawn_message_records_bed_at_targeted_block():
    rig = make_rig()
    bed = BlockPos(10, 64, 20)
    v = rig.feed(5, f3=f3((10.5, 64.0, 18.5), targeted_block=bed, targeted_block_id="minecraft:white_bed"),
                 chat=chat(("Respawn point set", SET_SPAWN)))
    beds = _q(v, CoordKind.BED_SPAWN)
    assert len(beds) == 1
    b = beds[0]
    assert b.attrs["confirmed_by_message"] is True and b.attrs["position_basis"] == "targeted_block"
    assert b.pos == Vec3(10.5, 64.0, 20.5)
    ev = rig.events(RespawnPointSet)
    assert len(ev) == 1 and ev[0].confirmed_by_message is True
    # the same message stays on screen: no duplicate record
    v = rig.feed(6, f3=f3((10.5, 64.0, 18.5)), chat=chat(("Respawn point set", SET_SPAWN)))
    v = rig.feed(40, f3=f3((10.5, 64.0, 18.5)), chat=chat(("Respawn point set", SET_SPAWN)))
    assert len(rig.events(RespawnPointSet)) == 1


def test_respawn_message_resolved_through_a_lang_table():
    lang = {SET_SPAWN: "Spawn marker placed", "death.attack.lava": "%1$s tried to swim in lava"}
    rig = make_rig(lang=lang)
    v = rig.feed(5, f3=f3((1.0, 64.0, 1.0)), chat=chat("  Spawn  marker placed "))
    beds = _q(v, CoordKind.BED_SPAWN)
    assert len(beds) == 1 and beds[0].attrs["position_basis"] == "player_position"
    assert beds[0].confidence < 1.0


def test_without_key_or_lang_the_message_is_not_trusted():
    rig = make_rig()
    v = rig.feed(5, f3=f3((1.0, 64.0, 1.0)), chat=chat("Respawn point set"))
    assert _q(v, CoordKind.BED_SPAWN) == []
    assert rig.wm.diagnostics()["chat_text_matching"] is False


def test_bed_proposal_is_confirmed_by_the_message_and_supersedes_the_old_bed():
    rig = make_rig()
    rig.feed(0, f3=f3((0.5, 64.0, 0.5)), chat=chat(("Respawn point set", SET_SPAWN)))
    rig.feed(300, f3=f3((50.5, 64.0, 50.5)))
    rig.at(400)
    rig.wm.coords.propose(CoordKind.BED_SPAWN, OW, Vec3(52.5, 64.0, 50.5), confidence=0.9, provenance=Provenance.SIM,
                          stamp=stamp_at(400), proposer="survival.set_respawn")
    v = rig.feed(401, f3=f3((50.5, 64.0, 50.5)))
    assert len(_q(v, CoordKind.BED_SPAWN, EntryStatus.PROPOSED)) == 1  # waits for the message
    v = rig.feed(410, f3=f3((50.5, 64.0, 50.5)), chat=chat(("Respawn point set", SET_SPAWN), age_s=0.1))
    beds = _q(v, CoordKind.BED_SPAWN)
    assert len(beds) == 1 and beds[0].pos == Vec3(52.5, 64.0, 50.5)
    assert beds[0].attrs["position_basis"] == "proposal" and beds[0].attrs["confirmed_by_message"] is True
    assert len(_q(v, CoordKind.BED_SPAWN, EntryStatus.RETIRED)) == 1


def test_bed_proposal_without_message_expires():
    rig = make_rig()
    rig.feed(0, f3=f3((0.5, 64.0, 0.5)))
    rig.wm.coords.propose(CoordKind.BED_SPAWN, OW, Vec3(1.5, 64.0, 0.5), confidence=0.9, provenance=Provenance.SIM,
                          stamp=stamp_at(0), proposer="survival.set_respawn")
    v = rig.feed(700, f3=f3((0.5, 64.0, 0.5)))
    assert _q(v, CoordKind.BED_SPAWN, None)[0].status is EntryStatus.RETIRED


def test_no_home_bed_message_clears_the_spawn():
    rig = make_rig()
    rig.feed(0, f3=f3((0.5, 64.0, 0.5)), chat=chat(("Respawn point set", SET_SPAWN)))
    v = rig.feed(500, f3=f3((0.5, 64.0, 0.5)), chat=chat(("You have no home bed", NOT_VALID)))
    assert _q(v, CoordKind.BED_SPAWN) == []


def test_eye_throw_recorded_and_updated():
    rig = make_rig()
    rig.feed(0, f3=f3((100.0, 70.0, 100.0)))
    eye = EyeThrow(throw_id=1, thrown_from=Vec3(100.0, 70.0, 100.0), aligned_facing=Facing(-30.2, -10.0),
                   alignment_error_deg=0.05, behaviour=EyeBehaviour.RISING, outcome=EyeOutcome.IN_FLIGHT)
    v = rig.feed(5, eye=eye)
    throws = _q(v, CoordKind.EYE_THROW)
    assert len(throws) == 1 and throws[0].attrs["yaw"] == -30.2 and throws[0].attrs["outcome"] == "in_flight"
    v = rig.feed(30, eye=eye.model_copy(update={"outcome": EyeOutcome.DROPPED}))
    throws = _q(v, CoordKind.EYE_THROW)
    assert len(throws) == 1 and throws[0].attrs["outcome"] == "dropped"
    v = rig.feed(60, eye=EyeThrow(throw_id=2, aligned_facing=Facing(-31.0, 0.0)))  # no thrown_from, fix too old
    assert len(_q(v, CoordKind.EYE_THROW)) == 1
    v = rig.feed(61, f3=f3((110.0, 70.0, 100.0)), eye=EyeThrow(throw_id=2, aligned_facing=Facing(-31.0, 0.0)))
    throws = _q(v, CoordKind.EYE_THROW)
    assert len(throws) == 2 and throws[1].pos == Vec3(110.0, 70.0, 100.0) and throws[1].attrs["position_basis"] == "last_fix"
    # the eye track later reports the throw position: the entry is re-anchored on it
    v = rig.feed(62, eye=EyeThrow(throw_id=2, thrown_from=Vec3(109.0, 70.0, 100.0), aligned_facing=Facing(-31.0, 0.0)))
    throws = _q(v, CoordKind.EYE_THROW)
    assert len(throws) == 2 and throws[1].pos == Vec3(109.0, 70.0, 100.0)


def _propose(rig, kind, pos, tick, dim=OW, provenance=Provenance.SIM, attrs=None):
    rig.at(tick)
    return rig.wm.coords.propose(kind, dim, pos, confidence=0.8, provenance=provenance, stamp=stamp_at(tick),
                                 proposer="test.skill", attrs=attrs)


def test_local_proposal_accepted_only_near_an_f3_fix():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)))
    near = _propose(rig, CoordKind.SPARE_KIT_CHEST, Vec3(2.0, 64.0, 1.0), 1)
    far = _propose(rig, CoordKind.BANK_CHEST, Vec3(50.0, 64.0, 0.0), 1)
    v = rig.feed(2, f3=f3((0.2, 64.0, 0.0)))
    st = {e.entry_id: e.status for e in v.coords.entries}
    assert st[near] is EntryStatus.ACCEPTED
    assert st[far] is EntryStatus.RETIRED
    reasons = {e.entry_id: e.reason for e in rig.events(ProposalResolved)}
    assert "too far" in reasons[far]


def test_remote_estimate_needs_only_the_anchor_and_singletons_supersede():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)))
    a = _propose(rig, CoordKind.STRONGHOLD_ESTIMATE, Vec3(1700.0, 30.0, -400.0), 1, attrs={"sigma": 40})
    v = rig.feed(2, f3=f3((0.0, 64.0, 0.0)))
    assert {e.entry_id for e in _q(v, CoordKind.STRONGHOLD_ESTIMATE)} == {a}
    b = _propose(rig, CoordKind.STRONGHOLD_ESTIMATE, Vec3(1690.0, 30.0, -410.0), 3, attrs={"sigma": 8})
    v = rig.feed(4, f3=f3((0.0, 64.0, 0.0)))
    assert [e.entry_id for e in _q(v, CoordKind.STRONGHOLD_ESTIMATE)] == [b]


def test_unanchored_assumed_and_worldmodel_only_proposals_are_retired():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0), OW))
    unanchored = _propose(rig, CoordKind.BASTION, Vec3(10.0, 70.0, 10.0), 1, dim=NETHER)
    assumed = _propose(rig, CoordKind.FORTRESS, Vec3(10.0, 70.0, 10.0), 1, provenance=Provenance.ASSUMED)
    own = _propose(rig, CoordKind.DEATH_POINT, Vec3(0.0, 64.0, 0.0), 1)
    v = rig.feed(2, f3=f3((0.0, 64.0, 0.0), OW))
    st = {e.entry_id: e.status for e in v.coords.entries}
    assert st[unanchored] is EntryStatus.PROPOSED  # still inside the anchor window
    assert st[assumed] is EntryStatus.RETIRED and st[own] is EntryStatus.RETIRED
    v = rig.feed(200, f3=f3((0.0, 64.0, 0.0), OW))
    assert {e.entry_id: e.status for e in v.coords.entries}[unanchored] is EntryStatus.RETIRED


def test_duplicate_structures_merge():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 70.0, 0.0), NETHER))
    a = _propose(rig, CoordKind.BASTION, Vec3(120.0, 70.0, 40.0), 1, dim=NETHER)
    rig.feed(2, f3=f3((0.0, 70.0, 0.0), NETHER))
    b = _propose(rig, CoordKind.BASTION, Vec3(130.0, 70.0, 45.0), 3, dim=NETHER)
    v = rig.feed(4, f3=f3((0.0, 70.0, 0.0), NETHER))
    bastions = _q(v, CoordKind.BASTION)
    assert [e.entry_id for e in bastions] == [a] and bastions[0].attrs["seen_count"] == 2
    assert {e.entry_id: e.status for e in v.coords.entries}[b] is EntryStatus.RETIRED


def test_chest_contents_attach_to_the_nearest_known_bank_chest():
    rig = make_rig()
    rig.feed(0, f3=f3((0.0, 64.0, 0.0)), screen=inventory_screen({}))
    chest = _propose(rig, CoordKind.BANK_CHEST, Vec3(1.5, 64.0, 0.5), 1, attrs={"sealed": True})
    rig.feed(2, f3=f3((0.0, 64.0, 0.0)))
    v = rig.feed(3, f3=f3((0.0, 64.0, 0.0)), screen=chest_screen({0: ("ender_pearl", 12), 1: ("blaze_rod", 7)}, {}))
    e = next(x for x in v.coords.entries if x.entry_id == chest)
    assert e.attrs["contents"] == {"blaze_rod": 7, "ender_pearl": 12}
    assert e.attrs["contents_complete"] is True and e.attrs["sealed"] is True


def test_respawn_message_without_a_position_retires_the_old_bed_and_a_prompt_fix_places_the_new_one():
    rig = make_rig()
    bed = BlockPos(10, 64, 20)
    rig.feed(5, f3=f3((10.5, 64.0, 18.5), targeted_block=bed, targeted_block_id="minecraft:white_bed"),
             chat=chat(("Respawn point set", SET_SPAWN)))
    # much later, F3 unreadable for a while; the message is read again (a new bed was clicked)
    v = rig.feed(900, chat=chat(("Respawn point set", SET_SPAWN)))
    assert _q(v, CoordKind.BED_SPAWN) == []  # the old bed is no longer the active spawn
    old = _q(v, CoordKind.BED_SPAWN, EntryStatus.RETIRED)[0]
    assert old.attrs["superseded_unknown"] is True and old.attrs["active"] is False
    ev = rig.events(RespawnPointSet)
    assert len(ev) == 2 and ev[-1].position is None and ev[-1].confirmed_by_message is True
    v = rig.feed(905, f3=f3((300.5, 64.0, 40.5)))
    beds = _q(v, CoordKind.BED_SPAWN)
    assert len(beds) == 1 and beds[0].attrs["position_basis"] == "player_position_late" and beds[0].pos == Vec3(300.5, 64.0, 40.5)
    assert beds[0].confidence < 0.5


def test_a_late_fix_does_not_place_the_bed():
    rig = make_rig()
    rig.feed(5, f3=f3((1.0, 64.0, 1.0)), chat=chat(("Respawn point set", SET_SPAWN)))
    rig.feed(900, chat=chat(("Respawn point set", SET_SPAWN)))
    v = rig.feed(1000, f3=f3((300.5, 64.0, 40.5)))
    assert _q(v, CoordKind.BED_SPAWN) == []


def test_the_same_on_screen_message_across_a_long_wall_clock_pause_is_not_a_new_bed():
    rig = make_rig()
    bed = BlockPos(10, 64, 20)
    rig.feed(5, f3=f3((10.5, 64.0, 18.5), targeted_block=bed, targeted_block_id="minecraft:white_bed"),
             chat=chat(("Respawn point set", SET_SPAWN)))
    # pause-stepped: two minutes of wall time pass while IGT advances by a few ticks
    for i, tick in enumerate((6, 7, 8)):
        rig.at(tick)
        o = obs(tick, f3=f3((20.0, 64.0, 5.0)), chat=chat(("Respawn point set", SET_SPAWN)))
        rig.wm.update(o.model_copy(update={"stamp": Stamp(tick=tick, wall=60.0 * (i + 1))}))
    v = rig.wm.latest()
    beds = _q(v, CoordKind.BED_SPAWN)
    assert len(beds) == 1 and beds[0].attrs["position_basis"] == "targeted_block"
    assert len(rig.events(RespawnPointSet)) == 1


def test_a_repeat_the_deduper_misses_does_not_reanchor_the_bed():
    rig = make_rig()
    bed = BlockPos(10, 64, 20)
    rig.feed(5, f3=f3((10.5, 64.0, 18.5), targeted_block=bed, targeted_block_id="minecraft:white_bed"),
             chat=chat(("Respawn point set", SET_SPAWN), age_s=0.0))
    # a wrong age estimate makes the deduper see a "new" line 95 ticks later, far from the bed
    v = rig.feed(100, f3=f3((40.0, 64.0, 5.0)), chat=chat(("Respawn point set", SET_SPAWN), age_s=0.0))
    beds = _q(v, CoordKind.BED_SPAWN)
    assert len(beds) == 1 and beds[0].attrs["position_basis"] == "targeted_block"
    assert len(rig.events(RespawnPointSet)) == 1


def test_non_system_chat_lines_never_touch_the_respawn_point():
    lang = {SET_SPAWN: "Respawn point set", NOT_VALID: "You have no home bed"}
    rig = make_rig(lang=lang)
    rig.feed(0, f3=f3((0.5, 64.0, 0.5)), chat=chat("Respawn point set"))
    for kind in (ChatKind.CHAT, ChatKind.ACTIONBAR, ChatKind.TITLE):
        line = ChatLine(text=GameText(text="You have no home bed"), kind=kind)
        v = rig.feed(500, f3=f3((0.5, 64.0, 0.5)), chat=(line,))
        assert len(_q(v, CoordKind.BED_SPAWN)) == 1
    line = ChatLine(text=GameText(text="Respawn point set"), kind=ChatKind.CHAT)
    rig.feed(1000, f3=f3((90.5, 64.0, 0.5)), chat=(line,))
    assert len(rig.events(RespawnPointSet)) == 1
