import { annotationCoordinates } from './annotation-coordinates';
import { convertOrigin, definition, isGeographic, metricCode, type GeoOrigin } from './viewer-origin';
import type { Shape, VectorData } from './vector-data';
import type { XYZ } from '../../coordinate-math';

export type CoordLabelMode = 'off' | 'tower-default' | 'all';
export type CoordDisplayFormat = 'auto' | 'projected' | 'wgs84' | 'local';
export type PointRole = 'tower' | 'white-frame' | 'normal';
export type LabelLeaderMode = 'side' | 'pole' | 'above';
export type TowerLabelStyle = 'inherit' | 'side' | 'pole' | 'above' | 'hidden';
export interface TowerOverride {
  visible?: boolean;
  labelStyle?: TowerLabelStyle;
  labelOffset?: number;
  showFrameVertices?: boolean;
}
export interface TowerGroupInfo {
  id: string;
  name: string;
  point: XYZ;
  frameVertexCount: number;
}
export type GaussianProjectionMode =
  | 'off'
  | 'points-and-straight-lines'
  | 'points-and-smooth-lines'
  | 'ground-under-canopy'
  | 'points-only';

export type SurfaceSampleDirection = 'top-down' | 'bottom-up';

export function surfaceSampleDirection(mode: GaussianProjectionMode): SurfaceSampleDirection {
  return mode === 'ground-under-canopy' ? 'bottom-up' : 'top-down';
}

export function orthoPointToUV(
  x: number,
  y: number,
  cx: number,
  cy: number,
  halfSpan: number,
  direction: SurfaceSampleDirection,
): [number, number] {
  const span = 2 * halfSpan;
  const u = direction === 'bottom-up'
    ? 0.5 - (x - cx) / span
    : 0.5 + (x - cx) / span;
  const v = 0.5 - (y - cy) / span;
  return [u, v];
}

export function decodeOrthoDepthZ(
  linearDepth: number,
  cameraZ: number,
  nearClip: number,
  farClip: number,
  direction: SurfaceSampleDirection,
): number {
  const dist = nearClip + linearDepth * (farClip - nearClip);
  return direction === 'bottom-up' ? cameraZ + dist : cameraZ - dist;
}

export interface VectorDisplayOptions {
  projectToGaussian: boolean;
  projectionMode: GaussianProjectionMode;
  coordLabelMode: CoordLabelMode;
  coordFormat: CoordDisplayFormat;
  sideLabel: boolean;
  sideLabelOffset: number;
  labelLeaderMode?: LabelLeaderMode;
  poleHeight?: number;
  showLineLabels: boolean;
  showTowerFrames?: boolean;
  showFrameCorners?: boolean;
  showOuterAuxPoints?: boolean;
  heightOffset: number;
  clampFrameToSlope?: boolean;
  labelMaxDist?: number;
  towerOverrides?: Record<string, TowerOverride>;
}

export const DEFAULT_VECTOR_DISPLAY_OPTIONS: VectorDisplayOptions = {
  projectToGaussian: false,
  projectionMode: 'off',
  coordLabelMode: 'off',
  coordFormat: 'auto',
  sideLabel: false,
  sideLabelOffset: 24,
  labelLeaderMode: 'above',
  poleHeight: 1.5,
  showLineLabels: false,
  showTowerFrames: true,
  showFrameCorners: true,
  showOuterAuxPoints: true,
  heightOffset: 0,
  clampFrameToSlope: false,
  labelMaxDist: 400,
};

export const VIEWER_VECTOR_DISPLAY_OPTIONS: VectorDisplayOptions = {
  projectToGaussian: true,
  projectionMode: 'points-only',
  coordLabelMode: 'tower-default',
  coordFormat: 'auto',
  sideLabel: false,
  sideLabelOffset: 64,
  labelLeaderMode: 'pole',
  poleHeight: 1.5,
  showLineLabels: true,
  showTowerFrames: false,
  showFrameCorners: false,
  showOuterAuxPoints: false,
  heightOffset: 0,
  clampFrameToSlope: false,
  labelMaxDist: 400,
};

