// Line-of-sight geometry for the rsg-agent Mineflayer bridge (pure; no mineflayer imports).
//
// Conventions: positions are world block-space floats (feet position for entities), yaw/pitch
// are MINEFLAYER radians (0 = north (-Z), counter-clockwise, pitch positive = looking up).
// The Python side (rsg/bodies/state/los.py) mirrors these functions exactly; both are tested
// against the shared fixture test/fixtures/los_cases.json.
//
// A "classifier" maps an integer voxel to { kind, name } or null when the voxel is not loaded:
//   kind 'pass'  rays continue, nothing recorded (air, plants, torches, glass, leaves ...)
//   kind 'mark'  rays continue, the first crossing is recorded (water, fire: seen but see-through)
//   kind 'stop'  rays end here (full opaque blocks, lava)

export const PASS = 'pass'
export const MARK = 'mark'
export const STOP = 'stop'

const EPS = 1e-9

export function viewDirection (yaw, pitch) {
  const cp = Math.cos(pitch)
  return [-Math.sin(yaw) * cp, Math.sin(pitch), -Math.cos(yaw) * cp]
}

function dot (a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2] }
function sub (a, b) { return [a[0] - b[0], a[1] - b[1], a[2] - b[2]] }
function cross (a, b) { return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]] }
// sqrt(dot) rather than Math.hypot so results match the Python mirror bit for bit where libm allows.
function len (a) { return Math.sqrt(dot(a, a)) }
function norm (a) { const l = len(a); return l > 0 ? [a[0] / l, a[1] / l, a[2] / l] : [0, 0, 0] }

/** Camera basis (forward, right, up) for a Mineflayer yaw/pitch. Right is derived from yaw so it never degenerates. */
export function cameraBasis (yaw, pitch) {
  const f = viewDirection(yaw, pitch)
  const r = [Math.cos(yaw), 0, -Math.sin(yaw)]
  const u = cross(r, f)
  return { f, r, u }
}

/** Half-angle tangents of the view frustum: vertical FOV in degrees (the vanilla FOV option) and aspect = w / h. */
export function frustumTangents (vfovDeg, aspect) {
  const ty = Math.tan((vfovDeg * Math.PI / 180) / 2)
  return { tx: ty * aspect, ty }
}

/** Camera-space coordinates (x right, y up, z forward) of a world point. */
export function toCamera (eye, basis, p) {
  const d = sub(p, eye)
  return [dot(d, basis.r), dot(d, basis.u), dot(d, basis.f)]
}

export function pointInFrustum (eye, basis, p, tan, near = 0.05) {
  const [x, y, z] = toCamera(eye, basis, p)
  if (z <= near) return false
  return Math.abs(x) <= z * tan.tx + EPS && Math.abs(y) <= z * tan.ty + EPS
}

/** Box-vs-frustum test (true unless all 8 corners lie outside one plane), like the client's culling. */
export function boxInFrustum (eye, basis, box, tan, near = 0.05) {
  const [x0, y0, z0, x1, y1, z1] = box
  if (eye[0] >= x0 && eye[0] <= x1 && eye[1] >= y0 && eye[1] <= y1 && eye[2] >= z0 && eye[2] <= z1) return true
  const corners = []
  for (const x of [x0, x1]) for (const y of [y0, y1]) for (const z of [z0, z1]) corners.push(toCamera(eye, basis, [x, y, z]))
  const planes = [
    (c) => c[2] - near,
    (c) => c[2] * tan.tx - c[0],
    (c) => c[2] * tan.tx + c[0],
    (c) => c[2] * tan.ty - c[1],
    (c) => c[2] * tan.ty + c[1]
  ]
  for (const plane of planes) {
    if (corners.every((c) => plane(c) < 0)) return false
  }
  return true
}

const FACE_BY_AXIS = {
  x: { 1: 'west', '-1': 'east' },
  y: { 1: 'down', '-1': 'up' },
  z: { 1: 'north', '-1': 'south' }
}

