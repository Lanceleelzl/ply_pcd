import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as pc from 'playcanvas';
import {
  ClickMoveAnimation,
  ClickMoveEffect,
  computeClickEffectRadius,
  computeClickMoveGoal,
} from './ClickMoveNavigation.ts';
import { ClickMoveEffectRenderer } from './ClickMoveEffectRenderer.ts';

test('computeClickMoveGoal approaches from high overview then switches to pure translation at low altitude', () => {
  const eye = new pc.Vec3(0, -100, 60);
  const target = new pc.Vec3(0, 0, 0);
  const farHit = new pc.Vec3(30, 40, 5);
  const goal = computeClickMoveGoal(eye, target, 116, farHit, 0.2, false);
  assert.ok(goal.target.distance(farHit) < 1e-6);
  assert.ok(goal.distance >= 14 && goal.distance < 116);
  assert.ok(goal.duration >= 0.38 && goal.duration <= 0.65);

  // Already within comfort distance (10m <= 14m): pure translation, distance stays unchanged
  const closeEye = new pc.Vec3(0, -8, 6);
  const closeHit = new pc.Vec3(5, 3, 0);
  const closeGoal = computeClickMoveGoal(closeEye, target, 10, closeHit, 0.2, false);
  assert.equal(closeGoal.distance, 10);
  assert.ok(closeGoal.target.distance(closeHit) < 1e-6);

  // Already at low altitude (height 4m <= 6m) even if distance > 14m: pure translation, do not descend further
  const lowEye = new pc.Vec3(0, -24, 4);
  const lowGoal = computeClickMoveGoal(lowEye, target, Math.hypot(24, 4), closeHit, 0.2, false);
  assert.ok(Math.abs(lowGoal.distance - Math.hypot(24, 4)) < 1e-6);

  // Orthographic view always preserves orthoHeight
  const orthoGoal = computeClickMoveGoal(eye, target, 42, farHit, 0.2, true);
  assert.equal(orthoGoal.distance, 42);
  assert.ok(orthoGoal.target.distance(farHit) < 1e-6);
});

test('ClickMoveAnimation glides smoothly with ease-out and stops immediately when cancelled', () => {
  const anim = new ClickMoveAnimation();
  const start = new pc.Vec3(0, 0, 0);
  const end = new pc.Vec3(10, 20, 4);
  anim.start(start, end, 40, 10, 0.4);
  assert.equal(anim.active, true);

  const first = anim.step(0.1)!;
  assert.equal(first.done, false);
  assert.ok(first.target.x > 4 && first.target.x < 7);
  assert.ok(first.distance < 30 && first.distance > 18);

  anim.cancel();
  assert.equal(anim.active, false);
  assert.equal(anim.step(0.1), null);

  anim.start(start, end, 40, 10, 0.2);
  let last = anim.step(0.1)!;
  assert.equal(last.done, false);
  last = anim.step(0.1)!;
  assert.equal(last.done, true);
  assert.ok(last.target.distance(end) < 1e-6);
  assert.ok(Math.abs(last.distance - 10) < 1e-6);
  assert.equal(anim.active, false);
});

test('ClickMoveEffect streams 3-way flowing arrows inward with soft rings and expires cleanly', () => {
  const effect = new ClickMoveEffect();
  const hit = new pc.Vec3(12, -8, 3);
  const radius = computeClickEffectRadius(new pc.Vec3(12, -58, 33), hit);
  assert.ok(radius > 0.14 && radius <= 6.0);

  effect.trigger(hit, radius, 0.72);
  assert.equal(effect.active, true);

  const start = effect.getSnapshots()[0];
  assert.equal(start.flowArrows.length, 6);
  assert.deepEqual([...new Set(start.flowArrows.map(a => a.angleDeg))], [30, 150, 270]);
  assert.ok(start.convergeRing.radius > radius);
  assert.equal(start.echoRing.opacity, 0);

  // Mid-animation (4 frames = 0.28s): 3-way flowing arrows & soft ring converge inward, echo begins
  for (let i = 0; i < 4; i++) effect.update(0.07);
  const mid = effect.getSnapshots()[0];
  assert.ok(mid.convergeRing.radius < start.convergeRing.radius);
  assert.ok(mid.flowArrows[0].distance < start.flowArrows[0].distance);
  assert.ok(mid.flowArrows[1].distance > mid.flowArrows[0].distance, 'second wave trails behind first wave');
  assert.ok(mid.flowArrows[0].opacity > 0 && mid.flowArrows[1].opacity > 0);
  assert.ok(mid.echoRing.opacity > 0);

  // After full duration: automatically cleaned up
  for (let i = 0; i < 6; i++) effect.update(0.1);
  assert.equal(effect.active, false);
  assert.deepEqual(effect.getSnapshots(), []);
});

test('ClickMoveEffectRenderer mounts, updates pooled 3-way arrows, and destroys cleanly', () => {
  const canvas = { id: 'fx-test', width: 640, height: 480, clientWidth: 640, clientHeight: 480 } as HTMLCanvasElement;
  const app = new pc.AppBase(canvas);
  const options = new pc.AppOptions();
  options.graphicsDevice = new pc.NullGraphicsDevice(canvas);
  options.componentSystems = [pc.RenderComponentSystem];
  app.init(options);
  const layer = new pc.Layer({ name: 'Test overlay' });
  app.scene.layers.pushTransparent(layer);

  const renderer = new ClickMoveEffectRenderer(app, layer);
  const effect = new ClickMoveEffect();
  effect.trigger(new pc.Vec3(1, 2, 3), 1.2, 0.72);
  renderer.sync(effect.getSnapshots());
  effect.update(0.08);
  renderer.sync(effect.getSnapshots());
  effect.clear();
  renderer.sync(effect.getSnapshots());
  renderer.destroy();
  app.destroy();
});
