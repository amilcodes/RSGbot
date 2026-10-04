// Snapshot builder: adapter state + UI state -> one wire snapshot (protocol v1, snake_case).
//
// The wire format is the contract with rsg/bodies/state/protocol.py (pydantic, extra=forbid).
// Everything a line-of-sight snapshot carries is something a player at the same client could
// perceive: entities only when raycast-visible within the frustum and render distance, blocks only
// from rays inside the FOV (a visible-surface budget), the main inventory only while the inventory
// screen is open, effect timers only on the inventory screen, the F3 block only while F3 is open.
// A FULL snapshot (teacher / validation) adds a separate ``privileged`` object; the LOS part is
// identical in both modes so teacher labels never leak into student-shaped fields.

import { cameraBasis, entityVisibility, frustumTangents, viewDirection, visibleSurface } from './los.mjs'
import { clientLight, dayOf, entityCounts, targeted } from './f3.mjs'

export const PROTOCOL_VERSION = 1

const WINDOW_SCREEN = {
  'minecraft:generic_9x3': 'chest_small',
  'minecraft:generic_9x6': 'chest_large',
  'minecraft:crafting': 'crafting_table',
  'minecraft:furnace': 'furnace'
}

/**
 * Profiler name of a block's TICKING block entity, or null. The Shift+F3 pie chart's
 * ``root.tick.level.entities.blockEntities`` section lists the types of the block entities the
 * client world ticks: every tickable block entity in a loaded chunk, wherever the camera faces
 * (the client ticks spawner cages, chest lids, furnaces ... in all loaded chunks). Block entities
 * that do not tick in 1.16.1 (signs, beds, banners, barrels, end portals ...) never appear.
 */
export function tickingBlockEntityType (name) {
  if (name === 'spawner') return 'mob_spawner'
  if (name === 'chest' || name === 'trapped_chest' || name === 'ender_chest' || name === 'furnace' ||
      name === 'blast_furnace' || name === 'smoker' || name === 'hopper' || name === 'beacon' ||
      name === 'brewing_stand' || name === 'bell' || name === 'campfire' || name === 'soul_campfire' ||
      name === 'conduit' || name === 'end_gateway' || name === 'enchanting_table' || name === 'daylight_detector' ||
      name === 'beehive' || name === 'bee_nest') return name
  if (name === 'moving_piston') return 'piston'
  if (name.endsWith('shulker_box')) return 'shulker_box'
  if (name.endsWith('_head') || name.endsWith('_skull') || name.endsWith('_wall_head') || name.endsWith('_wall_skull')) return 'skull'
  return null
}

/** Block names whose block entity ticks (the adapter searches loaded chunks for these). */
export const TICKING_BLOCK_NAMES = [
  'spawner', 'chest', 'trapped_chest', 'ender_chest', 'furnace', 'blast_furnace', 'smoker', 'hopper', 'beacon',
  'brewing_stand', 'bell', 'campfire', 'soul_campfire', 'conduit', 'end_gateway', 'enchanting_table',
  'daylight_detector', 'beehive', 'bee_nest'
]

/**
 * The client profiler tree of the pie chart (the same section names as rsg.core.observation.PieChart
 * and the sim body): root > tick > level > entities > {regular, blockEntities > <types>}. Entry order
 * is fixed (a protocol client has no timings to sort by); ``blockEntities`` appears only while a
 * ticking block entity is loaded.
 */
export function pieChildren (path, blockEntityTypes) {
  const key = path.join('.')
  switch (key) {
    case 'root': return ['tick', 'gameRenderer', 'sound']
    case 'root.tick': return ['level', 'connection']
    case 'root.tick.level': return ['entities', 'chunkSource', 'tickPending']
    case 'root.tick.level.entities': return blockEntityTypes.size > 0 ? ['regular', 'blockEntities'] : ['regular']
    case 'root.tick.level.entities.blockEntities': return [...blockEntityTypes].sort()
    default: return []
  }
}

export function pieNavigate (path, digit, blockEntityTypes) {
  if (digit === 0) return path.length > 1 ? path.slice(0, -1) : path
  const children = pieChildren(path, blockEntityTypes)
  const child = children[digit - 1]
  return child === undefined ? path : [...path, child]
}

function effectsFor (self, inventoryScreen) {
  if (!self.effects) return null
  return self.effects.map((e) => ({
    id: `minecraft:${e.name}`,
    amplifier: inventoryScreen ? e.amplifier : null,
    duration_ticks: inventoryScreen ? e.durationTicks : null
  }))
}

