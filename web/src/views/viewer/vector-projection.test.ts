import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  classifyPointRole,
  compareTowerNames,
  decodeOrthoDepthZ,
  densifyRingXY,
  describeVectorHeightFallback,
  formatVectorPointCoords,
  isNearWhiteHex,
  isReddishHex,
  isWhiteFrameShape,
  orthoPointToUV,
  parseMainTowerNumber,
  parseSubTowerNumber,
  polylineMidpoint,
  shouldShowPointCoords,
  smoothProjectedHeights,
  surfaceSampleDirection,
  type ClassifiedShapeInput,
} from './vector-projection.ts';

test('classifies red route turning point as tower and white frame corner as white-frame', () => {
  const redRoute: ClassifiedShapeInput = {
    kind: 'LineString',
    color: '#ff1e1eff',
    hasIcon: false,
    name: '线路路径',
    vertices: [[[0, 0, 10], [100, 0, 10], [160, 80, 12]]],
  };
  const whiteBox: ClassifiedShapeInput = {
    kind: 'Polygon',
    color: '#ffffffff',
    hasIcon: false,
    name: '测区白框',
    vertices: [[[-20, -20, 0], [200, -20, 0], [200, 120, 0], [-20, 120, 0]]],
  };
  const allShapes = [redRoute, whiteBox];

  const towerRole = classifyPointRole(
    [100.2, -0.1],
    { color: '#56d9ffff', hasIcon: false, name: 'J7' },
    allShapes,
  );
  assert.equal(towerRole, 'tower');
  assert.equal(shouldShowPointCoords(towerRole, 'tower-default'), true);
  assert.equal(shouldShowPointCoords(towerRole, 'off'), false);

  const whiteCornerRole = classifyPointRole(
    [200, 120],
    { color: '#ffffffff', hasIcon: false, name: '角点1' },
    allShapes,
  );
  assert.equal(whiteCornerRole, 'white-frame');
  assert.equal(shouldShowPointCoords(whiteCornerRole, 'tower-default'), false);
  assert.equal(shouldShowPointCoords(whiteCornerRole, 'all'), true);

  assert.equal(isWhiteFrameShape(whiteBox), true);
  assert.equal(isWhiteFrameShape(redRoute), false);
  assert.equal(isReddishHex('#ff2200ff'), true);
  assert.equal(isNearWhiteHex('#f5f5f5ff'), true);
  assert.equal(isNearWhiteHex('#56d9ffff'), false);
});

test('densifyRingXY subdivides long segments for 3D surface hugging and bounds output count', () => {
  const dense = densifyRingXY([[0, 0, 0], [10, 0, 10]], false, 2, 100);
  assert.equal(dense.length, 6);
  assert.deepEqual(dense[0], [0, 0, 0]);
  assert.deepEqual(dense[dense.length - 1], [10, 0, 10]);
  assert.deepEqual(dense[3], [6, 0, 6]);

  const capped = densifyRingXY([[0, 0, 0], [1000, 0, 0]], false, 0.5, 50);
  assert.ok(capped.length <= 51);
  assert.ok(capped.length >= 40);

  const closed = densifyRingXY([[0, 0, 0], [4, 0, 0], [4, 4, 0], [0, 4, 0]], true, 2, 100);
  assert.equal(closed.length, 8);
});

test('polylineMidpoint returns geometric center along polyline', () => {
  const mid = polylineMidpoint([[0, 0, 0], [10, 0, 0], [10, 10, 0]]);
  assert.ok(mid);
  assert.ok(Math.abs(mid[0] - 10) < 1e-6);
  assert.ok(Math.abs(mid[1] - 0) < 1e-6);
});

test('formatVectorPointCoords formats UTM, CGCS2000, WGS84, and local coordinates', () => {
  const utmOrigin = { epsg: 32650, offset: [500000, 3400000, 100] as [number, number, number] };
  assert.equal(
    formatVectorPointCoords([12.5, -4.25, 3.5], utmOrigin, 'auto'),
    'E 500012.500  N 3399995.750  H 103.50m',
  );
  assert.equal(
    formatVectorPointCoords([12.5, -4.25, 3.5], utmOrigin, 'local'),
    'X 12.500  Y -4.250  Z 3.50m',
  );
  const wgsText = formatVectorPointCoords([0, 0, 5], utmOrigin, 'wgs84');
  assert.match(wgsText, /117\.000000°.*105\.00m/);

  const cgcsOrigin = { epsg: 4526, offset: [38500000, 3400000, 50] as [number, number, number] };
  assert.equal(
    formatVectorPointCoords([10, 20, 2], cgcsOrigin, 'projected'),
    'X 3400020.000  Y 38500010.000  H 52.00m',
  );
});

