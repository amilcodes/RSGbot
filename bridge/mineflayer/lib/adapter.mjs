// MineflayerAdapter: the bridge adapter interface over a real mineflayer bot (see fakeworld.mjs for
// the interface listing). UNTESTED against a live 1.16.1 server in this repository: every method
// is written against the mineflayer 4.39 / minecraft-data 1.16.1 APIs and exercised only through
// the FakeWorld double. Entity-metadata indices used for tags and absorption are 1.16.1 layouts
// and are marked untested in lib/metadata.mjs.
//
// Fidelity rules: actions are the packets the vanilla client sends for the same key or button
// (drop = block_dig status 4/3, swap = status 6, recipe book = craft_recipe_request, right click =
// use_entity / block_place / use_item in the vanilla precedence), the camera is set per tick by
// BridgeCore's slew through bot.look (which moves in whole sensitivity steps, like a mouse), and
// nothing reads server-only state. Server commands (Carpet tick freeze, mob caps, the mirror's
// spectate) go through RCON (lib/infra.mjs), never through the bot's chat.

import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import { MARK, PASS, STOP } from './los.mjs'
import { isVehicle, itemUsesOnBlock, useDecision } from './core.mjs'
import { entityTags, ABSORPTION_INDEX, AIR_INDEX, FLAGS_INDEX } from './metadata.mjs'

const require = createRequire(import.meta.url)

/** SoundCategory enum order of the 1.16 protocol. */
export const SOUND_CATEGORIES = ['master', 'music', 'record', 'weather', 'block', 'hostile', 'neutral', 'player', 'ambient', 'voice']
const FACE_VECTORS = [[0, -1, 0], [0, 1, 0], [0, 0, -1], [0, 0, 1], [-1, 0, 0], [1, 0, 0]]
const SEE_THROUGH = /(glass|leaves|ice$|^spawner$|^barrier$|iron_bars|^scaffolding$|^cobweb$)/
const INTERACTIVE = /(chest|crafting_table|furnace|smoker|_bed$|_door$|trapdoor|fence_gate|lever|_button$|anvil|barrel|enchanting_table|brewing_stand|respawn_anchor|smithing_table|lectern|loom|stonecutter|grindstone|cartography_table|beacon|hopper|dispenser|dropper|shulker_box)/

/** Lower snake_case of a minecraft-data CamelCase effect name ("FireResistance" -> "fire_resistance"). */
export function effectId (name) {
  return name.replace(/([a-z0-9])([A-Z])/g, '$1_$2').toLowerCase()
}

/** Attribute value with modifiers (operations: 0 add, 1 multiply base, 2 multiply total). */
export function attributeValue (attr) {
  if (!attr) return null
  let base = attr.value
  const mods = attr.modifiers || []
  for (const m of mods) if (m.operation === 0) base += m.amount
  let v = base
  for (const m of mods) if (m.operation === 1) v += base * m.amount
  for (const m of mods) if (m.operation === 2) v *= 1 + m.amount
  return v
}

function wireItem (item) {
  if (!item) return null
  const out = { item: `minecraft:${item.name}`, count: item.count }
  if (item.durabilityUsed != null && item.maxDurability) out.damage = item.durabilityUsed
  return out
}

function textOf (msg) {
  if (msg == null) return null
  if (typeof msg === 'string') {
    try { return textOf(JSON.parse(msg)) } catch { return msg }
  }
  if (typeof msg.toString === 'function' && msg.constructor && msg.constructor.name === 'ChatMessage') return msg.toString()
  if (typeof msg === 'object' && msg.text !== undefined) return String(msg.text) + (msg.extra || []).map(textOf).join('')
  return String(msg)
}

