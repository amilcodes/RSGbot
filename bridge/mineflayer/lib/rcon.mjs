// Minimal Source-RCON client (the protocol a vanilla or Carpet server speaks with enable-rcon=true).
//
// PRIVILEGED INFRASTRUCTURE. The bridge issues server commands (Carpet tick freeze, mob-cap
// queries, the mirror client's spectate) over RCON, never through the agent bot's chat: the bot
// stays a plain non-op player and the commands need no op on its account. The password is read
// from the bridge's environment (RSG_RCON_PASSWORD by default), never from argv.
//
// Wire format (little endian): int32 length (of the rest), int32 request id, int32 type, ASCII body,
// two NUL bytes. Types: 3 = login, 2 = command (and the login reply), 0 = command response. A login
// reply with id -1 means a wrong password. Responses longer than one packet are not reassembled:
// every command the bridge sends has a short reply.

import net from 'node:net'

export const RCON_LOGIN = 3
export const RCON_COMMAND = 2
export const RCON_LOGIN_REPLY = 2
export const RCON_RESPONSE = 0

/** One RCON packet as a Buffer. */
export function encodePacket (id, type, body) {
  const payload = Buffer.from(String(body), 'utf8')
  const buf = Buffer.alloc(14 + payload.length)
  buf.writeInt32LE(10 + payload.length, 0)
  buf.writeInt32LE(id, 4)
  buf.writeInt32LE(type, 8)
  payload.copy(buf, 12)
  return buf // the two trailing NULs are the zero fill
}

/** Split complete packets off the front of ``buf``; returns {packets, rest}. */
export function decodePackets (buf) {
  const packets = []
  let off = 0
  while (buf.length - off >= 4) {
    const len = buf.readInt32LE(off)
    if (len < 10 || len > 1 << 20) throw new Error(`malformed RCON packet length ${len}`)
    if (buf.length - off - 4 < len) break
    const id = buf.readInt32LE(off + 4)
    const type = buf.readInt32LE(off + 8)
    const body = buf.subarray(off + 12, off + 4 + len - 2).toString('utf8')
    packets.push({ id, type, body })
    off += 4 + len
  }
  return { packets, rest: buf.subarray(off) }
}

/** Strip legacy formatting codes (section sign + one character) from server feedback. */
export function stripFormatting (text) {
  return String(text).replace(/§./g, '')
}

export class RconError extends Error {}

/** Serialised RCON session: one command in flight at a time. */
export class RconClient {
  /**
   * @param {{host: string, port: number, password: string, timeoutMs?: number}} opts
   */
  constructor (opts) {
    this.host = opts.host
    this.port = opts.port
    this.password = opts.password
    this.timeoutMs = opts.timeoutMs ?? 5000
    this.socket = null
    this.nextId = 1
    this.pending = new Map()
    this.buf = Buffer.alloc(0)
    this.queue = Promise.resolve()
  }

  get connected () {
    return this.socket !== null && !this.socket.destroyed
  }

  async connect () {
    if (this.connected) return
    await new Promise((resolve, reject) => {
      const sock = net.createConnection({ host: this.host, port: this.port })
      const fail = (err) => { sock.destroy(); reject(new RconError(`RCON connect to ${this.host}:${this.port} failed: ${err.message}`)) }
      sock.setTimeout(this.timeoutMs, () => fail(new Error('timeout')))
      sock.once('error', fail)
      sock.once('connect', () => {
        sock.removeListener('error', fail)
        sock.setTimeout(0)
        this.socket = sock
        sock.on('data', (d) => this._onData(d))
        sock.on('error', (err) => this._failAll(new RconError(`RCON socket error: ${err.message}`)))
        sock.on('close', () => { this.socket = null; this._failAll(new RconError('RCON connection closed')) })
        resolve()
      })
    })
    const reply = await this._send(RCON_LOGIN, this.password)
    if (reply.id === -1) {
      this.close()
      throw new RconError('RCON login refused (wrong rcon.password?)')
    }
  }

  _onData (data) {
    this.buf = Buffer.concat([this.buf, data])
    let parsed
    try {
      parsed = decodePackets(this.buf)
    } catch (err) {
      this._failAll(new RconError(err.message))
      this.close()
      return
    }
    this.buf = parsed.rest
    for (const p of parsed.packets) {
      // A refused login answers with id -1: route it to the (single) pending login.
      const key = p.id === -1 ? [...this.pending.keys()][0] : p.id
      const waiter = this.pending.get(key)
      if (!waiter) continue
      this.pending.delete(key)
      clearTimeout(waiter.timer)
      waiter.resolve(p)
    }
  }

  _failAll (err) {
    for (const w of this.pending.values()) { clearTimeout(w.timer); w.reject(err) }
    this.pending.clear()
  }

  _send (type, body) {
    if (!this.connected) return Promise.reject(new RconError('RCON is not connected'))
    const id = this.nextId++
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(new RconError(`RCON request timed out: ${type === RCON_LOGIN ? 'login' : body}`))
      }, this.timeoutMs)
      this.pending.set(id, { resolve, reject, timer })
      this.socket.write(encodePacket(id, type, body))
    })
  }

  /** Run one server command (no leading slash needed); resolves with its feedback text. */
  command (cmd) {
    const run = async () => {
      if (!this.connected) await this.connect()
      const p = await this._send(RCON_COMMAND, cmd.startsWith('/') ? cmd.slice(1) : cmd)
      return stripFormatting(p.body)
    }
    const next = this.queue.then(run, run)
    this.queue = next.catch(() => {})
    return next
  }

  close () {
    if (this.socket) this.socket.destroy()
    this.socket = null
  }
}
