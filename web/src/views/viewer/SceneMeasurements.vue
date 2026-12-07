<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import type {
  GaussianViewer,
  MeasurementOverlayLine,
  MeasurementOverlayPolygon,
  MeasurementPickHit,
} from '../../engine/modules/GaussianViewer';
import type { XYZ } from '../../coordinate-math';
import type { GeoOrigin } from './viewer-origin';
import {
  computeAreaMetrics,
  computeDistanceMetrics,
  computeElevationMetrics,
  formatArea,
  formatElevation,
  formatLength,
  formatSignedLength,
  layoutMeasurementCallouts,
  type CalloutLayoutItem,
  type CalloutLayoutResult,
  type ElevationLayerMeta,
  type MeasurementRecord,
  type MeasurementToolMode,
  type MeasurementVertex,
} from './measurement-math';

interface ScreenPoint {
  x: number;
  y: number;
}

interface LeaderOverlayLine {
  id: string;
  anchor: ScreenPoint;
  elbow: ScreenPoint;
  attach: ScreenPoint;
  draft: boolean;
  active: boolean;
}

interface DistanceOverlayItem {
  id: string;
  draft: boolean;
  editing: boolean;
  editingVertexIndex: number | null;
  vertexCount: number;
  vertices: (ScreenPoint | undefined)[];
  segments: { screen: ScreenPoint; label: string; leader?: CalloutLayoutResult }[];
  endScreen?: ScreenPoint;
  leader?: CalloutLayoutResult;
  totalSpatial: string;
  totalHorizontal: string;
  deltaZ: string;
  copyText: string;
  multiSegment: boolean;
}

interface AreaOverlayItem {
  id: string;
  draft: boolean;
  editing: boolean;
  editingVertexIndex: number | null;
  vertexCount: number;
  vertices: (ScreenPoint | undefined)[];
  labelScreen?: ScreenPoint;
  leader?: CalloutLayoutResult;
  horizontalArea: string;
  surfaceArea?: string;
  perimeter: string;
  maxDeltaZ: string;
  estimated: boolean;
  warning?: string;
  copyText: string;
}

interface ManagerItem {
  id: string;
  kind: 'distance' | 'area' | 'elevation';
  kindLabel: string;
  name: string;
  summary: string;
  visible: boolean;
  editable: boolean;
  editing: boolean;
}

interface ElevationOverlayItem {
  id: string;
  screen?: ScreenPoint;
  leader?: CalloutLayoutResult;
  valueLabel: string;
  valueText: string;
  deltaLabel?: string;
  deltaText?: string;
  isReference: boolean;
  copyText: string;
}

const props = defineProps<{
  canvas: HTMLCanvasElement;
  engine: () => GaussianViewer | undefined;
  mode: MeasurementToolMode | null;
  models: ElevationLayerMeta[];
  sceneBase?: GeoOrigin;
  embedded?: boolean;
  embeddedTarget?: string;
  embeddedActive?: boolean;
}>();

const emit = defineEmits<{
  exit: [];
  'count-change': [count: number];
  'hint-change': [text: string];
  notice: [text: string];
  'request-open': [];
}>();

const records = reactive<MeasurementRecord[]>([]);
const draftVertices = reactive<MeasurementVertex[]>([]);
const referenceElevationId = ref<string | null>(null);
const xray = ref(true);
const showLeaders = ref(false);
const activeCardId = ref<string | null>(null);
const editingRecordId = ref<string | null>(null);
const editingVertexIndex = ref<number | null>(null);
const managerOpen = ref(false);
const managerDismissedByUser = ref(false);
const draggingVertex = ref(false);
const dragScreenPos = ref<ScreenPoint | null>(null);
const renamingRecordId = ref<string | null>(null);
const renamingDraft = ref('');
const renameInputRef = ref<HTMLInputElement | HTMLInputElement[] | null>(null);

const isEditingPath = computed(() => Boolean(editingRecordId.value));
const isPicking = computed(() => Boolean(props.mode && !isEditingPath.value));
const allVisible = computed(() => records.length > 0 && records.every((r) => r.visible !== false));

const hoverHit = ref<MeasurementPickHit | undefined>(undefined);
const hoverPreviewText = ref('');

const distanceCards = ref<DistanceOverlayItem[]>([]);
const areaCards = ref<AreaOverlayItem[]>([]);
const elevationCards = ref<ElevationOverlayItem[]>([]);
const leaderLines = ref<LeaderOverlayLine[]>([]);
const managerItems = ref<ManagerItem[]>([]);

const modelMap = computed(() => {
  const map = new Map<number, ElevationLayerMeta>();
  for (const m of props.models) map.set(m.id, m);
  return map;
});

const hasConfirmedMetricUnit = computed(() => {
  if (props.sceneBase) return true;
  return props.models.some((m) => Boolean(m.origin));
});

const modeLabel = computed(() => {
  if (isEditingPath.value) return '编辑路径';
  if (props.mode === 'distance') return '距离测量';
  if (props.mode === 'area') return '面积测量';
  if (props.mode === 'elevation') return '标高查询';
  return '';
});

const modeHint = computed(() => {
  if (isEditingPath.value) {
    return editingVertexIndex.value !== null
      ? '拖拽或左键点击模型表面更新点位 · Esc / 右键取消 · Delete 删点'
      : '拖拽或点击顶点修改位置 · 右键顶点删点 · Enter / Esc 完成编辑';
  }
  if (props.mode === 'distance') {
    return draftVertices.length < 2
      ? '左键依次选点（至少 2 点）· Backspace 撤销'
      : '继续左键加点 · Enter / 右键确认后可继续绘制下一条';
  }
  if (props.mode === 'area') {
    return draftVertices.length < 3
      ? '左键依次选点（至少 3 点）· Backspace 撤销'
      : '继续加点 · 点击起点 / Enter / 右键短按闭合完成';
  }
  if (props.mode === 'elevation') {
    return '悬停预览高程 · 左键单击落针固定（可连续多点对比）';
  }
  return '';
});

const statusGuideText = computed(() =>
  modeLabel.value && modeHint.value ? `${modeLabel.value}：${modeHint.value}` : '',
);

watch(
  statusGuideText,
  (text) => emit('hint-change', text),
  { immediate: true },
);

const canFinishDraft = computed(() => {
  if (props.mode === 'distance') return draftVertices.length >= 2;
  if (props.mode === 'area') return draftVertices.length >= 3;
  return false;
});

const canUndoDraft = computed(() => (props.mode === 'distance' || props.mode === 'area') && draftVertices.length > 0);

let pickRevision = 0;
let hoverRevision = 0;
let hoverTimer: ReturnType<typeof setTimeout> | undefined;
let readingHover = false;
let pointerPos: { x: number; y: number } | undefined;
let lastCameraPose = '';
let lastWorldSignature = '';
let overlayDirty = true;
let rafId = 0;
let occludedKeys = new Set<string>();
let lastOccSignature = '';
let occCheckInFlight = false;
let occCheckTimer: ReturnType<typeof setTimeout> | undefined;
let pendingOccSample: { signature: string; keys: string[]; points: XYZ[] } | undefined;

function clearHover() {
  hoverRevision++;
  if (hoverTimer !== undefined) {
    clearTimeout(hoverTimer);
    hoverTimer = undefined;
  }
  pointerPos = undefined;
  hoverHit.value = undefined;
  hoverPreviewText.value = '';
  overlayDirty = true;
}

watch(
  () => records.length,
  (count, prev) => {
    emit('count-change', count);
    if (count > 0 && (prev ?? 0) === 0 && !managerDismissedByUser.value) {
      managerOpen.value = true;
    } else if (count === 0) {
      managerDismissedByUser.value = false;
    }
  },
  { immediate: true },
);

// Clean up measurements tied to unloaded layers
watch(
  () => props.models.map((m) => m.id).join(','),
  () => {
    const validIds = new Set(props.models.map((m) => m.id));
    for (let i = records.length - 1; i >= 0; i--) {
      const rec = records[i];
      const broken =
        rec.kind === 'elevation'
          ? !validIds.has(rec.vertex.layerId)
          : rec.vertices.some((v) => !validIds.has(v.layerId));
      if (broken) {
        if (rec.id === referenceElevationId.value) referenceElevationId.value = null;
        records.splice(i, 1);
      }
    }
    if (draftVertices.some((v) => !validIds.has(v.layerId))) {
      draftVertices.splice(0, draftVertices.length);
    }
    overlayDirty = true;
  },
);

watch(
  () => props.mode,
  (next, prev) => {
    if (next !== prev) {
      draftVertices.splice(0, draftVertices.length);
      if (next !== null) {
        editingRecordId.value = null;
        editingVertexIndex.value = null;
        dragScreenPos.value = null;
        managerOpen.value = true;
        managerDismissedByUser.value = false;
      } else if (records.length === 0 && !editingRecordId.value) {
        managerOpen.value = false;
      }
      clearHover();
      pickRevision++;
      overlayDirty = true;
    }
    props.canvas.classList.toggle('measure-picking', isPicking.value || editingVertexIndex.value !== null);
  },
  { immediate: true },
);

watch([isPicking, editingVertexIndex], ([picking, editIdx]) => {
  props.canvas.classList.toggle('measure-picking', picking || editIdx !== null);
  if (!picking) clearHover();
  if (editIdx === null) dragScreenPos.value = null;
});

watch(xray, (val) => {
  if (val) {
    occludedKeys.clear();
    lastOccSignature = '';
    pendingOccSample = undefined;
    if (occCheckTimer !== undefined) {
      clearTimeout(occCheckTimer);
      occCheckTimer = undefined;
    }
  } else {
    lastOccSignature = '';
  }
  overlayDirty = true;
});

