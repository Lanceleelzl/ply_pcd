<script setup lang="ts">
import * as pc from 'playcanvas';
import { onMounted, onUnmounted, ref, shallowRef, watch } from 'vue';
import { RegistrationApplication } from '../../engine/core/Application';
import { AdaptiveNavigation } from '../../engine/core/AdaptiveNavigation';
import { InputController } from '../../engine/core/InputController';
import { TransformGizmoInput } from '../../engine/core/TransformGizmoInput';
import { ViewportCameraController } from '../../engine/core/ViewportCameraController';
import { createPointCloudEntity, type PointCloudMaterial, type PreviewCloud } from '../../point-cloud';
import { SingleGaussianDisplay } from '../../engine/modules/SingleGaussianDisplay';
import { apiFetch, getApiKey } from '../../api/api-auth';
import type { Region } from '../../api/merge-api';
import type { MergeReferenceOrigin } from './MergeReferences.vue';
import ViewportWatermark from '../../components/ViewportWatermark.vue';
import { MERGE_MODEL_COLORS, mergeModelColorRgb } from './model-colors';

const props = defineProps<{
  samples: number[][][]; regions: Region[]; drawing: [number, number][];
  selected: number; targetModel: number; drawingMode: boolean; editingRegion: number | null;
  displays: ('points' | 'gaussian')[]; gaussianUrls: string[]; gaussianFilenames: string[];
  trimmed: boolean[];
  modelTranslations: [number, number, number][]; modelRotations: number[][];
  modelAxes: number[][]; modelScales: number[]; visibleModels: boolean[];
  selectedVertex: number | null;
  operationHint: string;
  taskId?: string;
  referenceOrigin?: MergeReferenceOrigin;
}>();
const emit = defineEmits<{
  point: [point: [number, number]];
  finish: [];
  vertex: [index: number, point: [number, number]];
  vertexEnd: [];
  move: [model: number, delta: [number, number, number]];
  rotate: [model: number, delta: [number, number, number, number], pivot: [number, number, number]];
  moveEnd: [];
  vertexStart: [];
  vertexSelect: [index: number | null];
  vertexInsert: [index: number, point: [number, number]];
  vertexDelete: [index: number];
  gaussianLoading: [model: number, loading: boolean];
  notify: [message: string];
}>();
const viewport = ref<HTMLElement | null>(null);
const canvas = ref<HTMLCanvasElement | null>(null);
const error = ref('');
const referenceApp = shallowRef<pc.Application>();
let application: RegistrationApplication | null = null;
let camera: ViewportCameraController | null = null;
let adaptiveNav: AdaptiveNavigation | null = null;
let input: InputController | null = null;
let gizmo: pc.TranslateGizmo | null = null;
let rotateGizmo: pc.RotateGizmo | null = null;
let gizmoInput: TransformGizmoInput | null = null;
let roots: pc.Entity[] = [];
let centers: pc.Vec3[] = [];
let handle: pc.Entity | null = null;
let materials: PointCloudMaterial[] = [];
let gaussianParents: pc.Entity[] = [];
let gaussianDisplays: SingleGaussianDisplay[] = [];
let loadedGaussianUrls: string[] = [];
let gaussianLoadTokens: number[] = [];
let displayGeneration = 0;
let dragging = false;
let drawingPress = false;
let editingVertex: number | null = null;
let last = new pc.Vec3();
let lastRotation = new pc.Quat();
let fitted = false;
let fittedFromRegions = false;
const topLocked = ref(true);
const viewMode = ref<'2d' | '2.5d' | '3d'>('2d');
const compassDegrees = ref(0);
const selectedVertex = ref<number | null>(null);
const selectedVertexScreen = ref<[number, number]>([0, 0]);
const editHover = ref<{ kind: 'vertex' | 'edge'; index: number; screen: [number, number] } | null>(null);
type SnapCandidate = { kind: 'vertex' | 'midpoint' | 'edge' | 'close'; point: [number, number];
  screen: [number, number]; pointer: [number, number] };
