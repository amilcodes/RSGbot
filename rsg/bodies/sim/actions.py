"""Player actions (mixed into :class:`~rsg.bodies.sim.world.SimWorld`).

Input semantics mirror the vanilla client:

* ``press_attack`` on an entity in reach is one melee swing (damage x the attack-cooldown
  multiplier, critical hits while falling except against the dragon); held on a block it
  mines with the tool-tier speed (``sim.tool_tiers``), dropping items only when the tool
  can harvest the block.
* ``press_use`` interacts with the targeted block (crafting table, furnace, chest, bed,
  end portal frame) unless sneaking with an item; otherwise it uses the held item:
  places blocks (repeating every few ticks while held), empties or fills buckets (fluid
  mixing applies at once), lights fire / portals, throws pearls, snowballs, eyes and splash
  potions, eats and drinks (32 ticks), draws a bow (fires on release), raises a shield.
* GUI work happens with the world running (a container screen never pauses 1.16.1).
"""

import math
from typing import TYPE_CHECKING, Any

from rsg.core.body import KeyState, LookMode
from rsg.core.input_policy import Chord
from rsg.core.units import Dimension, wrap_degrees

from .chunks import FALLING, META_EYE, BlockEntity
from .damage import DamageKind, hurt_player
from .entities import EyeOfEnder, ItemEntity, Projectile
from .inventory import SimStack, Window, new_furnace_data
from .physics import AABB, BlockHit, has_collision, ray_aabb, raycast_blocks
from .player import SpawnPoint, UseState

BREAK_COOLDOWN_TICKS = 5
"""Vanilla 1.16 blockBreakingCooldown: ticks after a block breaks under a held attack before the next one is dug."""

if TYPE_CHECKING:  # pragma: no cover
    from .world import SimWorld

__all__ = ["PlayerActions"]

_PIE_TREE: dict[str, Any] = {
    "root": {"tick": {"level": {"entities": {"blockEntities": {}, "regular": {}}, "chunkSource": {}, "tickPending": {}}, "connection": {}}, "gameRenderer": {}, "sound": {}},
}