function scheduleOcclusionCheck(engine: GaussianViewer, signature: string, keys: string[], points: XYZ[]) {
  if (xray.value || !keys.length) {
    if (occludedKeys.size) occludedKeys.clear();
    lastOccSignature = signature;
    return;
  }
  if (signature === lastOccSignature && !pendingOccSample) return;
  pendingOccSample = { signature, keys, points };
  if (occCheckInFlight || occCheckTimer !== undefined) return;
  occCheckTimer = setTimeout(async () => {
    occCheckTimer = undefined;
    const job = pendingOccSample;
    pendingOccSample = undefined;
    if (!job || xray.value) return;
    occCheckInFlight = true;
    try {
      const flags = await engine.testPointsOccluded(job.points);
      if (xray.value) return;
      const next = new Set<string>();
      for (let i = 0; i < job.keys.length; i++) {
        if (flags[i]) next.add(job.keys[i]);
      }
      occludedKeys = next;
      lastOccSignature = job.signature;
    } finally {
      occCheckInFlight = false;
      const nextJob = pendingOccSample as { signature: string; keys: string[]; points: XYZ[] } | undefined;
      if (nextJob && !xray.value) {
        pendingOccSample = undefined;
        scheduleOcclusionCheck(engine, nextJob.signature, nextJob.keys, nextJob.points);
      }
    }
  }, 80);
}

function findExistingVertexSnap(clientX: number, clientY: number): MeasurementPickHit | undefined {
  const engine = props.engine();
  if (!engine) return undefined;
  const rect = props.canvas.getBoundingClientRect();
  const mx = clientX - rect.left;
  const my = clientY - rect.top;
  const SNAP_RADIUS = 12;
  let bestDist = SNAP_RADIUS;
  let bestHit: MeasurementPickHit | undefined;

  const testVertex = (v: MeasurementVertex) => {
    const world = resolveVertexWorld(engine, v);
    if (!world) return;
    const scr = engine.annotationScreen(world);
    if (!scr) return;
    const d = Math.hypot(scr.x - mx, scr.y - my);
    if (d < bestDist) {
      bestDist = d;
      bestHit = {
        layerId: v.layerId,
        point: world,
        localPoint: [...v.localPoint] as XYZ,
        source: v.source,
        snap: '已绘点',
        screen: { x: scr.x, y: scr.y },
      };
    }
  };

  for (const rec of records) {
    if (rec.visible === false) continue;
    if (rec.kind === 'elevation') {
      testVertex(rec.vertex);
    } else {
      for (let i = 0; i < rec.vertices.length; i++) {
        if (editingRecordId.value === rec.id && editingVertexIndex.value === i) continue;
        testVertex(rec.vertices[i]);
      }
    }
  }
  for (let i = 0; i < draftVertices.length; i++) {
    // In area mode with >= 3 points, clicking first vertex closes polygon; still allow snapping to it cleanly
    testVertex(draftVertices[i]);
  }
  return bestHit;
}

async function pickPointWithSnaps(clientX: number, clientY: number): Promise<MeasurementPickHit | undefined> {
  const existing = findExistingVertexSnap(clientX, clientY);
  if (existing) return existing;
  const engine = props.engine();
  return engine?.pickMeasurementPoint(clientX, clientY, true);
}

function scheduleHover() {
  if (!isPicking.value || !pointerPos || readingHover || hoverTimer !== undefined) return;
  hoverTimer = setTimeout(async () => {
    hoverTimer = undefined;
    const sample = pointerPos;
    if (!sample || !isPicking.value) return;
    const reqHover = hoverRevision;
    const reqPick = pickRevision;
    readingHover = true;
    try {
      const hit = await pickPointWithSnaps(sample.x, sample.y);
      if (reqHover !== hoverRevision || reqPick !== pickRevision || !pointerPos || !isPicking.value) return;
      if (Math.hypot(pointerPos.x - sample.x, pointerPos.y - sample.y) > 4) {
        hoverHit.value = undefined;
        hoverPreviewText.value = '';
        overlayDirty = true;
        return;
      }
      hoverHit.value = hit;
      updateHoverPreviewText(hit);
      overlayDirty = true;
    } catch {
      if (pointerPos === sample) {
        hoverHit.value = undefined;
        hoverPreviewText.value = '';
      }
    } finally {
      readingHover = false;
      if (pointerPos && pointerPos !== sample && isPicking.value) scheduleHover();
    }
  }, 25);
}

function updateHoverPreviewText(hit?: MeasurementPickHit) {
  if (!hit || !isPicking.value) {
    hoverPreviewText.value = '';
    return;
  }
  const sourceBadge =
    hit.snap === '已绘点'
      ? '已绘点'
      : hit.snap
        ? `${hit.source === 'gim' ? 'GIM' : '模型'} ${hit.snap}`
        : hit.source === 'gim'
          ? 'GIM 表面'
          : hit.source === 'mesh'
            ? '模型表面'
            : '高斯表面';
  if (editingRecordId.value && editingVertexIndex.value !== null) {
    hoverPreviewText.value = `${draggingVertex.value ? '松开确认' : '点击更新'}点 #${editingVertexIndex.value + 1} · ${sourceBadge}`;
    return;
  }
  if (props.mode === 'elevation') {
    const meta = modelMap.value.get(hit.layerId);
    const elev = computeElevationMetrics(hit.point, hit.localPoint, meta, props.sceneBase);
    hoverPreviewText.value = `${elev.valueLabel} ${formatElevation(elev.value, hasConfirmedMetricUnit.value)} · ${sourceBadge}`;
    return;
  }
  if (props.mode === 'distance' && draftVertices.length > 0) {
    const engine = props.engine();
    const last = draftVertices[draftVertices.length - 1];
    const lastWorld = engine?.annotationPosition(last.layerId, last.localPoint, false);
    if (lastWorld) {
      const segLen = Math.hypot(hit.point[0] - lastWorld[0], hit.point[1] - lastWorld[1], hit.point[2] - lastWorld[2]);
      const segDz = hit.point[2] - lastWorld[2];
      hoverPreviewText.value = `当前段 ${formatLength(segLen, hasConfirmedMetricUnit.value)} · 高差 ${formatSignedLength(segDz, hasConfirmedMetricUnit.value)}`;
      return;
    }
  }
  if (props.mode === 'area' && draftVertices.length >= 3) {
    const engine = props.engine();
    const first = draftVertices[0];
    const firstWorld = engine?.annotationPosition(first.layerId, first.localPoint, false);
    const firstScreen = firstWorld && engine?.annotationScreen(firstWorld);
    if (firstScreen && Math.hypot(hit.screen.x - firstScreen.x, hit.screen.y - firstScreen.y) <= 14) {
      hoverPreviewText.value = '点击起点闭合完成';
      return;
    }
  }
  hoverPreviewText.value = sourceBadge;
}

function toScreen(engine: GaussianViewer, point: XYZ): ScreenPoint | undefined {
  const s = engine.annotationScreen(point);
  if (!s) return undefined;
  return { x: Math.round(s.x * 2) / 2, y: Math.round(s.y * 2) / 2 };
}

function resolveVertexWorld(engine: GaussianViewer, vertex: MeasurementVertex): XYZ | undefined {
  const meta = modelMap.value.get(vertex.layerId);
  if (!meta?.visible) return undefined;
  return engine.annotationPosition(vertex.layerId, vertex.localPoint, false);
}

