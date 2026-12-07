import assert from 'node:assert/strict';
import { test } from 'node:test';
import { computeAnnotationDistanceOpacity } from './annotation-visibility.ts';

test('computeAnnotationDistanceOpacity returns 1 within 80% of maxDist', () => {
  assert.equal(computeAnnotationDistanceOpacity(0, 400), 1);
  assert.equal(computeAnnotationDistanceOpacity(150, 400), 1);
  assert.equal(computeAnnotationDistanceOpacity(320, 400), 1);
});

test('computeAnnotationDistanceOpacity fades smoothly between 80% and 100% of maxDist', () => {
  assert.equal(computeAnnotationDistanceOpacity(360, 400), 0.5);
  const nearStart = computeAnnotationDistanceOpacity(330, 400);
  const nearEnd = computeAnnotationDistanceOpacity(390, 400);
  assert.ok(nearStart > 0.5 && nearStart < 1, `expected nearStart in (0.5, 1), got ${nearStart}`);
  assert.ok(nearEnd > 0 && nearEnd < 0.5, `expected nearEnd in (0, 0.5), got ${nearEnd}`);
});

test('computeAnnotationDistanceOpacity hides at or beyond maxDist and below 0.02 cutoff', () => {
  assert.equal(computeAnnotationDistanceOpacity(400, 400), 0);
  assert.equal(computeAnnotationDistanceOpacity(850, 400), 0);
  assert.equal(computeAnnotationDistanceOpacity(399.5, 400), 0);
});

test('computeAnnotationDistanceOpacity disables culling when maxDist <= 0 or non-finite', () => {
  assert.equal(computeAnnotationDistanceOpacity(5000, 0), 1);
  assert.equal(computeAnnotationDistanceOpacity(5000, -100), 1);
  assert.equal(computeAnnotationDistanceOpacity(5000, undefined), 1);
  assert.equal(computeAnnotationDistanceOpacity(5000, Number.NaN), 1);
  assert.equal(computeAnnotationDistanceOpacity(undefined, 400), 1);
  assert.equal(computeAnnotationDistanceOpacity(Number.NaN, 400), 1);
});
