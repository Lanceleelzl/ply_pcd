<script setup lang="ts">
import * as pc from 'playcanvas';
import { onUnmounted, ref, shallowRef, watch } from 'vue';
import type { XYZ } from '../../coordinate-math';
import type { EditorGeography, EditorDisplayClip, EditorRule, EditorTransform } from '../../api/gaussian-editor-api';
import { loadPreview } from '../../point-cloud';
import { SingleModelEngine } from '../../engine/core/SingleModelEngine';
import { getGlobalSplatBudget } from '../../engine/core/Application';
import EditorReferences from './EditorReferences.vue';
import ViewportWatermark from '../../components/ViewportWatermark.vue';
import ViewportPerfControls from '../../components/ViewportPerfControls.vue';
import { activePreviewRules, containsEditorRule, keepsEditorPoint } from './editor-rule-preview';
import { clipToLocal, clipToScene } from './editor-clip-coordinates';
import { clipSegmentToNearPlane, projectedSegmentPoint, projectVisiblePoint } from './editor-boundary-projection';

const props = defineProps<{ previewUrl: string; gaussianUrl?: string | null; filename: string; gaussianLod?: number;
  adaptiveLodPreview?: boolean; geography?: EditorGeography;
  origin: XYZ; pointCount?: number; lodLabel: string; previewLodLabel: string; previewPointCount?: number;
  transform: EditorTransform; largeOriginalBytes?: number;
  largeOriginalCount?: number;
  rules: EditorRule[]; previewRules?: boolean; selectedRuleIndex?: number | null; polygonDraft: [number, number][]; editingPolygonIndex?: number | null;
  snappingPolygon?: boolean; drawingPolygon?: boolean; drawingRectangle?: boolean; editingVolumeIndex?: number | null;
  clipEditing?: boolean; pickingPoint?: boolean;
  clip: EditorDisplayClip }>();
const emit = defineEmits<{ pick: [point: XYZ]; pickPolygon: [point: [number, number]];
  closePolygon: []; finishEditing: []; selectRule: [index: number | null]; editRule: [index: number];
  pickingChanged: [active: boolean];
  insertVertex: [index: number, point: [number, number]];
  notify: [message: string]; clearNotify: [message: string]; moveVertex: [index: number, point: [number, number]];
  moveVolumeCenter: [point: [number, number]]; moveVolumeHeight: [height: number];
  moveVolumeRadius: [radius: number]; moveBoxSize: [axis: number, size: number];
  rotateBox: [rotation: [number, number, number, number]];
  clipValuesChanged: [values: { min: XYZ; max: XYZ; center: XYZ; size: XYZ }];
  toolbarHeightChanged: [height: number] }>();
const canvas = ref<HTMLCanvasElement | null>(null);
const toolbar = ref<HTMLElement | null>(null);
watch(toolbar, (element, _previous, onCleanup) => {
  if (!element) return;
  const observer = new ResizeObserver(() => emit('toolbarHeightChanged', Math.ceil(element.getBoundingClientRect().height) + 24));
  observer.observe(element);
  onCleanup(() => observer.disconnect());
}, { flush: 'post' });
const loading = ref(false);
const loadingStage = ref('');
const loadingSeconds = ref(0);
const loaded = ref(false);
const topView = ref(false);
const fps = ref(0);
const submittedSplats = ref(0);
const allocatedVramMiB = ref(0);
const globalBudgetM = () => Math.max(1, Math.round(getGlobalSplatBudget().budgetMillion / 100));
const adaptiveBudgetMillions = ref(globalBudgetM());
let gaussianShownAt = 0;
let slowFpsSamples = 0;
const previewCount = ref<number | null>(null);
const sampleCount = ref(0);
const boundaryLines = ref<Array<{ key: string; points: string; action: 'keep' | 'remove'; draft: boolean; volume: boolean; selected: boolean }>>([]);
const vertexHandles = ref<Array<{ index: number; x: number; y: number }>>([]);
const snapHint = ref<{ x: number; y: number; kind: 'vertex' | 'midpoint' | 'edge' | 'close' } | null>(null);
const insertHint = ref<{ x: number; y: number } | null>(null);
const volumeCenterHandle = ref<{ x: number; y: number } | null>(null);
const volumeHeightHandle = ref<{ x: number; y: number } | null>(null);
const volumeRadiusHandle = ref<{ x: number; y: number } | null>(null);
const volumeDepthRadiusHandle = ref<{ x: number; y: number } | null>(null);
const boxSizeHandles = ref<Array<{ axis: number; x: number; y: number }>>([]);
const boxRotationHandles = ref<Array<{ axis: number; x: number; y: number }>>([]);
const sceneSize = ref({ width: 1, height: 1 });
let draggingVertex: number | null = null;
let vertexDragStart: { index: number; x: number; y: number; moved: boolean } | null = null;
let draggingVolume = false;
let draggingHeight = false;
let draggingRadius = false;
let draggingDepthRadius = false;
let draggingBoxAxis: number | null = null;
let draggingRotation: { axis: XYZ; reference: XYZ; center: XYZ; base: [number, number, number, number] } | null = null;
let engine: SingleModelEngine | null = null;
const referenceEngine = shallowRef<SingleModelEngine>();
let aborter: AbortController | null = null;
let statsTimer: ReturnType<typeof setInterval> | null = null;
let boundaryFrame: pc.EventHandle | undefined;
let loadingTimer: ReturnType<typeof setInterval> | null = null;
let lastGaussianError = '';
let displayGeneration = 0;
let lastPointer: [number, number] | null = null;
let polygonPointerDown: [number, number] | null = null;
let rightClickDown: [number, number] | null = null;

function hitDraftSegment(pointer: [number, number]) {
  if (props.editingPolygonIndex == null || props.polygonDraft.length < 3 || !engine) return null;
  const camera = engine.application.camera.camera;
  if (!camera) return null;
  const bounds = engine.scene.bounds(), origin = engine.scene.displayOrigin;
  const z = (bounds.min.z + bounds.max.z) / 2;
  const project = (point: [number, number]): [number, number] => {
    const screen = camera.worldToScreen(new pc.Vec3(point[0] - origin[0], point[1] - origin[1], z));
    return [screen.x, screen.y];
  };
  const depth = (point: [number, number]) => camera.entity.forward.dot(
    new pc.Vec3(point[0] - origin[0], point[1] - origin[1], z).sub(camera.entity.getPosition()));
  let best = 8;
  let hit: { index: number; point: [number, number]; x: number; y: number } | null = null;
  for (let index = 0; index < props.polygonDraft.length; index++) {
    const a = props.polygonDraft[index], b = props.polygonDraft[(index + 1) % props.polygonDraft.length];
    if (depth(a) >= camera.nearClip && Math.hypot(...project(a).map((value, axis) => pointer[axis] - value)) < 10
      || depth(b) >= camera.nearClip && Math.hypot(...project(b).map((value, axis) => pointer[axis] - value)) < 10) continue;
    const segment = clipSegmentToNearPlane([a[0], a[1], 0], [b[0], b[1], 0], depth(a), depth(b), camera.nearClip);
    if (!segment) continue;
    const candidate = projectedSegmentPoint([segment[0][0], segment[0][1]], [segment[1][0], segment[1][1]], pointer, project, best);
    if (candidate && candidate.distance < best) {
      best = candidate.distance;
      hit = { index: index + 1, point: candidate.point, x: candidate.screen[0], y: candidate.screen[1] };
    }
  }
  return hit;
}