function syncFrame() {
  const engine = props.engine();
  if (!engine) {
    rafId = requestAnimationFrame(syncFrame);
    return;
  }

  const poseKey = engine.getCameraPoseKey();
  if (poseKey !== lastCameraPose) {
    lastCameraPose = poseKey;
    if (hoverHit.value) {
      hoverHit.value = undefined;
      hoverPreviewText.value = '';
      overlayDirty = true;
    }
  }

  const metric = hasConfirmedMetricUnit.value;
  const canvasRect = props.canvas.getBoundingClientRect();
  const viewW = canvasRect.width || window.innerWidth;
  const viewH = canvasRect.height || window.innerHeight;
  const isInViewport = (p?: ScreenPoint): p is ScreenPoint =>
    Boolean(p && p.x >= 0 && p.x <= viewW && p.y >= 0 && p.y <= viewH);
  const checkOccluded = (key: string) => !xray.value && occludedKeys.has(key);
  const occKeys: string[] = [];
  const occPoints: XYZ[] = [];
  const registerOccAnchor = (key: string, world: XYZ, scr?: ScreenPoint): ScreenPoint | undefined => {
    if (!isInViewport(scr)) return undefined;
    if (!xray.value) {
      occKeys.push(key);
      occPoints.push(world);
    }
    return checkOccluded(key) ? undefined : scr;
  };
  const lines: MeasurementOverlayLine[] = [];
  const polygons: MeasurementOverlayPolygon[] = [];
  const nextDistances: DistanceOverlayItem[] = [];
  const nextAreas: AreaOverlayItem[] = [];
  const nextElevations: ElevationOverlayItem[] = [];
  const nextManager: ManagerItem[] = [];
  let distIdx = 0;
  let areaIdx = 0;
  let elevIdx = 0;

  const worldSigParts: string[] = [xray.value ? '1' : '0'];

  // Reference elevation point (if any)
  let refData: { worldPoint: XYZ; layerMeta?: ElevationLayerMeta } | undefined;
  if (referenceElevationId.value) {
    const refRec = records.find((r) => r.kind === 'elevation' && r.id === referenceElevationId.value);
    if (refRec && refRec.kind === 'elevation') {
      const refWorld = resolveVertexWorld(engine, refRec.vertex);
      if (refWorld) {
        refData = { worldPoint: refWorld, layerMeta: modelMap.value.get(refRec.vertex.layerId) };
      }
    }
  }

  const pushDistanceItem = (
    id: string,
    verts: MeasurementVertex[],
    draft: boolean,
    previewPoint?: XYZ,
    overrideIndex?: number,
    overridePoint?: XYZ,
  ) => {
    const worlds: XYZ[] = [];
    for (let i = 0; i < verts.length; i++) {
      if (overrideIndex === i && overridePoint) {
        worlds.push(overridePoint);
        continue;
      }
      const w = resolveVertexWorld(engine, verts[i]);
      if (!w) return;
      worlds.push(w);
    }
    if (previewPoint) worlds.push(previewPoint);
    if (!worlds.length) return;

    for (const w of worlds) worldSigParts.push(`${w[0].toFixed(3)},${w[1].toFixed(3)},${w[2].toFixed(3)}`);

    const editing = !draft && editingRecordId.value === id;
    const metrics = computeDistanceMetrics(worlds);
    const style = draft || editing ? 'draft' : 'distance';
    for (const seg of metrics.segments) {
      lines.push({ start: seg.start, end: seg.end, style });
    }

    const screenVerts: (ScreenPoint | undefined)[] = [];
    for (let i = 0; i < worlds.length; i++) {
      const w = worlds[i];
      screenVerts.push(registerOccAnchor(`dv:${id}:${i}`, w, toScreen(engine, w)));
    }

    const segmentLabels: { screen: ScreenPoint; label: string }[] = [];
    if (metrics.segments.length >= 2) {
      for (let i = 0; i < metrics.segments.length; i++) {
        const seg = metrics.segments[i];
        const sp = registerOccAnchor(`ds:${id}:${i}`, seg.midpoint, toScreen(engine, seg.midpoint));
        if (sp) {
          segmentLabels.push({
            screen: sp,
            label: `${formatLength(seg.spatial, metric)} · 高差 ${formatSignedLength(seg.deltaZ, metric)}`,
          });
        }
      }
    }

    const endWorld = worlds.length >= 2 ? worlds[worlds.length - 1] : undefined;
    const endScreen = endWorld ? registerOccAnchor(`de:${id}`, endWorld, toScreen(engine, endWorld)) : undefined;
    const totalSpatial = formatLength(metrics.totalSpatial, metric);
    const totalHorizontal = formatLength(metrics.totalHorizontal, metric);
    const deltaZ = formatSignedLength(metrics.endToEndDeltaZ, metric);
    const multiSegment = metrics.segments.length >= 2;
    const copyText = multiSegment
      ? `累计长度: ${totalSpatial} | 累计水平: ${totalHorizontal} | 相对起点高差: ${deltaZ}`
      : `距离: ${totalSpatial} | 水平: ${totalHorizontal} | 高差: ${deltaZ}`;

    nextDistances.push({
      id,
      draft,
      editing,
      editingVertexIndex: editing ? editingVertexIndex.value : null,
      vertexCount: verts.length,
      vertices: screenVerts,
      segments: segmentLabels,
      endScreen,
      totalSpatial,
      totalHorizontal,
      deltaZ,
      copyText,
      multiSegment,
    });
  };

  const pushAreaItem = (
    id: string,
    verts: MeasurementVertex[],
    draft: boolean,
    previewPoint?: XYZ,
    overrideIndex?: number,
    overridePoint?: XYZ,
  ) => {
    const worlds: XYZ[] = [];
    for (let i = 0; i < verts.length; i++) {
      if (overrideIndex === i && overridePoint) {
        worlds.push(overridePoint);
        continue;
      }
      const w = resolveVertexWorld(engine, verts[i]);
      if (!w) return;
      worlds.push(w);
    }
    if (previewPoint) worlds.push(previewPoint);
    if (!worlds.length) return;

    for (const w of worlds) worldSigParts.push(`${w[0].toFixed(3)},${w[1].toFixed(3)},${w[2].toFixed(3)}`);

    const editing = !draft && editingRecordId.value === id;
    const style = draft || editing ? 'draft' : 'area';
    for (let i = 1; i < worlds.length; i++) {
      lines.push({ start: worlds[i - 1], end: worlds[i], style });
    }
    if (worlds.length >= 3) {
      lines.push({ start: worlds[worlds.length - 1], end: worlds[0], style });
    }

    const metrics = computeAreaMetrics(worlds);
    if (metrics.triangulationValid && metrics.triangles.length >= 3) {
      polygons.push({ vertices: worlds, triangles: metrics.triangles, draft: draft || editing });
    }

    const screenVerts: (ScreenPoint | undefined)[] = [];
    for (let i = 0; i < worlds.length; i++) {
      const w = worlds[i];
      screenVerts.push(registerOccAnchor(`av:${id}:${i}`, w, toScreen(engine, w)));
    }

    const labelScreen =
      worlds.length >= 3 ? registerOccAnchor(`al:${id}`, metrics.labelPoint, toScreen(engine, metrics.labelPoint)) : undefined;
    const horizontalArea = formatArea(metrics.horizontalArea, metric, true);
    const surfaceArea =
      metrics.surfaceArea !== undefined ? formatArea(metrics.surfaceArea, metric, false) : undefined;
    const perimeter = formatLength(metrics.perimeter, metric);
    const maxDeltaZ = formatLength(metrics.maxDeltaZ, metric);
    const copyText = surfaceArea
      ? `水平投影面积: ${horizontalArea} | 边界三角面面积${metrics.estimated ? '（估算）' : ''}: ${surfaceArea} | 周长: ${perimeter} | 最大高差: ${maxDeltaZ}`
      : `水平投影面积: ${horizontalArea} | 周长: ${perimeter} | 最大高差: ${maxDeltaZ}`;

    nextAreas.push({
      id,
      draft,
      editing,
      editingVertexIndex: editing ? editingVertexIndex.value : null,
      vertexCount: verts.length,
      vertices: screenVerts,
      labelScreen,
      horizontalArea,
      surfaceArea,
      perimeter,
      maxDeltaZ,
      estimated: metrics.estimated,
      warning: metrics.warning,
      copyText,
    });
  };

  for (const rec of records) {
    const visible = rec.visible !== false;
    if (rec.kind === 'distance') {
      distIdx++;
      const beforeLen = nextDistances.length;
      if (visible) {
        pushDistanceItem(rec.id, rec.vertices, false);
      }
      const created = visible && nextDistances.length > beforeLen ? nextDistances[nextDistances.length - 1] : undefined;
      let summary = `${rec.vertices.length} 点`;
      if (created) {
        summary = created.totalSpatial;
      } else {
        const ws = rec.vertices.map((v) => resolveVertexWorld(engine, v)).filter((w): w is XYZ => Boolean(w));
        if (ws.length >= 2) summary = formatLength(computeDistanceMetrics(ws).totalSpatial, metric);
      }
      nextManager.push({
        id: rec.id,
        kind: 'distance',
        kindLabel: '距',
        name: rec.name || `距离线 ${distIdx}`,
        summary,
        visible,
        editable: true,
        editing: editingRecordId.value === rec.id,
      });
    } else if (rec.kind === 'area') {
      areaIdx++;
      const beforeLen = nextAreas.length;
      if (visible) {
        pushAreaItem(rec.id, rec.vertices, false);
      }
      const created = visible && nextAreas.length > beforeLen ? nextAreas[nextAreas.length - 1] : undefined;
      let summary = `${rec.vertices.length} 点`;
      if (created) {
        summary = created.horizontalArea;
      } else {
        const ws = rec.vertices.map((v) => resolveVertexWorld(engine, v)).filter((w): w is XYZ => Boolean(w));
        if (ws.length >= 3) summary = formatArea(computeAreaMetrics(ws).horizontalArea, metric, true);
      }
      nextManager.push({
        id: rec.id,
        kind: 'area',
        kindLabel: '面',
        name: rec.name || `面积面 ${areaIdx}`,
        summary,
        visible,
        editable: true,
        editing: editingRecordId.value === rec.id,
      });
    } else if (rec.kind === 'elevation') {
      elevIdx++;
      const w = resolveVertexWorld(engine, rec.vertex);
      let summary = '--';
      if (w) {
        const meta = modelMap.value.get(rec.vertex.layerId);
        const isRef = referenceElevationId.value === rec.id;
        const elev = computeElevationMetrics(w, rec.vertex.localPoint, meta, props.sceneBase, isRef ? undefined : refData);
        const valueText = formatElevation(elev.value, metric);
        summary = valueText;
        if (visible) {
          worldSigParts.push(`${w[0].toFixed(3)},${w[1].toFixed(3)},${w[2].toFixed(3)}`);
          const deltaText = elev.deltaZ !== undefined ? formatSignedLength(elev.deltaZ, metric) : undefined;
          const copyText = deltaText
            ? `${elev.valueLabel}: ${valueText}（${elev.datumLabel}） | ${elev.deltaLabel}: ${deltaText}`
            : `${elev.valueLabel}: ${valueText}（${elev.datumLabel}）`;
          const elevScreen = registerOccAnchor(`ep:${rec.id}`, w, toScreen(engine, w));
          nextElevations.push({
            id: rec.id,
            screen: elevScreen,
            valueLabel: elev.valueLabel,
            valueText,
            deltaLabel: elev.deltaLabel,
            deltaText,
            isReference: isRef,
            copyText,
          });
        }
      }
      nextManager.push({
        id: rec.id,
        kind: 'elevation',
        kindLabel: '高',
        name: rec.name || `标高点 ${elevIdx}`,
        summary,
        visible,
        editable: false,
        editing: false,
      });
    }
  }

  // Draft preview
  if (!isEditingPath.value && props.mode === 'distance' && draftVertices.length > 0) {
    pushDistanceItem('__draft_distance__', draftVertices, true, hoverHit.value?.point);
  } else if (!isEditingPath.value && props.mode === 'area' && draftVertices.length > 0) {
    pushAreaItem('__draft_area__', draftVertices, true, hoverHit.value?.point);
  }

  // Optional leader-line callout layout with collision avoidance
  const nextLeaders: LeaderOverlayLine[] = [];
  if (showLeaders.value) {
    const calloutItems: CalloutLayoutItem[] = [];
    const metaMap = new Map<string, { draft: boolean; active: boolean }>();

    for (const item of nextDistances) {
      if (item.endScreen) {
        const key = `dist:${item.id}`;
        calloutItems.push({
          id: key,
          anchor: item.endScreen,
          width: item.multiSegment ? 228 : 196,
          height: 46,
          preferOffset: { x: 26, y: -38 },
        });
        metaMap.set(key, { draft: item.draft, active: activeCardId.value === item.id || item.editing });
      }
      for (let i = 0; i < item.segments.length; i++) {
        const seg = item.segments[i];
        const key = `seg:${item.id}:${i}`;
        calloutItems.push({
          id: key,
          anchor: seg.screen,
          width: 148,
          height: 24,
          preferOffset: { x: 18, y: -28 },
        });
        metaMap.set(key, { draft: item.draft || item.editing, active: activeCardId.value === item.id });
      }
    }

    for (const item of nextAreas) {
      if (item.labelScreen) {
        const key = `area:${item.id}`;
        const linesCount = 2 + (item.surfaceArea ? 1 : 0) + (item.warning ? 1 : 0) + 1;
        calloutItems.push({
          id: key,
          anchor: item.labelScreen,
          width: 210,
          height: 16 + linesCount * 16,
          preferOffset: { x: 28, y: -44 },
        });
        metaMap.set(key, { draft: item.draft, active: activeCardId.value === item.id || item.editing });
      }
    }

    for (const item of nextElevations) {
      if (item.screen) {
        const key = `elev:${item.id}`;
        calloutItems.push({
          id: key,
          anchor: item.screen,
          width: item.deltaText ? 172 : 156,
          height: item.deltaText ? 46 : 28,
          preferOffset: { x: 26, y: -36 },
        });
        metaMap.set(key, { draft: false, active: activeCardId.value === item.id || item.isReference });
      }
    }

    const layout = layoutMeasurementCallouts(calloutItems, {
      width: viewW,
      height: viewH,
    });

    const pushLeader = (key: string, res?: CalloutLayoutResult) => {
      if (!res) return;
      const meta = metaMap.get(key);
      nextLeaders.push({
        id: key,
        anchor: res.anchor,
        elbow: { x: res.elbowX, y: res.elbowY },
        attach: { x: res.attachX, y: res.attachY },
        draft: Boolean(meta?.draft),
        active: Boolean(meta?.active),
      });
    };

    for (const item of nextDistances) {
      const key = `dist:${item.id}`;
      item.leader = layout.get(key);
      pushLeader(key, item.leader);
      for (let i = 0; i < item.segments.length; i++) {
        const skey = `seg:${item.id}:${i}`;
        item.segments[i].leader = layout.get(skey);
        pushLeader(skey, item.segments[i].leader);
      }
    }
    for (const item of nextAreas) {
      const key = `area:${item.id}`;
      item.leader = layout.get(key);
      pushLeader(key, item.leader);
    }
    for (const item of nextElevations) {
      const key = `elev:${item.id}`;
      item.leader = layout.get(key);
      pushLeader(key, item.leader);
    }
  }

  distanceCards.value = nextDistances;
  areaCards.value = nextAreas;
  elevationCards.value = nextElevations;
  leaderLines.value = nextLeaders;
  managerItems.value = nextManager;

  const worldSig = worldSigParts.join('|');
  if (overlayDirty || worldSig !== lastWorldSignature) {
    lastWorldSignature = worldSig;
    overlayDirty = false;
    engine.setMeasurementOverlay({
      xray: xray.value,
      active: records.length > 0 || draftVertices.length > 0,
      lines,
      polygons,
    });
  }

  if (!xray.value) {
    scheduleOcclusionCheck(engine, `${poseKey}#${worldSig}`, occKeys, occPoints);
  }

  rafId = requestAnimationFrame(syncFrame);
}

