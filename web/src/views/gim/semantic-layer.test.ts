import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import * as pc from 'playcanvas';
import {
  buildDiagonalObb,
  buildSemanticTree,
  buildThreePointBaseObb,
  exportDocument57Xml,
  exportSemanticLedgerJson,
  obbToTransform,
  obbWireframeLines,
  parseSemanticDataset,
  pickSemanticEntityByRay,
  pickSemanticSubVolumeByRay,
  transformToObb,
  type SemanticEntity,
  type SemanticLedgerEntry,
} from './semantic-layer.ts';
import {
  buildScopedExportPayload,
  exportSemanticCsv,
  exportSemanticXlsxBytes,
  parseReviewXlsxImport,
} from './semantic-export.ts';

function makeEntity(overrides: Partial<SemanticEntity> = {}): SemanticEntity {
  return {
    label_id: 1,
    entity_id: '220kV间隔1/主变/高压套管',
    level: 'component',
    area_name: '220kV系统',
    bay_name: '出线间隔01',
    main_device_name: '220kV组合电器',
    component_name: 'A相断路器',
    device_type: '3',
    device_type_name: '组合电器',
    status: 'confirmed',
    gaussian_count: 18500,
    obbs: [
      {
        type: 'box',
        action: 'keep',
        center: [10, 0, 2],
        size: [2, 2, 4],
        rotation: [1, 0, 0, 0],
      },
    ],
    virtual_inspection_points: ['SF6密度继电器读数'],
    ...overrides,
  };
}

test('generates 12 edges (24 endpoints) for an OBB wireframe', () => {
  const lines = obbWireframeLines(makeEntity().obbs[0]);
  assert.equal(lines.length, 24);
});

test('picks closest rotated OBB and prefers smaller component on near-tie', () => {
  const angle = Math.PI / 4;
  const big = makeEntity({
    label_id: 1,
    obbs: [{ center: [10, 0, 0], size: [6, 6, 6], rotation: [Math.cos(angle / 2), 0, 0, Math.sin(angle / 2)] }],
  });
  const small = makeEntity({
    label_id: 2,
    component_name: '套管',
    obbs: [{ center: [10, 0, 0], size: [1, 1, 1], rotation: [1, 0, 0, 0] }],
  });
  const hitBig = pickSemanticEntityByRay(new pc.Ray(new pc.Vec3(0, 0, 0), new pc.Vec3(1, 0, 0)), [big, small]);
  assert.equal(hitBig?.entity.label_id, 1);

  const hitSmall = pickSemanticEntityByRay(new pc.Ray(new pc.Vec3(9.4, 0, 0), new pc.Vec3(1, 0, 0)), [big, small]);
  assert.equal(hitSmall?.entity.label_id, 2);

  const miss = pickSemanticEntityByRay(new pc.Ray(new pc.Vec3(0, 30, 0), new pc.Vec3(1, 0, 0)), [big, small]);
  assert.equal(miss, undefined);
});

test('picks drawn sub-volume by ray and prefers smaller box on near-tie', () => {
  const parent = makeEntity({ label_id: 10, component_name: '断路器_2#12' });
  const subLarge: import("./semantic-layer").SemanticSubVolume = {
    name: '汇控柜面板指示',
    obb: { center: [10, 0, 2], size: [1.2, 1.2, 1.2], rotation: [1, 0, 0, 0] as [number, number, number, number] },
  };
  const subGauge: import("./semantic-layer").SemanticSubVolume = {
    name: 'SF6密度继电器读数',
    obb: { center: [9.5, 0, 2], size: [0.3, 0.3, 0.3], rotation: [1, 0, 0, 0] as [number, number, number, number] },
  };
  const targets = [
    { entity: parent, subVolume: subLarge },
    { entity: parent, subVolume: subGauge },
  ];

  const hit = pickSemanticSubVolumeByRay(new pc.Ray(new pc.Vec3(0, 0, 2), new pc.Vec3(1, 0, 0)), targets);
  assert.equal(hit?.entity.label_id, 10);
  assert.equal(hit?.subVolume.name, 'SF6密度继电器读数');

  const miss = pickSemanticSubVolumeByRay(new pc.Ray(new pc.Vec3(0, 20, 2), new pc.Vec3(1, 0, 0)), targets);
  assert.equal(miss, undefined);
});

test('builds 4-level Document 57 tree and exports valid XML & ledger JSON', () => {
  const ds = parseSemanticDataset({
    entities: [
      makeEntity({ label_id: 1, component_name: '本体' }),
      makeEntity({ label_id: 2, component_name: '高压套管', status: 'needs_review' }),
    ],
  }, 'ruian_220kv.json');

  const ledger: Record<number, SemanticLedgerEntry> = {
    1: {
      ledgerCode: 'PMS-220-001',
      ledgerName: '220kV瑞安线2512间隔',
      voltageLevel: '220kV',
      inspectionNote: '正面朝南',
      reviewStatus: 'confirmed' as const,
      subVolumes: {
        油位表读数: {
          name: '油位表读数',
          obb: { center: [10.2, 0.1, 2.5], size: [0.3, 0.3, 0.3], rotation: [1, 0, 0, 0] },
        },
      },
    },
  };
  const tree = buildSemanticTree(ds.entities, ledger);
  assert.equal(tree.length, 1);
  assert.equal(tree[0].kind, 'area');
  assert.equal(tree[0].children[0].kind, 'bay');
  assert.equal(tree[0].children[0].children[0].children.length, 2);
  assert.equal(tree[0].reviewPendingCount, 1);

  const xml = exportDocument57Xml(ds, ledger);
  assert.ok(xml.includes('<Device_Model>'));
  assert.ok(xml.includes('main_device_id="PMS-220-001"'));
  assert.ok(xml.includes('main_device_name="220kV瑞安线2512间隔"'));
  assert.ok(xml.includes('device_name="220kV瑞安线2512间隔-油位表读数"'));
  assert.ok(xml.includes('device_type="3"'));

  const parsedJson = JSON.parse(exportSemanticLedgerJson(ds, ledger));
  assert.equal(parsedJson.entities[0].ledger.ledgerCode, 'PMS-220-001');
});

