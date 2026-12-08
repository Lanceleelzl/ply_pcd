import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as pc from 'playcanvas';
import { stepLogDistance } from './AdaptiveNavigation.ts';
import { ViewportCameraController, type CameraOrientation } from './ViewportCameraController.ts';

test('camera direction, orbit and projection work without view controls or DOM queries', () => {
  const canvas = { id: 'camera-test', width: 640, height: 480, clientWidth: 640, clientHeight: 480 } as HTMLCanvasElement;
  const app = new pc.AppBase(canvas);
  const options = new pc.AppOptions();
  options.graphicsDevice = new pc.NullGraphicsDevice(canvas);
  options.componentSystems = [pc.CameraComponentSystem];
  app.init(options);
  const camera = new pc.Entity('Camera');
  app.root.addChild(camera);
  camera.addComponent('camera');
  const orientations: CameraOrientation[] = [];
  const controller = new ViewportCameraController({
    camera, canvas, baseDiagonal: 10,
    getBounds: () => ({ min: new pc.Vec3(-1, -2, -3), max: new pc.Vec3(1, 2, 3) }),
    orientationChanged: value => orientations.push(structuredClone(value)),
  });
  controller.setViewDirection(new pc.Vec3(1, 0, 0));
  const alongX = camera.getPosition().clone();
  assert.ok(alongX.x > 0);
  assert.equal(alongX.y, 0);
  assert.equal(alongX.z, 0);
  controller.orbit(20, 10);
  assert.ok(camera.getPosition().distance(alongX) > 0.1);
  const orientation = orientations.at(-1)!;
  const right = new pc.Vec3(orientation.right.x, orientation.right.y, orientation.right.z);
  const direction = new pc.Vec3(orientation.direction.x, orientation.direction.y, orientation.direction.z);
  assert.ok(Math.abs(right.dot(direction)) < 1e-10);
  controller.setProjection(true);
  assert.equal(camera.camera!.projection, pc.PROJECTION_ORTHOGRAPHIC);
  const position = camera.getPosition().clone();
  const height = camera.camera!.orthoHeight;
  controller.zoom(100);
  assert.ok(camera.camera!.orthoHeight > height);
  assert.ok(camera.getPosition().equals(position));
  controller.setProjection(false);
  assert.equal(camera.camera!.projection, pc.PROJECTION_PERSPECTIVE);
  assert.ok(camera.forward.dot(direction) < -0.99999);
  assert.ok(controller.observationCenter.equals(pc.Vec3.ZERO));
  assert.ok(Math.abs(controller.navigationDistance * Math.tan(camera.camera!.fov * Math.PI / 360)
    - camera.camera!.orthoHeight) < 1e-6);
  controller.zoom(100);
  assert.ok(camera.getPosition().distance(position) > 0.1);
  const expectedHeight = controller.navigationDistance * Math.tan(camera.camera!.fov * Math.PI / 360);
  controller.setProjection(true, true);
  assert.ok(Math.abs(camera.camera!.orthoHeight - expectedHeight) < 1e-6);
  controller.setProjection(false);
  const radius = camera.getPosition().length();
  for (const [yaw, pitch] of [[35, 20], [70, 130], [-50, -220]]) {
    controller.orbit(yaw, pitch);
    assert.ok(Math.abs(camera.getPosition().length() - radius) < 1e-5);
    assert.ok(camera.forward.dot(camera.getPosition().clone().normalize()) < -0.99999);
    assert.ok(Math.abs(camera.right.z) < 1e-5);
    assert.ok(camera.up.z > 0);
  }
  controller.setViewDirection(new pc.Vec3(0, -1, 0));
  const eye = camera.getPosition().clone();
  const forward = camera.forward.clone();
  const distance = controller.navigationDistance;
  controller.lookByPixels(120, 60);
  assert.ok(camera.getPosition().distance(eye) < 1e-5);
  assert.ok(camera.forward.dot(forward) < 0.99);
  controller.zoom(-300);
  assert.ok(controller.navigationDistance < distance);
  camera.destroy();
});