function screenOf (adapter, ui, self) {
  const bare = (type) => ({ type, title: null, slots: null, cursor: null, recipe_book_open: null })
  if (self && self.dead) return bare('death')
  if (ui.frozen) return bare(ui.pauseVariant === 'f3_esc' ? 'pause_f3esc' : 'pause_menu')
  const win = adapter.openWindow()
  if (win) {
    const slots = {}
    win.slots.forEach((s, i) => { slots[String(i)] = s })
    const type = WINDOW_SCREEN[win.type] || 'unknown'
    const book = type === 'crafting_table' || type === 'furnace' ? ui.recipeBookOpen : null
    return { type, title: win.title ?? null, slots, cursor: win.cursor ?? null, recipe_book_open: book }
  }
  if (ui.inventoryOpen) {
    const slots = {}
    adapter.inventorySlots().forEach((s, i) => { slots[String(i)] = s })
    return { type: 'inventory', title: null, slots, cursor: adapter.cursorItem() ?? null, recipe_book_open: ui.recipeBookOpen }
  }
  return bare('in_game')
}

/**
 * Build one snapshot.
 * @param adapter  world adapter (MineflayerAdapter or FakeWorld)
 * @param ui       bridge UI state (f3Open, hitboxes, pie, inventoryOpen, recipeBookOpen, frozen, pauseVariant, seq,
 *                 tick, chat, sounds, death, surfaceCache, surfaceTick)
 * @param cfg      session config from hello (camera, los, render, f3, windows)
 * @param mode     'los' | 'full'
 */
export function buildSnapshot (adapter, ui, cfg, mode) {
  ui.seq += 1
  const base = {
    v: PROTOCOL_VERSION,
    seq: ui.seq,
    tick: adapter.ready() ? adapter.time().age : null,
    server_tick: adapter.ready() ? adapter.serverAge() : null,
    frozen: ui.frozen,
    mode,
    spawned: adapter.ready(),
    camera: { fov_deg: cfg.camera.fov_deg, width: cfg.camera.width, height: cfg.camera.height }
  }
  if (!adapter.ready()) {
    return { ...base, dimension: null, player: null, hotbar: null, offhand: null, screen: null, f3: null, entities: [], blocks: [], void_rays: [], sounds: [], chat: [], bossbars: [], death: null, pie: null, hitboxes: ui.hitboxes, privileged: null }
  }
  const self = adapter.self()
  const eyeHeight = self.sneaking ? cfg.player.eye_height_sneaking : cfg.player.eye_height
  const eye = [self.pos[0], self.pos[1] + eyeHeight, self.pos[2]]
  const basis = cameraBasis(self.yaw, self.pitch)
  const tan = frustumTangents(cfg.camera.fov_deg, cfg.camera.width / cfg.camera.height)
  const classify = memoClassifier(adapter)
  const renderDistance = adapter.renderDistance()
  const render = { base: cfg.render.entity_base, scaling: cfg.render.entity_scaling, maxDistance: null }

  // -- entities (line of sight) ---------------------------------------------------------------
  const all = adapter.entities()
  const entities = []
  for (const e of all) {
    if (e.id === self.id) continue
    const vis = entityVisibility(eye, basis, tan, e, render, classify)
    if (vis.visibleFraction <= 0) continue
    entities.push(wireEntity(e, vis.visibleFraction))
  }

  // -- visible surface (rays inside the FOV, budgeted) ------------------------------------------
  const every = Math.max(1, cfg.los.surface_every_ticks | 0)
  if (!ui.surfaceCache || ui.tickCount - ui.surfaceTick >= every || ui.surfaceDirty) {
    const maxDist = Math.min(cfg.los.max_dist, renderDistance != null ? renderDistance * 16 : cfg.los.max_dist)
    ui.surfaceCache = visibleSurface(eye, basis, tan, classify, {
      gridW: cfg.los.grid_w, gridH: cfg.los.grid_h, maxDist, budget: cfg.los.budget, minY: adapter.minY()
    })
    ui.surfaceTick = ui.tickCount
    ui.surfaceDirty = false
  }
  const surface = ui.surfaceCache

  // -- F3 ---------------------------------------------------------------------------------------
  let f3 = { open: false }
  if (ui.f3Open) {
    const counts = entityCounts(eye, basis, tan, all, self.id, render)
    const feet = [Math.floor(self.pos[0]), Math.floor(self.pos[1]), Math.floor(self.pos[2])]
    const light = adapter.lightAt(...feet)
    const t = targeted(eye, viewDirection(self.yaw, self.pitch), cfg.f3.targeted_range, (x, y, z) => adapter.blockName(x, y, z))
    const time = adapter.time()
    const sp = adapter.serverF3 ? adapter.serverF3() : null
    const localDifficulty = sp ? sp.local_difficulty ?? null : null
    f3 = {
      open: true,
      entities_rendered: counts.rendered,
      entities_loaded: counts.loaded,
      render_distance: renderDistance,
      mob_counts: sp ? sp.mob_counts ?? null : null,
      spawn_chunks: sp ? sp.spawn_chunks ?? null : null,
      light_client: light ? clientLight(light.sky, light.block) : null,
      light_sky: light ? light.sky : null,
      light_block: light ? light.block : null,
      biome: adapter.biomeAt(...feet),
      // "Local Difficulty: a // b (Day d)" is one overlay line: the day is reported with it or not at all.
      local_difficulty: localDifficulty,
      day: localDifficulty != null ? dayOf(time.timeOfDay, cfg.f3.day_ticks) : null,
      targeted_block: t.block,
      targeted_fluid: t.fluid
    }
  }

  // -- pie chart (Shift+F3; drawn only with the debug overlay open) -------------------------------
  let pie = null
  if (ui.pie.open && ui.f3Open) {
    const types = pieTypes(adapter, ui, cfg)
    pie = { open: true, path: [...ui.pie.path], entries: pieChildren(ui.pie.path, types).map((name, i) => ({ name, index: i + 1 })) }
  }

  const inv = adapter.inventorySlots()
  const screen = screenOf(adapter, ui, self)
  const inventoryScreen = screen.type === 'inventory'
  const now = ui.tickCount
  const snap = {
    ...base,
    dimension: adapter.dimension(),
    player: {
      pos: self.pos,
      vel: self.vel,
      yaw: self.yaw,
      pitch: self.pitch,
      on_ground: self.onGround,
      eye_height: eyeHeight,
      sneaking: self.sneaking,
      sprinting: self.sprinting,
      health: self.health,
      absorption: self.absorption,
      food: self.food,
      air_ticks: self.air,
      armor: self.armor,
      xp_level: self.xpLevel,
      selected_slot: adapter.selectedSlot(),
      on_fire: self.onFire,
      eye_in_lava: eyeIn(adapter, eye, 'lava'),
      eye_in_water: eyeIn(adapter, eye, 'water'),
      vehicle: self.vehicle,
      effects: effectsFor(self, inventoryScreen),
      attack_ticks_since: ui.lastAttackTick == null ? null : now - ui.lastAttackTick,
      attack_speed: self.attackSpeed,
      dead: self.dead
    },
    hotbar: inv.slice(36, 45),
    offhand: inv[45] ?? null,
    screen,
    f3,
    entities,
    blocks: surface.blocks,
    void_rays: surface.voidRays.slice(0, cfg.los.max_void_rays).map((r) => ({ dir: r.dir, distance: r.distance })),
    sounds: ui.sounds.filter((s) => now - s.tick <= cfg.windows.sound_ticks).map((s) => ({
      name: s.name, sound_id: s.id, category: s.category, pos: s.pos, volume: s.volume, pitch: s.pitch, age_ticks: now - s.tick
    })),
    chat: ui.chat.filter((c) => now - c.tick <= cfg.windows.chat_ticks).map((c) => ({
      text: c.text, kind: c.kind, translate: c.translate, args: c.args, age_ticks: now - c.tick
    })),
    bossbars: adapter.bossBars(),
    death: ui.death,
    pie,
    hitboxes: ui.hitboxes,
    privileged: null
  }
  if (mode === 'full') snap.privileged = privilegedLabels(adapter, all, self, inv)
  return snap
}

