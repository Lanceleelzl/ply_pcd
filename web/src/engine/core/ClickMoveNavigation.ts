import * as pc from 'playcanvas';

export interface ClickMoveGoal {
  target: pc.Vec3;
  distance: number;
  duration: number;
}

export interface ClickMoveStep {
  target: pc.Vec3;
  distance: number;
  done: boolean;
}

export interface ClickFlowArrowSnapshot {
  angleDeg: number;
  distance: number;
  scale: number;
  opacity: number;
}

export interface ClickMoveEffectSnapshot {
  center: pc.Vec3;
  lift: number;
  convergeRing: { radius: number; opacity: number };
  echoRing: { radius: number; opacity: number };
  flowArrows: ClickFlowArrowSnapshot[];
}

const EFFECT_DURATION = 0.72;
const MAX_ACTIVE_EFFECTS = 3;
const COMFORT_MIN_DISTANCE = 14;
const COMFORT_MIN_HEIGHT = 6;
const FLOW_ARROW_ANGLES = [30, 150, 270];
const FLOW_ARROW_WAVE_DELAYS = [0, 0.14];

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

function easeOutCubic(t: number): number {
  const inv = 1 - clamp(t, 0, 1);
  return 1 - inv * inv * inv;
}

function easeOutQuart(t: number): number {
  const inv = 1 - clamp(t, 0, 1);
  return 1 - inv * inv * inv * inv;
}

/**
 * Computes a comfortable camera focus goal when right-clicking a 3D surface point.
 * - Keeps camera orientation unchanged.
 * - From far/high overview, gently approaches the clicked point down to a comfortable floor.
 * - Once already at or below the comfort distance/height floor, performs pure translation
 *   (keeps currentDistance unchanged) so repeated clicks never crash into the model.
 */
export function computeClickMoveGoal(
  eye: pc.Vec3,
  currentTarget: pc.Vec3,
  currentDistance: number,
  hit: pc.Vec3,
  nearClip: number,
  orthographic: boolean,
): ClickMoveGoal {
  const distToHit = eye.distance(hit);
  const travel = currentTarget.distance(hit);
  const duration = clamp(0.38 + Math.log10(Math.max(travel, 1)) * 0.14, 0.38, 0.65);

  if (orthographic) {
    return { target: hit.clone(), distance: currentDistance, duration };
  }

  const dirZ = currentDistance > 1e-4 ? (eye.z - currentTarget.z) / currentDistance : 0;
  const currentHeightAboveTarget = Math.max(0, eye.z - currentTarget.z);
  const minSafe = Math.max(nearClip * 4, 1.0);

  if (currentDistance <= COMFORT_MIN_DISTANCE || (dirZ > 0.08 && currentHeightAboveTarget <= COMFORT_MIN_HEIGHT)) {
    return { target: hit.clone(), distance: Math.max(minSafe, currentDistance), duration };
  }

  const heightFloorDist = dirZ > 0.08 ? COMFORT_MIN_HEIGHT / dirZ : 0;
  const floorDistance = Math.max(minSafe, COMFORT_MIN_DISTANCE, heightFloorDist);
  if (currentDistance <= floorDistance) {
    return { target: hit.clone(), distance: currentDistance, duration };
  }

  const desired = Math.max(floorDistance, distToHit * 0.55);
  const distance = Math.max(floorDistance, Math.min(currentDistance, desired));

  return { target: hit.clone(), distance, duration };
}

/**
 * Computes a world-space visual radius for the click-to-move marker
 * so it remains crisp and legible at both close-up and overview distances.
 */
export function computeClickEffectRadius(eye: pc.Vec3, hit: pc.Vec3): number {
  return clamp(eye.distance(hit) * 0.032, 0.14, 6.0);
}

export class ClickMoveAnimation {
  private fromTarget = new pc.Vec3();
  private toTarget = new pc.Vec3();
  private fromDistance = 1;
  private toDistance = 1;
  private duration = 0.45;
  private elapsed = 0;
  private running = false;

  get active(): boolean {
    return this.running;
  }

  start(
    fromTarget: pc.Vec3,
    toTarget: pc.Vec3,
    fromDistance: number,
    toDistance: number,
    duration: number,
  ): void {
    this.fromTarget.copy(fromTarget);
    this.toTarget.copy(toTarget);
    this.fromDistance = fromDistance;
    this.toDistance = toDistance;
    this.duration = Math.max(duration, 0.05);
    this.elapsed = 0;
    this.running = true;
  }

