// MineflayerAdapter over a stub bot: mapping logic only (no server; live behaviour stays untested).
import test from 'node:test'
import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import { createRequire } from 'node:module'
import { MineflayerAdapter } from '../lib/adapter.mjs'
import { BridgeCore } from '../lib/core.mjs'
import { ServerInfra } from '../lib/infra.mjs'
import { ErrorCode } from '../lib/rpc.mjs'
import { PROTOCOL_VERSION } from '../lib/snapshot.mjs'
import { TEST_CONFIG } from './session_config.mjs'

const require = createRequire(import.meta.url)
const data = require('minecraft-data')('1.16.1')
const v = (x, y, z) => ({ x, y, z, offset: (a, b, c) => v(x + a, y + b, z + c) })

function stubBot () {
  const bot = new EventEmitter()
  bot._client = new EventEmitter()
  bot._client.written = []
  bot._client.write = (name, params) => bot._client.written.push([name, params])
  bot.calls = []
  const rec = (name) => (...args) => { bot.calls.push([name, ...args]); return Promise.resolve() }
  bot.username = 'bot'
  bot.version = '1.16.1'
  bot.entity = {
    id: 1, position: v(0.5, 64, 0.5), velocity: v(0, 0, 0), yaw: 0, pitch: 0, onGround: true,
    metadata: Object.assign([], { 0: 0x01, 1: 150, 14: 4.0 }),
    attributes: { 'minecraft:generic.armor': { value: 0, modifiers: [{ operation: 0, amount: 7 }] }, 'minecraft:generic.attack_speed': { value: 4, modifiers: [] } },
    effects: { 12: { id: 12, amplifier: 0, duration: 1200 } }
  }
  bot.health = 13.5
  bot.food = 17
  bot.foodSaturation = 2
  bot.experience = { level: 4 }
  bot.quickBarSlot = 2
  bot.controls = {}
  bot.getControlState = (c) => !!bot.controls[c]
  bot.setControlState = (c, val) => { bot.controls[c] = val }
  bot.clearControlStates = () => { bot.controls = {} }
  bot.entities = { 1: bot.entity, 7: { id: 7, name: 'creeper', type: 'mob', position: v(3, 64, -4), width: 0.6, height: 1.7, metadata: Object.assign([], { 15: 1 }) } }
  const stone = data.blocksByName.stone.defaultState
  bot.world = {
    getBlockStateId: (p) => (Math.abs(p.x) > 30 ? null : p.y === 63 ? stone : 0),
    getSkyLight: () => 15,
    getBlockLight: () => 2,
    getBiome: () => 1
  }
  bot.inventory = { slots: Array.from({ length: 46 }, (_, i) => (i === 36 ? { name: 'cobblestone', count: 5 } : null)), selectedItem: null }
  bot.time = { age: 1000, timeOfDay: 6000 }
  bot.look = (yaw, pitch) => { bot.entity.yaw = yaw; bot.entity.pitch = pitch }
  bot.heldItem = { name: 'cobblestone', count: 5 }
  bot.blockAtCursor = () => ({ name: 'stone', position: v(0, 63, -2), face: 1 })
  bot.entityAtCursor = () => null
  bot.canDigBlock = () => true
  bot.dig = rec('dig')
  bot.placeBlock = rec('placeBlock')
  bot.activateBlock = rec('activateBlock')
  bot.activateItem = (off) => bot.calls.push(['activateItem', off])
  bot.attack = (e) => bot.calls.push(['attack', e.id])
  bot.swingArm = () => bot.calls.push(['swing'])
  bot.chat = (m) => bot.calls.push(['chat', m])
  bot.mount = (e) => bot.calls.push(['mount', e.id])
  bot.activateEntity = (e) => { bot.calls.push(['activateEntity', e.id]); return Promise.resolve() }
  bot.physicsEnabled = true
  bot.setQuickBarSlot = (i) => { bot.quickBarSlot = i }
  bot.bossBars = [{ title: { text: 'Ender Dragon' }, health: 0.25, color: 5 }]
  return bot
}

