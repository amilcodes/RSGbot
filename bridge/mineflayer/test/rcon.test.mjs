// RCON client against an in-process fake RCON server, and the infra feedback parsers.
import test from 'node:test'
import assert from 'node:assert/strict'
import net from 'node:net'
import { RCON_COMMAND, RCON_LOGIN, RCON_LOGIN_REPLY, RCON_RESPONSE, RconClient, decodePackets, encodePacket, stripFormatting } from '../lib/rcon.mjs'
import { ServerInfra, mobcapDimension, parseFreezeStatus, parseMobcaps } from '../lib/infra.mjs'

/** A fake RCON server: password "pw", answers commands with ``reply(cmd)``. */
function fakeServer (reply) {
  const seen = []
  const server = net.createServer((sock) => {
    let buf = Buffer.alloc(0)
    let authed = false
    sock.on('data', (d) => {
      buf = Buffer.concat([buf, d])
      const { packets, rest } = decodePackets(buf)
      buf = rest
      for (const p of packets) {
        if (p.type === RCON_LOGIN) {
          authed = p.body === 'pw'
          sock.write(encodePacket(authed ? p.id : -1, RCON_LOGIN_REPLY, ''))
        } else if (p.type === RCON_COMMAND && authed) {
          seen.push(p.body)
          sock.write(encodePacket(p.id, RCON_RESPONSE, reply(p.body)))
        }
      }
    })
  })
  return new Promise((resolve) => server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port, seen })))
}

test('packets round-trip and split on boundaries', () => {
  const a = encodePacket(7, RCON_COMMAND, 'tick freeze status')
  const b = encodePacket(8, RCON_RESPONSE, 'Game is frozen')
  const both = Buffer.concat([a, b])
  const half = decodePackets(both.subarray(0, a.length + 5))
  assert.deepEqual(half.packets, [{ id: 7, type: RCON_COMMAND, body: 'tick freeze status' }])
  assert.equal(half.rest.length, 5)
  assert.deepEqual(decodePackets(both).packets.map((p) => p.body), ['tick freeze status', 'Game is frozen'])
  assert.equal(stripFormatting('§aGame §lis frozen'), 'Game is frozen')
})

test('login, serialised commands and a refused password', async () => {
  const { server, port, seen } = await fakeServer((cmd) => (cmd === 'tick freeze status' ? '§7Game runs normally' : `ok ${cmd}`))
  try {
    const c = new RconClient({ host: '127.0.0.1', port, password: 'pw', timeoutMs: 2000 })
    const [a, b] = await Promise.all([c.command('tick freeze status'), c.command('/spawn mobcaps overworld')])
    assert.equal(a, 'Game runs normally')
    assert.equal(b, 'ok spawn mobcaps overworld')
    assert.deepEqual(seen, ['tick freeze status', 'spawn mobcaps overworld'])
    c.close()
    const bad = new RconClient({ host: '127.0.0.1', port, password: 'nope', timeoutMs: 2000 })
    await assert.rejects(() => bad.command('list'), /login refused/)
    bad.close()
  } finally {
    server.close()
  }
})

test('connection failures reject instead of hanging', async () => {
  const probe = net.createServer()
  await new Promise((resolve) => probe.listen(0, '127.0.0.1', resolve))
  const port = probe.address().port
  await new Promise((resolve) => probe.close(resolve))
  const c = new RconClient({ host: '127.0.0.1', port, password: 'pw', timeoutMs: 500 })
  await assert.rejects(() => c.command('list'), /RCON connect/)
})

test('freeze feedback is recognised conservatively', () => {
  assert.equal(parseFreezeStatus('Game is frozen'), true)
  assert.equal(parseFreezeStatus('Game runs normally'), false)
  assert.equal(parseFreezeStatus('Game is not frozen'), false)
  assert.equal(parseFreezeStatus('Unknown or incomplete command, see below for error'), null)
  assert.equal(parseFreezeStatus('You do not have permission'), null)
  assert.equal(parseFreezeStatus(''), null)
  assert.equal(parseFreezeStatus('something else'), null)
})

test('mob caps parse into the F3 parser keys; incomplete feedback is refused', () => {
  const r = parseMobcaps('Mobcaps for overworld:\n  monster: 21/70\n  creature: 3/10\n  ambient: 1/15\n  water_creature: 2/5\n  water_ambient: 4/20\n  misc: 0/0')
  assert.deepEqual(r.mob_counts, { monster: 21, creature: 3, ambient: 1, water_creature: 2, water_ambient: 4, misc: 0, water: 6 })
  assert.equal(r.spawn_chunks, null)
  const short = parseMobcaps('mon: 5 / 70, cre: 1/10, amb: - / 15, wat: 1/5, wat: 2/20 (289 chunks)')
  assert.deepEqual(short.mob_counts, { monster: 5, creature: 1, water_creature: 1, water_ambient: 2, water: 3 })
  assert.equal(short.spawn_chunks, 289)
  assert.equal(parseMobcaps('Unknown command'), null)
  assert.equal(parseMobcaps('monster: 3/70'), null, 'creature count missing')
  assert.equal(mobcapDimension('minecraft:the_nether'), 'the_nether')
})

test('ServerInfra verifies the freeze with a status read-back', async () => {
  const cmds = []
  let frozen = false
  const infra = new ServerInfra({
    command: async (c) => {
      cmds.push(c)
      if (c === 'tick freeze on') { frozen = true; return 'Game is frozen' }
      if (c === 'tick freeze off') { frozen = false; return 'Game runs normally' }
      if (c === 'tick freeze status') return frozen ? 'Game is frozen' : 'Game runs normally'
      return ''
    }
  })
  assert.equal(await infra.setFreeze(true), true)
  assert.equal(await infra.setFreeze(false), false)
  assert.deepEqual(cmds, ['tick freeze on', 'tick freeze status', 'tick freeze off', 'tick freeze status'])
  const broken = new ServerInfra({ command: async () => { throw new Error('socket closed') } })
  assert.equal(await broken.freezeStatus(), null)
  await assert.rejects(() => broken.setFreeze(true), /socket closed/)
})
