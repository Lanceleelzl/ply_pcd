<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { apiFetch } from '../../api/api-auth';
import { createEditorTask, createEditorTaskFromSources, decimateEditorTask, editorDownloadUrl, editorExportUrl, editorManifestUrl, editorStreamedUrl,
  exportEditorResult, exportEditorStreamed, jumpEditorHistory,
  listEditorTasks, loadEditorTask, processEditorTask, projectEditorOrigin, queryEditorCoordinates, recordEditorEdit,
  type EditorDisplayClip, type EditorGeography, type EditorInputKind, type EditorRule, type EditorState, type EditorTask,
  type EditorTransform } from '../../api/gaussian-editor-api';
import { listSourceRoots } from '../../api/merge-api';
import ModuleTopbar from '../../components/ModuleTopbar.vue';
import TaskStorageReleaseModal from '../../components/TaskStorageReleaseModal.vue';
import HostSourcePickerModal, { type PickedHostFile } from '../../components/HostSourcePickerModal.vue';
import { useWorkspaceStore } from '../../stores/workspace-store';
import { formatTaskTime } from '../../shared/task-time';
import { pickDirectory } from '../../shared/directory-selection';
import type { XYZ } from '../../coordinate-math';
import EditorFailureFlag from './EditorFailureFlag.vue';
import EditorViewport from './EditorViewport.vue';
import { sliceClipBounds, transformedClipBounds } from './editor-clip-coordinates';
import { projectedOriginForPoint } from './editor-geography';
import { polygonValidationError, rectangleFromCorners } from './editor-rule-preview';
import { downloadLength, saveEditorResponse, type EditorWritable } from './editor-download';
import { moveLodFile, resultSnapshot } from './editor-workflow';
import '../../styles/module-entry.css';