function adapter (bot, extra = {}) {
  const a = new MineflayerAdapter(bot, { cfgRef: () => TEST_CONFIG, ...extra })
  a.configure(TEST_CONFIG)
  bot.emit('spawn')
  return a
}

/** A Carpet-like server behind a stub RCON: records commands, answers freeze status. */
function stubServer ({ frozen = false, knowsStatus = true, rejectFreeze = false, mobcaps = null } = {}) {
  const server = { frozen, commands: [] }
  server.rcon = {
    command: async (cmd) => {
      server.commands.push(cmd)
      if (cmd === 'tick freeze status') return knowsStatus ? (server.frozen ? 'Game is frozen' : 'Game runs normally') : 'Unknown or incomplete command'
      if (cmd === 'tick freeze on' || cmd === 'tick freeze off') {
        if (rejectFreeze) return 'You do not have permission to use this command'
        server.frozen = cmd.endsWith('on')
        return server.frozen ? 'Game is frozen' : 'Game runs normally'
      }
      if (cmd.startsWith('spawn mobcaps')) return mobcaps ?? 'Unknown command'
      return ''
    }
  }
  server.infra = new ServerInfra(server.rcon)
  return server
}

function manualTimers () {
  const timers = []
  return {
    timers,
    setTimer: (fn) => { const t = { fn, live: true }; timers.push(t); return t },
    clearTimer: (t) => { t.live = false },
    fire: () => { for (const t of timers) if (t.live) t.fn() }
  }
}

test('self() maps HUD values, metadata, attributes and effects', () => {
  const bot = stubBot()
  const a = adapter(bot)
  assert.ok(a.ready())
  const s = a.self()
  assert.equal(s.health, 13.5)
  assert.equal(s.absorption, 4.0)
  assert.equal(s.air, 150)
  assert.equal(s.onFire, true)
  assert.equal(s.armor, 7)
  assert.equal(s.attackSpeed, 4)
  assert.deepEqual(s.effects, [{ name: 'fire_resistance', amplifier: 0, durationTicks: 1200 }])
  assert.equal(s.xpLevel, 4)
  assert.equal(s.dead, false)
})

test('blocks are classified by state id and unloaded voxels are null', () => {
  const a = adapter(stubBot())
  assert.equal(a.classify(0, 63, 0).kind, 'stop')
  assert.equal(a.classify(0, 64, 0).kind, 'pass')
  assert.equal(a.classify(99, 64, 0), null)
  assert.equal(a.blockName(0, 63, 0), 'stone')
  assert.equal(a.biomeAt(0, 64, 0).startsWith('minecraft:'), true)
  assert.deepEqual(a.lightAt(0, 64, 0), { sky: 15, block: 2 })
})

test('entities carry names, sizes and hint tags', () => {
  const a = adapter(stubBot())
  const creeper = a.entities().find((e) => e.id === 7)
  assert.equal(creeper.name, 'creeper')
  assert.deepEqual(creeper.tags, ['charging'])
})

test('world age interpolates between time packets, never goes back, and stops when frozen', async () => {
  const bot = stubBot()
  const a = adapter(bot, manualTimers())
  bot.emit('time')
  assert.equal(a.time().age, 1000)
  for (let i = 0; i < 5; i++) bot.emit('physicsTick')
  assert.equal(a.time().age, 1005)
  for (let i = 0; i < 30; i++) bot.emit('physicsTick')
  assert.equal(a.time().age, 1020) // capped at one packet interval
  bot.time.age = 1010 // a late packet must not move IGT backwards
  bot.emit('time')
  assert.equal(a.time().age, 1020)
  const server = stubServer()
  a.infra = server.infra
  const r = await a.setFrozen(true)
  assert.deepEqual(r, { confirmed: true, status: true })
  assert.ok(!bot.calls.some((c) => c[0] === 'chat'), 'server commands never go through the bot chat')
  for (let i = 0; i < 40; i++) bot.emit('physicsTick')
  assert.equal(a.time().age, 1020)
})

