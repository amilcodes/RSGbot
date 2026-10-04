// BridgeCore: the RPC surface of the bridge, over a world adapter (MineflayerAdapter or FakeWorld).
//
// Shared by the real bridge and the fake world so tick-based behaviour (camera slew, held keys and
// buttons, cursor-path pacing, snapshot streaming, pause/freeze state) is tested without a server.
// One controlling session at a time. Action semantics are the mouse-and-keyboard ones a PixelBody
// has:
//   * ``attack`` holds the left button: one hit on a targeted entity, and while held it keeps
//     breaking whatever block the crosshair is on (with the client's break cooldown between blocks);
//   * ``use`` presses the right button with the vanilla precedence (entity, then block interaction,
//     block placement or the item's use-on-block, then the item itself) and, while held, repeats
//     the press at the client's item-use cooldown unless an item is being used (eating, drinking);
//   * ``set_controls`` holds movement keys and, optionally, the mouse buttons until released;
//   * window clicks happen at the end of a rendered cursor path.
//
// Pause-tier rehearsal freezes the server (``freeze``). The freeze is reported only after the
// adapter has verified it, a watchdog drops it when the world age keeps advancing, and a freeze
// whose implementation leaves the player ticking (Carpet) is refused while the player is in a
// state that keeps hurting it (see playerTickHazard).

import { EventEmitter } from 'node:events'
import { CameraSlew, clampPitch, wrapPi } from './camera.mjs'
import { ErrorCode, RpcError, check, isInt, isNum, notification } from './rpc.mjs'
import { PROTOCOL_VERSION, buildSnapshot, pieNavigate, pieTypes } from './snapshot.mjs'

export const BRIDGE_VERSION = '0.2.0'

const CONTROL_NAMES = ['forward', 'back', 'left', 'right', 'jump', 'sneak', 'sprint']
const BUTTON_KINDS = ['attack', 'use']
const BUTTONS = { left: 0, right: 1, middle: 2 }
const RING_MAX = 256

/** Widgets the ruleset never allows (mirrors rsg.core.input_policy.RULESET_DENIED_WIDGETS). */
export const DENIED_WIDGETS = new Set([
  'pause_menu.save_and_quit', 'pause_menu.open_to_lan', 'pause_menu.give_feedback', 'pause_menu.report_bugs',
  'options.difficulty', 'options.difficulty_lock', 'options.language', 'options.resource_packs',
  'title.multiplayer', 'title.quit', 'death.title_screen'
])

/** Chords the ruleset never allows (mirrors rsg.core.input_policy.RULESET_DENIED_CHORDS); Esc chords go through freeze. */
export const DENIED_CHORDS = new Set(['f3+c', 'f3+i', 'f3+n', 'f3+f4', 'f3+t', 'f3+p', 'f3+a', 't', '/', 'f1', 'f2', 'f5', 'f11', 'esc', 'f3+esc'])

const REQUIRED_CONFIG = {
  camera: ['fov_deg', 'width', 'height'],
  los: ['grid_w', 'grid_h', 'max_dist', 'budget', 'surface_every_ticks', 'max_void_rays'],
  render: ['entity_base', 'entity_scaling', 'block_entity_distance'],
  f3: ['targeted_range', 'open', 'day_ticks'],
  smoothing: ['max_deg_per_tick', 'max_accel_deg_per_tick2', 'tolerance_deg', 'quantum_deg', 'max_ticks'],
  windows: ['sound_ticks', 'chat_ticks'],
  player: ['eye_height', 'eye_height_sneaking', 'block_reach', 'entity_reach', 'use_repeat_ticks', 'dig_cooldown_ticks'],
  world: ['min_y', 'max_y', 'render_distance_min', 'render_distance_max', 'time_packet_ticks'],
  freeze: ['watchdog_ticks'],
  pie: ['refresh_ticks']
}