function finishDraft(): boolean {
  if (props.mode === 'distance' && draftVertices.length >= 2) {
    records.push({
      id: `meas-dist-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      kind: 'distance',
      vertices: draftVertices.map((v) => ({ ...v, localPoint: [...v.localPoint] as XYZ })),
      createdAt: Date.now(),
    });
    draftVertices.splice(0, draftVertices.length);
    overlayDirty = true;
    return true;
  }
  if (props.mode === 'area' && draftVertices.length >= 3) {
    records.push({
      id: `meas-area-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      kind: 'area',
      vertices: draftVertices.map((v) => ({ ...v, localPoint: [...v.localPoint] as XYZ })),
      createdAt: Date.now(),
    });
    draftVertices.splice(0, draftVertices.length);
    overlayDirty = true;
    return true;
  }
  return false;
}

function undoDraft() {
  if (!draftVertices.length) return;
  draftVertices.pop();
  overlayDirty = true;
}

function cancelDraft() {
  if (!draftVertices.length) return;
  draftVertices.splice(0, draftVertices.length);
  overlayDirty = true;
}

function clearAll() {
  draftVertices.splice(0, draftVertices.length);
  records.splice(0, records.length);
  referenceElevationId.value = null;
  activeCardId.value = null;
  editingRecordId.value = null;
  editingVertexIndex.value = null;
  renamingRecordId.value = null;
  renamingDraft.value = '';
  overlayDirty = true;
}

function removeRecord(id: string) {
  const idx = records.findIndex((r) => r.id === id);
  if (idx < 0) return;
  if (referenceElevationId.value === id) {
    referenceElevationId.value = null;
  }
  if (activeCardId.value === id) activeCardId.value = null;
  if (editingRecordId.value === id) {
    editingRecordId.value = null;
    editingVertexIndex.value = null;
  }
  if (renamingRecordId.value === id) {
    renamingRecordId.value = null;
    renamingDraft.value = '';
  }
  records.splice(idx, 1);
  overlayDirty = true;
}

function startRenameRecord(item: ManagerItem) {
  renamingRecordId.value = item.id;
  renamingDraft.value = item.name;
  void nextTick(() => {
    const raw = renameInputRef.value;
    const input = Array.isArray(raw) ? raw[0] : raw;
    input?.focus();
    input?.select();
  });
}

function commitRenameRecord(id: string) {
  if (renamingRecordId.value !== id) return;
  const rec = records.find((r) => r.id === id);
  if (rec) {
    const trimmed = renamingDraft.value.trim();
    if (trimmed) {
      rec.name = trimmed;
    } else {
      delete rec.name;
    }
    overlayDirty = true;
  }
  renamingRecordId.value = null;
  renamingDraft.value = '';
}

function cancelRenameRecord() {
  renamingRecordId.value = null;
  renamingDraft.value = '';
}

function startEditRecord(id: string, vertexIndex: number | null = null) {
  const rec = records.find((r) => r.id === id && (r.kind === 'distance' || r.kind === 'area'));
  if (!rec) return;
  rec.visible = true;
  if (draftVertices.length > 0) draftVertices.splice(0, draftVertices.length);
  editingRecordId.value = id;
  editingVertexIndex.value = vertexIndex;
  activeCardId.value = id;
  if (props.embedded) {
    emit('request-open');
  } else {
    managerOpen.value = true;
    managerDismissedByUser.value = false;
  }
  clearHover();
  overlayDirty = true;
  props.canvas.focus();
}

const editRubberBand = computed(() => {
  if (!editingRecordId.value || editingVertexIndex.value === null || !dragScreenPos.value) return null;
  const idx = editingVertexIndex.value;
  const distItem = distanceCards.value.find((d) => d.id === editingRecordId.value);
  if (distItem) {
    const anchors: ScreenPoint[] = [];
    const prev = idx > 0 ? distItem.vertices[idx - 1] : undefined;
    const next = idx + 1 < distItem.vertices.length ? distItem.vertices[idx + 1] : undefined;
    if (prev) anchors.push(prev);
    if (next) anchors.push(next);
    return { target: dragScreenPos.value, anchors };
  }
  const areaItem = areaCards.value.find((a) => a.id === editingRecordId.value);
  if (areaItem && areaItem.vertices.length >= 3) {
    const n = areaItem.vertices.length;
    const prev = areaItem.vertices[(idx - 1 + n) % n];
    const next = areaItem.vertices[(idx + 1) % n];
    const anchors: ScreenPoint[] = [];
    if (prev) anchors.push(prev);
    if (next) anchors.push(next);
    return { target: dragScreenPos.value, anchors };
  }
  return null;
});

function stopEditRecord() {
  if (!editingRecordId.value) return;
  editingRecordId.value = null;
  editingVertexIndex.value = null;
  draggingVertex.value = false;
  dragScreenPos.value = null;
  clearHover();
  overlayDirty = true;
}

function applyVertexUpdate(recordId: string, index: number, hit: MeasurementPickHit) {
  const rec = records.find((r) => r.id === recordId && (r.kind === 'distance' || r.kind === 'area'));
  if (!rec || rec.kind === 'elevation') return;
  if (index >= 0 && index < rec.vertices.length) {
    rec.vertices[index] = {
      layerId: hit.layerId,
      localPoint: hit.localPoint,
      source: hit.source,
      snap: hit.snap,
    };
  }
  overlayDirty = true;
}

let activeDragCleanup: (() => void) | null = null;

function exitInteraction() {
  if (renamingRecordId.value) {
    commitRenameRecord(renamingRecordId.value);
  }
  if (activeDragCleanup) {
    activeDragCleanup();
    activeDragCleanup = null;
  }
  if (draftVertices.length > 0) {
    draftVertices.splice(0, draftVertices.length);
  }
  stopEditRecord();
  pickRevision++;
  hoverRevision++;
  clearHover();
  props.canvas.classList.remove('measure-picking');
  overlayDirty = true;
}

