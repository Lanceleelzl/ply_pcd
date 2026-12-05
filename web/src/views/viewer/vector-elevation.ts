import proj4 from 'proj4';
import type { XYZ } from '../../coordinate-math';
import type { Shape, VectorData } from './vector-data';
import { parseMainTowerNumber, parseSubTowerNumber } from './vector-projection';
import { convertOrigin, definition, metricCode, type GeoOrigin } from './viewer-origin';

export interface ElevationControlPoint {
  name: string;
  code: string;
  easting: number;
  northing: number;
  height: number;
}

export interface ElevationBindResult {
  data: VectorData;
  controlPointCount: number;
  matchedPoints: number;
  matchedLineVertices: number;
  interpolatedVertices: number;
  totalVertices: number;
}

function normalizeName(name: string): string {
  return name.trim().replace(/\s+/g, '').toUpperCase();
}

export function parseCassDat(text: string): ElevationControlPoint[] {
  const cleaned = text.replace(/^\uFEFF/, '');
  const points: ElevationControlPoint[] = [];
  for (const rawLine of cleaned.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line || line.startsWith('#') || line.startsWith('//') || line.startsWith(';')) continue;
    const parts = line.split(/[,\t;]+/).map((s) => s.trim());
    let name = '';
    let code = '';
    let e = NaN;
    let n = NaN;
    let h = NaN;
    if (parts.length >= 5) {
      name = parts[0];
      code = parts[1];
      e = Number(parts[2]);
      n = Number(parts[3]);
      h = Number(parts[4]);
    } else if (parts.length === 4) {
      name = parts[0];
      e = Number(parts[1]);
      n = Number(parts[2]);
      h = Number(parts[3]);
    } else {
      continue;
    }
    if (!Number.isFinite(e) || !Number.isFinite(n) || !Number.isFinite(h)) continue;
    points.push({ name, code, easting: e, northing: n, height: h });
  }
  return points;
}

