import test from 'node:test'
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import { CameraSlew, wrapPi } from '../lib/camera.mjs'
import { dispatch, ErrorCode, RpcError } from '../lib/rpc.mjs'
import { clientLight, dayOf, targeted } from '../lib/f3.mjs'
import { attributeValue, classifyBlock, effectId, soundRegistry } from '../lib/adapter.mjs'
import { entityTags } from '../lib/metadata.mjs'
import { viewDirection } from '../lib/los.mjs'

const require = createRequire(import.meta.url)

test('camera slew converges without overshoot and wraps across +-pi', () => {
  const slew = new CameraSlew({ maxDegPerTick: 12, maxAccelDegPerTick2: 2.4, toleranceDeg: 0.05 })
  let yaw = 3.0
  let pitch = 0
  slew.setTarget(-3.0, 0.5)
  const maxStep = (12 * Math.PI) / 180 + 1e-12
  let ticks = 0
  for (; ticks < 500; ticks++) {
    const r = slew.step(yaw, pitch)
    assert.ok(Math.abs(wrapPi(r.yaw - yaw)) <= maxStep)
    yaw = r.yaw
    pitch = r.pitch
    if (r.done) break
  }
  assert.ok(ticks < 500)
  assert.ok(Math.abs(wrapPi(yaw - -3.0)) < 1e-9, 'took the short way across pi')
  assert.ok(Math.abs(pitch - 0.5) < 1e-9)
})

test('camera slew settles within half a sensitivity step of a quantised camera', () => {
  const slew = new CameraSlew({ maxDegPerTick: 12, maxAccelDegPerTick2: 2.4, toleranceDeg: 0.05, quantumDeg: 0.15 })
  const q = (0.15 * Math.PI) / 180
  let yaw = 0
  slew.setTarget((10.07 * Math.PI) / 180, 0)
  let done = false
  for (let t = 0; t < 60 && !done; t++) {
    const r = slew.step(yaw, 0)
    yaw += Math.round((r.yaw - yaw) / q) * q // what bot.look does with the requested angle
    done = r.done
  }
  assert.ok(done, 'settles instead of chasing a sub-step residual until max_ticks')
  assert.ok(Math.abs(yaw - (10.07 * Math.PI) / 180) <= q / 2 + 1e-12)
})

test('camera slew accelerates gradually', () => {
  const slew = new CameraSlew({ maxDegPerTick: 12, maxAccelDegPerTick2: 2.4, toleranceDeg: 0.05 })
  slew.setTarget(1.5, 0)
  const r1 = slew.step(0, 0)
  assert.ok(Math.abs(r1.yaw - (2.4 * Math.PI) / 180) < 1e-9)
})

test('dispatcher implements JSON-RPC 2.0 errors', async () => {
  const handlers = {
    ok: () => 42,
    bad: () => { throw new RpcError(ErrorCode.ACTION_FAILED, 'nope', { x: 1 }) },
    boom: () => { throw new Error('kaput') }
  }
  assert.equal((await dispatch('not json', handlers)).error.code, ErrorCode.PARSE)
  assert.equal((await dispatch('{"id":1}', handlers)).error.code, ErrorCode.INVALID_REQUEST)
  assert.equal((await dispatch('{"jsonrpc":"2.0","id":1,"method":"nope"}', handlers)).error.code, ErrorCode.METHOD_NOT_FOUND)
  assert.equal((await dispatch('{"jsonrpc":"2.0","id":1,"method":"ok","params":[1]}', handlers)).error.code, ErrorCode.INVALID_PARAMS)
  assert.equal((await dispatch('{"jsonrpc":"2.0","id":1,"method":"ok"}', handlers)).result, 42)
  const bad = await dispatch('{"jsonrpc":"2.0","id":2,"method":"bad"}', handlers)
  assert.deepEqual(bad.error, { code: ErrorCode.ACTION_FAILED, message: 'nope', data: { x: 1 } })
  assert.equal((await dispatch('{"jsonrpc":"2.0","id":3,"method":"boom"}', handlers)).error.code, ErrorCode.INTERNAL)
  assert.equal(await dispatch('{"jsonrpc":"2.0","method":"ok"}', handlers), null, 'notifications get no response')
  assert.equal((await dispatch('{"jsonrpc":"2.0","id":4,"method":"toString"}', handlers)).error.code, ErrorCode.METHOD_NOT_FOUND)
})

test('client light and day follow the overlay', () => {
  assert.equal(clientLight(15, 3), 15)
  assert.equal(clientLight(0, 7), 7)
  assert.equal(clientLight(null, 7), null)
  assert.equal(dayOf(0, 24000), 0)
  assert.equal(dayOf(24000 * 3 + 5, 24000), 3)
  assert.equal(dayOf(null, 24000), null)
  assert.equal(dayOf(100, null), null, 'no day length, no day')
})

test('targeted block ignores fluids; targeted fluid finds them', () => {
  const nameAt = (x, y, z) => (y === 63 ? 'stone' : y === 64 && z === -2 ? 'water' : 'air')
  const t = targeted([0.5, 65.62, 0.5], viewDirection(0, -0.6), 20, nameAt)
  assert.equal(t.block.name, 'minecraft:stone')
  assert.deepEqual(t.fluid, { pos: [0, 64, -2], name: 'minecraft:water' })
  const none = targeted([0.5, 65.62, 0.5], viewDirection(0, 0.5), 5, nameAt)
  assert.equal(none.block, null)
  assert.equal(none.fluid, null)
})

test('effect ids, attribute values and block classes', () => {
  assert.equal(effectId('FireResistance'), 'fire_resistance')
  assert.equal(effectId('HeroOfTheVillage'), 'hero_of_the_village')
  assert.equal(effectId('Speed'), 'speed')
  assert.equal(attributeValue({ value: 4, modifiers: [{ operation: 0, amount: -2.4 }] }), 4 - 2.4)
  assert.equal(attributeValue({ value: 2, modifiers: [{ operation: 1, amount: 0.5 }, { operation: 2, amount: 1 }] }), 6)
  assert.equal(attributeValue(undefined), null)
  const data = require('minecraft-data')('1.16.1')
  assert.equal(classifyBlock(data.blocksByName.stone).kind, 'stop')
  assert.equal(classifyBlock(data.blocksByName.air).kind, 'pass')
  assert.equal(classifyBlock(data.blocksByName.glass).kind, 'pass')
  assert.equal(classifyBlock(data.blocksByName.oak_leaves).kind, 'pass')
  assert.equal(classifyBlock(data.blocksByName.lava).kind, 'stop')
  assert.equal(classifyBlock(data.blocksByName.water).kind, 'mark')
  assert.equal(classifyBlock(data.blocksByName.fire).kind, 'mark')
  assert.equal(classifyBlock(data.blocksByName.torch).kind, 'pass')
  assert.equal(classifyBlock(undefined), null)
})

test('sound registry maps protocol ids from registries.json', () => {
  const reg = { 'minecraft:sound_event': { entries: { 'minecraft:entity.creeper.primed': { protocol_id: 7 } } } }
  assert.equal(soundRegistry(reg).get(7), 'minecraft:entity.creeper.primed')
  assert.equal(soundRegistry(null).size, 0)
})

test('metadata tags are hints keyed by entity name', () => {
  assert.deepEqual(entityTags('creeper', Object.assign([], { 15: 1 })), ['charging'])
  assert.deepEqual(entityTags('creeper', Object.assign([], { 15: -1 })), [])
  assert.deepEqual(entityTags('cow', [1, 2, 3]), [])
  assert.deepEqual(entityTags('zombie', undefined), [])
})