function onVertexPointerDown(recordId: string, index: number, event: PointerEvent) {
  if (editingRecordId.value !== recordId) return;
  if (event.button !== 0) return;
  event.stopPropagation();
  event.preventDefault();
  const rect = props.canvas.getBoundingClientRect();
  const startX = event.clientX;
  const startY = event.clientY;
  let moved = false;
  editingVertexIndex.value = index;
  draggingVertex.value = true;
  dragScreenPos.value = { x: event.clientX - rect.left, y: event.clientY - rect.top };
  overlayDirty = true;

  const onMove = (e: PointerEvent) => {
    if (!moved && Math.hypot(e.clientX - startX, e.clientY - startY) > 3) {
      moved = true;
    }
    const r = props.canvas.getBoundingClientRect();
    const existingSnap = findExistingVertexSnap(e.clientX, e.clientY);
    dragScreenPos.value = existingSnap
      ? existingSnap.screen
      : { x: e.clientX - r.left, y: e.clientY - r.top };
  };

  const cleanup = () => {
    window.removeEventListener('pointermove', onMove, true);
    window.removeEventListener('pointerup', onUp, true);
    window.removeEventListener('pointercancel', onCancel, true);
    if (activeDragCleanup === cleanup) activeDragCleanup = null;
    draggingVertex.value = false;
  };
  activeDragCleanup = cleanup;

  const onCancel = () => {
    cleanup();
    editingVertexIndex.value = null;
    dragScreenPos.value = null;
    clearHover();
    overlayDirty = true;
  };

  const onUp = async (e: PointerEvent) => {
    cleanup();
    if (!moved) {
      // Short click on vertex keeps it selected for click-to-place mode
      overlayDirty = true;
      return;
    }
    dragScreenPos.value = null;
    const req = ++pickRevision;
    hoverRevision++;
    const hit = await pickPointWithSnaps(e.clientX, e.clientY);
    if (req === pickRevision && editingRecordId.value === recordId) {
      if (hit) {
        applyVertexUpdate(recordId, index, hit);
      } else {
        emit('notice', '未拾取到有效模型表面，已恢复原点位');
      }
      editingVertexIndex.value = null;
      clearHover();
      overlayDirty = true;
    }
  };

  window.addEventListener('pointermove', onMove, true);
  window.addEventListener('pointerup', onUp, true);
  window.addEventListener('pointercancel', onCancel, true);
}

function deleteEditVertex(recordId: string, index: number) {
  const rec = records.find((r) => r.id === recordId && (r.kind === 'distance' || r.kind === 'area'));
  if (!rec || rec.kind === 'elevation') return;
  const minCount = rec.kind === 'area' ? 3 : 2;
  if (rec.vertices.length <= minCount) {
    emit('notice', rec.kind === 'area' ? '面积测量至少保留 3 个点' : '距离路径至少保留 2 个点');
    return;
  }
  rec.vertices.splice(index, 1);
  editingVertexIndex.value = null;
  clearHover();
  overlayDirty = true;
}

function toggleRecordVisible(id: string) {
  const rec = records.find((r) => r.id === id);
  if (!rec) return;
  const next = rec.visible === false;
  rec.visible = next;
  if (!next && editingRecordId.value === id) {
    stopEditRecord();
  }
  overlayDirty = true;
}

function toggleAllVisible() {
  const next = !allVisible.value;
  for (const rec of records) rec.visible = next;
  if (!next) stopEditRecord();
  overlayDirty = true;
}

function focusRecord(id: string) {
  const engine = props.engine();
  const rec = records.find((r) => r.id === id);
  if (!engine || !rec) return;
  rec.visible = true;
  activeCardId.value = id;
  overlayDirty = true;
  const pts: XYZ[] = [];
  if (rec.kind === 'elevation') {
    const w = resolveVertexWorld(engine, rec.vertex);
    if (w) pts.push(w);
  } else {
    for (const v of rec.vertices) {
      const w = resolveVertexWorld(engine, v);
      if (w) pts.push(w);
    }
  }
  if (!pts.length) return;
  const min: XYZ = [Infinity, Infinity, Infinity];
  const max: XYZ = [-Infinity, -Infinity, -Infinity];
  for (const p of pts) {
    for (let i = 0; i < 3; i++) {
      if (p[i] < min[i]) min[i] = p[i];
      if (p[i] > max[i]) max[i] = p[i];
    }
  }
  const span = Math.max(max[0] - min[0], max[1] - min[1], max[2] - min[2]);
  const pad = Math.max(0.8, span * 0.25);
  engine.focusBounds(
    [min[0] - pad, min[1] - pad, min[2] - pad],
    [max[0] + pad, max[1] + pad, max[2] + pad],
  );
}

function toggleManager(force?: boolean) {
  const next = force === undefined ? !managerOpen.value : force;
  managerOpen.value = next;
  managerDismissedByUser.value = !next;
}

function isEditing(): boolean {
  return Boolean(editingRecordId.value);
}

function toggleReferenceElevation(id: string) {
  referenceElevationId.value = referenceElevationId.value === id ? null : id;
}

async function copyResult(text: string) {
  try {
    await navigator.clipboard.writeText(text);
    emit('notice', '已复制测量数值');
  } catch {
    emit('notice', '复制失败，请检查浏览器剪贴板权限');
  }
}

function hasDraft(): boolean {
  return draftVertices.length > 0;
}

