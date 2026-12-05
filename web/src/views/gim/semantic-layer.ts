import * as pc from 'playcanvas';

export interface SemanticObb {
  type?: 'box';
  action?: 'keep' | 'remove';
  center: [number, number, number];
  size: [number, number, number];
  /** Normalized quaternion in [w, qx, qy, qz] order (matching service/gaussian_editor_rules.py). */
  rotation: [number, number, number, number];
  aabb_min?: [number, number, number];
  aabb_max?: [number, number, number];
}

export interface SemanticEntity {
  label_id: number;
  entity_id: string;
  level: 'main_device' | 'component' | string;
  area_name: string;
  bay_name: string;
  main_device_name: string;
  component_name: string;
  device_type: string;
  device_type_name: string;
  priority?: number;
  status: 'confirmed' | 'needs_review' | string;
  obbs: SemanticObb[];
  virtual_inspection_points?: string[];
  gaussian_count?: number;
}

export interface SemanticSubVolume {
  name: string;
  obb: SemanticObb;
}

export interface SemanticLedgerEntry {
  ledgerCode: string;
  ledgerName: string;
  voltageLevel: string;
  inspectionNote: string;
  reviewStatus: 'pending' | 'confirmed' | 'needs_review';
  subVolumes?: Record<string, SemanticSubVolume>;
}

export interface SemanticDataset {
  id: string;
  name: string;
  algorithm_version?: string;
  source_ply?: { path?: string; vertex_count?: number; sha256?: string };
  summary?: {
    total_gaussians?: number;
    labeled_gaussians?: number;
    ambiguous_gaussians?: number;
    unknown_gaussians?: number;
    entity_count?: number;
    matched_entity_count?: number;
  };
  entities: SemanticEntity[];
}

export interface SemanticTreeNode {
  key: string;
  kind: 'area' | 'bay' | 'main_device' | 'component' | 'sub_volume';
  label: string;
  entity?: SemanticEntity;
  subVolumeName?: string;
  children: SemanticTreeNode[];
  entityIds: number[];
  gaussianCount: number;
  reviewPendingCount: number;
}

export type SemanticHighlightMode = 'highlight' | 'isolate' | 'none';

export function obbMatrix(obb: SemanticObb): pc.Mat4 {
  const [w, qx, qy, qz] = obb.rotation;
  const quat = new pc.Quat(qx, qy, qz, w);
  quat.normalize();
  return new pc.Mat4().setTRS(
    new pc.Vec3(obb.center[0], obb.center[1], obb.center[2]),
    quat,
    new pc.Vec3(obb.size[0], obb.size[1], obb.size[2]),
  );
}

export function obbInverseMatrix(obb: SemanticObb): pc.Mat4 {
  return obbMatrix(obb).invert();
}

export function obbWireframeLines(obb: SemanticObb): pc.Vec3[] {
  const matrix = obbMatrix(obb);
  const corners = Array.from({ length: 8 }, (_, i) => {
    const p = new pc.Vec3((i & 1) - 0.5, ((i >> 1) & 1) - 0.5, ((i >> 2) & 1) - 0.5);
    return matrix.transformPoint(p);
  });
  const lines: pc.Vec3[] = [];
  for (let i = 0; i < 8; i++) {
    for (const bit of [1, 2, 4]) {
      if (!(i & bit)) {
        lines.push(corners[i], corners[i | bit]);
      }
    }
  }
  return lines;
}

export function obbsBounds(obbs: SemanticObb[]): { min: [number, number, number]; max: [number, number, number] } | undefined {
  if (!obbs.length) return undefined;
  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (const obb of obbs) {
    const lines = obbWireframeLines(obb);
    for (const pt of lines) {
      if (pt.x < minX) minX = pt.x;
      if (pt.y < minY) minY = pt.y;
      if (pt.z < minZ) minZ = pt.z;
      if (pt.x > maxX) maxX = pt.x;
      if (pt.y > maxY) maxY = pt.y;
      if (pt.z > maxZ) maxZ = pt.z;
    }
  }
  if (!Number.isFinite(minX)) return undefined;
  return { min: [minX, minY, minZ], max: [maxX, maxY, maxZ] };
}