export class MineflayerAdapter extends EventEmitter {
  /**
   * @param bot mineflayer bot (createBot result)
   * @param opts {
   *   registries: object|null (server data-generator registries.json),
   *   cfgRef: () => session cfg,
   *   infra: ServerInfra|null (RCON commands),
   *   allowFreeze: boolean (Carpet tick freeze as the pause actuator),
   *   allowCommands: boolean (mob caps for F3, the mirror's spectate),
   *   mobcapsEveryMs / mobcapsMaxAgeMs: refresh period and staleness limit of the mob-cap query (harness),
   *   setTimer / clearTimer: timer functions (tests) }
   */
  constructor (bot, opts = {}) {
    super()
    this.bot = bot
    this.mcData = require('minecraft-data')('1.16.1')
    this.soundNames = soundRegistry(opts.registries)
    this.cfgRef = opts.cfgRef || (() => null)
    this.infra = opts.infra ?? null
    this.allowFreeze = !!opts.allowFreeze
    this.allowCommands = !!opts.allowCommands
    this.mobcapsEveryMs = opts.mobcapsEveryMs ?? 1000
    this.mobcapsMaxAgeMs = opts.mobcapsMaxAgeMs ?? 3000
    this.setTimer = opts.setTimer ?? setInterval
    this.clearTimer = opts.clearTimer ?? clearInterval
    this.spawned = false
    this.clsCache = new Map()
    this.ageAt = { age: null, tick: 0 }
    this.tickCount = 0
    this.viewDistance = opts.viewDistance ?? null
    this.yRange = null
    this.timePacketTicks = null
    this._frozen = false
    this._freezeSupported = false
    this._frozenTimer = null
    this._mobcaps = null // {dimension, at, mob_counts, spawn_chunks}
    this._mobcapsInFlight = false
    bot.once('spawn', () => { this.spawned = true })
    bot.on('physicsTick', () => this._tick())
    bot.on('time', () => {
      const age = Number(bot.time.age)
      if (age !== this.ageAt.age) this.ageAt = { age, tick: this.tickCount }
    })
    bot.on('death', () => this.emit('death'))
    bot.on('respawn', () => this.emit('respawn'))
    bot.on('message', (msg, position) => {
      const kind = position === 'game_info' ? 'actionbar' : position === 'system' ? 'system' : 'chat'
      this.emit('chat', {
        text: msg.toString(),
        kind,
        translate: msg.translate ?? null,
        args: (msg.with || []).map((a) => (a && a.translate) ? a.translate : String(a))
      })
    })
    bot.on('title', (text, type) => {
      if (type === 'title') this.emit('chat', { text: textOf(text), kind: 'title', translate: null, args: [] })
    })
    bot._client.on('named_sound_effect', (p) => this._sound(p.soundName, null, p))
    bot._client.on('sound_effect', (p) => this._sound(null, p.soundId, p))
  }

  _tick () {
    this.tickCount += 1
    this._maybeRefreshMobcaps()
    this.emit('tick')
  }

  _sound (name, id, p) {
    const resolved = name ?? (id != null ? this.soundNames.get(id) ?? null : null)
    this.emit('sound', {
      name: resolved == null ? null : (resolved.startsWith('minecraft:') ? resolved.slice(10) : resolved),
      id: id ?? null,
      category: SOUND_CATEGORIES[p.soundCategory] ?? null,
      pos: [p.x / 8, p.y / 8, p.z / 8],
      volume: p.volume,
      pitch: p.pitch
    })
  }

  // -- perception ----------------------------------------------------------------------------------
  ready () { return this.spawned && !!this.bot.entity }

  version () {
    let mf = null
    try { mf = require('mineflayer/package.json').version } catch { mf = null }
    return { kind: 'mineflayer', game: this.bot.version ?? '1.16.1', mineflayer: mf, username: this.bot.username }
  }