const snapIndicator = ref<SnapCandidate | null>(null);
let sceneBounds = { min: new pc.Vec3(-1, -1, -1), max: new pc.Vec3(1, 1, 1) };
let vertexMarkSize = 0.05;
const onVertexPointerMove = (event: PointerEvent) => {
  if (editingVertex === null) return;
  updateSnapIndicator(event);
  const point = snapPoint(event, props.editingRegion);
  if (point) emit('vertex', editingVertex, point);
};
function updateSnapIndicator(event: PointerEvent) {
  if (!canvas.value || !canvas.value.contains(event.target as Node) ||
      (!props.drawingMode && editingVertex === null)) { snapIndicator.value = null; return; }
  const candidate = props.drawingMode && closeToFirstPoint(event)
    ? { kind: 'close' as const, point: props.drawing[0], screen: screenPoint(props.drawing[0])!, pointer: pointerPoint(event)! }
    : snapCandidate(event, editingVertex === null ? null : props.editingRegion);
  const previous = snapIndicator.value;
  if (!candidate || !previous || previous.kind !== candidate.kind ||
      Math.hypot(previous.screen[0] - candidate.screen[0], previous.screen[1] - candidate.screen[1]) > 0.5 ||
      Math.hypot(previous.pointer[0] - candidate.pointer[0], previous.pointer[1] - candidate.pointer[1]) > 0.5)
    snapIndicator.value = candidate;
}
function clearSnapIndicator() { snapIndicator.value = null; }
function updateEditHover(event: PointerEvent) {
  if (!canvas.value?.contains(event.target as Node) || props.editingRegion === null ||
      props.drawingMode || editingVertex !== null) { editHover.value = null; return; }
  const vertex = hitVertex(event, 18);
  if (vertex !== null) {
    const point = props.regions[props.editingRegion]?.polygon[vertex] as [number, number] | undefined;
    const screen = point && screenPoint(point);
    editHover.value = screen ? { kind: 'vertex', index: vertex, screen } : null;
    return;
  }
  const segment = hitSegment(event);
  const screen = segment && screenPoint(segment.point);
  editHover.value = segment && screen ? { kind: 'edge', index: segment.index, screen } : null;
}
function clearEditHover(event: PointerEvent) {
  if ((event.relatedTarget as HTMLElement | null)?.closest?.('.vertex-delete')) return;
  editHover.value = null;
}
const colors = MERGE_MODEL_COLORS.map((_, index) => new pc.Color(...mergeModelColorRgb(index)));

