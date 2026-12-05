import assert from 'node:assert/strict';
import { test } from 'node:test';
import proj4 from 'proj4';
import type { VectorData } from './vector-data.ts';
import { applyElevationControlPoints, parseCassDat } from './vector-elevation.ts';
import { definition, type GeoOrigin } from './viewer-origin.ts';

test('parseCassDat parses standard 5-column CASS DAT and ignores comments/blank lines', () => {
  const sample = `\uFEFF# comment
J1,,553396.069,3081511.84,3.4
Z14,,555029.584,3084187.034,95.95
J16,,555150.838,3084736.549,236.978

bad,line,not,a,number
`;
  const pts = parseCassDat(sample);
  assert.equal(pts.length, 3);
  assert.deepEqual(pts[0], { name: 'J1', code: '', easting: 553396.069, northing: 3081511.84, height: 3.4 });
  assert.equal(pts[2].name, 'J16');
  assert.equal(pts[2].height, 236.978);
});

test('applyElevationControlPoints matches tower points by name/space, interpolates line and intermediate points, and handles zone prefix mismatch', () => {
  // CGCS2000 / 3-degree Gauss-Kruger zone 40 (with 40 prefix: EPSG:4528)
  const origin: GeoOrigin = { epsg: 4528, offset: [40555000, 3084000, 0] };
  const toWgs84 = proj4(definition(4528), 'EPSG:4326');

  const p14 = toWgs84.forward([40555029.584, 3084187.034]);
  const pMid = toWgs84.forward([40555038.094, 3084290.6735]); // exact midpoint between Z14 and J15
  const p15 = toWgs84.forward([40555046.604, 3084394.313]);

  const kmlData: VectorData = {
    name: '陶桐220奥维KML.kml',
    crs: 'WGS 84',
    format: 'KML',
    features: [
      {
        name: 'Z14',
        attributes: {},
        shapes: [
          {
            kind: 'Point',
            rings: [[[p14[0], p14[1], 0]]],
            mode: '贴地',
            color: '#56d9ffff',
            fill: '#00000000',
          },
        ],
      },
      {
        name: '14.5',
        attributes: {},
        shapes: [
          {
            kind: 'Point',
            rings: [[[pMid[0], pMid[1], 0]]],
            mode: '贴地',
            color: '#56d9ffff',
            fill: '#00000000',
          },
        ],
      },
      {
        name: 'J15',
        attributes: {},
        shapes: [
          {
            kind: 'Point',
            rings: [[[p15[0], p15[1], 0]]],
            mode: '贴地',
            color: '#56d9ffff',
            fill: '#00000000',
          },
        ],
      },
      {
        name: '主线路',
        attributes: {},
        shapes: [
          {
            kind: 'LineString',
            rings: [[[p14[0], p14[1], 0], [pMid[0], pMid[1], 0], [p15[0], p15[1], 0]]],
            mode: '贴地',
            color: '#ff1e1eff',
            fill: '#00000000',
          },
        ],
      },
    ],
  };

  // DAT omits the "40" zone prefix (6-digit easting, like real 陶桐220坐标.DAT)
  const controls = parseCassDat(`
Z14,,555029.584,3084187.034,95.95
J15,,555046.604,3084394.313,132.704
`);

  const bound = applyElevationControlPoints(kmlData, controls, origin);
  assert.equal(bound.matchedPoints, 2);
  assert.equal(bound.matchedLineVertices, 2);
  assert.equal(bound.data.features[0].shapes[0].mode, '绝对高度');
  assert.equal(bound.data.features[0].shapes[0].rings[0][0][2], 95.95);
  assert.equal(bound.data.features[2].shapes[0].rings[0][0][2], 132.704);

  // Midpoint (14.5) should be linearly interpolated halfway between 95.95 and 132.704 = 114.327
  const midExpected = (95.95 + 132.704) / 2;
  const midPointZ = bound.data.features[1].shapes[0].rings[0][0][2];
  const midLineZ = bound.data.features[3].shapes[0].rings[0][1][2];
  assert.ok(Math.abs(midPointZ - midExpected) < 0.05, `expected ~${midExpected}, got ${midPointZ}`);
  assert.ok(Math.abs(midLineZ - midExpected) < 0.05, `expected ~${midExpected}, got ${midLineZ}`);
});