export function validateConfig (config) {
  check(config && typeof config === 'object', 'config must be an object')
  for (const [section, keys] of Object.entries(REQUIRED_CONFIG)) {
    check(config[section] && typeof config[section] === 'object', `config.${section} missing`)
    for (const k of keys) check(config[section][k] !== undefined && config[section][k] !== null, `config.${section}.${k} missing`)
  }
  check(isNum(config.camera.fov_deg) && config.camera.fov_deg > 0 && config.camera.fov_deg < 180, 'camera.fov_deg out of range')
  check(isInt(config.camera.width, 1) && isInt(config.camera.height, 1), 'camera width/height must be positive integers')
  check(isInt(config.los.grid_w, 1, 512) && isInt(config.los.grid_h, 1, 512), 'los grid out of range')
  check(isInt(config.los.budget, 1), 'los.budget must be a positive integer')
  check(isInt(config.player.use_repeat_ticks, 1) && isInt(config.player.dig_cooldown_ticks, 0), 'player tick counts must be integers')
  check(isInt(config.world.min_y) && isInt(config.world.max_y) && config.world.min_y < config.world.max_y, 'world y range invalid')
  check(isInt(config.freeze.watchdog_ticks, 1) && isInt(config.pie.refresh_ticks, 1), 'freeze/pie tick counts must be positive')
  check(isInt(config.f3.day_ticks, 1), 'f3.day_ticks must be a positive integer')
  return config
}

const VEHICLES = /^(boat|minecart|strider|pig|horse|donkey|mule|llama|trader_llama|skeleton_horse|zombie_horse)$/
const CONSUMES_INTERACT = /^(villager|wandering_trader|item_frame|armor_stand)$/

/**
 * Whether a right click on entity ``name`` is consumed by the entity (vehicles mount, traders open
 * their screen, frames and stands take the item). For other entities the vanilla client falls
 * through to using the held item when the interaction passes; that is approximated here, since
 * the server's answer is not visible to the client before it acts.
 */
export function entityConsumesUse (name) {
  return VEHICLES.test(name) || CONSUMES_INTERACT.test(name)
}

export function isVehicle (name) {
  return VEHICLES.test(name)
}

const FERTILIZABLE = /^(grass_block|.+_sapling|wheat|carrots|potatoes|beetroots|melon_stem|pumpkin_stem|sweet_berry_bush|bamboo|bamboo_sapling|cocoa|sea_pickle|seagrass|tall_seagrass|.+_mushroom|kelp|crimson_nylium|warped_nylium|crimson_fungus|warped_fungus|twisting_vines|weeping_vines)$/

/**
 * Whether the held item's ``useOnBlock`` does something on ``block`` (vanilla 1.16.1 items that
 * matter to a run: fire, eyes into frames, bone meal, tools that convert blocks). When it does not,
 * the vanilla client falls through to using the item (an ender eye aimed at the ground is thrown).
 * ``props`` are block-state properties (``eye`` of an end portal frame).
 */
export function itemUsesOnBlock (item, block, props = {}) {
  if (!item || !block) return false
  if (item === 'flint_and_steel' || item === 'fire_charge') return true
  if (item === 'ender_eye') return block === 'end_portal_frame' && props.eye !== true && props.eye !== 'true'
  if (item === 'bone_meal') return FERTILIZABLE.test(block)
  if (item.endsWith('_hoe')) return /^(grass_block|dirt|grass_path|coarse_dirt)$/.test(block)
  if (item.endsWith('_shovel')) return block === 'grass_block' || block.endsWith('campfire')
  if (item.endsWith('_axe')) return /(_log|_wood|_stem|_hyphae)$/.test(block) && !block.startsWith('stripped_')
  if (item === 'minecart' || item.endsWith('_minecart')) return block.endsWith('rail')
  if (item === 'lead') return block.endsWith('_fence')
  if (item.endsWith('_spawn_egg')) return true
  if (item === 'end_crystal') return block === 'obsidian' || block === 'bedrock'
  return false
}

/**
 * Right-click precedence of the vanilla client (MinecraftClient.doItemUse, pure):
 *   entity under the crosshair -> interact with it (and use the item when the entity passes);
 *   block -> interact with an interactive block unless sneaking with an item, else place the held
 *            block, else the item's use-on-block; when nothing takes it, use the item;
 *   nothing -> use the item.
 * Returns 'interact_entity' | 'interact_entity+use_item' | 'activate_block' | 'place' |
 * 'use_on_block' | 'use_item' | 'none'.
 */
export function useDecision ({ targetEntity = null, targetBlock, targetInteractive, holdingBlockItem, holdingItem, itemUsesOnBlock: usesOnBlock = false, sneaking }) {
  if (targetEntity) return entityConsumesUse(targetEntity) || !holdingItem ? 'interact_entity' : 'interact_entity+use_item'
  if (targetBlock) {
    if (targetInteractive && !(sneaking && holdingItem)) return 'activate_block'
    if (holdingBlockItem) return 'place'
    if (usesOnBlock) return 'use_on_block'
  }
  if (holdingItem) return 'use_item'
  return 'none'
}