test('freeze over RCON: explicit on/off, verified, physics stopped, bridge keeps ticking', async () => {
  const bot = stubBot()
  const server = stubServer()
  const timers = manualTimers()
  const a = adapter(bot, { infra: server.infra, allowFreeze: true, ...timers })
  assert.equal(await a.probeFreeze(), true)
  assert.equal(a.supportsFreeze(), true)
  let ticks = 0
  a.on('tick', () => { ticks += 1 })
  const on = await a.setFrozen(true)
  assert.equal(on.confirmed, true)
  assert.deepEqual(server.commands.slice(-2), ['tick freeze on', 'tick freeze status'])
  assert.equal(bot.physicsEnabled, false, 'no movement packets while frozen')
  timers.fire(); timers.fire()
  assert.equal(ticks, 2, 'a timer drives the bridge tick while physics is off')
  const off = await a.setFrozen(false)
  assert.equal(off.confirmed, true)
  assert.equal(bot.physicsEnabled, true)
  timers.fire()
  assert.equal(ticks, 2, 'the timer stops with the freeze')
})

test('freeze is unsupported without --allow-freeze or when the status command is not understood', async () => {
  assert.equal(await adapter(stubBot(), { infra: stubServer().infra }).probeFreeze(), false)
  const a = adapter(stubBot(), { infra: stubServer({ knowsStatus: false }).infra, allowFreeze: true })
  assert.equal(await a.probeFreeze(), false)
  assert.equal(a.supportsFreeze(), false)
})

test('a rejected freeze command is not confirmed and restores physics', async () => {
  const bot = stubBot()
  const server = stubServer({ rejectFreeze: true })
  const a = adapter(bot, { infra: server.infra, allowFreeze: true, ...manualTimers() })
  await a.probeFreeze()
  const r = await a.setFrozen(true)
  assert.equal(r.confirmed, false)
  assert.equal(a.isFrozen(), false)
  assert.equal(bot.physicsEnabled, true)
})

test('a server found frozen at startup is reported frozen, and a fresh resume sends one explicit off', async () => {
  const bot = stubBot()
  const server = stubServer({ frozen: true })
  const a = adapter(bot, { infra: server.infra, allowFreeze: true, ...manualTimers() })
  await a.probeFreeze()
  assert.equal(a.isFrozen(), true)
  const core = new BridgeCore(a)
  assert.equal(core.ui.frozen, true)
  core.handlers().hello({ protocol: PROTOCOL_VERSION, mode: 'los', config: structuredClone(TEST_CONFIG) })
  await core.handlers().freeze({ frozen: false })
  assert.deepEqual(server.commands.slice(-2), ['tick freeze off', 'tick freeze status'])
  assert.equal(server.frozen, false)
})

test('setFrozen(false) through the core on a fresh running server sends no command', async () => {
  const bot = stubBot()
  const server = stubServer()
  const a = adapter(bot, { infra: server.infra, allowFreeze: true, ...manualTimers() })
  await a.probeFreeze()
  const n = server.commands.length
  const core = new BridgeCore(a)
  const h = core.handlers()
  h.hello({ protocol: PROTOCOL_VERSION, mode: 'los', config: structuredClone(TEST_CONFIG) })
  await h.freeze({ frozen: false })
  assert.equal(server.commands.length, n)
  assert.equal(server.frozen, false)
})

test('Carpet freeze keeps the player ticking: an airborne or burning bot gets no pause; age drift drops it', async () => {
  const bot = stubBot()
  const server = stubServer()
  const timers = manualTimers()
  const a = adapter(bot, { infra: server.infra, allowFreeze: true, ...timers })
  await a.probeFreeze()
  const core = new BridgeCore(a)
  const h = core.handlers()
  h.hello({ protocol: PROTOCOL_VERSION, mode: 'los', config: structuredClone(TEST_CONFIG) })
  await assert.rejects(async () => h.freeze({ frozen: true }), /burning/) // the stub bot is on fire
  bot.entity.metadata[0] = 0
  bot.entity.onGround = false
  await assert.rejects(async () => h.freeze({ frozen: true }), (e) => e.code === ErrorCode.ACTION_FAILED && /airborne/.test(e.message))
  assert.ok(!server.commands.includes('tick freeze on'), 'refused before any command')
  bot.entity.onGround = true
  bot.emit('time')
  await h.freeze({ frozen: true })
  assert.equal(h.status().frozen, true)
  bot.time.age += TEST_CONFIG.freeze.watchdog_ticks + 20 // the world kept running
  bot.emit('time')
  timers.fire()
  assert.equal(h.status().frozen, false)
  assert.equal(h.status().freeze_lost, true)
})