function snapPolygon(screenPoint: [number, number]): { point: [number, number]; x: number; y: number;
  kind: 'vertex' | 'midpoint' | 'edge' } | null {
  if (!props.snappingPolygon || !engine || !canvas.value) return null;
  const camera = engine.application.camera.camera;
  if (!camera) return null;
  const bounds = engine.scene.bounds(), origin = engine.scene.displayOrigin;
  const z = (bounds.min.z + bounds.max.z) / 2;
  const project = (point: [number, number]) => {
    const screen = camera.worldToScreen(new pc.Vec3(point[0] - origin[0], point[1] - origin[1], z));
    return [screen.x, screen.y] as [number, number];
  };
  const depth = (point: [number, number]) => camera.entity.forward.dot(
    new pc.Vec3(point[0] - origin[0], point[1] - origin[1], z).sub(camera.entity.getPosition()));
  const polygons = props.rules.flatMap((rule, index) => rule.type === 'polygon' && index !== props.editingPolygonIndex
    ? [rule.points] : []);
  let best = 12;
  let result: ReturnType<typeof snapPolygon> = null;
  for (const kind of ['vertex', 'midpoint', 'edge'] as const) {
    for (const polygon of polygons) for (let index = 0; index < polygon.length; index++) {
      const a = polygon[index], b = polygon[(index + 1) % polygon.length];
      const sa = project(a), sb = project(b);
      let point: [number, number], screen: [number, number];
      if (kind === 'vertex') {
        if (depth(a) < camera.nearClip) continue;
        point = a; screen = sa;
      }
      else if (kind === 'midpoint') {
        point = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
        if (depth(point) < camera.nearClip) continue;
        screen = project(point);
      } else {
        const segment = clipSegmentToNearPlane([a[0], a[1], 0], [b[0], b[1], 0], depth(a), depth(b), camera.nearClip);
        if (!segment) continue;
        const candidate = projectedSegmentPoint([segment[0][0], segment[0][1]], [segment[1][0], segment[1][1]], screenPoint, project, best);
        if (!candidate) continue;
        point = candidate.point; screen = candidate.screen;
      }
      const distance = Math.hypot(screenPoint[0] - screen[0], screenPoint[1] - screen[1]);
      if (distance < best) { best = distance; result = { point: [...point], x: screen[0], y: screen[1], kind }; }
    }
    if (result) break;
  }
  return result;
}
function hitFirstDraftVertex(screenPoint: [number, number]): { x: number; y: number } | null {
  if (!props.drawingPolygon || props.drawingRectangle || props.polygonDraft.length < 3) return null;
  const first = vertexHandles.value.find(handle => handle.index === 0);
  if (!first) return null;
  return Math.hypot(screenPoint[0] - first.x, screenPoint[1] - first.y) <= 12 ? { x: first.x, y: first.y } : null;
}
function updateSnapHint(event: PointerEvent): void {
  if (!canvas.value || !props.snappingPolygon) { snapHint.value = null; insertHint.value = null; return; }
  const rect = canvas.value.getBoundingClientRect();
  lastPointer = [event.clientX - rect.left, event.clientY - rect.top];
  const closeTarget = hitFirstDraftVertex(lastPointer);
  if (closeTarget) {
    snapHint.value = { x: closeTarget.x, y: closeTarget.y, kind: 'close' };
    insertHint.value = null;
    return;
  }
  const candidate = props.drawingPolygon ? snapPolygon(lastPointer) : null;
  snapHint.value = candidate ? { x: candidate.x, y: candidate.y, kind: candidate.kind } : null;
  const segment = !props.drawingPolygon ? hitDraftSegment(lastPointer) : null;
  insertHint.value = segment ? { x: segment.x, y: segment.y } : null;
}
function screenToBoundaryPlane(screen: [number, number]): [number, number] | null {
  if (!engine) return null;
  const camera = engine.application.camera.camera;
  if (!camera) return null;
  const bounds = engine.scene.bounds(), origin = engine.scene.displayOrigin;
  const z = (bounds.min.z + bounds.max.z) / 2;
  const near = camera.screenToWorld(screen[0], screen[1], camera.nearClip);
  const far = camera.screenToWorld(screen[0], screen[1], camera.farClip);
  const delta = far.z - near.z;
  if (Math.abs(delta) < 1e-8) return null;
  const ratio = (z - near.z) / delta;
  if (ratio < 0 || ratio > 1) return null;
  return [near.x + (far.x - near.x) * ratio + origin[0],
    near.y + (far.y - near.y) * ratio + origin[1]];
}
function polygonArea(points: [number, number][]): number {
  let area = 0;
  for (let index = 0; index < points.length; index++) {
    const [x1, y1] = points[index], [x2, y2] = points[(index + 1) % points.length];
    area += x1 * y2 - x2 * y1;
  }
  return Math.abs(area) / 2;
}
function hitRuleAtScreen(screen: [number, number]): number | null {
  if (!engine || !props.rules.length) return null;
  const camera = engine.application.camera.camera;
  if (!camera) return null;
  const bounds = engine.scene.bounds(), origin = engine.scene.displayOrigin;
  const z = (bounds.min.z + bounds.max.z) / 2;
  const planePoint = screenToBoundaryPlane(screen);
  let bestIndex: number | null = null;
  let bestScore = Infinity;
  const project = (point: [number, number]): [number, number] => {
    const projected = camera.worldToScreen(new pc.Vec3(point[0] - origin[0], point[1] - origin[1], z));
    return [projected.x, projected.y];
  };
  const depth = (point: [number, number]) => camera.entity.forward.dot(
    new pc.Vec3(point[0] - origin[0], point[1] - origin[1], z).sub(camera.entity.getPosition()));
  props.rules.forEach((rule, index) => {
    if (rule.type === 'polygon') {
      if (planePoint && containsEditorRule(rule, [planePoint[0], planePoint[1], 0])) {
        const area = polygonArea(rule.points);
        if (area < bestScore) { bestScore = area; bestIndex = index; }
        return;
      }
      for (let edge = 0; edge < rule.points.length; edge++) {
        const a = rule.points[edge], b = rule.points[(edge + 1) % rule.points.length];
        const segment = clipSegmentToNearPlane([a[0], a[1], 0], [b[0], b[1], 0], depth(a), depth(b), camera.nearClip);
        if (!segment) continue;
        const candidate = projectedSegmentPoint([segment[0][0], segment[0][1]], [segment[1][0], segment[1][1]], screen, project, 8);
        if (candidate && candidate.distance < bestScore) { bestScore = candidate.distance; bestIndex = index; }
      }
    } else {
      const worldCenter = new pc.Vec3(rule.center[0] - origin[0], rule.center[1] - origin[1], rule.center[2] - origin[2]);
      const centerDepth = camera.entity.forward.dot(worldCenter.clone().sub(camera.entity.getPosition()));
      if (centerDepth < camera.nearClip) return;
      const projected = camera.worldToScreen(worldCenter);
      const distance = Math.hypot(screen[0] - projected.x, screen[1] - projected.y);
      if (distance <= 18 && distance < bestScore) { bestScore = distance; bestIndex = index; }
    }
  });
  return bestIndex;
}
function handleRuleDblClick(event: MouseEvent): void {
  if (props.drawingPolygon || props.pickingPoint || props.clipEditing || !canvas.value || !engine) return;
  const rect = canvas.value.getBoundingClientRect();
  const hit = hitRuleAtScreen([event.clientX - rect.left, event.clientY - rect.top]);
  if (hit === null || hit === props.editingPolygonIndex || hit === props.editingVolumeIndex) return;
  emit('editRule', hit);
}
function startPolygonPick(event: PointerEvent): void {
  updateSnapHint(event);
  if (!canvas.value) { polygonPointerDown = null; rightClickDown = null; return; }
  const rect = canvas.value.getBoundingClientRect();
  const pointer: [number, number] = [event.clientX - rect.left, event.clientY - rect.top];
  if (event.button === 2) {
    polygonPointerDown = null;
    const editing = props.drawingPolygon || props.editingPolygonIndex != null || props.editingVolumeIndex != null;
    rightClickDown = editing && !props.drawingRectangle ? pointer : null;
    return;
  }
  rightClickDown = null;
  if (event.button !== 0) { polygonPointerDown = null; return; }
  const active = props.snappingPolygon && (props.drawingPolygon || props.editingPolygonIndex != null);
  const selectable = !props.pickingPoint && !props.clipEditing && props.rules.length > 0;
  polygonPointerDown = active || selectable ? pointer : null;
}
function finishPolygonPick(event: PointerEvent): void {
  if (event.button === 2) {
    const start = rightClickDown;
    rightClickDown = null;
    if (!start || !canvas.value || !engine) return;
    const rect = canvas.value.getBoundingClientRect();
    const screen: [number, number] = [event.clientX - rect.left, event.clientY - rect.top];
    if (Math.hypot(screen[0] - start[0], screen[1] - start[1]) <= 4 && hitRuleAtScreen(screen) === null) {
      snapHint.value = null;
      insertHint.value = null;
      emit('finishEditing');
    }
    return;
  }
  const start = polygonPointerDown;
  polygonPointerDown = null;
  if (!start || !canvas.value || !engine) return;
  const rect = canvas.value.getBoundingClientRect();
  const screen: [number, number] = [event.clientX - rect.left, event.clientY - rect.top];
  if (Math.hypot(screen[0] - start[0], screen[1] - start[1]) > 4) return;
  if (!props.drawingPolygon) {
    if (props.snappingPolygon && props.editingPolygonIndex != null) {
      const segment = hitDraftSegment(screen);
      if (segment) {
        emit('insertVertex', segment.index, segment.point);
        insertHint.value = null;
        return;
      }
    }
    if (!props.pickingPoint && !props.clipEditing && props.rules.length) {
      const hit = hitRuleAtScreen(screen);
      if (hit !== null) emit('selectRule', hit);
      else if (props.editingPolygonIndex == null && props.editingVolumeIndex == null) emit('selectRule', null);
    }
    insertHint.value = null;
    return;
  }
  if (!props.snappingPolygon) return;
  if (hitFirstDraftVertex(screen)) {
    snapHint.value = null;
    emit('closePolygon');
    return;
  }
  const snapped = snapPolygon(screen);
  if (snapped) { emit('pickPolygon', snapped.point); return; }
  const camera = engine.application.camera.camera;
  if (!camera) return;
  const bounds = engine.scene.bounds(), origin = engine.scene.displayOrigin;
  const z = (bounds.min.z + bounds.max.z) / 2;
  const near = camera.screenToWorld(screen[0], screen[1], camera.nearClip);
  const far = camera.screenToWorld(screen[0], screen[1], camera.farClip);
  const delta = far.z - near.z;
  if (Math.abs(delta) < 1e-8) { emit('notify', '当前视角与平面平行，请切换俯视后绘制'); return; }
  const ratio = (z - near.z) / delta;
  if (ratio < 0 || ratio > 1) return;
  emit('pickPolygon', [near.x + (far.x - near.x) * ratio + origin[0],
    near.y + (far.y - near.y) * ratio + origin[1]]);
}