function intersectUnitBoxRay(localOrigin: pc.Vec3, localDir: pc.Vec3): number | undefined {
  let tMin = -Infinity;
  let tMax = Infinity;
  const orig = [localOrigin.x, localOrigin.y, localOrigin.z];
  const dir = [localDir.x, localDir.y, localDir.z];
  for (let axis = 0; axis < 3; axis++) {
    if (Math.abs(dir[axis]) < 1e-8) {
      if (orig[axis] < -0.5 || orig[axis] > 0.5) return undefined;
    } else {
      let t1 = (-0.5 - orig[axis]) / dir[axis];
      let t2 = (0.5 - orig[axis]) / dir[axis];
      if (t1 > t2) {
        const tmp = t1;
        t1 = t2;
        t2 = tmp;
      }
      if (t1 > tMin) tMin = t1;
      if (t2 < tMax) tMax = t2;
      if (tMin > tMax) return undefined;
    }
  }
  if (tMax < 0) return undefined;
  return tMin >= 0 ? tMin : tMax;
}

/** Pick closest semantic entity hit by a world ray; prefers smaller components on near-ties. */
export function pickSemanticEntityByRay(
  ray: pc.Ray,
  entities: SemanticEntity[],
): { entity: SemanticEntity; distance: number } | undefined {
  const dir = ray.direction.clone().normalize();
  const inv = new pc.Mat4();
  const localOrigin = new pc.Vec3();
  const localDir = new pc.Vec3();
  const hitLocal = new pc.Vec3();
  const hitWorld = new pc.Vec3();

  let best: { entity: SemanticEntity; distance: number; volume: number } | undefined;

  for (const entity of entities) {
    for (const obb of entity.obbs) {
      const mat = obbMatrix(obb);
      inv.copy(mat).invert();
      inv.transformPoint(ray.origin, localOrigin);
      inv.transformVector(dir, localDir);
      const t = intersectUnitBoxRay(localOrigin, localDir);
      if (t === undefined) continue;
      hitLocal.copy(localDir).mulScalar(t).add(localOrigin);
      mat.transformPoint(hitLocal, hitWorld);
      const dist = hitWorld.distance(ray.origin);
      const volume = Math.max(1e-6, obb.size[0] * obb.size[1] * obb.size[2]);
      if (
        !best
        || dist < best.distance - 0.15
        || (Math.abs(dist - best.distance) <= 0.15 && volume < best.volume)
      ) {
        best = { entity, distance: dist, volume };
      }
    }
  }
  return best ? { entity: best.entity, distance: best.distance } : undefined;
}

export interface SemanticSubVolumeTarget {
  entity: SemanticEntity;
  subVolume: SemanticSubVolume;
}

/** Pick closest semantic sub-volume hit by a world ray; prefers smaller boxes on near-ties. */
export function pickSemanticSubVolumeByRay(
  ray: pc.Ray,
  targets: SemanticSubVolumeTarget[],
): { entity: SemanticEntity; subVolume: SemanticSubVolume; distance: number } | undefined {
  if (!targets.length) return undefined;
  const dir = ray.direction.clone().normalize();
  const inv = new pc.Mat4();
  const localOrigin = new pc.Vec3();
  const localDir = new pc.Vec3();
  const hitLocal = new pc.Vec3();
  const hitWorld = new pc.Vec3();

  let best: { entity: SemanticEntity; subVolume: SemanticSubVolume; distance: number; volume: number } | undefined;

  for (const target of targets) {
    const obb = target.subVolume.obb;
    const mat = obbMatrix(obb);
    inv.copy(mat).invert();
    inv.transformPoint(ray.origin, localOrigin);
    inv.transformVector(dir, localDir);
    const t = intersectUnitBoxRay(localOrigin, localDir);
    if (t === undefined) continue;
    hitLocal.copy(localDir).mulScalar(t).add(localOrigin);
    mat.transformPoint(hitLocal, hitWorld);
    const dist = hitWorld.distance(ray.origin);
    const volume = Math.max(1e-6, obb.size[0] * obb.size[1] * obb.size[2]);
    if (
      !best
      || dist < best.distance - 0.15
      || (Math.abs(dist - best.distance) <= 0.15 && volume < best.volume)
    ) {
      best = { entity: target.entity, subVolume: target.subVolume, distance: dist, volume };
    }
  }
  return best ? { entity: best.entity, subVolume: best.subVolume, distance: best.distance } : undefined;
}