test('mob caps from Carpet over RCON fill the F3 spawn-count fields, per dimension', async () => {
  const bot = stubBot()
  bot.game = { dimension: 'minecraft:overworld' }
  const text = 'Mobcaps for overworld:\n  monster: 12/70\n  creature: 5/10\n  ambient: 0/15\n  water_creature: 2/5\n  water_ambient: 3/20\n  misc: 0/-1'
  const server = stubServer({ mobcaps: text.replace('misc: 0/-1', 'misc: 0/0') })
  const a = adapter(bot, { infra: server.infra, allowCommands: true, mobcapsEveryMs: 0 })
  assert.equal(a.serverF3(), null)
  bot.emit('physicsTick')
  await new Promise((resolve) => setImmediate(resolve))
  assert.ok(server.commands.includes('spawn mobcaps overworld'))
  const f3 = a.serverF3()
  assert.equal(f3.mob_counts.monster, 12)
  assert.equal(f3.mob_counts.creature, 5)
  assert.equal(f3.mob_counts.water, 5)
  assert.equal(f3.spawn_chunks, null, 'never derived from a cap')
  bot.game.dimension = 'minecraft:the_nether'
  assert.equal(a.serverF3(), null, 'counts of another dimension are not shown')
})

test('mirror attach goes over RCON (spectator mode first), never the bot chat', async () => {
  const bot = stubBot()
  const server = stubServer()
  const a = adapter(bot, { infra: server.infra, allowCommands: true })
  await a.spectate('mirror_cam')
  assert.deepEqual(server.commands, ['gamemode spectator mirror_cam', 'spectate bot mirror_cam'])
  assert.ok(!bot.calls.some((c) => c[0] === 'chat'))
})

test('sounds are named from the registry; chat keeps translation keys', () => {
  const bot = stubBot()
  const reg = { 'minecraft:sound_event': { entries: { 'minecraft:entity.creeper.primed': { protocol_id: 42 } } } }
  const a = adapter(bot, { registries: reg })
  const sounds = []
  const chat = []
  a.on('sound', (s) => sounds.push(s))
  a.on('chat', (c) => chat.push(c))
  bot._client.emit('sound_effect', { soundId: 42, soundCategory: 5, x: 80, y: 512, z: -16, volume: 1, pitch: 1 })
  bot._client.emit('sound_effect', { soundId: 9999, soundCategory: 0, x: 0, y: 0, z: 0, volume: 1, pitch: 1 })
  bot._client.emit('named_sound_effect', { soundName: 'minecraft:entity.ender_eye.death', soundCategory: 6, x: 8, y: 8, z: 8, volume: 1, pitch: 1 })
  assert.deepEqual(sounds.map((s) => s.name), ['entity.creeper.primed', null, 'entity.ender_eye.death'])
  assert.deepEqual(sounds[0].pos, [10, 64, -2])
  assert.equal(sounds[0].category, 'hostile')
  const msg = { toString: () => 'bot tried to swim in lava', translate: 'death.attack.lava', with: [{ translate: 'entity.minecraft.player' }] }
  bot.emit('message', msg, 'system')
  bot.emit('message', { toString: () => 'Respawn point set', translate: 'block.minecraft.set_spawn' }, 'game_info')
  assert.deepEqual(chat.map((c) => [c.kind, c.translate]), [['system', 'death.attack.lava'], ['actionbar', 'block.minecraft.set_spawn']])
  assert.deepEqual(chat[0].args, ['entity.minecraft.player'])
})