const HARMFUL_TICKING_EFFECTS = new Set(['poison', 'wither'])

/**
 * Why a freeze that leaves the player ticking (Carpet: the server still runs the player's own
 * tick and network checks) would not be a pause right now, or null when it is safe to report one.
 * ``s`` is adapter.self(); ``eyeFluid`` / ``feetFluid`` the fluid names at eye and feet (or null).
 */
export function playerTickHazard (s, eyeFluid, feetFluid) {
  if (s.dead) return null
  if (s.onFire) return 'burning'
  if (eyeFluid === 'lava' || feetFluid === 'lava') return 'in lava'
  if (eyeFluid === 'water') return 'underwater (air keeps draining)'
  if (s.onGround === false && !s.vehicle) return 'airborne (fall and flight checks keep running)'
  if (s.food === 0) return 'starving'
  for (const e of s.effects || []) if (HARMFUL_TICKING_EFFECTS.has(e.name)) return `affected by ${e.name}`
  return null
}

export class BridgeCore extends EventEmitter {
  /**
   * @param adapter world adapter
   * @param opts {allowFull: boolean, allowCommands: boolean}
   */
  constructor (adapter, opts = {}) {
    super()
    this.adapter = adapter
    this.allowFull = !!opts.allowFull
    this.allowCommands = !!opts.allowCommands
    this.session = null
    this.ui = {
      seq: 0,
      tickCount: 0,
      f3Open: true,
      hitboxes: false,
      pie: { open: false, path: ['root'], types: new Set(), typesTick: null },
      inventoryOpen: false,
      recipeBookOpen: false,
      frozen: !!(adapter.isFrozen && adapter.isFrozen()), // a server left frozen is reported, not hidden
      pauseVariant: adapter.isFrozen && adapter.isFrozen() ? 'esc_menu' : null,
      freezeAge: null,
      freezeLost: false,
      chat: [],
      sounds: [],
      death: { dead: false, message: null, translate: null, args: [] },
      lastAttackTick: null,
      surfaceCache: null,
      surfaceTick: 0,
      surfaceDirty: true
    }
    this.slew = null
    this.lookWaiter = null
    this.holds = { move: null, attack: null, use: null }
    this.waiters = []
    this.streamEvery = 0
    this._onTick = () => this.onTick()
    adapter.on('tick', this._onTick)
    adapter.on('sound', (s) => this._push(this.ui.sounds, { ...s, tick: this.ui.tickCount }))
    adapter.on('chat', (c) => this._onChat(c))
    adapter.on('death', () => { this.ui.death = { ...this.ui.death, dead: true } })
    adapter.on('respawn', () => {
      this.ui.death = { dead: false, message: null, translate: null, args: [] }
      this.ui.surfaceDirty = true
    })
  }

  _push (ring, item) {
    ring.push(item)
    if (ring.length > RING_MAX) ring.splice(0, ring.length - RING_MAX)
  }

  _onChat (c) {
    this._push(this.ui.chat, { text: c.text, kind: c.kind, translate: c.translate ?? null, args: c.args ?? [], tick: this.ui.tickCount })
    if (c.translate && c.translate.startsWith('death.')) {
      this.ui.death = { dead: true, message: c.text, translate: c.translate, args: c.args ?? [] }
    }
  }

  _log (msg) {
    this.emit('log', msg)
  }

  get mode () {
    return this.session ? this.session.mode : 'los'
  }

  get cfg () {
    return this.session ? this.session.cfg : null
  }

  // -- ticking --------------------------------------------------------------------------------------
  onTick () {
    this.ui.tickCount += 1
    const a = this.adapter
    if (this.slew && this.slew.active && a.ready()) {
      const s = a.self()
      const r = this.slew.step(s.yaw, s.pitch)
      a.setLook(r.yaw, r.pitch)
      this.ui.surfaceDirty = true
      if (this.lookWaiter) {
        this.lookWaiter.ticks += 1
        if (r.done || this.lookWaiter.ticks >= this.lookWaiter.maxTicks) {
          const w = this.lookWaiter
          this.lookWaiter = null
          if (!r.done) this.slew.cancel()
          const now = a.self() // report where the (possibly quantised) camera actually is
          w.resolve({ ticks: w.ticks, settled: r.done, yaw: now.yaw, pitch: now.pitch })
        }
      }
    }
    for (const kind of ['move', 'attack', 'use']) {
      const h = this.holds[kind]
      if (!h) continue
      h.elapsed += 1
      if (h.elapsed >= h.ticks) {
        this._finishHold(kind, false)
        continue
      }
      if (this.ui.frozen || !a.ready()) continue
      if (kind === 'attack') this._continueAttack(h)
      else if (kind === 'use') this._continueUse(h)
    }
    this._freezeWatchdog()
    const due = this.waiters.filter((w) => --w.remaining <= 0)
    this.waiters = this.waiters.filter((w) => w.remaining > 0)
    for (const w of due) w.resolve(this.ui.tickCount)
    if (this.session && this.streamEvery > 0 && this.ui.tickCount % this.streamEvery === 0) {
      this.emit('notify', notification('snapshot', this.snapshot()))
    }
  }