test('applyElevationControlPoints locks tower-base frame rectangle and corner points (17.1-1) to parent tower height', () => {
  const origin: GeoOrigin = { epsg: 4528, offset: [40555000, 3085000, 0] };
  const toWgs84 = proj4(definition(4528), 'EPSG:4326');

  const p17 = toWgs84.forward([40555213.627, 3085418.281]);
  const p17Corner = toWgs84.forward([40555204.318, 3085410.516]); // ~12m from Z17
  const p19 = toWgs84.forward([40555284.742, 3086189.889]);

  const rect = [
    toWgs84.forward([40555205, 3085410]),
    toWgs84.forward([40555222, 3085410]),
    toWgs84.forward([40555222, 3085426]),
    toWgs84.forward([40555205, 3085426]),
  ].map(([lon, lat]) => [lon, lat, 0] as [number, number, number]);

  const kmlData: VectorData = {
    name: '陶桐220奥维KML.kml',
    crs: 'WGS 84',
    format: 'KML',
    features: [
      {
        name: 'Z17',
        attributes: {},
        shapes: [{ kind: 'Point', rings: [[[p17[0], p17[1], 0]]], mode: '贴地', color: '#56d9ffff', fill: '#00000000' }],
      },
      {
        name: '17.1-1',
        attributes: {},
        shapes: [{ kind: 'Point', rings: [[[p17Corner[0], p17Corner[1], 0]]], mode: '贴地', color: '#56d9ffff', fill: '#00000000' }],
      },
      {
        name: '塔基白框',
        attributes: {},
        shapes: [{ kind: 'Polygon', rings: [rect], mode: '贴地', color: '#ffffffff', fill: '#00000000' }],
      },
      {
        name: 'J19',
        attributes: {},
        shapes: [{ kind: 'Point', rings: [[[p19[0], p19[1], 0]]], mode: '贴地', color: '#56d9ffff', fill: '#00000000' }],
      },
    ],
  };

  const controls = parseCassDat(`
Z17,,555213.627,3085418.281,231.027
J19,,555284.742,3086189.889,72.888
`);

  const bound = applyElevationControlPoints(kmlData, controls, origin);
  assert.equal(bound.data.features[0].shapes[0].rings[0][0][2], 231.027);
  assert.equal(bound.data.features[1].shapes[0].rings[0][0][2], 231.027);
  for (const v of bound.data.features[2].shapes[0].rings[0]) {
    assert.equal(v[2], 231.027);
  }
});

test('applyElevationControlPoints inserts straight-tower control points (e.g. Z14) along LineString segments to prevent mountain cut-through', () => {
  const origin: GeoOrigin = { epsg: 4549, offset: [555000, 3084000, 0] };
  const toWgs84 = proj4(definition(4549), 'EPSG:4326');

  const p13 = toWgs84.forward([554981.463, 3083603.62]);
  const p15 = toWgs84.forward([555046.604, 3084394.313]);

  // KML LineString only has J13 -> J15 (no vertex at straight tower Z14)
  const kmlData: VectorData = {
    name: '陶桐220奥维KML.kml',
    crs: 'WGS 84',
    format: 'KML',
    features: [
      {
        name: '主线路',
        attributes: {},
        shapes: [
          {
            kind: 'LineString',
            rings: [[[p13[0], p13[1], 0], [p15[0], p15[1], 0]]],
            mode: '贴地',
            color: '#ff1e1eff',
            fill: '#00000000',
          },
        ],
      },
    ],
  };

  const controls = parseCassDat(`
J13,,554981.463,3083603.62,9.83
Z14,,555029.584,3084187.034,95.95
J15,,555046.604,3084394.313,132.704
`);

  const bound = applyElevationControlPoints(kmlData, controls, origin);
  const ring = bound.data.features[0].shapes[0].rings[0];
  assert.equal(ring.length, 3, 'expected Z14 inserted between J13 and J15');
  assert.equal(ring[0][2], 9.83);
  assert.equal(ring[1][2], 95.95);
  assert.equal(ring[2][2], 132.704);
});

test('applyElevationControlPoints rejects empty control list', () => {
  const emptyData: VectorData = { name: 'a.kml', crs: 'WGS 84', format: 'KML', features: [] };
  assert.throws(
    () => applyElevationControlPoints(emptyData, [], { epsg: 4528, offset: [40555000, 3084000, 0] }),
    /未解析到有效控制点/,
  );
});