test('rejects invalid semantic dataset payloads and loads real Ruian 220kV JSON if present', () => {
  assert.throws(() => parseSemanticDataset(null));
  assert.throws(() => parseSemanticDataset({ entities: [] }));

  const realPath = path.resolve(process.cwd(), 'output/ruian_220kv_semantic/ruian_220kv_semantic.json');
  if (fs.existsSync(realPath)) {
    const ds = parseSemanticDataset(JSON.parse(fs.readFileSync(realPath, 'utf-8')), 'ruian_220kv_semantic.json');
    assert.ok(ds.entities.length > 400);
    const tree = buildSemanticTree(ds.entities);
    assert.ok(tree.length >= 1);
  }
});

test('exports 4 scoped formats, guards CSV formula injection, and round-trips XLSX review import', () => {
  const ds = parseSemanticDataset({
    entities: [
      makeEntity({ label_id: 1, entity_id: '间隔1/主变/本体', bay_name: '间隔1', component_name: '本体' }),
      makeEntity({ label_id: 2, entity_id: '间隔2/避雷器/A相', bay_name: '间隔2', component_name: 'A相' }),
    ],
  }, 'test_station.json');

  const ledger: Record<number, SemanticLedgerEntry> = {
    1: {
      ledgerCode: '00123456',
      ledgerName: '=cmd|test',
      voltageLevel: '220kV',
      inspectionNote: '核对无误',
      reviewStatus: 'confirmed',
    },
  };

  // CSV formula injection guard
  const csv = exportSemanticCsv(ds.entities, ledger);
  assert.ok(csv.startsWith('\uFEFF'));
  assert.ok(csv.includes("'=cmd|test"));

  // Scoped export count
  const scopedBay = buildScopedExportPayload(ds, ledger, 'bay', 'json', '间隔1', undefined);
  assert.equal(scopedBay.count, 1);
  const scopedSel = buildScopedExportPayload(ds, ledger, 'selected', 'xml', '间隔1', 2);
  assert.equal(scopedSel.count, 1);

  // XLSX export & round-trip import
  const xlsxBytes = exportSemanticXlsxBytes(ds.entities, ledger);
  assert.ok(xlsxBytes.length > 500);
  const imported = parseReviewXlsxImport(xlsxBytes, ds, {});
  assert.equal(imported.errors.length, 0);
  assert.equal(imported.updatedCount, 2);
  assert.equal(imported.nextLedger[1].ledgerCode, '00123456');
  assert.equal(imported.nextLedger[1].reviewStatus, 'confirmed');
});

test('builds diagonal and 3-point rotated OBBs and round-trips with TransformParameters', () => {
  const diag = buildDiagonalObb([1, 2, 3], [2.5, 4, 3.8]);
  assert.deepEqual(diag.center, [1.75, 3, 3.4]);
  assert.deepEqual(diag.size, [1.5, 2, 0.8]);

  // 45-degree yaw base: p1=(0,0,1), p2=(1,1,1), p3=(0,2,1), extrude height=-0.6
  const rot = buildThreePointBaseObb([0, 0, 1], [1, 1, 1], [0, 2, 1], -0.6);
  assert.ok(Math.abs(rot.size[0] - Math.SQRT2) < 1e-3);
  assert.ok(Math.abs(rot.size[1] - Math.SQRT2) < 1e-3);
  assert.ok(Math.abs(rot.size[2] - 0.6) < 1e-3);
  assert.ok(Math.abs(rot.center[2] - 0.7) < 1e-3);

  const tf = obbToTransform(rot);
  const back = transformToObb(tf);
  assert.ok(Math.abs(back.center[0] - rot.center[0]) < 1e-3);
  assert.ok(Math.abs(back.size[0] - rot.size[0]) < 1e-3);
  assert.ok(Math.abs(Math.abs(back.rotation[3]) - Math.abs(rot.rotation[3])) < 1e-3);

  // Sub-volumes appear as child nodes in semantic tree and disappear when deleted
  const ent = makeEntity({ label_id: 7, main_device_name: '204kV避雷器', component_name: 'A本体' });
  const ledgerWithSub: Record<number, SemanticLedgerEntry> = {
    7: {
      ledgerCode: '',
      ledgerName: '',
      voltageLevel: '220kV',
      inspectionNote: '',
      reviewStatus: 'pending',
      subVolumes: {
        '接地引下线': { name: '接地引下线', obb: diag },
      },
    },
  };
  const treeAdded = buildSemanticTree([ent], ledgerWithSub);
  const compNode = treeAdded[0].children[0].children[0].children[0];
  assert.equal(compNode.children.length, 1);
  assert.equal(compNode.children[0].kind, 'sub_volume');
  assert.equal(compNode.children[0].label, '接地引下线');

  const treeDeleted = buildSemanticTree([ent], {
    7: { ...ledgerWithSub[7], subVolumes: {} },
  });
  assert.equal(treeDeleted[0].children[0].children[0].children[0].children.length, 0);
});