  self () {
    const b = this.bot
    const e = b.entity
    const md = e.metadata || []
    const attrs = e.attributes || {}
    const effects = Object.values(e.effects || {}).map((fx) => {
      const data = this.mcData.effects[fx.id]
      return { name: data ? effectId(data.name) : `unknown_${fx.id}`, amplifier: fx.amplifier, durationTicks: fx.duration }
    })
    const armorAttr = attrs['minecraft:generic.armor'] || attrs['generic.armor']
    const speedAttr = attrs['minecraft:generic.attack_speed'] || attrs['generic.attack_speed']
    const armor = attributeValue(armorAttr)
    return {
      id: e.id,
      pos: [e.position.x, e.position.y, e.position.z],
      vel: [e.velocity.x, e.velocity.y, e.velocity.z],
      yaw: e.yaw,
      pitch: e.pitch,
      onGround: e.onGround,
      sneaking: b.getControlState('sneak'),
      sprinting: b.getControlState('sprint'),
      health: b.health ?? null,
      absorption: typeof md[ABSORPTION_INDEX] === 'number' ? md[ABSORPTION_INDEX] : null,
      food: b.food ?? null,
      saturation: b.foodSaturation ?? null,
      air: typeof md[AIR_INDEX] === 'number' ? md[AIR_INDEX] : null,
      armor: armor == null ? null : Math.floor(armor),
      xpLevel: b.experience ? b.experience.level : null,
      onFire: typeof md[FLAGS_INDEX] === 'number' ? (md[FLAGS_INDEX] & 0x01) !== 0 : null,
      effects,
      vehicle: b.vehicle ? b.vehicle.name : null,
      attackSpeed: attributeValue(speedAttr),
      dead: (b.health ?? 1) <= 0
    }
  }

  dimension () {
    const d = this.bot.game && this.bot.game.dimension
    if (!d) return null
    return d.startsWith('minecraft:') ? d : `minecraft:${d}`
  }

  /** Session config from hello (world y range). */
  configure (cfg) {
    this.yRange = cfg && cfg.world ? [cfg.world.min_y, cfg.world.max_y] : null
    this.timePacketTicks = cfg && cfg.world ? cfg.world.time_packet_ticks : null
  }

  _outsideY (y) {
    return this.yRange !== null && (y < this.yRange[0] || y > this.yRange[1])
  }

  blockName (x, y, z) {
    if (this._outsideY(y)) return 'air'
    const id = this.bot.world.getBlockStateId({ x, y, z })
    if (id == null) return null
    const blk = this.mcData.blocksByStateId[id]
    return blk ? blk.name : null
  }

  classify (x, y, z) {
    if (this._outsideY(y)) return { kind: PASS, name: 'air' }
    const id = this.bot.world.getBlockStateId({ x, y, z })
    if (id == null) return null
    let cls = this.clsCache.get(id)
    if (cls === undefined) {
      cls = classifyBlock(this.mcData.blocksByStateId[id])
      this.clsCache.set(id, cls)
    }
    return cls
  }

  entities () {
    const out = []
    for (const e of Object.values(this.bot.entities)) {
      if (!e || !e.position) continue
      const item = e.name === 'item' && typeof e.getDroppedItem === 'function' ? wireItem(e.getDroppedItem()) : null
      out.push({
        id: e.id,
        name: e.name ?? e.type ?? 'unknown',
        kind: e.type ?? 'other',
        pos: [e.position.x, e.position.y, e.position.z],
        vel: e.velocity ? [e.velocity.x, e.velocity.y, e.velocity.z] : null,
        yaw: e.yaw ?? null,
        pitch: e.pitch ?? null,
        width: e.width ?? 0.6,
        height: e.height ?? 1.8,
        item,
        tags: entityTags(e.name, e.metadata || [])
      })
    }
    return out
  }

  /** Blocks named ``names`` in every chunk the client has loaded (positions and names). */
  loadedBlockEntities (names) {
    const ids = names.map((n) => this.mcData.blocksByName[n]).filter(Boolean).map((b) => b.id)
    const { Vec3 } = require('vec3')
    const e = this.bot.entity
    // Loaded columns reach the server's view distance around the player (plus the edge column).
    const chunks = (this.viewDistance ?? 32) + 2
    const found = this.bot.findBlocks({ matching: ids, maxDistance: chunks * 16 * Math.SQRT2, count: 4096, point: new Vec3(e.position.x, e.position.y, e.position.z) })
    return found.map((p) => ({ pos: [p.x, p.y, p.z], name: this.blockName(p.x, p.y, p.z) })).filter((b) => b.name)
  }