  /** Held left button: keep breaking the block under the crosshair, with the break cooldown between blocks. */
  _continueAttack (h) {
    const cfg = this.cfg
    if (!cfg) return
    if (this.adapter.isDigging()) {
      h.wasDigging = true
      return
    }
    if (h.wasDigging) {
      h.wasDigging = false
      h.cooldown = cfg.player.dig_cooldown_ticks
    }
    if (h.cooldown > 0) {
      h.cooldown -= 1
      return
    }
    if (this.adapter.attackContinue()) {
      h.wasDigging = true
      this.ui.surfaceDirty = true
    }
  }

  /** Held right button: repeat the press at the item-use cooldown unless an item is in use. */
  _continueUse (h) {
    const cfg = this.cfg
    if (!cfg) return
    if (this.adapter.isUsingItem()) {
      h.sinceUse = 0
      return
    }
    h.sinceUse = (h.sinceUse ?? 0) + 1
    if (h.sinceUse >= cfg.player.use_repeat_ticks) {
      h.sinceUse = 0
      this.adapter.usePress()
      this.ui.surfaceDirty = true
    }
  }

  /** A frozen world's age must not advance; if it does, the pause is not real and is dropped. */
  _freezeWatchdog () {
    if (!this.ui.frozen || this.ui.freezeAge == null || !this.cfg) return
    const age = this.adapter.serverAge()
    if (age != null && age - this.ui.freezeAge > this.cfg.freeze.watchdog_ticks) {
      this.ui.frozen = false
      this.ui.pauseVariant = null
      this.ui.freezeLost = true
      this._log(`freeze lost: world age advanced from ${this.ui.freezeAge} to ${age} while frozen`)
    }
  }

  waitTicks (n) {
    if (n <= 0) return Promise.resolve(this.ui.tickCount)
    return new Promise((resolve) => this.waiters.push({ remaining: n, resolve }))
  }

  snapshot () {
    return buildSnapshot(this.adapter, this.ui, this.session.cfg, this.mode)
  }

  _finishHold (kind, superseded) {
    const h = this.holds[kind]
    if (!h) return
    this.holds[kind] = null
    try {
      h.release()
    } finally {
      h.resolve({ ticks: h.elapsed, superseded, ...h.info })
    }
  }

  _requireSession () {
    if (!this.session) throw new RpcError(ErrorCode.INVALID_REQUEST, 'call hello first')
  }

  _requireReady () {
    this._requireSession()
    if (!this.adapter.ready()) throw new RpcError(ErrorCode.NOT_READY, 'bot has not spawned yet')
  }

  _requireRunning () {
    this._requireReady()
    if (this.ui.frozen) throw new RpcError(ErrorCode.ACTION_FAILED, 'world is frozen (paused)')
  }

  // -- RPC handlers ---------------------------------------------------------------------------------
  handlers () {
    return {
      hello: (p) => this.hello(p),
      status: () => this.status(),
      subscribe: (p) => this.subscribe(p),
      unsubscribe: () => { this.streamEvery = 0; return { ok: true } },
      snapshot: () => { this._requireSession(); return this.snapshot() },
      look: (p) => this.look(p),
      set_controls: (p) => this.setControls(p),
      move: (p) => this.move(p),
      attack: (p) => this.button('attack', p),
      use: (p) => this.button('use', p),
      select_slot: (p) => this.selectSlot(p),
      drop: (p) => this.simple(() => this.adapter.drop(!!p.stack)),
      swap_offhand: () => this.simple(() => this.adapter.swapOffhand()),
      open_inventory: () => this.openInventory(),
      close_screen: () => this.closeScreen(),
      window_click: (p) => this.windowClick(p),
      click_widget: (p) => this.clickWidget(p),
      craft: (p) => this.craft(p),
      chord: (p) => this.chord(p),
      release_all: () => this.releaseAll(),
      wait_ticks: (p) => this.waitTicksRpc(p),
      freeze: (p) => this.freeze(p),
      mirror_attach: (p) => this.mirrorAttach(p)
    }
  }

