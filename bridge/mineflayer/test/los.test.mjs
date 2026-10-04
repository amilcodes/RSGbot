import test from 'node:test'
import assert from 'node:assert/strict'
import { boxInFrustum, cameraBasis, entityVisibility, frustumTangents, gridRay, pointInFrustum, raycast, segmentClear, visibleSurface, viewDirection, withinEntityRenderDistance } from '../lib/los.mjs'
import { FIXTURE, fixtureClassifier } from './fixture_world.mjs'

const classify = fixtureClassifier()
const tan = frustumTangents(FIXTURE.camera.fov_deg, FIXTURE.camera.aspect)
const close = (a, b, eps = 1e-9) => Math.abs(a - b) <= eps

for (const c of FIXTURE.raycasts) {
  test(`raycast: ${c.name}`, () => {
    const r = raycast(c.origin, c.dir, c.max, classify, { minY: FIXTURE.world.min_y })
    assert.equal(r.exit, c.expect.exit)
    if (c.expect.hit === null) assert.equal(r.hit, null)
    else {
      assert.deepEqual([r.hit.x, r.hit.y, r.hit.z], c.expect.hit)
      assert.equal(r.hit.name, c.expect.name)
      assert.equal(r.hit.face, c.expect.face)
      assert.ok(close(r.hit.dist, c.expect.dist), `dist ${r.hit.dist}`)
    }
    assert.deepEqual(r.marks.map((m) => [m.x, m.y, m.z]), c.expect.marks)
    if (c.expect.exit === 'below') assert.ok(close(r.dist, c.expect.dist))
  })
}

for (const c of FIXTURE.frustum) {
  test(`frustum: ${c.name}`, () => {
    assert.equal(pointInFrustum(c.eye, cameraBasis(c.yaw, c.pitch), c.point, tan), c.expect)
  })
}

for (const c of FIXTURE.entities) {
  test(`entity: ${c.name}`, () => {
    const render = c.render ?? FIXTURE.render
    const v = entityVisibility(c.eye, cameraBasis(c.yaw, c.pitch), tan, c.entity, render, classify)
    assert.equal(v.inFrustum, c.expect.in_frustum)
    assert.equal(v.inRange, c.expect.in_range)
    if (c.expect.fraction_between) {
      assert.ok(v.visibleFraction > c.expect.fraction_between[0] && v.visibleFraction < c.expect.fraction_between[1], `fraction ${v.visibleFraction}`)
    } else {
      assert.equal(v.visibleFraction, c.expect.fraction)
    }
  })
}

test('view direction matches the Mineflayer convention', () => {
  const north = viewDirection(0, 0)
  assert.ok(close(north[2], -1) && close(north[0], 0))
  const west = viewDirection(Math.PI / 2, 0)
  assert.ok(close(west[0], -1))
  const up = viewDirection(0, Math.PI / 2)
  assert.ok(close(up[1], 1))
})

test('camera basis is orthonormal and right-handed for any pitch', () => {
  for (const [yaw, pitch] of [[0, 0], [1, 0.5], [-2, -1.5], [3, Math.PI / 2]]) {
    const { f, r, u } = cameraBasis(yaw, pitch)
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    assert.ok(close(dot(f, r), 0, 1e-12) && close(dot(f, u), 0, 1e-12) && close(dot(r, u), 0, 1e-12))
    assert.ok(close(dot(r, r), 1, 1e-12))
  }
})

test('box frustum test keeps boxes straddling the edge and drops boxes fully outside', () => {
  const basis = cameraBasis(0, 0)
  assert.ok(boxInFrustum([0, 0, 0], basis, [-0.5, -0.5, -10.5, 0.5, 0.5, -9.5], tan))
  assert.ok(!boxInFrustum([0, 0, 0], basis, [-0.5, -0.5, 9.5, 0.5, 0.5, 10.5], tan))
  assert.ok(boxInFrustum([0, 0, 0], basis, [-1, -1, -1, 1, 1, 1], tan), 'camera inside the box')
  // straddling the right plane: corner inside, centre outside
  assert.ok(boxInFrustum([0, 0, 0], basis, [12, -0.5, -10.5, 20, 0.5, -9.5], tan))
})

test('segment clearance stops at opaque blocks and fails closed on unloaded voxels', () => {
  assert.ok(segmentClear([0.5, 65.62, 0.5], [0.5, 65.62, -4.0], classify))
  assert.ok(!segmentClear([0.5, 65.62, 0.5], [0.5, 65.62, -9.0], classify))
  assert.ok(!segmentClear([0.5, 70.5, 0.5], [20.5, 70.5, 0.5], classify))
})

test('entity render distance follows avg side * base * scaling', () => {
  assert.ok(withinEntityRenderDistance([0, 0, 0], [0, 0, 79], 0.25, 0.25, 64, 5))
  assert.ok(!withinEntityRenderDistance([0, 0, 0], [0, 0, 81], 0.25, 0.25, 64, 5))
})

test('visible surface is deduplicated, sorted, budgeted and inside the FOV', () => {
  const s = FIXTURE.surface
  const basis = cameraBasis(s.yaw, s.pitch)
  const res = visibleSurface(s.eye, basis, tan, classify, { gridW: s.grid_w, gridH: s.grid_h, maxDist: s.max_dist, budget: s.budget, minY: 0 })
  assert.ok(res.blocks.length > 0 && res.blocks.length <= s.budget)
  const keys = res.blocks.map((b) => b.pos.join(','))
  assert.equal(new Set(keys).size, keys.length)
  for (let i = 1; i < res.blocks.length; i++) assert.ok(res.blocks[i - 1].distance <= res.blocks[i].distance)
  assert.ok(res.blocks.some((b) => b.pos.join(',') === '0,65,-6' || b.pos[2] === -6), 'the wall is seen')
  assert.ok(!res.blocks.some((b) => b.pos[2] > 1), 'nothing behind the camera')
  const tiny = visibleSurface(s.eye, basis, tan, classify, { gridW: s.grid_w, gridH: s.grid_h, maxDist: s.max_dist, budget: 3, minY: 0 })
  assert.equal(tiny.blocks.length, 3)
  assert.ok(tiny.truncated)
})

test('visible surface keeps the nearest hit of every block (regression)', () => {
  const s = FIXTURE.surface
  const basis = cameraBasis(s.yaw, s.pitch)
  const res = visibleSurface(s.eye, basis, tan, classify, { gridW: s.grid_w, gridH: s.grid_h, maxDist: s.max_dist, budget: 10000, minY: 0 })
  const best = new Map()
  for (let j = 0; j < s.grid_h; j++) {
    for (let i = 0; i < s.grid_w; i++) {
      const r = raycast(s.eye, gridRay(basis, tan, i, j, s.grid_w, s.grid_h), s.max_dist, classify, { minY: 0 })
      for (const h of r.hit ? [...r.marks, r.hit] : r.marks) {
        const k = `${h.x},${h.y},${h.z}`
        if (!best.has(k) || h.dist < best.get(k)) best.set(k, h.dist)
      }
    }
  }
  assert.equal(res.blocks.length, best.size)
  for (const b of res.blocks) assert.equal(b.distance, best.get(b.pos.join(',')))
})