async function handleCanvasClick(event: PointerEvent): Promise<boolean> {
  if (!props.mode && !isEditingPath.value) return false;
  const engine = props.engine();
  if (!engine) return true;

  if (editingRecordId.value) {
    if (editingVertexIndex.value === null) {
      emit('notice', '请点击路径上的顶点修改位置，或按 Enter / Esc 完成编辑');
      return true;
    }
    const targetRecId = editingRecordId.value;
    const targetIdx = editingVertexIndex.value;
    const req = ++pickRevision;
    hoverRevision++;
    try {
      const hit = await pickPointWithSnaps(event.clientX, event.clientY);
      if (req !== pickRevision || editingRecordId.value !== targetRecId || editingVertexIndex.value !== targetIdx) return true;
      if (!hit) {
        emit('notice', '未拾取到模型表面');
        return true;
      }
      applyVertexUpdate(targetRecId, targetIdx, hit);
      editingVertexIndex.value = null;
      clearHover();
      overlayDirty = true;
      return true;
    } catch {
      if (req === pickRevision) emit('notice', '读取模型深度失败');
      return true;
    }
  }

  if (!props.mode) return false;

  // Area close-by-clicking-first-vertex check BEFORE appending a new point
  if (props.mode === 'area' && draftVertices.length >= 3) {
    const firstWorld = resolveVertexWorld(engine, draftVertices[0]);
    const firstScreen = firstWorld && engine.annotationScreen(firstWorld);
    if (firstScreen) {
      const rect = props.canvas.getBoundingClientRect();
      const cx = event.clientX - rect.left;
      const cy = event.clientY - rect.top;
      if (Math.hypot(cx - firstScreen.x, cy - firstScreen.y) <= 14) {
        finishDraft();
        return true;
      }
    }
  }

  // Click takes priority over any in-flight hover
  const req = ++pickRevision;
  hoverRevision++;
  try {
    const hit = await pickPointWithSnaps(event.clientX, event.clientY);
    if (req !== pickRevision || !props.mode) return true;
    if (!hit) {
      emit('notice', '未拾取到模型表面');
      return true;
    }
    const vertex: MeasurementVertex = {
      layerId: hit.layerId,
      localPoint: hit.localPoint,
      source: hit.source,
      snap: hit.snap,
    };
    if (props.mode === 'elevation') {
      records.push({
        id: `meas-elev-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
        kind: 'elevation',
        vertex,
        createdAt: Date.now(),
      });
      overlayDirty = true;
      return true;
    }
    draftVertices.push(vertex);
    overlayDirty = true;
    return true;
  } catch {
    if (req === pickRevision) emit('notice', '读取模型深度失败');
    return true;
  }
}

function handleRightClickFinish(): boolean {
  if (editingRecordId.value) {
    if (editingVertexIndex.value !== null) {
      editingVertexIndex.value = null;
      clearHover();
      overlayDirty = true;
      return true;
    }
    stopEditRecord();
    return true;
  }
  if (!props.mode) return false;
  if (canFinishDraft.value) {
    finishDraft();
    return true;
  }
  return false;
}

function onPointerMove(e: PointerEvent) {
  if (editingRecordId.value && editingVertexIndex.value !== null && !draggingVertex.value && !e.buttons) {
    const rect = props.canvas.getBoundingClientRect();
    const existingSnap = findExistingVertexSnap(e.clientX, e.clientY);
    dragScreenPos.value = existingSnap
      ? existingSnap.screen
      : { x: e.clientX - rect.left, y: e.clientY - rect.top };
    return;
  }
  if (!isPicking.value || e.buttons || e.pointerType === 'touch') return;
  const rect = props.canvas.getBoundingClientRect();
  if (hoverHit.value && Math.hypot(e.clientX - rect.left - hoverHit.value.screen.x, e.clientY - rect.top - hoverHit.value.screen.y) > 4) {
    hoverHit.value = undefined;
    hoverPreviewText.value = '';
    overlayDirty = true;
  }
  pointerPos = { x: e.clientX, y: e.clientY };
  scheduleHover();
}

function isTextInputTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

function onKeyDown(e: KeyboardEvent) {
  if ((!props.mode && !isEditingPath.value) || e.isComposing) return;
  if (isTextInputTarget(e.target)) return;
  if (isEditingPath.value) {
    if (e.key === 'Escape') {
      e.preventDefault();
      if (editingVertexIndex.value !== null) {
        editingVertexIndex.value = null;
        clearHover();
        overlayDirty = true;
      } else {
        stopEditRecord();
      }
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault();
      stopEditRecord();
      return;
    }
    if ((e.key === 'Backspace' || e.key === 'Delete') && editingRecordId.value && editingVertexIndex.value !== null) {
      e.preventDefault();
      deleteEditVertex(editingRecordId.value, editingVertexIndex.value);
      return;
    }
    return;
  }
  if (e.key === 'Escape') {
    e.preventDefault();
    if (draftVertices.length > 0) {
      cancelDraft();
    } else {
      emit('exit');
    }
    return;
  }
  if (e.key === 'Enter' && canFinishDraft.value) {
    e.preventDefault();
    finishDraft();
    return;
  }
  if (e.target instanceof HTMLElement && e.target.tagName === 'BUTTON') return;
  if (e.key === 'Backspace' && canUndoDraft.value) {
    e.preventDefault();
    undoDraft();
  }
}

const events = new AbortController();

onMounted(() => {
  const opts = { signal: events.signal };
  props.canvas.addEventListener('pointermove', onPointerMove, opts);
  props.canvas.addEventListener('pointerleave', clearHover, opts);
  props.canvas.addEventListener('wheel', clearHover, opts);
  window.addEventListener('keydown', onKeyDown, opts);
  window.addEventListener('blur', clearHover, opts);
  rafId = requestAnimationFrame(syncFrame);
});

onUnmounted(() => {
  if (activeDragCleanup) {
    activeDragCleanup();
    activeDragCleanup = null;
  }
  events.abort();
  clearHover();
  if (occCheckTimer !== undefined) {
    clearTimeout(occCheckTimer);
    occCheckTimer = undefined;
  }
  cancelAnimationFrame(rafId);
  props.canvas.classList.remove('measure-picking');
  props.engine()?.setMeasurementOverlay(undefined);
});

defineExpose({
  clearAll,
  cancelDraft,
  exitInteraction,
  hasDraft,
  isEditing,
  toggleManager,
  handleCanvasClick,
  handleRightClickFinish,
});
</script>

<template>
  <!-- Unified right-side measurement panel (standalone or embedded into shared manager) -->
  <Teleport v-if="embedded && embeddedActive && embeddedTarget" :to="embeddedTarget">
    <div class="measure-manager-embedded" role="region" aria-label="测量与要素管理">
      <div v-if="isEditingPath || mode" class="measure-mgr-ctrl">
        <template v-if="isEditingPath">
          <button type="button" class="measure-act primary full" @click="stopEditRecord">完成编辑</button>
        </template>
        <template v-else>
          <span class="measure-mode-tag">{{ modeLabel }}</span>
          <button
            v-if="mode !== 'elevation'"
            type="button"
            class="measure-act"
            :disabled="!canUndoDraft"
            @click="undoDraft"
          >
            撤销
          </button>
          <button
            v-if="mode !== 'elevation'"
            type="button"
            class="measure-act primary"
            :disabled="!canFinishDraft"
            @click="finishDraft"
          >
            完成
          </button>
          <button type="button" class="measure-act" @click="emit('exit')">退出</button>
        </template>
      </div>

      <div class="measure-mgr-subhead">
        <span>已绘要素 ({{ managerItems.length }})</span>
        <div v-if="managerItems.length" class="measure-mgr-head-acts">
          <button
            type="button"
            :class="{ active: xray }"
            :aria-pressed="xray"
            title="透视显示测量要素，关闭后会被山体和模型遮挡"
            @click="xray = !xray"
          >
            透视
          </button>
          <button
            type="button"
            :class="{ active: showLeaders }"
            :aria-pressed="showLeaders"
            title="为所有标注添加引线并自动避让，密集时更清晰"
            @click="showLeaders = !showLeaders"
          >
            引线
          </button>
          <button type="button" @click="toggleAllVisible">{{ allVisible ? '全隐' : '全显' }}</button>
          <button type="button" @click="clearAll">清空</button>
        </div>
      </div>

      <div v-if="!managerItems.length" class="measure-mgr-empty">
        {{ mode ? '在场景中点击即可开始测量' : '暂无已绘制的测量要素，可从顶栏「测量工具」开始绘制' }}
      </div>
      <div v-else class="measure-mgr-list">
        <div
          v-for="item in managerItems"
          :key="item.id"
          class="measure-mgr-row"
          :class="{ editing: item.editing, hidden: !item.visible, active: activeCardId === item.id }"
          @click="renamingRecordId !== item.id && focusRecord(item.id)"
        >
          <button
            type="button"
            class="mgr-eye"
            :aria-label="`${item.visible ? '隐藏' : '显示'}测量要素 ${item.name}`"
            :aria-pressed="item.visible"
            :title="item.visible ? '隐藏该测量要素' : '显示该测量要素'"
            @click.stop="toggleRecordVisible(item.id)"
          >
            {{ item.visible ? '●' : '○' }}
          </button>
          <span class="mgr-kind">{{ item.kindLabel }}</span>
          <div class="mgr-info">
            <input
              v-if="renamingRecordId === item.id"
              ref="renameInputRef"
              v-model="renamingDraft"
              type="text"
              class="mgr-rename-input"
              maxlength="40"
              aria-label="重命名测量要素"
              @click.stop
              @keydown.stop.enter.prevent="commitRenameRecord(item.id)"
              @keydown.stop.esc.prevent="cancelRenameRecord"
              @blur="commitRenameRecord(item.id)"
            />
            <template v-else>
              <span
                class="mgr-name"
                :title="`${item.name}（双击重命名）`"
                @dblclick.stop="startRenameRecord(item)"
              >
                {{ item.name }}
              </span>
              <small class="mgr-val">{{ item.summary }}</small>
            </template>
          </div>
          <div class="mgr-acts">
            <button
              v-if="renamingRecordId !== item.id"
              type="button"
              title="重命名"
              aria-label="重命名"
              @click.stop="startRenameRecord(item)"
            >
              ✎
            </button>
            <button
              v-if="item.editable"
              type="button"
              :class="{ active: item.editing }"
              :title="item.editing ? '完成编辑' : '二次编辑（拖拽修改顶点）'"
              @click.stop="item.editing ? stopEditRecord() : startEditRecord(item.id)"
            >
              {{ item.editing ? '完成' : '编辑' }}
            </button>
            <button type="button" title="删除" aria-label="删除" @click.stop="removeRecord(item.id)">×</button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
  <aside v-else-if="!embedded && managerOpen" class="measure-manager" role="region" aria-label="测量与要素管理">
    <div class="measure-mgr-head">
      <strong>{{ modeLabel || '测量管理' }}</strong>
      <div class="measure-mgr-head-acts">
        <button type="button" aria-label="收起测量面板" @click="toggleManager(false)">×</button>
      </div>
    </div>

    <div v-if="isEditingPath || mode" class="measure-mgr-ctrl">
      <template v-if="isEditingPath">
        <button type="button" class="measure-act primary full" @click="stopEditRecord">完成编辑</button>
      </template>
      <template v-else>
        <button
          v-if="mode !== 'elevation'"
          type="button"
          class="measure-act"
          :disabled="!canUndoDraft"
          @click="undoDraft"
        >
          撤销
        </button>
        <button
          v-if="mode !== 'elevation'"
          type="button"
          class="measure-act primary"
          :disabled="!canFinishDraft"
          @click="finishDraft"
        >
          完成
        </button>
        <button type="button" class="measure-act" @click="emit('exit')">退出</button>
      </template>
    </div>

    <div class="measure-mgr-subhead">
      <span>已绘要素 ({{ managerItems.length }})</span>
      <div v-if="managerItems.length" class="measure-mgr-head-acts">
        <button
          type="button"
          :class="{ active: xray }"
          :aria-pressed="xray"
          title="透视显示测量要素，关闭后会被山体和模型遮挡"
          @click="xray = !xray"
        >
          透视
        </button>
        <button
          type="button"
          :class="{ active: showLeaders }"
          :aria-pressed="showLeaders"
          title="为所有标注添加引线并自动避让，密集时更清晰"
          @click="showLeaders = !showLeaders"
        >
          引线
        </button>
        <button type="button" @click="toggleAllVisible">{{ allVisible ? '全隐' : '全显' }}</button>
        <button type="button" @click="clearAll">清空</button>
      </div>
    </div>

    <div v-if="!managerItems.length" class="measure-mgr-empty">
      {{ mode ? '在场景中点击即可开始测量' : '暂无已绘制的测量要素' }}
    </div>
    <div v-else class="measure-mgr-list">
      <div
        v-for="item in managerItems"
        :key="item.id"
        class="measure-mgr-row"
        :class="{ editing: item.editing, hidden: !item.visible, active: activeCardId === item.id }"
        @click="renamingRecordId !== item.id && focusRecord(item.id)"
      >
        <button
          type="button"
          class="mgr-eye"
          :title="item.visible ? '隐藏该测量要素' : '显示该测量要素'"
          @click.stop="toggleRecordVisible(item.id)"
        >
          {{ item.visible ? '●' : '○' }}
        </button>
        <span class="mgr-kind">{{ item.kindLabel }}</span>
        <div class="mgr-info">
          <input
            v-if="renamingRecordId === item.id"
            ref="renameInputRef"
            v-model="renamingDraft"
            type="text"
            class="mgr-rename-input"
            maxlength="40"
            aria-label="重命名测量要素"
            @click.stop
            @keydown.stop.enter.prevent="commitRenameRecord(item.id)"
            @keydown.stop.esc.prevent="cancelRenameRecord"
            @blur="commitRenameRecord(item.id)"
          />
          <template v-else>
            <span
              class="mgr-name"
              :title="`${item.name}（双击重命名）`"
              @dblclick.stop="startRenameRecord(item)"
            >
              {{ item.name }}
            </span>
            <small class="mgr-val">{{ item.summary }}</small>
          </template>
        </div>
        <div class="mgr-acts">
          <button
            v-if="renamingRecordId !== item.id"
            type="button"
            title="重命名"
            aria-label="重命名"
            @click.stop="startRenameRecord(item)"
          >
            ✎
          </button>
          <button
            v-if="item.editable"
            type="button"
            :class="{ active: item.editing }"
            :title="item.editing ? '完成编辑' : '二次编辑（拖拽修改顶点）'"
            @click.stop="item.editing ? stopEditRecord() : startEditRecord(item.id)"
          >
            {{ item.editing ? '完成' : '编辑' }}
          </button>
          <button type="button" title="删除" @click.stop="removeRecord(item.id)">×</button>
        </div>
      </div>
    </div>
  </aside>

  <!-- Leader lines layer for dense annotation disambiguation -->
  <svg v-if="showLeaders && leaderLines.length" class="measure-leaders" aria-hidden="true">
    <g
      v-for="line in leaderLines"
      :key="line.id"
      :class="{ draft: line.draft, active: line.active }"
    >
      <polyline
        class="leader-halo"
        :points="`${line.anchor.x},${line.anchor.y} ${line.elbow.x},${line.elbow.y} ${line.attach.x},${line.attach.y}`"
      />
      <polyline
        class="leader-stroke"
        :points="`${line.anchor.x},${line.anchor.y} ${line.elbow.x},${line.elbow.y} ${line.attach.x},${line.attach.y}`"
      />
      <circle class="leader-dot" :cx="line.anchor.x" :cy="line.anchor.y" r="2.5" />
    </g>
  </svg>

  <!-- Lightweight 2D rubber-band guide while moving an edited vertex (no GPU re-pick / no flicker) -->
  <svg v-if="editRubberBand" class="measure-rubberband" aria-hidden="true">
    <line
      v-for="(anchor, i) in editRubberBand.anchors"
      :key="i"
      :x1="anchor.x"
      :y1="anchor.y"
      :x2="editRubberBand.target.x"
      :y2="editRubberBand.target.y"
    />
    <circle :cx="editRubberBand.target.x" :cy="editRubberBand.target.y" r="5" />
  </svg>

  <!-- Hover reticle & preview badge -->
  <div
    v-if="isPicking && hoverHit"
    class="measure-hover"
    :style="{ left: hoverHit.screen.x + 'px', top: hoverHit.screen.y + 'px' }"
    aria-hidden="true"
  >
    <span class="measure-hover-dot" :class="{ snapped: Boolean(hoverHit.snap) }" />
    <span v-if="hoverPreviewText" class="measure-hover-tip">{{ hoverPreviewText }}</span>
  </div>

  <!-- Distance overlays -->
  <template v-for="item in distanceCards" :key="item.id">
    <template v-for="(v, idx) in item.vertices" :key="`${item.id}-v-${idx}`">
      <button
        v-if="v"
        type="button"
        class="measure-vertex"
        :class="{
          draft: item.draft,
          distance: !item.draft,
          interactive: item.editing,
          editing: item.editing,
          selected: item.editing && item.editingVertexIndex === idx,
        }"
        :style="{ left: v.x + 'px', top: v.y + 'px' }"
        :title="item.editing ? `按住拖拽或点击重定位点 #${idx + 1}${item.vertexCount > 2 ? ' · 右键删除' : ''}` : undefined"
        :tabindex="item.editing ? 0 : -1"
        @pointerdown="onVertexPointerDown(item.id, idx, $event)"
        @contextmenu.prevent.stop="item.editing && deleteEditVertex(item.id, idx)"
      />
    </template>
    <span
      v-for="(seg, idx) in item.segments"
      :key="`${item.id}-s-${idx}`"
      class="measure-seg-pill"
      :class="{ draft: item.draft || item.editing, 'with-leader': Boolean(seg.leader) }"
      :style="seg.leader ? { left: seg.leader.boxX + 'px', top: seg.leader.boxY + 'px' } : { left: seg.screen.x + 'px', top: seg.screen.y + 'px' }"
    >
      {{ seg.label }}
    </span>
    <div
      v-if="item.endScreen"
      class="measure-card distance"
      :class="{ draft: item.draft, editing: item.editing, expanded: activeCardId === item.id || item.editing, 'with-leader': Boolean(item.leader) }"
      :style="item.leader ? { left: item.leader.boxX + 'px', top: item.leader.boxY + 'px' } : { left: item.endScreen.x + 'px', top: item.endScreen.y + 'px' }"
      @click.stop="activeCardId = activeCardId === item.id ? null : item.id"
    >
      <div class="measure-card-head">
        <span class="measure-card-main">{{ item.multiSegment ? `累计长度 ${item.totalSpatial}` : `距离 ${item.totalSpatial}` }}</span>
        <div v-if="!item.draft" class="measure-card-tools">
          <button
            type="button"
            :class="{ active: item.editing }"
            :title="item.editing ? '完成路径点编辑' : '编辑路径点位'"
            @click.stop="item.editing ? stopEditRecord() : startEditRecord(item.id)"
          >
            {{ item.editing ? '完成' : '编辑' }}
          </button>
          <button type="button" title="复制数值" @click.stop="copyResult(item.copyText)">复制</button>
          <button type="button" class="danger" title="删除此条测量" @click.stop="removeRecord(item.id)">×</button>
        </div>
      </div>
      <div class="measure-card-sub">
        <span>{{ item.multiSegment ? `累计水平 ${item.totalHorizontal}` : `水平 ${item.totalHorizontal}` }}</span>
        <span>{{ item.multiSegment ? `相对起点高差 ${item.deltaZ}` : `高差 ${item.deltaZ}` }}</span>
      </div>
    </div>
  </template>

  <!-- Area overlays -->
  <template v-for="item in areaCards" :key="item.id">
    <template v-for="(v, idx) in item.vertices" :key="`${item.id}-v-${idx}`">
      <button
        v-if="v"
        type="button"
        class="measure-vertex"
        :class="{
          draft: item.draft,
          area: !item.draft,
          interactive: item.editing,
          editing: item.editing,
          selected: item.editing && item.editingVertexIndex === idx,
          first: item.draft && idx === 0 && item.vertices.length >= 3,
        }"
        :style="{ left: v.x + 'px', top: v.y + 'px' }"
        :title="item.editing ? `按住拖拽或点击重定位点 #${idx + 1}${item.vertexCount > 3 ? ' · 右键删除' : ''}` : undefined"
        :tabindex="item.editing ? 0 : -1"
        @pointerdown="onVertexPointerDown(item.id, idx, $event)"
        @contextmenu.prevent.stop="item.editing && deleteEditVertex(item.id, idx)"
      />
    </template>
    <div
      v-if="item.labelScreen"
      class="measure-card area"
      :class="{ draft: item.draft, editing: item.editing, expanded: activeCardId === item.id || item.editing, 'with-leader': Boolean(item.leader) }"
      :style="item.leader ? { left: item.leader.boxX + 'px', top: item.leader.boxY + 'px' } : { left: item.labelScreen.x + 'px', top: item.labelScreen.y + 'px' }"
      @click.stop="activeCardId = activeCardId === item.id ? null : item.id"
    >
      <div class="measure-card-head">
        <span class="measure-card-main">水平 {{ item.horizontalArea }}</span>
        <div v-if="!item.draft" class="measure-card-tools">
          <button
            type="button"
            :class="{ active: item.editing }"
            :title="item.editing ? '完成多边形点编辑' : '编辑顶点'"
            @click.stop="item.editing ? stopEditRecord() : startEditRecord(item.id)"
          >
            {{ item.editing ? '完成' : '编辑' }}
          </button>
          <button type="button" title="复制数值" @click.stop="copyResult(item.copyText)">复制</button>
          <button type="button" class="danger" title="删除此条测量" @click.stop="removeRecord(item.id)">×</button>
        </div>
      </div>
      <div v-if="item.surfaceArea" class="measure-card-sub">
        <span>边界三角面{{ item.estimated ? '（估算）' : '' }} {{ item.surfaceArea }}</span>
      </div>
      <div v-if="item.warning" class="measure-card-warn">{{ item.warning }}</div>
      <div class="measure-card-sub">
        <span>周长 {{ item.perimeter }}</span>
      </div>
      <div class="measure-card-sub">
        <span>最大高差 {{ item.maxDeltaZ }}</span>
      </div>
    </div>
  </template>

  <!-- Elevation overlays -->
  <template v-for="item in elevationCards" :key="item.id">
    <div
      v-if="item.screen"
      class="measure-elev-wrap"
      :class="{ reference: item.isReference, expanded: activeCardId === item.id }"
      :style="{ left: item.screen.x + 'px', top: item.screen.y + 'px' }"
    >
      <span class="measure-elev-pin" aria-hidden="true" />
      <div
        class="measure-card elevation"
        :class="{ reference: item.isReference, expanded: activeCardId === item.id, 'with-leader': Boolean(item.leader) }"
        :style="item.leader ? { left: (item.leader.boxX - item.screen.x) + 'px', top: (item.leader.boxY - item.screen.y) + 'px' } : undefined"
        @click.stop="activeCardId = activeCardId === item.id ? null : item.id"
      >
        <div class="measure-card-head">
          <span class="measure-card-main">{{ item.valueLabel }} {{ item.valueText }}</span>
          <div class="measure-card-tools">
            <button
              type="button"
              :title="item.isReference ? '取消基准点' : '设为相对高差基准点'"
              @click.stop="toggleReferenceElevation(item.id)"
            >
              {{ item.isReference ? '基准 ✓' : '设基准' }}
            </button>
            <button type="button" title="复制数值" @click.stop="copyResult(item.copyText)">复制</button>
            <button type="button" class="danger" title="删除此条标高" @click.stop="removeRecord(item.id)">×</button>
          </div>
        </div>
        <div v-if="item.deltaText" class="measure-card-delta">
          {{ item.deltaLabel }} {{ item.deltaText }}
        </div>
      </div>
    </div>
  </template>
</template>

<style scoped>
:global(canvas.measure-picking) {
  cursor: crosshair;
}

.measure-act {
  flex: 1;
  background: rgba(30, 41, 59, 0.85);
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 4px;
  color: #cbd5e1;
  font: inherit;
  font-size: 11.5px;
  padding: 4px 8px;
  min-height: 26px;
  cursor: pointer;
  white-space: nowrap;
}

.measure-act.full {
  width: 100%;
}

.measure-act:enabled:hover {
  background: rgba(51, 65, 85, 0.9);
  color: #ffffff;
}

.measure-act:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}

.measure-act.primary {
  background: rgba(14, 116, 144, 0.45);
  border-color: rgba(56, 189, 248, 0.55);
  color: #f0f9ff;
}

.measure-act.primary:enabled:hover {
  background: rgba(14, 116, 144, 0.7);
}

.measure-mgr-ctrl {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 8px 10px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
}

.measure-mgr-subhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 6px 10px 4px;
  font-size: 11px;
  color: #94a3b8;
}

.measure-leaders {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  z-index: 1;
  pointer-events: none;
  overflow: visible;
}

.measure-leaders .leader-halo {
  fill: none;
  stroke: rgba(10, 16, 25, 0.55);
  stroke-width: 2.2;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.measure-leaders .leader-stroke {
  fill: none;
  stroke: rgba(248, 250, 252, 0.9);
  stroke-width: 1;
  stroke-linecap: round;
  stroke-linejoin: round;
}

.measure-leaders .leader-dot {
  fill: #f8fafc;
  stroke: rgba(15, 23, 42, 0.8);
  stroke-width: 1;
}

.measure-leaders g.draft .leader-stroke {
  stroke: rgba(248, 250, 252, 0.75);
  stroke-dasharray: 4 3;
}

.measure-leaders g.draft .leader-dot {
  fill: rgba(248, 250, 252, 0.85);
}

.measure-leaders g.active .leader-stroke {
  stroke: #ffffff;
  stroke-width: 1.3;
}

.measure-leaders g.active .leader-dot {
  fill: #ffffff;
}

.measure-rubberband {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  z-index: 3;
  pointer-events: none;
  overflow: visible;
}

.measure-rubberband line {
  stroke: rgba(248, 250, 252, 0.85);
  stroke-width: 1.5;
  stroke-dasharray: 4 3;
}

.measure-rubberband circle {
  fill: rgba(56, 189, 248, 0.45);
  stroke: #ffffff;
  stroke-width: 1.5;
}

.measure-hover {
  position: absolute;
  width: 0;
  height: 0;
  z-index: 3;
  pointer-events: none;
}

.measure-hover-dot {
  position: absolute;
  left: 0;
  top: 0;
  width: 9px;
  height: 9px;
  transform: translate(-50%, -50%);
  border-radius: 50%;
  border: 1.5px solid #f8fafc;
  background: rgba(56, 189, 248, 0.35);
  box-shadow: 0 0 0 1px rgba(10, 16, 25, 0.75);
}

.measure-hover-dot.snapped {
  width: 11px;
  height: 11px;
  border-color: #38bdf8;
  background: rgba(56, 189, 248, 0.45);
}

.measure-hover-tip {
  position: absolute;
  left: 12px;
  top: -12px;
  transform: translateY(-100%);
  white-space: nowrap;
  padding: 2px 7px;
  border-radius: 4px;
  background: rgba(15, 23, 36, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.32);
  color: #e2e8f0;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.measure-vertex {
  position: absolute;
  width: 8px;
  height: 8px;
  padding: 0;
  transform: translate(-50%, -50%);
  border-radius: 50%;
  border: 1.5px solid #f8fafc;
  pointer-events: none;
  z-index: 2;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.6);
  background: #38bdf8;
}

.measure-vertex.interactive {
  pointer-events: auto;
  cursor: grab;
}

.measure-vertex.interactive:active {
  cursor: grabbing;
}

.measure-manager {
  position: absolute;
  top: 56px;
  right: 12px;
  width: 296px;
  max-height: calc(100vh - 140px);
  z-index: 4;
  display: flex;
  flex-direction: column;
  border-radius: 6px;
  background: rgba(15, 23, 36, 0.92);
  border: 1px solid rgba(148, 163, 184, 0.28);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.45);
  backdrop-filter: blur(8px);
  color: #e2e8f0;
  font-size: 12px;
  pointer-events: auto;
}

.measure-mgr-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 8px 10px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.2);
}

