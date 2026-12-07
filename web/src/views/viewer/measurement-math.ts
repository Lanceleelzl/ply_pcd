import earcut from 'earcut';
import type { XYZ } from '../../coordinate-math';
import type { GeoOrigin } from './viewer-origin';

export type MeasurementToolMode = 'distance' | 'area' | 'elevation';
export type MeasurementHitSource = 'gsplat' | 'gim' | 'mesh';

export interface MeasurementVertex {
  layerId: number;
  localPoint: XYZ;
  source: MeasurementHitSource;
  snap?: string;
}

export interface DistanceMeasurement {
  id: string;
  kind: 'distance';
  name?: string;
  visible?: boolean;
  vertices: MeasurementVertex[];
  createdAt: number;
}

export interface AreaMeasurement {
  id: string;
  kind: 'area';
  name?: string;
  visible?: boolean;
  vertices: MeasurementVertex[];
  createdAt: number;
}

export interface ElevationMeasurement {
  id: string;
  kind: 'elevation';
  name?: string;
  visible?: boolean;
  vertex: MeasurementVertex;
  createdAt: number;
}

export type MeasurementRecord = DistanceMeasurement | AreaMeasurement | ElevationMeasurement;

export interface ElevationLayerMeta {
  id: number;
  name: string;
  origin?: GeoOrigin;
  heightDatum?: string;
  visible: boolean;
}

export interface DistanceSegmentMetric {
  start: XYZ;
  end: XYZ;
  midpoint: XYZ;
  spatial: number;
  horizontal: number;
  deltaZ: number;
}

export interface DistanceMetrics {
  segments: DistanceSegmentMetric[];
  totalSpatial: number;
  totalHorizontal: number;
  endToEndDeltaZ: number;
}

export interface AreaMetrics {
  perimeter: number;
  maxDeltaZ: number;
  horizontalArea: number;
  surfaceArea?: number;
  triangles: number[];
  triangulationValid: boolean;
  estimated: boolean;
  maxPlaneDeviation: number;
  labelPoint: XYZ;
  warning?: string;
}

export interface ElevationMetrics {
  kind: 'absolute' | 'scene' | 'local';
  value: number;
  valueLabel: string;
  datumLabel: string;
  deltaZ?: number;
  deltaLabel?: string;
}

function sub(a: XYZ, b: XYZ): XYZ {
  return [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
}

function cross(a: XYZ, b: XYZ): XYZ {
  return [
    a[1] * b[2] - a[2] * b[1],
    a[2] * b[0] - a[0] * b[2],
    a[0] * b[1] - a[1] * b[0],
  ];
}

function dot(a: XYZ, b: XYZ): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

function norm(v: XYZ): number {
  return Math.hypot(v[0], v[1], v[2]);
}

function distance3D(a: XYZ, b: XYZ): number {
  return Math.hypot(b[0] - a[0], b[1] - a[1], b[2] - a[2]);
}

function distance2D(a: XYZ, b: XYZ): number {
  return Math.hypot(b[0] - a[0], b[1] - a[1]);
}

function triangleArea3D(a: XYZ, b: XYZ, c: XYZ): number {
  return 0.5 * norm(cross(sub(b, a), sub(c, a)));
}

export function computeDistanceMetrics(points: XYZ[]): DistanceMetrics {
  const segments: DistanceSegmentMetric[] = [];
  let totalSpatial = 0;
  let totalHorizontal = 0;

  for (let i = 1; i < points.length; i++) {
    const start = points[i - 1];
    const end = points[i];
    const spatial = distance3D(start, end);
    const horizontal = distance2D(start, end);
    const deltaZ = end[2] - start[2];
    totalSpatial += spatial;
    totalHorizontal += horizontal;
    segments.push({
      start,
      end,
      midpoint: [
        (start[0] + end[0]) * 0.5,
        (start[1] + end[1]) * 0.5,
        (start[2] + end[2]) * 0.5,
      ],
      spatial,
      horizontal,
      deltaZ,
    });
  }

  const endToEndDeltaZ = points.length >= 2 ? points[points.length - 1][2] - points[0][2] : 0;
  return { segments, totalSpatial, totalHorizontal, endToEndDeltaZ };
}

function computeXYPolygonArea(points: XYZ[]): number {
  if (points.length < 3) return 0;
  let sum = 0;
  for (let i = 0; i < points.length; i++) {
    const a = points[i];
    const b = points[(i + 1) % points.length];
    sum += a[0] * b[1] - b[0] * a[1];
  }
  return Math.abs(sum) * 0.5;
}

function orient2D(ax: number, ay: number, bx: number, by: number, cx: number, cy: number): number {
  return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
}

function onSegment2D(ax: number, ay: number, bx: number, by: number, px: number, py: number, eps: number): boolean {
  return (
    px >= Math.min(ax, bx) - eps &&
    px <= Math.max(ax, bx) + eps &&
    py >= Math.min(ay, by) - eps &&
    py <= Math.max(ay, by) + eps
  );
}

function segmentsIntersect2D(
  ax: number,
  ay: number,
  bx: number,
  by: number,
  cx: number,
  cy: number,
  dx: number,
  dy: number,
  eps: number,
): boolean {
  const o1 = orient2D(ax, ay, bx, by, cx, cy);
  const o2 = orient2D(ax, ay, bx, by, dx, dy);
  const o3 = orient2D(cx, cy, dx, dy, ax, ay);
  const o4 = orient2D(cx, cy, dx, dy, bx, by);

  if (((o1 > eps && o2 < -eps) || (o1 < -eps && o2 > eps)) && ((o3 > eps && o4 < -eps) || (o3 < -eps && o4 > eps))) {
    return true;
  }
  if (Math.abs(o1) <= eps && onSegment2D(ax, ay, bx, by, cx, cy, eps)) return true;
  if (Math.abs(o2) <= eps && onSegment2D(ax, ay, bx, by, dx, dy, eps)) return true;
  if (Math.abs(o3) <= eps && onSegment2D(cx, cy, dx, dy, ax, ay, eps)) return true;
  if (Math.abs(o4) <= eps && onSegment2D(cx, cy, dx, dy, bx, by, eps)) return true;
  return false;
}

function hasSelfIntersection2D(coords: [number, number][], eps: number): boolean {
  const n = coords.length;
  if (n < 4) return false;
  for (let i = 0; i < n; i++) {
    const a = coords[i];
    const b = coords[(i + 1) % n];
    for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue;
      const c = coords[j];
      const d = coords[(j + 1) % n];
      if (segmentsIntersect2D(a[0], a[1], b[0], b[1], c[0], c[1], d[0], d[1], eps)) {
        return true;
      }
    }
  }
  return false;
}