  hello (p) {
    check(p.protocol === PROTOCOL_VERSION, `protocol mismatch: bridge speaks ${PROTOCOL_VERSION}, client sent ${p.protocol}`)
    check(p.mode === 'los' || p.mode === 'full', "mode must be 'los' or 'full'")
    if (p.mode === 'full' && !this.allowFull) {
      throw new RpcError(ErrorCode.FORBIDDEN, 'full (privileged) snapshots need a bridge started with --allow-full')
    }
    const cfg = validateConfig(p.config)
    this.session = { mode: p.mode, cfg, client: String(p.client ?? 'unknown') }
    if (this.adapter.configure) this.adapter.configure(cfg)
    this.ui.f3Open = !!cfg.f3.open
    this.ui.surfaceDirty = true
    this.slew = new CameraSlew({
      maxDegPerTick: cfg.smoothing.max_deg_per_tick,
      maxAccelDegPerTick2: cfg.smoothing.max_accel_deg_per_tick2,
      toleranceDeg: cfg.smoothing.tolerance_deg,
      quantumDeg: cfg.smoothing.quantum_deg
    })
    const v = this.adapter.version()
    return {
      protocol: PROTOCOL_VERSION,
      bridge_version: BRIDGE_VERSION,
      world: v.kind,
      game_version: v.game,
      mineflayer_version: v.mineflayer ?? null,
      mode: p.mode,
      spawned: this.adapter.ready(),
      freeze_supported: this.freezeSupported(),
      frozen: this.ui.frozen,
      username: v.username ?? null
    }
  }

  status () {
    return {
      spawned: this.adapter.ready(),
      frozen: this.ui.frozen,
      freeze_lost: this.ui.freezeLost,
      tick: this.adapter.ready() ? this.adapter.time().age : null,
      session: this.session ? this.session.mode : null
    }
  }

  subscribe (p) {
    this._requireSession()
    const rate = p.rate_hz ?? 20
    check(isNum(rate) && rate > 0 && rate <= 20, 'rate_hz must be in (0, 20]')
    this.streamEvery = Math.max(1, Math.round(20 / rate))
    return { ok: true, every_ticks: this.streamEvery }
  }

  look (p) {
    this._requireRunning()
    check(isNum(p.yaw) && isNum(p.pitch), 'yaw and pitch must be numbers (Mineflayer radians)')
    const mode = p.mode ?? 'abs'
    check(mode === 'abs' || mode === 'rel', "mode must be 'abs' or 'rel'")
    const s = this.adapter.self()
    let yaw = p.yaw
    let pitch = p.pitch
    if (mode === 'rel') { yaw = s.yaw + p.yaw; pitch = s.pitch + p.pitch }
    yaw = wrapPi(yaw)
    pitch = clampPitch(pitch)
    if (this.lookWaiter) {
      const w = this.lookWaiter
      this.lookWaiter = null
      w.resolve({ ticks: w.ticks, settled: false, superseded: true, yaw: s.yaw, pitch: s.pitch })
    }
    if (p.smooth === false) {
      this.slew.cancel()
      this.adapter.setLook(yaw, pitch)
      this.ui.surfaceDirty = true
      return this.waitTicks(1).then(() => {
        const now = this.adapter.self()
        return { ticks: 1, settled: true, yaw: now.yaw, pitch: now.pitch }
      })
    }
    const maxTicks = p.max_ticks ?? this.session.cfg.smoothing.max_ticks
    check(isInt(maxTicks, 1), 'max_ticks must be a positive integer')
    this.slew.setTarget(yaw, pitch)
    return new Promise((resolve) => { this.lookWaiter = { resolve, ticks: 0, maxTicks } })
  }

  _controls (c) {
    check(c && typeof c === 'object', 'controls must be an object')
    for (const k of Object.keys(c)) check(CONTROL_NAMES.includes(k), `unknown control ${k}`)
    return c
  }

  _buttons (b) {
    if (b === undefined || b === null) return null
    check(typeof b === 'object', 'buttons must be an object')
    for (const k of Object.keys(b)) check(BUTTON_KINDS.includes(k), `unknown button ${k}`)
    return b
  }

