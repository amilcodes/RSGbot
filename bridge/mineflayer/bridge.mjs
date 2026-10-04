#!/usr/bin/env node
// rsg-agent Mineflayer bridge: WebSocket JSON-RPC 2.0 server around one bot.
//
// PRIVILEGED INFRASTRUCTURE (rehearsal / teacher / validation / training only). The Python side
// (rsg.bodies.state.StateBridgeClient) refuses to exist in a ruleset run; this process must never
// be started for one.
//
//   node bridge.mjs --host 127.0.0.1 --port 8765 --server-host 127.0.0.1 --server-port 25565 \
//        --username rsg_agent [--render-distance 12] [--registries reports/registries.json] \
//        [--allow-full] [--allow-freeze] [--allow-commands] \
//        [--rcon-host 127.0.0.1 --rcon-port 25575 --rcon-password-env RSG_RCON_PASSWORD] [--world fake]
//
// One controlling WebSocket session at a time. Snapshots stream as ``snapshot`` notifications after
// ``subscribe``; every other method is a request (see rsg/bodies/state/protocol.py for the schema).
// ``--world fake`` replaces the bot with the deterministic FakeWorld test double (no server needed).
//
// Server commands go over RCON (lib/rcon.mjs, lib/infra.mjs), never the bot's chat; the password is
// read from the environment variable named by --rcon-password-env. ``--allow-freeze`` enables only
// the Carpet tick freeze (pause-tier rehearsal); ``--allow-commands`` enables the mob-cap query for
// the F3 and the mirror client's spectate. The server needs Carpet (for /tick and /spawn mobcaps),
// enable-rcon=true and rcon.password; the bot account needs no op.
//
// stdout carries exactly one line, the readiness handshake; everything else goes to stderr.

import { readFileSync } from 'node:fs'
import { parseArgs } from 'node:util'
import { WebSocketServer } from 'ws'
import { BridgeCore } from './lib/core.mjs'
import { dispatch } from './lib/rpc.mjs'

const { values: args } = parseArgs({
  options: {
    host: { type: 'string', default: '127.0.0.1' },
    port: { type: 'string', default: '8765' },
    'server-host': { type: 'string', default: '127.0.0.1' },
    'server-port': { type: 'string', default: '25565' },
    username: { type: 'string', default: 'rsg_agent' },
    'render-distance': { type: 'string' },
    registries: { type: 'string' },
    'allow-full': { type: 'boolean', default: false },
    'allow-freeze': { type: 'boolean', default: false },
    'allow-commands': { type: 'boolean', default: false },
    'rcon-host': { type: 'string', default: '127.0.0.1' },
    'rcon-port': { type: 'string', default: '25575' },
    'rcon-password-env': { type: 'string', default: 'RSG_RCON_PASSWORD' },
    world: { type: 'string', default: 'mineflayer' }
  }
})

function log (...parts) {
  process.stderr.write(`[rsg-bridge] ${parts.join(' ')}\n`)
}

// Dependencies may print to stdout; only the handshake belongs there (the parent reads one line).
const handshake = process.stdout.write.bind(process.stdout)
console.log = (...a) => log(...a.map(String))
console.info = console.log

async function makeInfra () {
  if (!args['allow-freeze'] && !args['allow-commands']) return null
  const password = process.env[args['rcon-password-env']]
  if (!password) {
    log(`no RCON password in $${args['rcon-password-env']}: freeze, mob caps and mirror attach stay unavailable`)
    return null
  }
  const { RconClient } = await import('./lib/rcon.mjs')
  const { ServerInfra } = await import('./lib/infra.mjs')
  const rcon = new RconClient({ host: args['rcon-host'], port: Number(args['rcon-port']), password })
  return new ServerInfra(rcon, { log })
}

async function makeAdapter (getCfg) {
  if (args.world === 'fake') {
    const { FakeWorld } = await import('./lib/fakeworld.mjs')
    const world = new FakeWorld()
    world.start()
    return world
  }
  if (args.world !== 'mineflayer') throw new Error(`unknown --world ${args.world}`)
  const mineflayer = (await import('mineflayer')).default
  const { MineflayerAdapter } = await import('./lib/adapter.mjs')
  const infra = await makeInfra()
  const viewDistance = args['render-distance'] ? Number(args['render-distance']) : undefined
  const bot = mineflayer.createBot({
    host: args['server-host'],
    port: Number(args['server-port']),
    username: args.username,
    auth: 'offline',
    version: '1.16.1',
    viewDistance: viewDistance ?? 'far',
    physicsEnabled: true
  })
  bot.on('kicked', (reason) => log('kicked:', JSON.stringify(reason)))
  bot.on('error', (err) => log('bot error:', err && err.message ? err.message : String(err)))
  bot.on('end', () => { log('bot disconnected'); process.exitCode = 3 })
  const registries = args.registries ? JSON.parse(readFileSync(args.registries, 'utf8')) : null
  const adapter = new MineflayerAdapter(bot, {
    registries, cfgRef: getCfg, viewDistance: viewDistance ?? null,
    infra, allowFreeze: args['allow-freeze'], allowCommands: args['allow-commands']
  })
  if (args['allow-freeze']) {
    const ok = await adapter.probeFreeze().catch((err) => { log('freeze probe failed:', err.message); return false })
    log(ok ? `Carpet tick freeze available${adapter.isFrozen() ? ' (server found FROZEN)' : ''}` : 'Carpet tick freeze NOT available (RCON or /tick freeze status failed)')
  }
  return adapter
}

async function main () {
  let core = null
  const adapter = await makeAdapter(() => (core && core.session ? core.session.cfg : null))
  core = new BridgeCore(adapter, { allowFull: args['allow-full'], allowCommands: args['allow-commands'] })
  core.on('log', (m) => log(m))
  const handlers = core.handlers()
  const wss = new WebSocketServer({ host: args.host, port: Number(args.port) })
  let active = null
  wss.on('connection', (ws) => {
    if (active) {
      ws.close(1013, 'another session is active')
      return
    }
    active = ws
    const onNotify = (msg) => {
      if (ws.readyState === ws.OPEN) ws.send(JSON.stringify(msg))
    }
    core.on('notify', onNotify)
    ws.on('message', async (data) => {
      const response = await dispatch(String(data), handlers)
      if (response !== null && ws.readyState === ws.OPEN) ws.send(JSON.stringify(response))
    })
    ws.on('close', () => {
      core.removeListener('notify', onNotify)
      // Release inputs and lift a freeze this session left behind before the next session can start.
      core.endSession().finally(() => { active = null })
    })
  })
  wss.on('listening', () => {
    const addr = wss.address()
    // The first stdout line is the readiness handshake read by rsg.bodies.state.process.
    handshake(JSON.stringify({ event: 'listening', host: addr.address, port: addr.port, world: args.world }) + '\n')
  })
  const shutdown = () => {
    log('shutting down')
    core.close()
    wss.close()
    if (adapter.stop) adapter.stop()
    if (adapter.bot) adapter.bot.quit()
    setTimeout(() => process.exit(0), 50).unref()
  }
  process.on('SIGINT', shutdown)
  process.on('SIGTERM', shutdown)
}

main().catch((err) => {
  log('fatal:', err && err.stack ? err.stack : String(err))
  process.exit(1)
})