function averagePoint(points: XYZ[]): XYZ {
  if (!points.length) return [0, 0, 0];
  let x = 0;
  let y = 0;
  let z = 0;
  for (const p of points) {
    x += p[0];
    y += p[1];
    z += p[2];
  }
  const inv = 1 / points.length;
  return [x * inv, y * inv, z * inv];
}

function newellNormal(points: XYZ[]): XYZ {
  let nx = 0;
  let ny = 0;
  let nz = 0;
  for (let i = 0; i < points.length; i++) {
    const a = points[i];
    const b = points[(i + 1) % points.length];
    nx += (a[1] - b[1]) * (a[2] + b[2]);
    ny += (a[2] - b[2]) * (a[0] + b[0]);
    nz += (a[0] - b[0]) * (a[1] + b[1]);
  }
  return [nx, ny, nz];
}

export function computeAreaMetrics(points: XYZ[]): AreaMetrics {
  const n = points.length;
  if (n === 0) {
    return {
      perimeter: 0,
      maxDeltaZ: 0,
      horizontalArea: 0,
      triangles: [],
      triangulationValid: false,
      estimated: false,
      maxPlaneDeviation: 0,
      labelPoint: [0, 0, 0],
    };
  }

  let perimeter = 0;
  for (let i = 0; i < n; i++) {
    if (n < 2) break;
    if (n === 2 && i === 1) break;
    perimeter += distance3D(points[i], points[(i + 1) % n]);
  }

  let minX = Infinity, minY = Infinity, minZ = Infinity;
  let maxX = -Infinity, maxY = -Infinity, maxZ = -Infinity;
  for (const p of points) {
    if (p[0] < minX) minX = p[0];
    if (p[1] < minY) minY = p[1];
    if (p[2] < minZ) minZ = p[2];
    if (p[0] > maxX) maxX = p[0];
    if (p[1] > maxY) maxY = p[1];
    if (p[2] > maxZ) maxZ = p[2];
  }
  const maxDeltaZ = n >= 2 ? maxZ - minZ : 0;

  const centroid = averagePoint(points);
  if (n < 3) {
    return {
      perimeter,
      maxDeltaZ,
      horizontalArea: 0,
      triangles: [],
      triangulationValid: false,
      estimated: false,
      maxPlaneDeviation: 0,
      labelPoint: centroid,
    };
  }

  const horizontalArea = computeXYPolygonArea(points);

  const bboxDiag = Math.hypot(maxX - minX, maxY - minY, maxZ - minZ);
  const eps = Math.max(1e-7, bboxDiag * 1e-6);

  // Check duplicate consecutive vertices
  for (let i = 0; i < n; i++) {
    if (distance3D(points[i], points[(i + 1) % n]) <= eps) {
      return {
        perimeter,
        maxDeltaZ,
        horizontalArea,
        triangles: [],
        triangulationValid: false,
        estimated: false,
        maxPlaneDeviation: 0,
        labelPoint: centroid,
        warning: '存在重复顶点，请调整边界',
      };
    }
  }

  const rawNormal = newellNormal(points);
  let normalLen = norm(rawNormal);
  let normal: XYZ;
  if (normalLen <= eps * eps) {
    // Fallback: try first non-collinear triple
    let found: XYZ | undefined;
    for (let i = 1; i < n - 1 && !found; i++) {
      const c = cross(sub(points[i], points[0]), sub(points[i + 1], points[0]));
      const cl = norm(c);
      if (cl > eps * eps) {
        found = [c[0] / cl, c[1] / cl, c[2] / cl];
      }
    }
    if (!found) {
      return {
        perimeter,
        maxDeltaZ,
        horizontalArea,
        triangles: [],
        triangulationValid: false,
        estimated: false,
        maxPlaneDeviation: 0,
        labelPoint: centroid,
        warning: '顶点近共线或退化，无法生成面片',
      };
    }
    normal = found;
  } else {
    normal = [rawNormal[0] / normalLen, rawNormal[1] / normalLen, rawNormal[2] / normalLen];
  }

  // Orthonormal basis (u, v) on fitted plane
  const refAxis: XYZ = Math.abs(normal[2]) < 0.9 ? [0, 0, 1] : [1, 0, 0];
  const rawU = cross(refAxis, normal);
  const uLen = norm(rawU);
  const u: XYZ = [rawU[0] / uLen, rawU[1] / uLen, rawU[2] / uLen];
  const v: XYZ = cross(normal, u);

  const projected: [number, number][] = [];
  const flat2d: number[] = [];
  let maxPlaneDeviation = 0;
  for (const p of points) {
    const rel = sub(p, centroid);
    const pu = dot(rel, u);
    const pv = dot(rel, v);
    const dev = Math.abs(dot(rel, normal));
    if (dev > maxPlaneDeviation) maxPlaneDeviation = dev;
    projected.push([pu, pv]);
    flat2d.push(pu, pv);
  }

  const estimated = maxPlaneDeviation > Math.max(0.05, bboxDiag * 0.03);

  if (hasSelfIntersection2D(projected, eps)) {
    return {
      perimeter,
      maxDeltaZ,
      horizontalArea,
      triangles: [],
      triangulationValid: false,
      estimated,
      maxPlaneDeviation,
      labelPoint: centroid,
      warning: '边界存在自交，请调整顶点',
    };
  }

  const triangles = earcut(flat2d);
  if (triangles.length < 3 || triangles.length % 3 !== 0) {
    return {
      perimeter,
      maxDeltaZ,
      horizontalArea,
      triangles: [],
      triangulationValid: false,
      estimated,
      maxPlaneDeviation,
      labelPoint: centroid,
      warning: '边界退化，无法三角剖分',
    };
  }

  let surfaceArea = 0;
  let bestTriArea = -1;
  let labelPoint: XYZ = centroid;

  for (let i = 0; i < triangles.length; i += 3) {
    const a = points[triangles[i]];
    const b = points[triangles[i + 1]];
    const c = points[triangles[i + 2]];
    const area = triangleArea3D(a, b, c);
    surfaceArea += area;
    if (area > bestTriArea) {
      bestTriArea = area;
      labelPoint = [
        (a[0] + b[0] + c[0]) / 3,
        (a[1] + b[1] + c[1]) / 3,
        (a[2] + b[2] + c[2]) / 3,
      ];
    }
  }

  if (surfaceArea <= eps * eps) {
    return {
      perimeter,
      maxDeltaZ,
      horizontalArea,
      triangles: [],
      triangulationValid: false,
      estimated,
      maxPlaneDeviation,
      labelPoint: centroid,
      warning: '面积近似为零，请调整边界',
    };
  }

  return {
    perimeter,
    maxDeltaZ,
    horizontalArea,
    surfaceArea,
    triangles,
    triangulationValid: true,
    estimated,
    maxPlaneDeviation,
    labelPoint,
  };
}