function parseHexRgb(hex: string): [number, number, number] | undefined {
  if (!/^#[a-f\d]{6,8}$/i.test(hex)) return undefined;
  return [
    parseInt(hex.slice(1, 3), 16),
    parseInt(hex.slice(3, 5), 16),
    parseInt(hex.slice(5, 7), 16),
  ];
}

export function isNearWhiteHex(hex: string): boolean {
  const rgb = parseHexRgb(hex);
  if (!rgb) return false;
  const [r, g, b] = rgb;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  return r >= 210 && g >= 210 && b >= 210 && max - min <= 35;
}

export function isReddishHex(hex: string): boolean {
  const rgb = parseHexRgb(hex);
  if (!rgb) return false;
  const [r, g, b] = rgb;
  return r >= 165 && r - Math.max(g, b) >= 55;
}

function pointToSegmentDistSq2D(px: number, py: number, ax: number, ay: number, bx: number, by: number): number {
  const dx = bx - ax;
  const dy = by - ay;
  const lenSq = dx * dx + dy * dy;
  if (lenSq <= 1e-12) {
    const ux = px - ax;
    const uy = py - ay;
    return ux * ux + uy * uy;
  }
  const t = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / lenSq));
  const cx = ax + t * dx;
  const cy = ay + t * dy;
  const ux = px - cx;
  const uy = py - cy;
  return ux * ux + uy * uy;
}

export interface ClassifiedShapeInput {
  kind: Shape['kind'];
  color: string;
  hasIcon: boolean;
  name?: string;
  vertices: XYZ[][];
}

const WHITE_FRAME_NAME_RE = /(白框|外框|边界|范围框|测区|红线|界址|frame|border|boundary|bbox)/i;

export function isWhiteFrameShape(shape: Pick<ClassifiedShapeInput, 'kind' | 'color' | 'name'>): boolean {
  if (shape.kind !== 'Polygon' && shape.kind !== 'LineString') return false;
  if (isNearWhiteHex(shape.color)) return true;
  if (shape.name && WHITE_FRAME_NAME_RE.test(shape.name) && !isReddishHex(shape.color)) return true;
  return false;
}

export function isRedRouteShape(shape: Pick<ClassifiedShapeInput, 'kind' | 'color'>): boolean {
  return shape.kind === 'LineString' && isReddishHex(shape.color);
}

export function classifyPointRole(
  pointXY: [number, number],
  shape: Pick<ClassifiedShapeInput, 'color' | 'hasIcon' | 'name'>,
  allShapes: ClassifiedShapeInput[],
  toleranceMeters = 2.0,
): PointRole {
  const tolSq = toleranceMeters * toleranceMeters;
  const [px, py] = pointXY;

  // 1. Points sitting on or near a red route vertex are tower turning points (塔基转点).
  for (const candidate of allShapes) {
    if (!isRedRouteShape(candidate)) continue;
    for (const ring of candidate.vertices) {
      for (const v of ring) {
        const dx = px - v[0];
        const dy = py - v[1];
        if (dx * dx + dy * dy <= tolSq) return 'tower';
      }
    }
  }

  // 2. Points sitting on a white frame (Polygon / white LineString) or explicitly styled white without icon.
  for (const candidate of allShapes) {
    if (!isWhiteFrameShape(candidate)) continue;
    for (const ring of candidate.vertices) {
      for (let i = 0; i < ring.length; i++) {
        const a = ring[i];
        const nextIdx = i + 1 < ring.length ? i + 1 : candidate.kind === 'Polygon' ? 0 : -1;
        if (nextIdx >= 0) {
          const b = ring[nextIdx];
          if (pointToSegmentDistSq2D(px, py, a[0], a[1], b[0], b[1]) <= tolSq) return 'white-frame';
        } else {
          const dx = px - a[0];
          const dy = py - a[1];
          if (dx * dx + dy * dy <= tolSq) return 'white-frame';
        }
      }
    }
  }

  if (!shape.hasIcon && isNearWhiteHex(shape.color)) return 'white-frame';
  if (shape.name && WHITE_FRAME_NAME_RE.test(shape.name)) return 'white-frame';

  return 'normal';
}

export function shouldShowPointCoords(role: PointRole, mode: CoordLabelMode): boolean {
  if (mode === 'off') return false;
  if (mode === 'all') return true;
  return role !== 'white-frame';
}