export function parseSemanticDataset(raw: unknown, fileName = '语义单体图层.json'): SemanticDataset {
  if (!raw || typeof raw !== 'object') throw new Error('语义单体 JSON 格式无效');
  const obj = raw as Record<string, unknown>;
  if (!Array.isArray(obj.entities)) throw new Error('语义单体 JSON 缺少 entities 数组');
  const entities: SemanticEntity[] = [];
  for (const item of obj.entities) {
    if (!item || typeof item !== 'object') continue;
    const e = item as Record<string, unknown>;
    const obbsRaw = Array.isArray(e.obbs) ? e.obbs : [];
    const obbs: SemanticObb[] = [];
    for (const o of obbsRaw) {
      if (!o || typeof o !== 'object') continue;
      const b = o as Record<string, unknown>;
      if (
        Array.isArray(b.center) && b.center.length === 3
        && Array.isArray(b.size) && b.size.length === 3
        && Array.isArray(b.rotation) && b.rotation.length === 4
      ) {
        obbs.push({
          type: 'box',
          action: 'keep',
          center: [Number(b.center[0]), Number(b.center[1]), Number(b.center[2])],
          size: [Number(b.size[0]), Number(b.size[1]), Number(b.size[2])],
          rotation: [Number(b.rotation[0]), Number(b.rotation[1]), Number(b.rotation[2]), Number(b.rotation[3])],
          aabb_min: Array.isArray(b.aabb_min) && b.aabb_min.length === 3
            ? [Number(b.aabb_min[0]), Number(b.aabb_min[1]), Number(b.aabb_min[2])]
            : undefined,
          aabb_max: Array.isArray(b.aabb_max) && b.aabb_max.length === 3
            ? [Number(b.aabb_max[0]), Number(b.aabb_max[1]), Number(b.aabb_max[2])]
            : undefined,
        });
      }
    }
    if (!obbs.length) continue;
    entities.push({
      label_id: Number(e.label_id ?? entities.length + 1),
      entity_id: String(e.entity_id ?? `entity-${entities.length + 1}`),
      level: String(e.level ?? 'main_device'),
      area_name: String(e.area_name ?? '默认区域'),
      bay_name: String(e.bay_name ?? '默认间隔'),
      main_device_name: String(e.main_device_name ?? '未命名设备'),
      component_name: String(e.component_name ?? ''),
      device_type: String(e.device_type ?? '0'),
      device_type_name: String(e.device_type_name ?? '未分类设备'),
      priority: typeof e.priority === 'number' ? e.priority : undefined,
      status: String(e.status ?? 'confirmed'),
      obbs,
      virtual_inspection_points: Array.isArray(e.virtual_inspection_points)
        ? e.virtual_inspection_points.map(String)
        : [],
      gaussian_count: typeof e.gaussian_count === 'number' ? e.gaussian_count : undefined,
    });
  }
  if (!entities.length) throw new Error('语义单体 JSON 中没有有效的 OBB 实体');
  const cleanName = fileName.replace(/\.json$/i, '');
  return {
    id: `semantic:${cleanName}:${entities.length}`,
    name: cleanName,
    algorithm_version: typeof obj.algorithm_version === 'string' ? obj.algorithm_version : undefined,
    source_ply: obj.source_ply && typeof obj.source_ply === 'object' ? (obj.source_ply as SemanticDataset['source_ply']) : undefined,
    summary: obj.summary && typeof obj.summary === 'object' ? (obj.summary as SemanticDataset['summary']) : undefined,
    entities,
  };
}