  inventorySlots () {
    const slots = this.bot.inventory.slots
    return Array.from({ length: 46 }, (_, i) => wireItem(slots[i]))
  }

  selectedSlot () { return this.bot.quickBarSlot }

  openWindow () {
    const w = this.bot.currentWindow
    if (!w) return null
    return { type: w.type, title: textOf(w.title), slots: w.slots.map(wireItem), cursor: wireItem(w.selectedItem) }
  }

  cursorItem () { return wireItem(this.bot.inventory.selectedItem) }

  time () {
    const t = this.bot.time
    // Server time packets arrive once per packet interval; in between, local physics ticks are
    // added (capped at one interval, so a stalled server stops the count). While frozen nothing is
    // interpolated, and the count never goes backwards. This interpolated age orders snapshots and
    // ages chat/sounds; the exact samples are serverAge() (snapshot ``server_tick``).
    let age = null
    if (this.ageAt.age != null) {
      const cap = this.timePacketTicks ?? 0
      age = this.ageAt.age + (this._frozen ? 0 : Math.min(cap, this.tickCount - this.ageAt.tick))
      if (this._lastAge != null && age < this._lastAge) age = this._lastAge
      this._lastAge = age
    }
    return { age, timeOfDay: t && t.timeOfDay != null ? Number(t.timeOfDay) : null }
  }

  lightAt (x, y, z) {
    const w = this.bot.world
    const sky = w.getSkyLight({ x, y, z })
    const block = w.getBlockLight({ x, y, z })
    if (sky == null || block == null) return null
    return { sky, block }
  }

  biomeAt (x, y, z) {
    const id = this.bot.world.getBiome({ x, y, z })
    const b = id == null ? null : this.mcData.biomes[id]
    return b ? `minecraft:${b.name}` : null
  }

  bossBars () {
    return (this.bot.bossBars || []).map((bar) => ({ name: textOf(bar.title) ?? '', fraction: Math.max(0, Math.min(1, bar.health)), color: bar.color ?? null }))
  }

  minY () { return this.yRange ? this.yRange[0] : 0 }
  renderDistance () { return this.viewDistance }

  /** World age of the last server time packet (an exact sample, up to one packet interval old). */
  serverAge () { return this.ageAt.age }

  /**
   * Single-player F3 numbers from the server (@untested): the per-group mob counts of the "SC:"
   * line, from Carpet ``spawn mobcaps`` over RCON (bridge --allow-commands), refreshed about once a
   * second and dropped when stale or from another dimension. Null without a provider.
   */
  serverF3 () {
    const m = this._mobcaps
    if (!m || m.dimension !== this.dimension() || Date.now() - m.at > this.mobcapsMaxAgeMs) return null
    return { mob_counts: m.mob_counts, spawn_chunks: m.spawn_chunks, local_difficulty: null }
  }

  _maybeRefreshMobcaps () {
    if (!this.allowCommands || !this.infra || this._mobcapsInFlight || this._frozen) return
    const last = this._mobcaps ? this._mobcaps.at : 0
    if (Date.now() - last < this.mobcapsEveryMs) return
    const dimension = this.dimension()
    if (!dimension) return
    this._mobcapsInFlight = true
    this.infra.mobcaps(dimension).then((r) => {
      this._mobcaps = r ? { dimension, at: Date.now(), ...r } : null
    }, () => { this._mobcaps = null }).finally(() => { this._mobcapsInFlight = false })
  }

  // -- actuation ----------------------------------------------------------------------------------
  /** Camera through bot.look: whole 0.15 degree steps, a sub-step change is ignored (a mouse at 100%). */
  setLook (yaw, pitch) { this.bot.look(yaw, pitch, true) }
  setControl (name, value) { this.bot.setControlState(name, value) }
  clearControls () { this.bot.clearControlStates() }

  _reach () {
    const cfg = this.cfgRef()
    return { block: cfg.player.block_reach, entity: cfg.player.entity_reach }
  }