function hasConfirmedDatum(datum?: string): boolean {
  const trimmed = datum?.trim();
  return Boolean(trimmed && trimmed !== '待确认');
}

export function computeElevationMetrics(
  worldPoint: XYZ,
  localPoint: XYZ,
  layerMeta?: ElevationLayerMeta,
  sceneBase?: GeoOrigin,
  reference?: { worldPoint: XYZ; layerMeta?: ElevationLayerMeta },
): ElevationMetrics {
  let kind: ElevationMetrics['kind'] = 'local';
  let value = localPoint[2];
  let valueLabel = '模型局部 Z';
  let datumLabel = '未设置地理原点';

  if (sceneBase && layerMeta?.origin) {
    value = sceneBase.offset[2] + worldPoint[2];
    if (hasConfirmedDatum(layerMeta.heightDatum)) {
      kind = 'absolute';
      valueLabel = '高程 H';
      datumLabel = layerMeta.heightDatum!.trim();
    } else {
      kind = 'scene';
      valueLabel = '场景高程';
      datumLabel = '基准待确认';
    }
  } else if (!layerMeta) {
    value = worldPoint[2];
    valueLabel = '场景 Z';
    datumLabel = '未知图层';
  }

  if (!reference) {
    return { kind, value, valueLabel, datumLabel };
  }

  const deltaZ = worldPoint[2] - reference.worldPoint[2];
  const bothConfirmedSameDatum =
    Boolean(sceneBase) &&
    Boolean(layerMeta?.origin) &&
    Boolean(reference.layerMeta?.origin) &&
    hasConfirmedDatum(layerMeta?.heightDatum) &&
    hasConfirmedDatum(reference.layerMeta?.heightDatum) &&
    layerMeta!.heightDatum!.trim() === reference.layerMeta!.heightDatum!.trim();

  return {
    kind,
    value,
    valueLabel,
    datumLabel,
    deltaZ,
    deltaLabel: bothConfirmedSameDatum ? '相对高差 ΔH' : '场景 Z 差',
  };
}