/** Build 57-doc 4-level tree: Area -> Bay -> Main Device -> Component. */
export function buildSemanticTree(
  entities: SemanticEntity[],
  ledgerMap: Record<number, SemanticLedgerEntry> = {},
): SemanticTreeNode[] {
  const areaMap = new Map<string, Map<string, Map<string, SemanticEntity[]>>>();
  for (const ent of entities) {
    const area = ent.area_name || '默认区域';
    const bay = ent.bay_name || '默认间隔';
    const mainDev = ent.main_device_name || '未命名设备';
    let bays = areaMap.get(area);
    if (!bays) { bays = new Map(); areaMap.set(area, bays); }
    let devs = bays.get(bay);
    if (!devs) { devs = new Map(); bays.set(bay, devs); }
    let list = devs.get(mainDev);
    if (!list) { list = []; devs.set(mainDev, list); }
    list.push(ent);
  }

  const isPending = (ent: SemanticEntity) => {
    const entry = ledgerMap[ent.label_id];
    if (entry) return entry.reviewStatus !== 'confirmed';
    return ent.status === 'needs_review';
  };

  const buildSubVolumeChildren = (ent: SemanticEntity): SemanticTreeNode[] => {
    const subs = ledgerMap[ent.label_id]?.subVolumes;
    if (!subs) return [];
    return Object.values(subs).map(sub => ({
      key: `sub:${ent.label_id}:${sub.name}`,
      kind: 'sub_volume' as const,
      label: sub.name,
      entity: ent,
      subVolumeName: sub.name,
      children: [],
      entityIds: [ent.label_id],
      gaussianCount: 0,
      reviewPendingCount: 0,
    }));
  };

  const areas: SemanticTreeNode[] = [];
  for (const [areaName, bays] of [...areaMap.entries()].sort((a, b) => a[0].localeCompare(b[0], 'zh-CN', { numeric: true }))) {
    const areaNode: SemanticTreeNode = {
      key: `area:${areaName}`,
      kind: 'area',
      label: areaName,
      children: [],
      entityIds: [],
      gaussianCount: 0,
      reviewPendingCount: 0,
    };
    for (const [bayName, devs] of [...bays.entries()].sort((a, b) => a[0].localeCompare(b[0], 'zh-CN', { numeric: true }))) {
      const bayNode: SemanticTreeNode = {
        key: `bay:${areaName}/${bayName}`,
        kind: 'bay',
        label: bayName,
        children: [],
        entityIds: [],
        gaussianCount: 0,
        reviewPendingCount: 0,
      };
      for (const [devName, list] of [...devs.entries()].sort((a, b) => a[0].localeCompare(b[0], 'zh-CN', { numeric: true }))) {
        if (list.length === 1 && !list[0].component_name) {
          const single = list[0];
          const gCount = single.gaussian_count ?? 0;
          const pending = isPending(single) ? 1 : 0;
          const devNode: SemanticTreeNode = {
            key: `entity:${single.label_id}`,
            kind: 'main_device',
            label: ledgerMap[single.label_id]?.ledgerName || devName,
            entity: single,
            children: buildSubVolumeChildren(single),
            entityIds: [single.label_id],
            gaussianCount: gCount,
            reviewPendingCount: pending,
          };
          bayNode.children.push(devNode);
          bayNode.entityIds.push(single.label_id);
          bayNode.gaussianCount += gCount;
          bayNode.reviewPendingCount += pending;
        } else {
          const devNode: SemanticTreeNode = {
            key: `main:${areaName}/${bayName}/${devName}`,
            kind: 'main_device',
            label: devName,
            children: [],
            entityIds: [],
            gaussianCount: 0,
            reviewPendingCount: 0,
          };
          for (const comp of list) {
            const gCount = comp.gaussian_count ?? 0;
            const pending = isPending(comp) ? 1 : 0;
            const compNode: SemanticTreeNode = {
              key: `entity:${comp.label_id}`,
              kind: 'component',
              label: ledgerMap[comp.label_id]?.ledgerName || comp.component_name || comp.main_device_name,
              entity: comp,
              children: buildSubVolumeChildren(comp),
              entityIds: [comp.label_id],
              gaussianCount: gCount,
              reviewPendingCount: pending,
            };
            devNode.children.push(compNode);
            devNode.entityIds.push(comp.label_id);
            devNode.gaussianCount += gCount;
            devNode.reviewPendingCount += pending;
          }
          bayNode.children.push(devNode);
          bayNode.entityIds.push(...devNode.entityIds);
          bayNode.gaussianCount += devNode.gaussianCount;
          bayNode.reviewPendingCount += devNode.reviewPendingCount;
        }
      }
      areaNode.children.push(bayNode);
      areaNode.entityIds.push(...bayNode.entityIds);
      areaNode.gaussianCount += bayNode.gaussianCount;
      areaNode.reviewPendingCount += bayNode.reviewPendingCount;
    }
    areas.push(areaNode);
  }
  return areas;
}

const LEDGER_STORAGE_PREFIX = 'gim-semantic-ledger-v1:';

export function loadSemanticLedger(datasetId: string): Record<number, SemanticLedgerEntry> {
  try {
    const raw = localStorage.getItem(LEDGER_STORAGE_PREFIX + datasetId);
    if (!raw) return {};
    const parsed = JSON.parse(raw) as Record<string, SemanticLedgerEntry>;
    const out: Record<number, SemanticLedgerEntry> = {};
    for (const [k, v] of Object.entries(parsed)) {
      const num = Number(k);
      if (Number.isFinite(num) && v && typeof v === 'object') {
        out[num] = {
          ledgerCode: String(v.ledgerCode ?? ''),
          ledgerName: String(v.ledgerName ?? ''),
          voltageLevel: String(v.voltageLevel ?? ''),
          inspectionNote: String(v.inspectionNote ?? ''),
          reviewStatus: v.reviewStatus === 'confirmed' || v.reviewStatus === 'needs_review' ? v.reviewStatus : 'pending',
          subVolumes: v.subVolumes && typeof v.subVolumes === 'object' ? v.subVolumes : undefined,
        };
      }
    }
    return out;
  } catch {
    return {};
  }
}