test('smoothProjectedHeights suppresses isolated upward tree/floater spikes while keeping endpoints anchored', () => {
  const raw = [16.0, 16.1, 16.0, 49.5, 48.0, 16.2, 16.1, 16.0, 16.2];
  const smoothed = smoothProjectedHeights(raw, false);
  assert.equal(smoothed[0], 16.0);
  assert.equal(smoothed[smoothed.length - 1], 16.2);
  assert.ok(smoothed[3] < 17.0, `expected spike suppressed, got ${smoothed[3]}`);
  assert.ok(smoothed[4] < 17.0, `expected spike suppressed, got ${smoothed[4]}`);
});

test('describeVectorHeightFallback reports clear status when projection is off', () => {
  const clampZeroKml = {
    features: [
      {
        name: 'J4',
        attributes: {},
        shapes: [
          {
            kind: 'Point' as const,
            rings: [[[120.54, 27.85, 0] as [number, number, number]]],
            mode: '贴地' as const,
            color: '#56d9ffff',
            fill: '#00000000',
          },
        ],
      },
    ],
  };

  assert.equal(describeVectorHeightFallback(clampZeroKml, 'points-and-smooth-lines', false), undefined);

  const warnNoTerrain = describeVectorHeightFallback(clampZeroKml, 'off', false);
  assert.equal(warnNoTerrain?.level, 'warn');
  assert.match(warnNoTerrain?.text ?? '', /原始高程为 0.*模型基准面/);

  const infoWithTerrain = describeVectorHeightFallback(clampZeroKml, 'off', true);
  assert.equal(infoWithTerrain?.level, 'info');
  assert.match(infoWithTerrain?.text ?? '', /底图地形（DEM）/);

  const absoluteRealZ = {
    features: [
      {
        name: 'WP1',
        attributes: {},
        shapes: [
          {
            kind: 'Point' as const,
            rings: [[[120.54, 27.85, 218.5] as [number, number, number]]],
            mode: '绝对高度' as const,
            color: '#56d9ffff',
            fill: '#00000000',
          },
        ],
      },
    ],
  };
  assert.equal(describeVectorHeightFallback(absoluteRealZ, 'off', false), undefined);

  const absoluteZeroZ = {
    features: [
      {
        name: 'WP0',
        attributes: {},
        shapes: [
          {
            kind: 'Point' as const,
            rings: [[[120.54, 27.85, 0] as [number, number, number]]],
            mode: '绝对高度' as const,
            color: '#56d9ffff',
            fill: '#00000000',
          },
        ],
      },
    ],
  };
  const warnAbsZero = describeVectorHeightFallback(absoluteZeroZ, 'off', false);
  assert.equal(warnAbsZero?.level, 'warn');
  assert.match(warnAbsZero?.text ?? '', /原始高程均为 0/);
});

test('bottom-up ground-under-canopy sampling mirrors horizontal UV and adds depth upward', () => {
  assert.equal(surfaceSampleDirection('points-and-smooth-lines'), 'top-down');
  assert.equal(surfaceSampleDirection('ground-under-canopy'), 'bottom-up');

  // Top-down: +X is right (u > 0.5), +Y is top (v < 0.5)
  const [uTop, vTop] = orthoPointToUV(15, 25, 10, 20, 10, 'top-down');
  assert.equal(uTop, 0.75);
  assert.equal(vTop, 0.25);

  // Bottom-up (lookAt +Z with up +Y): +X is left (u < 0.5), +Y is still top (v < 0.5)
  const [uBot, vBot] = orthoPointToUV(15, 25, 10, 20, 10, 'bottom-up');
  assert.equal(uBot, 0.25);
  assert.equal(vBot, 0.25);

  // Depth decoding: top-down decreases from cameraZ, bottom-up increases from cameraZ
  assert.equal(decodeOrthoDepthZ(0.25, 100, 0, 200, 'top-down'), 50);
  assert.equal(decodeOrthoDepthZ(0.25, -100, 0, 200, 'bottom-up'), -50);
});

test('tower name helpers parse main/sub tower numbers and sort naturally', () => {
  assert.equal(parseMainTowerNumber('Z17'), '17');
  assert.equal(parseMainTowerNumber('J4'), '4');
  assert.equal(parseMainTowerNumber('17.1-1'), undefined);
  assert.equal(parseSubTowerNumber('17.1-1'), '17');
  assert.equal(parseSubTowerNumber('4.4'), '4');
  assert.equal(parseSubTowerNumber('Z17'), undefined);

  const sorted = ['J19', 'Z3', 'J1', 'Z17', 'J2'].sort(compareTowerNames);
  assert.deepEqual(sorted, ['J1', 'J2', 'Z3', 'Z17', 'J19']);
});
