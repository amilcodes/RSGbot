import test from 'node:test'
import assert from 'node:assert/strict'
import { BridgeCore, itemUsesOnBlock, playerTickHazard, useDecision, validateConfig } from '../lib/core.mjs'
import { FakeWorld, defaultScene } from '../lib/fakeworld.mjs'
import { dispatch, ErrorCode } from '../lib/rpc.mjs'
import { PROTOCOL_VERSION, pieChildren, pieNavigate, tickingBlockEntityType } from '../lib/snapshot.mjs'
import { TEST_CONFIG } from './session_config.mjs'

function setup (opts = {}, scene = defaultScene()) {
  const world = new FakeWorld(scene)
  const core = new BridgeCore(world, opts)
  const h = core.handlers()
  return { world, core, h }
}

async function hello (h, mode = 'los') {
  return h.hello({ protocol: PROTOCOL_VERSION, mode, client: 'test', config: structuredClone(TEST_CONFIG) })
}

/** Run an action that resolves after ticks, ticking the fake world until it settles. */
async function run (world, promise, maxTicks = 400) {
  let done = false
  let value
  let error
  promise.then((v) => { done = true; value = v }, (e) => { done = true; error = e })
  for (let i = 0; i < maxTicks && !done; i++) {
    world.tick()
    await new Promise((resolve) => setImmediate(resolve))
  }
  if (error) throw error
  assert.ok(done, 'action did not settle')
  return value
}

test('hello validates protocol, mode and config', async () => {
  const { h } = setup()
  assert.throws(() => h.hello({ protocol: 99, mode: 'los', config: TEST_CONFIG }), /protocol mismatch/)
  assert.throws(() => h.hello({ protocol: PROTOCOL_VERSION, mode: 'x', config: TEST_CONFIG }), /mode/)
  assert.throws(() => h.hello({ protocol: PROTOCOL_VERSION, mode: 'los', config: { camera: {} } }), /missing/)
  const r = await hello(h)
  assert.equal(r.protocol, PROTOCOL_VERSION)
  assert.equal(r.world, 'fake')
  assert.equal(r.mode, 'los')
})

test('full snapshots need a bridge started with --allow-full', async () => {
  const { h } = setup()
  await assert.rejects(async () => hello(h, 'full'), (e) => e.code === ErrorCode.FORBIDDEN)
  const ok = setup({ allowFull: true })
  await hello(ok.h, 'full')
  const s = ok.h.snapshot({})
  assert.ok(s.privileged && Array.isArray(s.privileged.entities))
  assert.ok(s.privileged.entities.some((e) => e.name === 'zombie'), 'labels include occluded entities')
})

test('LOS snapshot hides the occluded zombie but the F3 counter still renders it', async () => {
  const { h } = setup()
  await hello(h)
  const s = h.snapshot({})
  assert.equal(s.v, PROTOCOL_VERSION)
  assert.equal(s.mode, 'los')
  assert.equal(s.privileged, null)
  const names = s.entities.map((e) => e.name)
  assert.ok(names.includes('cow'))
  assert.ok(!names.includes('zombie'))
  assert.equal(s.f3.entities_loaded, 3) // player + zombie + cow
  assert.equal(s.f3.entities_rendered, 2) // frustum culling only: the zombie behind the wall counts
  assert.equal(s.f3.mob_counts, null)
  assert.equal(s.f3.local_difficulty, null)
  assert.equal(s.f3.day, null, 'the day is printed on the local-difficulty line')
  assert.equal(s.server_tick, s.tick)
  assert.deepEqual(s.f3.targeted_block, { pos: [0, 65, -6], name: 'minecraft:stone' })
  assert.equal(s.f3.light_client, 15)
  assert.equal(s.f3.biome, 'minecraft:plains')
})

test('main inventory and effect timers appear only on the inventory screen', async () => {
  const { h, world } = setup()
  await hello(h)
  let s = h.snapshot({})
  assert.equal(s.screen.type, 'in_game')
  assert.equal(s.screen.slots, null)
  assert.equal(s.hotbar.length, 9)
  assert.equal(s.hotbar[0].item, 'minecraft:cobblestone')
  world.me.effects = undefined
  h.open_inventory({})
  s = h.snapshot({})
  assert.equal(s.screen.type, 'inventory')
  assert.equal(Object.keys(s.screen.slots).length, 46)
  await h.close_screen({})
  assert.equal(h.snapshot({}).screen.type, 'in_game')
})