  /** Press a mouse button and hold it for ``ticks`` (Infinity: until set_controls or release_all lets go). */
  _pressHold (kind, ticks, resolve) {
    if (this.holds[kind]) this._finishHold(kind, true)
    const info = kind === 'attack' ? this.adapter.attackPress() : this.adapter.usePress()
    if (kind === 'attack') this.ui.lastAttackTick = this.ui.tickCount
    this.ui.surfaceDirty = true
    this.holds[kind] = {
      ticks,
      elapsed: 0,
      info,
      resolve,
      open: ticks === Infinity,
      wasDigging: kind === 'attack' && info.target === 'block',
      cooldown: 0,
      sinceUse: 0,
      release: () => (kind === 'attack' ? this.adapter.attackRelease() : this.adapter.useRelease())
    }
    return info
  }

  setControls (p) {
    this._requireRunning()
    const c = this._controls(p.controls)
    const b = this._buttons(p.buttons)
    for (const name of CONTROL_NAMES) this.adapter.setControl(name, !!c[name])
    const pressed = {}
    if (b) {
      for (const kind of BUTTON_KINDS) {
        const want = !!b[kind]
        const h = this.holds[kind]
        if (want && !(h && h.open)) pressed[kind] = this._pressHold(kind, Infinity, () => {})
        else if (!want && h && h.open) this._finishHold(kind, false)
      }
    }
    return {
      ok: true,
      buttons: { attack: !!(this.holds.attack && this.holds.attack.open), use: !!(this.holds.use && this.holds.use.open) },
      pressed
    }
  }

  move (p) {
    this._requireRunning()
    const c = this._controls(p.controls)
    check(isInt(p.ticks, 1), 'ticks must be a positive integer')
    if (this.holds.move) this._finishHold('move', true)
    for (const name of CONTROL_NAMES) this.adapter.setControl(name, !!c[name])
    return new Promise((resolve) => {
      this.holds.move = {
        ticks: p.ticks,
        elapsed: 0,
        info: {},
        resolve,
        release: () => { for (const name of CONTROL_NAMES) this.adapter.setControl(name, false) }
      }
    })
  }

  button (kind, p) {
    this._requireRunning()
    const ticks = p.hold_ticks ?? 1
    check(isInt(ticks, 1), 'hold_ticks must be a positive integer')
    return new Promise((resolve) => { this._pressHold(kind, ticks, resolve) })
  }

  selectSlot (p) {
    this._requireRunning()
    check(isInt(p.slot, 0, 8), 'slot must be 0..8')
    this.adapter.selectSlot(p.slot)
    this.ui.lastAttackTick = this.ui.tickCount // switching items restarts the attack cooldown
    return { ok: true }
  }

  simple (fn) {
    this._requireRunning()
    fn()
    return { ok: true }
  }

  openInventory () {
    this._requireRunning()
    if (this.adapter.openWindow()) throw new RpcError(ErrorCode.ACTION_FAILED, 'another screen is open')
    this.ui.inventoryOpen = true
    return { ok: true }
  }

  async closeScreen () {
    this._requireRunning()
    const had = this.ui.inventoryOpen || !!this.adapter.openWindow()
    this.ui.inventoryOpen = false
    await this.adapter.closeScreen()
    return { ok: true, closed: had }
  }

  async windowClick (p) {
    this._requireRunning()
    check(isInt(p.slot, -999, 200), 'slot must be an integer slot id')
    check(Object.prototype.hasOwnProperty.call(BUTTONS, p.button ?? 'left'), 'button must be left|right|middle')
    const pathTicks = p.path_ticks ?? 0
    check(isInt(pathTicks, 0, 200), 'path_ticks must be 0..200')
    if (!this.ui.inventoryOpen && !this.adapter.openWindow()) {
      throw new RpcError(ErrorCode.ACTION_FAILED, 'no container or inventory screen is open')
    }
    // The cursor travels along its rendered path first; the click lands when the path ends.
    if (pathTicks > 0) await this.waitTicks(pathTicks)
    if (this.ui.frozen) throw new RpcError(ErrorCode.ACTION_FAILED, 'world froze during the cursor path')
    await this.adapter.clickWindow(p.slot, BUTTONS[p.button ?? 'left'], !!p.shift)
    return { ok: true, ticks: pathTicks }
  }

