// FakeWorld: a deterministic toy world implementing the bridge adapter interface.
//
// TEST DOUBLE. Used by the node tests and by ``node bridge.mjs --world fake`` (the cross-process
// end-to-end test of the Python client). It is not a simulator of Minecraft: movement speeds, dig
// times and reach here are toy values chosen for tests, never game facts.
//
// Adapter interface (shared with MineflayerAdapter, see adapter.mjs):
//   events: 'tick', 'sound', 'chat', 'death', 'respawn'
//   perception: ready() version() configure(cfg) self() dimension() classify(x,y,z) blockName(x,y,z)
//     entities() loadedBlockEntities(names) inventorySlots() selectedSlot() openWindow() cursorItem()
//     time() serverAge() lightAt(x,y,z) biomeAt(x,y,z) bossBars() minY() renderDistance() [serverF3()]
//   actuation: setLook setControl clearControls attackPress attackContinue isDigging attackRelease
//     usePress isUsingItem useRelease selectSlot drop swapOffhand closeScreen clickWindow respawn
//     craft(item, count, all) setRenderDistance
//   freeze: supportsFreeze() isFrozen() freezeStopsPlayer() setFrozen(frozen) -> {confirmed, status}
//   commands: spectate(player)

import { EventEmitter } from 'node:events'
import { MARK, PASS, STOP, raycast, viewDirection, entityBox } from './los.mjs'
import { isVehicle, itemUsesOnBlock, useDecision } from './core.mjs'

const PASS_NAMES = new Set(['air', 'cave_air', 'void_air', 'glass', 'oak_leaves', 'grass', 'tall_grass', 'torch', 'oak_sapling'])
const MARK_NAMES = new Set(['water', 'fire', 'soul_fire'])
const INTERACTIVE = new Set(['chest', 'crafting_table', 'furnace'])
const TOY_BLOCK_ITEMS = new Set(['minecraft:cobblestone', 'minecraft:obsidian', 'minecraft:dirt'])
const TOY_LOOK_QUANTUM_DEG = 0.15 // mirrors mineflayer's bot.look step (100% mouse sensitivity)
const TOY_WALK_PER_TICK = 0.2
const TOY_REACH = 4.5
const TOY_DIG_TICKS = 6
const TOY_EYE = 1.62

export function classifyName (name) {
  if (name == null) return null
  if (PASS_NAMES.has(name)) return { kind: PASS, name }
  if (MARK_NAMES.has(name)) return { kind: MARK, name }
  return { kind: STOP, name }
}

/** Default scene: a stone floor (top at y = 64), a wall hiding a zombie, a visible cow, lava, a spawner. */
export function defaultScene () {
  const blocks = {}
  for (let x = -24; x <= 24; x++) for (let z = -24; z <= 24; z++) blocks[`${x},63,${z}`] = 'stone'
  for (let x = -2; x <= 2; x++) for (let y = 64; y <= 66; y++) blocks[`${x},${y},-6`] = 'stone' // wall north of spawn
  blocks['4,63,-3'] = 'lava'
  blocks['5,63,-3'] = 'lava'
  blocks['-6,64,-10'] = 'spawner'
  blocks['3,64,2'] = 'chest'
  return {
    blocks,
    self: { pos: [0.5, 64, 0.5], yaw: 0, pitch: 0 },
    entities: [
      { id: 2, name: 'zombie', kind: 'mob', pos: [0.5, 64, -9.5], width: 0.6, height: 1.95 },
      { id: 3, name: 'cow', kind: 'mob', pos: [-3.5, 64, -4.5], width: 0.9, height: 1.4 }
    ],
    inventory: { 36: { item: 'minecraft:cobblestone', count: 32 }, 37: { item: 'minecraft:stone_pickaxe', count: 1 } },
    renderDistance: 8
  }
}

function emptySlots (n) { return Array.from({ length: n }, () => null) }