function rotateBoxVector(local: XYZ, [w, qx, qy, qz]: [number, number, number, number]): XYZ {
  const cross: XYZ = [qy * local[2] - qz * local[1], qz * local[0] - qx * local[2], qx * local[1] - qy * local[0]];
  const t = cross.map(value => 2 * value) as XYZ;
  return [local[0] + w * t[0] + qy * t[2] - qz * t[1],
    local[1] + w * t[1] + qz * t[0] - qx * t[2],
    local[2] + w * t[2] + qx * t[1] - qy * t[0]];
}

function updateBoundaryLines(): void {
  if (!engine || !canvas.value) return;
  const component = engine.application.camera.camera;
  if (!component) return;
  const bounds = engine.scene.bounds();
  const z = (bounds.min.z + bounds.max.z) / 2;
  const origin = engine.scene.displayOrigin;
  const depth = (point: XYZ) => component.entity.forward.dot(
    new pc.Vec3(...point.map((value, axis) => value - origin[axis])).sub(component.entity.getPosition()));
  const projectPoint = ([x, y, height]: XYZ) => {
    const screen = component.worldToScreen(new pc.Vec3(x - origin[0], y - origin[1], height - origin[2]));
    return `${screen.x.toFixed(1)},${screen.y.toFixed(1)}`;
  };
  const project3d = (vertices: XYZ[], closed = false): string[] => {
    const points = closed ? [...vertices, vertices[0]] : vertices;
    if (points.every(point => depth(point) >= component.nearClip)) return [points.map(projectPoint).join(' ')];
    const segments: string[] = [];
    for (let index = 1; index < points.length; index++) {
      const segment = clipSegmentToNearPlane(points[index - 1], points[index],
        depth(points[index - 1]), depth(points[index]), component.nearClip);
      if (segment) segments.push(segment.map(projectPoint).join(' '));
    }
    return segments;
  };
  const project2d = (vertices: [number, number][], closed = false) =>
    project3d(vertices.map(([x, y]) => [x, y, z + origin[2]]), closed);
  const lines: typeof boundaryLines.value = [];
  props.rules.forEach((rule, index) => {
    const selected = index === props.selectedRuleIndex || index === props.editingPolygonIndex || index === props.editingVolumeIndex;
    if (rule.type === 'polygon') {
      project2d(rule.points, true).forEach((points, segment) => lines.push({ key: `rule-${index}-${segment}`,
        points, action: rule.action, draft: false, volume: false, selected }));
    } else if (rule.type === 'sphere') {
      for (let plane = 0; plane < 3; plane++) {
        const points: XYZ[] = Array.from({ length: 32 }, (_, step) => {
          const angle = step * Math.PI / 16;
          const point = [...rule.center] as XYZ;
          point[(plane + 1) % 3] += Math.cos(angle) * rule.radius;
          point[(plane + 2) % 3] += Math.sin(angle) * rule.radius;
          return point;
        });
        project3d(points, true).forEach((points, segment) => lines.push({ key: `rule-${index}-circle-${plane}-${segment}`,
          points, action: rule.action, draft: false, volume: true, selected }));
      }
    } else {
      const corners: XYZ[] = Array.from({ length: 8 }, (_, corner) => {
        const local = rule.size.map((size, axis) => size * (corner & (1 << axis) ? 0.5 : -0.5)) as XYZ;
        const rotated = rotateBoxVector(local, rule.rotation);
        return rotated.map((value, axis) => value + rule.center[axis]) as XYZ;
      });
      for (let corner = 0; corner < 8; corner++) for (let axis = 0; axis < 3; axis++) {
        if (corner & (1 << axis)) continue;
        project3d([corners[corner], corners[corner | (1 << axis)]]).forEach((points, segment) =>
          lines.push({ key: `rule-${index}-edge-${corner}-${axis}-${segment}`,
            points, action: rule.action, draft: false, volume: true, selected }));
      }
    }
  });
  if (props.polygonDraft.length) project2d(props.polygonDraft).forEach((points, segment) =>
    lines.push({ key: `draft-${segment}`, points, action: 'keep', draft: true, volume: false, selected: false }));
  const handles = props.polygonDraft.flatMap(([x, y], index) => {
    if (depth([x, y, z + origin[2]]) < component.nearClip) return [];
    const screen = component.worldToScreen(new pc.Vec3(x - origin[0], y - origin[1], z));
    return [{ index, x: screen.x, y: screen.y }];
  });
  const width = canvas.value.clientWidth, height = canvas.value.clientHeight;
  if (width !== sceneSize.value.width || height !== sceneSize.value.height) sceneSize.value = { width, height };
  if (JSON.stringify(lines) !== JSON.stringify(boundaryLines.value)) boundaryLines.value = lines;
  if (JSON.stringify(handles) !== JSON.stringify(vertexHandles.value)) vertexHandles.value = handles;
  const selected = props.editingVolumeIndex === null || props.editingVolumeIndex === undefined
    ? null : props.rules[props.editingVolumeIndex];
  const projectHandle = (point: XYZ) => projectVisiblePoint(point, depth(point), component.nearClip,
    value => component.worldToScreen(new pc.Vec3(...value.map((coordinate, axis) => coordinate - origin[axis]))));
  if (selected && selected.type !== 'polygon') {
    const screen = projectHandle(selected.center);
    if (JSON.stringify(volumeCenterHandle.value) !== JSON.stringify(screen)) volumeCenterHandle.value = screen;
    const heightOffset = selected.type === 'sphere' ? selected.radius * 0.7 : Math.max(...selected.size) * 1.1;
    const heightScreen = projectHandle([selected.center[0], selected.center[1], selected.center[2] + heightOffset]);
    if (JSON.stringify(volumeHeightHandle.value) !== JSON.stringify(heightScreen)) volumeHeightHandle.value = heightScreen;
  } else {
    if (volumeCenterHandle.value) volumeCenterHandle.value = null;
    if (volumeHeightHandle.value) volumeHeightHandle.value = null;
  }
  if (selected?.type === 'sphere') {
    const screen = projectHandle([selected.center[0] + selected.radius, selected.center[1], selected.center[2]]);
    if (JSON.stringify(volumeRadiusHandle.value) !== JSON.stringify(screen)) volumeRadiusHandle.value = screen;
    const depthScreen = projectHandle([selected.center[0], selected.center[1], selected.center[2] - selected.radius]);
    const center = volumeCenterHandle.value;
    const height = volumeHeightHandle.value;
    const depthHandle = depthScreen && (draggingDepthRadius
      || (!center || Math.hypot(depthScreen.x - center.x, depthScreen.y - center.y) >= 20)
      && (!height || Math.hypot(depthScreen.x - height.x, depthScreen.y - height.y) >= 20)) ? depthScreen : null;
    if (JSON.stringify(depthHandle) !== JSON.stringify(volumeDepthRadiusHandle.value))
      volumeDepthRadiusHandle.value = depthHandle;
  } else {
    if (volumeRadiusHandle.value) volumeRadiusHandle.value = null;
    if (volumeDepthRadiusHandle.value) volumeDepthRadiusHandle.value = null;
  }
  const boxHandles = selected?.type === 'box' ? ([0, 1, 2] as const).flatMap(axis => {
    const local: XYZ = [0, 0, 0];
    local[axis] = selected.size[axis] / 2;
    const rotated = rotateBoxVector(local, selected.rotation);
    const screen = projectHandle(rotated.map((value, index) => value + selected.center[index]) as XYZ);
    return screen ? [{ axis, x: screen.x, y: screen.y }] : [];
  }) : [];
  if (JSON.stringify(boxHandles) !== JSON.stringify(boxSizeHandles.value)) boxSizeHandles.value = boxHandles;
  const rotationHandles = selected?.type === 'box' ? ([0, 1, 2] as const).flatMap(axis => {
    const local: XYZ = [0, 0, 0];
    local[(axis + 1) % 3] = Math.max(...selected.size) * 0.7;
    const rotated = rotateBoxVector(local, selected.rotation);
    const screen = projectHandle(rotated.map((value, index) => value + selected.center[index]) as XYZ);
    return screen ? [{ axis, x: screen.x, y: screen.y }] : [];
  }) : [];
  if (JSON.stringify(rotationHandles) !== JSON.stringify(boxRotationHandles.value)) boxRotationHandles.value = rotationHandles;
}