test('keys and buttons use the vanilla client packets and use precedence', () => {
  const bot = stubBot()
  const a = adapter(bot)
  a.drop(false)
  a.drop(true)
  a.swapOffhand()
  assert.deepEqual(bot._client.written.map(([n, p]) => [n, p.status]), [['block_dig', 4], ['block_dig', 3], ['block_dig', 6]])
  const placed = a.usePress()
  assert.equal(placed.action, 'place')
  assert.equal(bot.calls.at(-1)[0], 'placeBlock')
  bot.blockAtCursor = () => ({ name: 'chest', position: v(0, 64, -2), face: 2 })
  assert.equal(a.usePress().action, 'activate_block')
  bot.heldItem = null
  bot.blockAtCursor = () => null
  assert.equal(a.usePress().action, 'none')
  bot.blockAtCursor = () => ({ name: 'stone', position: v(0, 63, -2), face: 1 })
  assert.equal(a.attackPress().target, 'block')
  assert.equal(bot.calls.at(-1)[0], 'dig')
  bot.entityAtCursor = () => bot.entities[7]
  assert.deepEqual(a.attackPress(), { target: 'entity', entity_id: 7 })
})

test('right click follows the vanilla precedence: entity, block interaction, use-on-block, item', () => {
  const bot = stubBot()
  const a = adapter(bot)
  bot.entities[8] = { id: 8, name: 'boat', type: 'object', position: v(0.5, 64, -1.5), width: 1.375, height: 0.5625 }
  bot.entityAtCursor = () => bot.entities[8]
  assert.equal(a.usePress().action, 'interact_entity')
  assert.deepEqual(bot.calls.at(-1), ['mount', 8])
  assert.ok(!bot.calls.some((c) => c[0] === 'placeBlock'), 'no block placed behind the boat')
  bot.entityAtCursor = () => bot.entities[7] // a creeper passes the click to the held item
  assert.equal(a.usePress().action, 'interact_entity+use_item')
  assert.deepEqual(bot.calls.slice(-2).map((c) => c[0]), ['activateEntity', 'activateItem'])
  bot.entityAtCursor = () => null
  bot.heldItem = { name: 'flint_and_steel', count: 1 }
  bot.blockAtCursor = () => ({ name: 'obsidian', position: v(0, 63, -2), face: 1 })
  assert.equal(a.usePress().action, 'use_on_block')
  assert.equal(bot.calls.at(-1)[0], 'activateBlock', 'flint and steel is used on the obsidian face (portal lights)')
  bot.heldItem = { name: 'ender_eye', count: 3 }
  bot.blockAtCursor = () => ({ name: 'end_portal_frame', position: v(0, 63, -2), face: 1, getProperties: () => ({ eye: false }) })
  assert.equal(a.usePress().action, 'use_on_block')
  assert.equal(bot.calls.at(-1)[0], 'activateBlock', 'the eye goes into the frame, not thrown')
  bot.blockAtCursor = () => ({ name: 'end_portal_frame', position: v(0, 63, -2), face: 1, getProperties: () => ({ eye: true }) })
  assert.equal(a.usePress().action, 'use_item')
  assert.deepEqual(bot.calls.at(-1), ['activateItem', false])
})

test('recipe-book craft: count single requests, or makeAll only on request', async () => {
  const bot = stubBot()
  const a = adapter(bot)
  bot.inventory.id = 0
  const n = await a.craft('minecraft:oak_planks', 2, false, 1)
  assert.equal(n, 2)
  const writes = bot._client.written.filter(([name]) => name === 'craft_recipe_request')
  assert.deepEqual(writes.map(([, p]) => p.makeAll), [false, false])
  await a.craft('minecraft:oak_planks', 1, true, 1)
  assert.equal(bot._client.written.at(-1)[1].makeAll, true)
})

test('boss bars and inventory map to wire slots', () => {
  const a = adapter(stubBot())
  assert.deepEqual(a.bossBars(), [{ name: 'Ender Dragon', fraction: 0.25, color: 5 }])
  const inv = a.inventorySlots()
  assert.equal(inv.length, 46)
  assert.deepEqual(inv[36], { item: 'minecraft:cobblestone', count: 5 })
  assert.equal(a.openWindow(), null)
})