export class FakeWorld extends EventEmitter {
  constructor (scene = defaultScene()) {
    super()
    this.blocks = new Map(Object.entries(scene.blocks))
    this.me = {
      id: 1,
      pos: [...scene.self.pos],
      vel: [0, 0, 0],
      yaw: scene.self.yaw ?? 0,
      pitch: scene.self.pitch ?? 0,
      health: 20,
      food: 20,
      onFire: false,
      onGround: true,
      vehicle: null,
      effects: [],
      saturation: 5,
      air: 300,
      dead: false
    }
    this.spawnPos = [...scene.self.pos]
    this.others = (scene.entities || []).map((e) => ({ vel: [0, 0, 0], yaw: 0, pitch: 0, tags: [], ...e }))
    this.inv = emptySlots(46)
    for (const [k, v] of Object.entries(scene.inventory || {})) this.inv[Number(k)] = v
    this.cursor = null
    this.window = null
    this.slot = 0
    this.controls = {}
    this.age = 0
    this.timeOfDay = scene.timeOfDay ?? 1000
    this.frozen = false
    this.freezeFails = false // test hook: the server does not confirm a freeze
    this.freezeLeaks = false // test hook: world age keeps advancing while "frozen"
    this.freezeKeepsPlayerTicking = false // test hook: behave like Carpet (player keeps ticking)
    this.lookQuantum = ((scene.lookQuantumDeg ?? TOY_LOOK_QUANTUM_DEG) * Math.PI) / 180
    this.frameEyes = new Set()
    this.yRange = [0, 255]
    this.viewDistance = scene.renderDistance ?? 8
    this.dig = null
    this.using = null
    this.bars = scene.bossBars ?? []
    this.log = []
    this._timer = null
  }

  // -- clock -----------------------------------------------------------------------------------
  start (periodMs = 50) {
    this._timer = setInterval(() => this.tick(), periodMs)
  }

  stop () {
    if (this._timer) clearInterval(this._timer)
    this._timer = null
  }

  tick () {
    if (!this.frozen || this.freezeLeaks) {
      this.age += 1
      this.timeOfDay += 1
      this._physics()
    }
    this.emit('tick')
  }

  _physics () {
    if (this.me.dead) return
    const f = (this.controls.forward ? 1 : 0) - (this.controls.back ? 1 : 0)
    const s = (this.controls.right ? 1 : 0) - (this.controls.left ? 1 : 0)
    const speed = TOY_WALK_PER_TICK * (this.controls.sneak ? 0.3 : 1) * (this.controls.sprint ? 1.3 : 1)
    // Mineflayer convention: forward = (-sin yaw, -cos yaw), right = (cos yaw, -sin yaw).
    const dx = (-Math.sin(this.me.yaw) * f + Math.cos(this.me.yaw) * s) * speed
    const dz = (-Math.cos(this.me.yaw) * f - Math.sin(this.me.yaw) * s) * speed
    const nx = this.me.pos[0] + dx
    const nz = this.me.pos[2] + dz
    const feet = this.blockName(Math.floor(nx), Math.floor(this.me.pos[1]), Math.floor(nz))
    if (feet === null || classifyName(feet).kind !== STOP) {
      this.me.vel = [dx, 0, dz]
      this.me.pos = [nx, this.me.pos[1], nz]
    } else {
      this.me.vel = [0, 0, 0]
    }
    if (this.dig) {
      this.dig.ticks += 1
      if (this.dig.ticks >= TOY_DIG_TICKS) {
        this.blocks.delete(this.dig.key)
        this.log.push(['dug', this.dig.key])
        this.dig = null
      }
    }
  }

  // -- perception ----------------------------------------------------------------------------------
  ready () { return true }
  version () { return { kind: 'fake', game: '1.16.1', mineflayer: null, username: 'fake_bot' } }
  configure (cfg) { if (cfg && cfg.world) this.yRange = [cfg.world.min_y, cfg.world.max_y] }
  self () {
    return {
      id: this.me.id,
      pos: [...this.me.pos],
      vel: [...this.me.vel],
      yaw: this.me.yaw,
      pitch: this.me.pitch,
      onGround: this.me.onGround,
      sneaking: !!this.controls.sneak,
      sprinting: !!this.controls.sprint,
      health: this.me.health,
      absorption: 0,
      food: this.me.food,
      saturation: this.me.saturation,
      air: this.me.air,
      armor: 0,
      xpLevel: 0,
      onFire: this.me.onFire,
      effects: this.me.effects ? [...this.me.effects] : this.me.effects,
      vehicle: this.me.vehicle,
      attackSpeed: 4,
      dead: this.me.dead
    }
  }

  dimension () { return 'minecraft:overworld' }
  blockName (x, y, z) {
    if (y < this.yRange[0] || y > this.yRange[1]) return 'air'
    if (Math.abs(x) > 64 || Math.abs(z) > 64) return null // outside the loaded area
    return this.blocks.get(`${x},${y},${z}`) ?? 'air'
  }