test('F3 toggle hides the debug block', async () => {
  const { h } = setup()
  await hello(h)
  assert.equal(h.chord({ chord: 'f3' }).f3_open, false)
  const s = h.snapshot({})
  assert.deepEqual(s.f3, { open: false })
})

test('look is smoothed: it takes several ticks and respects the velocity cap', async () => {
  const { h, world } = setup()
  await hello(h)
  const r = await run(world, h.look({ yaw: Math.PI / 2, pitch: 0 }))
  assert.equal(r.settled, true)
  const cap = TEST_CONFIG.smoothing.max_deg_per_tick
  assert.ok(r.ticks >= Math.ceil(90 / cap), `ticks ${r.ticks}`)
  assert.ok(Math.abs(world.me.yaw - Math.PI / 2) < 1e-9) // 90 degrees is on the 0.15 degree grid
  assert.equal(r.yaw, world.me.yaw, 'the result reports where the camera actually is')
  const instant = await run(world, h.look({ yaw: 0, pitch: 0.2, smooth: false }))
  assert.equal(instant.ticks, 1)
})

test('move holds controls for exactly N ticks and moves along the camera yaw', async () => {
  const { h, world } = setup()
  await hello(h)
  const z0 = world.me.pos[2]
  const r = await run(world, h.move({ controls: { forward: true }, ticks: 5 }))
  assert.equal(r.ticks, 5)
  assert.ok(world.me.pos[2] < z0, 'forward at yaw 0 is north (-Z)')
  assert.deepEqual(Object.values(world.controls).filter(Boolean), [])
  assert.throws(() => h.move({ controls: { fly: true }, ticks: 1 }), /unknown control/)
})

test('attack held on a block digs it; released early it does not', async () => {
  const { h, world } = setup()
  await hello(h)
  await run(world, h.look({ yaw: 0, pitch: -Math.PI / 2 + 0.01, smooth: false }))
  const short = await run(world, h.attack({ hold_ticks: 2 }))
  assert.equal(short.target, 'block')
  assert.ok(world.blocks.has('0,63,0'))
  const long = await run(world, h.attack({ hold_ticks: 10 }))
  assert.equal(long.target, 'block')
  assert.ok(!world.blocks.has('0,63,0'))
  assert.equal(h.snapshot({}).player.attack_ticks_since >= 0, true)
})

test('use opens a chest, window clicks wait for the cursor path, close returns to the game', async () => {
  const { h, world } = setup()
  await hello(h)
  world.me.pos = [3.5, 64, 4.5]
  await run(world, h.look({ yaw: 0, pitch: -0.6, smooth: false }))
  const u = await run(world, h.use({ hold_ticks: 1 }))
  assert.equal(u.action, 'activate_block')
  assert.equal(h.snapshot({}).screen.type, 'chest_small')
  const before = world.age
  const c = await run(world, h.window_click({ slot: 27, button: 'left', shift: false, path_ticks: 6 }))
  assert.equal(c.ticks, 6)
  assert.ok(world.age - before >= 6)
  assert.deepEqual(world.log.at(-1), ['click', 27, 0, false])
  await h.close_screen({})
  assert.equal(h.snapshot({}).screen.type, 'in_game')
  await assert.rejects(async () => h.window_click({ slot: 1 }), (e) => e.code === ErrorCode.ACTION_FAILED)
})

test('use places a held block on the targeted face', async () => {
  const { h, world } = setup()
  await hello(h)
  await run(world, h.look({ yaw: 0, pitch: -Math.PI / 2 + 0.01, smooth: false }))
  const u = await run(world, h.use({ hold_ticks: 1 }))
  assert.equal(u.action, 'place')
  assert.ok(world.blocks.has('0,64,0'))
  assert.equal(world.inv[36].count, 31)
})

