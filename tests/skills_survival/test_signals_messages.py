"""Chat-message watching, the ``survival.enclosure`` signal and coordinate-book reads."""

from rsg.core.events import EventBus
from rsg.core.ledger import CoordinateBook, CoordKind, WriterKey
from rsg.core.observation import ChatKind, ChatLine, GameText, ObsChannel, Observation
from rsg.core.provenance import Provenance
from rsg.core.ruleset import RunMode
from rsg.core.stamp import Stamp
from rsg.core.testing import make_view, ok
from rsg.core.units import Dimension, Vec3
from rsg.gates.signals import Enclosure
from rsg.motor.sense import Snapshot
from rsg.skills.survival.events import ShelterBuilt, ShelterOpened
from rsg.skills.survival.messages import BED_NOT_SAFE, RESPAWN_SET, ChatWatch, message_evidence
from rsg.skills.survival.signals import EXTRA_ENCLOSURE, ShelterTracker, active_respawn, chest_contents, chest_entries, destroyed, portal_pair
from rsg.skills.survival.testing import record_bed_spawn, record_chest, record_portal_pair
from rsg.supervisor.signals import enclosure_geometry


def snap(tick: int, lines: list[ChatLine]) -> Snapshot:
    st = Stamp(tick=tick, wall=tick / 20.0)
    obs = Observation(frame_id=None, stamp=st, body_kind="test", readings={ObsChannel.CHAT: ok(tuple(lines), tick=tick)})
    return Snapshot(obs)


def line(key: str, age_s: float | None, text: str | None = None, kind: ChatKind = ChatKind.SYSTEM) -> ChatLine:
    return ChatLine(text=GameText(text=text or key, source=f"lang:{key}"), kind=kind, age_s=age_s)


def test_chat_watch_counts_only_lines_after_the_action():
    w = ChatWatch.for_keys()
    w.mark(snap(1000, [line(RESPAWN_SET, 2.0)]))  # an old "Respawn point set" is on screen
    later = snap(1010, [line(RESPAWN_SET, 2.5), line(BED_NOT_SAFE, 0.2)])
    assert w.keys(later) == {BED_NOT_SAFE}
    fresh = snap(1012, [line(RESPAWN_SET, 0.1)])
    msgs = w.new(fresh)
    assert [m.key for m in msgs] == [RESPAWN_SET]
    ev = message_evidence(fresh, msgs[0])
    assert ev is not None and ev.kind.value == "chat_message" and ev.provenance is Provenance.SIM


def test_chat_watch_without_ages_uses_the_baseline_text_and_kind_filter():
    w = ChatWatch.for_keys()
    w.mark(snap(10, [line(RESPAWN_SET, None)]))
    assert w.keys(snap(20, [line(RESPAWN_SET, None)])) == set()
    assert w.keys(snap(20, [line(BED_NOT_SAFE, None)])) == {BED_NOT_SAFE}
    # a player's chat line with the same text never counts
    assert w.keys(snap(20, [line(BED_NOT_SAFE, 0.0, kind=ChatKind.CHAT)])) == set()


def test_chat_watch_resolves_by_the_language_table():
    lang = {RESPAWN_SET: "Respawn point set"}
    w = ChatWatch.for_keys(lang=lang)
    w.mark(snap(0, []))
    plain = ChatLine(text=GameText(text="Respawn point set", source="ocr"), kind=ChatKind.SYSTEM, age_s=0.0)
    assert w.keys(snap(5, [plain])) == {RESPAWN_SET}
    lookalike = ChatLine(text=GameText(text="Respawn point set by admin", source="ocr"), kind=ChatKind.SYSTEM, age_s=0.0)
    assert w.keys(snap(5, [lookalike])) == set()


def built(center=(0, 64, 0), tick=100, dim="minecraft:overworld") -> ShelterBuilt:
    x, y, z = center
    return ShelterBuilt(skill="survival.seal_in", dimension=dim, center=center, interior_min=(x - 1, y, z - 1), interior_max=(x + 1, y + 1, z + 1),
                        interior_width_blocks=3, interior_height_blocks=2, wall_thickness_blocks=1, roofed=True, walled_in=True, placed=30, broken=0, verified_tick=tick)


def test_shelter_tracker_reading():
    bus = EventBus()
    t = ShelterTracker(max_age_ticks=1000)
    t.attach(bus)
    bus.publish(built())
    r = t.enclosure(Vec3(1.2, 64.0, -0.7), Dimension.OVERWORLD, 150)
    assert r is not None and r.provenance is Provenance.CALCULATED and r.known
    enc, width = enclosure_geometry(r.value)
    assert isinstance(enc, Enclosure) and enc.walled_in and enc.roofed and width == 3.0
    Enclosure.model_validate({k: v for k, v in r.value.items() if k != "interior_width_blocks"})
    assert t.enclosure(Vec3(3.5, 64.0, 0.5), Dimension.OVERWORLD, 150) is None  # outside the interior
    assert t.enclosure(Vec3(0.5, 64.0, 0.5), Dimension.NETHER, 150) is None  # other dimension
    assert t.enclosure(Vec3(0.5, 64.0, 0.5), Dimension.OVERWORLD, 1200) is None  # expired
    assert t.enclosure(None, Dimension.OVERWORLD, 150) is None
    bus.publish(ShelterOpened(skill="survival.seal_and_eat", dimension="minecraft:overworld", center=(0, 64, 0), opening=((2, 64, 0), (2, 65, 0))))
    r = t.enclosure(Vec3(0.5, 64.0, 0.5), Dimension.OVERWORLD, 150)
    assert r is not None and r.value["walled_in"] is False


def test_tracker_reading_for_a_view():
    t = ShelterTracker()
    t.on_event(built(tick=0))
    v = make_view(position=ok(Vec3(0.5, 64.0, 0.5)), dimension=ok(Dimension.OVERWORLD))
    r = t.reading_for(v)
    assert r is not None
    v2 = v.evolve(extras={EXTRA_ENCLOSURE: r})
    assert v2.extra(EXTRA_ENCLOSURE).value["roofed"] is True


def test_coordinate_book_reads():
    key = WriterKey("worldmodel")
    book = CoordinateBook(key, RunMode.OFFLINE_SIM)
    assert active_respawn(make_view(coords=book.snapshot())) is None
    b1 = record_bed_spawn(book, key, (0.5, 64, 0.5), now_tick=10)
    b2 = record_bed_spawn(book, key, (20.5, 64, 0.5), now_tick=20)
    ow, np_ = record_portal_pair(book, key, (2.5, 64, 0.5), (0.5, 70, 0.5), now_tick=5)
    ok_chest = record_chest(book, key, CoordKind.BANK_CHEST, Dimension.OVERWORLD, (4.5, 64, 0.5), contents={("minecraft:ender_pearl", None): 3}, now_tick=30, sealed=True)
    gone = record_chest(book, key, CoordKind.BANK_CHEST, Dimension.OVERWORLD, (8.5, 64, 0.5), contents={("minecraft:blaze_rod", None): 2}, now_tick=31, destroyed=True)
    book.retire(ok_chest, "superseded", key=key)
    view = make_view(coords=book.snapshot())
    assert active_respawn(view).entry_id == b2 and b1
    o, n = portal_pair(view, Vec3(0, 64, 0))
    assert o.entry_id == ow and n.entry_id == np_
    entries = chest_entries(view, CoordKind.BANK_CHEST)
    assert [e.entry_id for e in entries] == [gone] and destroyed(entries[0])
    assert chest_contents(entries[0]) == {("minecraft:blaze_rod", None): 2}