  async clickWidget (p) {
    this._requireSession()
    check(typeof p.widget === 'string' && p.widget.includes('.'), 'widget must be a namespaced id')
    if (DENIED_WIDGETS.has(p.widget)) throw new RpcError(ErrorCode.FORBIDDEN, `widget ${p.widget} is denied by the ruleset input policy`)
    switch (p.widget) {
      case 'death.respawn':
        this._requireReady()
        if (!this.adapter.self().dead && !this.ui.death.dead) throw new RpcError(ErrorCode.ACTION_FAILED, 'not on the death screen')
        await this.adapter.respawn()
        return { ok: true }
      case 'inventory.recipe_book_toggle':
        this._requireRunning()
        if (!this.ui.inventoryOpen && !this.adapter.openWindow()) throw new RpcError(ErrorCode.ACTION_FAILED, 'no screen with a recipe book is open')
        this.ui.recipeBookOpen = !this.ui.recipeBookOpen
        return { ok: true, recipe_book_open: this.ui.recipeBookOpen }
      default:
        throw new RpcError(ErrorCode.ACTION_FAILED, `widget ${p.widget} is not supported by the state body`)
    }
  }

  /**
   * Recipe-book craft: ``count`` single-craft requests (a click on the recipe), or one craft-all
   * request (shift-click) when ``all`` is set. The amount crafted is never assumed: it is observed
   * in the next screen read.
   */
  async craft (p) {
    this._requireRunning()
    check(typeof p.item === 'string' && p.item.startsWith('minecraft:'), 'item must be a namespaced item id')
    const count = p.count ?? 1
    check(isInt(count, 1, 64), 'count must be 1..64')
    check(p.all === undefined || typeof p.all === 'boolean', 'all must be a boolean')
    if (!this.ui.recipeBookOpen) throw new RpcError(ErrorCode.ACTION_FAILED, 'the recipe book is not open')
    const requests = await this.adapter.craft(p.item, count, !!p.all)
    return { ok: true, requests, crafted: null }
  }

  chord (p) {
    this._requireSession()
    check(typeof p.chord === 'string', 'chord must be a string')
    const c = p.chord
    if (DENIED_CHORDS.has(c)) throw new RpcError(ErrorCode.FORBIDDEN, `chord ${c} is not allowed (pause chords go through freeze)`)
    if (this.ui.frozen) throw new RpcError(ErrorCode.ACTION_FAILED, 'world is frozen (paused)')
    const m = /^pie\+(\d)$/.exec(c)
    if (m) {
      if (!this.ui.pie.open || !this.ui.f3Open) throw new RpcError(ErrorCode.ACTION_FAILED, 'the pie chart is not open')
      this.ui.pie.path = pieNavigate(this.ui.pie.path, Number(m[1]), pieTypes(this.adapter, this.ui, this.session.cfg))
      return { ok: true, pie_path: this.ui.pie.path }
    }
    switch (c) {
      case 'f3': this.ui.f3Open = !this.ui.f3Open; return { ok: true, f3_open: this.ui.f3Open }
      case 'f3+b': this.ui.hitboxes = !this.ui.hitboxes; return { ok: true, hitboxes: this.ui.hitboxes }
      case 'shift+f3':
        this.ui.pie.open = !this.ui.pie.open
        this.ui.pie.path = ['root']
        this.ui.pie.typesTick = null
        return { ok: true, pie_open: this.ui.pie.open }
      case 'f3+d': this.ui.chat = []; return { ok: true }
      case 'f3+f':
      case 'f3+shift+f': {
        const cur = this.adapter.renderDistance()
        if (cur == null) throw new RpcError(ErrorCode.ACTION_FAILED, 'render distance unknown')
        const w = this.session.cfg.world
        const want = Math.max(w.render_distance_min, Math.min(w.render_distance_max, cur + (c === 'f3+f' ? 1 : -1)))
        const next = this.adapter.setRenderDistance(want)
        this.ui.surfaceDirty = true
        return { ok: true, render_distance: next }
      }
      case 'f3+g':
      case 'f3+h':
        return { ok: true } // chunk borders / advanced tooltips: no state-channel effect
      default:
        throw new RpcError(ErrorCode.ACTION_FAILED, `chord ${c} is not supported by the state body`)
    }
  }

  releaseAll () {
    for (const kind of ['move', 'attack', 'use']) if (this.holds[kind]) this._finishHold(kind, true)
    if (this.adapter.ready()) {
      this.adapter.clearControls()
      this.adapter.attackRelease()
      this.adapter.useRelease()
    }
    if (this.slew) this.slew.cancel()
    if (this.lookWaiter) {
      const w = this.lookWaiter
      this.lookWaiter = null
      w.resolve({ ticks: w.ticks, settled: false, superseded: true })
    }
    return { ok: true }
  }