test('look to a target off the 0.15 degree grid settles within a few ticks (quantised camera)', async () => {
  const { h, world } = setup()
  await hello(h)
  const target = (37.123 * Math.PI) / 180
  const r = await run(world, h.look({ yaw: target, pitch: (-11.07 * Math.PI) / 180 }))
  assert.equal(r.settled, true)
  assert.ok(r.ticks < 30, `ticks ${r.ticks}`)
  const quantum = (TEST_CONFIG.smoothing.quantum_deg * Math.PI) / 180
  assert.ok(Math.abs(world.me.yaw - target) <= quantum / 2 + 1e-9)
  // A sub-step relative look cannot move a quantised camera: it settles at once instead of timing out.
  const tiny = await run(world, h.look({ yaw: (0.05 * Math.PI) / 180, pitch: 0, mode: 'rel' }))
  assert.equal(tiny.settled, true)
  assert.ok(tiny.ticks <= 2)
})

test('use decision follows the vanilla precedence', () => {
  const base = { targetEntity: null, targetBlock: true, targetInteractive: false, holdingBlockItem: false, holdingItem: true, itemUsesOnBlock: false, sneaking: false }
  assert.equal(useDecision({ ...base, targetInteractive: true, holdingBlockItem: true }), 'activate_block')
  assert.equal(useDecision({ ...base, targetInteractive: true, holdingBlockItem: true, sneaking: true }), 'place')
  assert.equal(useDecision({ ...base }), 'use_item')
  assert.equal(useDecision({ ...base, itemUsesOnBlock: true }), 'use_on_block')
  assert.equal(useDecision({ ...base, targetEntity: 'boat', targetBlock: true }), 'interact_entity', 'an entity takes the click before any block')
  assert.equal(useDecision({ ...base, targetEntity: 'zombie' }), 'interact_entity+use_item')
  assert.equal(useDecision({ ...base, targetEntity: 'zombie', holdingItem: false }), 'interact_entity')
  assert.equal(useDecision({ ...base, targetBlock: false, holdingItem: false }), 'none')
  assert.equal(itemUsesOnBlock('flint_and_steel', 'obsidian'), true)
  assert.equal(itemUsesOnBlock('ender_eye', 'end_portal_frame', { eye: false }), true)
  assert.equal(itemUsesOnBlock('ender_eye', 'end_portal_frame', { eye: true }), false, 'a filled frame passes: the eye is thrown')
  assert.equal(itemUsesOnBlock('ender_eye', 'stone'), false)
  assert.equal(itemUsesOnBlock('bone_meal', 'oak_sapling'), true)
})

test('use: flint and steel lights obsidian, an ender eye goes into a frame, aimed at stone it is thrown', async () => {
  const { h, world } = setup()
  await hello(h)
  await run(world, h.look({ yaw: 0, pitch: -Math.PI / 2 + 0.01, smooth: false }))
  world.blocks.set('0,63,0', 'obsidian')
  world.inv[36] = { item: 'minecraft:flint_and_steel', count: 1 }
  assert.equal((await run(world, h.use({ hold_ticks: 1 }))).action, 'use_on_block')
  assert.equal(world.blocks.get('0,64,0'), 'fire')
  world.blocks.delete('0,64,0')
  world.blocks.set('0,63,0', 'end_portal_frame')
  world.inv[36] = { item: 'minecraft:ender_eye', count: 2 }
  assert.equal((await run(world, h.use({ hold_ticks: 1 }))).action, 'use_on_block')
  assert.ok(world.frameEyes.has('0,63,0'))
  assert.equal(world.inv[36].count, 1)
  assert.equal((await run(world, h.use({ hold_ticks: 1 }))).action, 'use_item', 'a filled frame passes to the item')
  world.blocks.set('0,63,0', 'stone')
  assert.equal((await run(world, h.use({ hold_ticks: 1 }))).action, 'use_item')
  assert.deepEqual(world.log.at(-1), ['use_item', 'minecraft:ender_eye'])
})

