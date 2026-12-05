import * as pc from 'playcanvas';
import type { ViewportCameraController } from './ViewportCameraController';
import {
  ClickMoveAnimation,
  ClickMoveEffect,
  computeClickEffectRadius,
  computeClickMoveGoal,
} from './ClickMoveNavigation.ts';
import { ClickMoveEffectRenderer } from './ClickMoveEffectRenderer.ts';

export interface AdaptiveNavigationOptions {
  app: pc.Application;
  canvas: HTMLCanvasElement;
  cameraEntity: pc.Entity;
  camera: ViewportCameraController;
  sceneSize: () => number;
  hasPickableContent?: () => boolean;
  pickPoint?: (clientX: number, clientY: number) => Promise<pc.Vec3 | null> | pc.Vec3 | null;
}

/**
 * Smoothly eases current distance toward target in log-space so speed transitions
 * feel gradual both when exiting tight spaces (forest -> valley) and turning toward walls.
 */
export function stepLogDistance(current: number, target: number, dt: number): number {
  const safeCur = Math.max(0.2, current);
  const safeTarget = Math.max(0.2, target);
  const logDiff = Math.log(safeTarget) - Math.log(safeCur);
  if (Math.abs(logDiff) <= 0.005) return safeTarget;
  // Gentler ramp when accelerating into open space; smooth braking when approaching walls
  const rate = logDiff > 0 ? 1.35 : 2.2;
  const alpha = 1 - Math.exp(-Math.min(Math.max(dt, 0.001), 0.1) * rate);
  return Math.exp(Math.log(safeCur) + logDiff * alpha);
}

/**
 * Samples the center pixel on a lightweight 64x64 Picker buffer (single GPU readback to avoid stalls).
 */
export async function pickCenterDistance(
  picker: pc.Picker,
  size: number,
  cx: number,
  cy: number,
  eye: pc.Vec3,
): Promise<number | undefined> {
  const clamp = (v: number) => Math.min(size - 1, Math.max(0, Math.floor(v)));
  const hit = await picker.getWorldPointAsync(clamp(cx), clamp(cy)).catch(() => null);
  if (!hit) return undefined;
  const d = hit.distance(eye);
  return Number.isFinite(d) && d > 0.1 ? d : undefined;
}

/**
 * Shared real-depth adaptive navigation helper used across 3D viewports:
 * - Smooth inertial wheel zoom (frame-rate independent exponential damping)
 * - Lightweight 64x64 throttled single-read depth probe with log-space speed easing
 * - Pauses GPU probing during active mouse look/orbit to prevent frame-skip stutters
 * - Never shrinks distance when zooming out or backing up (prevents snagging on nearby foliage/clutter)
 */
export class AdaptiveNavigation {
  private pendingWheelDelta = 0;
  private depthPicker?: pc.Picker;
  private clickPicker?: pc.Picker;
  private depthProbing = false;
  private lastDepthProbeAt = 0;
  private lastRotateAt = 0;
  private targetMeasuredDistance?: number;
  private smoothedDistance?: number;
  private closed = false;
  private readonly clickMoveAnim = new ClickMoveAnimation();
  private readonly clickMoveEffect = new ClickMoveEffect();
  private readonly clickMoveRenderer?: ClickMoveEffectRenderer;
  private clickMoveGeneration = 0;
  private readonly onUpdate: (dt: number) => void;

  constructor(private readonly options: AdaptiveNavigationOptions) {
    const camComp = this.options.cameraEntity.camera;
    if (camComp) {
      let overlay = this.options.app.scene.layers.getLayerByName('Click move overlay');
      if (!overlay) {
        overlay = new pc.Layer({ name: 'Click move overlay' });
        this.options.app.scene.layers.pushTransparent(overlay);
      }
      if (!camComp.layers.includes(overlay.id)) {
        camComp.layers = [...camComp.layers, overlay.id];
      }
      this.clickMoveRenderer = new ClickMoveEffectRenderer(this.options.app, overlay);
    }

    this.onUpdate = (dt: number) => {
      if (this.closed) return;
      this.clickMoveEffect.update(dt);
      this.clickMoveRenderer?.sync(this.clickMoveEffect.getSnapshots());
      const moveStep = this.clickMoveAnim.step(dt);
      if (moveStep) {
        this.options.camera.setFocus(moveStep.target, moveStep.distance);
        this.smoothedDistance = this.options.camera.navigationDistance;
        this.targetMeasuredDistance = undefined;
      }
      if (this.targetMeasuredDistance !== undefined) {
        const cur = this.smoothedDistance ?? this.options.camera.navigationDistance;
        const next = stepLogDistance(cur, this.targetMeasuredDistance, dt);
        this.smoothedDistance = next;
        this.options.camera.reanchorDistance(next);
        if (Math.abs(Math.log(next / Math.max(0.2, this.targetMeasuredDistance))) <= 0.006) {
          this.targetMeasuredDistance = undefined;
        }
      }
      if (Math.abs(this.pendingWheelDelta) <= 0.2) return;
      const factor = 1 - Math.exp(-Math.min(Math.max(dt, 0.001), 0.1) * 16);
      const step = Math.abs(this.pendingWheelDelta) < 1 ? this.pendingWheelDelta : this.pendingWheelDelta * factor;
      this.pendingWheelDelta -= step;
      const near = this.options.cameraEntity.camera?.nearClip ?? 0.1;
      this.options.camera.zoom(step, Infinity, near * 2);
      this.smoothedDistance = this.options.camera.navigationDistance;
    };
    this.options.app.on('update', this.onUpdate);
  }

  notifyRotate(): void {
    this.cancelClickMove();
    this.lastRotateAt = performance.now();
  }

  cancelClickMove(): void {
    this.clickMoveGeneration++;
    this.clickMoveAnim.cancel();
  }

