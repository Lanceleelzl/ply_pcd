import * as pc from 'playcanvas';
import earcut from 'earcut';
import { geographicToScene, sceneToGeographic, type GeoOrigin } from './viewer-origin';
import type { PointLabel, VectorData } from './vector-data';
import {
  classifyPointRole,
  compareTowerNames,
  DEFAULT_VECTOR_DISPLAY_OPTIONS,
  densifyRingXY,
  formatVectorPointCoords,
  isWhiteFrameShape,
  parseMainTowerNumber,
  parseSubTowerNumber,
  polylineMidpoint,
  shouldShowPointCoords,
  smoothProjectedHeights,
  type ClassifiedShapeInput,
  type GaussianProjectionMode,
  type PointRole,
  type TowerGroupInfo,
  type TowerLabelStyle,
  type VectorDisplayOptions,
} from './vector-projection';
import type { XYZ } from '../../coordinate-math';

export type GroundHeight = (lon: number, lat: number) => number;
export type SurfaceHeightSampler = (x: number, y: number) => number | undefined;

const MAX_ATLAS_SIZE = 2048;
const MAX_LABEL_CSS_WIDTH = 360;
const LABEL_PADDING = 2;
const LABEL_FONT_FAMILY = '"Microsoft YaHei UI","PingFang SC","Noto Sans CJK SC",sans-serif';
const COORD_FONT_FAMILY = '"JetBrains Mono","Cascadia Mono","Consolas","Microsoft YaHei UI",monospace';

interface LabelGlyph {
  page: number;
  u0: number; v0: number; u1: number; v1: number;
  width: number; height: number;
}

interface RenderLabelSpec {
  title: string;
  subtitle?: string;
  color: string;
  scale: number;
}

export function labelFontSize(scale: number): number {
  const clamped = Math.min(Math.max(Number.isFinite(scale) ? scale : 1, 0.75), 1.6);
  return Math.round(14 * clamped);
}