export function densifyRingXY(
  ring: XYZ[],
  closed: boolean,
  maxStepMeters = 1.5,
  maxOutputPoints = 400,
): XYZ[] {
  if (ring.length < 2) return ring.map((p) => [...p] as XYZ);
  const segCount = closed ? ring.length : ring.length - 1;
  const lengths: number[] = [];
  let totalLength = 0;
  for (let i = 0; i < segCount; i++) {
    const a = ring[i];
    const b = ring[(i + 1) % ring.length];
    const len = Math.hypot(b[0] - a[0], b[1] - a[1]);
    lengths.push(len);
    totalLength += len;
  }
  const budget = Math.max(ring.length, maxOutputPoints);
  const effectiveStep = Math.max(maxStepMeters, totalLength / Math.max(1, budget - ring.length));
  const out: XYZ[] = [[...ring[0]] as XYZ];
  for (let i = 0; i < segCount; i++) {
    const a = ring[i];
    const b = ring[(i + 1) % ring.length];
    const len = lengths[i];
    const steps = len > effectiveStep ? Math.max(1, Math.ceil(len / effectiveStep)) : 1;
    for (let s = 1; s <= steps; s++) {
      if (closed && i === segCount - 1 && s === steps) break;
      const t = s / steps;
      out.push([
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
      ]);
    }
  }
  return out;
}

export function polylineMidpoint(ring: XYZ[]): XYZ | undefined {
  if (!ring.length) return undefined;
  if (ring.length === 1) return [...ring[0]] as XYZ;
  let total = 0;
  const segs: number[] = [];
  for (let i = 1; i < ring.length; i++) {
    const d = Math.hypot(ring[i][0] - ring[i - 1][0], ring[i][1] - ring[i - 1][1], ring[i][2] - ring[i - 1][2]);
    segs.push(d);
    total += d;
  }
  if (total <= 1e-6) return [...ring[Math.floor(ring.length / 2)]] as XYZ;
  let remain = total * 0.5;
  for (let i = 0; i < segs.length; i++) {
    if (remain <= segs[i] || i === segs.length - 1) {
      const t = segs[i] > 1e-6 ? Math.max(0, Math.min(1, remain / segs[i])) : 0;
      const a = ring[i];
      const b = ring[i + 1];
      return [
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
      ];
    }
    remain -= segs[i];
  }
  return [...ring[0]] as XYZ;
}

export function smoothProjectedHeights(zs: number[], closed: boolean): number[] {
  const n = zs.length;
  if (n < 3) return [...zs];

  const getIdx = (i: number) => (closed ? ((i % n) + n) % n : Math.max(0, Math.min(n - 1, i)));

  // Stage 1: Median spike filter (removes sudden jumps onto trees or floating noise splats)
  const despiked = new Array<number>(n);
  const medRadius = 3;
  const win: number[] = [];
  for (let i = 0; i < n; i++) {
    win.length = 0;
    for (let d = -medRadius; d <= medRadius; d++) {
      win.push(zs[getIdx(i + d)]);
    }
    win.sort((a, b) => a - b);
    // Use 35th percentile to favor ground over upward tree/floater spikes
    const ref = win[Math.floor((win.length - 1) * 0.35)];
    const diff = zs[i] - ref;
    despiked[i] = diff > 1.2 || diff < -2.5 ? ref : zs[i];
  }

  // Stage 2: Two passes of weighted smoothing while keeping open endpoints anchored
  let current = despiked;
  for (let pass = 0; pass < 2; pass++) {
    const next = new Array<number>(n);
    for (let i = 0; i < n; i++) {
      if (!closed && (i === 0 || i === n - 1)) {
        next[i] = current[i];
        continue;
      }
      const w0 = current[getIdx(i - 2)];
      const w1 = current[getIdx(i - 1)];
      const w2 = current[i];
      const w3 = current[getIdx(i + 1)];
      const w4 = current[getIdx(i + 2)];
      next[i] = (w0 + 2 * w1 + 3 * w2 + 2 * w3 + w4) / 9;
    }
    current = next;
  }
  return current;
}