  attackPress () {
    const reach = this._reach()
    const ent = this.bot.entityAtCursor(reach.entity)
    if (ent) {
      this.bot.attack(ent)
      return { target: 'entity', entity_id: ent.id }
    }
    if (this.attackContinue()) {
      const block = this.bot.targetDigBlock
      return { target: 'block', block: block ? [block.position.x, block.position.y, block.position.z] : null }
    }
    this.bot.swingArm()
    return { target: 'none' }
  }

  /** Held left button: start breaking the block under the crosshair, if any. */
  attackContinue () {
    const block = this.bot.blockAtCursor(this._reach().block)
    if (!block || !this.bot.canDigBlock(block)) return false
    this.bot.dig(block, 'ignore').catch(() => {})
    return true
  }

  isDigging () { return !!this.bot.targetDigBlock }

  attackRelease () {
    if (this.bot.targetDigBlock) this.bot.stopDigging()
  }

  usePress () {
    const reach = this._reach()
    const ent = this.bot.entityAtCursor(reach.entity)
    const block = ent ? null : this.bot.blockAtCursor(reach.block)
    const held = this.bot.heldItem
    const props = block && typeof block.getProperties === 'function' ? block.getProperties() : {}
    const decision = useDecision({
      targetEntity: ent ? (ent.name ?? 'unknown') : null,
      targetBlock: !!block,
      targetInteractive: !!block && INTERACTIVE.test(block.name),
      holdingBlockItem: !!held && !!this.mcData.blocksByName[held.name],
      holdingItem: !!held,
      itemUsesOnBlock: !!held && !!block && itemUsesOnBlock(held.name, block.name, props),
      sneaking: this.bot.getControlState('sneak')
    })
    const { Vec3 } = require('vec3')
    const face = () => new Vec3(...(FACE_VECTORS[block.face] || [0, 1, 0]))
    if (decision.startsWith('interact_entity')) {
      if (isVehicle(ent.name)) this.bot.mount(ent)
      else this.bot.activateEntity(ent).catch(() => {})
      if (decision.endsWith('+use_item')) this.bot.activateItem(false)
      return { target: 'entity', entity_id: ent.id, action: decision }
    }
    if (decision === 'activate_block' || decision === 'use_on_block') this.bot.activateBlock(block, face()).catch(() => {})
    else if (decision === 'place') this.bot.placeBlock(block, face()).catch(() => {})
    else if (decision === 'use_item') this.bot.activateItem(false)
    return { target: block ? 'block' : 'none', action: decision }
  }

  isUsingItem () { return !!this.bot.usingHeldItem }

  useRelease () {
    if (this.bot.usingHeldItem) this.bot.deactivateItem()
  }

  selectSlot (i) { this.bot.setQuickBarSlot(i) }
  drop (stack) { this.bot._client.write('block_dig', { status: stack ? 3 : 4, location: { x: 0, y: 0, z: 0 }, face: 0 }) }
  swapOffhand () { this.bot._client.write('block_dig', { status: 6, location: { x: 0, y: 0, z: 0 }, face: 0 }) }

  async closeScreen () {
    const w = this.bot.currentWindow
    this.bot.closeWindow(w || this.bot.inventory)
  }

  async clickWindow (slot, button, shift) { await this.bot.clickWindow(slot, button, shift ? 1 : 0) }
  async respawn () { this.bot.respawn() }

  /**
   * Recipe-book crafting (@untested): ``count`` single requests (one click on the recipe each,
   * waiting for the window update in between), or one craft-all request (shift-click) when ``all``.
   * Returns the number of requests sent; the result is observed in the next screen read.
   */
  async craft (item, count, all = false, settleMs = 1000) {
    const w = this.bot.currentWindow || this.bot.inventory
    const n = all ? 1 : count
    for (let i = 0; i < n; i++) {
      const updated = waitForUpdate(w, settleMs)
      this.bot._client.write('craft_recipe_request', { windowId: w.id, recipe: item, makeAll: !!all })
      await updated
    }
    return n
  }