function normalizeLabelText(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

function renderLabelKey(spec: RenderLabelSpec): string {
  return `${normalizeLabelText(spec.title)}\0${normalizeLabelText(spec.subtitle ?? '')}\0${spec.color}\0${labelFontSize(spec.scale)}`;
}

function hexRgbaToCss(hex: string): string {
  if (!/^#[a-f\d]{8}$/i.test(hex)) return '#ffffff';
  const r = parseInt(hex.slice(1, 3), 16), g = parseInt(hex.slice(3, 5), 16), b = parseInt(hex.slice(5, 7), 16), a = parseInt(hex.slice(7, 9), 16) / 255;
  return `rgba(${r},${g},${b},${a.toFixed(3)})`;
}

function truncateText(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string {
  if (ctx.measureText(text).width <= maxWidth) return text;
  let lo = 0, hi = text.length;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (ctx.measureText(text.slice(0, mid) + '…').width <= maxWidth) lo = mid;
    else hi = mid - 1;
  }
  return lo > 0 ? text.slice(0, lo) + '…' : '…';
}

function roundedRect(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const radius = Math.min(r, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + w, y, x + w, y + h, radius);
  ctx.arcTo(x + w, y + h, x, y + h, radius);
  ctx.arcTo(x, y + h, x, y, radius);
  ctx.arcTo(x, y, x + w, y, radius);
  ctx.closePath();
}

export interface VectorProjectionStats {
  projectedVertices: number;
  totalVertices: number;
  towerPoints: number;
  whiteFramePoints: number;
}

export class VectorLayer {
  readonly root = new pc.Entity('矢量图层');
  readonly bounds = new pc.BoundingBox();
  private draw?: pc.Entity;
  private renderLayerId: number = pc.LAYERID_WORLD;
  private depthTestEnabled = true;
  private options: VectorDisplayOptions;
  private lastStats: VectorProjectionStats = {
    projectedVertices: 0,
    totalVertices: 0,
    towerPoints: 0,
    whiteFramePoints: 0,
  };

  setRenderLayer(layerId: number) {
    this.renderLayerId = layerId;
    for (const child of this.draw?.children ?? []) {
      (child as pc.Entity).render!.layers = [this.renderLayerId];
    }
  }

  setDepthTest(enabled: boolean) {
    this.depthTestEnabled = enabled;
    for (const material of this.materials) material.depthTest = this.depthTestEnabled;
  }

  setOverlay(layerId?: number) {
    this.renderLayerId = layerId ?? pc.LAYERID_WORLD;
    this.depthTestEnabled = layerId === undefined;
    for (const material of this.materials) material.depthTest = this.depthTestEnabled;
    for (const child of this.draw?.children ?? []) {
      (child as pc.Entity).render!.layers = [this.renderLayerId];
    }
  }

  get displayOptions(): VectorDisplayOptions {
    return { ...this.options };
  }

  get projectionStats(): VectorProjectionStats {
    return { ...this.lastStats };
  }

  setOptions(partial: Partial<VectorDisplayOptions>) {
    this.options = { ...this.options, ...partial };
  }

  private materials: pc.Material[] = [];
  private textures = new Map<Blob, pc.Texture>();
  private labelTextures: pc.Texture[] = [];
  private labelGlyphs = new Map<string, LabelGlyph>();
  private labelDpr = 1;
  private base: GeoOrigin;
  private towerCatalog: { id: string; name: string; num?: string; x: number; y: number; frameVertexCount: number }[] = [];
  private towerPositions = new Map<string, XYZ>();
  private shapes: (VectorData['features'][number]['shapes'][number] & {
    featureName: string;
    vertices: XYZ[][];
    pointRoles?: PointRole[];
    whiteFrame: boolean;
    towerId?: string;
    isFrameChild?: boolean;
    duplicateUnnamed?: boolean;
  })[];

  constructor(private app: pc.Application, data: VectorData, base: GeoOrigin, options?: Partial<VectorDisplayOptions>) {
    this.base = base;
    this.options = { ...DEFAULT_VECTOR_DISPLAY_OPTIONS, ...options };
    const project = geographicToScene(base);
    const rawShapes = data.features.flatMap((f) =>
      f.shapes.map((shape) => ({
        ...shape,
        featureName: f.name,
        vertices: shape.rings.map((r) => r.map((p) => project(p))),
        whiteFrame: false,
      })),
    );
    const classifiedInputs: ClassifiedShapeInput[] = rawShapes.map((s) => ({
      kind: s.kind,
      color: s.color,
      hasIcon: Boolean(s.icon),
      name: s.label?.text || s.featureName,
      vertices: s.vertices,
    }));
    const prelimShapes = rawShapes.map((s, idx) => {
      const whiteFrame = isWhiteFrameShape(classifiedInputs[idx]);
      const pointRoles = s.kind === 'Point'
        ? s.vertices.flatMap((ring) =>
            ring.map((v) => classifyPointRole([v[0], v[1]], classifiedInputs[idx], classifiedInputs)),
          )
        : undefined;
      return { ...s, whiteFrame, pointRoles };
    });

    // Identify main towers (e.g. J1, Z3, Z17) and associate surrounding rectangle corner points (e.g. 17.1, 17.1-1)
    const seenTowers = new Map<string, { id: string; name: string; num?: string; x: number; y: number; frameVertexCount: number }>();
    const byNum = new Map<string, { id: string; name: string; num?: string; x: number; y: number; frameVertexCount: number }[]>();
    for (const s of prelimShapes) {
      if (s.kind !== 'Point' || !s.vertices[0]?.[0]) continue;
      const name = (s.label?.text || s.featureName || '').trim();
      const num = parseMainTowerNumber(name);
      const isTower = Boolean(num) || (s.pointRoles?.[0] === 'tower' && Boolean(name) && !parseSubTowerNumber(name));
      if (!isTower || !name) continue;
      const id = name.toUpperCase();
      if (seenTowers.has(id)) continue;
      const [x, y] = s.vertices[0][0];
      const entry = { id, name, num, x, y, frameVertexCount: 0 };
      seenTowers.set(id, entry);
      if (num) {
        const list = byNum.get(num) ?? [];
        list.push(entry);
        byNum.set(num, list);
      }
    }
    // Fallback for non-tower KML/SHP files: include all Point features (or generic features if no points exist)
    const isTowerKml = seenTowers.size > 0;
    if (!isTowerKml) {
      let fallbackIdx = 0;
      for (const s of prelimShapes) {
        if (s.kind !== 'Point' || !s.vertices[0]?.[0]) continue;
        const rawName = (s.label?.text || s.featureName || '').trim() || `点位 ${++fallbackIdx}`;
        const id = rawName.toUpperCase();
        if (seenTowers.has(id)) continue;
        const [x, y] = s.vertices[0][0];
        seenTowers.set(id, { id, name: rawName, x, y, frameVertexCount: 0 });
      }
      if (!seenTowers.size) {
        let shapeIdx = 0;
        for (const s of prelimShapes) {
          const ring = s.vertices[0];
          if (!ring?.length) continue;
          const rawName = (s.featureName || '').trim() || `要素 ${++shapeIdx}`;
          const id = `SHAPE_${shapeIdx}_${rawName.toUpperCase()}`;
          if (seenTowers.has(id)) continue;
          const [x, y] = ring[Math.floor(ring.length / 2)];
          seenTowers.set(id, { id, name: rawName, x, y, frameVertexCount: 0 });
        }
      }
    }
    this.towerCatalog = [...seenTowers.values()].sort((a, b) => compareTowerNames(a.name, b.name));

    const findOwnerTower = (x: number, y: number, name: string): string | undefined => {
      const subNum = parseSubTowerNumber(name);
      if (subNum) {
        const candidates = byNum.get(subNum);
        if (candidates?.length) {
          let best = candidates[0];
          let bestSq = Infinity;
          for (const c of candidates) {
            const dSq = (x - c.x) ** 2 + (y - c.y) ** 2;
            if (dSq < bestSq) { bestSq = dSq; best = c; }
          }
          if (bestSq <= 80 * 80) return best.id;
        }
      }
      let bestId: string | undefined;
      let bestSq = 35 * 35;
      for (const t of this.towerCatalog) {
        const dSq = (x - t.x) ** 2 + (y - t.y) ** 2;
        if (dSq <= bestSq) { bestSq = dSq; bestId = t.id; }
      }
      return bestId;
    };

    // Collect named Point positions so unnamed twin Placemarks exported by CAD/Ovi (~0.2-0.8m away) are suppressed cleanly
    const namedPointPositions: [number, number][] = [];
    for (const s of prelimShapes) {
      if (s.kind !== 'Point' || !s.vertices[0]?.[0]) continue;
      const name = (s.label?.text || s.featureName || '').trim();
      if (name) namedPointPositions.push([s.vertices[0][0][0], s.vertices[0][0][1]]);
    }
    const unnamedDupRadiusSq = 0.8 * 0.8;
    const isNearNamedPoint = (x: number, y: number): boolean => {
      for (const [nx, ny] of namedPointPositions) {
        if ((x - nx) ** 2 + (y - ny) ** 2 <= unnamedDupRadiusSq) return true;
      }
      return false;
    };

    this.shapes = prelimShapes.map((s) => {
      if (s.kind !== 'Point' || !s.vertices[0]?.[0]) return s;
      const name = (s.label?.text || s.featureName || '').trim();
      const [x, y] = s.vertices[0][0];
      if (!name && isNearNamedPoint(x, y)) {
        return { ...s, duplicateUnnamed: true };
      }
      const id = name.toUpperCase();
      if (seenTowers.has(id)) {
        return { ...s, towerId: id, isFrameChild: false };
      }
      if (!isTowerKml) return s;
      const ownerId = findOwnerTower(x, y, name);
      if (ownerId) {
        const owner = seenTowers.get(ownerId);
        if (owner) owner.frameVertexCount++;
        return { ...s, towerId: ownerId, isFrameChild: true };
      }
      return s;
    });
  }

  get hasTowerGroups(): boolean {
    return this.towerCatalog.some((t) => Boolean(t.num) || t.frameVertexCount > 0);
  }

  getTowerGroups(): TowerGroupInfo[] {
    return this.towerCatalog.map((t) => ({
      id: t.id,
      name: t.name,
      point: this.towerPositions.get(t.id) ?? [t.x, t.y, 0],
      frameVertexCount: t.frameVertexCount,
    }));
  }

  getTowerPoint(towerId: string): XYZ | undefined {
    return this.towerPositions.get(towerId.toUpperCase());
  }

  get usesTerrain() {
    return this.shapes.some((s) => s.mode !== '绝对高度');
  }

  getSceneBoundsXY(): { minX: number; maxX: number; minY: number; maxY: number } | undefined {
    let minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for (const shape of this.shapes) {
      for (const ring of shape.vertices) {
        for (const [x, y] of ring) {
          if (x < minX) minX = x;
          if (x > maxX) maxX = x;
          if (y < minY) minY = y;
          if (y > maxY) maxY = y;
        }
      }
    }
    if (!Number.isFinite(minX)) return undefined;
    return { minX, maxX, minY, maxY };
  }

  getSamplePointsXY(): [number, number][] {
    const pts: [number, number][] = [];
    for (const shape of this.shapes) {
      for (const ring of shape.vertices) {
        const dense = shape.kind === 'Point'
          ? ring
          : densifyRingXY(ring, shape.kind === 'Polygon', 1.0, 800);
        for (const [x, y] of dense) pts.push([x, y]);
      }
    }
    return pts;
  }

  async loadIcons(signal?: AbortSignal) {
    for (const blob of new Set(this.shapes.map((s) => s.icon))) {
      if (!blob) continue;
      const bitmap = await createImageBitmap(blob);
      if (signal?.aborted) { bitmap.close(); return; }
      const canvas = document.createElement('canvas');
      canvas.width = bitmap.width;
      canvas.height = bitmap.height;
      canvas.getContext('2d')!.drawImage(bitmap, 0, 0);
      bitmap.close();
      const texture = new pc.Texture(this.app.graphicsDevice, { mipmaps: false, flipY: false, name: 'vector-icon-' + this.textures.size });
      texture.setSource(canvas);
      this.textures.set(blob, texture);
    }
  }

  private clearLabelAtlas() {
    this.labelTextures.forEach((t) => t.destroy());
    this.labelTextures = [];
    this.labelGlyphs.clear();
  }

  private buildLabelAtlas(specs: RenderLabelSpec[]) {
    this.clearLabelAtlas();
    const unique = new Map<string, { title: string; subtitle: string; color: string; fontPx: number }>();
    for (const spec of specs) {
      const title = normalizeLabelText(spec.title);
      const subtitle = normalizeLabelText(spec.subtitle ?? '');
      if (!title && !subtitle) continue;
      const key = renderLabelKey(spec);
      if (!unique.has(key)) {
        unique.set(key, { title, subtitle, color: spec.color, fontPx: labelFontSize(spec.scale) });
      }
    }
    if (!unique.size) return;
    const targetCanvas = this.app.graphicsDevice.canvas;
    const actualDpr = targetCanvas.clientWidth > 0 ? this.app.graphicsDevice.width / targetCanvas.clientWidth : (typeof window !== 'undefined' ? window.devicePixelRatio || 1 : 1);
    const dpr = Math.min(Math.max(actualDpr, 1), 2);
    this.labelDpr = dpr;
    const measureCanvas = document.createElement('canvas');
    const measureCtx = measureCanvas.getContext('2d')!;
    const maxTextPx = Math.round(MAX_LABEL_CSS_WIDTH * dpr);

    interface Item {
      key: string;
      displayTitle: string;
      displaySubtitle: string;
      color: string;
      titleFont: string;
      subtitleFont: string;
      titleHeight: number;
      subtitleHeight: number;
      lineGap: number;
      padX: number;
      padY: number;
      width: number;
      height: number;
    }

    const items: Item[] = [];
    for (const [key, entry] of unique) {
      const titleFont = `600 ${Math.round(entry.fontPx * dpr)}px ${LABEL_FONT_FAMILY}`;
      const subPx = Math.max(10, Math.round(entry.fontPx * 0.8));
      const subtitleFont = `500 ${Math.round(subPx * dpr)}px ${COORD_FONT_FAMILY}`;
      measureCtx.font = titleFont;
      const displayTitle = entry.title ? truncateText(measureCtx, entry.title, maxTextPx) : '';
      const titleWidth = displayTitle ? measureCtx.measureText(displayTitle).width : 0;
      measureCtx.font = subtitleFont;
      const displaySubtitle = entry.subtitle ? truncateText(measureCtx, entry.subtitle, maxTextPx) : '';
      const subtitleWidth = displaySubtitle ? measureCtx.measureText(displaySubtitle).width : 0;
      const textWidth = Math.max(titleWidth, subtitleWidth);
      const padX = Math.max(6, Math.round(entry.fontPx * 0.5)) * dpr;
      const padY = Math.max(3, Math.round(entry.fontPx * 0.25)) * dpr;
      const titleHeight = displayTitle ? Math.round(entry.fontPx * 1.25 * dpr) : 0;
      const subtitleHeight = displaySubtitle ? Math.round(subPx * 1.3 * dpr) : 0;
      const lineGap = displayTitle && displaySubtitle ? Math.round(2 * dpr) : 0;
      const width = Math.min(MAX_ATLAS_SIZE - LABEL_PADDING * 2, Math.max(2, Math.ceil((textWidth + padX * 2) / 2) * 2));
      const height = Math.min(MAX_ATLAS_SIZE - LABEL_PADDING * 2, Math.max(2, Math.ceil((titleHeight + subtitleHeight + lineGap + padY * 2) / 2) * 2));
      items.push({
        key,
        displayTitle,
        displaySubtitle,
        color: entry.color,
        titleFont,
        subtitleFont,
        titleHeight,
        subtitleHeight,
        lineGap,
        padX,
        padY,
        width,
        height,
      });
    }

    interface Placed extends Item { x: number; y: number; }
    const pages: { items: Placed[]; width: number; height: number }[] = [];
    let current: { items: Placed[]; width: number; height: number } = { items: [], width: 0, height: 0 };
    let cursorX = LABEL_PADDING, cursorY = LABEL_PADDING, rowHeight = 0;
    const flush = () => {
      if (!current.items.length) return;
      pages.push({ items: current.items, width: Math.max(1, current.width + LABEL_PADDING), height: Math.max(1, cursorY + rowHeight + LABEL_PADDING) });
      current = { items: [], width: 0, height: 0 };
      cursorX = LABEL_PADDING; cursorY = LABEL_PADDING; rowHeight = 0;
    };
    for (const item of items) {
      if (cursorX + item.width + LABEL_PADDING > MAX_ATLAS_SIZE) {
        cursorX = LABEL_PADDING;
        cursorY += rowHeight + LABEL_PADDING;
        rowHeight = 0;
      }
      if (cursorY + item.height + LABEL_PADDING > MAX_ATLAS_SIZE) {
        flush();
      }
      current.items.push({ ...item, x: cursorX, y: cursorY });
      current.width = Math.max(current.width, cursorX + item.width);
      cursorX += item.width + LABEL_PADDING;
      rowHeight = Math.max(rowHeight, item.height);
    }
    flush();

    pages.forEach((page, pageIndex) => {
      const canvas = document.createElement('canvas');
      canvas.width = page.width;
      canvas.height = page.height;
      const ctx = canvas.getContext('2d')!;
      ctx.clearRect(0, 0, page.width, page.height);
      const strokeInset = 0.5 * dpr;
      const radius = 4 * dpr;
      for (const item of page.items) {
        ctx.save();
        roundedRect(ctx, item.x + strokeInset, item.y + strokeInset, item.width - strokeInset * 2, item.height - strokeInset * 2, radius);
        ctx.fillStyle = 'rgba(8,14,24,0.88)';
        ctx.fill();
        ctx.lineWidth = Math.max(1, dpr);
        ctx.strokeStyle = item.displaySubtitle ? 'rgba(125,211,252,0.6)' : 'rgba(210,232,255,0.45)';
        ctx.stroke();
        ctx.textAlign = item.displaySubtitle ? 'left' : 'center';
        ctx.textBaseline = 'middle';
        ctx.shadowColor = 'rgba(0,0,0,0.85)';
        ctx.shadowBlur = 1.5 * dpr;
        const textX = item.displaySubtitle ? item.x + item.padX : item.x + item.width / 2;
        let topY = item.y + item.padY;
        if (item.displayTitle) {
          ctx.font = item.titleFont;
          ctx.fillStyle = hexRgbaToCss(item.color);
          ctx.fillText(item.displayTitle, textX, topY + item.titleHeight / 2 + 0.5 * dpr);
          topY += item.titleHeight + item.lineGap;
        }
        if (item.displaySubtitle) {
          ctx.font = item.subtitleFont;
          ctx.fillStyle = '#7dd3fc';
          ctx.fillText(item.displaySubtitle, textX, topY + item.subtitleHeight / 2 + 0.5 * dpr);
        }
        ctx.restore();
        this.labelGlyphs.set(item.key, {
          page: pageIndex,
          u0: item.x / page.width,
          v0: item.y / page.height,
          u1: (item.x + item.width) / page.width,
          v1: (item.y + item.height) / page.height,
          width: item.width,
          height: item.height,
        });
      }
      const texture = new pc.Texture(this.app.graphicsDevice, {
        mipmaps: false,
        flipY: false,
        minFilter: pc.FILTER_LINEAR,
        magFilter: pc.FILTER_LINEAR,
        addressU: pc.ADDRESS_CLAMP_TO_EDGE,
        addressV: pc.ADDRESS_CLAMP_TO_EDGE,
        name: 'vector-label-atlas-' + pageIndex,
      });
      texture.setSource(canvas);
      this.labelTextures.push(texture);
    });
  }

  rebuild(ground: GroundHeight, toLocal?: (point: pc.Vec3) => void, surfaceSampler?: SurfaceHeightSampler) {
    const groups = new Map<string, { positions: number[]; indices: number[]; type: number; color: string; texture?: pc.Texture }>();
    const labelPlacements: {
      pos: pc.Vec3;
      spec: RenderLabelSpec;
      hasIcon: boolean;
      iconScale?: number;
      isLine?: boolean;
      labelStyle?: TowerLabelStyle;
      labelOffset?: number;
    }[] = [];
    this.towerPositions.clear();
    const min = new pc.Vec3(Infinity, Infinity, Infinity), max = new pc.Vec3(-Infinity, -Infinity, -Infinity);
    const effectiveMode: GaussianProjectionMode = !this.options.projectToGaussian
      ? 'off'
      : this.options.projectionMode === 'off'
        ? 'points-and-straight-lines'
        : this.options.projectionMode;
    const projectSurface = Boolean(effectiveMode !== 'off' && surfaceSampler);
    let projectedVertices = 0;
    let totalVertices = 0;
    let towerPoints = 0;
    let whiteFramePoints = 0;

    for (const shape of this.shapes) {
      const lift = shape.kind === 'Point' ? 0.05 : shape.kind === 'LineString' ? 0.03 : 0.015;
      const projectThisShape = projectSurface && (shape.kind === 'Point' || effectiveMode !== 'points-only');
      const densifyThisShape =
        projectThisShape &&
        shape.kind !== 'Point' &&
        (effectiveMode === 'points-and-smooth-lines' || effectiveMode === 'ground-under-canopy');
      const resolvedRings = shape.vertices.map((rawRing, ringIndex) => {
        const denseRing = densifyThisShape
          ? densifyRingXY(rawRing, shape.kind === 'Polygon', 1.5, 500)
          : rawRing;
        const sampledItems = denseRing.map(([x, y, z], vertexIndex) => {
          totalVertices++;
          let finalZ: number;
          let hitGaussian = false;
          const sampled = projectThisShape ? surfaceSampler!(x, y) : undefined;
          if (sampled !== undefined && Number.isFinite(sampled)) {
            projectedVertices++;
            hitGaussian = true;
            finalZ = sampled + lift;
          } else {
            const srcRing = shape.rings[ringIndex];
            const srcVertex = !densifyThisShape ? srcRing[vertexIndex] : undefined;
            if (shape.mode === '绝对高度') {
              finalZ = z;
            } else {
              const [lon, lat] = srcVertex ? [srcVertex[0], srcVertex[1]] : sceneToGeographic(this.base, x, y);
              const relH = srcVertex ? srcVertex[2] : z + this.base.offset[2];
              finalZ = ground(lon, lat) + (shape.mode === '相对地面' ? relH : 0);
            }
          }
          return { x, y, finalZ, hitGaussian };
        });

        if (densifyThisShape && sampledItems.length >= 3 && sampledItems.some((item) => item.hitGaussian)) {
          const smoothedZ = smoothProjectedHeights(
            sampledItems.map((item) => item.finalZ),
            shape.kind === 'Polygon',
          );
          for (let i = 0; i < sampledItems.length; i++) {
            sampledItems[i].finalZ = smoothedZ[i];
          }
        }

        return sampledItems.map(({ x, y, finalZ }) => {
          const offsetZ = finalZ + (Number.isFinite(this.options.heightOffset) ? this.options.heightOffset : 0);
          const sceneCoord: XYZ = [x, y, offsetZ];
          const v = new pc.Vec3(x, y, offsetZ);
          toLocal?.(v);
          min.min(v);
          max.max(v);
          return { v, sceneCoord };
        });
      });

      const rings = resolvedRings.map((r) => r.map((item) => item.v));
      const vertices = rings.flat();
      const batch = (type: number, color: string, indices: number[]) => {
        const texture = shape.icon && type === pc.PRIMITIVE_POINTS ? this.textures.get(shape.icon) : undefined;
        const key = [type, color, texture?.name].join('/');
        let g = groups.get(key);
        if (!g) { g = { type, color, positions: [], indices: [], texture }; groups.set(key, g); }
        const offset = g.positions.length / 3;
        for (const v of vertices) g.positions.push(v.x, v.y, v.z);
        for (const idx of indices) g.indices.push(offset + idx);
      };

      if (shape.kind === 'Point') {
        if (shape.duplicateUnnamed) continue;
        const override = shape.towerId ? this.options.towerOverrides?.[shape.towerId] : undefined;
        if (shape.towerId && !shape.isFrameChild && resolvedRings[0]?.[0]) {
          const p = resolvedRings[0][0].v;
          this.towerPositions.set(shape.towerId, [p.x, p.y, p.z]);
        }
        if (override?.visible === false) continue;
        if (shape.iconScale !== 0) batch(pc.PRIMITIVE_POINTS, shape.color, vertices.map((_, i) => i));
        let pointIdx = 0;
        for (const ring of resolvedRings) {
          for (const item of ring) {
            const role: PointRole = shape.pointRoles?.[pointIdx] ?? 'normal';
            if (role === 'tower') towerPoints++;
            else if (role === 'white-frame') whiteFramePoints++;

            if (!shape.isFrameChild && override?.labelStyle === 'hidden') {
              pointIdx++;
              continue;
            }

            const showCoords = shape.isFrameChild
              ? (override?.showFrameVertices !== undefined
                  ? override.showFrameVertices
                  : this.options.coordLabelMode === 'all')
              : shouldShowPointCoords(role, this.options.coordLabelMode);
            const subtitle = showCoords
              ? formatVectorPointCoords(
                  [item.sceneCoord[0], item.sceneCoord[1], item.sceneCoord[2] - (projectSurface ? lift : 0)],
                  this.base,
                  this.options.coordFormat,
                )
              : undefined;
            const title = shape.label?.text ?? (subtitle ? shape.featureName : '');
            if (title || subtitle) {
              labelPlacements.push({
                pos: item.v,
                spec: {
                  title,
                  subtitle,
                  color: shape.label?.color ?? '#ffffffff',
                  scale: shape.label?.scale ?? 1,
                },
                hasIcon: Boolean(shape.icon),
                iconScale: shape.iconScale,
                labelStyle: !shape.isFrameChild ? override?.labelStyle : undefined,
                labelOffset: !shape.isFrameChild ? override?.labelOffset : undefined,
              });
            }
            pointIdx++;
          }
        }
        continue;
      }

      const firstRing = resolvedRings[0];
      if (firstRing?.length) {
        const midItem = firstRing[Math.floor(firstRing.length / 2)];
        for (const t of this.towerCatalog) {
          if (!this.towerPositions.has(t.id) && Math.hypot(t.x - midItem.sceneCoord[0], t.y - midItem.sceneCoord[1]) < 1e-3) {
            this.towerPositions.set(t.id, [midItem.v.x, midItem.v.y, midItem.v.z]);
          }
        }
      }
      let offset = 0;
      const edges: number[] = [], holes: number[] = [];
      for (const ring of rings) {
        if (offset) holes.push(offset);
        for (let i = 1; i < ring.length; i++) edges.push(offset + i - 1, offset + i);
        if (shape.kind === 'Polygon' && ring.length > 2 && !ring[0].equals(ring[ring.length - 1])) {
          edges.push(offset + ring.length - 1, offset);
        }
        offset += ring.length;
      }
      batch(pc.PRIMITIVE_LINES, shape.color, edges);
      if (shape.kind === 'Polygon' && !shape.fill.endsWith('00')) {
        batch(pc.PRIMITIVE_TRIANGLES, shape.fill, earcut(resolvedRings.flatMap((r) => r.flatMap((item) => [item.sceneCoord[0], item.sceneCoord[1]])), holes));
      }
      if (shape.kind === 'LineString' && this.options.showLineLabels && !shape.whiteFrame && shape.featureName.trim()) {
        const primaryRing = resolvedRings[0]?.map((item) => [item.v.x, item.v.y, item.v.z] as XYZ);
        const mid = primaryRing && polylineMidpoint(primaryRing);
        if (mid) {
          labelPlacements.push({
            pos: new pc.Vec3(mid[0], mid[1], mid[2]),
            spec: {
              title: shape.featureName,
              color: '#f8fafcff',
              scale: 0.9,
            },
            hasIcon: false,
            iconScale: 0,
            isLine: true,
          });
        }
      }
    }

    this.lastStats = { projectedVertices, totalVertices, towerPoints, whiteFramePoints };

    // Deduplicate overlapping labels at nearly identical positions (e.g. duplicate KML Placemarks at the same tower base)
    const dedupedLabels: typeof labelPlacements = [];
    for (const item of labelPlacements) {
      const normTitle = normalizeLabelText(item.spec.title);
      const dupIdx = dedupedLabels.findIndex(
        (existing) =>
          normalizeLabelText(existing.spec.title) === normTitle &&
          Math.hypot(existing.pos.x - item.pos.x, existing.pos.y - item.pos.y) <= 0.5,
      );
      if (dupIdx >= 0) {
        if (!dedupedLabels[dupIdx].spec.subtitle && item.spec.subtitle) {
          dedupedLabels[dupIdx] = item;
        }
        continue;
      }
      dedupedLabels.push(item);
    }

    this.buildLabelAtlas(dedupedLabels.map((p) => p.spec));

    const labelBatches = new Map<number, { positions: number[]; uvs: number[]; offsets: number[]; indices: number[] }>();
    const leaderPositions: number[] = [];
    const leaderOffsets: number[] = [];
    const leaderIndices: number[] = [];

    for (const item of dedupedLabels) {
      const glyph = this.labelGlyphs.get(renderLabelKey(item.spec));
      if (!glyph) continue;
      let lb = labelBatches.get(glyph.page);
      if (!lb) { lb = { positions: [], uvs: [], offsets: [], indices: [] }; labelBatches.set(glyph.page, lb); }

      let x0: number, x1: number, y0: number, y1: number;
      const useSideLabel =
        item.labelStyle === 'side' ? true : item.labelStyle === 'above' ? false : this.options.sideLabel;
      if (useSideLabel) {
        const rawOffset = item.labelOffset ?? this.options.sideLabelOffset;
        const baseOffset = Math.min(Math.max(Number(rawOffset) || 64, 8), 240);
        const factor = item.spec.subtitle ? 1 : item.isLine ? 0.35 : 0.4;
        const sideX = Math.round(Math.max(12, baseOffset * factor) * this.labelDpr);
        const sideY = Math.round(Math.max(10, baseOffset * factor * 0.75) * this.labelDpr);
        x0 = sideX;
        x1 = sideX + glyph.width;
        y0 = sideY;
        y1 = sideY + glyph.height;

        // Crisp single-pixel screen-space leader line from anchor (0, 0) to bottom-left of label box (x0, y0)
        if (Math.hypot(x0, y0) > 1) {
          const baseIdx = leaderPositions.length / 3;
          const v = item.pos;
          leaderPositions.push(v.x, v.y, v.z, v.x, v.y, v.z);
          leaderOffsets.push(0, 0, x0, y0);
          leaderIndices.push(baseIdx, baseIdx + 1);
        }
      } else {
        x0 = -glyph.width / 2;
        x1 = glyph.width / 2;
        const markerGap = item.iconScale === 0 ? -glyph.height / 2 : (item.hasIcon ? 12 : 4) + Math.round(5 * this.labelDpr);
        y0 = markerGap;
        y1 = markerGap + glyph.height;
      }

      const v = item.pos;
      const base = lb.positions.length / 3;
      lb.positions.push(v.x, v.y, v.z, v.x, v.y, v.z, v.x, v.y, v.z, v.x, v.y, v.z);
      lb.uvs.push(glyph.u0, glyph.v1, glyph.u1, glyph.v1, glyph.u1, glyph.v0, glyph.u0, glyph.v0);
      lb.offsets.push(x0, y0, x1, y0, x1, y1, x0, y1);
      lb.indices.push(base, base + 1, base + 2, base, base + 2, base + 3);
    }

    this.draw?.destroy();
    this.materials.forEach((m) => m.destroy());
    this.materials = [];
    this.draw = new pc.Entity();
    this.root.addChild(this.draw);

    for (const g of groups.values()) {
      const mesh = new pc.Mesh(this.app.graphicsDevice);
      mesh.setPositions(g.positions);
      mesh.setIndices(g.indices);
      mesh.update(g.type);
      const mat = new pc.ShaderMaterial({
        uniqueName: 'VectorOverlay' + (g.texture ? 'Icon' : 'Color'),
        attributes: { aPosition: pc.SEMANTIC_POSITION },
        vertexGLSL: 'attribute vec3 aPosition; uniform mat4 matrix_model; uniform mat4 matrix_viewProjection; uniform float markerSize; void main(){gl_Position=matrix_viewProjection*matrix_model*vec4(aPosition,1.0); gl_Position.z-=0.000002*gl_Position.w; gl_PointSize=markerSize;}',
        fragmentGLSL: 'precision highp float; uniform vec4 tint; ' + (g.texture ? 'uniform sampler2D icon;' : '') + 'void main(){gl_FragColor=tint' + (g.texture ? '*texture2D(icon,gl_PointCoord)' : '') + '; if(gl_FragColor.a<0.01)discard;}',
      });
      mat.cull = pc.CULLFACE_NONE;
      mat.depthWrite = false;
      mat.blendType = pc.BLEND_NORMAL;
      mat.depthTest = this.depthTestEnabled;
      mat.setParameter('tint', new Float32Array([1, 3, 5, 7].map((i) => parseInt(g.color.slice(i, i + 2), 16) / 255)));
      mat.setParameter('markerSize', g.texture ? 24 : 8);
      if (g.texture) mat.setParameter('icon', g.texture);
      this.materials.push(mat);
      const child = new pc.Entity();
      const mi = new pc.MeshInstance(mesh, mat);
      mi.pick = false;
      mi.cull = false;
      child.addComponent('render', { layers: [this.renderLayerId], meshInstances: [mi] });
      this.draw.addChild(child);
    }

    if (leaderIndices.length) {
      const mesh = new pc.Mesh(this.app.graphicsDevice);
      mesh.setPositions(leaderPositions);
      mesh.setUvs(0, leaderOffsets);
      mesh.setIndices(leaderIndices);
      mesh.update(pc.PRIMITIVE_LINES);
      const mat = new pc.ShaderMaterial({
        uniqueName: 'VectorOverlayLeader',
        attributes: { aPosition: pc.SEMANTIC_POSITION, aOffset: pc.SEMANTIC_TEXCOORD0 },
        vertexGLSL: 'attribute vec3 aPosition; attribute vec2 aOffset; uniform mat4 matrix_model; uniform mat4 matrix_viewProjection; uniform vec4 screen_size; void main(){vec4 clip=matrix_viewProjection*matrix_model*vec4(aPosition,1.0); if(clip.w>0.0){clip.z-=0.000003*clip.w; vec2 ndc=clip.xy/clip.w; vec2 snapped=(floor(ndc*0.5*screen_size.xy+0.5)*2.0)/screen_size.xy; clip.xy=(snapped+aOffset*2.0/screen_size.xy)*clip.w;} gl_Position=clip;}',
        fragmentGLSL: 'precision highp float; void main(){gl_FragColor=vec4(0.68,0.88,1.0,0.88);}',
      });
      mat.cull = pc.CULLFACE_NONE;
      mat.depthWrite = false;
      mat.blendType = pc.BLEND_NORMAL;
      mat.depthTest = this.depthTestEnabled;
      this.materials.push(mat);
      const child = new pc.Entity();
      const mi = new pc.MeshInstance(mesh, mat);
      mi.pick = false;
      mi.cull = false;
      child.addComponent('render', { layers: [this.renderLayerId], meshInstances: [mi] });
      this.draw.addChild(child);
    }

    for (const [pageIndex, lb] of labelBatches) {
      const texture = this.labelTextures[pageIndex];
      if (!texture || !lb.indices.length) continue;
      const mesh = new pc.Mesh(this.app.graphicsDevice);
      mesh.setPositions(lb.positions);
      mesh.setUvs(0, lb.uvs);
      mesh.setUvs(1, lb.offsets);
      mesh.setIndices(lb.indices);
      mesh.update(pc.PRIMITIVE_TRIANGLES);
      const mat = new pc.ShaderMaterial({
        uniqueName: 'VectorOverlayLabel',
        attributes: { aPosition: pc.SEMANTIC_POSITION, aUv0: pc.SEMANTIC_TEXCOORD0, aOffset: pc.SEMANTIC_TEXCOORD1 },
        vertexGLSL: 'attribute vec3 aPosition; attribute vec2 aUv0; attribute vec2 aOffset; uniform mat4 matrix_model; uniform mat4 matrix_viewProjection; uniform vec4 screen_size; varying vec2 vUv; void main(){vUv=aUv0; vec4 clip=matrix_viewProjection*matrix_model*vec4(aPosition,1.0); if(clip.w>0.0){clip.z-=0.000004*clip.w; vec2 ndc=clip.xy/clip.w; vec2 snapped=(floor(ndc*0.5*screen_size.xy+0.5)*2.0)/screen_size.xy; clip.xy=(snapped+aOffset*2.0/screen_size.xy)*clip.w;} gl_Position=clip;}',
        fragmentGLSL: 'precision highp float; uniform sampler2D labelAtlas; varying vec2 vUv; void main(){vec4 c=texture2D(labelAtlas,vUv); if(c.a<0.01)discard; gl_FragColor=c;}',
      });
      mat.cull = pc.CULLFACE_NONE;
      mat.depthWrite = false;
      mat.blendType = pc.BLEND_NORMAL;
      mat.depthTest = this.depthTestEnabled;
      mat.setParameter('labelAtlas', texture);
      this.materials.push(mat);
      const child = new pc.Entity();
      const mi = new pc.MeshInstance(mesh, mat);
      mi.pick = false;
      mi.cull = false;
      child.addComponent('render', { layers: [this.renderLayerId], meshInstances: [mi] });
      this.draw.addChild(child);
    }

    if (Number.isFinite(min.x)) this.bounds.setMinMax(min, max);
  }

  destroy() {
    this.root.destroy();
    this.materials.forEach((m) => m.destroy());
    this.textures.forEach((t) => t.destroy());
    this.clearLabelAtlas();
  }
}