function computeRegionBounds() {
  const min = new pc.Vec3(Infinity, Infinity, -1);
  const max = new pc.Vec3(-Infinity, -Infinity, 1);
  for (const region of props.regions) {
    for (const point of region.polygon) {
      if (point[0] < min.x) min.x = point[0];
      if (point[1] < min.y) min.y = point[1];
      if (point[0] > max.x) max.x = point[0];
      if (point[1] > max.y) max.y = point[1];
    }
  }
  if (!Number.isFinite(min.x)) return null;
  return { min, max };
}
function computeBounds() {
  const min = new pc.Vec3(Infinity, Infinity, Infinity);
  const max = new pc.Vec3(-Infinity, -Infinity, -Infinity);
  for (const model of props.samples) for (const point of model) {
    min.min(new pc.Vec3(point[0], point[1], point[2]));
    max.max(new pc.Vec3(point[0], point[1], point[2]));
  }
  if (!Number.isFinite(min.x)) {
    const regionBounds = computeRegionBounds();
    if (regionBounds) return regionBounds;
    return { min: new pc.Vec3(-1, -1, -1), max: new pc.Vec3(1, 1, 1) };
  }
  return { min, max };
}
function fitRegionsEarly() {
  if (fitted || fittedFromRegions || !camera) return;
  const regionBounds = computeRegionBounds();
  if (!regionBounds) return;
  sceneBounds = regionBounds;
  vertexMarkSize = Math.max(sceneBounds.max.clone().sub(sceneBounds.min).length() / 120, 0.05);
  camera.fit();
  top();
  fittedFromRegions = true;
}
function bounds() { return sceneBounds; }
function replaceModels() {
  const current = application;
  if (!current) return;
  gizmo?.detach();
  roots.forEach(root => root.destroy()); materials.forEach(material => material.destroy());
  roots = []; centers = []; materials = [];
  sceneBounds = computeBounds();
  vertexMarkSize = Math.max(sceneBounds.max.clone().sub(sceneBounds.min).length() / 120, 0.05);
  props.samples.forEach((points, index) => {
    if (!points.length) return;
    const positions = new Float32Array(points.flat());
    const min = new pc.Vec3(Infinity, Infinity, Infinity);
    const max = new pc.Vec3(-Infinity, -Infinity, -Infinity);
    for (const point of points) { min.min(new pc.Vec3(...point)); max.max(new pc.Vec3(...point)); }
    const cloud: PreviewCloud = { positions, count: points.length, min, max };
    centers[index] = min.clone().add(max).mulScalar(0.5);
    const root = new pc.Entity(`Merge model ${index + 1}`);
    const child = createPointCloudEntity(current.app, cloud, colors[index % colors.length], `Merge ${index}`);
    root.addChild(child);
    current.app.root.addChild(root);
    root.enabled = props.displays[index] === 'points' && props.visibleModels[index] !== false;
    roots[index] = root;
    materials.push(child.render!.meshInstances[0].material as PointCloudMaterial);
  });
  ensureGaussianSlots();
  updateGaussianTransforms();
  selectModel();
  if (!props.samples.some(points => points.length)) {
    fitted = false;
    fittedFromRegions = false;
    fitRegionsEarly();
  } else if (!fitted) {
    camera?.fit();
    top();
    fitted = true;
  }
}
function ensureGaussianSlots() {
  const current = application;
  if (!current) return;
  while (gaussianDisplays.length > props.gaussianUrls.length) {
    gaussianDisplays.pop()?.destroy();
    gaussianParents.pop()?.destroy();
    loadedGaussianUrls.pop();
    gaussianLoadTokens.pop();
  }
  while (gaussianDisplays.length < props.gaussianUrls.length) {
    const index = gaussianDisplays.length;
    const parent = new pc.Entity(`Merge Gaussian ${index + 1}`);
    current.app.root.addChild(parent);
    gaussianParents.push(parent);
    gaussianDisplays.push(new SingleGaussianDisplay(current.app, parent, [0, 0, 0],
      visible => { if (roots[index]) roots[index].enabled = visible && props.visibleModels[index] !== false; }, 'merge'));
  }
}
function updateGaussianTransforms() {
  ensureGaussianSlots();
  gaussianParents.forEach((parent, index) => {
    parent.enabled = props.visibleModels[index] !== false;
    parent.setPosition(...(props.modelTranslations[index] ?? [0, 0, 0]));
    const [w, x, y, z] = props.modelRotations[index] ?? [1, 0, 0, 0];
    parent.setRotation(new pc.Quat(x, y, z, w).mul(
      new pc.Quat().setFromEulerAngles(props.modelAxes[index]?.[1] === -3 ? 90 : 0, 0, 0)));
    const factor = props.modelScales[index] ?? 1;
    parent.setLocalScale(factor, factor, factor);
  });
}
function updateMergeClips() {
  ensureGaussianSlots();
  gaussianDisplays.forEach((display, index) =>
    display.setMergeClip(props.regions, index, props.trimmed[index] === true));
}
async function updateDisplay() {
  const generation = ++displayGeneration;
  if (!application) return;
  ensureGaussianSlots();
  for (let index = 0; index < props.gaussianUrls.length; index++) {
    if (generation !== displayGeneration) return;
    if (props.displays[index] !== 'gaussian' || props.visibleModels[index] === false) {
      gaussianLoadTokens[index] = (gaussianLoadTokens[index] ?? 0) + 1;
      emit('gaussianLoading', index, false);
      gaussianDisplays[index]?.showPoints();
      loadedGaussianUrls[index] = '';
      if (roots[index]) roots[index].enabled = props.displays[index] === 'points' && props.visibleModels[index] !== false;
      continue;
    }
    let url = props.gaussianUrls[index];
    if (loadedGaussianUrls[index] === url) continue;
    loadedGaussianUrls[index] = url;
    const token = gaussianLoadTokens[index] = (gaussianLoadTokens[index] ?? 0) + 1;
    error.value = '';
    emit('gaussianLoading', index, true);
    let blobUrl = '';
    try {
      if (getApiKey() && props.gaussianFilenames[index] !== 'lod-meta.json') {
        const response = await apiFetch(url);
        if (!response.ok) throw new Error(`Gaussian LOD 请求失败：HTTP ${response.status}`);
        blobUrl = URL.createObjectURL(await response.blob());
        url = blobUrl;
      }
      await gaussianDisplays[index]?.show(url, props.gaussianFilenames[index] ?? `model-${index}.ply`);
    } catch (reason) {
      if (token === gaussianLoadTokens[index]) { loadedGaussianUrls[index] = ''; error.value = String(reason); }
    } finally {
      if (token === gaussianLoadTokens[index]) emit('gaussianLoading', index, false);
      if (blobUrl) URL.revokeObjectURL(blobUrl);
    }
  }
}
function selectModel() {
  gizmo?.detach();
  rotateGizmo?.detach();
  const root = roots[props.selected];
  if (root && props.visibleModels[props.selected] !== false && props.selected !== props.targetModel &&
      !props.drawingMode && props.editingRegion === null) {
    handle?.setPosition(centers[props.selected]);
    const [w, x, y, z] = props.modelRotations[props.selected] ?? [1, 0, 0, 0];
    handle?.setRotation(new pc.Quat(x, y, z, w));
    last.copy(centers[props.selected]);
    if (handle) {
      lastRotation.copy(handle.getRotation());
      gizmo?.attach(handle);
      rotateGizmo?.attach(handle);
    }
  }
}
function top() {
  const fromPerspective = viewMode.value === '3d';
  adaptiveNav?.cancelClickMove();
  viewMode.value = '2d';
  topLocked.value = true;
  camera?.setProjection(true, fromPerspective);
  camera?.setViewDirection(new pc.Vec3(0, 0, 1), new pc.Vec3(0, 1, 0));
}
function isometric() {
  viewMode.value = '2.5d';
  topLocked.value = false;
  camera?.setProjection(true);
  camera?.setViewDirection(new pc.Vec3(1, -1, 1), new pc.Vec3(0, 0, 1));
}
function fit() { camera?.fit(); top(); }
function centerModels() {
  const min = new pc.Vec3(Infinity, Infinity, Infinity);
  const max = new pc.Vec3(-Infinity, -Infinity, -Infinity);
  props.samples.forEach((points, index) => {
    if (props.visibleModels[index] === false) return;
    for (const point of points) {
      min.min(new pc.Vec3(point[0], point[1], point[2]));
      max.max(new pc.Vec3(point[0], point[1], point[2]));
    }
  });
  if (Number.isFinite(min.x)) camera?.frame({ min, max });
}
function resetView() { camera?.resetToOrigin(); top(); }
function perspective() {
  viewMode.value = '3d';
  topLocked.value = false;
  camera?.setProjection(false);
}
function cycleViewMode() {
  if (viewMode.value === '2d') isometric();
  else if (viewMode.value === '2.5d') perspective();
  else top();
}
defineExpose({ top, fit, isometric, perspective, cycleViewMode, centerModels, resetView, topLocked, viewMode, compassDegrees });
function vertexMarkHalfSize(point: number[]): number {
  const cam = application?.camera.camera;
  const el = canvas.value;
  if (!cam || !el) return vertexMarkSize;
  const h = Math.max(el.clientHeight, 1);
  const targetPx = 6;
  if (cam.projection === pc.PROJECTION_ORTHOGRAPHIC) {
    return Math.max(((cam.orthoHeight * 2) / h) * targetPx, 1e-4);
  }
  const delta = new pc.Vec3(point[0], point[1], 0).sub(application!.camera.getPosition());
  const depth = Math.max(delta.dot(application!.camera.forward), cam.nearClip);
  const worldHeight = 2 * depth * Math.tan((cam.fov * Math.PI) / 360);
  return Math.max((worldHeight / h) * targetPx, 1e-4);
}
function drawRegions() {
  if (!application) return;
  const draw = (points: number[][], color: pc.Color, closed: boolean) => {
    for (let index = 1; index < points.length; index++)
      application!.app.drawLine(new pc.Vec3(points[index - 1][0], points[index - 1][1], 0),
        new pc.Vec3(points[index][0], points[index][1], 0), color, false);
    if (closed && points.length > 2)
      application!.app.drawLine(new pc.Vec3(points.at(-1)![0], points.at(-1)![1], 0),
        new pc.Vec3(points[0][0], points[0][1], 0), color, false);
  };
  props.regions.forEach((region, index) => {
    draw(region.polygon, index === props.editingRegion ? pc.Color.YELLOW :
      new pc.Color(0.4, 0.85, 0.7), true);
    if (index === props.editingRegion) for (const point of region.polygon) {
      const arm = vertexMarkHalfSize(point);
      application!.app.drawLine(new pc.Vec3(point[0] - arm, point[1], 0),
        new pc.Vec3(point[0] + arm, point[1], 0), pc.Color.YELLOW, false);
      application!.app.drawLine(new pc.Vec3(point[0], point[1] - arm, 0),
        new pc.Vec3(point[0], point[1] + arm, 0), pc.Color.YELLOW, false);
    }
  });
  if (props.drawingMode) {
    draw(props.drawing, pc.Color.WHITE, false);
    for (const point of props.drawing) {
      const arm = vertexMarkHalfSize(point);
      application.app.drawLine(new pc.Vec3(point[0] - arm, point[1], 0),
        new pc.Vec3(point[0] + arm, point[1], 0), pc.Color.WHITE, false);
      application.app.drawLine(new pc.Vec3(point[0], point[1] - arm, 0),
        new pc.Vec3(point[0], point[1] + arm, 0), pc.Color.WHITE, false);
    }
  }
  if (selectedVertex.value !== null && props.editingRegion !== null) {
    const point = props.regions[props.editingRegion]?.polygon[selectedVertex.value];
    if (point) {
      const screen = screenPoint(point as [number, number]);
      if (screen && (Math.abs(screen[0] - selectedVertexScreen.value[0]) > 1 ||
          Math.abs(screen[1] - selectedVertexScreen.value[1]) > 1)) selectedVertexScreen.value = screen;
    }
  }
}
function planePoint(event: PointerEvent): [number, number] | null {
  if (!canvas.value || !application) return null;
  const rect = canvas.value.getBoundingClientRect();
  const x = event.clientX - rect.left;
  const y = event.clientY - rect.top;
  const component = application.camera.camera!;
  const near = component.screenToWorld(x, y, component.nearClip);
  const far = component.screenToWorld(x, y, component.farClip);
  const ratio = -near.z / (far.z - near.z);
  return Number.isFinite(ratio) && ratio >= 0 && ratio <= 1
    ? [near.x + (far.x - near.x) * ratio, near.y + (far.y - near.y) * ratio] : null;
}
function screenPoint(point: [number, number]): [number, number] | null {
  if (!application || !canvas.value) return null;
  const screen = application.camera.camera!.worldToScreen(new pc.Vec3(point[0], point[1], 0));
  return [screen.x, screen.y];
}
function pointerPoint(event: PointerEvent): [number, number] | null {
  if (!canvas.value) return null;
  const rect = canvas.value.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}