const route = useRoute();
const router = useRouter();
const releaseTarget = ref<{ taskId: string; label: string } | null>(null);
function formatStorageBytes(bytes?: number): string {
  if (!bytes || !Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  return `${(bytes / 1024).toFixed(1)} KiB`;
}
const workspace = useWorkspaceStore();
const task = ref<EditorTask | null>(null);
const newestHistoryFirst = computed(() => (task.value?.history ?? []).map((step, index) => ({ step, index })).reverse());
const taskLoading = ref(false);
const taskLoadError = ref('');
function retryTask(): void { taskLoadError.value = ''; taskLoading.value = true; void refresh(); }
const history = ref<EditorTask[]>([]);
const kind = ref<EditorInputKind>('single');
const files = ref<File[]>([]);
const hostSourcesEnabled = ref(false);
const hostPickerOpen = ref(false);
const hostFiles = ref<PickedHostFile[]>([]);
const coordinateManifest = ref<File | null>(null);
const paths = ref<string[]>([]);
const datasetDirectory = ref(false);
const fallbackDirectoryInput = ref<HTMLInputElement>();
const busy = ref(false);
const phase = ref('');
const uploaded = ref(0);
const uploadTotal = ref(0);
const clock = ref(Date.now());
const uploadStartedAt = ref<number | null>(null);
const uploadElapsed = computed(() => uploadStartedAt.value === null ? 0
  : Math.max(0, Math.floor((clock.value - uploadStartedAt.value) / 1000)));
const downloadProgress = ref<{ taskId: string; loaded: number; total: number | null; startedAt: number } | null>(null);
const downloadBusy = ref(false);
const downloadClosing = ref(false);
let downloadController: AbortController | null = null;
function cancelDownload(): void { downloadController?.abort(); }
const submittingTask = ref<'process' | 'decimate' | 'export' | null>(null);
const historyBusy = ref(false);
const historyRecoveryKey = ref(0);
const formats = { ply: 'PLY', compressed_ply: 'Compressed PLY', sog: 'SOG', streamed_sog: 'Streamed SOG' } as const;
type ResultFormat = keyof typeof formats;
const resultFormats = Object.keys(formats) as ResultFormat[];
const feedback = ref<Record<string, { action: string; detail?: string; error?: string }>>({});
function resultKey(version: string, level: number, format: ResultFormat) {
  return [version, format, format === 'streamed_sog' ? 'group' : level].join(':');
}
function hasResult(state: EditorTask, version: string, level: number, format: ResultFormat) {
  if (format === 'ply') {
    const group = state.versions?.find(v => v.version === version);
    const entry = group?.levels.find(item => item.level === level);
    return entry ? entry.file_available !== false : false;
  }
  if (format === 'streamed_sog') return state.streamed_exports?.some(entry => entry.version === version && entry.file_available !== false);
  return state.exports?.some(entry => entry.version === version && entry.level === level && entry.format === format && entry.file_available !== false);
}
const taskOperationBusy = computed(() => historyBusy.value || !!submittingTask.value || [task.value?.process_status,
  task.value?.decimate_status, task.value?.export_status, task.value?.streamed_export_status].some(status => status === 'queued' || status === 'running'));
const prepareElapsed = computed(() => task.value?.prepare_started_at_unix
  ? Math.max(0, Math.floor(clock.value / 1000 - task.value.prepare_started_at_unix)) : null);
function operationElapsed(status: string | undefined, startedAt: number | undefined): number | null {
  return startedAt && (status === 'queued' || status === 'running')
    ? Math.max(0, Math.floor(clock.value / 1000 - startedAt)) : null;
}
const message = ref('');
let messageTimer: ReturnType<typeof setTimeout> | null = null;
watch(message, value => {
  if (messageTimer) { clearTimeout(messageTimer); messageTimer = null; }
  if (value) messageTimer = setTimeout(() => { message.value = ''; messageTimer = null; }, 3000);
});
function clearNotify(expected: string): void {
  if (message.value === expected) message.value = '';
}
const panel = ref<'lod' | 'bounds' | 'slice' | 'coordinates' | 'transform' | 'history' | 'results' | null>('lod');
const toolbarBottom = ref(60);
const restoreVersionId = ref('');
const identityTransform = (): EditorTransform => ({ translation: [0, 0, 0], rotation_degrees: [0, 0, 0], scale: [1, 1, 1] });
const transformDraft = ref<EditorTransform>(identityTransform());
const geographyDraft = ref<EditorGeography>({ reference: [0, 0, 0], projected_origin: [0, 0, 0],
  axes: [1, 2, 3], metres_per_unit: 1, source_epsg: 0 });
const coordinateResult = ref<{ independent: XYZ; projected: XYZ; longitude: number; latitude: number; height_note: string } | null>(null);
const coordinateBusy = ref(false);
const originBusy = ref(false);
const originLongitude = ref<number | string>('');
const originLatitude = ref<number | string>('');
let geographyTaskId = '';
function copyGeography(frame: EditorGeography): EditorGeography {
  return { ...frame, reference: [...frame.reference], projected_origin: [...frame.projected_origin], axes: [...frame.axes] };
}
function initialGeography(source: EditorTask): EditorGeography {
  return { reference: [0, 0, 0],
    projected_origin: source.coordinate_metadata?.offset.map(value => Number(value ?? 0)) as XYZ ?? [0, 0, 0],
    axes: source.coordinate_metadata?.axes ?? [1, 2, 3], metres_per_unit: 1,
    source_epsg: Number(source.coordinate_metadata?.epsg ?? 0) };
}
const referenceGeography = computed(() => {
  const source = task.value;
  if (!source) return;
  if (currentState.value.geography) return currentState.value.geography;
  const hints = source.coordinate_metadata;
  if (Number(hints?.epsg) > 0 && hints?.offset.length === 3 && hints.offset.every(v => v != null))
    return initialGeography(source);
});
const defaultClip = (): EditorDisplayClip => ({
    mode: 'off', min: [-1e30, -1e30, -1e30], max: [1e30, 1e30, 1e30],
    center: [0, 0, 0], size: [1, 1, 1],
    planes: { xoy: { visible: false, side: 1 }, xoz: { visible: false, side: 1 }, yoz: { visible: false, side: 1 } },
  });
const clip = ref<EditorDisplayClip>(defaultClip());
function copyClip(value: EditorDisplayClip): EditorDisplayClip {
  return { mode: value.mode, min: [...value.min], max: [...value.max], center: [...value.center], size: [...value.size],
    planes: { xoy: { ...value.planes.xoy }, xoz: { ...value.planes.xoz }, yoz: { ...value.planes.yoz } } };
}
const clipThickness = ref(1);
const workLevel = ref(0);
const lastPoint = ref<XYZ | null>(null);
const pickingPoint = ref(false);
const polygonDraft = ref<[number, number][]>([]);
const drawingPolygon = ref(false);
const drawingRectangle = ref(false);
const editingPolygon = ref<number | null>(null);
const editingVolume = ref<number | null>(null);
const volumeDraft = ref<Extract<EditorRule, { type: 'sphere' | 'box' }> | null>(null);
function copyVolume(rule: Extract<EditorRule, { type: 'sphere' | 'box' }>): typeof rule {
  return rule.type === 'sphere' ? { ...rule, center: [...rule.center] }
    : { ...rule, center: [...rule.center], size: [...rule.size], rotation: [...rule.rotation] };
}
const boundaryAction = ref<'keep' | 'remove'>('keep');
const boundaryTab = ref<'polygon' | 'sphere' | 'box'>('polygon');
const previewRules = ref(false);
const selectedRuleIndex = ref<number | null>(null);
const ruleItems = ref<HTMLElement[]>([]);
const sphereRadius = ref(1);
const boxSize = ref<XYZ>([1, 1, 1]);
const boxRotation = ref<XYZ>([0, 0, 0]);
const targetCount = ref(100_000);
const decimationMode = ref<'count' | 'ratio'>('count');
const retainPercent = ref(10);
let timer: ReturnType<typeof setInterval> | null = null;
let editRevision = 0;

const currentState = computed<EditorState>(() => task.value?.history[task.value.history_cursor]?.state
  ?? { rules: [], selected_lods: [] });
const displayRules = computed(() => currentState.value.rules.map((rule, index) => {
  if (index === editingPolygon.value && rule.type === 'polygon' && polygonDraft.value.length >= 3)
    return { type: 'polygon', action: boundaryAction.value, points: polygonDraft.value } as EditorRule;
  return index === editingVolume.value && volumeDraft.value ? volumeDraft.value : rule;
}));
watch([panel, boundaryTab], ([nextPanel, nextTab]) => {
  if (nextPanel !== 'coordinates' && !(nextPanel === 'bounds' && nextTab !== 'polygon')) pickingPoint.value = false;
});
watch(() => displayRules.value.length, count => {
  if (!count) previewRules.value = false;
  if (selectedRuleIndex.value !== null && selectedRuleIndex.value >= count) selectedRuleIndex.value = null;
});
watch([() => task.value?.task_id, () => JSON.stringify(currentState.value.display_clip ?? null)], () => {
  clip.value = currentState.value.display_clip ? copyClip(currentState.value.display_clip) : defaultClip();
}, { immediate: true });
const currentTransform = computed(() => currentState.value.transform ?? identityTransform());
const pendingEdit = computed(() => {
  if (!task.value) return '';
  if (polygonDraft.value.length || editingPolygon.value !== null || volumeDraft.value) return '边界草稿尚未保存，请先保存或取消编辑';
  const geography = currentState.value.geography ?? initialGeography(task.value);
  if (JSON.stringify(geographyDraft.value) !== JSON.stringify(copyGeography(geography))) return '坐标草稿尚未保存，请先保存坐标设置或恢复已保存设置';
  if (JSON.stringify(transformDraft.value) !== JSON.stringify(currentTransform.value)) return '模型变换草稿尚未保存，请先保存或恢复已保存设置';
  return '';
});
const previewLevel = computed(() => task.value?.input_kind === 'single' ? 0 : task.value?.available_levels.at(-1) ?? 0);
const selectedLod = computed(() => task.value?.lods.find(item => item.level === workLevel.value));
const sourceLevelCount = computed(() => selectedLod.value?.count ?? task.value?.level_counts?.[workLevel.value]
  ?? (task.value?.input_kind === 'single' ? task.value.metadata?.source_point_count : undefined));
const ratioTargetCount = computed(() => sourceLevelCount.value && Number.isFinite(retainPercent.value)
  ? Math.round(sourceLevelCount.value * retainPercent.value / 100) : 0);
const selectedDerived = computed(() => task.value?.derived_lods.find(item => item.source_level === workLevel.value
  && item.version === currentState.value.decimation?.version));
const useDerived = computed(() => !!selectedDerived.value);
watch([() => task.value?.task_id, () => currentState.value.decimation?.version], () => {
  const selection = currentState.value.decimation;
  targetCount.value = selection?.target_count ?? 100_000;
  decimationMode.value = selection?.retain_percent != null ? 'ratio' : 'count';
  retainPercent.value = selection?.retain_percent ?? 10;
  if (task.value) workLevel.value = selection?.level ?? task.value.available_levels.at(-1) ?? 0;
}, { immediate: true });
const currentUrl = computed(() => useDerived.value && selectedDerived.value ? selectedDerived.value.gaussian_url : selectedLod.value?.gaussian_url ??
  (task.value?.format === 'lcc' || task.value?.format === 'lcc2' || task.value?.format === 'streamed_sog'
    || workLevel.value === 0 ? task.value?.gaussian_url : undefined));
const currentFilename = computed(() => useDerived.value && selectedDerived.value ? 'work-lod.ply' :
  selectedLod.value?.name ?? task.value?.gaussian_filename ?? task.value?.filename ?? 'model.ply');
const largeOriginalBytes = computed(() => {
  if (useDerived.value || !task.value || task.value.input_kind === 'dataset') return 0;
  const bytes = selectedLod.value?.bytes ?? task.value.source_bytes ?? 0;
  return bytes > 256 * 1024 * 1024 ? bytes : 0;
});
const levelCount = computed(() => useDerived.value && selectedDerived.value ? selectedDerived.value.count :
  selectedLod.value?.count ?? task.value?.level_counts?.[workLevel.value] ?? (selectedLod.value?.level === (task.value?.lods.length ?? 0) - 1
  || (task.value?.available_levels.length === 1 && workLevel.value === 0)
  ? task.value?.metadata?.source_point_count : undefined));
const adaptiveStreamPreview = computed(() => !useDerived.value && task.value?.format === 'streamed_sog'
  && (levelCount.value ?? 0) > 20_000_000 && task.value.available_levels.length > 1
  && (task.value.level_counts?.at(-1) ?? Infinity) <= 5_000_000);
const largeOriginalCount = computed(() => !useDerived.value && task.value?.input_kind === 'dataset'
  && !adaptiveStreamPreview.value && (levelCount.value ?? 0) > 20_000_000 ? levelCount.value : 0);

async function refresh(): Promise<void> {
  const id = route.params.taskId;
  const revision = editRevision;
  try {
    if (typeof id === 'string') {
      const loaded = await loadEditorTask(id);
      if (route.params.taskId !== id || submittingTask.value === 'export' || (task.value?.task_id === id
        && (revision !== editRevision || historyBusy.value))) return;
      task.value = loaded;
      if (geographyTaskId !== id) {
        geographyTaskId = id;
        workLevel.value = loaded.available_levels.at(-1) ?? 0;
        editingVolume.value = null;
        volumeDraft.value = null;
        geographyDraft.value = copyGeography(loaded.history[loaded.history_cursor]?.state.geography
          ?? initialGeography(loaded));
        coordinateResult.value = null;
        originLongitude.value = ''; originLatitude.value = '';
        transformDraft.value = structuredClone(loaded.history[loaded.history_cursor]?.state.transform ?? identityTransform());
      }
      if (!loaded.available_levels.includes(workLevel.value) && loaded.available_levels.length) {
        workLevel.value = loaded.available_levels.at(-1)!;
      }
    } else {
      const listed = await listEditorTasks(workspace.workspaceId);
      if (route.params.taskId !== id) return;
      task.value = null;
      history.value = listed;
    }
  } catch (error) {
    if (route.params.taskId === id) {
      const text = error instanceof Error ? error.message : String(error);
      if (typeof id === 'string' && !task.value) taskLoadError.value = text;
      else message.value = text;
    }
  } finally {
    if (route.params.taskId === id) taskLoading.value = false;
  }
}
watch(() => route.params.taskId, id => {
  if (!downloadClosing.value) downloadController?.abort();
  feedback.value = {};
  task.value = null; taskLoading.value = typeof id === 'string'; taskLoadError.value = ''; geographyTaskId = '';
  lastPoint.value = null; pickingPoint.value = false; coordinateResult.value = null; restoreVersionId.value = '';
  polygonDraft.value = []; editingPolygon.value = null; drawingPolygon.value = false; drawingRectangle.value = false;
  previewRules.value = false; selectedRuleIndex.value = null;
  editingVolume.value = null; volumeDraft.value = null; message.value = ''; panel.value = 'lod';
  void refresh();
}, { immediate: true });
timer = setInterval(() => { clock.value = Date.now(); if (route.params.taskId && !taskLoadError.value && submittingTask.value !== 'export') void refresh(); }, 1500);
function refreshSourceRootsFlag(): void {
  void listSourceRoots().then(res => { hostSourcesEnabled.value = Boolean(res.enabled); }).catch(() => { hostSourcesEnabled.value = false; });
}
function applyHostSelection(picked: PickedHostFile[]): void {
  hostPickerOpen.value = false;
  if (!picked.length) return;
  files.value = [];
  paths.value = [];
  datasetDirectory.value = false;
  coordinateManifest.value = null;
  hostFiles.value = kind.value === 'lod_group'
    ? [...picked].sort((a, b) => (b.bytes ?? 0) - (a.bytes ?? 0))
    : [picked[0]];
}
function reorderHostFile(index: number, delta: number): void {
  const next = index + delta;
  if (next < 0 || next >= hostFiles.value.length) return;
  const copy = [...hostFiles.value];
  [copy[index], copy[next]] = [copy[next], copy[index]];
  hostFiles.value = copy;
}
const hostPickerExt = computed(() => kind.value === 'lod_group' ? '.ply' : kind.value === 'dataset' ? '.zip' : '.ply,.sog,.spz');
onMounted(() => {
  window.addEventListener('keydown', historyShortcut);
  window.addEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
  refreshSourceRootsFlag();
});
onUnmounted(() => { if (timer) clearInterval(timer); if (messageTimer) clearTimeout(messageTimer); window.removeEventListener('keydown', historyShortcut);
  window.removeEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
  if (!downloadClosing.value) downloadController?.abort(); });

function selectFiles(event: Event): void {
  const input = event.target as HTMLInputElement;
  files.value = Array.from(input.files ?? []);
  if (kind.value === 'single') coordinateManifest.value = null;
  paths.value = files.value.map(file => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name);
  datasetDirectory.value = files.value.some(file => Boolean((file as File & { webkitRelativePath?: string }).webkitRelativePath));
}
function reorderFile(index: number, offset: -1 | 1): void {
  const ordered = moveLodFile(files.value, paths.value, index, offset);
  files.value = ordered.files; paths.value = ordered.paths;
}
async function selectDirectory(): Promise<void> {
  try {
    const selection = await pickDirectory(
      () => fallbackDirectoryInput.value?.click(),
      (count, name) => {
        message.value = count > 0 ? `正在扫描目录「${name}」（已读取 ${count} 个文件）…` : `正在扫描目录「${name}」…`;
      },
    );
    if (!selection) return;
    files.value = selection.files;
    paths.value = selection.paths;
    datasetDirectory.value = true;
    message.value = selection.files.length ? '' : '所选目录中没有文件';
  } catch (error) { message.value = error instanceof Error ? error.message : String(error); }
}
async function create(): Promise<void> {
  if ((!files.value.length && !hostFiles.value.length) || busy.value) return;
  uploadStartedAt.value = Date.now();
  busy.value = true; message.value = ''; uploaded.value = 0; uploadTotal.value = 0;
  try {
    const created = hostFiles.value.length
      ? (phase.value = '服务端读取并校验数据', await createEditorTaskFromSources({
        workspace_id: workspace.workspaceId,
        input_kind: kind.value,
        files: hostFiles.value.map(f => ({ root_id: f.root_id, relative_path: f.relative_path })),
      }))
      : (phase.value = '上传中', await createEditorTask({ kind: kind.value, workspaceId: workspace.workspaceId,
        file: kind.value === 'lod_group' || datasetDirectory.value ? undefined : files.value[0],
        files: kind.value === 'lod_group' || datasetDirectory.value ? files.value : undefined,
        coordinateManifest: kind.value === 'single' ? coordinateManifest.value ?? undefined : undefined,
        paths: paths.value,
        onProgress: (loaded, total) => { uploaded.value = loaded; uploadTotal.value = total; },
        onUploaded: () => { phase.value = '服务端保存与数据校验'; },
      }));
    phase.value = '服务端预读与生成场景预览';
    await router.push(`/editor/${created.task_id}`);
  } catch (error) { message.value = error instanceof Error ? error.message : String(error); }
  finally { busy.value = false; uploadStartedAt.value = null; }
}
async function saveEdit(label: string, state: EditorState): Promise<boolean> {
  if (!task.value || route.params.taskId !== task.value.task_id || historyBusy.value) return false;
  const taskId = task.value.task_id;
  historyBusy.value = true;
  editRevision++;
  let failed = false;
  try {
    const updated = await recordEditorEdit(taskId, label, state);
    const current = route.params.taskId === taskId && task.value?.task_id === taskId;
    if (current) task.value = updated;
    if (route.params.taskId === taskId) message.value = '';
    return current;
  }
  catch (error) {
    failed = true;
    if (route.params.taskId === taskId) message.value = error instanceof Error ? error.message : String(error);
    return false;
  }
  finally {
    editRevision++; historyBusy.value = false;
    if (failed && route.params.taskId === taskId) {
      historyRecoveryKey.value++;
      void refresh();
    }
  }
}
function addRule(rule: EditorRule, label: string): void {
  void saveEdit(label, { ...currentState.value, rules: [...currentState.value.rules, rule] });
}
async function addPolygon(): Promise<void> {
  const invalid = polygonValidationError(polygonDraft.value);
  if (invalid) { message.value = invalid; return; }
  const rule: EditorRule = { type: 'polygon', action: boundaryAction.value,
    points: polygonDraft.value.map(point => [...point]) };
  const saved = await saveEdit(editingPolygon.value === null ? '新增平面边界' : '修改平面边界',
    { ...currentState.value, rules: editingPolygon.value === null ? [...currentState.value.rules, rule]
      : currentState.value.rules.map((item, index) => index === editingPolygon.value ? rule : item) });
  if (!saved) return;
  polygonDraft.value = [];
  drawingPolygon.value = false;
  drawingRectangle.value = false;
  editingPolygon.value = null;
}
function selectRule(index: number | null): void {
  selectedRuleIndex.value = index;
  if (index === null || panel.value !== 'bounds') return;
  void nextTick(() => ruleItems.value[index]?.scrollIntoView({ block: 'nearest' }));
}
function editRuleFromScene(index: number): void {
  const rule = currentState.value.rules[index];
  if (!rule) return;
  panel.value = 'bounds';
  selectedRuleIndex.value = index;
  if (rule.type === 'polygon') {
    editingVolume.value = null; volumeDraft.value = null;
    editPolygon(index);
  } else {
    polygonDraft.value = []; editingPolygon.value = null; drawingPolygon.value = false; drawingRectangle.value = false;
    editVolume(index);
  }
  void nextTick(() => ruleItems.value[index]?.scrollIntoView({ block: 'nearest' }));
}
function editPolygon(index: number): void {
  const rule = currentState.value.rules[index];
  if (rule.type !== 'polygon') return;
  boundaryTab.value = 'polygon';
  selectedRuleIndex.value = index;
  editingPolygon.value = index;
  drawingPolygon.value = false;
  drawingRectangle.value = false;
  boundaryAction.value = rule.action;
  polygonDraft.value = rule.points.map(point => [...point]);
}
function editVolume(index: number): void {
  const rule = currentState.value.rules[index];
  if (rule.type === 'polygon') return;
  selectedRuleIndex.value = index;
  editingVolume.value = index;
  volumeDraft.value = copyVolume(rule);
}
function moveVolumeCenter(point: [number, number]): void {
  if (!volumeDraft.value) return;
  volumeDraft.value.center[0] = point[0];
  volumeDraft.value.center[1] = point[1];
}
function moveVolumeHeight(height: number): void {
  if (volumeDraft.value) volumeDraft.value.center[2] = height;
}
function moveVolumeRadius(radius: number): void {
  if (volumeDraft.value?.type === 'sphere') volumeDraft.value.radius = radius;
}
function moveBoxSize(axis: number, size: number): void {
  if (volumeDraft.value?.type === 'box') volumeDraft.value.size[axis] = size;
}
function rotateBox(rotation: [number, number, number, number]): void {
  if (volumeDraft.value?.type === 'box') volumeDraft.value.rotation = rotation;
}
async function saveVolume(): Promise<void> {
  if (editingVolume.value === null || !volumeDraft.value) return;
  const rule = copyVolume(volumeDraft.value);
  if (!rule.center.every(Number.isFinite) || (rule.type === 'sphere'
    ? !Number.isFinite(rule.radius) || rule.radius <= 0
    : !rule.size.every(value => Number.isFinite(value) && value > 0)
      || !rule.rotation.every(Number.isFinite) || Math.hypot(...rule.rotation) < 1e-8)) {
    message.value = '请输入有效的边界中心、尺寸及旋转参数'; return;
  }
  if (rule.type === 'box') {
    const length = Math.hypot(...rule.rotation);
    rule.rotation = rule.rotation.map(value => value / length) as [number, number, number, number];
  }
  const index = editingVolume.value;
  if (await saveEdit(`修改${rule.type === 'sphere' ? '球形' : '长方体'}边界`, {
    ...currentState.value, rules: currentState.value.rules.map((item, ruleIndex) => ruleIndex === index ? rule : item),
  })) { editingVolume.value = null; volumeDraft.value = null; }
}
function addSphere(): void {
  if (!lastPoint.value) { message.value = '先在场景中取一个球心'; return; }
  addRule({ type: 'sphere', action: boundaryAction.value, center: [...lastPoint.value], radius: sphereRadius.value }, '新增球形边界');
}
function addBox(): void {
  if (!lastPoint.value) { message.value = '先在场景中取一个中心点'; return; }
  const [x, y, z] = boxRotation.value.map(angle => angle * Math.PI / 360);
  const [cx, cy, cz] = [Math.cos(x), Math.cos(y), Math.cos(z)];
  const [sx, sy, sz] = [Math.sin(x), Math.sin(y), Math.sin(z)];
  const rotation: [number, number, number, number] = [
    cx * cy * cz + sx * sy * sz, sx * cy * cz - cx * sy * sz,
    cx * sy * cz + sx * cy * sz, cx * cy * sz - sx * sy * cz,
  ];
  addRule({ type: 'box', action: boundaryAction.value, center: [...lastPoint.value], size: [...boxSize.value],
    rotation }, '新增长方体边界');
}
function removeRule(index: number): void {
  if (editingPolygon.value !== null) { polygonDraft.value = []; editingPolygon.value = null; }
  editingVolume.value = null; volumeDraft.value = null; selectedRuleIndex.value = null;
  void saveEdit('移除边界', { ...currentState.value, rules: currentState.value.rules.filter((_, i) => i !== index) });
}
function picked(point: XYZ): void {
  lastPoint.value = point;
  coordinateResult.value = null;
}
function movePolygonVertex(index: number, point: [number, number]): void {
  polygonDraft.value[index] = point;
}
function insertPolygonVertex(index: number, point: [number, number]): void {
  polygonDraft.value.splice(index, 0, point);
}
function pickPolygonPoint(point: [number, number]): void {
  if (!drawingRectangle.value) { polygonDraft.value.push(point); return; }
  if (!polygonDraft.value.length) { polygonDraft.value = [point]; return; }
  const rectangle = rectangleFromCorners(polygonDraft.value[0], point);
  if (!rectangle) { message.value = '矩形需要两个不同 X／Y 的角点'; return; }
  polygonDraft.value = rectangle;
  drawingRectangle.value = false;
  message.value = '矩形草稿已生成，请检查顶点后保存边界';
}
async function togglePolygonDrawing(): Promise<void> {
  if (!drawingPolygon.value) {
    drawingPolygon.value = true;
    return;
  }
  if (!polygonDraft.value.length) {
    drawingPolygon.value = false;
    return;
  }
  await addPolygon();
}
async function finishBoundaryEditing(): Promise<void> {
  if (drawingPolygon.value) { await togglePolygonDrawing(); return; }
  if (editingPolygon.value !== null) { await addPolygon(); return; }
  if (editingVolume.value !== null) await saveVolume();
}
function toggleRectangleDrawing(): void {
  if (drawingRectangle.value) {
    drawingRectangle.value = false;
    polygonDraft.value = [];
  } else {
    drawingRectangle.value = true;
  }
}
async function saveGeography(): Promise<void> {
  if (originBusy.value) return;
  const frame = copyGeography(geographyDraft.value);
  if (!Number.isInteger(frame.source_epsg) || frame.source_epsg <= 0
    || frame.metres_per_unit <= 0 || ![...frame.reference, ...frame.projected_origin].every(Number.isFinite)) {
    message.value = '请输入有效 EPSG、参考坐标、投影原点和单位'; return;
  }
  if (await saveEdit('修改坐标原点', { ...currentState.value, geography: frame })) coordinateResult.value = null;
}
async function setProjectedOriginFromWgs84(atPickedPoint = false): Promise<void> {
  if (!task.value || originBusy.value) return;
  const taskId = task.value.task_id;
  const frame = copyGeography(geographyDraft.value);
  const point = lastPoint.value ? [...lastPoint.value] as XYZ : null;
  const sourceEpsg = frame.source_epsg;
  const longitude = Number(originLongitude.value), latitude = Number(originLatitude.value);
  if (atPickedPoint && !point) { message.value = '请先在场景中取点'; return; }
  if (!Number.isInteger(sourceEpsg) || sourceEpsg <= 0 || originLongitude.value === ''
    || originLatitude.value === '' || !Number.isFinite(longitude) || !Number.isFinite(latitude)
    || longitude < -180 || longitude > 180 || latitude < -80 || latitude > 84) {
    message.value = '请输入有效的投影 EPSG、经度和纬度'; return;
  }
  originBusy.value = true;
  try {
    const projected = await projectEditorOrigin(taskId, sourceEpsg, longitude, latitude);
    if (task.value?.task_id !== taskId || route.params.taskId !== taskId
      || JSON.stringify(geographyDraft.value) !== JSON.stringify(frame)
      || atPickedPoint && JSON.stringify(lastPoint.value) !== JSON.stringify(point)
      || Number(originLongitude.value) !== longitude || Number(originLatitude.value) !== latitude) return;
    const [east, north] = atPickedPoint && point
      ? projectedOriginForPoint(point, frame, [projected.east, projected.north],
        projected.metres_per_projected_unit)
      : [projected.east, projected.north];
    geographyDraft.value.projected_origin[0] = east;
    geographyDraft.value.projected_origin[1] = north;
    coordinateResult.value = null;
    message.value = atPickedPoint
      ? '已按取点反算投影原点 E／N；请核对高度 H 后保存坐标设置'
      : '已换算投影原点 E／N；请核对高度 H 后保存坐标设置';
  } catch (error) {
    if (route.params.taskId === taskId) message.value = error instanceof Error ? error.message : String(error);
  } finally { originBusy.value = false; }
}
async function saveTransform(): Promise<void> {
  const translation = [...transformDraft.value.translation] as XYZ;
  const rotation_degrees = [...transformDraft.value.rotation_degrees] as XYZ;
  const scale = transformDraft.value.scale[0];
  if (![...translation, ...rotation_degrees, scale].every(Number.isFinite) || scale <= 0) {
    message.value = '请输入有效的平移、旋转和正数缩放'; return;
  }
  const transform: EditorTransform = { translation, rotation_degrees, scale: [scale, scale, scale] };
  if (await saveEdit('修改模型整体变换', { ...currentState.value, transform })) {
    transformDraft.value = transform;
    lastPoint.value = null; coordinateResult.value = null;
  }
}
async function queryCoordinates(): Promise<void> {
  if (!task.value || !lastPoint.value || !currentState.value.geography) {
    message.value = '请先保存坐标设置并在场景中取点'; return;
  }
  const taskId = task.value.task_id;
  const point = [...lastPoint.value] as XYZ;
  const frame = copyGeography(currentState.value.geography);
  coordinateBusy.value = true; coordinateResult.value = null;
  try {
    const result = await queryEditorCoordinates(taskId, point, frame);
    if (route.params.taskId === taskId && task.value?.task_id === taskId
      && JSON.stringify(lastPoint.value) === JSON.stringify(point)
      && JSON.stringify(currentState.value.geography) === JSON.stringify(frame)) coordinateResult.value = result;
  }
  catch (error) { if (route.params.taskId === taskId) message.value = error instanceof Error ? error.message : String(error); }
  finally { coordinateBusy.value = false; }
}
function slice(plane: 'xoy' | 'xoz' | 'yoz'): void {
  const bounds = task.value?.metadata?.bounds;
  if (!bounds || !Number.isFinite(clipThickness.value) || clipThickness.value <= 0) return;
  const axis = { xoy: 2, xoz: 1, yoz: 0 }[plane];
  const range = sliceClipBounds(bounds, currentTransform.value, axis, clipThickness.value);
  clip.value.min = range.min; clip.value.max = range.max;
  clip.value.mode = 'axis';
  void saveDisplayClip(`设置 ${plane.toUpperCase()} 显示剖切`);
}
function changeClipMode(mode: EditorDisplayClip['mode']): void {
  const bounds = task.value?.metadata?.bounds;
  if (bounds && mode !== 'off') {
    const { min, max } = transformedClipBounds(bounds, currentTransform.value);
    if (mode === 'axis' && clip.value.min.every(value => value <= -1e29)
      && clip.value.max.every(value => value >= 1e29)) {
      clip.value.min = min; clip.value.max = max;
    }
    if (mode === 'box' && clip.value.center.every(value => value === 0)
      && clip.value.size.every(value => value === 1)) {
      clip.value.center = min.map((value, axis) => (value + max[axis]) / 2) as XYZ;
      clip.value.size = min.map((value, axis) => Math.max(max[axis] - value, 0.001)) as XYZ;
    }
  }
  clip.value.mode = mode;
}
async function saveDisplayClip(label = '修改显示剖切'): Promise<void> {
  const value = copyClip(clip.value);
  if (![...value.min, ...value.max, ...value.center, ...value.size].every(Number.isFinite)
    || value.min.some((minimum, axis) => minimum > value.max[axis])
    || value.size.some(size => size <= 0)) { message.value = '请输入有效的剖切范围和矩形框尺寸'; return; }
  await saveEdit(label, { ...currentState.value, display_clip: value });
}
function updateClipValues(values: { min: XYZ; max: XYZ; center: XYZ; size: XYZ }): void {
  clip.value.min = values.min;
  clip.value.max = values.max;
  clip.value.center = values.center;
  clip.value.size = values.size;
}
async function jump(index: number): Promise<void> {
  if (!task.value || route.params.taskId !== task.value.task_id || historyBusy.value
    || index < 0 || index >= task.value.history.length) return;
  const taskId = task.value.task_id;
  historyBusy.value = true;
  editRevision++;
  try {
    const updated = await jumpEditorHistory(taskId, index);
    if (route.params.taskId !== taskId || task.value?.task_id !== taskId) return;
    task.value = updated;
    polygonDraft.value = []; editingPolygon.value = null; drawingPolygon.value = false; drawingRectangle.value = false;
    editingVolume.value = null; volumeDraft.value = null;
    geographyDraft.value = copyGeography(task.value.history[index].state.geography ?? initialGeography(task.value));
    const selectedTransform = task.value.history[index]?.state.transform ?? identityTransform();
    transformDraft.value = { translation: [...selectedTransform.translation],
      rotation_degrees: [...selectedTransform.rotation_degrees], scale: [...selectedTransform.scale] };
    coordinateResult.value = null;
  }
  catch (error) {
    if (route.params.taskId === taskId) message.value = error instanceof Error ? error.message : String(error);
  }
  finally { editRevision++; historyBusy.value = false; }
}
function historyShortcut(event: KeyboardEvent): void {
  if (!task.value || !(event.ctrlKey || event.metaKey) || event.altKey || event.repeat) return;
  const target = event.target;
  if (target instanceof Element && target.closest('input, textarea, select, [contenteditable]')) return;
  const key = event.key.toLowerCase();
  const redo = key === 'y' || (key === 'z' && event.shiftKey);
  if (key !== 'z' && key !== 'y' || key === 'y' && event.shiftKey) return;
  event.preventDefault();
  const next = task.value.history_cursor + (redo ? 1 : -1);
  if (next >= 0 && next < task.value.history.length) void jump(next);
}
async function toggleLevel(level: number, checked: boolean): Promise<void> {
  if (taskOperationBusy.value) return;
  const levels = checked ? [...currentState.value.selected_lods, level] : currentState.value.selected_lods.filter(item => item !== level);
  await saveEdit('修改目标层级', { ...currentState.value, selected_lods: [...new Set(levels)].sort((a, b) => a - b) });
}
async function run(): Promise<void> {
  if (!task.value || route.params.taskId !== task.value.task_id
    || !currentState.value.selected_lods.length || taskOperationBusy.value) return;
  if (pendingEdit.value) { message.value = pendingEdit.value; return; }
  const taskId = task.value.task_id;
  const levels = [...currentState.value.selected_lods];
  submittingTask.value = 'process';
  try {
    const updated = await processEditorTask(taskId, levels);
    if (route.params.taskId === taskId && task.value?.task_id === taskId) {
      task.value = updated; panel.value = 'results';
    }
  }
  catch (error) { if (route.params.taskId === taskId) message.value = error instanceof Error ? error.message : String(error); }
  finally { submittingTask.value = null; }
}
async function restoreVersion(version: EditorTask['versions'][number]): Promise<void> {
  if (!version || taskOperationBusy.value) return;
  if (pendingEdit.value) { message.value = pendingEdit.value; return; }
  const snapshot = resultSnapshot(version);
  if (!snapshot) { message.value = '该旧成果未保存编辑快照，无法安全恢复设置；仍可下载成果'; return; }
  if (!await saveEdit('恢复成果版本编辑设置', snapshot) || !task.value) return;
  geographyDraft.value = copyGeography(currentState.value.geography ?? initialGeography(task.value));
  const transform = currentTransform.value;
  transformDraft.value = { translation: [...transform.translation], rotation_degrees: [...transform.rotation_degrees], scale: [...transform.scale] };
  lastPoint.value = null; coordinateResult.value = null;
  message.value = '已恢复该版编辑设置；已有成果保持不变，可撤销本次恢复';
}
async function decimate(): Promise<void> {
  if (!task.value || route.params.taskId !== task.value.task_id || taskOperationBusy.value) return;
  const ratio = decimationMode.value === 'ratio' ? retainPercent.value : undefined;
  const count = ratio === undefined ? targetCount.value : ratioTargetCount.value;
  if (ratio !== undefined && (!sourceLevelCount.value || !Number.isFinite(ratio) || ratio <= 0 || ratio >= 100)) {
    message.value = '当前层级点数未知或保留比例无效'; return;
  }
  if (!Number.isSafeInteger(count) || count <= 0 || sourceLevelCount.value && count >= sourceLevelCount.value) {
    message.value = '请输入有效的抽稀目标高斯数'; return;
  }
  const taskId = task.value.task_id;
  const level = workLevel.value;
  submittingTask.value = 'decimate';
  try {
    const updated = await decimateEditorTask(taskId, level, count, ratio);
    if (route.params.taskId === taskId && task.value?.task_id === taskId) {
      task.value = updated; panel.value = 'lod';
    }
  }
  catch (error) { if (route.params.taskId === taskId) message.value = error instanceof Error ? error.message : String(error); }
  finally { submittingTask.value = null; }
}
async function selectDerived(item: EditorTask['derived_lods'][number] | null): Promise<void> {
  if (!task.value) return;
  await saveEdit(item ? '选择抽稀工作层' : '使用原始工作层', { ...currentState.value,
    decimation: item ? { version: item.version, level: item.source_level,
      target_count: item.target_count, retain_percent: item.retain_percent } : null });
}
type PlyDestination = { directory: FileSystemDirectoryHandle; stem: string };
const pendingPlyManifests = new Map<string, PlyDestination>();

async function choosePlyDestination(level: number): Promise<PlyDestination> {
  const browser = window as Window & { showDirectoryPicker?: (options: { mode: 'readwrite' }) => Promise<FileSystemDirectoryHandle> };
  if (!browser.showDirectoryPicker) throw new Error('当前浏览器不支持选择保存目录，请使用 Chrome 或 Edge。');
  const directory = await browser.showDirectoryPicker({ mode: 'readwrite' });
  return { directory, stem: `lod-${level}-edited` };
}
async function saveResult(version: string, level: number, format: ResultFormat): Promise<void> {
  if (!task.value || route.params.taskId !== task.value.task_id || downloadBusy.value) return;
  const taskId = task.value.task_id;
  const generate = !hasResult(task.value, version, level, format);
  if (generate && taskOperationBusy.value) return;
  const key = resultKey(version, level, format);
  const picker = (window as typeof window & { showSaveFilePicker?: (options: { suggestedName: string }) =>
    Promise<{ createWritable(): Promise<EditorWritable> }> }).showSaveFilePicker;
  if (format !== 'ply' && !picker) {
    feedback.value[key] = { action: generate ? '生成' : '保存', error: '无法选择保存位置，请使用支持文件保存的 Chrome 或 Edge。' };
    return;
  }
  const controller = new AbortController();
  downloadController = controller;
  downloadBusy.value = true;
  let stage: 'pick' | 'generate' | 'save' = 'pick';
  let response: Response | null = null;
  try {
    const suffix = format === 'compressed_ply' ? 'compressed.ply' : format;
    const manifestKey = `${taskId}:${key}`;
    const pending = pendingPlyManifests.get(manifestKey);
    const destination = format === 'ply' ? pending ?? await choosePlyDestination(level) : null;
    const handle = destination ? null : await picker!({ suggestedName: format === 'streamed_sog'
      ? `gaussian-editor-${version}-streamed-sog.zip` : `lod-${level}-edited.${suffix}` });
    controller.signal.throwIfAborted();
    if (generate && format !== 'ply') {
      stage = 'generate';
      submittingTask.value = 'export';
      feedback.value[key] = { action: '正在生成' };
      let state = format === 'streamed_sog' ? await exportEditorStreamed(taskId, version)
        : await exportEditorResult(taskId, version, level, format);
      while (true) {
        controller.signal.throwIfAborted();
        task.value = state;
        if (hasResult(state, version, level, format)) break;
        const streamed = format === 'streamed_sog';
        const status = streamed ? state.streamed_export_status : state.export_status;
        if (status !== 'queued' && status !== 'running') {
          throw new Error((streamed ? state.streamed_export_error : state.export_error) || '未找到生成的成果');
        }
        const percent = streamed ? state.streamed_export_progress : state.export_progress;
        feedback.value[key] = { action: '正在生成', detail: [
          streamed ? state.streamed_export_phase : state.export_phase,
          percent == null ? '' : `${percent}%`,
        ].filter(Boolean).join(' · ') };
        await new Promise(resolve => setTimeout(resolve, 1500));
        controller.signal.throwIfAborted();
        state = await loadEditorTask(taskId);
      }
    }
    stage = 'save';
    feedback.value[key] = { action: '正在保存' };
    if (!pending) {
      downloadProgress.value = { taskId, loaded: 0, total: null, startedAt: Date.now() };
      response = await apiFetch(format === 'ply' ? editorDownloadUrl(taskId, version, level)
        : format === 'streamed_sog' ? editorStreamedUrl(taskId, version)
        : editorExportUrl(taskId, version, level, format), { signal: controller.signal });
      if (!response.ok || !response.body) throw new Error(`下载失败：HTTP ${response.status}`);
      downloadProgress.value.total = downloadLength(response);
      const model = handle ?? await destination!.directory.getFileHandle(`${destination!.stem}.ply`, { create: true });
      const writable = await model.createWritable();
      await saveEditorResponse(response, writable, controller.signal,
        loaded => {
          if (!downloadProgress.value) return;
          downloadProgress.value.loaded = loaded;
          const total = downloadProgress.value.total;
          feedback.value[key].detail = total ? `${Math.round(loaded * 100 / total)}%` : `${(loaded / 1048576).toFixed(1)} MiB`;
        },
        () => { downloadClosing.value = true; feedback.value[key].detail = '正在完成文件保存…'; });
      if (destination) pendingPlyManifests.set(manifestKey, destination);
    }
    if (destination) {
      downloadClosing.value = false;
      downloadProgress.value = null;
      controller.signal.throwIfAborted();
      feedback.value[key].detail = 'PLY 已保存，正在保存坐标说明…';
      response = await apiFetch(editorManifestUrl(taskId, version, level, 'ply'), { signal: controller.signal });
      if (!response.ok || !response.body) throw new Error(`HTTP ${response.status}`);
      const file = await destination.directory.getFileHandle(`${destination.stem}-ply-manifest.json`, { create: true });
      await saveEditorResponse(response, await file.createWritable(), controller.signal, () => {});
      pendingPlyManifests.delete(manifestKey);
    }
    if (route.params.taskId === taskId) feedback.value[key] = { action: '再次保存', detail: destination ? 'PLY 和坐标说明已保存' : '已保存' };
  } catch (error) {
    if (response?.body && !response.body.locked) await response.body.cancel().catch(() => {});
    if (route.params.taskId !== taskId) return;
    const cancelled = error instanceof Error && error.name === 'AbortError';
    if (stage === 'pick' && cancelled) return;
    const reason = error instanceof Error ? error.message : String(error);
    if (format === 'ply' && pendingPlyManifests.has(`${taskId}:${key}`)) {
      feedback.value[key] = { action: '补存坐标说明', error: `PLY 已保存，坐标说明保存失败：${reason}` };
      return;
    }
    const generationFailed = stage === 'generate';
    feedback.value[key] = {
      action: generationFailed ? '重新生成' : stage === 'pick' && generate ? '生成' : '重新保存',
      detail: cancelled ? '已取消保存' : undefined,
      error: cancelled ? undefined : `${generationFailed ? '生成失败' : '保存失败'}：${reason}`,
    };
  } finally {
    if (submittingTask.value === 'export') submittingTask.value = null;
    downloadProgress.value = null; downloadBusy.value = false; downloadClosing.value = false; downloadController = null;
  }
}
async function downloadManifest(version: string, level: number, format: 'ply' | 'compressed_ply' | 'sog'): Promise<void> {
  if (!task.value) return;
  try {
    const response = await apiFetch(editorManifestUrl(task.value.task_id, version, level, format));
    if (!response.ok) throw new Error(`坐标说明下载失败：HTTP ${response.status}`);
    const blob = await response.blob();
    const link = document.createElement('a');
    link.href = URL.createObjectURL(blob);
    link.download = `lod-${level}-edited-${format}-manifest.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  } catch (error) { message.value = error instanceof Error ? error.message : String(error); }
}
</script>

<template>
  <main class="editor-page" :class="{ 'editor-workspace': task }">
    <ModuleTopbar title="高斯编辑" mark="E"><template #actions><RouterLink to="/editor">新建任务</RouterLink></template></ModuleTopbar>
    <div v-if="taskLoading" class="editor-wait" role="status">正在加载高斯编辑任务…</div>
    <div v-else-if="taskLoadError" class="editor-wait" role="alert"><p>任务加载失败：{{ taskLoadError }}</p><button type="button" @click="retryTask">重新加载任务</button></div>
    <template v-else-if="!task">
      <div class="module-entry-content module-entry-single">
        <div class="module-entry-intro"><h1>创建高斯编辑任务</h1><p>导入单个高斯模型或同一模型的 LOD 文件组；大层级可先抽稀后编辑。</p></div>
        <section class="module-entry-card"><h2>新建任务</h2>
          <div class="module-entry-tile editor-upload">
            <label class="entry-kind-label"><span>输入方式</span><select v-model="kind" @change="files = []; hostFiles = []; paths = []; datasetDirectory = false; coordinateManifest = null"><option value="single">单个高斯文件</option><option value="lod_group">有序 LOD 文件组</option><option value="dataset">完整数据集 ZIP／目录</option></select></label>
            <div class="entry-action-bar">
              <button v-if="hostSourcesEnabled" type="button" class="entry-primary-btn" title="直接读取本机数据目录" @click="hostPickerOpen = true">从数据目录选择</button>
              <label v-if="kind === 'single'" class="entry-file-btn" title="会复制上传到项目目录">
                <span>选择本地文件</span>
                <input type="file" accept=".ply,.sog,.spz" @change="hostFiles = []; selectFiles($event)">
              </label>
              <label v-else-if="kind === 'lod_group'" class="entry-file-btn" title="会复制上传到项目目录">
                <span>选择本地 PLY</span>
                <input type="file" accept=".ply" multiple @change="hostFiles = []; selectFiles($event)">
              </label>
              <template v-else>
                <label class="entry-file-btn" title="会复制上传到项目目录">
                  <span>选择 ZIP 文件</span>
                  <input type="file" accept=".zip" @change="hostFiles = []; selectFiles($event)">
                </label>
                <button type="button" title="会复制上传到项目目录" @click="hostFiles = []; selectDirectory()">选择数据集目录</button>
                <input ref="fallbackDirectoryInput" hidden type="file" webkitdirectory multiple @change="hostFiles = []; selectFiles($event)">
              </template>
              <label v-if="kind === 'single'" class="entry-file-btn" title="可选，仅限本模块导出的 Compressed PLY／SOG">
                <span>{{ coordinateManifest ? `坐标说明：${coordinateManifest.name}` : '附加坐标说明（可选）' }}</span>
                <input type="file" accept=".json" @change="coordinateManifest = ($event.target as HTMLInputElement).files?.[0] ?? null">
              </label>
              <span class="entry-action-status">
                <template v-if="hostFiles.length">已选 {{ hostFiles.length }} 个文件：{{ hostFiles[0].name }}</template>
                <template v-else-if="files.length">已选 {{ files.length }} 个文件</template>
                <template v-else>未选择文件</template>
              </span>
            </div>
            <p v-if="kind === 'dataset'">本模块导出的 Streamed SOG ZIP 可自动校验并恢复安全的投影坐标框架。</p>
            <p v-if="kind === 'lod_group'">按精细到粗略排列同一模型的文件，首项为 LOD 0。导入后自动核对各层坐标头。</p>
            <ol v-if="kind === 'lod_group' && hostFiles.length" class="editor-lod-files"><li v-for="(file, index) in hostFiles" :key="file.relative_path">
              <span>LOD {{ index }}：{{ file.name }}（{{ (file.bytes / 1048576).toFixed(1) }} MiB）</span>
              <button type="button" :disabled="busy || index === 0" :aria-label="`上移 ${file.name}`" @click="reorderHostFile(index, -1)">上移</button>
              <button type="button" :disabled="busy || index === hostFiles.length - 1" :aria-label="`下移 ${file.name}`" @click="reorderHostFile(index, 1)">下移</button>
            </li></ol>
            <ol v-else-if="kind === 'lod_group'" class="editor-lod-files"><li v-for="(file, index) in files" :key="`${index}-${file.name}`">
              <span>LOD {{ index }}：{{ file.name }}（{{ (file.size / 1048576).toFixed(1) }} MiB）</span>
              <button type="button" :disabled="busy || index === 0" :aria-label="`上移 ${file.name}`" @click="reorderFile(index, -1)">上移</button>
              <button type="button" :disabled="busy || index === files.length - 1" :aria-label="`下移 ${file.name}`" @click="reorderFile(index, 1)">下移</button>
            </li></ol>
            <p v-if="hostFiles.length">已从数据目录选择 {{ hostFiles.length }} 个文件：{{ hostFiles[0].name }}<template v-if="hostFiles.length > 1"> 等</template></p>
            <p v-else-if="files.length">已选择 {{ files.length }} 个文件</p>
          </div>
          <button type="button" :disabled="busy || (!files.length && !hostFiles.length)" @click="create">{{ busy ? '正在创建任务…' : hostFiles.length ? '创建任务' : '上传并创建任务' }}</button>
          <p v-if="busy" role="status">{{ phase }}<template v-if="phase === '上传中' && uploadTotal">：{{ Math.round(uploaded * 100 / uploadTotal) }}%</template> · 已用 {{ uploadElapsed }} 秒</p>
          <progress v-if="busy && phase === '上传中' && uploadTotal" :value="uploaded" :max="uploadTotal"></progress>
        </section>
        <section class="module-entry-card"><h2>历史任务</h2><p v-if="!history.length">暂无任务</p>
          <ul class="module-entry-history-list"><li v-for="item in history" :key="item.task_id"><div class="history-item-main"><RouterLink :to="`/editor/${item.task_id}`">{{ item.filename }}</RouterLink>
            <small>创建：{{ formatTaskTime(item.created_at_unix) }} · 最近更新：{{ formatTaskTime(item.updated_at_unix) }}</small></div>
            <div class="history-storage-row">
              <span v-if="item.capabilities?.storage_state === 'released'" class="storage-badge released">已释放</span>
              <template v-else>
                <span v-if="item.capabilities?.storage_state === 'partial'" class="storage-badge partial">已部分释放</span>
                <button type="button" @click="releaseTarget = { taskId: item.task_id, label: `${item.filename} (${item.task_id})` }">
                  {{ item.capabilities?.storage_state === 'partial' ? '继续释放' : '释放空间' }}<template v-if="formatStorageBytes(item.capabilities?.reclaimable_bytes)">（{{ formatStorageBytes(item.capabilities?.reclaimable_bytes) }}）</template>
                </button>
              </template>
            </div></li></ul>
        </section>
        <TaskStorageReleaseModal
          :open="Boolean(releaseTarget)"
          kind="gaussian_editor"
          :task-id="releaseTarget?.taskId ?? ''"
          :task-label="releaseTarget?.label ?? ''"
          @close="releaseTarget = null"
          @released="void refresh()"
        />
        <HostSourcePickerModal
          :open="hostPickerOpen"
          title="从数据目录选择模型文件"
          :ext="hostPickerExt"
          @close="hostPickerOpen = false"
          @confirm="applyHostSelection($event)"
        />
      </div>
    </template>
    <div v-else class="editor-stage" :style="{ '--editor-toolbar-bottom': `${toolbarBottom}px` }">
      <EditorViewport v-if="task.status === 'ready' && task.preview_url && task.metadata" :key="task.task_id" :geography="referenceGeography" :preview-url="task.preview_url"
        :gaussian-url="currentUrl" :filename="currentFilename" :gaussian-lod="task.available_levels.length > 1 && !selectedLod && !useDerived ? workLevel : undefined" :origin="task.metadata.origin"
        :point-count="levelCount" :lod-label="`LOD ${workLevel}`" :preview-lod-label="`LOD ${previewLevel}`"
        :preview-point-count="task.metadata.source_point_count" :clip="clip" :transform="currentTransform"
        :rules="displayRules" :preview-rules="previewRules" :selected-rule-index="selectedRuleIndex" :polygon-draft="polygonDraft" :editing-polygon-index="editingPolygon"
        :snapping-polygon="panel === 'bounds'" :drawing-polygon="panel === 'bounds' && (drawingPolygon || drawingRectangle)"
        :drawing-rectangle="panel === 'bounds' && drawingRectangle"
        :clip-editing="panel === 'slice' && !taskOperationBusy" :picking-point="pickingPoint" @picking-changed="pickingPoint = $event" @clip-values-changed="updateClipValues"
        :editing-volume-index="editingVolume" @pick-polygon="pickPolygonPoint" @close-polygon="addPolygon"
        @finish-editing="finishBoundaryEditing" @select-rule="selectRule" @edit-rule="editRuleFromScene"
        :large-original-bytes="largeOriginalBytes" :large-original-count="largeOriginalCount" @pick="picked"
        :adaptive-lod-preview="adaptiveStreamPreview"
        @toolbar-height-changed="toolbarBottom = $event"
        @move-vertex="movePolygonVertex" @insert-vertex="insertPolygonVertex"
        @move-volume-center="moveVolumeCenter" @move-volume-height="moveVolumeHeight"
        @move-volume-radius="moveVolumeRadius"
        @move-box-size="moveBoxSize" @rotate-box="rotateBox" @notify="message = $event"
        @clear-notify="clearNotify">
        <template #level-tool>
          <button type="button" @click="panel = panel === 'lod' ? null : 'lod'">层级／抽稀</button>
        </template>
        <template #tools>
          <button type="button" @click="panel = panel === 'bounds' ? null : 'bounds'">边界</button>
          <button type="button" @click="panel = panel === 'slice' ? null : 'slice'">剖切</button>
          <button type="button" @click="panel = panel === 'coordinates' ? null : 'coordinates'">坐标</button>
          <button type="button" @click="panel = panel === 'transform' ? null : 'transform'">模型变换</button>
          <button type="button" :disabled="historyBusy || task.history_cursor === 0" @click="jump(task.history_cursor - 1)">撤销</button>
          <button type="button" :disabled="historyBusy || task.history_cursor >= task.history.length - 1" @click="jump(task.history_cursor + 1)">重做</button>
          <button type="button" @click="panel = panel === 'history' ? null : 'history'">历史操作</button>
          <button type="button" @click="panel = panel === 'results' ? null : 'results'">成果</button>
        </template>
      </EditorViewport>
      <div v-else class="editor-wait" role="status"><span v-if="task.status !== 'failed'" class="editor-wait-spinner" aria-hidden="true"></span><span>{{ task.status === 'failed' ? task.error : task.status === 'queued' ? '等待预读任务开始' : task.prepare_phase ?? '预读模型中' }}</span><small v-if="task.status === 'preparing' && prepareElapsed !== null">已用 {{ prepareElapsed }} 秒</small></div>
      <aside v-if="panel" :key="historyRecoveryKey" class="editor-panel" :class="`editor-panel-${panel}`" :inert="historyBusy" :aria-busy="historyBusy">
        <header><h2>{{ { lod: '层级与抽稀', bounds: '裁剪边界', slice: '显示剖切', coordinates: '坐标与原点', transform: '模型整体变换', history: '历史操作', results: '处理成果' }[panel] }}</h2><button type="button" @click="panel = null" aria-label="关闭面板">×</button></header>
        <template v-if="panel === 'lod'">
          <label>工作 LOD<select v-model.number="workLevel"><option v-for="level in task.available_levels" :key="level" :value="level">LOD {{ level }}</option></select></label>
          <p>点云预览来自 LOD {{ previewLevel }}；显示高斯时加载选定工作层，其他目标层在执行时由服务端处理。</p>
          <p v-if="largeOriginalBytes">原始层 {{ (largeOriginalBytes / 1048576).toFixed(1) }} MiB，当前仅显示点云预览；{{ task.input_kind === 'single' ? '可展开抽稀并生成轻量工作层。' : '可切换到可加载的较粗 LOD。' }}</p>
          <p v-if="largeOriginalCount">当前原始层约 {{ largeOriginalCount.toLocaleString() }} 个高斯，当前仅显示点云预览；可切换到可加载的较粗 LOD。</p>
          <p v-if="adaptiveStreamPreview">当前工作层约 {{ levelCount?.toLocaleString() }} 个高斯。流式预览按视野和预算显示，远处或预算不足区域会使用较粗层；正式处理仍读取所选原始层。</p>
          <details v-if="task.input_kind === 'single'" :key="task.task_id">
            <summary>抽稀</summary>
            <label>抽稀方式<select v-model="decimationMode"><option value="count">目标高斯数</option><option value="ratio" :disabled="!sourceLevelCount">保留比例</option></select></label>
            <label v-if="decimationMode === 'count'">抽稀目标高斯数<input v-model.number="targetCount" type="number" min="1" step="1"></label>
            <template v-else><label>保留比例（％）<input v-model.number="retainPercent" type="number" min="0" max="100" step="any"></label>
              <p>原始层 {{ sourceLevelCount?.toLocaleString() ?? '数量未知' }} 高斯，预计保留 {{ ratioTargetCount.toLocaleString() }} 高斯。</p></template>
            <button type="button" :disabled="taskOperationBusy || task.status !== 'ready'" @click="decimate">{{ submittingTask === 'decimate' ? '正在提交抽稀…' : '生成轻量工作层' }}</button>
          </details>
          <p v-if="task.decimate_status !== 'not_requested'" role="status">抽稀：{{ task.decimate_phase ?? task.decimate_status }}<template v-if="task.decimate_progress !== null && task.decimate_progress !== undefined"> {{ task.decimate_progress }}%</template><template v-if="operationElapsed(task.decimate_status, task.decimate_started_at_unix) !== null"> · 已用 {{ operationElapsed(task.decimate_status, task.decimate_started_at_unix) }} 秒</template> {{ task.decimate_error }}</p>
          <p v-for="item in task.derived_lods" :key="item.version">派生自 LOD {{ item.source_level }}：{{ item.count.toLocaleString() }} 高斯
            <button v-if="item.source_level === workLevel" type="button" :disabled="selectedDerived?.version === item.version"
              @click="selectDerived(item)">{{ selectedDerived?.version === item.version ? '当前工作层' : '用作工作层' }}</button></p>
          <p v-if="useDerived">当前选用派生工作层；正式处理仍从所选原始 LOD 读取。
            <button type="button" @click="selectDerived(null)">使用原始工作层</button></p>
          <h3>应用规则到</h3><label v-for="level in task.available_levels" :key="level"><input type="checkbox" :checked="currentState.selected_lods.includes(level)" :disabled="taskOperationBusy" @change="toggleLevel(level, ($event.target as HTMLInputElement).checked)">LOD {{ level }}</label>
          <button type="button" :disabled="taskOperationBusy || !currentState.selected_lods.length" @click="run">{{ submittingTask === 'process' ? '正在提交处理…' : historyBusy ? '正在更新编辑历史…' : '处理选中层级' }}</button>
          <p v-if="pendingEdit" role="status">{{ pendingEdit }}</p>
        </template>
        <template v-else-if="panel === 'bounds'">
          <div class="editor-bounds-top">
            <div class="editor-segment" role="radiogroup" aria-label="边界规则">
              <button type="button" :class="{ active: boundaryAction === 'keep', keep: true }" @click="boundaryAction = 'keep'">保留内部</button>
              <button type="button" :class="{ active: boundaryAction === 'remove', remove: true }" @click="boundaryAction = 'remove'">剔除内部</button>
            </div>
            <button type="button" class="editor-full-btn" :class="{ active: previewRules }" :disabled="!displayRules.length" @click="previewRules = !previewRules">{{ previewRules ? '退出裁剪预览（恢复完整底图）' : '预览边界裁剪效果' }}</button>
          </div>
          <div class="editor-bounds-card">
            <div class="editor-type-tabs" role="tablist" aria-label="边界类型">
              <button type="button" role="tab" :aria-selected="boundaryTab === 'polygon'" :class="{ active: boundaryTab === 'polygon' }" @click="boundaryTab = 'polygon'">平面</button>
              <button type="button" role="tab" :aria-selected="boundaryTab === 'sphere'" :class="{ active: boundaryTab === 'sphere' }" @click="boundaryTab = 'sphere'">球体</button>
              <button type="button" role="tab" :aria-selected="boundaryTab === 'box'" :class="{ active: boundaryTab === 'box' }" @click="boundaryTab = 'box'">长方体</button>
            </div>
            <div v-if="boundaryTab === 'polygon'" class="editor-tab-body">
              <div class="editor-btn-pair">
                <button type="button" :class="{ active: drawingPolygon }" :disabled="drawingRectangle" @click="togglePolygonDrawing">{{ drawingPolygon ? '完成' : '添加边界' }}</button>
                <button type="button" :class="{ active: drawingRectangle }" :disabled="drawingPolygon || (!drawingRectangle && !!polygonDraft.length)" @click="toggleRectangleDrawing">{{ drawingRectangle ? '取消矩形' : '两点画矩形' }}</button>
              </div>
              <p class="editor-sub-hint">沿全高生效 · 点击首点或空白处右击可快速闭合保存</p>
              <div v-if="polygonDraft.length || editingPolygon !== null" class="editor-draft-box">
                <div class="editor-draft-head">
                  <span>{{ editingPolygon === null ? '当前草稿' : `编辑边界 #${editingPolygon + 1}` }}（{{ polygonDraft.length }} 点）</span>
                  <div class="editor-draft-actions">
                    <button type="button" class="active" :disabled="polygonDraft.length < 3" @click="addPolygon">{{ editingPolygon === null ? '保存' : '完成编辑' }}</button>
                    <button type="button" @click="polygonDraft = []; editingPolygon = null; drawingPolygon = false; drawingRectangle = false">清空</button>
                  </div>
                </div>
                <div class="editor-vertex-list">
                  <div v-for="(point, index) in polygonDraft" :key="index" class="editor-clip-row editor-vertex-row"><span>{{ index + 1 }}</span><input v-model.number="point[0]" type="number" step="any" :aria-label="`顶点 ${index + 1} X`"><input v-model.number="point[1]" type="number" step="any" :aria-label="`顶点 ${index + 1} Y`"><button type="button" @click="polygonDraft.splice(index, 1)">删</button></div>
                </div>
              </div>
            </div>
            <div v-else-if="boundaryTab === 'sphere'" class="editor-tab-body">
              <button type="button" class="editor-full-btn" :class="{ active: pickingPoint }" @click="pickingPoint = !pickingPoint">{{ pickingPoint ? '请在场景中点击球心（点此取消）' : lastPoint ? '重新选取球心' : '在场景中选取球心' }}</button>
              <p v-if="lastPoint" class="editor-pick-status ready">球心：{{ lastPoint.map(value => value.toFixed(2)).join('，') }}</p>
              <label class="editor-inline-field"><span>球半径 (m)</span><input v-model.number="sphereRadius" type="number" min="0.001" step="any"></label>
              <button type="button" class="editor-full-btn" :disabled="!lastPoint || sphereRadius <= 0" @click="addSphere">添加球体边界</button>
            </div>
            <div v-else class="editor-tab-body">
              <button type="button" class="editor-full-btn" :class="{ active: pickingPoint }" @click="pickingPoint = !pickingPoint">{{ pickingPoint ? '请在场景中点击中心（点此取消）' : lastPoint ? '重新选取中心点' : '在场景中选取中心点' }}</button>
              <p v-if="lastPoint" class="editor-pick-status ready">中心：{{ lastPoint.map(value => value.toFixed(2)).join('，') }}</p>
              <span class="editor-field-group-label">尺寸 (m)</span>
              <div class="editor-size"><label v-for="(_, axis) in boxSize" :key="axis">{{ ['X','Y','Z'][axis] }}<input v-model.number="boxSize[axis]" type="number" min="0.001" step="any"></label></div>
              <span class="editor-field-group-label">旋转角度 (°)</span>
              <div class="editor-size"><label v-for="(_, axis) in boxRotation" :key="axis">{{ ['X','Y','Z'][axis] }}<input v-model.number="boxRotation[axis]" type="number" step="any"></label></div>
              <button type="button" class="editor-full-btn" :disabled="!lastPoint || boxSize.some(value => value <= 0)" @click="addBox">添加长方体边界</button>
            </div>
          </div>
          <div class="editor-rules-section">
            <div class="editor-rules-head">
              <h3>已有边界</h3>
              <span class="editor-rules-count">{{ currentState.rules.length }}</span>
            </div>
            <p v-if="!currentState.rules.length" class="editor-sub-hint">暂无边界 · 多个保留边界取并集，再减去剔除边界</p>
            <div v-for="(rule, index) in currentState.rules" :key="index" ref="ruleItems" class="editor-rule" :class="{ selected: selectedRuleIndex === index || editingPolygon === index || editingVolume === index }" @click="selectedRuleIndex = index">
              <span class="editor-rule-name"><i class="editor-rule-dot" :class="rule.action" aria-hidden="true" />{{ index + 1 }}. {{ { polygon: '平面', sphere: '球体', box: '长方体' }[rule.type] }} · {{ rule.action === 'keep' ? '保留' : '剔除' }}</span>
              <div class="editor-rule-ops">
                <button v-if="rule.type === 'polygon'" type="button" :class="{ active: editingPolygon === index }" @click.stop="editingPolygon === index ? addPolygon() : editPolygon(index)">{{ editingPolygon === index ? '完成编辑' : '编辑顶点' }}</button>
                <button v-else type="button" :class="{ active: editingVolume === index }" @click.stop="editVolume(index)">编辑体积</button>
                <button type="button" @click.stop="removeRule(index)">移除</button>
              </div>
            </div>
          </div>
          <div v-if="volumeDraft" class="editor-bounds-card editor-volume-edit">
            <h3>编辑{{ volumeDraft.type === 'sphere' ? '球形' : '长方体' }}边界</h3>
            <p class="editor-sub-hint">青色手柄移 X／Y · 紫色移 Z · {{ volumeDraft.type === 'sphere' ? '黄色调半径' : '实心调尺寸 · 空心旋转' }}</p>
            <div class="editor-segment" role="radiogroup" aria-label="范围规则">
              <button type="button" :class="{ active: volumeDraft.action === 'keep', keep: true }" @click="volumeDraft.action = 'keep'">保留内部</button>
              <button type="button" :class="{ active: volumeDraft.action === 'remove', remove: true }" @click="volumeDraft.action = 'remove'">剔除内部</button>
            </div>
            <span class="editor-field-group-label">中心</span>
            <div class="editor-size"><label v-for="(_, axis) in volumeDraft.center" :key="axis">{{ ['X','Y','Z'][axis] }}<input v-model.number="volumeDraft.center[axis]" type="number" step="any"></label></div>
            <label v-if="volumeDraft.type === 'sphere'" class="editor-inline-field"><span>球半径 (m)</span><input v-model.number="volumeDraft.radius" type="number" min="0.001" step="any"></label>
            <template v-else>
              <span class="editor-field-group-label">尺寸 (m)</span>
              <div class="editor-size"><label v-for="(_, axis) in volumeDraft.size" :key="axis">{{ ['X','Y','Z'][axis] }}<input v-model.number="volumeDraft.size[axis]" type="number" min="0.001" step="any"></label></div>
              <span class="editor-field-group-label">旋转四元数 (W / X / Y / Z)</span>
              <div class="editor-size editor-quaternion"><label v-for="(_, axis) in volumeDraft.rotation" :key="axis">{{ ['W','X','Y','Z'][axis] }}<input v-model.number="volumeDraft.rotation[axis]" type="number" step="any"></label></div>
            </template>
            <div class="editor-btn-pair">
              <button type="button" class="active" @click="saveVolume">保存体积边界</button>
              <button type="button" @click="editingVolume = null; volumeDraft = null">取消编辑</button>
            </div>
          </div>
        </template>
        <template v-else-if="panel === 'slice'">
          <p>剖切仅改变场景显示；裁剪导出请使用「边界」规则。</p>
          <p>启用三轴范围或矩形框后，可在场景中拖动对应手柄调整剖切草稿；点击「保存显示剖切」后才写入历史。矩形框保持轴向对齐。</p>
          <label>切片厚度<input v-model.number="clipThickness" type="number" min="0.001" step="any"></label>
          <div><button v-for="plane in ['xoy', 'xoz', 'yoz'] as const" :key="plane" type="button" @click="slice(plane)">{{ plane.toUpperCase() }}</button></div>
          <label>剖切方式<select :value="clip.mode" @change="changeClipMode(($event.target as HTMLSelectElement).value as EditorDisplayClip['mode'])"><option value="off">关闭</option><option value="axis">三轴范围</option><option value="box">矩形框</option></select></label>
          <template v-if="clip.mode === 'axis'"><div v-for="(_, axis) in clip.min" :key="axis" class="editor-clip-row"><span>{{ ['X','Y','Z'][axis] }}</span><input v-model.number="clip.min[axis]" type="number" step="any" :aria-label="`${['X','Y','Z'][axis]} 最小值`"><input v-model.number="clip.max[axis]" type="number" step="any" :aria-label="`${['X','Y','Z'][axis]} 最大值`"></div></template>
          <template v-if="clip.mode === 'box'"><div v-for="(_, axis) in clip.center" :key="axis" class="editor-clip-row"><span>{{ ['X','Y','Z'][axis] }}</span><input v-model.number="clip.center[axis]" type="number" step="any" :aria-label="`${['X','Y','Z'][axis]} 中心`"><input v-model.number="clip.size[axis]" type="number" min="0.001" step="any" :aria-label="`${['X','Y','Z'][axis]} 尺寸`"></div></template>
          <h3>原点平面</h3><label v-for="plane in ['xoy', 'xoz', 'yoz'] as const" :key="plane"><input v-model="clip.planes[plane].visible" type="checkbox">{{ plane.toUpperCase() }}</label>
          <button type="button" @click="saveDisplayClip()">保存显示剖切</button>
        </template>
        <template v-else-if="panel === 'transform'">
          <button type="button" @click="transformDraft = { translation: [...currentTransform.translation], rotation_degrees: [...currentTransform.rotation_degrees], scale: [...currentTransform.scale] }">恢复已保存变换</button>
          <p>变换会预览到工作模型，并在处理选定 LOD 时应用到每个高斯；边界规则使用变换后的场景坐标。</p>
          <h3>平移 X／Y／Z</h3><div class="editor-clip-row" v-for="(_, axis) in transformDraft.translation" :key="axis"><span>{{ ['X','Y','Z'][axis] }}</span><input v-model.number="transformDraft.translation[axis]" type="number" step="any"></div>
          <h3>旋转角度 X／Y／Z</h3><div class="editor-clip-row" v-for="(_, axis) in transformDraft.rotation_degrees" :key="axis"><span>{{ ['X','Y','Z'][axis] }}</span><input v-model.number="transformDraft.rotation_degrees[axis]" type="number" step="any"></div>
          <label>等比缩放<input v-model.number="transformDraft.scale[0]" type="number" min="0.000001" step="any"></label>
          <button type="button" @click="saveTransform">保存模型变换</button>
        </template>
        <template v-else-if="panel === 'coordinates'">
          <button type="button" @click="geographyDraft = copyGeography(currentState.geography ?? initialGeography(task))">恢复已保存坐标设置</button>
          <p>文件坐标保持原值；设置文件参考点及其对应的投影坐标原点。头文件提示仅作预填，请核对 EPSG、轴向和高程基准。</p>
          <p v-if="task.coordinate_manifest_error" role="status">随包坐标说明未恢复：{{ task.coordinate_manifest_error }}。模型仍可编辑，请手动核对坐标。</p>
          <p v-else-if="task.history[0]?.label === '导入流式模型及坐标说明'" role="status">已校验流式 ZIP 内全部文件及逐层坐标说明，并恢复投影坐标框架；请核对高程基准。</p>
          <label>原投影 EPSG<input v-model.number="geographyDraft.source_epsg" type="number" min="1" step="1"></label>
          <label>文件单位换算为米<input v-model.number="geographyDraft.metres_per_unit" type="number" min="0.000001" step="any"></label>
          <h3>文件参考点 X／Y／Z</h3><div class="editor-clip-row" v-for="(_, axis) in geographyDraft.reference" :key="axis"><span>{{ ['X','Y','Z'][axis] }}</span><input v-model.number="geographyDraft.reference[axis]" type="number" step="any"></div>
          <h3>对应投影坐标 E／N／H</h3><div class="editor-clip-row" v-for="(_, axis) in geographyDraft.projected_origin" :key="axis"><span>{{ ['E','N','H'][axis] }}</span><input v-model.number="geographyDraft.projected_origin[axis]" type="number" step="any"></div>
          <h3>由 WGS84 设置投影原点</h3>
          <p>经纬度按上方 EPSG 换算为 E／N。可用于文件参考点，也可将场景取点定位到该经纬度；高度 H 保持当前值，需单独核对。</p>
          <label>经度<input v-model.number="originLongitude" type="number" min="-180" max="180" step="any"></label>
          <label>纬度<input v-model.number="originLatitude" type="number" min="-80" max="84" step="any"></label>
          <button type="button" :disabled="originBusy || historyBusy" @click="setProjectedOriginFromWgs84()">{{ originBusy ? '正在换算…' : '换算并填入 E／N' }}</button>
          <button type="button" :disabled="originBusy || historyBusy || !lastPoint" @click="setProjectedOriginFromWgs84(true)">将场景取点定位到此经纬度</button>
          <h3>东／北／上对应文件轴</h3><label v-for="(_, axis) in geographyDraft.axes" :key="axis">{{ ['东','北','上'][axis] }}<select v-model.number="geographyDraft.axes[axis]"><option v-for="candidate in [1,-1,2,-2,3,-3]" :key="candidate" :value="candidate">{{ candidate > 0 ? '+' : '−' }}{{ ['X','Y','Z'][Math.abs(candidate) - 1] }}</option></select></label>
          <button type="button" :disabled="originBusy" @click="saveGeography">保存坐标设置</button>
          <button type="button" :class="{ active: pickingPoint }" @click="pickingPoint = !pickingPoint">{{ pickingPoint ? '点击场景取点（点此取消）' : '在场景中取点' }}</button>
          <p v-if="lastPoint">场景／文件坐标：{{ lastPoint.map(value => value.toFixed(3)).join('，') }}</p>
          <button type="button" :disabled="coordinateBusy || !lastPoint || !currentState.geography" @click="queryCoordinates">{{ coordinateBusy ? '正在转换…' : '查询取点坐标' }}</button>
          <template v-if="coordinateResult"><p>独立场景坐标：{{ coordinateResult.independent.join('，') }}</p><p>原 EPSG 投影坐标：{{ coordinateResult.projected.join('，') }}</p><p>WGS84：{{ coordinateResult.longitude.toFixed(8) }}°，{{ coordinateResult.latitude.toFixed(8) }}°</p><p>{{ coordinateResult.height_note }}</p></template>
        </template>
        <ol v-else-if="panel === 'history'" class="editor-history">
          <li v-for="{ step, index } in newestHistoryFirst" :key="index">
            <button type="button" :class="{ active: index === task.history_cursor }" @click="jump(index)">
              {{ index }}．{{ step.label }}<small>{{ formatTaskTime(step.at) }}</small>
            </button>
          </li>
        </ol>
        <template v-else>
          <template v-if="task.versions.length">
            <label>成果版本<select v-model="restoreVersionId"><option value="">全部成果</option><option v-for="(version, index) in task.versions" :key="version.version" :value="version.version">成果 {{ index + 1 }} · {{ formatTaskTime(version.created_at_unix) }}</option></select></label>
            <button type="button" :disabled="taskOperationBusy || !restoreVersionId" @click="restoreVersion(task.versions.find(version => version.version === restoreVersionId)!)">恢复该版编辑设置</button>
            <p>恢复边界、变换、坐标与目标层级，新增一步编辑历史；已有成果保留，不重新处理。</p>
          </template>
          <p v-if="task.process_status !== 'not_requested'" role="status">{{ task.process_status === 'failed' ? '失败' : task.process_phase ?? task.process_status }}<template v-if="task.process_level !== null && task.process_level !== undefined"> · LOD {{ task.process_level }}</template><template v-if="task.process_progress !== null && task.process_progress !== undefined"> · {{ task.process_progress }}%</template><template v-if="operationElapsed(task.process_status, task.process_started_at_unix) !== null"> · 已用 {{ operationElapsed(task.process_status, task.process_started_at_unix) }} 秒</template><br>已完成 {{ task.process_completed ?? 0 }}／{{ task.process_total ?? 0 }} 层 <EditorFailureFlag v-if="task.process_error" :reason="task.process_error" /></p>
          <p v-if="task.export_status && task.export_status !== 'not_requested'" role="status">格式导出：{{ task.export_status === 'failed' ? '失败' : task.export_phase ?? task.export_status }}<template v-if="task.export_progress !== null && task.export_progress !== undefined"> {{ task.export_progress }}%</template><template v-if="operationElapsed(task.export_status, task.export_started_at_unix) !== null"> · 已用 {{ operationElapsed(task.export_status, task.export_started_at_unix) }} 秒</template> <EditorFailureFlag v-if="task.export_error" :reason="task.export_error" /></p>
          <p v-if="task.streamed_export_status && task.streamed_export_status !== 'not_requested'" role="status">Streamed SOG：{{ task.streamed_export_status === 'failed' ? '失败' : task.streamed_export_phase ?? task.streamed_export_status }}<template v-if="task.streamed_export_progress !== null && task.streamed_export_progress !== undefined"> {{ task.streamed_export_progress }}%</template><template v-if="operationElapsed(task.streamed_export_status, task.streamed_export_started_at_unix) !== null"> · 已用 {{ operationElapsed(task.streamed_export_status, task.streamed_export_started_at_unix) }} 秒</template> <EditorFailureFlag v-if="task.streamed_export_error" :reason="task.streamed_export_error" /></p>
          <template v-for="(version, versionIndex) in task.versions" :key="version.version">
          <section v-if="!restoreVersionId || version.version === restoreVersionId">
            <h3>成果 {{ versionIndex + 1 }} · {{ formatTaskTime(version.created_at_unix) }}</h3>
            <p v-for="item in version.levels" :key="item.level">
              LOD {{ item.level }}：{{ item.source_count.toLocaleString() }} → {{ item.count.toLocaleString() }} 高斯<br>
              <small v-if="item.coordinate_mode === 'manifest'">PLY 不含地理定位；坐标说明随 PLY 保存到同一目录。</small>
              <small v-else-if="item.coordinate_mode === 'embedded'">编辑后的 EPSG 与投影原点已写入 PLY 头文件。</small>
              <br v-if="item.coordinate_mode === 'manifest' || item.coordinate_mode === 'embedded'">
              <template v-for="format in resultFormats" :key="format">
                <button type="button" :disabled="downloadBusy || (format === 'ply' && !hasResult(task, version.version, item.level, format)) || (!hasResult(task, version.version, item.level, format) && (taskOperationBusy || task.capabilities?.can_rerun === false))"
                  :title="format === 'ply' && !hasResult(task, version.version, item.level, format) ? '成果文件已释放，可下载坐标说明或恢复编辑配置' : `${feedback[resultKey(version.version, item.level, format)]?.action || (hasResult(task, version.version, item.level, format) ? '保存' : '生成')} ${formats[format]}${format === 'streamed_sog' && version.levels.length > 1 ? '（整组）' : ''}`"
                  @click="saveResult(version.version, item.level, format)">
                  {{ formats[format] }}
                </button>
                <EditorFailureFlag v-if="feedback[resultKey(version.version, item.level, format)]?.error"
                  :reason="feedback[resultKey(version.version, item.level, format)].error!" />
                <small v-if="feedback[resultKey(version.version, item.level, format)]?.detail" role="status">{{ feedback[resultKey(version.version, item.level, format)].detail }}</small>
                <small v-else-if="feedback[resultKey(version.version, item.level, format)]?.action.startsWith('正在')" role="status">{{ feedback[resultKey(version.version, item.level, format)].action }}…</small>
                <button v-if="(format === 'compressed_ply' || format === 'sog') && hasResult(task, version.version, item.level, format)" type="button"
                  @click="downloadManifest(version.version, item.level, format)">{{ formats[format] }} 坐标说明</button>
              </template>
            </p>
          </section>
          </template>
          <div v-if="!task.versions.length && task.process_status !== 'queued' && task.process_status !== 'running'">
            <button type="button" @click="panel = 'lod'">前往层级／抽稀</button>
          </div>
        </template>
      </aside>
      <p v-if="historyBusy" class="editor-edit-status" role="status">正在更新编辑历史…</p>
      <p v-if="downloadProgress && downloadProgress.taskId === task.task_id" class="editor-download-progress" role="status">{{ downloadClosing ? '正在完成文件保存：' : '正在保存成果：' }}{{ (downloadProgress.loaded / 1048576).toFixed(1) }} MiB<template v-if="downloadProgress.total">／{{ (downloadProgress.total / 1048576).toFixed(1) }} MiB（{{ Math.round(downloadProgress.loaded * 100 / downloadProgress.total) }}%）</template> · 已用 {{ Math.max(0, Math.floor((clock - downloadProgress.startedAt) / 1000)) }} 秒 <button type="button" :disabled="downloadClosing" @click="cancelDownload">取消保存</button></p>
      <p v-if="message" class="editor-message" role="status">{{ message }}</p>
    </div>
    <p v-if="message && !task" role="status" class="editor-entry-message">{{ message }}</p>
  </main>
</template>

<style scoped>
.editor-page { min-height: 100vh; background: #08111d; color: #edf5ff; }
.editor-page button, .editor-page select, .editor-page input { font: inherit; }
.editor-page button { cursor: pointer; }
.editor-page button:disabled { cursor: default; opacity: .5; }
.editor-page a { color: #78d6b8; }
.editor-upload { display: grid; gap: 12px; margin-bottom: 14px; box-shadow: none; }
.editor-upload > label { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; color: #c7daec; font-size: 13px; }
.editor-upload p { margin: 0; color: #adbed2; font-size: 13px; }
.editor-source-row { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
.editor-source-hint { color: #8ea6be; font-size: 12px; line-height: 1.4; }
.module-entry-card > button { padding: 9px 14px; border: 1px solid #4a6a84; border-radius: 6px; color: #edf5ff; background: #15324b; }
.module-entry-card progress { display: block; width: 100%; margin-top: 8px; }
.module-entry-history-list small { display: block; color: #adbed2; }
.editor-workspace { display: flex; flex-direction: column; height: 100vh; min-height: 0; overflow: hidden; }
.editor-stage { position: relative; flex: 1; min-height: 0; }.editor-wait { display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 12px; height: 100%; }.editor-wait small { color: #a8bbcc; }
.editor-wait-spinner { width: 28px; height: 28px; border: 3px solid #34506b; border-top-color: #78d6b8; border-radius: 50%; animation: editor-wait-spin .8s linear infinite; }
@keyframes editor-wait-spin { to { transform: rotate(360deg); } }
.editor-panel { position: absolute; z-index: 5; top: var(--editor-toolbar-bottom, 60px); bottom: 58px; left: 12px; box-sizing: border-box; width: min(360px, calc(100% - 24px)); overflow: auto; padding: 14px; border: 1px solid #42617d; border-radius: 9px; background: #102136f2; box-shadow: 0 12px 36px #0008; }
.editor-panel-history, .editor-panel-results { right: 12px; left: auto; }
.editor-panel-history { display: flex; flex-direction: column; overflow: hidden; }
.editor-panel-history header { flex: none; }
.editor-panel-history .editor-history { overflow-y: auto; margin: 4px 0 0; padding-right: 6px; }
.editor-panel header { display: flex; justify-content: space-between; align-items: center; }.editor-panel header h2 { margin: 0 0 12px; font-size: 18px; }
.editor-panel button { margin: 3px; padding: 7px 9px; border: 1px solid #4a6a84; border-radius: 6px; color: #edf5ff; background: #17334c; }
.editor-panel button.active { border-color: #78d6b8; color: #78d6b8; background: #12382f; }
.editor-bounds-top { display: grid; gap: 8px; margin-bottom: 10px; }
.editor-segment { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; padding: 3px; border: 1px solid #35526d; border-radius: 7px; background: #091828; }
.editor-segment button { margin: 0; padding: 6px 8px; border: 1px solid transparent; border-radius: 5px; background: transparent; color: #9db4ca; font-size: 13px; }
.editor-segment button.active.keep { border-color: #56dd9a88; background: #12382f; color: #78e6a2; }
.editor-segment button.active.remove { border-color: #ff826a88; background: #3b1d1c; color: #ff9c8a; }
.editor-full-btn { width: 100%; margin: 0 !important; }
.editor-bounds-card { padding: 10px; border: 1px solid #2e4963; border-radius: 8px; background: #0b1a2be0; }
.editor-type-tabs { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 4px; margin-bottom: 10px; padding: 3px; border-radius: 6px; background: #071320; }
.editor-type-tabs button { margin: 0; padding: 6px 4px; border: 1px solid transparent; border-radius: 5px; background: transparent; color: #9db4ca; font-size: 13px; }
.editor-type-tabs button.active { border-color: #4f7da0; background: #173550; color: #edf5ff; }
.editor-tab-body { display: grid; gap: 8px; }
.editor-btn-pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; }
.editor-btn-pair button { margin: 0; }
.editor-sub-hint { margin: 0; font-size: 12px; color: #91aac2 !important; line-height: 1.4; }
.editor-pick-status { margin: 0; padding: 6px 8px; border: 1px dashed #3b5873; border-radius: 5px; font-size: 12px; color: #9db4ca !important; background: #081523; }
.editor-pick-status.ready { border-style: solid; border-color: #56dd9a66; color: #9be8c4 !important; }
.editor-inline-field { display: flex !important; align-items: center; justify-content: space-between; gap: 10px; margin: 0 !important; font-size: 13px; }
.editor-inline-field input { width: 140px !important; margin-top: 0 !important; }
.editor-field-group-label { font-size: 12px; color: #9db4ca; }
.editor-tab-body .editor-size label, .editor-volume-edit .editor-size label { margin: 0; font-size: 12px; color: #9db4ca; }
.editor-draft-box { padding-top: 8px; border-top: 1px solid #263f57; }
.editor-draft-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; margin-bottom: 6px; font-size: 12px; color: #c7daec; }
.editor-draft-actions { display: flex; gap: 4px; }
.editor-draft-actions button { margin: 0; padding: 4px 8px; font-size: 12px; }
.editor-vertex-list { max-height: 180px; overflow-y: auto; padding-right: 2px; }
.editor-rules-section { margin-top: 12px; }
.editor-rules-head { display: flex; align-items: center; gap: 6px; margin-bottom: 6px; }
.editor-rules-head h3 { margin: 0; font-size: 14px; }
.editor-rules-count { padding: 1px 7px; border-radius: 999px; background: #19354f; color: #9ec5e6; font-size: 12px; }
.editor-rule-name { display: inline-flex; align-items: center; gap: 6px; font-size: 13px; }
.editor-rule-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.editor-rule-dot.keep { background: #56dd9a; }
.editor-rule-dot.remove { background: #ff826a; }
.editor-rule-ops { display: flex; gap: 4px; }
.editor-rule-ops button { margin: 0; padding: 4px 8px; font-size: 12px; }
.editor-volume-edit { display: grid; gap: 8px; margin-top: 10px; }
.editor-volume-edit h3 { margin: 0; font-size: 14px; }
.editor-panel label { display: block; margin: 10px 0; }.editor-panel :is(input[type=number], select) { box-sizing: border-box; width: 100%; margin-top: 4px; padding: 7px; border: 1px solid #42617d; border-radius: 5px; background: #091828; color: #edf5ff; }
.editor-panel input[type=checkbox] { margin-right: 7px; }.editor-panel p { color: #c0d1e0; line-height: 1.45; }
.editor-size { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 5px; }.editor-rule { display: flex; align-items: center; justify-content: space-between; gap: 6px; padding: 4px 6px; border-top: 1px solid #324b63; border-left: 3px solid transparent; border-radius: 4px; cursor: pointer; }
.editor-rule.selected { border-left-color: #f6d265; background: #243f58; }
.editor-quaternion { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.editor-clip-row { display: grid; grid-template-columns: 20px 1fr 1fr; gap: 6px; margin: 6px 0; }.editor-clip-row input { min-width: 0; padding: 6px; border: 1px solid #42617d; border-radius: 5px; background: #091828; color: #edf5ff; }
.editor-vertex-row { grid-template-columns: 20px 1fr 1fr auto; }
.editor-history { padding-left: 0; list-style: none; }.editor-history button { display: block; width: 100%; text-align: left; }.editor-history button.active { border-color: #78d6b8; color: #78d6b8; }.editor-history small { display: block; color: #a8bbcc; }
.editor-message { position: absolute; z-index: 6; top: var(--editor-toolbar-bottom, 60px); left: 50%; transform: translateX(-50%); margin: 0; max-width: min(600px, calc(100% - 24px)); padding: 9px 14px; border: 1px solid #78d6b8; border-radius: 6px; background: #12382fe8; box-shadow: 0 8px 24px #0008; pointer-events: none; }
.editor-edit-status { position: absolute; z-index: 6; left: 12px; bottom: 98px; margin: 0; padding: 7px 10px; border-radius: 6px; background: #102136e8; pointer-events: none; }
.editor-download-progress { position: absolute; z-index: 6; right: 12px; bottom: 44px; margin: 0; padding: 7px 10px; border-radius: 6px; background: #102136e8; }
.editor-entry-message { margin: 0 auto; width: min(1040px, calc(100% - 40px)); }
.history-storage-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.storage-badge { box-sizing: border-box; display: inline-flex; align-items: center; justify-content: center; height: 34px; padding: 0 12px; border-radius: 7px; font-size: 13px; font-weight: 500; line-height: 1; white-space: nowrap; }
.storage-badge.released { background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(52, 211, 153, 0.35); color: #86efac; }
.storage-badge.partial { background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(251, 191, 36, 0.38); color: #fde68a; }
</style>