export function formatLength(value: number, metricUnit = true): string {
  if (!Number.isFinite(value)) return '--';
  const unit = metricUnit ? 'm' : '单位';
  if (metricUnit && Math.abs(value) >= 1000) {
    return `${(value / 1000).toFixed(3)} km`;
  }
  return `${value.toFixed(2)} ${unit}`;
}

export function formatSignedLength(value: number, metricUnit = true): string {
  if (!Number.isFinite(value)) return '--';
  const sign = value > 0 ? '+' : value < 0 ? '-' : '';
  const abs = Math.abs(value);
  const unit = metricUnit ? 'm' : '单位';
  if (metricUnit && abs >= 1000) {
    return `${sign}${(abs / 1000).toFixed(3)} km`;
  }
  return `${sign}${abs.toFixed(2)} ${unit}`;
}

export function formatArea(value: number, metricUnit = true, includeHectare = false): string {
  if (!Number.isFinite(value)) return '--';
  if (!metricUnit) {
    return `${value.toFixed(2)} 平方单位`;
  }
  const base = `${value.toFixed(2)} m²`;
  if (includeHectare && value >= 10_000) {
    return `${base}（${(value / 10_000).toFixed(4)} hm²）`;
  }
  return base;
}

export function formatElevation(value: number, metricUnit = true): string {
  if (!Number.isFinite(value)) return '--';
  return metricUnit ? `${value.toFixed(2)} m` : `${value.toFixed(2)} 单位`;
}

export interface CalloutLayoutItem {
  id: string;
  anchor: { x: number; y: number };
  width: number;
  height: number;
  preferOffset?: { x: number; y: number };
}

export interface CalloutLayoutResult {
  id: string;
  anchor: { x: number; y: number };
  boxX: number;
  boxY: number;
  attachX: number;
  attachY: number;
  elbowX: number;
  elbowY: number;
}

interface BoxRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

function rectsOverlap(a: BoxRect, b: BoxRect, gap: number): boolean {
  return (
    a.x < b.x + b.w + gap &&
    a.x + a.w + gap > b.x &&
    a.y < b.y + b.h + gap &&
    a.y + a.h + gap > b.y
  );
}