.measure-mgr-head strong {
  font-size: 12px;
  font-weight: 600;
  color: #f1f5f9;
}

.measure-mgr-head-acts {
  display: inline-flex;
  align-items: center;
  gap: 4px;
}

.measure-mgr-head-acts button,
.mgr-acts button {
  background: rgba(30, 41, 59, 0.85);
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 3px;
  color: #cbd5e1;
  font-size: 11px;
  padding: 1px 6px;
  cursor: pointer;
}

.measure-mgr-head-acts button:hover,
.measure-mgr-head-acts button.active,
.mgr-acts button:hover,
.mgr-acts button.active {
  background: rgba(14, 116, 144, 0.5);
  border-color: rgba(56, 189, 248, 0.55);
  color: #ffffff;
}

.measure-mgr-empty {
  padding: 16px 10px;
  text-align: center;
  color: #94a3b8;
  font-size: 11.5px;
}

.measure-mgr-list {
  overflow-y: auto;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.measure-mgr-row {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 5px 6px;
  border-radius: 4px;
  border: 1px solid transparent;
  background: rgba(30, 41, 59, 0.45);
  cursor: pointer;
}

.measure-mgr-row:hover {
  background: rgba(51, 65, 85, 0.55);
}

.measure-mgr-row.active {
  border-color: rgba(148, 163, 184, 0.4);
}

.measure-mgr-row.editing {
  border-color: rgba(56, 189, 248, 0.65);
  background: rgba(14, 116, 144, 0.22);
}

.measure-mgr-row.hidden {
  opacity: 0.5;
}

.mgr-eye {
  background: transparent;
  border: none;
  color: #94a3b8;
  font-size: 11px;
  padding: 0 2px;
  cursor: pointer;
  flex-shrink: 0;
}

.mgr-eye:hover {
  color: #f8fafc;
}

.mgr-kind {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  background: rgba(148, 163, 184, 0.18);
  color: #cbd5e1;
  flex-shrink: 0;
}

.mgr-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: row;
  align-items: baseline;
  gap: 6px;
}