function snapCandidate(event: PointerEvent, excludeRegion: number | null): SnapCandidate | null {
  const pointer = pointerPoint(event);
  if (!pointer) return null;
  let best = 12;
  let snapped: SnapCandidate | null = null;
  for (let regionIndex = 0; regionIndex < props.regions.length; regionIndex++) {
    if (regionIndex === excludeRegion) continue;
    for (const point of props.regions[regionIndex].polygon) {
      const screen = screenPoint(point as [number, number]);
      if (!screen) continue;
      const distance = Math.hypot(pointer[0] - screen[0], pointer[1] - screen[1]);
      if (distance < best) { best = distance; snapped = { kind: 'vertex',
        point: [...point] as [number, number], screen, pointer }; }
    }
  }
  if (snapped) return snapped;
  for (let regionIndex = 0; regionIndex < props.regions.length; regionIndex++) {
    if (regionIndex === excludeRegion) continue;
    const polygon = props.regions[regionIndex].polygon;
    for (let index = 0; index < polygon.length; index++) {
      const a = polygon[index] as [number, number], b = polygon[(index + 1) % polygon.length] as [number, number];
      const point: [number, number] = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
      const screen = screenPoint(point);
      if (!screen) continue;
      const distance = Math.hypot(pointer[0] - screen[0], pointer[1] - screen[1]);
      if (distance < best) { best = distance; snapped = { kind: 'midpoint', point, screen, pointer }; }
    }
  }
  if (snapped) return snapped;
  for (let regionIndex = 0; regionIndex < props.regions.length; regionIndex++) {
    if (regionIndex === excludeRegion) continue;
    const polygon = props.regions[regionIndex].polygon;
    for (let index = 0; index < polygon.length; index++) {
      const a = polygon[index] as [number, number], b = polygon[(index + 1) % polygon.length] as [number, number];
      const sa = screenPoint(a), sb = screenPoint(b);
      if (!sa || !sb) continue;
      const dx = sb[0] - sa[0], dy = sb[1] - sa[1], lengthSquared = dx * dx + dy * dy;
      if (!lengthSquared) continue;
      const t = Math.max(0, Math.min(1, ((pointer[0] - sa[0]) * dx + (pointer[1] - sa[1]) * dy) / lengthSquared));
      const distance = Math.hypot(pointer[0] - sa[0] - t * dx, pointer[1] - sa[1] - t * dy);
      if (distance < best) { best = distance; snapped = { kind: 'edge',
        point: [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])],
        screen: [sa[0] + t * dx, sa[1] + t * dy], pointer }; }
    }
  }
  return snapped;
}
function snapPoint(event: PointerEvent, excludeRegion: number | null): [number, number] | null {
  return snapCandidate(event, excludeRegion)?.point ?? planePoint(event);
}
function hitSegment(event: PointerEvent): { index: number; point: [number, number] } | null {
  if (props.editingRegion === null) return null;
  const polygon = props.regions[props.editingRegion]?.polygon;
  const pointer = pointerPoint(event);
  if (!polygon || !pointer) return null;
  let best = 8;
  let hit: { index: number; point: [number, number] } | null = null;
  for (let index = 0; index < polygon.length; index++) {
    const a = polygon[index] as [number, number], b = polygon[(index + 1) % polygon.length] as [number, number];
    const sa = screenPoint(a), sb = screenPoint(b);
    if (!sa || !sb) continue;
    const dx = sb[0] - sa[0], dy = sb[1] - sa[1], lengthSquared = dx * dx + dy * dy;
    if (!lengthSquared) continue;
    const t = Math.max(0, Math.min(1, ((pointer[0] - sa[0]) * dx + (pointer[1] - sa[1]) * dy) / lengthSquared));
    const distance = Math.hypot(pointer[0] - sa[0] - t * dx, pointer[1] - sa[1] - t * dy);
    if (distance < best) { best = distance; hit = { index: index + 1,
      point: [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])] }; }
  }
  return hit;
}
function deleteSelectedVertex() {
  const index = editHover.value?.kind === 'vertex' ? editHover.value.index : selectedVertex.value;
  if (index === null) return;
  emit('vertexDelete', index);
  editHover.value = null;
  selectedVertex.value = null;
  emit('vertexSelect', null);
}
function hitVertex(event: PointerEvent, radius = 12): number | null {
  if (!application || !canvas.value || props.editingRegion === null) return null;
  const region = props.regions[props.editingRegion];
  if (!region) return null;
  const rect = canvas.value.getBoundingClientRect();
  for (let index = 0; index < region.polygon.length; index++) {
    const point = region.polygon[index];
    const screen = application.camera.camera!.worldToScreen(new pc.Vec3(point[0], point[1], 0));
    if (Math.hypot(event.clientX - rect.left - screen.x,
      event.clientY - rect.top - screen.y) <= radius) return index;
  }
  return null;
}
function closeToFirstPoint(event: PointerEvent): boolean {
  if (!application || !canvas.value || props.drawing.length < 3) return false;
  const first = props.drawing[0];
  const screen = application.camera.camera!.worldToScreen(new pc.Vec3(first[0], first[1], 0));
  const rect = canvas.value.getBoundingClientRect();
  return Math.hypot(event.clientX - rect.left - screen.x,
    event.clientY - rect.top - screen.y) <= 12;
}
onMounted(() => {
  if (!canvas.value || !viewport.value) return;
  try {
    application = new RegistrationApplication({ canvas: canvas.value, viewport: viewport.value });
    referenceApp.value = application.app;
    props.gaussianUrls.forEach((_, index) => {
      const parent = new pc.Entity(`Merge Gaussian ${index + 1}`);
      application!.app.root.addChild(parent);
      gaussianParents.push(parent);
      gaussianDisplays.push(new SingleGaussianDisplay(application!.app, parent, [0, 0, 0],
        visible => { if (roots[index]) roots[index].enabled = visible && props.visibleModels[index] !== false; }, 'merge'));
    });
    updateMergeClips();
    updateGaussianTransforms();
    sceneBounds = computeBounds();
    const diagonal = Math.max(sceneBounds.max.clone().sub(sceneBounds.min).length(), 1);
    camera = new ViewportCameraController({ camera: application.camera, canvas: canvas.value,
      orientationChanged: orientation => {
        const north = new pc.Vec3(0, 1, 0);
        compassDegrees.value = Math.atan2(north.dot(new pc.Vec3(orientation.right.x, orientation.right.y, orientation.right.z)),
          north.dot(new pc.Vec3(orientation.cubeUp.x, orientation.cubeUp.y, orientation.cubeUp.z))) * 180 / Math.PI;
      }, baseDiagonal: diagonal, getBounds: bounds });
    gizmo = new pc.TranslateGizmo(application.camera.camera!, pc.TranslateGizmo.createLayer(application.app, 'Merge model translation'));
    rotateGizmo = new pc.RotateGizmo(application.camera.camera!, pc.RotateGizmo.createLayer(application.app, 'Merge model rotation'));
    handle = new pc.Entity('Merge model handle');
    application.app.root.addChild(handle);
    gizmo.axisGap = 0.08; gizmo.axisLineLength = 0.72; gizmo.axisPlaneSize = 0.14; gizmo.axisPlaneGap = 0.22;
    gizmo.flipPlanes = true;
    rotateGizmo.centerRadius = 0.001; rotateGizmo.ringTolerance = 0.025;
    gizmoInput = new TransformGizmoInput(gizmo, rotateGizmo, active => { dragging = active; });
    gizmo.on(pc.TransformGizmo.EVENT_TRANSFORMMOVE, () => {
      const position = handle?.getPosition();
      if (!position) return;
      const delta: [number, number, number] = [position.x - last.x, position.y - last.y, position.z - last.z];
      roots[props.selected]?.translate(...delta);
      emit('move', props.selected, delta);
      last.copy(position);
    });
    gizmo.on(pc.TransformGizmo.EVENT_TRANSFORMEND, () => { dragging = false; emit('moveEnd'); });
    rotateGizmo.on(pc.TransformGizmo.EVENT_TRANSFORMMOVE, () => {
      if (!handle) return;
      const rotation = handle.getRotation().clone();
      const delta = rotation.clone().mul(lastRotation.clone().invert());
      const pivot = handle.getPosition().clone();
      const root = roots[props.selected];
      if (root) {
        root.setRotation(delta.clone().mul(root.getRotation()));
        root.setPosition(pivot.clone().add(delta.transformVector(root.getPosition().clone().sub(pivot))));
      }
      emit('rotate', props.selected, [delta.w, delta.x, delta.y, delta.z], [pivot.x, pivot.y, pivot.z]);
      lastRotation.copy(rotation);
    });
    rotateGizmo.on(pc.TransformGizmo.EVENT_TRANSFORMEND, () => { dragging = false; emit('moveEnd'); });
    adaptiveNav = new AdaptiveNavigation({
      app: application.app,
      canvas: canvas.value,
      cameraEntity: application.camera,
      camera,
      sceneSize: () => diagonal,
    });
    input = new InputController(canvas.value, camera, {
      orbitEnabled: () => viewMode.value === '3d',
      rightDragOrbit: () => viewMode.value === '2.5d',
      orbit: (dx, dy) => {
        if (viewMode.value === '2.5d') camera?.orbitByPixelsClamped(dx, dy, 12, 85);
        else camera?.orbitByPixels(dx, dy);
      },
      rightClick: event => { void adaptiveNav?.moveToClickPoint(event.clientX, event.clientY); },
      onPan: () => adaptiveNav?.cancelClickMove(),
      dolly: (delta) => adaptiveNav?.dolly(delta),
      onOrbit: () => adaptiveNav?.notifyRotate(),
      pointerDown: event => {
        if (event.button === 0 && props.editingRegion !== null) {
          editHover.value = null;
          editingVertex = hitVertex(event);
          if (editingVertex !== null) {
            selectedVertex.value = editingVertex;
            emit('vertexSelect', editingVertex);
            emit('vertexStart');
            return true;
          }
          const segment = hitSegment(event);
          if (segment) {
            emit('vertexInsert', segment.index, segment.point);
            selectedVertex.value = segment.index;
            emit('vertexSelect', segment.index);
            return true;
          }
          selectedVertex.value = null;
          emit('vertexSelect', null);
        }
        drawingPress = props.drawingMode && event.button === 0;
        return drawingPress;
      },
      pointerUp: event => {
        if (editingVertex !== null) { editingVertex = null; clearSnapIndicator(); emit('vertexEnd'); }
        else if (drawingPress && event.button === 0) {
          if (closeToFirstPoint(event)) emit('finish');
          else {
            const point = snapPoint(event, null);
            if (point) emit('point', point);
          }
        }
        drawingPress = false;
      },
      navigationBlocked: event => dragging || (event.button === 0 && Boolean(gizmoInput?.hovered)),
      dragBlocked: () => dragging,
    });
    window.addEventListener('pointermove', onVertexPointerMove);
    canvas.value.addEventListener('pointermove', updateSnapIndicator);
    canvas.value.addEventListener('pointerleave', clearSnapIndicator);
    canvas.value.addEventListener('pointermove', updateEditHover);
    canvas.value.addEventListener('pointerleave', clearEditHover);
    application.app.on('update', drawRegions);
    replaceModels(); top(); void updateDisplay();
  } catch (reason) { error.value = String(reason); }
});
watch(() => props.samples, replaceModels);
watch([() => props.regions, () => props.trimmed], () => {
  updateMergeClips();
  fitRegionsEarly();
}, { deep: true });
watch([() => props.displays, () => props.gaussianUrls, () => props.gaussianFilenames], () => { void updateDisplay(); }, { deep: true });
watch([() => props.modelTranslations, () => props.modelRotations, () => props.modelAxes, () => props.modelScales], updateGaussianTransforms, { deep: true });
watch(() => props.visibleModels, () => {
  updateGaussianTransforms();
  roots.forEach((root, index) => { if (root) root.enabled = props.displays[index] === 'points' && props.visibleModels[index] !== false; });
  void updateDisplay();
  selectModel();
}, { deep: true });
watch(() => props.selectedVertex, value => { selectedVertex.value = value; });
watch([() => props.selected, () => props.targetModel, () => props.drawingMode, () => props.editingRegion], selectModel);
watch(() => props.editingRegion, () => { selectedVertex.value = null; emit('vertexSelect', null); });
watch([() => props.drawingMode, () => props.editingRegion], () => { editHover.value = null; });
watch([() => props.drawingMode, () => props.editingRegion], () => { snapIndicator.value = null; });
onUnmounted(() => {
  displayGeneration++;
  window.removeEventListener('pointermove', onVertexPointerMove);
  canvas.value?.removeEventListener('pointermove', updateSnapIndicator);
  canvas.value?.removeEventListener('pointerleave', clearSnapIndicator);
  canvas.value?.removeEventListener('pointermove', updateEditHover);
  canvas.value?.removeEventListener('pointerleave', clearEditHover);
  application?.app.off('update', drawRegions);
  input?.destroy(); adaptiveNav?.destroy(); adaptiveNav = null; gizmoInput?.destroy(); gizmo?.destroy(); rotateGizmo?.destroy();
  handle?.destroy();
  roots.forEach(root => root.destroy()); materials.forEach(material => material.destroy());
  gaussianDisplays.forEach(display => display.destroy()); gaussianParents.forEach(parent => parent.destroy());
  referenceApp.value = undefined;
  application?.destroy();
});
</script>