test('panByPixels moves along screen axes in both top-down orthographic and near-pole views', () => {
  const canvas = { id: 'pan-test', width: 640, height: 480, clientWidth: 640, clientHeight: 480 } as HTMLCanvasElement;
  const app = new pc.AppBase(canvas);
  const options = new pc.AppOptions();
  options.graphicsDevice = new pc.NullGraphicsDevice(canvas);
  options.componentSystems = [pc.CameraComponentSystem];
  app.init(options);
  const camera = new pc.Entity('Camera');
  app.root.addChild(camera);
  camera.addComponent('camera');
  const controller = new ViewportCameraController({
    camera, canvas, baseDiagonal: 10,
    getBounds: () => ({ min: new pc.Vec3(-10, -10, -1), max: new pc.Vec3(10, 10, 1) }),
    orientationChanged: () => {},
  });
  // Exact top-down orthographic view
  controller.setViewDirection(new pc.Vec3(0, 0, 1), new pc.Vec3(0, 1, 0));
  controller.setProjection(true);
  const beforeOrtho = controller.observationCenter;
  controller.panByPixels(40, -60);
  const afterOrtho = controller.observationCenter;
  assert.ok(afterOrtho.x < beforeOrtho.x - 0.1);
  assert.ok(afterOrtho.y < beforeOrtho.y - 0.1);
  assert.ok(Math.abs(afterOrtho.z - beforeOrtho.z) < 1e-6);

  // Near-pole 89.9 deg view where world Z-up is nearly parallel to viewing direction
  controller.orbit(0, 90);
  const beforePole = controller.observationCenter;
  controller.panByPixels(40, 60);
  const afterPole = controller.observationCenter;
  const horizontalDelta = Math.hypot(afterPole.x - beforePole.x, afterPole.y - beforePole.y);
  assert.ok(horizontalDelta > 0.5);
  assert.ok(Math.abs(afterPole.y - beforePole.y) > 0.1);
  assert.ok(Math.abs(afterPole.z - beforePole.z) < 0.05);
  camera.destroy();
});

test('zoom uses gentle fine steps at close range without jumping past nearby targets', () => {
  const canvas = { id: 'zoom-test', width: 640, height: 480, clientWidth: 640, clientHeight: 480 } as HTMLCanvasElement;
  const app = new pc.AppBase(canvas);
  const options = new pc.AppOptions();
  options.graphicsDevice = new pc.NullGraphicsDevice(canvas);
  options.componentSystems = [pc.CameraComponentSystem];
  app.init(options);
  const camera = new pc.Entity('Camera');
  app.root.addChild(camera);
  camera.addComponent('camera');
  const controller = new ViewportCameraController({
    camera, canvas, baseDiagonal: 5000,
    getBounds: () => ({ min: new pc.Vec3(-1, -1, -1), max: new pc.Vec3(1, 1, 1) }),
    orientationChanged: () => {},
  });
  controller.setViewDirection(new pc.Vec3(0, -1, 0));
  // Zoom in until near minDistance (0.2m)
  for (let i = 0; i < 40; i++) controller.zoom(-100, Infinity, 0.2);
  const before = camera.getPosition().clone();
  controller.zoom(-100, Infinity, 0.2);
  const step = camera.getPosition().distance(before);
  assert.ok(step > 0.005 && step < 0.08, `expected fine close-range step (0.5cm..8cm), got ${step.toFixed(4)}m`);

  // Zooming out from close range should escape smoothly rather than creeping at centimeter steps
  const distBeforeOut = controller.navigationDistance;
  controller.zoom(100, Infinity, 0.2);
  assert.ok(controller.navigationDistance - distBeforeOut > 0.15, 'expected smooth zoom-out escape lift');

  // Re-anchoring distance to real surface depth must keep camera eye & forward unchanged
  const eyeBefore = camera.getPosition().clone();
  const forwardBefore = camera.forward.clone();
  controller.reanchorDistance(32.5);
  assert.ok(Math.abs(controller.navigationDistance - 32.5) < 1e-6);
  assert.ok(camera.getPosition().distance(eyeBefore) < 1e-5);
  assert.ok(camera.forward.distance(forwardBefore) < 1e-5);
  camera.destroy();
});