  cancel(): void {
    this.running = false;
  }

  step(dt: number): ClickMoveStep | null {
    if (!this.running) return null;
    this.elapsed += Math.max(0, Math.min(dt, 0.1));
    const rawT = clamp(this.elapsed / this.duration, 0, 1);
    const eased = easeOutCubic(rawT);
    const target = new pc.Vec3().lerp(this.fromTarget, this.toTarget, eased);
    const distance = this.fromDistance + (this.toDistance - this.fromDistance) * eased;
    const done = rawT >= 1;
    if (done) this.running = false;
    return { target, distance, done };
  }
}

interface ActiveMarker {
  center: pc.Vec3;
  radius: number;
  elapsed: number;
  duration: number;
}

/**
 * Clean 3D game-style click-to-move marker:
 * - Three-way (120 deg) staggered flowing arrows streaming inward toward the clicked point
 * - Delicate feathered converging ring + subtle lock-on echo ring
 */
export class ClickMoveEffect {
  private markers: ActiveMarker[] = [];

  get active(): boolean {
    return this.markers.length > 0;
  }

  trigger(point: pc.Vec3, radius: number, duration = EFFECT_DURATION): void {
    this.markers.push({
      center: point.clone(),
      radius: Math.max(0.05, radius),
      elapsed: 0,
      duration: Math.max(0.2, duration),
    });
    if (this.markers.length > MAX_ACTIVE_EFFECTS) {
      this.markers.splice(0, this.markers.length - MAX_ACTIVE_EFFECTS);
    }
  }

  clear(): void {
    this.markers = [];
  }

  update(dt: number): void {
    if (!this.markers.length) return;
    const safeDt = Math.max(0, Math.min(dt, 0.1));
    for (const marker of this.markers) marker.elapsed += safeDt;
    this.markers = this.markers.filter(marker => marker.elapsed < marker.duration);
  }

  getSnapshots(): ClickMoveEffectSnapshot[] {
    if (!this.markers.length) return [];
    return this.markers.map(marker => {
      const t = clamp(marker.elapsed / marker.duration, 0, 1);
      const r = marker.radius;
      const lift = r * 0.03;

      // 1. Delicate feathered converging ring (1.22R -> 0.18R)
      const ringT = clamp(t / 0.7, 0, 1);
      const ringRadius = r * (1.22 - 1.04 * easeOutQuart(ringT));
      const ringIn = clamp(t / 0.14, 0, 1);
      const ringOut = 1 - clamp((t - 0.36) / 0.38, 0, 1);
      const ringOpacity = ringIn * Math.pow(ringOut, 1.45) * 0.52;

      // 2. Three-way (120 deg) flowing curved arrows: 2 staggered waves per direction streaming inward
      const flowArrows: ClickFlowArrowSnapshot[] = [];
      for (const baseAngle of FLOW_ARROW_ANGLES) {
        for (let w = 0; w < FLOW_ARROW_WAVE_DELAYS.length; w++) {
          const delay = FLOW_ARROW_WAVE_DELAYS[w];
          const at = clamp((t - delay) / 0.58, 0, 1);
          const flow = easeOutCubic(at);
          const distance = r * (1.12 - 0.88 * flow);
          const scale = r * (0.5 - 0.14 * flow) * (w === 0 ? 1 : 0.86);
          const fadeIn = clamp(at / 0.18, 0, 1);
          const fadeOut = 1 - clamp((at - 0.52) / 0.48, 0, 1);
          flowArrows.push({
            angleDeg: baseAngle,
            distance,
            scale,
            opacity: at <= 0 || at >= 1 ? 0 : fadeIn * Math.pow(fadeOut, 1.4) * (w === 0 ? 0.82 : 0.56),
          });
        }
      }

      // 3. Subtle outward echo ring after arrows converge (t in [0.28, 1.0])
      let echoRadius = 0;
      let echoOpacity = 0;
      if (t > 0.28) {
        const eT = clamp((t - 0.28) / 0.72, 0, 1);
        echoRadius = r * (0.2 + 0.72 * easeOutCubic(eT));
        echoOpacity = Math.pow(1 - eT, 1.75) * 0.36;
      }

      return {
        center: marker.center.clone(),
        lift,
        convergeRing: { radius: ringRadius, opacity: ringOpacity },
        echoRing: { radius: echoRadius, opacity: echoOpacity },
        flowArrows,
      };
    });
  }
}