  classify (x, y, z) { return classifyName(this.blockName(x, y, z)) }
  entities () {
    const me = { id: this.me.id, name: 'player', kind: 'player', pos: [...this.me.pos], width: 0.6, height: 1.8 }
    return [me, ...this.others.map((e) => ({ ...e, pos: [...e.pos] }))]
  }

  loadedBlockEntities (names) {
    const wanted = new Set(names)
    const out = []
    for (const [key, name] of this.blocks) {
      if (!wanted.has(name)) continue
      const pos = key.split(',').map(Number)
      if (this.blockName(...pos) !== null) out.push({ pos, name })
    }
    return out
  }

  inventorySlots () { return [...this.inv] }
  selectedSlot () { return this.slot }
  openWindow () { return this.window }
  cursorItem () { return this.cursor }
  time () { return { age: this.age, timeOfDay: this.timeOfDay } }
  serverAge () { return this.age }
  lightAt () { return { sky: 15, block: 0 } }
  biomeAt () { return 'minecraft:plains' }
  bossBars () { return this.bars }
  minY () { return this.yRange[0] }
  renderDistance () { return this.viewDistance }

  // -- actuation ----------------------------------------------------------------------------------
  /** Like mineflayer's bot.look: whole sensitivity steps; a change that rounds to zero is ignored. */
  setLook (yaw, pitch) {
    const q = this.lookQuantum
    if (q <= 0) { this.me.yaw = yaw; this.me.pitch = pitch; return }
    this.me.yaw += Math.round((yaw - this.me.yaw) / q) * q
    this.me.pitch += Math.round((pitch - this.me.pitch) / q) * q
  }
  setControl (name, value) { this.controls[name] = value }
  clearControls () { this.controls = {} }

  _crosshair () {
    const eye = [this.me.pos[0], this.me.pos[1] + TOY_EYE, this.me.pos[2]]
    const dir = viewDirection(this.me.yaw, this.me.pitch)
    const r = raycast(eye, dir, TOY_REACH, (x, y, z) => classifyName(this.blockName(x, y, z)))
    let best = null
    for (const e of this.others) {
      const b = entityBox(e.pos, e.width, e.height)
      const t = rayBox(eye, dir, b)
      if (t !== null && t <= TOY_REACH && (!r.hit || t < r.hit.dist) && (!best || t < best.t)) best = { t, e }
    }
    return { entity: best ? best.e : null, block: r.hit }
  }

  attackPress () {
    const c = this._crosshair()
    if (c.entity) {
      this.log.push(['attack', c.entity.id])
      return { target: 'entity', entity_id: c.entity.id }
    }
    if (this.attackContinue()) return { target: 'block', block: this.dig.key.split(',').map(Number) }
    return { target: 'none' }
  }

  attackContinue () {
    const c = this._crosshair()
    if (c.entity || !c.block) return false
    this.dig = { key: `${c.block.x},${c.block.y},${c.block.z}`, ticks: 0 }
    return true
  }

  isDigging () { return this.dig !== null }
  attackRelease () { this.dig = null }

  usePress () {
    const c = this._crosshair()
    const held = this.inv[36 + this.slot]
    const heldName = held ? held.item.replace('minecraft:', '') : null
    const blockKey = c.block ? `${c.block.x},${c.block.y},${c.block.z}` : null
    const decision = useDecision({
      targetEntity: c.entity ? c.entity.name : null,
      targetBlock: !!c.block,
      targetInteractive: !!c.block && INTERACTIVE.has(c.block.name),
      holdingBlockItem: !!held && TOY_BLOCK_ITEMS.has(held.item),
      holdingItem: !!held,
      itemUsesOnBlock: !!held && !!c.block && itemUsesOnBlock(heldName, c.block.name, { eye: this.frameEyes.has(blockKey) }),
      sneaking: !!this.controls.sneak
    })
    if (decision.startsWith('interact_entity')) {
      if (isVehicle(c.entity.name)) this.me.vehicle = c.entity.name
      this.log.push(['interact_entity', c.entity.id])
      if (decision.endsWith('+use_item')) this.using = held.item
      return { target: 'entity', entity_id: c.entity.id, action: decision }
    }
    if (decision === 'activate_block' && c.block.name === 'chest') {
      this.window = { type: 'minecraft:generic_9x3', title: 'Chest', slots: [...emptySlots(27), ...this.inv.slice(9, 45)], cursor: null }
    } else if (decision === 'place') {
      const p = this._faceOffset(c.block)
      this.blocks.set(p.join(','), held.item.replace('minecraft:', ''))
      this._consumeHeld(held)
      this.log.push(['place', p.join(',')])
    } else if (decision === 'use_on_block') {
      if (heldName === 'ender_eye') {
        this.frameEyes.add(blockKey)
        this._consumeHeld(held)
      } else if (heldName === 'flint_and_steel') {
        this.blocks.set(this._faceOffset(c.block).join(','), 'fire')
      }
      this.log.push(['use_on_block', heldName, blockKey])
    } else if (decision === 'use_item') {
      this.using = held.item
      this.log.push(['use_item', held.item])
    }
    return { target: c.block ? 'block' : 'none', action: decision }
  }