.mgr-name {
  min-width: 0;
  font-size: 11.5px;
  color: #f1f5f9;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mgr-val {
  flex-shrink: 0;
  font-size: 10.5px;
  color: #94a3b8;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: nowrap;
}

.mgr-rename-input {
  width: 100%;
  min-width: 0;
  padding: 1px 5px;
  border-radius: 3px;
  border: 1px solid rgba(56, 189, 248, 0.7);
  background: rgba(15, 23, 36, 0.95);
  color: #f8fafc;
  font: inherit;
  font-size: 11.5px;
  line-height: 1.4;
  outline: none;
}

.mgr-acts {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  flex-shrink: 0;
}

.measure-vertex.interactive:hover {
  width: 11px;
  height: 11px;
  box-shadow: 0 0 0 2px rgba(248, 250, 252, 0.35);
}

.measure-vertex.editing {
  width: 10px;
  height: 10px;
  background: #f8fafc;
  border-color: #38bdf8;
}

.measure-vertex.selected {
  width: 12px;
  height: 12px;
  background: #38bdf8;
  border-color: #ffffff;
  box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.45);
}

.measure-vertex.draft {
  background: #e2e8f0;
  border-color: #0f172a;
}

.measure-vertex.first {
  width: 12px;
  height: 12px;
  border-color: #ffffff;
  box-shadow: 0 0 0 2px rgba(56, 189, 248, 0.45);
}

.measure-seg-pill {
  position: absolute;
  transform: translate(-50%, -135%);
  z-index: 2;
  pointer-events: none;
  padding: 2px 6px;
  border-radius: 4px;
  background: rgba(15, 23, 36, 0.86);
  border: 1px solid rgba(148, 163, 184, 0.3);
  color: #e2e8f0;
  font-size: 11px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: nowrap;
}

.measure-seg-pill.draft {
  border-style: dashed;
  border-color: rgba(226, 232, 240, 0.45);
}

.measure-seg-pill.with-leader {
  transform: none;
}

.measure-elev-wrap {
  position: absolute;
  width: 0;
  height: 0;
  z-index: 2;
  pointer-events: none;
}

.measure-elev-pin {
  position: absolute;
  left: 0;
  top: 0;
  width: 9px;
  height: 9px;
  transform: translate(-50%, -50%);
  border-radius: 50%;
  border: 1.5px solid #ffffff;
  background: #38bdf8;
  box-shadow: 0 1px 5px rgba(0, 0, 0, 0.6);
}

.measure-elev-wrap.reference .measure-elev-pin {
  background: #f8fafc;
  border-color: #38bdf8;
  box-shadow: 0 0 0 3px rgba(56, 189, 248, 0.35);
}

.measure-card {
  position: absolute;
  transform: translate(10px, -100%);
  z-index: 2;
  pointer-events: auto;
  width: max-content;
  max-width: 320px;
  padding: 5px 8px;
  border-radius: 5px;
  background: rgba(15, 23, 36, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.32);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.48);
  color: #f1f5f9;
  display: grid;
  gap: 2px;
  backdrop-filter: blur(6px);
  cursor: pointer;
}

.measure-card.area {
  transform: translate(-50%, -50%);
}

.measure-card.elevation {
  left: 10px;
  top: -10px;
  transform: translate(0, -100%);
}

.measure-card.with-leader,
.measure-card.area.with-leader,
.measure-card.elevation.with-leader {
  transform: none;
}

.measure-card.elevation.reference,
.measure-card.editing {
  border-color: rgba(56, 189, 248, 0.65);
}

.measure-card.draft {
  border-style: dashed;
  border-color: rgba(226, 232, 240, 0.45);
  pointer-events: none;
}

.measure-card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.measure-card-main {
  font-size: 12px;
  font-weight: 600;
  color: #f8fafc;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: nowrap;
}

.measure-card-sub {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 11px;
  color: #94a3b8;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.measure-card-delta {
  font-size: 11px;
  font-weight: 600;
  color: #cbd5e1;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}

.measure-card-warn {
  font-size: 11px;
  color: #cbd5e1;
}

.measure-card-tools {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  opacity: 0;
  transition: opacity 0.12s ease;
}

.measure-card:hover .measure-card-tools,
.measure-card.expanded .measure-card-tools {
  opacity: 1;
}

.measure-card-tools button {
  background: rgba(30, 41, 59, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.3);
  border-radius: 3px;
  color: #cbd5e1;
  font-size: 11px;
  line-height: 1.2;
  padding: 1px 5px;
  cursor: pointer;
}

.measure-card-tools button:hover,
.measure-card-tools button.active {
  background: rgba(14, 116, 144, 0.5);
  border-color: rgba(56, 189, 248, 0.55);
  color: #ffffff;
}

.measure-card-tools button.danger:hover {
  background: rgba(71, 85, 105, 0.9);
  color: #ffffff;
}

.measure-manager-embedded {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}

.measure-mode-tag {
  font-size: 11px;
  color: #65eeff;
  font-weight: 600;
  margin-right: auto;
  white-space: nowrap;
}
</style>