class PlayerActions:
    """Mixin: everything the actuator can make the player do."""

    # ------------------------------------------------------------------------------------------------------------
    # targeting
    # ------------------------------------------------------------------------------------------------------------
    def target_block(self: "SimWorld", reach: float | None = None, *, fluids: bool = False) -> BlockHit | None:
        p = self.player
        st = self.store(p.dim)
        reg = self.blocks
        rch = float(self.rules.player["block_reach"]) if reach is None else reach
        if fluids:
            def test(b: int, m: int) -> bool:
                return b != 0 and (not reg.FLUID[b] or m == 0)
        else:
            def test(b: int, m: int) -> bool:
                return b != 0 and not reg.FLUID[b]
        return raycast_blocks(st, p.eye(), p.look_vec(), rch, test)

    def target_entity(self: "SimWorld", reach: float | None = None) -> tuple[Any, float] | None:
        p = self.player
        rch = float(self.rules.player["entity_reach"]) if reach is None else reach
        ex, ey, ez = p.eye()
        lx, ly, lz = p.look_vec()
        best: tuple[Any, float] | None = None
        for e in self.entities_near(p.dim, (ex, ey, ez), rch + 6.0):
            if e.removed or e.kind == "item" or e.kind == "area_effect_cloud":
                continue
            boxes = e.hit_boxes(self) if hasattr(e, "hit_boxes") else [e.box()]
            for k, hb in enumerate(boxes):
                t = ray_aabb(ex, ey, ez, lx, ly, lz, hb)
                if t is not None and t <= rch and (best is None or t < best[1]):
                    best = ((e, k), t)
        if best is None:
            return None
        blk = self.target_block(rch)
        if blk is not None and blk.distance < best[1]:
            return None
        return best

    # ------------------------------------------------------------------------------------------------------------
    # simple inputs
    # ------------------------------------------------------------------------------------------------------------
    def action_look(self: "SimWorld", yaw: float, pitch: float, mode: LookMode) -> None:
        p = self.player
        noise = self.config.look_noise_deg
        ny = nz = 0.0
        if noise > 0:
            r = self.rng.stream("look")
            ny, nz = r.gauss(0.0, noise), r.gauss(0.0, noise)
        if mode is LookMode.ABS:
            p.yaw = wrap_degrees(yaw + ny)
            p.pitch = max(-90.0, min(90.0, pitch + nz))
        else:
            p.yaw = wrap_degrees(p.yaw + yaw + ny)
            p.pitch = max(-90.0, min(90.0, p.pitch + pitch + nz))

    def action_set_keys(self: "SimWorld", keys: KeyState) -> None:
        p = self.player
        p.keys = KeyState(**{k: v for k, v in keys.model_dump().items() if k not in ("attack", "use")})
        if keys.attack and not p.attack_held:
            self.press_attack()
        elif not keys.attack and p.attack_held:
            self.release_attack()
        if keys.use and not p.use_held:
            self.press_use()
        elif not keys.use and p.use_held:
            self.release_use()

    def action_select_slot(self: "SimWorld", slot: int) -> None:
        p = self.player
        if p.inventory.selected != slot:
            p.inventory.selected = slot
            p.since_swing = 0
            p.mining = None
            p.mining_progress = 0.0
            if p.use.kind in ("eat", "drink", "bow"):
                p.use = UseState("none")

    def action_pick_block(self: "SimWorld") -> None:
        """1.16.1 survival pick block (Minecraft.pickBlock, Inventory.pickSlot): the targeted block's item, when the
        inventory holds one: in the hotbar it is selected; from the main inventory it is swapped into the first empty
        hotbar slot from the selected one (else the selected slot), which is selected. Nothing otherwise."""
        p = self.player
        if not p.alive or p.window is not None:
            return
        hit = self.target_block()
        if hit is None:
            return
        name = self.block_name(p.dim, hit.x, hit.y, hit.z)
        inv = p.inventory
        i = inv.find(lambda s: s.item == name)
        if i is None:
            return
        if i < 9:
            self.action_select_slot(i)
            return
        j = next((k % 9 for k in range(inv.selected, inv.selected + 9) if inv.main[k % 9] is None), inv.selected)
        inv.main[j], inv.main[i] = inv.main[i], inv.main[j]
        self.action_select_slot(j)
        self.record("pick_block", item=name, slot=j)

    def action_drop(self: "SimWorld", stack: bool) -> None:
        p = self.player
        if not p.alive or p.window is not None:
            return
        held = p.inventory.held
        if held is None:
            return
        n = held.count if stack else 1
        out = held.copy(n)
        p.inventory.consume_held(n)
        self._throw_from_player(out)

    def _throw_from_player(self: "SimWorld", st: SimStack) -> None:
        p = self.player
        lx, ly, lz = p.look_vec()
        sp = float(self.rules.player["throw_speed"])
        ex, ey, ez = p.eye()
        e = self.drop_item(p.dim, (ex, ey - 0.3, ez), st, pickup_delay=int(self.rules.player["pickup_delay_ticks"]), vel=(lx * sp, ly * sp + 0.1, lz * sp))
        e.thrown_by_player = True
        self.record("item_dropped", item=st.item, variant=st.variant, count=st.count, entity=e.id)

    def action_swap_offhand(self: "SimWorld") -> None:
        inv = self.player.inventory
        inv.main[inv.selected], inv.offhand = inv.offhand, inv.main[inv.selected]

    def action_open_inventory(self: "SimWorld") -> None:
        p = self.player
        if p.window is None and p.alive and p.screen_special is None:
            p.window = Window("inventory", p.inventory, self.recipes)
            self._stop_holds()

    def action_close_screen(self: "SimWorld") -> None:
        p = self.player
        if p.window is not None:
            spill = p.window.close()
            p.window = None
            for st in spill:
                self._throw_from_player(st)

    def action_gui_click(self: "SimWorld", slot_id: int, right: bool, shift: bool) -> str | None:
        p = self.player
        if p.window is None:
            return "sim.no_screen"
        if slot_id != -999 and slot_id not in p.window.refs:
            return "sim.bad_slot"
        for st in p.window.click(slot_id, right, shift):
            self._throw_from_player(st)
        return None

    def action_recipe_book_craft(self: "SimWorld", item: str, count: int) -> str | None:
        p = self.player
        if p.window is None or p.window.kind not in ("inventory", "crafting_table"):
            return "sim.no_screen"
        size = 2 if p.window.kind == "inventory" else 3
        made = self.recipes.craft_from_inventory(p.inventory, item, max(1, count), size)
        self.record("crafted", item=item, requested=count, made=made, grid=size)
        return None

    def action_click_widget(self: "SimWorld", widget_id: str) -> str | None:
        p = self.player
        if widget_id == "death.respawn":
            if p.alive:
                return "sim.widget_unavailable"
            self.respawn()
            return None
        if widget_id.startswith("options.fov"):
            raw = widget_id.replace("options.fov", "").lstrip(".=")
            try:
                v = float(raw)
            except ValueError:
                return "sim.widget_unknown"
            self.client.fov = max(30.0, min(110.0, v))
            return None
        if widget_id == "inventory.recipe_book_toggle":
            self.client.recipe_book_open = not self.client.recipe_book_open
            return None
        if widget_id.startswith("recipe_book.recipe."):
            return self.action_recipe_book_craft(widget_id[len("recipe_book.recipe."):], 1)
        if widget_id in ("pause_menu.options", "options.done", "credits.close"):
            return None
        if widget_id == "pause_menu.back_to_game":
            # resuming is the PauseController's job (Body.resume); a click here would unpause
            # the game behind its back, so the simulator refuses it rather than no-op it
            return "sim.widget_refused"
        if widget_id == "pause_menu.save_and_quit":
            return "sim.widget_refused"
        return "sim.widget_unknown"

    def action_press_chord(self: "SimWorld", chord: Chord) -> str | None:
        c = self.client
        if chord is Chord.F3:
            c.f3 = not c.f3
        elif chord is Chord.F3_B:
            c.hitboxes = not c.hitboxes
        elif chord is Chord.F3_G:
            c.chunk_borders = not c.chunk_borders
        elif chord is Chord.F3_H:
            c.advanced_tooltips = not c.advanced_tooltips
        elif chord is Chord.F3_F:
            c.render_distance = min(32, c.render_distance + 1)
        elif chord is Chord.F3_SHIFT_F:
            c.render_distance = max(2, c.render_distance - 1)
        elif chord is Chord.F3_D:
            self.chat_log = [e for e in self.chat_log if e.tick > self.tick]
            self._chat_cleared_at = self.tick
        elif chord is Chord.SHIFT_F3:
            c.pie = not c.pie  # the chart reopens on the page it was left on, like the client's profiler path
        elif chord.value.startswith("pie+"):
            if not c.pie:
                return None
            digit = int(chord.value[4:])
            if digit == 0:
                if len(c.pie_path) > 1:
                    c.pie_path = c.pie_path[:-1]
            else:
                from .perception import pie_children

                kids = pie_children(self, c.pie_path)
                if 1 <= digit <= len(kids) and _PIE_DESCEND.get(kids[digit - 1][0], True):
                    c.pie_path = c.pie_path + (kids[digit - 1][0],)
        else:
            return "sim.unsupported"
        return None

    def action_release_all(self: "SimWorld") -> None:
        p = self.player
        p.keys = KeyState()
        if p.attack_held:
            self.release_attack()
        if p.use_held:
            self.release_use()

    def _stop_holds(self: "SimWorld") -> None:
        p = self.player
        p.keys = KeyState()
        p.attack_held = False
        p.mining = None
        p.mining_progress = 0.0
        if p.use_held:
            self.release_use()

    # ------------------------------------------------------------------------------------------------------------
    # attack and mining
    # ------------------------------------------------------------------------------------------------------------
    def press_attack(self: "SimWorld") -> None:
        p = self.player
        if not p.alive or p.window is not None or p.screen_special is not None:
            return
        p.attack_held = True
        p.break_cooldown = 0  # a fresh press (attackBlock) starts at once; only a held continuation waits
        if p.attack_cooldown > 0:
            return  # vanilla doAttack: no swing until a tick with attack up clears the screen's cooldown
        hit = self.target_entity()
        # every swing (hit or air), for scenario checks such as "no swing next to lava"
        self.record(
            "player_swing",
            pos=(round(p.x, 3), round(p.y, 3), round(p.z, 3)),
            dim=p.dim.value,
            target=None if hit is None else getattr(hit[0][0], "kind", None),
            digging=hit is None and self.target_block() is not None,  # an attack press on a block (mining), not a swing
        )
        if hit is not None:
            (e, part), _ = hit
            self._melee(e, part)
            p.mining = None
            p.melee_this_press = True
            return
        p.melee_this_press = False

    def release_attack(self: "SimWorld") -> None:
        p = self.player
        p.attack_held = False
        p.mining = None
        p.mining_progress = 0.0

    def _melee(self: "SimWorld", e: Any, part: int) -> None:
        from .dragon import Dragon, EndCrystal
        from .mobs import Mob

        p = self.player
        held = p.inventory.held
        tool = self.items.get(held.item).tool if held else None
        dmg = tool.attack_damage if tool else float(self.rules.combat["hand_damage"])
        spd = tool.attack_speed if tool else float(self.rules.combat["hand_speed"])
        mult = self.rules.cooldown_multiplier(p.since_swing, spd)
        crit = (not p.on_ground and p.vy < 0 and mult >= float(self.rules.combat["crit_min_cooldown"]) and not p.sprinting)
        p.since_swing = 0
        p.add_exhaustion(float(self.rules.hunger["attack"]))
        amount = dmg * mult
        self.record("player_attack", target=e.kind, id=e.id, damage=round(amount, 3), cooldown=round(mult, 3), crit=crit)
        if isinstance(e, Dragon):
            e.hurt_part(self, amount, DamageKind.MELEE, head=(part == 0), by_player=True)
        elif isinstance(e, EndCrystal):
            e.destroy(self, by_player=True, cause="melee")
        elif isinstance(e, Projectile) and e.kind == "ghast_fireball":
            lx, ly, lz = p.look_vec()
            sp = math.sqrt(e.vx ** 2 + e.vy ** 2 + e.vz ** 2) or 0.6
            e.vx, e.vy, e.vz = lx * sp, ly * sp, lz * sp
            e.owner = "player"
            self.record("fireball_deflected", id=e.id)
        elif isinstance(e, Mob):
            if crit:
                amount *= float(self.rules.combat["crit_multiplier"])
            e.hurt(self, amount, DamageKind.MELEE, by_player=True, source_pos=p.pos)
        if tool is not None and tool.kind in ("sword", "axe", "pickaxe", "shovel", "hoe"):
            p.inventory.damage_held(2 if tool.kind not in ("sword",) else 1)

    def _mine_tick(self: "SimWorld", first: bool = False) -> None:
        p = self.player
        hit = self.target_block()
        if hit is None:
            p.mining = None
            p.mining_progress = 0.0
            return
        if p.break_cooldown > 0:
            # vanilla 1.16 updateBlockBreakingProgress: 5 ticks after a block breaks under a held attack nothing is dug,
            # so a hold released within them never starts on the block behind (without it a 2-tick netherrack break
            # under a 4-tick poll broke the next block too)
            p.break_cooldown -= 1
            return
        pos = (hit.x, hit.y, hit.z)
        if p.mining != pos:
            p.mining = pos
            p.mining_progress = 0.0
        d = self.blocks.defs[hit.block]
        if d.unbreakable:
            return
        if d.name == "minecraft:fire":
            self.store(p.dim).set(hit.x, hit.y, hit.z, 0)
            self.play_sound("subtitles.block.fire.extinguish", p.dim, (hit.x + 0.5, hit.y + 0.5, hit.z + 0.5))
            p.mining = None
            return
        held = p.inventory.held
        tool = self.items.get(held.item).tool if held else None
        harvest, speed = self._harvest(d, tool)
        if d.hardness == 0:
            progress = 1.0
        else:
            mining = self.rules.mining
            in_water, _, eye_water = self._fluid_state()
            if eye_water:
                speed *= float(mining["underwater_factor"])
            if not p.on_ground:
                speed *= float(mining["airborne_factor"])
            progress = speed / d.hardness / float(mining["harvest_divisor"] if harvest else mining["no_harvest_divisor"])
        p.mining_progress += progress
        if p.mining_progress >= 1.0:
            self.remove_block(p.dim, hit.x, hit.y, hit.z, by_player=True, harvest=harvest, cause="mined")
            p.add_exhaustion(float(self.rules.hunger["block_break"]))
            if tool is not None and d.hardness > 0:
                p.inventory.damage_held(1)
            p.mining = None
            p.mining_progress = 0.0
            p.break_cooldown = BREAK_COOLDOWN_TICKS

    def _harvest(self: "SimWorld", d: Any, tool: Any) -> tuple[bool, float]:
        tiers = self.rules.table("tool_tiers")
        speed = 1.0
        if tool is not None and d.tool is not None and tool.kind == d.tool:
            speed = tool.mining_speed
        if d.tier is None:
            return True, speed
        ok = tool is not None and d.tool is not None and tool.kind == d.tool and tool.level >= int(d.tier)
        return ok, speed

    # ------------------------------------------------------------------------------------------------------------
    # use
    # ------------------------------------------------------------------------------------------------------------
    def press_use(self: "SimWorld") -> None:
        p = self.player
        if not p.alive or p.window is not None or p.screen_special is not None or p.sleeping:
            return
        p.use_held = True
        self._use_once(first=True)

    def release_use(self: "SimWorld") -> None:
        p = self.player
        p.use_held = False
        u = p.use
        if u.kind == "bow":
            self._shoot_bow(u.ticks)
        p.use = UseState("none")
        p.shield_ticks = 0

    def actions_tick(self: "SimWorld") -> None:
        p = self.player
        # vanilla 1.16 MinecraftClient.tick: every tick with a screen open sets attackCooldown to 10000, and only a tick
        # with attack up (handleBlockBreaking(false)) clears it, so a hold that starts as a screen closes digs nothing
        if p.window is not None or p.screen_special is not None:
            p.attack_cooldown = 10000
        elif not p.attack_held:
            p.attack_cooldown = 0
        if p.attack_held and p.window is None and not p.melee_this_press and p.attack_cooldown <= 0:
            self._mine_tick()
        if p.attack_cooldown > 0:
            p.attack_cooldown -= 1
        if p.use_held:
            u = p.use
            if u.kind == "shield":
                p.shield_ticks += 1
            elif u.kind in ("eat", "drink"):
                u.ticks += 1
                if u.ticks >= int(self.rules.hunger["eat_ticks"]):
                    self._finish_consume(u)
                    p.use = UseState("none")
                    p.use_held = True
            elif u.kind == "bow":
                u.ticks += 1
            elif u.kind == "none" and p.place_cd <= 0 and p.window is None:
                self._use_once(first=False)
        else:
            p.shield_ticks = 0

    def _use_once(self: "SimWorld", first: bool) -> None:
        p = self.player
        inv = p.inventory
        held = inv.held
        hit = self.target_block()
        if first:
            ent = self.target_entity()
            if ent is not None:
                pass  # no entity interactions are needed on the route (boats mount on use below)
        if hit is not None and not (p.sneaking and held is not None):
            if self._interact_block(hit, held, first):
                p.place_cd = int(self.rules.player["place_repeat_ticks"])
                return
        if held is not None:
            if self._use_item(held, hit, first):
                p.place_cd = int(self.rules.player["place_repeat_ticks"])
                return
        off = inv.offhand
        if first and off is not None and off.item == "minecraft:shield":
            p.use = UseState("shield")
            p.shield_ticks = 0

    # -- block interactions -------------------------------------------------------------------------------------------
    def _interact_block(self: "SimWorld", hit: BlockHit, held: SimStack | None, first: bool) -> bool:
        p = self.player
        d = self.blocks.defs[hit.block]
        st = self.store(p.dim)
        if not first and (d.gui or d.bed):
            return True
        if d.gui == "crafting_table":
            p.window = Window("crafting_table", p.inventory, self.recipes)
            self._stop_holds()
            return True
        if d.gui == "furnace":
            be = st.entity_at(hit.x, hit.y, hit.z)
            if be is None:
                be = BlockEntity("furnace", (hit.x, hit.y, hit.z), new_furnace_data())
                st.put_entity(be)
            p.window = Window("furnace", p.inventory, self.recipes, furnace=be.data, smelt=self.smelt_recipes, fuel=self.fuel_value)
            self._stop_holds()
            return True
        if d.gui == "chest":
            be = st.entity_at(hit.x, hit.y, hit.z)
            if be is None:
                be = BlockEntity("chest", (hit.x, hit.y, hit.z), {"slots": [None] * 27})
                st.put_entity(be)
            p.window = Window("chest_small", p.inventory, self.recipes, container=be.data["slots"])
            self._stop_holds()
            if self.rules.value("piglin.chest_open_angers_viewers") is True:
                self.anger_piglins(p.dim, (hit.x + 0.5, hit.y + 0.5, hit.z + 0.5), self.rules.num("piglin.gold_anger_radius"), reason="chest_opened", need_los=True)
            self.record("container_opened", pos=(hit.x, hit.y, hit.z), kind="chest")
            return True
        if d.bed:
            self._use_bed(hit)
            return True
        if d.name == "minecraft:end_portal_frame" and held is not None and held.item == "minecraft:ender_eye":
            m = st.get_meta(hit.x, hit.y, hit.z)
            if m & META_EYE:
                return True
            st.set_meta(hit.x, hit.y, hit.z, m | META_EYE)
            p.inventory.consume_held(1)
            self.play_sound("subtitles.block.end_portal_frame.fill", p.dim, (hit.x + 0.5, hit.y + 0.5, hit.z + 0.5))
            center = self.find_frame_portal(p.dim, hit.x, hit.y, hit.z)
            filled = self.frames_filled(p.dim, center) if center else None
            self.record("frame_filled", pos=(hit.x, hit.y, hit.z), filled=filled)
            if center is not None and filled == 12:
                self.activate_end_portal(p.dim, center)
            return True
        return False

    def _use_bed(self: "SimWorld", hit: BlockHit) -> None:
        p = self.player
        parts = self.bed_parts(p.dim, hit.x, hit.y, hit.z)
        if parts is None:
            return
        foot, head = parts
        if p.dim is not Dimension.OVERWORLD:
            st = self.store(p.dim)
            st.set(foot[0], foot[1], foot[2], 0)
            st.set(head[0], head[1], head[2], 0)
            st.remove_entity(*foot)
            self.record("bed_exploded", dim=p.dim.value, head=head)
            self.explode(p.dim, (head[0] + 0.5, head[1] + 0.5, head[2] + 0.5), self.rules.explosion_powers["bed"], source="bed", fire=True)
            return
        if math.dist(p.pos, (head[0] + 0.5, head[1], head[2] + 0.5)) > float(self.rules.player["bed_use_reach"]) + 0.5:
            self.chat("block.minecraft.bed.too_far_away")
            return
        st = self.store(p.dim)
        if self.blocks.SOLID[st.get(head[0], head[1] + 1, head[2])]:
            self.chat("block.minecraft.bed.obstructed")
            return
        # 1.16.1 ServerPlayer.startSleepInBed order: reach, obstruction, then the respawn
        # point (message only when it changes), then the daytime and monster refusals
        night = self.day_time >= self.rules.sleep_window_start
        daytime_sets = self.rules.value("bed.daytime_click_sets_spawn")
        if night or daytime_sets is True or daytime_sets == "require_respawn_message":
            old = p.spawn
            if old is None or old.dim is not p.dim or tuple(old.bed) != tuple(foot):
                p.spawn = SpawnPoint(p.dim, foot, self.tick, True)
                self.chat("block.minecraft.set_spawn")
                self.record("spawn_set", bed=foot, night=night)
        if not night:
            self.chat("block.minecraft.bed.no_sleep")
            return
        hb, vb = self.rules.refusal_box
        # the refusal box is centred on the bottom centre of the clicked bed's head block
        if self._monster_near_bed(head[0] + 0.5, head[1], head[2] + 0.5, hb, vb):
            self.chat("block.minecraft.bed.not_safe")
            return
        p.sleeping = 1
        p.x, p.y, p.z = foot[0] + 0.5, foot[1] + 0.5625, foot[2] + 0.5
        p.keys = KeyState()
        self.record("sleep_started")

    # -- item use -----------------------------------------------------------------------------------------------------
    def _place_cell(self: "SimWorld", hit: BlockHit | None) -> tuple[int, int, int] | None:
        if hit is None:
            return None
        st = self.store(self.player.dim)
        d = self.blocks.defs[hit.block]
        if d.replaceable and not d.fluid:
            return (hit.x, hit.y, hit.z)
        fx, fy, fz = hit.face
        if (fx, fy, fz) == (0, 0, 0):
            return None
        return (hit.x + fx, hit.y + fy, hit.z + fz)

    def _use_item(self: "SimWorld", held: SimStack, hit: BlockHit | None, first: bool) -> bool:
        p = self.player
        item = held.item
        idef = self.items.get(item)
        st = self.store(p.dim)
        reg = self.blocks
        if not first:
            if idef.places is not None and hit is not None:
                return self._place_block_item(held, idef.places, hit)
            return False
        if item == "minecraft:water_bucket":
            return self._empty_bucket(hit, reg.WATER)
        if item == "minecraft:lava_bucket":
            return self._empty_bucket(hit, reg.LAVA)
        if item == "minecraft:bucket":
            return self._fill_bucket()
        if item in ("minecraft:flint_and_steel", "minecraft:fire_charge"):
            cell = self._place_cell(hit)
            if cell is None:
                return False
            if st.get(*cell) not in (0,) and not reg.REPLACEABLE[st.get(*cell)]:
                return False
            if reg.FLUID[st.get(*cell)]:
                return False
            st.set(cell[0], cell[1], cell[2], reg.FIRE)
            self.play_sound("subtitles.item.flintandsteel.use", p.dim, (cell[0] + 0.5, cell[1] + 0.5, cell[2] + 0.5))
            if item == "minecraft:flint_and_steel":
                p.inventory.damage_held(1)
            else:
                p.inventory.consume_held(1)
            rec = self.try_light_portal(p.dim, *cell)
            if rec is None and p.dim is not Dimension.NETHER:
                self._schedule_fire_out(cell)
            return True
        if idef.places is not None and hit is not None:
            return self._place_block_item(held, idef.places, hit)
        if item == "minecraft:ender_eye":
            return self._throw_eye()
        if item == "minecraft:ender_pearl":
            self._throw_projectile("ender_pearl", self.rules.projectiles["ender_pearl"])
            p.inventory.consume_held(1)
            return True
        if item == "minecraft:snowball":
            self._throw_projectile("snowball", self.rules.projectiles["snowball"])
            p.inventory.consume_held(1)
            return True
        if item == "minecraft:splash_potion":
            self._throw_projectile("splash_potion", self.rules.projectiles["splash_potion"], data={"variant": held.variant})
            p.inventory.consume_held(1)
            return True
        if idef.food is not None:
            if p.hunger < int(self.rules.hunger["max_hunger"]) or item == "minecraft:golden_apple":
                p.use = UseState("eat", 0, item)
                return True
            return False
        if item == "minecraft:potion":
            p.use = UseState("drink", 0, item)
            return True
        if item == "minecraft:bow":
            if p.inventory.count("minecraft:arrow") > 0:
                p.use = UseState("bow", 0, item)
                return True
            return False
        if item == "minecraft:shield":
            p.use = UseState("shield")
            p.shield_ticks = 0
            return True
        if idef.armor_slot is not None:
            inv = p.inventory
            cur = inv.armor[idef.armor_slot]
            inv.armor[idef.armor_slot] = held
            inv.main[inv.selected] = cur
            self.record("armor_equipped", item=item, slot=idef.armor_slot)
            return True
        return False

    def _schedule_fire_out(self: "SimWorld", cell: tuple[int, int, int]) -> None:
        pass  # fire on non-netherrack burns out naturally in vanilla; the sim keeps it until broken

    def _place_block_item(self: "SimWorld", held: SimStack, block_name: str, hit: BlockHit) -> bool:
        p = self.player
        st = self.store(p.dim)
        reg = self.blocks
        cell = self._place_cell(hit)
        if cell is None:
            return False
        x, y, z = cell
        if y < 0 or y >= st.height:
            return False
        cur = st.get(x, y, z)
        if not reg.REPLACEABLE[cur]:
            return False
        bid = reg.id(block_name)
        d = reg.defs[bid]
        if d.solid:
            cell_box = AABB(x, y, z, x + 1, y + d.height, z + 1)
            if cell_box.intersects(p.box()):
                return False
            for e in self.entities_near(p.dim, (x + 0.5, y + 0.5, z + 0.5), 3.0):
                if e.category in ("monster", "creature", "misc") and e.kind not in ("item", "end_crystal") and cell_box.intersects(e.box()):
                    return False
        if block_name == "minecraft:torch" and not reg.SOLID[st.get(x, y - 1, z)] and hit.face == (0, 1, 0):
            return False
        if block_name == "minecraft:warped_fungus" and st.get(x, y - 1, z) not in reg.ids("minecraft:warped_nylium", "minecraft:crimson_nylium", "minecraft:netherrack", "minecraft:soul_soil", "minecraft:dirt", "minecraft:grass_block"):
            return False
        if d.bed:
            facing = _facing_index(p.yaw)
            dx, dz = ((0, 1), (-1, 0), (0, -1), (1, 0))[facing]
            hx, hz = x + dx, z + dz
            # 1.16.1 BedBlock.getPlacementState: only the head cell must be replaceable; BedBlock has no canPlaceAt, so a
            # bed floats (the End one-cycle's bed beside an obsidian column, one block off the ground)
            if not reg.REPLACEABLE[st.get(hx, y, hz)]:
                return False
            if AABB(hx, y, hz, hx + 1, y + d.height, hz + 1).intersects(p.box()):
                return False
            st.set(x, y, z, bid, facing)
            st.set(hx, y, hz, bid, facing | 4)
            st.put_entity(BlockEntity("bed", (x, y, z), {"color": "white", "head": (hx, y, hz)}))
        else:
            st.set(x, y, z, bid, 0)
            if d.entity == "furnace":
                st.put_entity(BlockEntity("furnace", (x, y, z), new_furnace_data()))
            elif d.entity == "chest":
                st.put_entity(BlockEntity("chest", (x, y, z), {"slots": [None] * 27}))
            self._gravity_update(p.dim, x, y, z)
        p.inventory.consume_held(1)
        self.record("block_placed", dim=p.dim.value, pos=(x, y, z), block=block_name)
        return True

    def _empty_bucket(self: "SimWorld", hit: BlockHit | None, fluid: int) -> bool:
        p = self.player
        st = self.store(p.dim)
        reg = self.blocks
        cell = self._place_cell(hit)
        if cell is None:
            return False
        x, y, z = cell
        cur = st.get(x, y, z)
        if not reg.REPLACEABLE[cur]:
            return False
        inv = p.inventory
        inv.main[inv.selected] = SimStack("minecraft:bucket", 1)
        if fluid == reg.WATER and p.dim is Dimension.NETHER:
            self.play_sound("subtitles.block.fire.extinguish", p.dim, (x + 0.5, y + 0.5, z + 0.5))
            self.record("water_evaporated", pos=cell)
            return True
        name = "water" if fluid == reg.WATER else "lava"
        # 1.16.1 BucketItem.emptyBucket: a replaceable fluid cell (lava under water, water under
        # lava) is simply replaced by a source of the poured fluid. Only the *neighbouring* lava
        # then solidifies through the mixing rule (FluidSim.on_change, fact fluid.mixing); the
        # poured cell itself stays water until scooped back. A lava source poured into a
        # water cell becomes obsidian at once if water still touches it on the top or a side.
        st.set(x, y, z, fluid, 0)
        if fluid == reg.WATER and p.fire_ticks > 0 and math.floor(p.x) == x and math.floor(p.z) == z:
            p.fire_ticks = 0
        self.play_sound(f"subtitles.item.bucket.empty_{name}", p.dim, (x + 0.5, y + 0.5, z + 0.5))
        self.record("bucket_emptied", fluid=name, pos=cell)
        return True

    def _fill_bucket(self: "SimWorld") -> bool:
        p = self.player
        st = self.store(p.dim)
        reg = self.blocks
        reach = float(self.rules.player["block_reach"])
        hit = raycast_blocks(st, p.eye(), p.look_vec(), reach, lambda b, m: b != 0 and (not reg.FLUID[b] or m == 0))
        if hit is None or not reg.FLUID[hit.block]:
            return False
        name = reg.FLUID[hit.block]
        st.set(hit.x, hit.y, hit.z, 0)
        inv = p.inventory
        held = inv.held
        assert held is not None
        filled = SimStack(f"minecraft:{name}_bucket", 1)
        if held.count > 1:
            held.count -= 1
            if inv.add(filled):
                self._throw_from_player(filled)
        else:
            inv.main[inv.selected] = filled
        self.play_sound(f"subtitles.item.bucket.fill_{name}", p.dim, (hit.x + 0.5, hit.y + 0.5, hit.z + 0.5))
        self.record("bucket_filled", fluid=name, pos=(hit.x, hit.y, hit.z))
        return True

    def _throw_projectile(self: "SimWorld", kind: str, cfg: dict[str, Any], data: dict[str, Any] | None = None) -> Projectile:
        p = self.player
        lx, ly, lz = p.look_vec()
        sp = float(cfg["speed"])
        ex, ey, ez = p.eye()
        # vanilla 1.16.1 ThrownEntity.setProperties adds the thrower's velocity (its y only when airborne): a pearl thrown
        # down by a falling player leaves at the fall speed plus its own (2026-11-10: without it, a pearl_down from high
        # up landed after the player in the sim, as it never does in the game)
        ivx = p.vx + getattr(p, "wvx", 0.0)
        ivz = p.vz + getattr(p, "wvz", 0.0)
        ivy = 0.0 if p.on_ground else p.vy
        proj = Projectile(kind, p.dim, ex, ey - 0.1, ez, lx * sp + ivx, ly * sp + ivy, lz * sp + ivz, owner="player", gravity=float(cfg.get("gravity", 0.0)), drag=float(cfg.get("drag", 1.0)), data=data)
        self.spawn(proj)
        self.play_sound(f"subtitles.entity.{kind}.throw", p.dim, p.pos)
        self.record("thrown", kind=kind, id=proj.id)
        return proj

    def _throw_eye(self: "SimWorld") -> bool:
        p = self.player
        if p.dim is not Dimension.OVERWORLD:
            return False
        sh = self.profile.nearest_stronghold(p.x, p.z)
        ox, oz = self.rules.eye_target_offset
        tx, tz = sh.chunk[0] * 16 + ox + 0.0, sh.chunk[1] * 16 + oz + 0.0
        e_cfg = self.rules.eye
        shatter = self.rng.stream("eyes").random() < self.rules.num("eye.shatter_chance")
        tid = len(self.eye_throws) + 1
        ex, ey, ez = p.eye()
        sink = self.rules.num("eye.sink_distance_blocks")
        eye = EyeOfEnder(p.dim, ex, ey, ez, (tx, tz), tid, max_flight=sink, sink_distance=sink, rise=float(e_cfg["rise_blocks"]), flight_ticks=int(e_cfg["flight_ticks"]), shatters=shatter, thrown_from=(p.x, p.y, p.z))
        self.spawn(eye)
        p.inventory.consume_held(1)
        self.eye_throws.append({"throw_id": tid, "entity": eye.id, "start_tick": self.tick, "from": (p.x, p.y, p.z), "target": (tx, tz), "rising": eye.rising, "outcome": "in_flight"})
        self.play_sound("subtitles.entity.ender_eye.launch", p.dim, p.pos)
        self.record("eye_thrown", throw_id=tid, rising=eye.rising, target=(tx, tz), distance=round(eye.horizontal_distance, 2))
        return True

    def _shoot_bow(self: "SimWorld", charge: int) -> None:
        p = self.player
        if charge < int(self.rules.projectiles["bow_min_charge_ticks"]):
            return
        if p.inventory.remove("minecraft:arrow", 1) < 1:
            return
        power = self.rules.bow_power(charge)
        speed = power * float(self.rules.projectiles["arrow"]["max_speed"])
        lx, ly, lz = p.look_vec()
        ex, ey, ez = p.eye()
        proj = Projectile("arrow", p.dim, ex, ey - 0.1, ez, lx * speed, ly * speed, lz * speed, owner="player", gravity=float(self.rules.projectiles["arrow"]["gravity"]), drag=float(self.rules.projectiles["arrow"]["drag"]), data={"crit": power >= 1.0})
        self.spawn(proj)
        p.inventory.damage_held(1)
        self.play_sound("subtitles.entity.arrow.shoot", p.dim, p.pos)
        self.record("arrow_shot", power=round(power, 3), id=proj.id)

    def _finish_consume(self: "SimWorld", u: UseState) -> None:
        p = self.player
        inv = p.inventory
        held = inv.held
        if held is None or held.item != u.item:
            return
        if u.kind == "eat":
            h, s = self.rules.foods[held.item]
            p.hunger = min(int(self.rules.hunger["max_hunger"]), p.hunger + h)
            p.saturation = min(float(p.hunger), p.saturation + s)
            if held.item == "minecraft:golden_apple":
                e = self.rules.effects
                p.absorption = max(p.absorption, float(e["golden_apple_absorption_hp"]))
                p.add_effect("absorption", int(e["golden_apple_absorption_ticks"]))
                p.add_effect("regeneration", int(e["golden_apple_regen_ticks"]), 1)
            self.play_sound("subtitles.entity.player.burp", p.dim, p.pos)
            self.record("ate", item=held.item, hunger=p.hunger, saturation=round(p.saturation, 2))
            inv.consume_held(1)
        elif u.kind == "drink":
            variant = held.variant or ""
            if "fire_resistance" in variant:
                ticks = int(self.rules.effects["long_fire_resistance_ticks" if variant.startswith("long") else "fire_resistance_ticks"])
                p.add_effect("fire_resistance", ticks)
                self.record("effect_applied", effect="fire_resistance", ticks=ticks, by="drink")
            inv.main[inv.selected] = SimStack("minecraft:glass_bottle", 1)


_PIE_DESCEND = {"blockEntities": True}


def _facing_index(yaw: float) -> int:
    """0 south, 1 west, 2 north, 3 east (cardinal the player faces)."""
    return int(math.floor(wrap_degrees(yaw) * 4.0 / 360.0 + 0.5)) & 3