export function formatVectorPointCoords(
  scenePoint: XYZ,
  origin: GeoOrigin,
  format: CoordDisplayFormat,
): string {
  if (format === 'local') {
    return `X ${scenePoint[0].toFixed(3)}  Y ${scenePoint[1].toFixed(3)}  Z ${scenePoint[2].toFixed(2)}m`;
  }
  try {
    const frame = convertOrigin(origin, metricCode(origin));
    if (format === 'wgs84' || (format === 'auto' && isGeographic(origin.epsg))) {
      const p = annotationCoordinates(frame, 'EPSG:4326', scenePoint, false);
      return `${p[0].toFixed(6)}°, ${p[1].toFixed(6)}°, ${p[2].toFixed(2)}m`;
    }
    const targetEpsg = isGeographic(origin.epsg) ? frame.epsg : origin.epsg;
    const p = annotationCoordinates(frame, definition(targetEpsg), scenePoint, false);
    if (targetEpsg >= 4491 && targetEpsg <= 4554) {
      return `X ${p[1].toFixed(3)}  Y ${p[0].toFixed(3)}  H ${p[2].toFixed(2)}m`;
    }
    return `E ${p[0].toFixed(3)}  N ${p[1].toFixed(3)}  H ${p[2].toFixed(2)}m`;
  } catch {
    return `X ${scenePoint[0].toFixed(3)}  Y ${scenePoint[1].toFixed(3)}  Z ${scenePoint[2].toFixed(2)}m`;
  }
}

export interface VectorHeightHint {
  level: 'info' | 'warn';
  text: string;
}

export function describeVectorHeightFallback(
  data: Pick<VectorData, 'features'>,
  projectionMode: GaussianProjectionMode,
  terrainActive: boolean,
): VectorHeightHint | undefined {
  if (projectionMode !== 'off') return undefined;

  let hasAbsolute = false;
  let hasTerrainRelative = false;
  let hasNonZeroZ = false;
  let hasAnyShape = false;

  for (const feature of data.features) {
    for (const shape of feature.shapes) {
      hasAnyShape = true;
      if (shape.mode === '绝对高度') hasAbsolute = true;
      else hasTerrainRelative = true;
      if (!hasNonZeroZ) {
        for (const ring of shape.rings) {
          for (const vertex of ring) {
            if (Number.isFinite(vertex[2]) && Math.abs(vertex[2]) > 1e-4) {
              hasNonZeroZ = true;
              break;
            }
          }
          if (hasNonZeroZ) break;
        }
      }
    }
  }

  if (!hasAnyShape) return undefined;

  if (hasTerrainRelative && !hasAbsolute) {
    if (terrainActive) {
      return {
        level: 'info',
        text: '当前未贴合模型，将按底图地形（DEM）高程显示。',
      };
    }
    if (!hasNonZeroZ) {
      return {
        level: 'warn',
        text: '当前矢量原始高程为 0（高度模式：贴地），未开启底图地形时将停留在模型基准面。',
      };
    }
    return {
      level: 'warn',
      text: '当前矢量高度模式为贴地／相对地面，未开启底图地形时将按模型基准面显示。',
    };
  }

  if (hasAbsolute && !hasTerrainRelative) {
    if (!hasNonZeroZ) {
      return {
        level: 'warn',
        text: '当前矢量原始高程均为 0，关闭贴合后将按高程 0 显示。',
      };
    }
    return undefined;
  }

  if (!terrainActive) {
    return {
      level: 'warn',
      text: '部分要素高度模式为贴地／相对地面，未开启底图地形时将停留在模型基准面。',
    };
  }
  return {
    level: 'info',
    text: '绝对高度要素按原始高程显示，贴地／相对地面要素按底图地形（DEM）显示。',
  };
}

export function parseMainTowerNumber(name: string): string | undefined {
  const trimmed = name.trim();
  const alphaNum = /^[A-Za-z]{1,3}\s*0*(\d+)$/.exec(trimmed);
  if (alphaNum) return alphaNum[1];
  const hashNum = /^0*(\d+)\s*[#号]塔?$/.exec(trimmed);
  if (hashNum) return hashNum[1];
  return undefined;
}

export function parseSubTowerNumber(name: string): string | undefined {
  const trimmed = name.trim();
  const m = /^(?:[A-Za-z]{1,3})?0*(\d+)[.\-_]\d+(?:[.\-_]\d+)?$/.exec(trimmed);
  return m ? m[1] : undefined;
}

export function compareTowerNames(a: string, b: string): number {
  const na = parseMainTowerNumber(a);
  const nb = parseMainTowerNumber(b);
  if (na !== undefined && nb !== undefined) {
    const diff = Number(na) - Number(nb);
    if (diff !== 0) return diff;
  } else if (na !== undefined) {
    return -1;
  } else if (nb !== undefined) {
    return 1;
  }
  return a.localeCompare(b, 'zh-CN', { numeric: true });
}
