"""The supervisor drives the real WorldModel: phase sink, single-writer milestone ledger, Death events."""

from rsg.core.events import PhaseChanged
from rsg.core.knowledge import PhaseId
from rsg.core.observation import DeathCause
from rsg.core.units import Dimension
from rsg.supervisor import Supervisor
from rsg.supervisor.events import DeathAttributed
from rsg.supervisor.testing import default_facts
from rsg.worldmodel import WorldModel
from rsg.worldmodel.testing import f3, hud, inventory_screen, make_rig

KIT_SLOTS = {
    "hotbar.0": ("bucket", 1),
    "hotbar.1": ("flint_and_steel", 1),
    "hotbar.2": ("iron_pickaxe", 1),
    "hotbar.3": ("shield", 1),
    "hotbar.4": ("stone_axe", 1),
    "hotbar.5": ("oak_boat", 1),
    "hotbar.6": ("white_bed", 1),
    "main.9": ("cobblestone", 64),
    "main.10": ("cooked_beef", 40),
}


def wired(**kw):
    rig = make_rig()
    sup = Supervisor(rig.ruleset, default_facts(), rig.bus, milestones=rig.milestones, key=rig.supervisor_key, phase_sink=rig.wm, **kw)
    return rig, sup


def test_phase_and_epoch_reach_the_world_model():
    rig, sup = wired()
    v = rig.feed(0, f3=f3((0.5, 64, 0.5)), hud=hud(health=20, hunger=20), screen=inventory_screen({"hotbar.0": ("oak_log", 3)}, cursor=None))
    sup.tick(v)
    assert rig.wm.phase == "overworld_kit" and rig.wm.stage_epoch == 0
    assert rig.wm.latest().phase == "overworld_kit"
    # crediting refreshes the world model: the milestone is in the re-issued view
    assert rig.wm.latest().milestones.reached("ow.logs")
    v = rig.feed(40, f3=f3((0.5, 64, 0.5)), hud=hud(health=20, hunger=20), screen=inventory_screen(KIT_SLOTS, cursor=None))
    sup.tick(v)
    assert [(e.old, e.new) for e in rig.events(PhaseChanged)] == [("overworld_kit", "portal")]
    assert rig.wm.phase == "portal" and rig.wm.stage_epoch == 1
    assert rig.wm.latest().stage_epoch == 1


def test_world_model_death_event_is_attributed_once():
    rig, sup = wired(start_phase=PhaseId.PEARLS)
    v = rig.feed(0, f3=f3((10.5, 70, 3.5), Dimension.NETHER), hud=hud(health=20, hunger=20))
    sup.tick(v)
    rig.die(20, DeathCause.MOB)
    sup.tick(rig.wm.latest(), force=True)
    assert sup.deaths.dead
    ep = sup.deaths.current
    assert ep.cause is DeathCause.MOB and ep.dimension is Dimension.NETHER
    rig.respawn(60)
    v = rig.feed(80, f3=f3((0.5, 64, 0.5)), hud=hud(health=20, hunger=20))
    sup.tick(v, force=True)
    v = rig.feed(100, f3=f3((0.5, 64, 0.5)), hud=hud(health=20, hunger=20))
    sup.tick(v, force=True)
    att = [e for e in rig.events(DeathAttributed)]
    assert len(att) == 1 and att[0].action == "death_recovery"
    assert len(sup.deaths.episodes) == 1


def test_binding_hands_the_ledger_to_a_fresh_world_model():
    rig = make_rig()  # only for a ruleset, clock and bus
    wm = WorldModel(rig.ruleset, rig.clock, rig.bus, default_facts())
    sup = Supervisor(rig.ruleset, default_facts(), rig.bus)
    sup.bind_world_model(wm)
    v = wm.update(__import__("rsg.worldmodel.testing", fromlist=["obs"]).obs(0, f3=f3((0.5, 64, 0.5))))
    sup.tick(v)
    assert wm.phase == "overworld_kit"