  async waitTicksRpc (p) {
    this._requireRunning()
    check(isInt(p.ticks, 1, 72000), 'ticks must be 1..72000')
    await this.waitTicks(p.ticks)
    return { ok: true, ticks: p.ticks }
  }

  freezeSupported () {
    return !!this.adapter.supportsFreeze()
  }

  _fluidAt (x, y, z) {
    const n = this.adapter.blockName(Math.floor(x), Math.floor(y), Math.floor(z))
    return n === 'water' || n === 'lava' || n === 'bubble_column' ? (n === 'bubble_column' ? 'water' : n) : null
  }

  /**
   * Freeze / unfreeze the server (pause-tier rehearsal). Idempotent; a change is reported only
   * after the adapter verified it, otherwise ACTION_FAILED (the Python side raises Unavailable).
   */
  async freeze (p) {
    this._requireReady()
    check(typeof p.frozen === 'boolean', 'frozen must be a boolean')
    const variant = p.variant ?? 'esc_menu'
    check(variant === 'esc_menu' || variant === 'f3_esc', "variant must be 'esc_menu' or 'f3_esc'")
    if (!this.freezeSupported()) {
      throw new RpcError(ErrorCode.NOT_CONFIGURED,
        'tick freeze needs Carpet on the server, RCON (RSG_RCON_PASSWORD) and a bridge started with --allow-freeze')
    }
    if (p.frozen) {
      if (this.ui.frozen) {
        this.ui.pauseVariant = variant
        return { ok: true, frozen: true }
      }
      if (!this.adapter.freezeStopsPlayer()) {
        const s = this.adapter.self()
        const eyeH = s.sneaking ? this.cfg.player.eye_height_sneaking : this.cfg.player.eye_height
        const hazard = playerTickHazard(s, this._fluidAt(s.pos[0], s.pos[1] + eyeH, s.pos[2]), this._fluidAt(...s.pos))
        if (hazard) {
          throw new RpcError(ErrorCode.ACTION_FAILED,
            `the server freeze keeps ticking the player, who is ${hazard}: refusing to report a pause`)
        }
      }
      this.releaseAll()
      const r = await this.adapter.setFrozen(true)
      if (!r.confirmed) throw new RpcError(ErrorCode.ACTION_FAILED, `the server did not confirm the freeze (status ${r.status})`)
      this.ui.frozen = true
      this.ui.freezeLost = false
      this.ui.pauseVariant = variant
      this.ui.freezeAge = this.adapter.serverAge()
      return { ok: true, frozen: true }
    }
    if (!this.ui.frozen && this.adapter.isFrozen() === false) return { ok: true, frozen: false }
    const r = await this.adapter.setFrozen(false)
    if (!r.confirmed) throw new RpcError(ErrorCode.ACTION_FAILED, `the server did not confirm the unfreeze (status ${r.status})`)
    this.ui.frozen = false
    this.ui.pauseVariant = null
    this.ui.freezeAge = null
    return { ok: true, frozen: false }
  }

  async mirrorAttach (p) {
    this._requireReady()
    check(typeof p.player === 'string' && /^[A-Za-z0-9_]{1,16}$/.test(p.player), 'player must be a Minecraft username')
    if (!this.allowCommands) throw new RpcError(ErrorCode.NOT_CONFIGURED, 'mirror attach needs RCON and a bridge started with --allow-commands')
    await this.adapter.spectate(p.player)
    return { ok: true }
  }

  /**
   * The controlling session ended (socket closed, client crashed): release every input and lift a
   * freeze this bridge applied, so the next session never starts in a stale pause.
   */
  async endSession () {
    this.releaseAll()
    this.session = null
    this.streamEvery = 0
    if (this.ui.frozen || (this.adapter.isFrozen && this.adapter.isFrozen())) {
      try {
        const r = await this.adapter.setFrozen(false)
        if (r.confirmed) {
          this.ui.frozen = false
          this.ui.pauseVariant = null
          this.ui.freezeAge = null
          this._log('session ended while frozen: freeze lifted')
        } else {
          this._log(`session ended while frozen: unfreeze NOT confirmed (status ${r.status})`)
        }
      } catch (err) {
        this._log(`session ended while frozen: unfreeze failed: ${err && err.message ? err.message : err}`)
      }
    }
  }

  close () {
    this.releaseAll()
    this.adapter.removeListener('tick', this._onTick)
    this.session = null
    this.streamEvery = 0
  }
}
