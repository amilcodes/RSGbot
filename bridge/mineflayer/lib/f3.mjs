// F3-equivalent values the bridge computes from client-side knowledge (pure functions).
//
// Exactly the information the vanilla 1.16.1 debug overlay shows a player connected to the same
// server; numbers that only an integrated (single-player) server knows stay null:
//   * E: a/b  -> a = entities passing the frustum and Entity.shouldRender (NOT line of sight: the
//                    counter famously "sees" through walls, which is what runners exploit),
//                b = every entity in the client world (including the player itself);
//   * the spawn-cap line (SC, M, C, ...) and local difficulty need server data -> null unless a
//     server-side provider supplies them (adapter.serverF3: Carpet mob caps over RCON); the day is
//     printed on the local-difficulty line, so it is reported only together with it;
//   * targeted block / fluid come from the crosshair ray (outline shapes for blocks, any fluid);
//   * client light = max(sky, block) (the overlay queries light with zero ambient darkness).
// Formatting (decimals) is applied on the Python side so the precision matches the overlay parser.

import { boxInFrustum, entityBox, raycast, withinEntityRenderDistance, PASS, STOP } from './los.mjs'

/** E: a/b of the debug overlay. ``entities`` excludes nothing; ``selfId`` is the player's entity id. */
export function entityCounts (eye, basis, tan, entities, selfId, render) {
  let rendered = 0
  for (const e of entities) {
    if (e.id === selfId) continue // first person: the player model is not rendered
    const box = entityBox(e.pos, e.width, e.height)
    if (!withinEntityRenderDistance(eye, e.pos, e.width, e.height, render.base, render.scaling)) continue
    if (!boxInFrustum(eye, basis, box, tan)) continue
    rendered++
  }
  return { rendered, loaded: entities.length }
}

/**
 * "Client Light: %d (%d sky, %d block)": the client queries its lighting provider with zero ambient
 * darkness, so the first number is max(sky, block) regardless of the time of day.
 */
export function clientLight (sky, block) {
  if (sky == null || block == null) return null
  return Math.max(sky, block)
}

/** "Day %d" on the Local Difficulty line: world time-of-day / day length (sent by the Python side). */
export function dayOf (timeOfDay, dayTicks) {
  if (timeOfDay == null || !dayTicks) return null
  return Math.floor(timeOfDay / dayTicks)
}

const NO_OUTLINE = new Set(['air', 'cave_air', 'void_air', 'water', 'lava', 'bubble_column'])
const FLUIDS = new Set(['water', 'lava'])

/**
 * Targeted block and fluid of the debug overlay: the crosshair ray up to ``range`` blocks.
 * ``nameAt(x,y,z)`` returns a block name or null when unloaded.
 */
export function targeted (eye, dir, range, nameAt) {
  const blockCls = (x, y, z) => {
    const n = nameAt(x, y, z)
    if (n == null) return null
    return NO_OUTLINE.has(n) ? { kind: PASS, name: n } : { kind: STOP, name: n }
  }
  const fluidCls = (x, y, z) => {
    const n = nameAt(x, y, z)
    if (n == null) return null
    if (FLUIDS.has(n)) return { kind: STOP, name: n }
    return NO_OUTLINE.has(n) ? { kind: PASS, name: n } : { kind: STOP, name: '__solid__' }
  }
  const b = raycast(eye, dir, range, blockCls)
  const f = raycast(eye, dir, range, fluidCls)
  return {
    block: b.hit ? { pos: [b.hit.x, b.hit.y, b.hit.z], name: `minecraft:${b.hit.name}` } : null,
    fluid: f.hit && f.hit.name !== '__solid__' ? { pos: [f.hit.x, f.hit.y, f.hit.z], name: `minecraft:${f.hit.name}` } : null
  }
}
