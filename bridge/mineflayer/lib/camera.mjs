// Smoothed, movement-coupled camera for the teacher body (pure).
//
// The teacher's frames must correspond to its actions, so the camera never snaps: each physics
// tick the yaw and pitch rates move toward the target under a per-axis velocity cap and an
// acceleration cap (harness parameters chosen by the Python side; the 8:43 mirror used 240 deg/s
// and 960 deg/s^2). Movement keys always act along the current, interpolated yaw (Mineflayer's
// control states are relative to the body yaw), which is what "camera coupled to movement" means.
//
// Angles here are Mineflayer radians (yaw 0 = north, CCW; pitch up-positive).
//
// Quantised cameras: mineflayer's bot.look (like the vanilla mouse at 100% sensitivity) moves the
// camera only in whole 0.15 degree steps and ignores a change that rounds to zero. A slew that
// demanded a tighter tolerance than half a step would never settle, so ``quantumDeg`` (sent by the
// Python side) makes any error within half a step count as settled.

const TWO_PI = Math.PI * 2
const HALF_PI = Math.PI / 2

export function wrapPi (a) {
  let r = (a + Math.PI) % TWO_PI
  if (r < 0) r += TWO_PI
  return r - Math.PI
}

export function clampPitch (p) {
  return Math.max(-HALF_PI, Math.min(HALF_PI, p))
}

/** Per-axis slew toward a target; one ``step()`` per physics tick. */
export class CameraSlew {
  /**
   * @param {{maxDegPerTick:number, maxAccelDegPerTick2:number, toleranceDeg:number, quantumDeg?:number}} limits
   */
  constructor (limits) {
    this.maxVel = (limits.maxDegPerTick * Math.PI) / 180
    this.maxAcc = (limits.maxAccelDegPerTick2 * Math.PI) / 180
    const quantum = ((limits.quantumDeg ?? 0) * Math.PI) / 180
    // Half a step (plus float slack) is the closest a quantised camera can get to any target.
    this.tol = Math.max((limits.toleranceDeg * Math.PI) / 180, quantum / 2 + 1e-12)
    this.vel = [0, 0]
    this.target = null
  }

  setTarget (yaw, pitch) {
    this.target = [yaw, clampPitch(pitch)]
  }

  get active () {
    return this.target !== null
  }

  cancel () {
    this.target = null
    this.vel = [0, 0]
  }

  /** Advance one tick from the current angles; returns {yaw, pitch, done}. */
  step (yaw, pitch) {
    if (this.target === null) return { yaw, pitch, done: true }
    const errs = [wrapPi(this.target[0] - yaw), this.target[1] - pitch]
    const out = [yaw, pitch]
    let settled = true
    for (let i = 0; i < 2; i++) {
      const err = errs[i]
      if (Math.abs(err) <= this.tol && Math.abs(this.vel[i]) <= this.maxAcc) {
        out[i] = i === 0 ? this.target[0] : this.target[1]
        this.vel[i] = 0
        continue
      }
      settled = false
      // Fastest velocity from which we can still brake to zero within the remaining error.
      const brake = Math.sqrt(2 * this.maxAcc * Math.abs(err))
      const desired = Math.sign(err) * Math.min(this.maxVel, brake)
      const dv = Math.max(-this.maxAcc, Math.min(this.maxAcc, desired - this.vel[i]))
      this.vel[i] += dv
      let move = this.vel[i]
      if (Math.abs(move) > Math.abs(err) && Math.sign(move) === Math.sign(err)) {
        move = err
        this.vel[i] = err
      }
      out[i] += move
    }
    out[0] = wrapPi(out[0])
    out[1] = clampPitch(out[1])
    const done = settled
    if (done) this.cancel()
    return { yaw: out[0], pitch: out[1], done }
  }
}