<template>
  <div ref="viewport" class="merge-viewport">
    <canvas ref="canvas" aria-label="高斯合并三维预览" :class="{ 'drawing-cursor': drawingMode }"></canvas>
    <template v-if="snapIndicator">
      <svg class="snap-guide" aria-hidden="true"><line :x1="snapIndicator.pointer[0]" :y1="snapIndicator.pointer[1]"
        :x2="snapIndicator.screen[0]" :y2="snapIndicator.screen[1]" /></svg>
      <div class="snap-marker" :class="snapIndicator.kind" :style="{ left: `${snapIndicator.screen[0]}px`, top: `${snapIndicator.screen[1]}px` }"
        role="status" :aria-label="snapIndicator.kind === 'vertex' ? '捕捉端点' : snapIndicator.kind === 'midpoint' ? '捕捉中点' : snapIndicator.kind === 'close' ? '闭合边界' : '捕捉边线最近点'">
        <svg v-if="snapIndicator.kind === 'edge'" class="snap-nearest" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M1 1H23L12 12Z M1 23H23L12 12Z" />
        </svg>
        <svg v-else-if="snapIndicator.kind === 'midpoint'" class="snap-midpoint" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M12 2L22 17H2Z" />
        </svg>
        <span v-else class="snap-symbol"></span><span class="snap-label">{{ snapIndicator.kind === 'vertex' ? '端点' : snapIndicator.kind === 'midpoint' ? '中点' : snapIndicator.kind === 'close' ? '闭合' : '边线最近点' }}</span>
      </div>
    </template>
    <div v-if="editHover?.kind === 'edge'" class="edit-edge-hint"
      :style="{ left: `${editHover.screen[0]}px`, top: `${editHover.screen[1]}px` }" role="status">
      <span>＋</span><small>点击添加点</small>
    </div>
    <div v-if="editHover?.kind === 'vertex'" class="edit-vertex-hint"
      :style="{ left: `${editHover.screen[0]}px`, top: `${editHover.screen[1]}px` }" role="status">
      {{ regions[editingRegion!]?.polygon.length > 3 ? '拖动调整 · 点击 − 删除点' : '拖动调整 · 至少保留 3 点' }}
    </div>
    <button v-if="editingRegion !== null && regions[editingRegion]?.polygon.length > 3 &&
        (selectedVertex !== null || editHover?.kind === 'vertex')"
      type="button" class="vertex-delete" aria-label="删除选中顶点"
      :style="{ left: `${(editHover?.kind === 'vertex' ? editHover.screen[0] : selectedVertexScreen[0]) + 14}px`,
        top: `${(editHover?.kind === 'vertex' ? editHover.screen[1] : selectedVertexScreen[1]) - 14}px` }"
      @click="deleteSelectedVertex" @pointerleave="editHover = null">−</button>
    <slot
      name="overlay"
      :top-locked="topLocked"
      :view-mode="viewMode"
      :compass-degrees="compassDegrees"
      :reference-app="referenceApp"
      :fit="fit"
      :isometric="isometric"
      :perspective="perspective"
      :top="top"
      :cycle-view-mode="cycleViewMode"
      :center-models="centerModels"
      :reset-view="resetView"
      :error="error"
    />
    <p v-if="error" class="merge-viewport-error" role="alert">{{ error }}</p>
    <ViewportWatermark module="merge" :bottom-offset="10" :right-offset="12" />
  </div>