  async moveToClickPoint(clientX: number, clientY: number): Promise<boolean> {
    if (this.closed) return false;
    const camComp = this.options.cameraEntity.camera;
    if (!camComp) return false;
    const generation = ++this.clickMoveGeneration;
    let hitPoint = await this.pickSurfaceWorldPoint(clientX, clientY);
    if (!hitPoint && this.options.pickPoint) {
      hitPoint = await this.options.pickPoint(clientX, clientY);
    }
    if (!hitPoint || this.closed || generation !== this.clickMoveGeneration) return false;

    const eye = this.options.cameraEntity.getPosition().clone();
    const radius = computeClickEffectRadius(eye, hitPoint);
    this.clickMoveEffect.trigger(hitPoint, radius);
    const goal = computeClickMoveGoal(
      eye,
      this.options.camera.observationCenter,
      this.options.camera.navigationDistance,
      hitPoint,
      camComp.nearClip,
      camComp.projection === pc.PROJECTION_ORTHOGRAPHIC,
    );
    this.pendingWheelDelta = 0;
    this.targetMeasuredDistance = undefined;
    this.clickMoveAnim.start(
      this.options.camera.observationCenter,
      goal.target,
      this.options.camera.navigationDistance,
      goal.distance,
      goal.duration,
    );
    this.options.canvas.focus();
    return true;
  }

  private async pickSurfaceWorldPoint(clientX: number, clientY: number): Promise<pc.Vec3 | null> {
    const camComp = this.options.cameraEntity.camera;
    const world = this.options.app.scene.layers.getLayerById(pc.LAYERID_WORLD);
    if (!camComp || !world) return null;
    if (this.options.hasPickableContent && !this.options.hasPickableContent()) return null;
    const rect = this.options.canvas.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return null;
    const w = Math.max(1, Math.round(rect.width));
    const h = Math.max(1, Math.round(rect.height));
    const px = Math.floor(((clientX - rect.left) * w) / rect.width);
    const py = Math.floor(((clientY - rect.top) * h) / rect.height);
    if (px < 0 || py < 0 || px >= w || py >= h) return null;

    try {
      const picker = (this.clickPicker ??= new pc.Picker(this.options.app, w, h, true));
      if (picker.width !== w || picker.height !== h) picker.resize(w, h);
      picker.prepare(camComp, this.options.app.scene, [world]);

      const readAt = async (x: number, y: number): Promise<pc.Vec3 | null> => {
        const hit = await picker.getWorldPointAsync(x, y).catch(() => null);
        if (!hit || ![hit.x, hit.y, hit.z].every(Number.isFinite)) return null;
        return hit;
      };
      const direct = await readAt(px, py);
      if (direct) return direct;
      for (let radius = 1; radius <= 3; radius++) {
        for (const [dx, dy] of [[radius, 0], [-radius, 0], [0, radius], [0, -radius], [radius, radius], [-radius, -radius], [radius, -radius], [-radius, radius]]) {
          const x = px + dx;
          const y = py + dy;
          if (x < 0 || y < 0 || x >= w || y >= h) continue;
          const nearby = await readAt(x, y);
          if (nearby) return nearby;
        }
      }
      return null;
    } catch {
      return null;
    }
  }

  probeSurfaceDistance(allowShrink = true, minIntervalMs = 350, ignoreRotateCooldown = false): void {
    if (this.closed || this.depthProbing) return;
    const camComp = this.options.cameraEntity.camera;
    if (!camComp || camComp.projection === pc.PROJECTION_ORTHOGRAPHIC) return;
    if (this.options.hasPickableContent && !this.options.hasPickableContent()) return;
    const now = performance.now();
    if (!ignoreRotateCooldown && now - this.lastRotateAt < 120) return;
    if (now - this.lastDepthProbeAt < minIntervalMs) return;
    this.lastDepthProbeAt = now;

    const world = this.options.app.scene.layers.getLayerById(pc.LAYERID_WORLD);
    if (!world) return;
    const eye = this.options.cameraEntity.getPosition().clone();
    this.depthProbing = true;
    const size = 64;
    try {
      const picker = (this.depthPicker ??= new pc.Picker(this.options.app, size, size, true));
      picker.prepare(camComp, this.options.app.scene, [world]);
      const mid = size >> 1;
      void pickCenterDistance(picker, size, mid, mid, eye).then((dist) => {
        if (dist === undefined || this.closed) return;
        const current = this.smoothedDistance ?? this.options.camera.navigationDistance;
        if (!allowShrink && dist < current) return;
        if (this.smoothedDistance === undefined) this.smoothedDistance = current;
        this.targetMeasuredDistance = dist;
      }).catch(() => {}).finally(() => {
        this.depthProbing = false;
      });
    } catch {
      this.depthProbing = false;
    }
  }

  dolly(delta: number): void {
    this.cancelClickMove();
    if (delta < 0) {
      this.probeSurfaceDistance(true, 250, true);
    } else {
      this.targetMeasuredDistance = undefined;
      this.smoothedDistance = undefined;
    }
    this.pendingWheelDelta = Math.max(-500, Math.min(500, this.pendingWheelDelta + delta));
  }

  flySpeed(): number {
    const size = Math.max(this.options.sceneSize(), 1);
    const navDist = this.smoothedDistance ?? this.options.camera.navigationDistance;
    return Math.max(Math.min(size, navDist) * 0.35, 1.0);
  }

  destroy(): void {
    this.closed = true;
    this.cancelClickMove();
    this.clickMoveEffect.clear();
    this.clickMoveRenderer?.destroy();
    this.options.app.off('update', this.onUpdate);
    this.depthPicker = undefined;
    this.clickPicker = undefined;
  }
}
