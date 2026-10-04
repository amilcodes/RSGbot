// Server-side infrastructure commands of the bridge, over RCON (pure parsers + a thin wrapper).
//
// PRIVILEGED INFRASTRUCTURE, UNTESTED against a live server. Three uses:
//
// * Carpet tick freeze, the pause actuator of pause-tier rehearsal (bridge flag --allow-freeze).
//   The explicit, idempotent forms ``tick freeze on`` / ``tick freeze off`` are used and every
//   change is verified with ``tick freeze status`` before the bridge reports it. The feedback
//   wording of Carpet 1.16 is not pinned here: parseFreezeStatus() recognises frozen / running
//   wording and returns null (unknown) for anything else, which the bridge treats as failure.
//   Carpet's freeze stops world and entity ticking but NOT the player's own tick (fire, drowning,
//   effects, starvation keep running server-side), so it is weaker than the single-player Esc
//   pause; BridgeCore refuses to report a pause in those states (see playerTickHazard in core.mjs).
// * Carpet ``spawn mobcaps <dim>``: the per-group mob counts the single-player F3 "SC:" line shows
//   (bridge flag --allow-commands). parseMobcaps() is tolerant of the line format and returns null
//   when the monster or creature count is missing.
// * ``gamemode spectator <mirror>`` + ``spectate <bot> <mirror>`` for the hybrid mirror client
//   (bridge flag --allow-commands).

/**
 * Frozen state from ``tick freeze status`` / ``tick freeze on|off`` feedback: true (frozen),
 * false (running) or null (not recognised: unknown command, no permission, other wording).
 */
export function parseFreezeStatus (text) {
  const t = String(text ?? '').toLowerCase()
  if (!t.trim()) return null
  if (/unknown|incorrect|incomplete|error|permission|expected/.test(t)) return null
  if (/un-?frozen|not frozen|runs normally|running normally|normal(ly)? speed|resumed/.test(t)) return false
  if (/frozen|freez/.test(t)) return true
  return null
}

const GROUP_ALIASES = [
  [/^(water[_ ]?amb|wam)/, 'water_ambient'],
  [/^(water[_ ]?cre|wcr)/, 'water_creature'],
  [/^(mon|hostile)/, 'monster'],
  [/^(cre|passive|animal)/, 'creature'],
  [/^amb/, 'ambient'],
  [/^misc/, 'misc'],
  [/^wat/, 'water*']
]

/**
 * Mob counts from Carpet ``spawn mobcaps`` feedback, keyed like the F3 parser (monster, creature,
 * ambient, water_creature, water_ambient, misc, water = both water groups). Returns
 * {mob_counts, spawn_chunks} or null. ``spawn_chunks`` is read only when the feedback states a
 * chunk count; it is never derived from a cap.
 */
export function parseMobcaps (text) {
  const counts = {}
  for (const raw of String(text ?? '').split(/\r?\n/)) {
    for (const m of raw.matchAll(/([A-Za-z_]+)\s*:\s*(-|\d+)\s*\/\s*(\d+)/g)) {
      const name = m[1].toLowerCase()
      if (m[2] === '-') continue
      const alias = GROUP_ALIASES.find(([re]) => re.test(name))
      if (!alias) continue
      let key = alias[1]
      if (key === 'water*') key = counts.water_creature === undefined ? 'water_creature' : 'water_ambient'
      counts[key] = Number(m[2])
    }
  }
  if (counts.monster === undefined || counts.creature === undefined) return null
  if (counts.water_creature !== undefined || counts.water_ambient !== undefined) {
    counts.water = (counts.water_creature ?? 0) + (counts.water_ambient ?? 0)
  }
  const sc = /(\d+)\s+(?:spawning\s+|eligible\s+)?chunks?\b/i.exec(String(text)) || /chunks?\s*[:=]\s*(\d+)/i.exec(String(text))
  return { mob_counts: counts, spawn_chunks: sc ? Number(sc[1]) : null }
}

/** Dimension id as Carpet's ``spawn mobcaps`` argument ("minecraft:the_nether" -> "the_nether"). */
export function mobcapDimension (dimension) {
  if (!dimension) return null
  return dimension.startsWith('minecraft:') ? dimension.slice(10) : dimension
}

/** RCON-backed server commands. ``rcon`` is an RconClient (or any {command(cmd) -> Promise<string>}). */
export class ServerInfra {
  constructor (rcon, { log = () => {} } = {}) {
    this.rcon = rcon
    this.log = log
  }

  /** Current freeze state: true / false, or null when the command is unavailable. */
  async freezeStatus () {
    try {
      return parseFreezeStatus(await this.rcon.command('tick freeze status'))
    } catch (err) {
      this.log(`tick freeze status failed: ${err.message}`)
      return null
    }
  }

  /** Set the freeze with the explicit form, then read it back. Resolves with the verified state (or null). */
  async setFreeze (on) {
    const feedback = await this.rcon.command(`tick freeze ${on ? 'on' : 'off'}`)
    if (parseFreezeStatus(feedback) === null && /unknown|incorrect|permission/i.test(feedback)) {
      this.log(`tick freeze ${on ? 'on' : 'off'} refused: ${feedback}`)
      return null
    }
    return this.freezeStatus()
  }

  async mobcaps (dimension) {
    const dim = mobcapDimension(dimension)
    return parseMobcaps(await this.rcon.command(dim ? `spawn mobcaps ${dim}` : 'spawn mobcaps'))
  }

  async spectate (bot, mirror) {
    await this.rcon.command(`gamemode spectator ${mirror}`)
    const out = await this.rcon.command(`spectate ${bot} ${mirror}`)
    if (/unknown|incorrect|no player|not found|permission/i.test(out)) throw new Error(`spectate failed: ${out}`)
    return out
  }
}