function moveVertex(event: PointerEvent): void {
  if (draggingVertex === null || !engine || !canvas.value) return;
  if (vertexDragStart && !vertexDragStart.moved) {
    if (Math.hypot(event.clientX - vertexDragStart.x, event.clientY - vertexDragStart.y) <= 4) return;
    vertexDragStart.moved = true;
  }
  const camera = engine.application.camera.camera;
  if (!camera) return;
  const bounds = engine.scene.bounds();
  const z = (bounds.min.z + bounds.max.z) / 2;
  const canvasBounds = canvas.value.getBoundingClientRect();
  const x = event.clientX - canvasBounds.left, y = event.clientY - canvasBounds.top;
  const snapped = snapPolygon([x, y]);
  snapHint.value = snapped ? { x: snapped.x, y: snapped.y, kind: snapped.kind } : null;
  if (snapped) { emit('moveVertex', draggingVertex, snapped.point); return; }
  const near = camera.screenToWorld(x, y, camera.nearClip);
  const far = camera.screenToWorld(x, y, camera.farClip);
  const delta = far.z - near.z;
  if (Math.abs(delta) < 1e-8) return;
  const ratio = (z - near.z) / delta;
  if (ratio < 0 || ratio > 1) return;
  const origin = engine.scene.displayOrigin;
  emit('moveVertex', draggingVertex, [near.x + (far.x - near.x) * ratio + origin[0],
    near.y + (far.y - near.y) * ratio + origin[1]]);
}
function startVertexDrag(index: number, event: PointerEvent): void {
  draggingVertex = index;
  vertexDragStart = { index, x: event.clientX, y: event.clientY, moved: false };
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function endVertexDrag(event: PointerEvent): void {
  const start = vertexDragStart;
  draggingVertex = null;
  vertexDragStart = null;
  snapHint.value = null;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  if (event.type === 'pointerup' && start && !start.moved && start.index === 0
    && props.drawingPolygon && !props.drawingRectangle && props.polygonDraft.length >= 3) {
    emit('closePolygon');
    return;
  }
  applyRules();
}
function pointOnVolumePlane(event: PointerEvent): [number, number] | null {
  if (!engine || !canvas.value || props.editingVolumeIndex === null
    || props.editingVolumeIndex === undefined) return null;
  const rule = props.rules[props.editingVolumeIndex];
  const camera = engine.application.camera.camera;
  if (!rule || rule.type === 'polygon' || !camera) return null;
  const bounds = canvas.value.getBoundingClientRect();
  const near = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.nearClip);
  const far = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.farClip);
  const origin = engine.scene.displayOrigin;
  const z = rule.center[2] - origin[2];
  const delta = far.z - near.z;
  if (Math.abs(delta) < 1e-8) return null;
  const ratio = (z - near.z) / delta;
  if (ratio < 0 || ratio > 1) return null;
  return [near.x + (far.x - near.x) * ratio + origin[0],
    near.y + (far.y - near.y) * ratio + origin[1]];
}
function moveVolume(event: PointerEvent): void {
  if (!draggingVolume) return;
  const point = pointOnVolumePlane(event);
  if (point) emit('moveVolumeCenter', point);
}
function moveVolumeRadius(event: PointerEvent): void {
  if (!draggingRadius || props.editingVolumeIndex === null || props.editingVolumeIndex === undefined) return;
  const rule = props.rules[props.editingVolumeIndex];
  if (rule?.type !== 'sphere') return;
  const point = pointOnVolumePlane(event);
  if (point) emit('moveVolumeRadius', Math.max(0.001, Math.hypot(point[0] - rule.center[0], point[1] - rule.center[1])));
}
function pointerDistanceAlongVolumeZ(event: PointerEvent): number | null {
  if (!engine || !canvas.value || props.editingVolumeIndex == null) return null;
  const rule = props.rules[props.editingVolumeIndex];
  const camera = engine.application.camera.camera;
  if (!rule || rule.type === 'polygon' || !camera) return null;
  const bounds = canvas.value.getBoundingClientRect();
  const near = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.nearClip);
  const far = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.farClip);
  const direction = far.sub(near).normalize();
  const denominator = 1 - direction.z * direction.z;
  if (denominator < 1e-5) return null;
  const origin = engine.scene.displayOrigin;
  const offset = new pc.Vec3(near.x + origin[0] - rule.center[0],
    near.y + origin[1] - rule.center[1], near.z + origin[2] - rule.center[2]);
  return (offset.z - direction.z * direction.dot(offset)) / denominator;
}
function startVolumeDrag(event: PointerEvent): void {
  draggingVolume = true;
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function endVolumeDrag(event: PointerEvent): void {
  draggingVolume = false;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  applyRules();
}
function moveVolumeHeight(event: PointerEvent): void {
  if (!draggingHeight || props.editingVolumeIndex == null) return;
  const rule = props.rules[props.editingVolumeIndex];
  if (!rule || rule.type === 'polygon') return;
  const distance = pointerDistanceAlongVolumeZ(event);
  if (distance === null) return;
  emit('moveVolumeHeight', rule.center[2] + distance - (rule.type === 'sphere' ? rule.radius * 0.7 : Math.max(...rule.size) * 1.1));
}
function moveVolumeDepthRadius(event: PointerEvent): void {
  if (!draggingDepthRadius || props.editingVolumeIndex == null) return;
  const rule = props.rules[props.editingVolumeIndex];
  if (rule?.type !== 'sphere') return;
  const distance = pointerDistanceAlongVolumeZ(event);
  if (distance !== null) emit('moveVolumeRadius', Math.max(0.001, Math.abs(distance)));
}
function startDepthRadiusDrag(event: PointerEvent): void {
  draggingDepthRadius = true;
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function endDepthRadiusDrag(event: PointerEvent): void {
  draggingDepthRadius = false;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  applyRules();
}
function startHeightDrag(event: PointerEvent): void {
  draggingHeight = true;
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function endHeightDrag(event: PointerEvent): void {
  draggingHeight = false;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  applyRules();
}
function startRadiusDrag(event: PointerEvent): void {
  draggingRadius = true;
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function endRadiusDrag(event: PointerEvent): void {
  draggingRadius = false;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  applyRules();
}
function moveBoxSize(event: PointerEvent): void {
  if (draggingBoxAxis === null || !engine || !canvas.value || props.editingVolumeIndex == null) return;
  const rule = props.rules[props.editingVolumeIndex];
  const camera = engine.application.camera.camera;
  if (rule?.type !== 'box' || !camera) return;
  const bounds = canvas.value.getBoundingClientRect();
  const near = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.nearClip);
  const far = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.farClip);
  const direction = far.sub(near).normalize();
  const origin = engine.scene.displayOrigin;
  const offset = new pc.Vec3(near.x + origin[0] - rule.center[0],
    near.y + origin[1] - rule.center[1], near.z + origin[2] - rule.center[2]);
  const local: XYZ = [0, 0, 0]; local[draggingBoxAxis] = 1;
  const axis = new pc.Vec3(...rotateBoxVector(local, rule.rotation)).normalize();
  const alignment = axis.dot(direction);
  const denominator = 1 - alignment * alignment;
  if (denominator < 1e-5) return;
  const distance = (axis.dot(offset) - alignment * direction.dot(offset)) / denominator;
  emit('moveBoxSize', draggingBoxAxis, Math.max(0.001, 2 * distance));
}
function startBoxSizeDrag(axis: number, event: PointerEvent): void {
  draggingBoxAxis = axis;
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function endBoxSizeDrag(event: PointerEvent): void {
  draggingBoxAxis = null;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  applyRules();
}
function startBoxRotation(axisIndex: number, event: PointerEvent): void {
  if (props.editingVolumeIndex == null) return;
  const rule = props.rules[props.editingVolumeIndex];
  if (rule?.type !== 'box') return;
  const length = Math.hypot(...rule.rotation);
  if (length < 1e-8) return;
  const base = rule.rotation.map(value => value / length) as [number, number, number, number];
  const localAxis: XYZ = [0, 0, 0], localReference: XYZ = [0, 0, 0];
  localAxis[axisIndex] = 1;
  localReference[(axisIndex + 1) % 3] = 1;
  draggingRotation = { axis: rotateBoxVector(localAxis, base), reference: rotateBoxVector(localReference, base),
    center: [...rule.center], base };
  (event.currentTarget as SVGCircleElement).setPointerCapture(event.pointerId);
  event.stopPropagation();
}
function moveBoxRotation(event: PointerEvent): void {
  if (!draggingRotation || !engine || !canvas.value) return;
  const camera = engine.application.camera.camera;
  if (!camera) return;
  const bounds = canvas.value.getBoundingClientRect();
  const near = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.nearClip);
  const far = camera.screenToWorld(event.clientX - bounds.left, event.clientY - bounds.top, camera.farClip);
  const ray = far.sub(near);
  const axis = new pc.Vec3(...draggingRotation.axis);
  const denominator = ray.dot(axis);
  if (Math.abs(denominator) < 1e-6) return;
  const origin = engine.scene.displayOrigin;
  const center = new pc.Vec3(...draggingRotation.center.map((value, index) => value - origin[index]));
  const ratio = center.clone().sub(near).dot(axis) / denominator;
  if (ratio < 0 || ratio > 1) return;
  const direction = near.add(ray.mulScalar(ratio)).sub(center).normalize();
  const reference = new pc.Vec3(...draggingRotation.reference);
  const cross = new pc.Vec3().cross(reference, direction);
  const angle = Math.atan2(axis.dot(cross), reference.dot(direction));
  const half = angle / 2, sine = Math.sin(half);
  const [w, x, y, z] = draggingRotation.base;
  const [dx, dy, dz] = draggingRotation.axis.map(value => value * sine);
  const dw = Math.cos(half);
  emit('rotateBox', [dw * w - dx * x - dy * y - dz * z,
    dw * x + dx * w + dy * z - dz * y,
    dw * y - dx * z + dy * w + dz * x,
    dw * z + dx * y - dy * x + dz * w]);
}
function endBoxRotation(event: PointerEvent): void {
  draggingRotation = null;
  (event.currentTarget as SVGCircleElement).releasePointerCapture(event.pointerId);
  applyRules();
}

async function displayGaussian(): Promise<void> {
  if (!engine || !props.gaussianUrl || loading.value || props.largeOriginalBytes || props.largeOriginalCount) return;
  const gaussianUrl = props.gaussianUrl;
  const filename = props.filename;
  adaptiveBudgetMillions.value = globalBudgetM();
  slowFpsSamples = 0;
  gaussianShownAt = 0;
  const generation = ++displayGeneration;
  const currentEngine = engine;
  loading.value = true;
  loadingSeconds.value = 0;
  const started = Date.now();
  loadingTimer = setInterval(() => {
    if (generation === displayGeneration) loadingSeconds.value = Math.floor((Date.now() - started) / 1000);
  }, 1000);
  try {
    await currentEngine.showGaussian(gaussianUrl, filename, props.gaussianLod, stage => {
      if (generation === displayGeneration) loadingStage.value = stage;
    }, props.adaptiveLodPreview);
    if (generation === displayGeneration) {
      loaded.value = true; gaussianShownAt = Date.now();
      if (lastGaussianError) emit('clearNotify', lastGaussianError);
      lastGaussianError = '';
    }
  } catch (error) {
    if (generation === displayGeneration) {
      let detail = error instanceof Error ? error.message : String(error);
      if (detail === 'Invalid ply header' && /\.ply$/i.test(filename)) {
        try {
          const probe = await fetch(gaussianUrl, { headers: { Range: 'bytes=0-3' } });
          if (!probe.ok) detail = `高斯模型请求失败：HTTP ${probe.status}`;
          await probe.body?.cancel();
        } catch { /* Keep the parser error if the status cannot be checked. */ }
      }
      if (generation !== displayGeneration) return;
      lastGaussianError = detail;
      emit('notify', lastGaussianError);
    }
  } finally {
    if (generation === displayGeneration) invalidateGaussianLoad();
  }
}
function invalidateGaussianLoad(): void {
  displayGeneration++;
  if (loadingTimer) { clearInterval(loadingTimer); loadingTimer = null; }
  loading.value = false;
  loadingStage.value = '';
}
function displayPoints(): void {
  invalidateGaussianLoad(); engine?.showPoints(); loaded.value = false;
  adaptiveBudgetMillions.value = globalBudgetM(); slowFpsSamples = 0; gaussianShownAt = 0;
}
function fit(): void { engine?.fit(); }
function toggleTop(): void {
  topView.value = !topView.value;
  if (topView.value) engine?.northView([0, 0, 1], [0, 1, 0]);
  else engine?.perspectiveView();
}
function syncQueryState(): void {
  const active = !!props.pickingPoint && !props.drawingPolygon && !props.clipEditing;
  engine?.setQueryEnabled(active);
  engine?.setQueryPicking(active);
}
function applyClip(): void {
  if (!engine) return;
  const origin = engine.scene.displayOrigin;
  engine.setAxisClip(props.clip.mode === 'axis', clipToLocal(props.clip.min, origin),
    clipToLocal(props.clip.max, origin));
  engine.setBoxClip(props.clip.mode === 'box', clipToLocal(props.clip.center, origin), props.clip.size);
  for (const plane of ['xoy', 'xoz', 'yoz'] as const) {
    const value = props.clip.planes[plane];
    engine.setOriginPlane(plane, value.visible, value.visible ? value.side : 0);
  }
}
let lastAppliedRulesKey = '';
let ruleApplyTimer: ReturnType<typeof setTimeout> | null = null;
function isDraggingBoundary(): boolean {
  return draggingVertex !== null || draggingVolume || draggingHeight || draggingRadius
    || draggingDepthRadius || draggingBoxAxis !== null || draggingRotation !== null;
}
function applyRules(force = false): void {
  if (!engine) return;
  const active = activePreviewRules(props.rules, !!props.previewRules);
  const key = JSON.stringify(active);
  if (!force && key === lastAppliedRulesKey) return;
  if (ruleApplyTimer) { clearTimeout(ruleApplyTimer); ruleApplyTimer = null; }
  lastAppliedRulesKey = key;
  previewCount.value = engine.setPointRuleFilter(active.length
    ? point => keepsEditorPoint(active, point) : null);
  engine.gaussian.setEditorRules(active, engine.scene.displayOrigin);
}
function scheduleApplyRules(): void {
  if (!engine) return;
  const active = activePreviewRules(props.rules, !!props.previewRules);
  const key = JSON.stringify(active);
  if (key === lastAppliedRulesKey) return;
  if (!isDraggingBoundary()) {
    applyRules();
    return;
  }
  engine.gaussian.setEditorRules(active, engine.scene.displayOrigin);
  if (ruleApplyTimer) return;
  ruleApplyTimer = setTimeout(() => {
    ruleApplyTimer = null;
    applyRules();
  }, 100);
}
watch(() => props.clip, applyClip, { deep: true });
watch(() => props.clipEditing, value => {
  if (value && props.pickingPoint) emit('pickingChanged', false);
  syncQueryState();
  engine?.setClipHelpersVisible(!!value);
});
watch(() => props.pickingPoint, syncQueryState);
watch(() => JSON.stringify(activePreviewRules(props.rules, !!props.previewRules)), scheduleApplyRules);
watch(() => props.snappingPolygon, value => { if (!value) { snapHint.value = null; insertHint.value = null; lastPointer = null; } });
watch(() => props.drawingPolygon, value => {
  polygonPointerDown = null;
  if (!value) snapHint.value = null;
  if (value && props.pickingPoint) emit('pickingChanged', false);
  syncQueryState();
});

watch([canvas, () => props.previewUrl], async ([element, url]) => {
  invalidateGaussianLoad();
  boundaryFrame?.off();
  referenceEngine.value = undefined;
  aborter?.abort(); engine?.destroy(); engine = null; loaded.value = false; previewCount.value = null; sampleCount.value = 0;
  if (statsTimer) { clearInterval(statsTimer); statsTimer = null; }
  if (!element || !url) return;
  const request = new AbortController(); aborter = request;
  try {
    const cloud = await loadPreview(url, request.signal);
    if (request.signal.aborted || canvas.value !== element) return;
    sampleCount.value = cloud.count;
    engine = new SingleModelEngine(element, cloud, props.origin,
      props.transform,
      point => {
        emit('pick', point);
        emit('pickingChanged', false);
      },
      values => {
        const origin = engine?.scene.displayOrigin ?? [0, 0, 0];
        emit('clipValuesChanged', {
          min: clipToScene(values.axisMin, origin),
          max: clipToScene(values.axisMax, origin),
          center: clipToScene(values.boxCenter, origin),
          size: [...values.boxSize],
        });
      }, undefined, undefined, undefined, undefined, 'fly', 'editor');
    referenceEngine.value = engine;
    engine.setClipRotationEnabled(false);
    engine.setClipHelpersVisible(!!props.clipEditing);
    syncQueryState();
    applyClip();
    applyRules(true);
    statsTimer = setInterval(() => {
      const stats = engine?.application.app.stats;
      fps.value = Math.round(stats?.frame.fps ?? 0);
      submittedSplats.value = stats?.frame.gsplats ?? 0;
      const vram = stats?.vram;
      allocatedVramMiB.value = vram ? Math.round((vram.tex + vram.vb + vram.ib + vram.ub + vram.sb) / 1048576) : 0;
      if (loaded.value && props.adaptiveLodPreview && document.visibilityState === 'visible'
          && gaussianShownAt && Date.now() - gaussianShownAt >= 8000
          && adaptiveBudgetMillions.value > 8 && fps.value > 0 && fps.value < 25) {
        if (++slowFpsSamples >= 8) {
          const next = adaptiveBudgetMillions.value === 24 ? 16 : adaptiveBudgetMillions.value === 16 ? 12 : 8;
          if (engine) engine.application.app.scene.gsplat.splatBudget = next * 1_000_000;
          adaptiveBudgetMillions.value = next;
          gaussianShownAt = Date.now(); slowFpsSamples = 0;
        }
      } else slowFpsSamples = 0;
    }, 500);
    boundaryFrame = engine.application.app.on('postrender', updateBoundaryLines);
  } catch (error) {
    if (!request.signal.aborted) emit('notify', error instanceof Error ? error.message : String(error));
  }
}, { immediate: true, flush: 'post' });
watch([() => props.gaussianUrl, () => props.gaussianLod], () => { displayPoints(); });
watch(() => JSON.stringify(props.transform), () => { engine?.applyTransform(props.transform); applyRules(true); });
onUnmounted(() => { if (ruleApplyTimer) clearTimeout(ruleApplyTimer); invalidateGaussianLoad(); aborter?.abort(); boundaryFrame?.off(); engine?.destroy(); if (statsTimer) clearInterval(statsTimer); });
</script>

<template>
  <div class="editor-scene">
    <canvas ref="canvas" tabindex="0" aria-label="高斯编辑三维场景" @pointerdown="startPolygonPick"
      @pointerup="finishPolygonPick" @pointercancel="polygonPointerDown = null; rightClickDown = null" @dblclick="handleRuleDblClick"
      @pointermove="updateSnapHint" @pointerleave="snapHint = null; insertHint = null; lastPointer = null"></canvas>
    <svg class="editor-boundary-overlay" :viewBox="`0 0 ${sceneSize.width} ${sceneSize.height}`" aria-hidden="true">
      <polyline v-for="line in boundaryLines" :key="line.key" :points="line.points"
        :class="[line.action, { draft: line.draft, volume: line.volume, selected: line.selected }]" />
      <g v-if="snapHint" class="editor-snap-hint" :class="{ 'is-close': snapHint.kind === 'close' }">
        <rect v-if="snapHint.kind === 'vertex'" :x="snapHint.x - 6" :y="snapHint.y - 6" width="12" height="12" />
        <path v-else-if="snapHint.kind === 'midpoint'" :d="`M ${snapHint.x} ${snapHint.y - 7} L ${snapHint.x - 7} ${snapHint.y + 5} L ${snapHint.x + 7} ${snapHint.y + 5} Z`" />
        <circle v-else-if="snapHint.kind === 'close'" :cx="snapHint.x" :cy="snapHint.y" r="10" />
        <circle v-else :cx="snapHint.x" :cy="snapHint.y" r="6" />
        <text :x="snapHint.x + 11" :y="snapHint.y - 9">{{ { vertex: '端点', midpoint: '中点', edge: '边线', close: '点击闭合完成' }[snapHint.kind] }}</text>
      </g>
      <g v-if="insertHint" class="editor-insert-hint">
        <circle :cx="insertHint.x" :cy="insertHint.y" r="8" />
        <text :x="insertHint.x + 12" :y="insertHint.y - 10">＋ 点击添加点</text>
      </g>
      <circle v-for="handle in vertexHandles" :key="handle.index"
        :class="{ 'close-target': drawingPolygon && !drawingRectangle && polygonDraft.length >= 3 && handle.index === 0 }"
        :cx="handle.x" :cy="handle.y" :r="drawingPolygon && !drawingRectangle && polygonDraft.length >= 3 && handle.index === 0 ? 7 : 6"
        @pointerenter="drawingPolygon && !drawingRectangle && polygonDraft.length >= 3 && handle.index === 0 ? (snapHint = { x: handle.x, y: handle.y, kind: 'close' }) : undefined"
        @pointerleave="snapHint?.kind === 'close' ? (snapHint = null) : undefined"
        @pointerdown="startVertexDrag(handle.index, $event)" @pointermove="moveVertex" @pointerup="endVertexDrag"
        @pointercancel="endVertexDrag" />
      <circle v-if="volumeCenterHandle" class="volume-center" :cx="volumeCenterHandle.x" :cy="volumeCenterHandle.y" r="9"
        @pointerdown="startVolumeDrag" @pointermove="moveVolume" @pointerup="endVolumeDrag" @pointercancel="endVolumeDrag" />
      <circle v-if="volumeHeightHandle" class="volume-height" :cx="volumeHeightHandle.x" :cy="volumeHeightHandle.y" r="8"
        @pointerdown="startHeightDrag" @pointermove="moveVolumeHeight" @pointerup="endHeightDrag" @pointercancel="endHeightDrag">
        <title>调整中心 Z</title>
      </circle>
      <circle v-if="volumeRadiusHandle" class="volume-radius" :cx="volumeRadiusHandle.x" :cy="volumeRadiusHandle.y" r="8"
        @pointerdown="startRadiusDrag" @pointermove="moveVolumeRadius" @pointerup="endRadiusDrag" @pointercancel="endRadiusDrag" />
      <circle v-if="volumeDepthRadiusHandle" class="volume-depth-radius" :cx="volumeDepthRadiusHandle.x" :cy="volumeDepthRadiusHandle.y" r="8"
        @pointerdown="startDepthRadiusDrag" @pointermove="moveVolumeDepthRadius" @pointerup="endDepthRadiusDrag" @pointercancel="endDepthRadiusDrag">
        <title>沿 Z 方向调整球半径</title>
      </circle>
      <circle v-for="handle in boxSizeHandles" :key="handle.axis" class="box-size" :class="`axis-${handle.axis}`"
        :cx="handle.x" :cy="handle.y" r="8" @pointerdown="startBoxSizeDrag(handle.axis, $event)"
        @pointermove="moveBoxSize" @pointerup="endBoxSizeDrag" @pointercancel="endBoxSizeDrag" />
      <circle v-for="handle in boxRotationHandles" :key="handle.axis" class="box-rotation" :class="`axis-${handle.axis}`"
        :cx="handle.x" :cy="handle.y" r="10" @pointerdown="startBoxRotation(handle.axis, $event)"
        @pointermove="moveBoxRotation" @pointerup="endBoxRotation" @pointercancel="endBoxRotation">
        <title>绕局部{{ ['X', 'Y', 'Z'][handle.axis] }}轴旋转</title>
      </circle>
    </svg>
    <div ref="toolbar" class="editor-scene-tools">
      <slot name="level-tool" />
      <button type="button" @click="fit">适配视角</button>
      <button type="button" :class="{ active: topView }" @click="toggleTop">{{ topView ? '返回三维' : '俯视' }}</button>
      <button type="button" :disabled="!gaussianUrl || loading || (!!(largeOriginalBytes || largeOriginalCount) && !loaded)" @click="loaded ? displayPoints() : displayGaussian()">
        {{ loading ? '加载高斯中…' : loaded ? '中心点' : '显示高斯' }}
      </button>
      <EditorReferences :engine="referenceEngine" :geography="geography" @notify="emit('notify', $event)" />
      <slot name="tools" />
      <ViewportPerfControls align="left" />
    </div>
    <button class="editor-view-handle" type="button" title="俯视／三维视角" @click="toggleTop">
      <span>↑ Z</span><strong>{{ topView ? '2D' : '3D' }}</strong>
    </button>
    <div v-if="loading" class="editor-loading" role="status" aria-live="polite">
      <span class="editor-loading-spinner" aria-hidden="true" />
      <span>加载高斯：{{ loadingStage || '准备中' }} · 已用 {{ loadingSeconds }} 秒</span>
    </div>
    <div class="editor-scene-hint" role="status">{{ pickingPoint ? '单击场景选取参考点 · 选定后自动退出' : drawingRectangle ? '单击矩形两个对角点 · 生成后检查顶点并保存' : drawingPolygon ? '单击场景绘制平面边界 · 点击首点／空白处右击／「完成」闭合保存 · 端点／中点／边线可吸附' : editingPolygonIndex != null ? '点击边线插点 · 拖动顶点 · 空白处右击或点「完成编辑」保存' : volumeRadiusHandle ? '青色手柄移动 X／Y · 紫色手柄移动 Z · 黄色手柄从水平或 Z 向调整半径 · 空白处右击保存' : boxSizeHandles.length ? '青／紫手柄移动中心 · 实心手柄调整尺寸 · 空心手柄旋转 · 空白处右击保存' : 'WASD 移动 · Shift 加速 · 滚轮缩放 · 右键／中键平移 · 左键环绕' }}</div>
    <div class="editor-scene-stats">{{ loaded ? lodLabel : previewLodLabel }} · {{ loaded ? '源层总高斯' : '点云预览源高斯' }} {{ (loaded ? pointCount : previewPointCount)?.toLocaleString() ?? '数量未知' }}<template v-if="loaded"> · 本帧绘制 {{ submittedSplats.toLocaleString() }} · 显存估算 {{ allocatedVramMiB }} MiB<template v-if="adaptiveLodPreview"> · 预览预算 {{ adaptiveBudgetMillions }}M<template v-if="adaptiveBudgetMillions < 24">（低帧率已降低）</template></template><template v-if="previewRules && rules.length"> · 边界裁剪预览中</template><template v-else-if="rules.length"> · 已设 {{ rules.length }} 条边界</template></template><template v-if="!loaded && lodLabel !== previewLodLabel"> · 目标 {{ lodLabel }}</template><template v-if="!loaded && previewRules && rules.length && previewCount !== null"> · 抽样裁剪预览 {{ previewCount.toLocaleString() }}／{{ sampleCount.toLocaleString() }}</template><template v-else-if="!loaded && rules.length"> · 已设 {{ rules.length }} 条边界（完整底图）</template> · {{ fps }} FPS</div>
    <ViewportWatermark module="editor" :bottom-offset="10" :right-offset="12" />
  </div>
</template>

<style scoped>
.editor-scene { position: relative; width: 100%; height: 100%; min-height: 0; overflow: hidden; background: #060d17; }
.editor-scene canvas { display: block; width: 100%; height: 100%; outline: none; }
.editor-boundary-overlay { position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; }
.editor-boundary-overlay polyline { fill: #56dd9a18; stroke: #56dd9a; stroke-width: 2; vector-effect: non-scaling-stroke; }
.editor-boundary-overlay polyline.remove { fill: #ff826a18; stroke: #ff826a; }
.editor-boundary-overlay polyline.selected { fill: #f6d2652e; stroke: #f6d265; stroke-width: 3; }
.editor-boundary-overlay polyline.draft { fill: none; stroke-dasharray: 6 4; }
.editor-boundary-overlay polyline.volume { fill: none; stroke-width: 1.5; }
.editor-boundary-overlay .editor-snap-hint :is(rect, path, circle) { fill: none; stroke: #f6d265; stroke-width: 2; pointer-events: none; }
.editor-boundary-overlay .editor-snap-hint text { fill: #f6d265; font-size: 13px; paint-order: stroke; stroke: #07121e; stroke-width: 3px; }
.editor-boundary-overlay .editor-snap-hint.is-close circle { stroke: #56dd9a; }
.editor-boundary-overlay .editor-snap-hint.is-close text { fill: #56dd9a; }
.editor-boundary-overlay .editor-insert-hint circle { fill: none; stroke: #8fe3ff; stroke-width: 2; pointer-events: none; }
.editor-boundary-overlay .editor-insert-hint text { fill: #8fe3ff; font-size: 13px; paint-order: stroke; stroke: #07121e; stroke-width: 3px; }
.editor-boundary-overlay circle { fill: #f6d265; stroke: #193a39; stroke-width: 2; pointer-events: all; cursor: move; }
.editor-boundary-overlay circle.close-target { fill: #56dd9a; stroke: #0b2b20; cursor: pointer; }
.editor-boundary-overlay circle.volume-center { fill: #8fe3ff; stroke: #104a64; stroke-width: 3; }
.editor-boundary-overlay circle.volume-height { fill: #cb93ff; stroke: #422361; stroke-width: 3; }
.editor-boundary-overlay circle.volume-radius { fill: #f6d265; stroke: #55420d; stroke-width: 3; cursor: ew-resize; }
.editor-boundary-overlay circle.volume-depth-radius { fill: #f6d265; stroke: #55420d; stroke-width: 3; cursor: ns-resize; }
.editor-boundary-overlay circle.box-size { stroke: #07121e; stroke-width: 3; }
.editor-boundary-overlay circle.axis-0 { fill: #f47878; }
.editor-boundary-overlay circle.axis-1 { fill: #71d690; }
.editor-boundary-overlay circle.axis-2 { fill: #6ea9ff; }
.editor-boundary-overlay circle.box-rotation { fill: #07121e; stroke-width: 3; cursor: grab; }
.editor-boundary-overlay circle.box-rotation.axis-0 { stroke: #f47878; }
.editor-boundary-overlay circle.box-rotation.axis-1 { stroke: #71d690; }
.editor-boundary-overlay circle.box-rotation.axis-2 { stroke: #6ea9ff; }
.editor-scene canvas:focus-visible { outline: 2px solid #78d6b8; outline-offset: -2px; }
.editor-scene-tools { position: absolute; z-index: 3; top: 12px; left: 12px; right: 96px; display: flex; flex-wrap: wrap; gap: 6px; pointer-events: none; }
.editor-scene-tools :deep(*) { pointer-events: auto; }
button { padding: 7px 10px; border: 1px solid #43617e; border-radius: 6px; background: #12283de8; color: #e5f5ff; cursor: pointer; }
.editor-scene-tools :deep(button) { padding: 7px 10px; border: 1px solid #43617e; border-radius: 6px; background: #12283de8; color: #e5f5ff; cursor: pointer; }
button.active { border-color: #78d6b8; color: #78d6b8; }
button:disabled { opacity: .55; cursor: default; }
.editor-view-handle { position: absolute; z-index: 4; top: 12px; right: 12px; display: grid; place-items: center; width: 66px; height: 66px; border-radius: 50%; }
.editor-view-handle span { font-size: 16px; }.editor-view-handle strong { font-size: 12px; }
.editor-loading { position: absolute; z-index: 4; top: 76px; left: 12px; display: flex; align-items: center; gap: 9px; padding: 8px 11px; border: 1px solid #56dd9a; border-radius: 6px; background: #0b1929ee; color: #d7fff0; font-size: 12px; pointer-events: none; }
.editor-loading-spinner { width: 13px; height: 13px; border: 2px solid #56dd9a66; border-top-color: #56dd9a; border-radius: 50%; animation: editor-spin .8s linear infinite; }
@keyframes editor-spin { to { transform: rotate(360deg); } }
.editor-scene-hint, .editor-scene-stats { position: absolute; z-index: 3; bottom: 12px; padding: 8px 11px; border: 1px solid #385574; border-radius: 6px; background: #0b1929e8; color: #c5d8e8; font-size: 12px; }
.editor-scene-hint { left: 12px; }.editor-scene-stats { right: 12px; bottom: 38px; }
@media (max-width: 700px) { .editor-scene-hint { bottom: 50px; right: 12px; }.editor-scene-stats { left: 12px; right: auto; bottom: 12px; } }
</style>