/**
 * Voxel traversal (Amanatides & Woo). Returns
 *   { hit: {x,y,z,name,face,dist} | null, marks: [...], exit: 'hit'|'range'|'below'|'unloaded', dist }
 * ``face`` is the face of the hit voxel the ray entered through (null for the origin voxel).
 * Tie-breaking (x before y before z on equal tMax) is part of the contract (mirrored in Python).
 */
export function raycast (origin, dir, maxDist, classify, opts = {}) {
  const minY = opts.minY ?? -Infinity
  const d = norm(dir)
  let x = Math.floor(origin[0])
  let y = Math.floor(origin[1])
  let z = Math.floor(origin[2])
  const step = d.map((v) => (v > 0 ? 1 : v < 0 ? -1 : 0))
  const tDelta = d.map((v) => (v !== 0 ? Math.abs(1 / v) : Infinity))
  const tMax = [0, 1, 2].map((i) => {
    const o = origin[i]
    const v = d[i]
    const c = Math.floor(o)
    if (v > 0) return (c + 1 - o) / v
    if (v < 0) return (c - o) / v
    return Infinity
  })
  let t = 0
  let face = null
  const marks = []
  const seen = new Set()
  for (let guard = 0; guard < 100000; guard++) {
    if (t > maxDist) break
    if (y < minY) return { hit: null, marks, exit: 'below', dist: t }
    const cls = classify(x, y, z)
    if (cls === null || cls === undefined) return { hit: null, marks, exit: 'unloaded', dist: t }
    if (cls.kind === STOP) return { hit: { x, y, z, name: cls.name, face, dist: t }, marks, exit: 'hit', dist: t }
    if (cls.kind === MARK) {
      const key = `${x},${y},${z}`
      if (!seen.has(key)) {
        seen.add(key)
        marks.push({ x, y, z, name: cls.name, face, dist: t })
      }
    }
    if (tMax[0] <= tMax[1] && tMax[0] <= tMax[2]) {
      x += step[0]; t = tMax[0]; tMax[0] += tDelta[0]; face = FACE_BY_AXIS.x[step[0]]
    } else if (tMax[1] <= tMax[2]) {
      y += step[1]; t = tMax[1]; tMax[1] += tDelta[1]; face = FACE_BY_AXIS.y[step[1]]
    } else {
      z += step[2]; t = tMax[2]; tMax[2] += tDelta[2]; face = FACE_BY_AXIS.z[step[2]]
    }
  }
  return { hit: null, marks, exit: 'range', dist: maxDist }
}

/** True when nothing opaque lies strictly between ``from`` and ``to`` and every voxel on the way is loaded. */
export function segmentClear (from, to, classify) {
  const delta = sub(to, from)
  const dist = len(delta)
  if (dist < EPS) return true
  const r = raycast(from, delta, dist, classify)
  if (r.exit === 'unloaded') return false
  return !(r.hit && r.hit.dist < dist - EPS)
}

/** Axis-aligned box [x0,y0,z0,x1,y1,z1] of an entity standing at feet position ``pos``. */
export function entityBox (pos, width, height) {
  const w = width / 2
  return [pos[0] - w, pos[1], pos[2] - w, pos[0] + w, pos[1] + height, pos[2] + w]
}

/** Nine visibility sample points: the centre and the 8 corners pulled 10% toward it. */
export function samplePoints (box) {
  const c = [(box[0] + box[3]) / 2, (box[1] + box[4]) / 2, (box[2] + box[5]) / 2]
  const pts = [c]
  for (const x of [box[0], box[3]]) for (const y of [box[1], box[4]]) for (const z of [box[2], box[5]]) {
    pts.push([c[0] + (x - c[0]) * 0.9, c[1] + (y - c[1]) * 0.9, c[2] + (z - c[2]) * 0.9])
  }
  return pts
}

