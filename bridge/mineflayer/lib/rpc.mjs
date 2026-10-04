// Transport-independent JSON-RPC 2.0 dispatcher for the bridge (pure; tested without a socket).
//
// Error codes are part of the protocol (mirrored in rsg/bodies/state/protocol.py):
//   -32700 parse error, -32600 invalid request, -32601 method not found, -32602 invalid params,
//   -32603 internal error, -32000 not ready (bot not spawned), -32001 not configured,
//   -32002 forbidden (privileged request on a line-of-sight session), -32003 action failed,
//   -32004 busy (a conflicting action is still running).

export const ErrorCode = Object.freeze({
  PARSE: -32700,
  INVALID_REQUEST: -32600,
  METHOD_NOT_FOUND: -32601,
  INVALID_PARAMS: -32602,
  INTERNAL: -32603,
  NOT_READY: -32000,
  NOT_CONFIGURED: -32001,
  FORBIDDEN: -32002,
  ACTION_FAILED: -32003,
  BUSY: -32004
})

export class RpcError extends Error {
  constructor (code, message, data = undefined) {
    super(message)
    this.code = code
    this.data = data
  }
}

/** Throw INVALID_PARAMS unless ``cond``. */
export function check (cond, message) {
  if (!cond) throw new RpcError(ErrorCode.INVALID_PARAMS, message)
}

export function isInt (v, min = -Infinity, max = Infinity) {
  return Number.isInteger(v) && v >= min && v <= max
}

export function isNum (v) {
  return typeof v === 'number' && Number.isFinite(v)
}

/**
 * Dispatch one incoming text message to ``handlers[method](params)``.
 * Returns the response object to send, or null for notifications.
 */
export async function dispatch (text, handlers) {
  let msg
  try {
    msg = JSON.parse(text)
  } catch (err) {
    return { jsonrpc: '2.0', id: null, error: { code: ErrorCode.PARSE, message: 'parse error' } }
  }
  if (msg === null || typeof msg !== 'object' || Array.isArray(msg) || msg.jsonrpc !== '2.0' || typeof msg.method !== 'string') {
    return { jsonrpc: '2.0', id: msg && msg.id !== undefined ? msg.id : null, error: { code: ErrorCode.INVALID_REQUEST, message: 'invalid request' } }
  }
  const isNotification = msg.id === undefined
  const params = msg.params === undefined ? {} : msg.params
  if (params === null || typeof params !== 'object' || Array.isArray(params)) {
    if (isNotification) return null
    return { jsonrpc: '2.0', id: msg.id, error: { code: ErrorCode.INVALID_PARAMS, message: 'params must be an object' } }
  }
  const handler = Object.prototype.hasOwnProperty.call(handlers, msg.method) ? handlers[msg.method] : undefined
  if (typeof handler !== 'function') {
    if (isNotification) return null
    return { jsonrpc: '2.0', id: msg.id, error: { code: ErrorCode.METHOD_NOT_FOUND, message: `method not found: ${msg.method}` } }
  }
  try {
    const result = await handler(params)
    if (isNotification) return null
    return { jsonrpc: '2.0', id: msg.id, result: result === undefined ? null : result }
  } catch (err) {
    if (isNotification) return null
    if (err instanceof RpcError) {
      const error = { code: err.code, message: err.message }
      if (err.data !== undefined) error.data = err.data
      return { jsonrpc: '2.0', id: msg.id, error }
    }
    return { jsonrpc: '2.0', id: msg.id, error: { code: ErrorCode.INTERNAL, message: String(err && err.message ? err.message : err) } }
  }
}

export function notification (method, params) {
  return { jsonrpc: '2.0', method, params }
}