</template>

<style scoped>
.merge-viewport { position: relative; width: 100%; height: 100%; min-height: 0; overflow: hidden; background: #0a1019; }
.merge-viewport canvas { position: absolute; inset: 0; display: block; width: 100%; height: 100%; }
.merge-viewport canvas.drawing-cursor { cursor: crosshair; }
.snap-guide { position: absolute; inset: 0; width: 100%; height: 100%; z-index: 3; pointer-events: none; }
.snap-guide line { stroke: #ffe16a; stroke-width: 1.5; stroke-dasharray: 3 3; }
.snap-marker { position: absolute; z-index: 4; pointer-events: none; color: #ffe16a; }
.snap-symbol { position: absolute; box-sizing: border-box; width: 14px; height: 14px; left: -7px; top: -7px; border: 1px solid currentColor; }
.snap-nearest, .snap-midpoint { position: absolute; left: -12px; top: -12px; width: 24px; height: 24px; overflow: visible; fill: none; stroke: currentColor; stroke-width: 1.5; stroke-linejoin: round; }
.snap-marker.close .snap-symbol { border-radius: 50%; }
.snap-label { position: absolute; left: 13px; top: -13px; white-space: nowrap; padding: 2px 5px; border: 1px solid #c7a932; border-radius: 3px; background: #141922f0; font-size: 12px; line-height: 1.2; }
.snap-marker.edge .snap-label, .snap-marker.midpoint .snap-label { left: 18px; }
.edit-edge-hint, .edit-vertex-hint { position: absolute; z-index: 4; pointer-events: none; color: #ffe16a; }
.edit-edge-hint span { position: absolute; left: -8px; top: -8px; width: 16px; height: 16px; display: grid; place-items: center; border: 1px solid currentColor; border-radius: 50%; background: #0a1019; box-shadow: 0 0 0 4px #ffe16a35; line-height: 1; }
.edit-edge-hint small, .edit-vertex-hint { white-space: nowrap; padding: 3px 6px; border: 1px solid #c7a932; border-radius: 3px; background: #141922f0; font-size: 12px; }
.edit-edge-hint small { position: absolute; left: 14px; top: -13px; }
.edit-vertex-hint { transform: translate(18px, 14px); }
.vertex-delete { position: absolute; z-index: 5; width: 25px; height: 25px; padding: 0; border: 1px solid #fca5a5; border-radius: 50%; background: #451c22; color: #ffffff; cursor: pointer; }
.vertex-delete:hover { background: #6b242e; }
.merge-viewport-error { position: absolute; left: 10px; bottom: 48px; z-index: 5; margin: 0; max-width: min(520px, calc(100% - 20px)); padding: 6px 10px; border: 1px solid rgba(248, 113, 113, 0.45); border-radius: 5px; background: rgba(20, 25, 34, 0.94); color: #fca5a5; font-size: 12px; line-height: 1.45; box-shadow: 0 3px 12px #0004; }
</style>