/**
 * Vanilla ``Entity.shouldRender``: an entity renders while its distance from the camera is below
 * (average box side) * base * entityDistanceScaling. ``base`` is the client's entity render base
 * distance (passed in by the Python side from its constants; never hard-coded here).
 */
export function withinEntityRenderDistance (eye, pos, width, height, base, scaling) {
  let avg = (width + height + width) / 3
  if (!Number.isFinite(avg)) avg = 1
  const limit = avg * base * scaling
  const d = sub(pos, eye)
  return dot(d, d) < limit * limit
}

/**
 * Visibility of one entity: { inFrustum, inRange, visibleFraction }. ``visibleFraction`` is the share
 * of sample points that are inside the frustum and have a clear segment from the eye.
 */
export function entityVisibility (eye, basis, tan, ent, render, classify) {
  const box = entityBox(ent.pos, ent.width, ent.height)
  const inFrustum = boxInFrustum(eye, basis, box, tan)
  const inRange = withinEntityRenderDistance(eye, ent.pos, ent.width, ent.height, render.base, render.scaling) &&
    (render.maxDistance == null || len(sub(ent.pos, eye)) <= render.maxDistance)
  if (!inFrustum || !inRange) return { inFrustum, inRange, visibleFraction: 0 }
  const pts = samplePoints(box)
  let clear = 0
  for (const p of pts) {
    if (pointInFrustum(eye, basis, p, tan) && segmentClear(eye, p, classify)) clear++
  }
  return { inFrustum, inRange, visibleFraction: clear / pts.length }
}

/** Unit direction of a grid ray (i, j) of a gridW x gridH screen grid. j = 0 is the TOP row. */
export function gridRay (basis, tan, i, j, gridW, gridH) {
  const sx = (((i + 0.5) / gridW) * 2 - 1) * tan.tx
  const sy = (1 - ((j + 0.5) / gridH) * 2) * tan.ty
  return norm([
    basis.f[0] + sx * basis.r[0] + sy * basis.u[0],
    basis.f[1] + sx * basis.r[1] + sy * basis.u[1],
    basis.f[2] + sx * basis.r[2] + sy * basis.u[2]
  ])
}

/**
 * Visible-surface sample: cast a gridW x gridH grid of rays inside the FOV and keep the first opaque
 * hit of each ray plus see-through marks (water, fire). Deduplicated by voxel, sorted by distance and
 * truncated to ``budget``. Rays that leave the world below ``minY`` without a hit are void rays.
 */
export function visibleSurface (eye, basis, tan, classify, opts) {
  const { gridW, gridH, maxDist, budget } = opts
  const minY = opts.minY ?? -Infinity
  const byKey = new Map()
  const voidRays = []
  for (let j = 0; j < gridH; j++) {
    for (let i = 0; i < gridW; i++) {
      const dir = gridRay(basis, tan, i, j, gridW, gridH)
      const r = raycast(eye, dir, maxDist, classify, { minY })
      const found = r.hit ? [...r.marks, r.hit] : r.marks
      for (const h of found) {
        const key = `${h.x},${h.y},${h.z}`
        const prev = byKey.get(key)
        if (!prev || h.dist < prev.distance) byKey.set(key, { pos: [h.x, h.y, h.z], name: h.name, face: h.face, distance: h.dist })
      }
      if (r.exit === 'below') voidRays.push({ dir, distance: r.dist })
    }
  }
  // Distances are quantised to 1e-9 for ordering so libm ulp differences (V8 vs C) cannot flip ties.
  const q = (d) => Math.floor(d * 1e9 + 0.5)
  const blocks = [...byKey.values()].sort((a, b) => q(a.distance) - q(b.distance) || a.pos[0] - b.pos[0] || a.pos[1] - b.pos[1] || a.pos[2] - b.pos[2])
  return { blocks: blocks.slice(0, budget), truncated: blocks.length > budget, voidRays }
}