test('use on a boat mounts it, even with a block in hand', async () => {
  const scene = defaultScene()
  scene.entities.push({ id: 9, name: 'boat', kind: 'object', pos: [0.5, 64, -1.5], width: 1.375, height: 0.5625 })
  const { h, world } = setup({}, scene)
  await hello(h)
  await run(world, h.look({ yaw: 0, pitch: -0.7, smooth: false }))
  const u = await run(world, h.use({ hold_ticks: 1 }))
  assert.equal(u.action, 'interact_entity')
  assert.equal(u.entity_id, 9)
  assert.equal(h.snapshot({}).player.vehicle, 'boat')
  assert.ok(!world.log.some((e) => e[0] === 'place'), 'no block placed behind the boat')
})

test('set_controls holds the mouse buttons until released: attack keeps digging block after block', async () => {
  const { h, world } = setup()
  await hello(h)
  world.blocks.set('0,62,0', 'stone')
  await run(world, h.look({ yaw: 0, pitch: -Math.PI / 2 + 0.01, smooth: false }))
  const r = h.set_controls({ controls: {}, buttons: { attack: true } })
  assert.equal(r.buttons.attack, true)
  for (let i = 0; i < 40; i++) world.tick()
  assert.ok(!world.blocks.has('0,63,0') && !world.blocks.has('0,62,0'), 'a held button breaks the next block too')
  h.set_controls({ controls: {}, buttons: { attack: false } })
  assert.equal(world.dig, null)
  world.blocks.set('0,61,0', 'stone')
  for (let i = 0; i < 20; i++) world.tick()
  assert.ok(world.blocks.has('0,61,0'), 'released: no more digging')
})

test('a held use button repeats the press at the item-use cooldown', async () => {
  const { h, world } = setup()
  await hello(h)
  await run(world, h.look({ yaw: 0, pitch: -Math.PI / 2 + 0.01, smooth: false }))
  h.set_controls({ controls: {}, buttons: { use: true } })
  for (let i = 0; i < TEST_CONFIG.player.use_repeat_ticks * 2; i++) world.tick()
  assert.equal(world.log.filter((e) => e[0] === 'place').length, 3, 'the press plus two repeats')
  h.release_all({})
  assert.equal(h.status().frozen, false)
  for (let i = 0; i < 12; i++) world.tick()
  assert.equal(world.log.filter((e) => e[0] === 'place').length, 3)
})

test('pie chart: Shift+F3 then digits descend the core profiler path to the spawner entry', async () => {
  const { h, world } = setup()
  await hello(h)
  assert.throws(() => h.chord({ chord: 'pie+1' }), (e) => e.code === ErrorCode.ACTION_FAILED)
  h.chord({ chord: 'shift+f3' })
  let s = h.snapshot({})
  assert.deepEqual(s.pie.path, ['root'])
  for (const digit of [1, 1, 1, 2]) { h.chord({ chord: `pie+${digit}` }); h.snapshot({}) }
  s = h.snapshot({})
  assert.deepEqual(s.pie.path, ['root', 'tick', 'level', 'entities', 'blockEntities'], 'rsg.core.observation.PieChart path')
  assert.ok(s.pie.entries.some((e) => e.name === 'mob_spawner'), JSON.stringify(s.pie.entries))
  // The section lists ticking block entities in loaded chunks wherever the camera faces.
  await run(world, h.look({ yaw: Math.PI, pitch: 0, smooth: false }))
  for (let i = 0; i < TEST_CONFIG.pie.refresh_ticks; i++) world.tick()
  assert.ok(h.snapshot({}).pie.entries.some((e) => e.name === 'mob_spawner'), 'facing away still lists the spawner')
  h.chord({ chord: 'pie+0' })
  assert.deepEqual(h.snapshot({}).pie.path, ['root', 'tick', 'level', 'entities'])
  h.chord({ chord: 'f3' })
  assert.equal(h.snapshot({}).pie, null, 'the pie is drawn only with F3 open')
})

test('pie navigation and ticking block entity naming are pure', () => {
  assert.deepEqual(pieNavigate(['root'], 0, new Set()), ['root'])
  assert.deepEqual(pieNavigate(['root'], 5, new Set()), ['root'])
  assert.deepEqual(pieChildren(['root', 'tick', 'level', 'entities'], new Set()), ['regular'])
  assert.equal(tickingBlockEntityType('spawner'), 'mob_spawner')
  assert.equal(tickingBlockEntityType('red_bed'), null, 'beds do not tick')
  assert.equal(tickingBlockEntityType('oak_sign'), null)
  assert.equal(tickingBlockEntityType('stone'), null)
})

