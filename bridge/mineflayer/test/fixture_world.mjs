// Helpers shared by the LOS tests and the cross-language dump (not a test file itself).
import { readFileSync } from 'node:fs'
import { MARK, PASS, STOP } from '../lib/los.mjs'

export const FIXTURE = JSON.parse(readFileSync(new URL('./fixtures/los_cases.json', import.meta.url), 'utf8'))

/** Classifier over the fixture world: later boxes override earlier ones. */
export function fixtureClassifier (fixture = FIXTURE) {
  const w = fixture.world
  const cells = new Map()
  for (const b of w.boxes) {
    for (let x = b.from[0]; x <= b.to[0]; x++) {
      for (let y = b.from[1]; y <= b.to[1]; y++) {
        for (let z = b.from[2]; z <= b.to[2]; z++) cells.set(`${x},${y},${z}`, b.name)
      }
    }
  }
  const pass = new Set(w.pass)
  const mark = new Set(w.mark)
  return (x, y, z) => {
    if (Math.abs(x) > w.loaded_half_extent || Math.abs(z) > w.loaded_half_extent) return null
    const name = cells.get(`${x},${y},${z}`) ?? 'air'
    if (pass.has(name)) return { kind: PASS, name }
    if (mark.has(name)) return { kind: MARK, name }
    return { kind: STOP, name }
  }
}

/** Deterministic pseudo-random generator (mulberry32) for the cross-language random cases. */
export function rng (seed) {
  let a = seed >>> 0
  return () => {
    a = (a + 0x6D2B79F5) >>> 0
    let t = a
    t = Math.imul(t ^ (t >>> 15), t | 1)
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61)
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}
