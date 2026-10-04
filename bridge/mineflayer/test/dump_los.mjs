// Prints LOS results for random cases over the shared fixture world (JSON on stdout), so the Python
// mirror (rsg/bodies/state/los.py) can be checked for exact agreement. Usage: node dump_los.mjs [seed] [n]
import { cameraBasis, entityVisibility, frustumTangents, raycast, visibleSurface } from '../lib/los.mjs'
import { FIXTURE, fixtureClassifier, rng } from './fixture_world.mjs'

const seed = Number(process.argv[2] ?? 7)
const n = Number(process.argv[3] ?? 200)
const rand = rng(seed)
const classify = fixtureClassifier()
const tan = frustumTangents(FIXTURE.camera.fov_deg, FIXTURE.camera.aspect)
const minY = FIXTURE.world.min_y
const out = { seed, rays: [], entities: [], surface: null }
for (let i = 0; i < n; i++) {
  const origin = [rand() * 20 - 10, 64 + rand() * 6, rand() * 20 - 10]
  const dir = [rand() * 2 - 1, rand() * 2 - 1.2, rand() * 2 - 1]
  const r = raycast(origin, dir, 30, classify, { minY })
  out.rays.push({ origin, dir, exit: r.exit, hit: r.hit ? [r.hit.x, r.hit.y, r.hit.z, r.hit.face, r.hit.dist] : null, marks: r.marks.map((m) => [m.x, m.y, m.z, m.face, m.dist]) })
}
for (let i = 0; i < n; i++) {
  const eye = [rand() * 16 - 8, 65 + rand() * 3, rand() * 16 - 8]
  const yaw = rand() * Math.PI * 2 - Math.PI
  const pitch = rand() * 1.2 - 0.6
  const ent = { pos: [rand() * 20 - 10, 64, rand() * 20 - 10], width: 0.6, height: 1.95 }
  const v = entityVisibility(eye, cameraBasis(yaw, pitch), tan, ent, { base: FIXTURE.render.base, scaling: FIXTURE.render.scaling }, classify)
  out.entities.push({ eye, yaw, pitch, entity: ent, in_frustum: v.inFrustum, in_range: v.inRange, fraction: v.visibleFraction })
}
const s = FIXTURE.surface
const surf = visibleSurface(s.eye, cameraBasis(s.yaw, s.pitch), tan, classify, { gridW: s.grid_w, gridH: s.grid_h, maxDist: s.max_dist, budget: s.budget, minY })
out.surface = { blocks: surf.blocks.map((b) => [...b.pos, b.name, b.face, b.distance]), truncated: surf.truncated, void_rays: surf.voidRays.length }
process.stdout.write(JSON.stringify(out))