test('denied chords and widgets are refused even outside ruleset runs', async () => {
  const { h } = setup()
  await hello(h)
  for (const chord of ['t', '/', 'f3+c', 'f3+n', 'esc', 'f3+esc']) {
    assert.throws(() => h.chord({ chord }), (e) => e.code === ErrorCode.FORBIDDEN, chord)
  }
  await assert.rejects(async () => h.click_widget({ widget: 'pause_menu.save_and_quit' }), (e) => e.code === ErrorCode.FORBIDDEN)
  await assert.rejects(async () => h.click_widget({ widget: 'pause_menu.open_to_lan' }), (e) => e.code === ErrorCode.FORBIDDEN)
})

test('freeze pauses the world: screen shows the pause menu, actions are refused, age stops', async () => {
  const { h, world } = setup()
  await hello(h)
  await h.freeze({ frozen: true, variant: 'esc_menu' })
  const age = world.age
  const pos = [...world.me.pos]
  world.controls.forward = true
  world.tick(); world.tick()
  assert.equal(world.age, age)
  assert.deepEqual(world.me.pos, pos, 'nothing moves while frozen')
  assert.equal(h.snapshot({}).screen.type, 'pause_menu')
  assert.equal(h.snapshot({}).frozen, true)
  assert.throws(() => h.move({ controls: { forward: true }, ticks: 1 }), /frozen/)
  await h.freeze({ frozen: false })
  assert.equal(h.snapshot({}).screen.type, 'in_game')
  await h.freeze({ frozen: true, variant: 'f3_esc' })
  assert.equal(h.snapshot({}).screen.type, 'pause_f3esc')
})

test('an unconfirmed freeze is never reported, and unfreeze on a running world sends nothing', async () => {
  const { h, world } = setup()
  await hello(h)
  let calls = 0
  const orig = world.setFrozen.bind(world)
  world.setFrozen = async (f) => { calls += 1; return orig(f) }
  await h.freeze({ frozen: false })
  assert.equal(calls, 0, 'a defensive resume on a running world issues no command')
  world.freezeFails = true
  await assert.rejects(async () => h.freeze({ frozen: true }), (e) => e.code === ErrorCode.ACTION_FAILED && /did not confirm/.test(e.message))
  assert.equal(h.status().frozen, false)
  assert.equal(h.snapshot({}).screen.type, 'in_game')
})

test('the freeze watchdog drops a pause whose world age keeps advancing', async () => {
  const { h, world } = setup()
  await hello(h)
  await h.freeze({ frozen: true })
  world.freezeLeaks = true
  for (let i = 0; i <= TEST_CONFIG.freeze.watchdog_ticks + 1; i++) world.tick()
  const st = h.status()
  assert.equal(st.frozen, false)
  assert.equal(st.freeze_lost, true)
})

test('a freeze that keeps the player ticking is refused while the player is burning, drowning or airborne', async () => {
  const { h, world } = setup()
  await hello(h)
  world.freezeKeepsPlayerTicking = true
  world.me.onFire = true
  await assert.rejects(async () => h.freeze({ frozen: true }), (e) => e.code === ErrorCode.ACTION_FAILED && /burning/.test(e.message))
  world.me.onFire = false
  world.me.onGround = false
  await assert.rejects(async () => h.freeze({ frozen: true }), /airborne/)
  world.me.onGround = true
  await h.freeze({ frozen: true })
  assert.equal(h.status().frozen, true)
  assert.equal(playerTickHazard({ onGround: true, effects: [{ name: 'poison' }], food: 10 }, null, null), 'affected by poison')
  assert.equal(playerTickHazard({ onGround: true, effects: [], food: 10 }, 'water', null), 'underwater (air keeps draining)')
  assert.equal(playerTickHazard({ onGround: true, effects: [], food: 10 }, null, null), null)
})

