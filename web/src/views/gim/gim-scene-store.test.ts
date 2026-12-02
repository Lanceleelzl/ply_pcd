import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseSceneConfig, serializeSceneConfig, type SavedSceneRecord } from './gim-scene-store.ts';

function makeBaseScene(): SavedSceneRecord {
  return {
    schemaVersion: 1,
    id: 'scene-test-1',
    name: '高斯标注测试场景',
    savedAt: 1700000000000,
    sceneSections: [],
    layers: [
      {
        kind: 'file',
        name: 'merged.ply',
        fileName: 'merged.ply',
        format: 'PLY',
        visible: true,
        transform: {
          translation: [0, 0, 0],
          rotation_degrees: [0, 0, 0],
          scale: [1, 1, 1],
        },
        sections: [],
      },
    ],
  };
}

test('serialize and parse scene config preserves annotations with title, content and display flags', () => {
  const scene: SavedSceneRecord = {
    ...makeBaseScene(),
    annotations: [
      {
        id: 'ann-1',
        layerIndex: 0,
        layerName: 'merged.ply',
        point: [12.345, -67.89, 15.9],
        title: 'J11 塔基',
        content: '北侧基础角点\n需复测高程',
        showTitle: true,
        showCoords: true,
        showContent: true,
        color: '#d97706',
      },
    ],
  };

  const json = serializeSceneConfig(scene);
  const parsed = parseSceneConfig(json);

  assert.equal(parsed.annotations?.length, 1);
  assert.deepEqual(parsed.annotations?.[0], scene.annotations?.[0]);
});

test('parseSceneConfig remains backward compatible when annotations are omitted', () => {
  const json = serializeSceneConfig(makeBaseScene());
  const parsed = parseSceneConfig(json);
  assert.equal(parsed.annotations, undefined);
});

test('parseSceneConfig filters invalid annotations and clamps out-of-range layerIndex', () => {
  const raw = JSON.stringify({
    ...makeBaseScene(),
    annotations: [
      null,
      { id: 'bad-point', point: [1, 2] },
      { id: 'ok-1', layerIndex: 99, point: [1, 2, 3], title: '越界层回退' },
    ],
  });
  const parsed = parseSceneConfig(raw);
  assert.equal(parsed.annotations?.length, 1);
  assert.equal(parsed.annotations?.[0].layerIndex, 0);
  assert.equal(parsed.annotations?.[0].title, '越界层回退');
  assert.equal(parsed.annotations?.[0].showTitle, true);
  assert.equal(parsed.annotations?.[0].showCoords, false);
  assert.equal(parsed.annotations?.[0].showContent, false);
});

test('serialize and parse scene config preserves KML vector layers and display options', () => {
  const scene: SavedSceneRecord = {
    ...makeBaseScene(),
    vectors: [
      {
        name: '陶桐220奥维KML.kml',
        format: 'KML',
        crs: 'WGS 84',
        visible: true,
        overlay: false,
        projectToGaussian: true,
        projectionMode: 'points-and-smooth-lines',
        coordLabelMode: 'tower-default',
        coordFormat: 'projected',
        sideLabel: true,
        sideLabelOffset: 80,
        showLineLabels: true,
        data: {
          name: '陶桐220奥维KML.kml',
          format: 'KML',
          crs: 'WGS 84',
          features: [
            {
              name: 'J23',
              attributes: { 塔号: 'J23' },
              shapes: [
                {
                  kind: 'Point',
                  rings: [[[120.5, 27.8, 14.1]]],
                  mode: '贴地',
                  color: '#56d9ffff',
                  fill: '#00000000',
                  label: { text: 'J23', color: '#ffffffff', scale: 1 },
                },
              ],
            },
          ],
        },
      },
    ],
  };

  const json = serializeSceneConfig(scene);
  const parsed = parseSceneConfig(json);

  assert.equal(parsed.vectors?.length, 1);
  assert.equal(parsed.vectors?.[0].name, '陶桐220奥维KML.kml');
  assert.equal(parsed.vectors?.[0].projectionMode, 'points-and-smooth-lines');
  assert.equal(parsed.vectors?.[0].sideLabelOffset, 80);
  assert.equal(parsed.vectors?.[0].data.features[0].name, 'J23');
});