  setRenderDistance (n) {
    this.viewDistance = n
    this.bot.setSettings({ viewDistance: this.viewDistance })
    return this.viewDistance
  }

  // -- pause-tier freeze (Carpet over RCON, @untested) -----------------------------------------------
  /**
   * Startup probe: freeze is supported only when --allow-freeze is set, RCON answers and
   * ``tick freeze status`` is understood. A server found frozen is reported as frozen.
   */
  async probeFreeze () {
    if (!this.allowFreeze || !this.infra) return false
    const status = await this.infra.freezeStatus()
    this._freezeSupported = status !== null
    if (status === true) this._enterFrozen()
    return this._freezeSupported
  }

  supportsFreeze () { return this._freezeSupported }
  isFrozen () { return this._frozen }

  /** Carpet's freeze leaves the player's own tick running (fire, air, effects, flight checks). */
  freezeStopsPlayer () { return false }

  _enterFrozen () {
    this._frozen = true
    this.bot.physicsEnabled = false // no movement packets: nothing for the server to simulate
    this.bot.clearControlStates()
    // mineflayer emits physicsTick only with physics on; keep the bridge ticking while frozen.
    if (this._frozenTimer === null) this._frozenTimer = this.setTimer(() => this._tick(), 50)
  }

  _leaveFrozen () {
    this._frozen = false
    if (this._frozenTimer !== null) this.clearTimer(this._frozenTimer)
    this._frozenTimer = null
    this.bot.physicsEnabled = true
  }

  /**
   * Freeze or unfreeze with the explicit Carpet form and read the state back. Resolves
   * {confirmed, status}; nothing is recorded unless the server confirmed the requested state.
   */
  async setFrozen (frozen) {
    if (!this.infra) return { confirmed: false, status: null }
    const physicsBefore = this.bot.physicsEnabled
    if (frozen) {
      this.bot.physicsEnabled = false // stop moving before the server stops, not after
      this.bot.clearControlStates()
    }
    let status = null
    try {
      status = await this.infra.setFreeze(frozen)
    } catch (err) {
      status = null
    }
    if (status === frozen) {
      if (frozen) this._enterFrozen()
      else this._leaveFrozen()
      return { confirmed: true, status }
    }
    if (frozen && !this._frozen) this.bot.physicsEnabled = physicsBefore
    if (status === true && !this._frozen) this._enterFrozen() // the server is frozen whatever we asked
    if (status === false && this._frozen) this._leaveFrozen()
    return { confirmed: false, status }
  }

  async spectate (player) {
    if (!this.infra || !this.allowCommands) throw new Error('mirror attach needs RCON and --allow-commands')
    await this.infra.spectate(this.bot.username, player)
  }
}

/** Resolve on the window's next slot update, or after ``ms``. */
function waitForUpdate (window, ms) {
  return new Promise((resolve) => {
    let timer = null
    const done = () => { clearTimeout(timer); if (window.removeListener) window.removeListener('updateSlot', done); resolve() }
    timer = setTimeout(done, ms)
    if (window.once) window.once('updateSlot', done)
  })
}

/** LOS class of a minecraft-data block record. */
export function classifyBlock (blk) {
  if (!blk) return null
  const name = blk.name
  if (name === 'lava') return { kind: STOP, name }
  if (name === 'water' || name === 'fire' || name === 'soul_fire' || name === 'bubble_column') return { kind: MARK, name }
  if (blk.boundingBox === 'empty') return { kind: PASS, name }
  if (blk.transparent && SEE_THROUGH.test(name)) return { kind: PASS, name }
  return { kind: STOP, name }
}

/** id -> sound event name from the server data generator's registries.json (sound_event registry). */
export function soundRegistry (registries) {
  const map = new Map()
  const entries = registries && registries['minecraft:sound_event'] && registries['minecraft:sound_event'].entries
  if (!entries) return map
  for (const [name, v] of Object.entries(entries)) map.set(v.protocol_id, name)
  return map
}
