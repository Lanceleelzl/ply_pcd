import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  computeAreaMetrics,
  computeDistanceMetrics,
  computeElevationMetrics,
  formatArea,
  formatLength,
  formatSignedLength,
} from './measurement-math.ts';
import type { GeoOrigin } from './viewer-origin.ts';

test('computeDistanceMetrics computes cumulative spatial, horizontal, and end-to-end deltaZ', () => {
  const result = computeDistanceMetrics([
    [0, 0, 0],
    [3, 0, 4],
    [3, 4, 4],
  ]);
  assert.equal(result.segments.length, 2);
  assert.ok(Math.abs(result.segments[0].spatial - 5) < 1e-9);
  assert.ok(Math.abs(result.segments[1].spatial - 4) < 1e-9);
  assert.ok(Math.abs(result.totalSpatial - 9) < 1e-9);
  assert.ok(Math.abs(result.totalHorizontal - 7) < 1e-9);
  assert.ok(Math.abs(result.endToEndDeltaZ - 4) < 1e-9);
  assert.deepEqual(result.segments[0].midpoint, [1.5, 0, 2]);
});

test('computeAreaMetrics handles horizontal rectangle accurately', () => {
  const result = computeAreaMetrics([
    [0, 0, 10],
    [4, 0, 10],
    [4, 3, 10],
    [0, 3, 10],
  ]);
  assert.equal(result.triangulationValid, true);
  assert.equal(result.estimated, false);
  assert.ok(Math.abs(result.horizontalArea - 12) < 1e-9);
  assert.ok(Math.abs((result.surfaceArea ?? 0) - 12) < 1e-9);
  assert.ok(Math.abs(result.perimeter - 14) < 1e-9);
  assert.equal(result.triangles.length, 6);
});

test('computeAreaMetrics handles vertical wall with zero horizontal area and valid 3D area', () => {
  const result = computeAreaMetrics([
    [0, 0, 0],
    [5, 0, 0],
    [5, 0, 3],
    [0, 0, 3],
  ]);
  assert.equal(result.triangulationValid, true);
  assert.equal(result.estimated, false);
  assert.ok(Math.abs(result.horizontalArea) < 1e-9);
  assert.ok(Math.abs((result.surfaceArea ?? 0) - 15) < 1e-9);
  assert.ok(Math.abs(result.perimeter - 16) < 1e-9);
});

test('computeAreaMetrics handles concave polygon and places label inside polygon', () => {
  // C-shaped / L-shaped concave polygon where bounding center may sit near/outside notch
  const pts: [number, number, number][] = [
    [0, 0, 0],
    [10, 0, 0],
    [10, 2, 0],
    [2, 2, 0],
    [2, 8, 0],
    [10, 8, 0],
    [10, 10, 0],
    [0, 10, 0],
  ];
  const result = computeAreaMetrics(pts);
  assert.equal(result.triangulationValid, true);
  // Area = 10*10 - 8*6 = 52
  assert.ok(Math.abs((result.surfaceArea ?? 0) - 52) < 1e-6);
  assert.ok(Math.abs(result.horizontalArea - 52) < 1e-6);
  // Label point must be inside the C-shape (not inside the [2..10, 2..8] notch)
  const [lx, ly] = result.labelPoint;
  const inNotch = lx > 2 && lx < 10 && ly > 2 && ly < 8;
  assert.equal(inNotch, false);
});

test('computeAreaMetrics flags self-intersecting polygon and keeps perimeter', () => {
  const result = computeAreaMetrics([
    [0, 0, 0],
    [4, 4, 0],
    [4, 0, 0],
    [0, 4, 0],
  ]);
  assert.equal(result.triangulationValid, false);
  assert.equal(result.surfaceArea, undefined);
  assert.equal(result.triangles.length, 0);
  assert.ok(result.warning);
  assert.ok(result.perimeter > 0);
});

test('computeAreaMetrics flags non-coplanar twisted quad as estimated', () => {
  const result = computeAreaMetrics([
    [0, 0, 0],
    [4, 0, 0],
    [4, 4, 2.5],
    [0, 4, 0],
  ]);
  assert.equal(result.triangulationValid, true);
  assert.equal(result.estimated, true);
  assert.ok((result.surfaceArea ?? 0) > result.horizontalArea);
});

test('computeElevationMetrics distinguishes absolute, scene-unconfirmed, local Z, and cross-datum delta', () => {
  const base: GeoOrigin = { epsg: 4528, offset: [40555000, 3084000, 100] };
  const confirmedLayer = { id: 1, name: 'A', origin: base, heightDatum: '1985 国家高程基准', visible: true };
  const unconfirmedLayer = { id: 2, name: 'B', origin: base, heightDatum: '待确认', visible: true };
  const localLayer = { id: 3, name: 'C', heightDatum: '待确认', visible: true };

  const abs = computeElevationMetrics([0, 0, 12.5], [0, 0, 12.5], confirmedLayer, base);
  assert.equal(abs.kind, 'absolute');
  assert.equal(abs.value, 112.5);
  assert.equal(abs.datumLabel, '1985 国家高程基准');

  const unconfirmed = computeElevationMetrics([0, 0, 15], [0, 0, 15], unconfirmedLayer, base);
  assert.equal(unconfirmed.kind, 'scene');
  assert.equal(unconfirmed.value, 115);
  assert.equal(unconfirmed.datumLabel, '基准待确认');

  const localOnly = computeElevationMetrics([0, 0, 20], [1, 2, 7.25], localLayer, base);
  assert.equal(localOnly.kind, 'local');
  assert.equal(localOnly.value, 7.25);

  const sameDatumDelta = computeElevationMetrics([0, 0, 18], [0, 0, 18], confirmedLayer, base, {
    worldPoint: [0, 0, 12.5],
    layerMeta: confirmedLayer,
  });
  assert.equal(sameDatumDelta.deltaZ, 5.5);
  assert.equal(sameDatumDelta.deltaLabel, '相对高差 ΔH');

  const mixedDatumDelta = computeElevationMetrics([0, 0, 18], [0, 0, 18], unconfirmedLayer, base, {
    worldPoint: [0, 0, 12.5],
    layerMeta: confirmedLayer,
  });
  assert.equal(mixedDatumDelta.deltaZ, 5.5);
  assert.equal(mixedDatumDelta.deltaLabel, '场景 Z 差');
});

test('formatting helpers handle metric, non-metric, and hectare conversion', () => {
  assert.equal(formatLength(12.345, true), '12.35 m');
  assert.equal(formatLength(1250, true), '1.250 km');
  assert.equal(formatLength(12.345, false), '12.35 单位');
  assert.equal(formatSignedLength(4, true), '+4.00 m');
  assert.equal(formatSignedLength(-2.5, true), '-2.50 m');
  assert.equal(formatArea(15000, true, true), '15000.00 m²（1.5000 hm²）');
  assert.equal(formatArea(15000, false, true), '15000.00 平方单位');
});