  _faceOffset (block) {
    const off = { up: [0, 1, 0], down: [0, -1, 0], north: [0, 0, -1], south: [0, 0, 1], west: [-1, 0, 0], east: [1, 0, 0] }[block.face] || [0, 1, 0]
    return [block.x + off[0], block.y + off[1], block.z + off[2]]
  }

  _consumeHeld (held) {
    held.count -= 1
    if (held.count <= 0) this.inv[36 + this.slot] = null
  }

  isUsingItem () { return this.using !== null && this.using !== undefined }
  useRelease () { this.using = null }
  selectSlot (i) { this.slot = i }
  drop (stack) {
    const i = 36 + this.slot
    const s = this.inv[i]
    if (!s) return
    if (stack || s.count <= 1) this.inv[i] = null
    else this.inv[i] = { ...s, count: s.count - 1 }
    this.log.push(['drop', stack])
  }

  swapOffhand () {
    const i = 36 + this.slot
    const tmp = this.inv[45]
    this.inv[45] = this.inv[i]
    this.inv[i] = tmp
  }

  async closeScreen () { this.window = null }
  async clickWindow (slot, button, shift) {
    this.log.push(['click', slot, button, shift])
    const slots = this.window ? this.window.slots : this.inv
    const here = slots[slot] ?? null
    if (this.window) this.window.cursor = here
    else this.cursor = here
    slots[slot] = null
  }

  async respawn () {
    this.me = { ...this.me, pos: [...this.spawnPos], health: 20, dead: false }
    this.emit('respawn')
  }

  async craft (item, count, all = false) {
    const n = all ? 1 : count
    for (let i = 0; i < n; i++) this.log.push(['craft_request', item, all])
    return n
  }

  setRenderDistance (n) { this.viewDistance = n; return this.viewDistance }
  supportsFreeze () { return true }
  isFrozen () { return this.frozen }
  freezeStopsPlayer () { return !this.freezeKeepsPlayerTicking }
  async setFrozen (frozen) {
    if (this.freezeFails && frozen) return { confirmed: false, status: false }
    this.frozen = frozen
    return { confirmed: true, status: frozen }
  }
  async spectate (player) { this.log.push(['spectate', player]) }

  // -- test hooks ---------------------------------------------------------------------------------
  kill (message = 'fake_bot fell from a high place', translate = 'death.fell.accident.generic') {
    this.me.dead = true
    this.me.health = 0
    this.emit('death')
    this.emit('chat', { text: message, kind: 'system', translate, args: ['fake_bot'] })
  }

  hearSound (name, pos, extra = {}) {
    this.emit('sound', { name, id: null, category: extra.category ?? 'hostile', pos, volume: extra.volume ?? 1, pitch: extra.pitch ?? 1 })
  }
}

/** Ray vs axis-aligned box (slab method); returns the entry distance or null. */
export function rayBox (o, d, b) {
  let tmin = -Infinity
  let tmax = Infinity
  for (let i = 0; i < 3; i++) {
    const lo = b[i]
    const hi = b[i + 3]
    if (Math.abs(d[i]) < 1e-12) {
      if (o[i] < lo || o[i] > hi) return null
      continue
    }
    let t1 = (lo - o[i]) / d[i]
    let t2 = (hi - o[i]) / d[i]
    if (t1 > t2) [t1, t2] = [t2, t1]
    tmin = Math.max(tmin, t1)
    tmax = Math.min(tmax, t2)
    if (tmin > tmax) return null
  }
  if (tmax < 0) return null
  return Math.max(0, tmin)
}