test('ending the session lifts a freeze it left behind and releases held buttons', async () => {
  const { h, world, core } = setup()
  await hello(h)
  h.set_controls({ controls: { forward: true }, buttons: { use: true } })
  await core.endSession()
  assert.equal(world.frozen, false)
  await hello(h)
  await h.freeze({ frozen: true })
  await core.endSession()
  assert.equal(world.frozen, false)
  assert.equal(core.ui.frozen, false)
  assert.equal(core.session, null)
  assert.deepEqual(Object.values(world.controls).filter(Boolean), [])
})

test('recipe-book craft sends one request per item, or one craft-all request', async () => {
  const { h, world } = setup()
  await hello(h)
  h.open_inventory({})
  await h.click_widget({ widget: 'inventory.recipe_book_toggle' })
  const r = await h.craft({ item: 'minecraft:oak_planks', count: 2 })
  assert.equal(r.requests, 2)
  assert.deepEqual(world.log.filter((e) => e[0] === 'craft_request'), [['craft_request', 'minecraft:oak_planks', false], ['craft_request', 'minecraft:oak_planks', false]])
  const all = await h.craft({ item: 'minecraft:oak_planks', count: 1, all: true })
  assert.equal(all.requests, 1)
  assert.deepEqual(world.log.at(-1), ['craft_request', 'minecraft:oak_planks', true])
})

test('death shows the death screen with the message; respawn widget clears it', async () => {
  const { h, world } = setup()
  await hello(h)
  world.kill()
  const s = h.snapshot({})
  assert.equal(s.screen.type, 'death')
  assert.equal(s.death.dead, true)
  assert.equal(s.death.translate, 'death.fell.accident.generic')
  assert.ok(s.chat.some((c) => c.translate === 'death.fell.accident.generic'))
  await h.click_widget({ widget: 'death.respawn' })
  const after = h.snapshot({})
  assert.equal(after.death.dead, false)
  assert.equal(after.screen.type, 'in_game')
})

test('sounds and chat age out of their display windows', async () => {
  const { h, world } = setup()
  await hello(h)
  world.hearSound('entity.creeper.primed', [2, 64, -2])
  let s = h.snapshot({})
  assert.equal(s.sounds.length, 1)
  assert.equal(s.sounds[0].name, 'entity.creeper.primed')
  for (let i = 0; i < TEST_CONFIG.windows.sound_ticks + 1; i++) world.tick()
  s = h.snapshot({})
  assert.equal(s.sounds.length, 0)
})

test('subscribe streams snapshot notifications at the requested rate', async () => {
  const { h, world, core } = setup()
  await hello(h)
  const got = []
  core.on('notify', (m) => got.push(m))
  h.subscribe({ rate_hz: 10 })
  for (let i = 0; i < 10; i++) world.tick()
  assert.equal(got.length, 5)
  assert.equal(got[0].method, 'snapshot')
  assert.ok(got[1].params.seq > got[0].params.seq)
})

test('release_all drops held keys and resolves pending holds', async () => {
  const { h, world } = setup()
  await hello(h)
  const p = h.move({ controls: { forward: true, sprint: true }, ticks: 100 })
  world.tick()
  h.release_all({})
  const r = await p
  assert.equal(r.superseded, true)
  assert.deepEqual(Object.values(world.controls).filter(Boolean), [])
})

test('render-distance chords adjust the client setting', async () => {
  const { h } = setup()
  await hello(h)
  assert.equal(h.chord({ chord: 'f3+f' }).render_distance, 9)
  assert.equal(h.chord({ chord: 'f3+shift+f' }).render_distance, 8)
  assert.equal(h.snapshot({}).f3.render_distance, 8)
})

test('requests before hello are refused through the dispatcher', async () => {
  const { h } = setup()
  const res = await dispatch(JSON.stringify({ jsonrpc: '2.0', id: 1, method: 'snapshot', params: {} }), h)
  assert.equal(res.error.code, ErrorCode.INVALID_REQUEST)
})

test('validateConfig rejects nonsense camera values', () => {
  const bad = structuredClone(TEST_CONFIG)
  bad.camera.fov_deg = 400
  assert.throws(() => validateConfig(bad), /fov/)
})