export function saveSemanticLedger(datasetId: string, ledger: Record<number, SemanticLedgerEntry>): void {
  try {
    localStorage.setItem(LEDGER_STORAGE_PREFIX + datasetId, JSON.stringify(ledger));
  } catch {
    // Ignore storage quota errors
  }
}

function escapeXml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/"/g, '&quot;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

/** Export Document 57 Appendix A compatible <Device_Model> XML with ledger bindings and OBB metadata. */
export function exportDocument57Xml(
  dataset: SemanticDataset,
  ledger: Record<number, SemanticLedgerEntry>,
): string {
  const lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<Device_Model>'];
  for (const ent of dataset.entities) {
    const led = ledger[ent.label_id];
    const mainName = led?.ledgerName || ent.main_device_name;
    const ledgerCode = led?.ledgerCode || '';
    const obb = ent.obbs[0];
    const infoObj = {
      ledger_code: ledgerCode,
      voltage_level: led?.voltageLevel || '',
      review_status: led?.reviewStatus || ent.status,
      inspection_note: led?.inspectionNote || '',
      obb_center: obb ? obb.center.map(v => Number(v.toFixed(4))) : [],
      obb_size: obb ? obb.size.map(v => Number(v.toFixed(4))) : [],
      obb_count: ent.obbs.length,
    };
    lines.push(
      `  <Item`
      + ` area_id="${escapeXml(ent.area_name)}"`
      + ` area_name="${escapeXml(ent.area_name)}"`
      + ` bay_id="${escapeXml(ent.bay_name)}"`
      + ` bay_name="${escapeXml(ent.bay_name)}"`
      + ` main_device_id="${escapeXml(ledgerCode || `MD_${ent.label_id}`)}"`
      + ` main_device_name="${escapeXml(mainName)}"`
      + ` component_id="${escapeXml(`CP_${ent.label_id}`)}"`
      + ` component_name="${escapeXml(ent.component_name || mainName)}"`
      + ` device_id="${escapeXml(`PT_${ent.label_id}`)}"`
      + ` device_name="${escapeXml(ent.component_name ? `${mainName}-${ent.component_name}` : mainName)}"`
      + ` device_type="${escapeXml(ent.device_type)}"`
      + ` device_info="${escapeXml(JSON.stringify(infoObj))}"`
      + ` />`,
    );
    if (led?.subVolumes) {
      let subIdx = 1;
      for (const sub of Object.values(led.subVolumes)) {
        const subInfo = {
          ledger_code: ledgerCode,
          parent_entity_id: ent.entity_id,
          source: 'manual_sub_volume',
          obb_center: sub.obb.center.map(v => Number(v.toFixed(4))),
          obb_size: sub.obb.size.map(v => Number(v.toFixed(4))),
        };
        lines.push(
          `  <Item`
          + ` area_id="${escapeXml(ent.area_name)}"`
          + ` area_name="${escapeXml(ent.area_name)}"`
          + ` bay_id="${escapeXml(ent.bay_name)}"`
          + ` bay_name="${escapeXml(ent.bay_name)}"`
          + ` main_device_id="${escapeXml(ledgerCode || `MD_${ent.label_id}`)}"`
          + ` main_device_name="${escapeXml(mainName)}"`
          + ` component_id="${escapeXml(`CP_${ent.label_id}`)}"`
          + ` component_name="${escapeXml(ent.component_name || mainName)}"`
          + ` device_id="${escapeXml(`PT_${ent.label_id}_SUB_${subIdx}`)}"`
          + ` device_name="${escapeXml(`${mainName}-${sub.name}`)}"`
          + ` device_type="${escapeXml(ent.device_type)}"`
          + ` device_info="${escapeXml(JSON.stringify(subInfo))}"`
          + ` />`,
        );
        subIdx++;
      }
    }
  }
  lines.push('</Device_Model>');
  return lines.join('\n');
}

