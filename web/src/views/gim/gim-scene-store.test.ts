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
        heightOffset: 12.3,
        clampFrameToSlope: true,
        elevationFileName: 'control.dat',
        elevationSummary: '匹配 12 个点位 / 12 个控制点',
        towerOverrides: {
          J23: { visible: false, labelStyle: 'side', labelOffset: 96, showFrameVertices: true },
          Z3: { labelStyle: 'hidden' },
        },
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
  assert.equal(parsed.vectors?.[0].heightOffset, 12.3);
  assert.equal(parsed.vectors?.[0].clampFrameToSlope, true);
  assert.equal(parsed.vectors?.[0].elevationFileName, 'control.dat');
  assert.equal(parsed.vectors?.[0].elevationSummary, '匹配 12 个点位 / 12 个控制点');
  assert.deepEqual(parsed.vectors?.[0].towerOverrides, {
    J23: { visible: false, labelStyle: 'side', labelOffset: 96, showFrameVertices: true },
    Z3: { labelStyle: 'hidden' },
  });
  assert.equal(parsed.vectors?.[0].data.features[0].name, 'J23');
});

test('parseSceneConfig sanitizes invalid vector heightOffset and towerOverrides', () => {
  const raw = JSON.stringify({
    ...makeBaseScene(),
    vectors: [
      {
        name: '边界测试.kml',
        format: 'KML',
        crs: 'WGS 84',
        visible: true,
        overlay: true,
        projectToGaussian: false,
        projectionMode: 'off',
        coordLabelMode: 'tower-default',
        coordFormat: 'auto',
        sideLabel: false,
        sideLabelOffset: 64,
        showLineLabels: true,
        heightOffset: 'not-a-number',
        towerOverrides: {
          '': { visible: false },
          Z1: { visible: 'yes', labelStyle: 'invalid-style', labelOffset: -10, showFrameVertices: 1 },
          Z2: { visible: true, labelStyle: 'pole', labelOffset: 48, showFrameVertices: false },
          Z3: null,
        },
        data: {
          name: '边界测试.kml',
          format: 'KML',
          crs: 'WGS 84',
          features: [
            {
              name: 'Z2',
              attributes: {},
              shapes: [
                {
                  kind: 'Point',
                  rings: [[[120.5, 27.8, 10]]],
                  mode: '绝对高度',
                  color: '#56d9ffff',
                  fill: '#00000000',
                },
              ],
            },
          ],
        },
      },
    ],
  });

  const parsed = parseSceneConfig(raw);
  assert.equal(parsed.vectors?.length, 1);
  assert.equal(parsed.vectors?.[0].heightOffset, 0);
  assert.deepEqual(parsed.vectors?.[0].towerOverrides, {
    Z2: { visible: true, labelStyle: 'pole', labelOffset: 48, showFrameVertices: false },
  });
});

test('serialize and parse scene config preserves gaussian display settings and legacy boolean tonemap', () => {
  const scene: SavedSceneRecord = {
    ...makeBaseScene(),
    settings: {
      gaussianToneMapping: 'neutral',
      exposure: 0.92,
      gaussianAntiAlias: 'on',
      gaussianAntiAliasFilterSize: 0.15,
      alphaClipForward: 0.02,
      viewerBackground: 'black',
      contrast: 0.95,
      saturation: 0.96,
      highlights: -0.15,
      shadows: 0.08,
      sharpness: 0.08,
      cameraFov: 45,
      shUpdateAngle: 2,
      minPixelSize: 1,
      highPrecisionBuffer: true,
      radialSorting: true,
    },
  };

  const parsed = parseSceneConfig(serializeSceneConfig(scene));
  assert.equal(parsed.settings?.gaussianToneMapping, 'neutral');
  assert.equal(parsed.settings?.exposure, 0.92);
  assert.equal(parsed.settings?.gaussianAntiAlias, 'on');
  assert.equal(parsed.settings?.gaussianAntiAliasFilterSize, 0.15);
  assert.equal(parsed.settings?.alphaClipForward, 0.02);
  assert.equal(parsed.settings?.viewerBackground, 'black');
  assert.equal(parsed.settings?.contrast, 0.95);
  assert.equal(parsed.settings?.saturation, 0.96);
  assert.equal(parsed.settings?.highlights, -0.15);
  assert.equal(parsed.settings?.shadows, 0.08);
  assert.equal(parsed.settings?.sharpness, 0.08);
  assert.equal(parsed.settings?.cameraFov, 45);
  assert.equal(parsed.settings?.shUpdateAngle, 2);
  assert.equal(parsed.settings?.minPixelSize, 1);
  assert.equal(parsed.settings?.highPrecisionBuffer, true);
  assert.equal(parsed.settings?.radialSorting, true);

  const legacyParsed = parseSceneConfig(
    JSON.stringify({
      ...makeBaseScene(),
      settings: {
        gaussianToneMapping: true,
        exposure: 99,
        gaussianAntiAlias: 'invalid',
        gaussianAntiAliasFilterSize: 0.01,
        alphaClipForward: 0.9,
        viewerBackground: 'pink',
        minPixelSize: 20,
      },
    }),
  );
  assert.equal(legacyParsed.settings?.gaussianToneMapping, true);
  assert.equal(legacyParsed.settings?.exposure, undefined);
  assert.equal(legacyParsed.settings?.gaussianAntiAlias, undefined);
  assert.equal(legacyParsed.settings?.gaussianAntiAliasFilterSize, undefined);
  assert.equal(legacyParsed.settings?.alphaClipForward, undefined);
  assert.equal(legacyParsed.settings?.viewerBackground, undefined);
  assert.equal(legacyParsed.settings?.minPixelSize, undefined);
});