test('stepLogDistance eases smoothly without sudden jumps when transitioning between tight and open spaces', () => {
  // Exiting forest (2m -> 300m): a single 16ms frame should barely increase, not teleport
  const afterOneFrame = stepLogDistance(2, 300, 0.016);
  assert.ok(afterOneFrame > 2 && afterOneFrame < 2.3, `expected gentle ramp, got ${afterOneFrame}`);

  // Turning toward a wall (30m -> 1.5m): single 16ms frame decelerates smoothly without abrupt cliff
  const decelOneFrame = stepLogDistance(30, 1.5, 0.016);
  assert.ok(decelOneFrame < 30 && decelOneFrame > 26, `expected smooth decel, got ${decelOneFrame}`);
});

test('moveByLocal keeps elevation constant during W/S/A/D horizontal travel across pitches and poles', () => {
  const canvas = { id: 'move-test', width: 640, height: 480, clientWidth: 640, clientHeight: 480 } as HTMLCanvasElement;
  const app = new pc.AppBase(canvas);
  const options = new pc.AppOptions();
  options.graphicsDevice = new pc.NullGraphicsDevice(canvas);
  options.componentSystems = [pc.CameraComponentSystem];
  app.init(options);
  const camera = new pc.Entity('Camera');
  app.root.addChild(camera);
  camera.addComponent('camera');
  const controller = new ViewportCameraController({
    camera, canvas, baseDiagonal: 10,
    getBounds: () => ({ min: new pc.Vec3(-5, -5, -5), max: new pc.Vec3(5, 5, 5) }),
    orientationChanged: () => {},
  });

  // Pitched downward view looking toward +Y: W advances along +Y with exact distance and unchanged Z
  controller.setViewDirection(new pc.Vec3(0, -1, 1));
  const eyeBeforeDown = camera.getPosition().clone();
  const targetBeforeDown = controller.observationCenter;
  controller.moveByLocal(4, 0, 0);
  const eyeAfterDown = camera.getPosition().clone();
  const targetAfterDown = controller.observationCenter;
  assert.ok(Math.abs(eyeAfterDown.z - eyeBeforeDown.z) < 1e-6);
  assert.ok(Math.abs(targetAfterDown.z - targetBeforeDown.z) < 1e-6);
  assert.ok(Math.abs((targetAfterDown.y - targetBeforeDown.y) - 4) < 1e-6);
  assert.ok(Math.abs(targetAfterDown.x - targetBeforeDown.x) < 1e-6);

  // Pitched upward view with arbitrary yaw: W/S/D keep Z unchanged and travel at full speed
  controller.setViewDirection(new pc.Vec3(1, 1, -2));
  const eyeBeforeUp = camera.getPosition().clone();
  controller.moveByLocal(3, 4, 0);
  const eyeAfterUp = camera.getPosition().clone();
  assert.ok(Math.abs(eyeAfterUp.z - eyeBeforeUp.z) < 1e-6);
  assert.ok(Math.abs(Math.hypot(eyeAfterUp.x - eyeBeforeUp.x, eyeAfterUp.y - eyeBeforeUp.y) - 5) < 1e-6);

  // Top-down pole view: W moves horizontally along screen up (+Y) without changing Z
  controller.setViewDirection(new pc.Vec3(0, 0, 1));
  const eyeBeforeTop = camera.getPosition().clone();
  controller.moveByLocal(2.5, 0, 0);
  const eyeAfterTop = camera.getPosition().clone();
  assert.ok(Math.abs(eyeAfterTop.z - eyeBeforeTop.z) < 1e-6);
  assert.ok(Math.abs((eyeAfterTop.y - eyeBeforeTop.y) - 2.5) < 1e-6);

  // E/Q vertical input still changes Z elevation as expected
  controller.moveByLocal(0, 0, 1.5);
  assert.ok(Math.abs((camera.getPosition().z - eyeAfterTop.z) - 1.5) < 1e-6);

  // setFocus glides target and perspective distance while preserving view direction
  controller.setViewDirection(new pc.Vec3(0, -1, 1));
  const dirBefore = camera.forward.clone();
  controller.setFocus(new pc.Vec3(12, 34, 5), 8);
  assert.ok(controller.observationCenter.distance(new pc.Vec3(12, 34, 5)) < 1e-6);
  assert.ok(Math.abs(controller.navigationDistance - 8) < 1e-6);
  assert.ok(camera.forward.distance(dirBefore) < 1e-5);
  camera.destroy();
});