export function exportSemanticLedgerJson(
  dataset: SemanticDataset,
  ledger: Record<number, SemanticLedgerEntry>,
): string {
  const payload = {
    ...dataset,
    exported_at: new Date().toISOString(),
    entities: dataset.entities.map(ent => ({
      ...ent,
      ledger: ledger[ent.label_id] ?? {
        ledgerCode: '',
        ledgerName: '',
        voltageLevel: '',
        inspectionNote: '',
        reviewStatus: ent.status === 'needs_review' ? 'needs_review' : 'pending',
      },
    })),
  };
  return JSON.stringify(payload, null, 2);
}

const r4 = (v: number) => Math.round(v * 1e4) / 1e4;

export interface BoxTransformLike {
  translation: [number, number, number];
  rotation_degrees: [number, number, number];
  scale: [number, number, number];
}

export function obbToTransform(obb: SemanticObb): BoxTransformLike {
  const [w, qx, qy, qz] = obb.rotation;
  const quat = new pc.Quat(qx, qy, qz, w).normalize();
  const euler = quat.getEulerAngles(new pc.Vec3());
  return {
    translation: [r4(obb.center[0]), r4(obb.center[1]), r4(obb.center[2])],
    rotation_degrees: [r4(euler.x), r4(euler.y), r4(euler.z)],
    scale: [
      r4(Math.max(0.02, obb.size[0])),
      r4(Math.max(0.02, obb.size[1])),
      r4(Math.max(0.02, obb.size[2])),
    ],
  };
}

export function transformToObb(t: BoxTransformLike): SemanticObb {
  const quat = new pc.Quat().setFromEulerAngles(
    t.rotation_degrees[0],
    t.rotation_degrees[1],
    t.rotation_degrees[2],
  ).normalize();
  return {
    type: 'box',
    action: 'keep',
    center: [r4(t.translation[0]), r4(t.translation[1]), r4(t.translation[2])],
    size: [
      r4(Math.max(0.02, Math.abs(t.scale[0]))),
      r4(Math.max(0.02, Math.abs(t.scale[1]))),
      r4(Math.max(0.02, Math.abs(t.scale[2]))),
    ],
    rotation: [r4(quat.w), r4(quat.x), r4(quat.y), r4(quat.z)],
  };
}

export function buildDiagonalObb(
  p1: [number, number, number],
  p2: [number, number, number],
  minSize = 0.05,
): SemanticObb {
  const dx = Math.abs(p2[0] - p1[0]);
  const dy = Math.abs(p2[1] - p1[1]);
  const dz = Math.abs(p2[2] - p1[2]);
  return {
    type: 'box',
    action: 'keep',
    center: [r4((p1[0] + p2[0]) / 2), r4((p1[1] + p2[1]) / 2), r4((p1[2] + p2[2]) / 2)],
    size: [r4(Math.max(minSize, dx)), r4(Math.max(minSize, dy)), r4(Math.max(minSize, dz))],
    rotation: [1, 0, 0, 0],
  };
}

export function buildThreePointBaseObb(
  p1: [number, number, number],
  p2: [number, number, number],
  p3?: [number, number, number],
  heightSigned?: number,
  minSize = 0.05,
): SemanticObb {
  const vx = p2[0] - p1[0];
  const vy = p2[1] - p1[1];
  const rawLen = Math.hypot(vx, vy);
  const ux = rawLen > 1e-6 ? vx / rawLen : 1;
  const uy = rawLen > 1e-6 ? vy / rawLen : 0;
  // Orthogonal horizontal axis (90 deg CCW in XY plane)
  const wx = -uy;
  const wy = ux;
  const len = Math.max(minSize, rawLen);
  const signedW = p3 ? (p3[0] - p1[0]) * wx + (p3[1] - p1[1]) * wy : minSize;
  const width = Math.max(minSize, Math.abs(signedW));
  const wShift = p3 ? signedW / 2 : 0;
  const rawH = heightSigned ?? minSize;
  const height = Math.max(minSize, Math.abs(rawH));
  const hShift = heightSigned !== undefined ? rawH / 2 : 0;
  const cx = p1[0] + ux * (len / 2) + wx * wShift;
  const cy = p1[1] + uy * (len / 2) + wy * wShift;
  const cz = p1[2] + hShift;
  const yaw = Math.atan2(uy, ux);
  const halfYaw = yaw / 2;
  return {
    type: 'box',
    action: 'keep',
    center: [r4(cx), r4(cy), r4(cz)],
    size: [r4(len), r4(width), r4(height)],
    rotation: [r4(Math.cos(halfYaw)), 0, 0, r4(Math.sin(halfYaw))],
  };
}