function median(values: number[]): number {
  if (!values.length) return 0;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

function detectEastingZoneShift(kmlEastings: number[], datEastings: number[]): number {
  if (!kmlEastings.length || !datEastings.length) return 0;
  const kmlMed = median(kmlEastings);
  const datMed = median(datEastings);
  if (Math.abs(kmlMed - datMed) <= 500_000) return 0;
  const kmlMod = ((kmlMed % 1_000_000) + 1_000_000) % 1_000_000;
  const datMod = ((datMed % 1_000_000) + 1_000_000) % 1_000_000;
  if (Math.abs(kmlMod - datMod) < 50_000) {
    return Math.floor(kmlMed / 1_000_000) * 1_000_000 - Math.floor(datMed / 1_000_000) * 1_000_000;
  }
  return 0;
}

function idwHeight(e: number, n: number, controls: ElevationControlPoint[], k = 3): number {
  const dists = controls.map((cp) => ({
    h: cp.height,
    dSq: (e - cp.easting) ** 2 + (n - cp.northing) ** 2,
  }));
  dists.sort((a, b) => a.dSq - b.dSq);
  const top = dists.slice(0, Math.min(k, dists.length));
  if (top[0].dSq <= 1e-6) return top[0].h;
  let sumW = 0;
  let sumWH = 0;
  for (const item of top) {
    const w = 1 / item.dSq;
    sumW += w;
    sumWH += w * item.h;
  }
  return sumW > 0 ? sumWH / sumW : top[0].h;
}

interface CalibratedSegment {
  ax: number;
  ay: number;
  az: number;
  bx: number;
  by: number;
  bz: number;
}

function projectHeightOntoSegments(
  px: number,
  py: number,
  segments: CalibratedSegment[],
  maxDistMeters = 15,
): number | undefined {
  let bestDistSq = maxDistMeters * maxDistMeters;
  let bestZ: number | undefined;
  for (const seg of segments) {
    const dx = seg.bx - seg.ax;
    const dy = seg.by - seg.ay;
    const lenSq = dx * dx + dy * dy;
    const t = lenSq > 1e-9 ? Math.max(0, Math.min(1, ((px - seg.ax) * dx + (py - seg.ay) * dy) / lenSq)) : 0;
    const cx = seg.ax + t * dx;
    const cy = seg.ay + t * dy;
    const dSq = (px - cx) ** 2 + (py - cy) ** 2;
    if (dSq <= bestDistSq) {
      bestDistSq = dSq;
      bestZ = seg.az + t * (seg.bz - seg.az);
    }
  }
  return bestZ;
}

export function applyElevationControlPoints(
  data: VectorData,
  rawControls: ElevationControlPoint[],
  origin: GeoOrigin,
  options?: { spatialToleranceMeters?: number; nameMaxDistanceMeters?: number },
): ElevationBindResult {
  if (!rawControls.length) {
    throw Error('高程文件中未解析到有效控制点（需为 点名,编码,E,N,H 格式）');
  }
  const spatialTol = options?.spatialToleranceMeters ?? 3.0;
  const spatialTolSq = spatialTol * spatialTol;
  const nameMaxDistSq = (options?.nameMaxDistanceMeters ?? 50.0) ** 2;

  const frame = convertOrigin(origin, metricCode(origin));
  const toMetric = proj4('EPSG:4326', definition(frame.epsg));

  // Pre-project all vertices to metric (E, N)
  const allEastings: number[] = [];
  const projectedFeatures = data.features.map((feature) => ({
    feature,
    shapes: feature.shapes.map((shape) => ({
      shape,
      projectedRings: shape.rings.map((ring) =>
        ring.map((vertex) => {
          const [e, n] = toMetric.forward([vertex[0], vertex[1]]);
          allEastings.push(e);
          return [e, n] as [number, number];
        }),
      ),
    })),
  }));

  const zoneShift = detectEastingZoneShift(
    allEastings,
    rawControls.map((c) => c.easting),
  );
  const controls: ElevationControlPoint[] = zoneShift
    ? rawControls.map((c) => ({ ...c, easting: c.easting + zoneShift }))
    : rawControls;

  const byName = new Map<string, ElevationControlPoint[]>();
  const byTowerNum = new Map<string, ElevationControlPoint[]>();
  for (const cp of controls) {
    const key = normalizeName(cp.name);
    if (key) {
      const list = byName.get(key) ?? [];
      list.push(cp);
      byName.set(key, list);
    }
    const num = parseMainTowerNumber(cp.name);
    if (num) {
      const list = byTowerNum.get(num) ?? [];
      list.push(cp);
      byTowerNum.set(num, list);
    }
  }

  const findNearest = (e: number, n: number, maxDistSq: number): ElevationControlPoint | undefined => {
    let best: ElevationControlPoint | undefined;
    let bestSq = maxDistSq;
    for (const cp of controls) {
      const dSq = (e - cp.easting) ** 2 + (n - cp.northing) ** 2;
      if (dSq <= bestSq) {
        bestSq = dSq;
        best = cp;
      }
    }
    return best;
  };

  const findByNameOrSpace = (e: number, n: number, labelName: string): ElevationControlPoint | undefined => {
    const key = normalizeName(labelName);
    if (key) {
      const candidates = byName.get(key);
      if (candidates?.length) {
        let best: ElevationControlPoint | undefined;
        let bestSq = nameMaxDistSq;
        for (const cp of candidates) {
          const dSq = (e - cp.easting) ** 2 + (n - cp.northing) ** 2;
          if (dSq <= bestSq) {
            bestSq = dSq;
            best = cp;
          }
        }
        if (best) return best;
      }
    }
    return findNearest(e, n, spatialTolSq);
  };

  const towerFrameRadiusSq = 35 * 35;
  const subTowerMaxDistSq = 60 * 60;
  const findTowerOwner = (e: number, n: number, labelName: string): ElevationControlPoint | undefined => {
    const subNum = parseSubTowerNumber(labelName);
    if (subNum) {
      const candidates = byTowerNum.get(subNum);
      if (candidates?.length) {
        let best: ElevationControlPoint | undefined;
        let bestSq = subTowerMaxDistSq;
        for (const cp of candidates) {
          const dSq = (e - cp.easting) ** 2 + (n - cp.northing) ** 2;
          if (dSq <= bestSq) {
            bestSq = dSq;
            best = cp;
          }
        }
        if (best) return best;
      }
    }
    return findNearest(e, n, towerFrameRadiusSq);
  };

  let matchedPoints = 0;
  let matchedLineVertices = 0;
  let interpolatedVertices = 0;
  let totalVertices = 0;

  // Pass 1: Calibrate LineString / Polygon shapes first so calibrated route segments can guide intermediate points
  const calibratedSegments: CalibratedSegment[] = [];
  const lineResults = new Map<Shape, XYZ[][]>();

  for (const pf of projectedFeatures) {
    for (const ps of pf.shapes) {
      if (ps.shape.kind === 'Point') continue;
      const newRings = ps.shape.rings.map((origRing, rIdx) => {
        const origProjRing = ps.projectedRings[rIdx];
        // If this is a compact tower-base rectangle (Polygon or short LineString <= 60m span) around a tower, lock all vertices to that tower's height.
        let minE = Infinity, maxE = -Infinity, minN = Infinity, maxN = -Infinity;
        for (const [e, n] of origProjRing) {
          if (e < minE) minE = e;
          if (e > maxE) maxE = e;
          if (n < minN) minN = n;
          if (n > maxN) maxN = n;
        }
        const span = Math.hypot(maxE - minE, maxN - minN);
        if (span <= 60) {
          const owner = findNearest((minE + maxE) * 0.5, (minN + maxN) * 0.5, towerFrameRadiusSq);
          if (owner) {
            totalVertices += origRing.length;
            matchedLineVertices += origRing.length;
            return origRing.map((v) => [v[0], v[1], owner.height] as XYZ);
          }
        }

        // For route LineStrings, insert straight-tower control points (e.g. Z14, Z17, Z18) that lie along segments without an existing KML vertex.
        let ring = origRing;
        let projRing = origProjRing;
        if (ps.shape.kind === 'LineString' && origRing.length >= 2) {
          const expandedRing: XYZ[] = [origRing[0]];
          const expandedProj: [number, number][] = [origProjRing[0]];
          for (let i = 0; i < origRing.length - 1; i++) {
            const [ax, ay] = origProjRing[i];
            const [bx, by] = origProjRing[i + 1];
            const dx = bx - ax;
            const dy = by - ay;
            const lenSq = dx * dx + dy * dy;
            if (lenSq > spatialTolSq * 4) {
              const along: { t: number; cp: ElevationControlPoint }[] = [];
              for (const cp of controls) {
                const t = ((cp.easting - ax) * dx + (cp.northing - ay) * dy) / lenSq;
                if (t <= 0.001 || t >= 0.999) continue;
                const px = ax + t * dx;
                const py = ay + t * dy;
                const perpSq = (cp.easting - px) ** 2 + (cp.northing - py) ** 2;
                if (perpSq > spatialTolSq) continue;
                const dASq = (cp.easting - ax) ** 2 + (cp.northing - ay) ** 2;
                const dBSq = (cp.easting - bx) ** 2 + (cp.northing - by) ** 2;
                if (dASq <= spatialTolSq || dBSq <= spatialTolSq) continue;
                along.push({ t, cp });
              }
              if (along.length) {
                along.sort((a, b) => a.t - b.t);
                for (const { cp } of along) {
                  const [lon, lat] = toMetric.inverse([cp.easting, cp.northing]);
                  expandedRing.push([lon, lat, cp.height]);
                  expandedProj.push([cp.easting, cp.northing]);
                }
              }
            }
            expandedRing.push(origRing[i + 1]);
            expandedProj.push(origProjRing[i + 1]);
          }
          ring = expandedRing;
          projRing = expandedProj;
        }

        const m = ring.length;
        totalVertices += m;

        const cumDist = new Array<number>(m).fill(0);
        for (let i = 1; i < m; i++) {
          cumDist[i] = cumDist[i - 1] + Math.hypot(projRing[i][0] - projRing[i - 1][0], projRing[i][1] - projRing[i - 1][1]);
        }
        const anchored: (number | undefined)[] = projRing.map(([e, n]) => {
          const hit = findNearest(e, n, spatialTolSq);
          if (hit) {
            matchedLineVertices++;
            return hit.height;
          }
          return undefined;
        });

        const anchorIndices: number[] = [];
        for (let i = 0; i < m; i++) {
          if (anchored[i] !== undefined) anchorIndices.push(i);
        }

        const resolvedZ = new Array<number>(m);
        if (anchorIndices.length >= 2) {
          let segCursor = 0;
          for (let i = 0; i < m; i++) {
            if (anchored[i] !== undefined) {
              resolvedZ[i] = anchored[i]!;
              continue;
            }
            interpolatedVertices++;
            while (segCursor + 1 < anchorIndices.length && anchorIndices[segCursor + 1] < i) {
              segCursor++;
            }
            const firstIdx = anchorIndices[0];
            const lastIdx = anchorIndices[anchorIndices.length - 1];
            if (i < firstIdx) {
              resolvedZ[i] = idwHeight(projRing[i][0], projRing[i][1], controls);
            } else if (i > lastIdx) {
              resolvedZ[i] = idwHeight(projRing[i][0], projRing[i][1], controls);
            } else {
              const aIdx = anchorIndices[segCursor];
              const bIdx = anchorIndices[segCursor + 1];
              const span = cumDist[bIdx] - cumDist[aIdx];
              const t = span > 1e-6 ? (cumDist[i] - cumDist[aIdx]) / span : 0;
              resolvedZ[i] = anchored[aIdx]! + t * (anchored[bIdx]! - anchored[aIdx]!);
            }
          }
        } else {
          for (let i = 0; i < m; i++) {
            if (anchored[i] !== undefined) {
              resolvedZ[i] = anchored[i]!;
            } else {
              interpolatedVertices++;
              resolvedZ[i] = idwHeight(projRing[i][0], projRing[i][1], controls);
            }
          }
        }

        if (ps.shape.kind === 'LineString' && anchorIndices.length >= 2) {
          for (let i = 1; i < m; i++) {
            calibratedSegments.push({
              ax: projRing[i - 1][0],
              ay: projRing[i - 1][1],
              az: resolvedZ[i - 1],
              bx: projRing[i][0],
              by: projRing[i][1],
              bz: resolvedZ[i],
            });
          }
        }

        return ring.map((v, i) => [v[0], v[1], resolvedZ[i]] as XYZ);
      });
      lineResults.set(ps.shape, newRings);
    }
  }

  // Pass 2: Calibrate Point shapes (exact name / spatial match -> calibrated line interpolation -> IDW fallback)
  const newFeatures = projectedFeatures.map((pf) => ({
    ...pf.feature,
    shapes: pf.shapes.map((ps) => {
      if (ps.shape.kind !== 'Point') {
        return {
          ...ps.shape,
          mode: '绝对高度' as const,
          rings: lineResults.get(ps.shape) ?? ps.shape.rings,
        };
      }
      const labelName = ps.shape.label?.text || pf.feature.name;
      const newRings = ps.shape.rings.map((ring, rIdx) =>
        ring.map((v, vIdx) => {
          totalVertices++;
          const [e, n] = ps.projectedRings[rIdx][vIdx];
          const hit = findByNameOrSpace(e, n, labelName);
          if (hit) {
            matchedPoints++;
            return [v[0], v[1], hit.height] as XYZ;
          }
          const owner = findTowerOwner(e, n, labelName);
          if (owner) {
            matchedPoints++;
            return [v[0], v[1], owner.height] as XYZ;
          }
          interpolatedVertices++;
          const onLine = calibratedSegments.length ? projectHeightOntoSegments(e, n, calibratedSegments) : undefined;
          const z = onLine ?? idwHeight(e, n, controls);
          return [v[0], v[1], z] as XYZ;
        }),
      );
      return {
        ...ps.shape,
        mode: '绝对高度' as const,
        rings: newRings,
      };
    }),
  }));

  return {
    data: { ...data, features: newFeatures },
    controlPointCount: controls.length,
    matchedPoints,
    matchedLineVertices,
    interpolatedVertices,
    totalVertices,
  };
}
