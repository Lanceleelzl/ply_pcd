import assert from 'node:assert/strict';
import test from 'node:test';
import { MERGE_MODEL_COLORS, mergeModelColorHex, mergeModelColorRgb } from './model-colors.ts';

test('merge model palette exposes 8 distinct hex colors and wraps consistently', () => {
  assert.equal(MERGE_MODEL_COLORS.length, 8);
  assert.equal(new Set(MERGE_MODEL_COLORS).size, 8);
  assert.equal(mergeModelColorHex(4), '#ffe080');
  assert.equal(mergeModelColorHex(5), '#ff8eac');
  assert.equal(mergeModelColorHex(6), '#9ce1dc');
  assert.equal(mergeModelColorHex(8), MERGE_MODEL_COLORS[0]);
});

test('mergeModelColorRgb matches mergeModelColorHex for every palette entry', () => {
  MERGE_MODEL_COLORS.forEach((hex, index) => {
    const [r, g, b] = mergeModelColorRgb(index);
    const roundTrip = `#${[r, g, b].map(v => Math.round(v * 255).toString(16).padStart(2, '0')).join('')}`;
    assert.equal(roundTrip, hex);
  });
});