export function layoutMeasurementCallouts(
  items: CalloutLayoutItem[],
  viewport: { width: number; height: number },
): Map<string, CalloutLayoutResult> {
  const results = new Map<string, CalloutLayoutResult>();
  if (!items.length) return results;

  const pad = 10;
  const gap = 8;
  const vw = Math.max(200, viewport.width);
  const vh = Math.max(160, viewport.height);

  // Skip anchors outside the current viewport instead of clamping them to the screen edge
  const inView = items.filter(
    (item) =>
      item.anchor.x >= 0 &&
      item.anchor.x <= vw &&
      item.anchor.y >= 0 &&
      item.anchor.y <= vh,
  );
  if (!inView.length) return results;

  // Deterministic order: top-to-bottom, then left-to-right
  const sorted = [...inView].sort((a, b) => {
    const dy = a.anchor.y - b.anchor.y;
    if (Math.abs(dy) > 12) return dy;
    return a.anchor.x - b.anchor.x;
  });

  const placed: BoxRect[] = [];

  for (const item of sorted) {
    const ax = item.anchor.x;
    const ay = item.anchor.y;
    const w = item.width;
    const h = item.height;
    const prefX = item.preferOffset?.x ?? 28;
    const prefY = item.preferOffset?.y ?? -44;

    const candidates: { x: number; y: number }[] = [
      // Preferred upper-right
      { x: ax + prefX, y: ay + prefY - h },
      // Upper-left
      { x: ax - prefX - w, y: ay + prefY - h },
      // Centered above
      { x: ax - w * 0.5, y: ay - 46 - h },
      // Right middle
      { x: ax + 34, y: ay - h * 0.5 },
      // Left middle
      { x: ax - 34 - w, y: ay - h * 0.5 },
      // Lower-right / lower-left
      { x: ax + prefX, y: ay + 34 },
      { x: ax - prefX - w, y: ay + 34 },
      // Centered below
      { x: ax - w * 0.5, y: ay + 42 },
    ];

    // Multi-tier stepped vertical & horizontal escape slots for dense clusters
    for (let tier = 1; tier <= 6; tier++) {
      const lift = 44 + tier * (h + 14);
      const spread = 28 + tier * 24;
      candidates.push(
        { x: ax + spread, y: ay - lift - h },
        { x: ax - spread - w, y: ay - lift - h },
        { x: ax - w * 0.5, y: ay - lift - h },
        { x: ax + spread, y: ay + lift * 0.6 },
        { x: ax - spread - w, y: ay + lift * 0.6 },
      );
    }

    const clampBox = (bx: number, by: number): BoxRect => ({
      x: Math.round(Math.max(pad, Math.min(vw - w - pad, bx))),
      y: Math.round(Math.max(pad, Math.min(vh - h - pad, by))),
      w,
      h,
    });

    let chosen = clampBox(candidates[0].x, candidates[0].y);
    let foundFree = false;
    for (const c of candidates) {
      const rect = clampBox(c.x, c.y);
      if (!placed.some((p) => rectsOverlap(rect, p, gap))) {
        chosen = rect;
        foundFree = true;
        break;
      }
    }

    if (!foundFree) {
      // Fallback: pick candidate with minimum overlap count + closest distance
      let bestScore = Infinity;
      for (const c of candidates) {
        const rect = clampBox(c.x, c.y);
        let overlaps = 0;
        for (const p of placed) if (rectsOverlap(rect, p, gap)) overlaps++;
        const dist = Math.hypot(rect.x + w * 0.5 - ax, rect.y + h * 0.5 - ay);
        const score = overlaps * 10_000 + dist;
        if (score < bestScore) {
          bestScore = score;
          chosen = rect;
        }
      }
    }

    placed.push(chosen);

    // Compute clean engineering leader attachment & elbow
    const boxX = chosen.x;
    const boxY = chosen.y;
    let attachX: number;
    let attachY: number;
    let elbowX: number;
    let elbowY: number;

    if (boxX >= ax + 10) {
      attachX = boxX;
      attachY = boxY + h * 0.5;
      elbowX = Math.max(ax + 4, boxX - 10);
      elbowY = attachY;
    } else if (boxX + w <= ax - 10) {
      attachX = boxX + w;
      attachY = boxY + h * 0.5;
      elbowX = Math.min(ax - 4, boxX + w + 10);
      elbowY = attachY;
    } else if (boxY + h <= ay) {
      attachX = Math.max(boxX + 10, Math.min(boxX + w - 10, ax));
      attachY = boxY + h;
      elbowX = attachX;
      elbowY = Math.min(ay - 4, attachY + 8);
    } else {
      attachX = Math.max(boxX + 10, Math.min(boxX + w - 10, ax));
      attachY = boxY;
      elbowX = attachX;
      elbowY = Math.max(ay + 4, attachY - 8);
    }

    results.set(item.id, {
      id: item.id,
      anchor: { x: ax, y: ay },
      boxX,
      boxY,
      attachX,
      attachY,
      elbowX,
      elbowY,
    });
  }

  return results;
}