test('serialize and parse scene config preserves annotation media references and filters unsafe URLs', () => {
  const scene: SavedSceneRecord = {
    ...makeBaseScene(),
    layers: [
      {
        ...makeBaseScene().layers[0],
        layerId: 'layer-stable-1',
      },
    ],
    annotations: [
      {
        id: 'ann-media-1',
        layerId: 'layer-stable-1',
        layerIndex: 0,
        layerName: 'merged.ply',
        point: [1, 2, 3],
        title: '巡检点',
        content: '含图片和视频',
        showTitle: true,
        showCoords: false,
        showContent: false,
        showMedia: true,
        visible: false,
        color: '#057894',
        media: [
          {
            id: 'med-url-1',
            kind: 'image',
            sourceType: 'url',
            name: '现场照片.jpg',
            url: 'https://example.com/photos/tower.jpg',
          },
          {
            id: 'med-host-1',
            kind: 'video',
            sourceType: 'host-source',
            name: '巡检视频.mp4',
            rootId: 'projects',
            relativePath: 'line1/j11.mp4',
          },
          {
            id: 'med-handle-1',
            kind: 'image',
            sourceType: 'local-handle',
            name: '本地图片.png',
          },
          {
            id: 'med-bad-protocol',
            kind: 'image',
            sourceType: 'url',
            name: 'bad',
            url: 'javascript:alert(1)',
          },
          {
            id: 'med-bad-proto-rel',
            kind: 'image',
            sourceType: 'url',
            name: 'bad2',
            url: '//evil.example.com/a.jpg',
          },
          {
            id: 'med-bad-blob',
            kind: 'video',
            sourceType: 'url',
            name: 'bad3',
            url: 'blob:http://localhost/abc',
          },
        ],
      },
    ],
  };

  const json = serializeSceneConfig(scene);
  const parsed = parseSceneConfig(json);

  assert.equal(parsed.layers[0].layerId, 'layer-stable-1');
  assert.equal(parsed.annotations?.length, 1);
  assert.equal(parsed.annotations?.[0].layerId, 'layer-stable-1');
  assert.equal(parsed.annotations?.[0].showMedia, true);
  assert.equal(parsed.annotations?.[0].visible, false);
  assert.deepEqual(parsed.annotations?.[0].media, [
    {
      id: 'med-url-1',
      kind: 'image',
      sourceType: 'url',
      name: '现场照片.jpg',
      mimeType: undefined,
      url: 'https://example.com/photos/tower.jpg',
    },
    {
      id: 'med-host-1',
      kind: 'video',
      sourceType: 'host-source',
      name: '巡检视频.mp4',
      mimeType: undefined,
      rootId: 'projects',
      relativePath: 'line1/j11.mp4',
    },
    {
      id: 'med-handle-1',
      kind: 'image',
      sourceType: 'local-handle',
      name: '本地图片.png',
      mimeType: undefined,
    },
  ]);
});

test('serialize and parse scene config preserves directory layers with annotations and video media', () => {
  const scene: SavedSceneRecord = {
    schemaVersion: 1,
    id: 'scene-dir-1',
    name: '流式目录标注场景',
    savedAt: 1700000005000,
    sceneSections: [],
    layers: [
      {
        layerId: 'layer-1',
        kind: 'directory',
        name: 'substation_lod',
        fileName: 'substation_lod',
        format: 'SOG LOD',
        visible: true,
        transform: {
          translation: [0, 0, 0],
          rotation_degrees: [0, 0, 0],
          scale: [1, 1, 1],
        },
        sections: [],
      },
    ],
    annotations: [
      {
        id: 'ann-dir-1',
        layerId: 'layer-1',
        layerIndex: 0,
        layerName: 'substation_lod',
        point: [1, 2, 3],
        title: '主变视频点',
        content: '含本地视频附件',
        showTitle: true,
        showCoords: false,
        showContent: true,
        showMedia: true,
        visible: true,
        color: '#057894',
        media: [
          {
            id: 'med-video-1',
            kind: 'video',
            sourceType: 'local-handle',
            name: 'inspection.mp4',
            mimeType: 'video/mp4',
          },
        ],
      },
    ],
  };

  const parsed = parseSceneConfig(serializeSceneConfig(scene));
  assert.equal(parsed.layers[0].kind, 'directory');
  assert.equal(parsed.layers[0].layerId, 'layer-1');
  assert.equal(parsed.annotations?.length, 1);
  assert.equal(parsed.annotations?.[0].media?.[0].kind, 'video');
  assert.equal(parsed.annotations?.[0].media?.[0].sourceType, 'local-handle');
  assert.equal(parsed.annotations?.[0].media?.[0].name, 'inspection.mp4');
});