function memoClassifier (adapter) {
  const memo = new Map()
  return (x, y, z) => {
    const key = `${x},${y},${z}`
    if (memo.has(key)) return memo.get(key)
    const v = adapter.classify(x, y, z)
    memo.set(key, v)
    return v
  }
}

function eyeIn (adapter, eye, fluid) {
  const n = adapter.blockName(Math.floor(eye[0]), Math.floor(eye[1]), Math.floor(eye[2]))
  return n == null ? null : n === fluid
}

export function wireEntity (e, visibleFraction) {
  return {
    id: e.id,
    name: e.name,
    kind: e.kind,
    pos: e.pos,
    vel: e.vel ?? null,
    yaw: e.yaw ?? null,
    pitch: e.pitch ?? null,
    width: e.width,
    height: e.height,
    item: e.item ?? null,
    tags: e.tags ?? [],
    visible_fraction: visibleFraction
  }
}

/** The pie's block-entity types, re-scanned when older than ``cfg.pie.refresh_ticks`` (or never scanned). */
export function pieTypes (adapter, ui, cfg) {
  if (ui.pie.typesTick == null || ui.tickCount - ui.pie.typesTick >= cfg.pie.refresh_ticks) {
    ui.pie.types = loadedTickingTypes(adapter)
    ui.pie.typesTick = ui.tickCount
  }
  return ui.pie.types
}

/** Types of the ticking block entities in every loaded chunk (camera direction does not matter). */
function loadedTickingTypes (adapter) {
  const types = new Set()
  for (const be of adapter.loadedBlockEntities(TICKING_BLOCK_NAMES)) {
    const type = tickingBlockEntityType(be.name)
    if (type !== null) types.add(type)
  }
  return types
}

function privilegedLabels (adapter, all, self, inv) {
  return {
    saturation: self.saturation ?? null,
    entities: all.filter((e) => e.id !== self.id).map((e) => wireEntity(e, 1)),
    inventory: inv,
    effects: (self.effects || []).map((e) => ({ id: `minecraft:${e.name}`, amplifier: e.amplifier, duration_ticks: e.durationTicks })),
    world_age: adapter.time().age,
    time_of_day: adapter.time().timeOfDay
  }
}
