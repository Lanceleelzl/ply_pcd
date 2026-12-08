<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useWorkspaceStore } from '../../stores/workspace-store';
import { addMergeModel, addMergeModelFromSources, createMerge, createMergeFromSources, deleteMergeModel, downloadMerge, listMerges, listSourceRoots, loadMerge, loadMergeOrigin, previewMergeCoordinates, probeSourcePlyHeader, convertMergeCoordinates, saveMergeOrigin, resetMergeOrigin, loadMergePreview,
  loadMergedPreview, mergeLodUrl, mergedLodUrl, pickMergeOutputDir, reattachMergeModelFromHost, reattachMergeModelFromUpload, replaceMergeModel, replaceMergeModelFromSources, saveMergeRegions, startMerge, cancelMerge, type MergeTask, type Region,
  type LegacyRegion, type RegionAction, type MergeModelSetting } from '../../api/merge-api';
import { readPlyHeader, type PlyHeader } from './ply-header';
import MergeViewport from './MergeViewport.vue';
import MergeReferences from './MergeReferences.vue';
import ModuleTopbar from '../../components/ModuleTopbar.vue';
import SceneIcon from '../../components/SceneIcon.vue';
import ViewportPerfControls from '../../components/ViewportPerfControls.vue';
import SourceRootsModal from '../../components/SourceRootsModal.vue';
import TaskStorageReleaseModal from '../../components/TaskStorageReleaseModal.vue';
import HostSourcePickerModal, { type PickedHostFile } from '../../components/HostSourcePickerModal.vue';
import LocalOutputDirModal from '../../components/LocalOutputDirModal.vue';
import StreamedSogDialog, { type StreamedSogConfirmPayload } from '../../components/StreamedSogDialog.vue';
import {
  detectGlobalHardwareBudgetLimit,
  getGlobalSplatBudget,
  setGlobalSplatBudget,
  subscribeGlobalSplatBudget,
  type GlobalHardwareBudgetInfo,
} from '../../engine/core/Application';
import '../../styles/module-entry.css';
import { formatTaskTime } from '../../shared/task-time';
import { parseRegistrationMatrix, registrationComponents, multiplyQuaternions } from './registration-matrix';
import { MERGE_MODEL_COLORS } from './model-colors';
import type { ModelCoordinates } from '../../api/merge-api';

const route = useRoute();
const router = useRouter();
const workspace = useWorkspaceStore();
const releaseTarget = ref<{ taskId: string; label: string } | null>(null);
function formatStorageBytes(bytes?: number): string {
  if (!bytes || !Number.isFinite(bytes) || bytes <= 0) return '';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  return `${(bytes / 1024).toFixed(1)} KiB`;
}
const hostSourcesEnabled = ref(false);
const hostPickerModel = ref<number | null>(null);
const hostInputs = ref<PickedHostFile[][]>([[], []]);
const inputs = ref<File[][]>([[], []]);
const reattachModalModel = ref<number | null>(null);
const reattachHostTarget = ref<{ modelIndex: number; level: number | null } | null>(null);
const reattachHostFiles = ref<Record<number, PickedHostFile>>({});
const reattachUploadFiles = ref<Record<number, File>>({});
const reattachBusy = ref(false);
const reattachPhase = ref<'idle' | 'precheck' | 'uploading' | 'processing'>('idle');
const reattachLoaded = ref(0);
const reattachTotal = ref<number | null>(null);
const reattachError = ref('');
let reattachAbort: AbortController | null = null;

function assignReattachBatchToLevels<T extends { name: string }>(
  lods: MergeTask['models'][number]['lods'],
  picked: T[],
  getSize: (item: T) => number | null,
): Map<number, T> {
  const assigned = new Map<number, T>();
  const remaining = [...picked];
  const takeAt = (idx: number) => remaining.splice(idx, 1)[0];

  // 1. Exact original byte size match (handles point_cloud.ply / renamed files cleanly)
  lods.forEach((lod, level) => {
    const expected = lod.source_bytes ?? lod.bytes;
    if (!expected) return;
    const hit = remaining.findIndex(item => getSize(item) === expected);
    if (hit >= 0) assigned.set(level, takeAt(hit));
  });

  // 2. Exact filename match for any unassigned levels
  lods.forEach((lod, level) => {
    if (assigned.has(level)) return;
    const expectedName = lod.name.toLowerCase();
    const hit = remaining.findIndex(item => item.name.toLowerCase() === expectedName);
    if (hit >= 0) assigned.set(level, takeAt(hit));
  });

  // 3. Fallback: sort remaining by file size descending (LOD 0 is largest -> coarsest is smallest)
  remaining.sort((a, b) => (getSize(b) ?? -1) - (getSize(a) ?? -1));
  lods.forEach((_, level) => {
    if (!assigned.has(level) && remaining.length) {
      assigned.set(level, remaining.shift()!);
    }
  });
  return assigned;
}
function modelMissingLevels(model: MergeTask['models'][number]): number[] {
  return model.lods
    .map((lod, idx) => (lod.file_available === false ? idx : -1))
    .filter(idx => idx >= 0);
}
const selectedLevelsRunnable = computed(() => {
  if (!task.value || !selectedLevels.value.length) return false;
  const runnable = task.value.capabilities?.runnable_levels;
  if (Array.isArray(runnable)) return selectedLevels.value.every(level => runnable.includes(level));
  return task.value.capabilities?.can_rerun !== false;
});
function openReattachModal(modelIndex: number) {
  reattachModalModel.value = modelIndex;
  reattachHostTarget.value = null;
  reattachHostFiles.value = {};
  reattachUploadFiles.value = {};
  reattachError.value = '';
}
function closeReattachModal() {
  if (reattachAbort) {
    reattachAbort.abort();
    reattachAbort = null;
  }
  const wasBusy = reattachBusy.value;
  reattachBusy.value = false;
  reattachPhase.value = 'idle';
  reattachLoaded.value = 0;
  reattachTotal.value = null;
  reattachModalModel.value = null;
  reattachHostTarget.value = null;
  reattachHostFiles.value = {};
  reattachUploadFiles.value = {};
  reattachError.value = '';
  if (wasBusy) message.value = '已取消重新挂载';
}
function onReattachUploadChange(level: number, event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = '';
  if (!file) return;
  const nextHost = { ...reattachHostFiles.value };
  delete nextHost[level];
  reattachHostFiles.value = nextHost;
  reattachUploadFiles.value = { ...reattachUploadFiles.value, [level]: file };
  reattachError.value = '';
}
function onReattachBatchUploadChange(event: Event) {
  const input = event.target as HTMLInputElement;
  const picked = Array.from(input.files ?? []).filter(file => /\.ply$/i.test(file.name));
  input.value = '';
  if (!picked.length || !task.value || reattachModalModel.value === null) return;
  const model = task.value.models[reattachModalModel.value];
  const mapped = assignReattachBatchToLevels(model.lods, picked, file => file.size);
  const nextHost = { ...reattachHostFiles.value };
  const nextUpload = { ...reattachUploadFiles.value };
  mapped.forEach((file, level) => {
    delete nextHost[level];
    nextUpload[level] = file;
  });
  reattachHostFiles.value = nextHost;
  reattachUploadFiles.value = nextUpload;
  reattachError.value = picked.length > model.lods.length
    ? `所选目录包含 ${picked.length} 个 PLY，已按原文件大小优先匹配填入 ${mapped.size} 层，请核对或微调顺序`
    : '';
}
function applyReattachHostSelection(picked: PickedHostFile[]) {
  const target = reattachHostTarget.value;
  reattachHostTarget.value = null;
  if (!target || !picked.length || !task.value) return;
  if (target.level === null) {
    const model = task.value.models[target.modelIndex];
    const mapped = assignReattachBatchToLevels(model.lods, picked, file => file.bytes ?? null);
    const nextHost = { ...reattachHostFiles.value };
    const nextUpload = { ...reattachUploadFiles.value };
    mapped.forEach((file, level) => {
      delete nextUpload[level];
      nextHost[level] = file;
    });
    reattachHostFiles.value = nextHost;
    reattachUploadFiles.value = nextUpload;
    reattachError.value = picked.length > model.lods.length
      ? `已选 ${picked.length} 个主机 PLY，已按原文件大小优先匹配填入 ${mapped.size} 层，请核对或微调顺序`
      : '';
    return;
  }
  const nextUpload = { ...reattachUploadFiles.value };
  delete nextUpload[target.level];
  reattachUploadFiles.value = nextUpload;
  reattachHostFiles.value = { ...reattachHostFiles.value, [target.level]: picked[0] };
  reattachError.value = '';
}
function moveReattachSlot(level: number, delta: number) {
  if (!task.value || reattachModalModel.value === null) return;
  const totalLevels = task.value.models[reattachModalModel.value].lods.length;
  const nextLevel = level + delta;
  if (nextLevel < 0 || nextLevel >= totalLevels) return;
  const nextHost = { ...reattachHostFiles.value };
  const nextUpload = { ...reattachUploadFiles.value };
  const curH = nextHost[level];
  const curU = nextUpload[level];
  const dstH = nextHost[nextLevel];
  const dstU = nextUpload[nextLevel];
  delete nextHost[level];
  delete nextUpload[level];
  delete nextHost[nextLevel];
  delete nextUpload[nextLevel];
  if (dstH) nextHost[level] = dstH;
  else if (dstU) nextUpload[level] = dstU;
  if (curH) nextHost[nextLevel] = curH;
  else if (curU) nextUpload[nextLevel] = curU;
  reattachHostFiles.value = nextHost;
  reattachUploadFiles.value = nextUpload;
  reattachError.value = '';
}
function clearReattachSlot(level: number) {
  const nextHost = { ...reattachHostFiles.value };
  const nextUpload = { ...reattachUploadFiles.value };
  delete nextHost[level];
  delete nextUpload[level];
  reattachHostFiles.value = nextHost;
  reattachUploadFiles.value = nextUpload;
}
function reattachPickedSize(level: number): number | null {
  if (reattachHostFiles.value[level]) return reattachHostFiles.value[level].bytes ?? null;
  if (reattachUploadFiles.value[level]) return reattachUploadFiles.value[level].size;
  return null;
}
function reattachSizeMatch(lod: MergeTask['models'][number]['lods'][number], level: number): 'match' | 'mismatch' | null {
  const pickedSize = reattachPickedSize(level);
  const expected = lod.source_bytes ?? lod.bytes;
  if (pickedSize === null || !expected) return null;
  return pickedSize === expected ? 'match' : 'mismatch';
}
const reattachPendingCount = computed(() =>
  Object.keys(reattachHostFiles.value).length + Object.keys(reattachUploadFiles.value).length,
);
async function submitReattach() {
  if (!task.value || reattachModalModel.value === null || reattachBusy.value || !reattachPendingCount.value) return;
  const modelIndex = reattachModalModel.value;
  const taskId = task.value.task_id;
  const model = task.value.models[modelIndex];
  const controller = new AbortController();
  reattachAbort = controller;
  reattachBusy.value = true;
  reattachPhase.value = 'precheck';
  reattachLoaded.value = 0;
  reattachTotal.value = null;
  reattachError.value = '';
  try {
    const uploadEntries = Object.entries(reattachUploadFiles.value)
      .map(([lvl, file]) => ({ level: Number(lvl), file }))
      .sort((a, b) => a.level - b.level);

    // Client-side fast pre-check before uploading gigabytes of data
    for (const { level, file } of uploadEntries) {
      if (controller.signal.aborted) return;
      const lod = model.lods[level];
      const expectedBytes = lod.source_bytes ?? (!model.source_geography ? lod.bytes : undefined);
      if (expectedBytes && file.size !== expectedBytes) {
        throw new Error(
          `传前预拦截：LOD ${level} 文件大小不符（期望 ${formatStorageBytes(expectedBytes)}，所选 ${file.name} 为 ${formatStorageBytes(file.size)}），未开始上传`,
        );
      }
      const header = await readPlyHeader(file);
      if (controller.signal.aborted) return;
      if (header.error) {
        throw new Error(`传前预拦截：LOD ${level} 文件头无效（${header.error}），未开始上传`);
      }
      if (lod.count > 0 && header.count !== lod.count) {
        throw new Error(
          `传前预拦截：LOD ${level} 高斯点数不符（期望 ${lod.count.toLocaleString()}，所选 ${file.name} 为 ${header.count.toLocaleString()}），未开始上传`,
        );
      }
    }

    let updated = task.value;
    const hostEntries = Object.entries(reattachHostFiles.value)
      .map(([lvl, file]) => ({ level: Number(lvl), root_id: file.root_id, relative_path: file.relative_path }))
      .sort((a, b) => a.level - b.level);
    if (hostEntries.length) {
      reattachPhase.value = 'processing';
      updated = await reattachMergeModelFromHost(taskId, modelIndex, hostEntries, controller.signal);
    }
    if (uploadEntries.length) {
      reattachPhase.value = 'uploading';
      updated = await reattachMergeModelFromUpload(
        taskId,
        modelIndex,
        uploadEntries.map(e => e.level),
        uploadEntries.map(e => e.file),
        progress => {
          if (controller.signal.aborted) return;
          if (progress.phase === 'upload') {
            reattachPhase.value = 'uploading';
            reattachLoaded.value = progress.loaded;
            reattachTotal.value = progress.total;
          } else {
            reattachPhase.value = 'processing';
          }
        },
        controller.signal,
      );
    }
    if (controller.signal.aborted) return;
    task.value = updated;
    reattachModalModel.value = null;
    reattachHostFiles.value = {};
    reattachUploadFiles.value = {};
    message.value = `模型 ${modelIndex + 1} 源模型已校验并重新挂载`;
  } catch (error) {
    if (controller.signal.aborted || (error instanceof DOMException && error.name === 'AbortError')) return;
    reattachError.value = error instanceof Error ? error.message : String(error);
  } finally {
    if (reattachAbort === controller) {
      reattachAbort = null;
      reattachBusy.value = false;
      reattachPhase.value = 'idle';
      reattachLoaded.value = 0;
      reattachTotal.value = null;
    }
  }
}
const headers = ref<PlyHeader[][]>([[], []]);
const coordinates = ref<ModelCoordinates[]>([
  { epsg: '', offset: ['', '', ''], confirmed: false },
  { epsg: '', offset: ['', '', ''], confirmed: false },
]);
const targetModel = ref(0);
const approved = ref<Record<number, string>>({});
const coordinateProjected = ref<(number[] | null)[]>([null, null]);
const coordinatePreviewError = ref<string[]>(['', '']);
let coordinatePreviewTimer: ReturnType<typeof setTimeout> | undefined;
let coordinatePreviewVersion = 0;
function coordinateComplete(item: ModelCoordinates): boolean {
  return /^\d{1,6}$/.test(item.epsg) && Number(item.epsg) > 0 &&
    item.offset.every(value => value.trim() !== '' && Number.isFinite(Number(value)));
}
function mismatch(index: number) {
  const target = coordinates.value[targetModel.value];
  const source = coordinates.value[index];
  return target && coordinateComplete(target) && coordinateComplete(source) && source.epsg !== target.epsg;
}
function approvalKey(index: number) {
  return JSON.stringify([targetModel.value, coordinates.value[targetModel.value], coordinates.value[index]]);
}
const previewRetry = ref(0);
watch([coordinates, targetModel, previewRetry], () => {
  const version = ++coordinatePreviewVersion;
  if (coordinatePreviewTimer) clearTimeout(coordinatePreviewTimer);
  coordinateProjected.value = coordinates.value.map(() => null);
  coordinatePreviewError.value = coordinates.value.map(() => '');
  coordinatePreviewTimer = setTimeout(async () => {
    await Promise.all(coordinates.value.map(async (item, index) => {
      if (!coordinateComplete(item)) return;
      try {
        const result = await previewMergeCoordinates(item.epsg, item.offset, mismatch(index) ? coordinates.value[targetModel.value].epsg : item.epsg);
        if (version === coordinatePreviewVersion) coordinateProjected.value[index] = result;
      } catch (error) {
        if (version === coordinatePreviewVersion) coordinatePreviewError.value[index] =
          error instanceof Error ? error.message : '坐标换算失败，请检查 EPSG 与投影坐标';
      }
    }));
  }, 300);
}, { deep: true });

const task = ref<MergeTask | null>(null);
const sceneViewport = ref<InstanceType<typeof MergeViewport> | null>(null);
const history = ref<MergeTask[]>([]);
const samples = ref<number[][][]>([]);
const mergedSamples = ref<number[][][]>([]);
const regions = ref<Region[]>([]);
const persistedRegions = ref<Region[]>([]);
const boundaryDirty = computed(() => JSON.stringify(regions.value) !== JSON.stringify(persistedRegions.value));
const previewTrimmed = ref<boolean[]>([]);
const gaussianLoading = ref<boolean[]>([]);
const corrections = ref<number[][]>([]);
const rotations = ref<number[][]>([]);
const registrationMatrices = ref<(number[][] | null)[]>([]);
const registrationDrafts = ref<string[]>([]);
const registrationErrors = ref<string[]>([]);
const modelSettings = ref<MergeModelSetting[]>([]);
const unitsConfirmed = computed(() => modelSettings.value.length > 0 && modelSettings.value.every(item =>
  item.confirmed && typeof item.scale === 'number' && Number.isFinite(item.scale) && item.scale > 0));
const operationHint = computed(() => {
  if (mergedPreview.value) return '';
  if (drawingMode.value) return '逐点绘制边界；靠近其他边界的端点、中点或边线可吸附。点击起点或按 Enter 闭合。';
  if (editingRegion.value && activeRegion.value !== null)
    return '拖动顶点调整边界，点击边线插入顶点；选中顶点后点击「−」或按 Delete 删除。Ctrl+Z／Ctrl+Y 仅撤销恢复当前边界的顶点操作。';
  if (selectedModel.value >= 0 && selectedModel.value !== targetModel.value)
    return '拖动场景手柄移动或旋转当前模型；切换模型时自动保存校正，按 Esc 退出选中。';
  const loadingModel = gaussianLoading.value.findIndex(Boolean);
  if (loadingModel >= 0) return `模型 ${loadingModel + 1} 的 Gaussian LOD 正在加载；点云会保留到加载完成。`;
  return '';
});
const drawing = ref<[number, number][]>([]);
const leftPanel = ref<'models' | 'merge' | null>('models');
const propertyPanelOpen = ref(false);
const rightPanel = ref<'regions' | 'settings' | null>(null);
const previewMenu = ref<HTMLDetailsElement>();
const sourceRootsOpen = ref(false);
const initialPerfBudget = getGlobalSplatBudget();
const perfBudgetMillion = ref(initialPerfBudget.budgetMillion);
const perfMaxMillion = ref(initialPerfBudget.maxMillion);
const perfHwInfo = ref<GlobalHardwareBudgetInfo>();
let unsubPerfBudget: (() => void) | undefined;

function commitPerfMaxMillion() {
  const safe = Math.round(Math.max(300, Math.min(6000, Number(perfMaxMillion.value) || 2000)));
  perfMaxMillion.value = safe;
  const isCustom = perfHwInfo.value ? safe !== perfHwInfo.value.recommendedMaxMillion : true;
  setGlobalSplatBudget(Math.min(perfBudgetMillion.value, safe), safe, isCustom);
}
function resetPerfMaxToHardware() {
  const hw = perfHwInfo.value ?? detectGlobalHardwareBudgetLimit();
  perfHwInfo.value = hw;
  perfMaxMillion.value = hw.recommendedMaxMillion;
  setGlobalSplatBudget(Math.min(perfBudgetMillion.value, hw.recommendedMaxMillion), hw.recommendedMaxMillion, false);
}
function openLeftPanel(panel: 'models' | 'merge') {
  if (leftPanel.value === panel) {
    leftPanel.value = null;
    return;
  }
  if (typeof window !== 'undefined' && window.innerWidth <= 900) {
    closeRightPanel();
  }
  leftPanel.value = panel;
}
function closeRightPanel() {
  if (rightPanel.value === 'regions') {
    editingRegion.value = false;
    selectedVertex.value = null;
  }
  rightPanel.value = null;
}
function openRightPanel(panel: 'regions' | 'settings') {
  if (rightPanel.value === panel) {
    closeRightPanel();
    return;
  }
  if (rightPanel.value === 'regions') {
    editingRegion.value = false;
    selectedVertex.value = null;
  }
  if (panel === 'settings' && !perfHwInfo.value) {
    perfHwInfo.value = detectGlobalHardwareBudgetLimit();
  }
  if (typeof window !== 'undefined' && window.innerWidth <= 900) {
    leftPanel.value = null;
  }
  rightPanel.value = panel;
}
function onPreviewMenuEsc(event: KeyboardEvent) {
  event.stopPropagation();
  if (previewMenu.value) previewMenu.value.open = false;
}
function onProjectionChange(event: Event, fitFn: () => void, isometricFn: () => void, perspectiveFn: () => void) {
  const mode = (event.target as HTMLSelectElement).value;
  if (mode === '2d') fitFn();
  else if (mode === '2.5d') isometricFn();
  else perspectiveFn();
}
function modelSourceName(model: MergeTask['models'][number]): string {
  return model.lods[0]?.name ?? '';
}
const mergeStatusActive = computed(() =>
  Boolean(task.value && (['queued', 'running', 'cancelling'].includes(task.value.merge_status) ||
    ['queued', 'running'].includes(task.value.cache_status))),
);
const previewActive = computed(() => mergedPreview.value || allTrimmed.value || previewTrimmed.value.some(Boolean));
const regionPanel = computed({
  get: () => rightPanel.value === 'regions',
  set: (open: boolean) => {
    if (open) {
      if (rightPanel.value !== 'regions') openRightPanel('regions');
    } else if (rightPanel.value === 'regions') {
      closeRightPanel();
    }
  },
});
const activeRegion = ref<number | null>(null);
const editingRegion = ref(false);
const busy = ref(false);
const message = ref('');
const createPhase = ref<'idle' | 'preparing' | 'uploading' | 'processing' | 'loading' | 'error'>('idle');
const uploadLoaded = ref(0);
const uploadTotal = ref<number | null>(null);
const createError = ref('');
const previewLoading = ref(false);
const uploadPercent = computed(() => uploadTotal.value ? Math.min(100, Math.floor(uploadLoaded.value / uploadTotal.value * 100)) : null);
function uploadSize(bytes: number): string {
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}
const createStatus = computed(() => {
  if (createPhase.value === 'preparing') return '正在准备上传请求…';
  if (createPhase.value === 'uploading') return `正在上传文件：${uploadSize(uploadLoaded.value)}${uploadTotal.value
    ? `／${uploadSize(uploadTotal.value)}（${uploadPercent.value}%）` : ''}`;
  if (createPhase.value === 'processing') return '文件已上传，服务端正在保存、校验 PLY 并创建任务…';
  if (createPhase.value === 'loading') return '任务已创建，正在加载三维场景…';
  return '';
});
type DownloadState = { key: string; phase: 'preparing' | 'downloading' | 'saving' | 'complete' | 'error';
  received: number; total: number | null; error?: string };
const downloadState = ref<DownloadState | null>(null);
const submittingOperation = ref<'merge' | 'generate' | null>(null);
const mergeActive = computed(() => submittingOperation.value === 'merge' ||
  !!task.value && ['queued', 'running', 'cancelling'].includes(task.value.merge_status));
const mergePercent = computed(() => {
  if (!task.value || !['running', 'cancelling', 'ready'].includes(task.value.merge_status)) return null;
  const levels = task.value.selected_levels ?? selectedLevels.value;
  if (!levels.length) return null;
  let processed = 0, total = 0;
  for (const level of levels) {
    const count = task.value.models.reduce((sum, model) => sum + (model.lods[level]?.count ?? 0), 0);
    if (!count) return null;
    const progress = task.value.level_progress?.[level];
    const levelTotal = progress?.total && progress.total > 0 ? progress.total : count * 2;
    total += levelTotal;
    processed += progress?.status === 'ready' || task.value.merge_status === 'ready' ? levelTotal
      : Math.min(levelTotal, Math.max(0, progress?.processed ?? 0));
  }
  return total ? Math.min(100, Math.floor(processed / total * 100)) : null;
});
const downloadKey = (kind: 'ply' | 'streamed', level?: number) => `${kind}:${level ?? 'zip'}`;
function downloadPercent(state: DownloadState): number | null {
  return state.total ? Math.min(100, Math.floor(state.received / state.total * 100)) : null;
}
function downloadText(state: DownloadState): string {
  if (state.phase === 'preparing') return '请选择保存位置…';
  if (state.phase === 'saving') return '数据已接收，正在保存文件…';
  if (state.phase === 'complete') return `下载完成：${uploadSize(state.received)}`;
  if (state.phase === 'error') return state.error || '下载失败';
  const percent = downloadPercent(state);
  return `已下载 ${uploadSize(state.received)}${state.total ? `／${uploadSize(state.total)}（${percent}%）` : '（总大小未知）'}`;
}
const mergedPreview = ref(false);
const mergedSource = ref<'ply' | 'streamed'>('ply');
const mergedDisplay = ref<'points' | 'gaussian'>('points');
const previewLevel = ref(0);
const modelDisplays = ref<('points' | 'gaussian')[]>([]);
const gaussianLevels = ref<number[]>([]);
const drawingMode = ref(false);
const selectedModel = ref(-1);
const visibleModels = ref<boolean[]>([]);
const selectedVertex = ref<number | null>(null);
const selectedLevels = ref<number[]>([]);
const outputShDegree = ref<number>(0);
const originMode = ref<'projected' | 'wgs84'>('projected');
const originEpsg = ref('');
const originProjected = ref<string[]>(['', '', '']);
const originWgs84 = ref<string[]>(['', '', '']);
const originPoint = ref<number[] | null>(null);
const referenceOrigin = computed(() => {
  const target = task.value?.models[targetModel.value];
  const rawEpsg = String(originEpsg.value || target?.epsg || '').trim().replace(/^EPSG:/i, '');
  const epsg = Number(rawEpsg);
  const rawOffset = originPoint.value?.length === 3
    ? originPoint.value
    : originProjected.value.every(value => value.trim() !== '')
      ? originProjected.value
      : target?.offset;
  if (!Number.isInteger(epsg) || epsg <= 0 || !rawOffset || rawOffset.length !== 3) return undefined;
  const offset = rawOffset.map(Number);
  if (!offset.every(Number.isFinite)) return undefined;
  return { epsg, offset: [offset[0], offset[1], offset[2]] as [number, number, number] };
});
const vertexMode = ref<'scene' | 'projected' | 'wgs84'>('scene');
const vertexInputs = ref<[string, string][]>([]);
const vertexInputError = ref('');
const vertexConverting = ref(false);
let vertexInputVersion = 0;
const undoVertices: [number, number][][] = [];
const redoVertices: [number, number][][] = [];
let vertexDragChanged = false;
let correctionsDirty = false;
let savePromise: Promise<void> | null = null;
let saveQueued = false;
let timer: ReturnType<typeof setInterval> | undefined;
let messageTimer: ReturnType<typeof setTimeout> | undefined;
watch(message, value => {
  if (messageTimer) clearTimeout(messageTimer);
  if (value) messageTimer = setTimeout(() => { message.value = ''; }, value.includes('Error') || value.includes('失败') ? 10000 : 5000);
});
async function refreshOrigin() {
  if (!task.value) return;
  const origin = await loadMergeOrigin(task.value.task_id);
  originEpsg.value = origin.epsg;
  originPoint.value = origin.projected;
  originProjected.value = origin.projected?.map(value => value.toFixed(4)) ?? ['', '', ''];
  originWgs84.value = origin.wgs84?.map((value, index) => value.toFixed(index === 2 ? 4 : 10)) ?? ['', '', ''];
}
watch([activeRegion, vertexMode, regions, originEpsg, originPoint], async () => {
  const version = ++vertexInputVersion;
  const polygon = activeRegion.value === null ? null : regions.value[activeRegion.value]?.polygon;
  vertexInputError.value = '';
  vertexConverting.value = false;
  if (!polygon) { vertexInputs.value = []; return; }
  if (vertexMode.value === 'scene') {
    vertexInputs.value = polygon.map(point => [String(point[0]), String(point[1])]); return;
  }
  if (!originPoint.value || !originEpsg.value) {
    vertexInputs.value = []; vertexInputError.value = '请先设置目标模型的投影坐标原点'; return;
  }
  const projected = polygon.map(point => [point[0] + originPoint.value![0], point[1] + originPoint.value![1]] as [number, number]);
  try {
    if (vertexMode.value === 'wgs84') { vertexInputs.value = []; vertexConverting.value = true; }
    const values = vertexMode.value === 'projected' ? projected :
      await convertMergeCoordinates(originEpsg.value, 'projected', projected);
    if (version === vertexInputVersion) vertexInputs.value = values.map(point =>
      [point[0].toFixed(vertexMode.value === 'wgs84' ? 10 : 4), point[1].toFixed(vertexMode.value === 'wgs84' ? 10 : 4)]);
  } catch (error) { if (version === vertexInputVersion) vertexInputError.value = String(error); }
  finally { if (version === vertexInputVersion) vertexConverting.value = false; }
}, { deep: true, immediate: true });
async function applyVertexInput(index: number) {
  const raw = vertexInputs.value[index];
  const region = activeRegion.value === null ? null : regions.value[activeRegion.value];
  if (!raw || !region?.polygon[index]) return;
  const values = raw.map(value => value.trim() === '' ? NaN : Number(value)) as [number, number];
  if (values.some(value => !Number.isFinite(value))) { vertexInputError.value = '请输入完整、有效的坐标'; return; }
  try {
    let scene = values;
    if (vertexMode.value !== 'scene') {
      if (!originPoint.value || !originEpsg.value) throw new Error('请先设置目标模型的投影坐标原点');
      const projected = vertexMode.value === 'projected' ? values :
        (await convertMergeCoordinates(originEpsg.value, 'wgs84', [values]))[0];
      if (!projected) throw new Error('坐标转换失败');
      scene = [projected[0] - originPoint.value[0], projected[1] - originPoint.value[1]];
    }
    if (scene.some(value => !Number.isFinite(value))) throw new Error('坐标转换结果无效');
    if (scene[0] !== region.polygon[index][0] || scene[1] !== region.polygon[index][1]) {
      snapshotVertices(); region.polygon[index] = scene;
    }
    vertexInputError.value = '';
  } catch (error) { vertexInputError.value = String(error); }
}
async function applyOrigin() {
  if (!task.value) return;
  const values = (originMode.value === 'projected' ? originProjected.value : originWgs84.value).map(Number);
  const raw = originMode.value === 'projected' ? originProjected.value : originWgs84.value;
  if (raw.some(value => !value.trim()) || values.some(value => !Number.isFinite(value))) {
    message.value = '坐标输入无效'; return;
  }
  try {
    await saveMergeOrigin(task.value.task_id, originEpsg.value, originMode.value, values);
    task.value = await loadMerge(task.value.task_id);
    await refreshOrigin();
    mergedPreview.value = false;
    message.value = '目标地理锚点已更新，模型相对位置未改变';
  } catch (error) { message.value = String(error); }
}
async function resetOrigin() {
  if (!task.value || busy.value) return;
  busy.value = true;
  try {
    await resetMergeOrigin(task.value.task_id);
    task.value = await loadMerge(task.value.task_id);
    await refreshOrigin();
    mergedPreview.value = false;
    message.value = '目标坐标已恢复为模型初始坐标';
  } catch (error) { message.value = String(error); }
  finally { busy.value = false; }
}
function onDrawingKey(event: KeyboardEvent) {
  if (event.target instanceof HTMLInputElement || event.target instanceof HTMLSelectElement ||
      event.target instanceof HTMLTextAreaElement) return;
  if (event.key === 'Escape') { selectedModel.value = -1; return; }
  if (event.key === 'Enter' && drawingMode.value && drawing.value.length >= 3) {
    event.preventDefault(); finishPolygon(); return;
  }
  if ((event.ctrlKey || event.metaKey) && (drawingMode.value || editingRegion.value)) {
    if (event.key.toLowerCase() === 'z' || event.key.toLowerCase() === 'y') {
      event.preventDefault(); restoreVertices(event.key.toLowerCase() === 'y' || event.shiftKey); return;
    }
  }
  if (event.key === 'Delete' && editingRegion.value && selectedVertex.value !== null) {
    event.preventDefault(); deleteVertex(selectedVertex.value);
  }
}
function currentVertices(): [number, number][] | null {
  return drawingMode.value ? drawing.value : editingRegion.value && activeRegion.value !== null
    ? regions.value[activeRegion.value]?.polygon ?? null : null;
}
function snapshotVertices() {
  const vertices = currentVertices();
  if (!vertices) return;
  undoVertices.push(vertices.map(point => [...point] as [number, number]));
  if (undoVertices.length > 100) undoVertices.shift();
  redoVertices.length = 0;
}
function restoreVertices(redo: boolean) {
  const stack = redo ? redoVertices : undoVertices;
  const previous = stack.pop();
  const current = currentVertices();
  if (!previous || !current) return;
  (redo ? undoVertices : redoVertices).push(current.map(point => [...point] as [number, number]));
  if (drawingMode.value) drawing.value = previous;
  else if (activeRegion.value !== null) regions.value[activeRegion.value].polygon = previous;
  selectedVertex.value = null;
}
function insertVertex(index: number, point: [number, number]) {
  const vertices = currentVertices();
  if (!vertices) return;
  snapshotVertices(); vertices.splice(index, 0, point);
  selectedVertex.value = index;
}
function deleteVertex(index: number) {
  const vertices = currentVertices();
  if (!vertices || vertices.length <= 3) return;
  snapshotVertices(); vertices.splice(index, 1);
  selectedVertex.value = null;
}
const colors = MERGE_MODEL_COLORS;
function statusLabel(status: string | undefined): string {
  return ({ editing: '待合并', queued: '排队中', running: '处理中', cancelling: '正在终止', cancelled: '已终止', ready: '已完成', failed: '失败',
    not_selected: '未选择', not_requested: '未生成' } as Record<string, string>)[status ?? ''] ?? '未执行';
}
const canGenerate = computed(() => {
  const levels = task.value?.merged_lods?.map(item => item.level) ?? [];
  return task.value?.merge_status === 'ready' && levels.length > 0 &&
    levels.every((level, index) => index === 0 || level === levels[index - 1] + 1);
});
const allModelsLinked = computed(() =>
  inputs.value.length >= 2 &&
  inputs.value.every((list, idx) => list.length === 0 && (hostInputs.value[idx]?.length ?? 0) > 0),
);
const preflightError = computed(() => {
  const counts = inputs.value.map((files, index) =>
    hostInputs.value[index]?.length ? hostInputs.value[index].length : files.length,
  );
  const anyLinked = inputs.value.some((_, idx) => (hostInputs.value[idx]?.length ?? 0) > 0);
  const anyUpload = inputs.value.some((files) => files.length > 0);
  if (anyLinked && anyUpload) return '请统一使用「从数据目录选择」或「上传文件」方式提供各模型';
  if (counts.every(count => count === 0))
    return '请为每个模型选择数量相同的 LOD PLY，并等待坐标预读完成';
  const emptyModels = counts.map((count, index) => (count === 0 ? `模型 ${index + 1}` : '')).filter(Boolean);
  if (emptyModels.length) return `以下模型未选择文件：${emptyModels.join('、')}`;
  const mismatchModels = counts
    .map((count, index) => (count !== counts[0] ? `模型 ${index + 1}（${count} 层）` : ''))
    .filter(Boolean);
  if (mismatchModels.length) return `LOD 数量与模型 1（${counts[0]} 层）不一致：${mismatchModels.join('、')}`;
  const readingModels = counts
    .map((count, index) => (headers.value[index]?.length !== count ? `模型 ${index + 1}` : ''))
    .filter(Boolean);
  if (readingModels.length) return `正在预读坐标：${readingModels.join('、')}`;
  const all = headers.value.flat();
  if (all.some(header => header.error)) return '请检查标出的 PLY 文件头问题';
  if (coordinates.value.some(item => (item.epsg !== '' || item.offset.some(value => value !== '')) && !coordinateComplete(item)))
    return '模型原点须填写有效 EPSG 和完整 XYZ；未知时全部留空';
  if (coordinatePreviewError.value.some(Boolean)) return '请检查模型原点的 EPSG 与投影坐标';
  if (coordinates.value.some((item, index) => coordinateComplete(item) && !coordinateProjected.value[index]))
    return '正在转换模型原点坐标';
  const known = coordinates.value.filter(coordinateComplete).map(item => item.epsg);
  if (new Set(known).size > 1 && !coordinateComplete(coordinates.value[targetModel.value])) return '请先填写目标模型的 EPSG 和原点';
  if (coordinates.value.some((_, index) => mismatch(index) && approved.value[index] !== approvalKey(index)))
    return '请确认不同 EPSG 的模型自动转换到目标坐标系';
  return '';
});
function displayOffset(offset: number[] | null): string {
  return offset?.map(value => value.toFixed(4)).join('／') ?? '未知（相对局部坐标）';
}
function normalizeRegion(region: Region | LegacyRegion, modelCount: number): Region {
  if (region.kind === 'per_model') return region;
  const actions: RegionAction[] = Array(modelCount).fill('none');
  if (region.kind === 'remove') actions[region.model] = 'remove_inside';
  else if (region.kind === 'keep') actions.forEach((_, index) => {
    if (index !== region.model) actions[index] = 'remove_inside';
  });
  else if ('models' in region && region.kind === 'clip') region.models.forEach(model => {
    actions[model] = region.side === 'inside' ? 'remove_outside' : 'remove_inside';
  });
  else if ('models' in region) actions.forEach((_, model) => {
    if (!region.models.includes(model))
      actions[model] = region.side === 'inside' ? 'remove_inside' : 'remove_outside';
  });
  return { kind: 'per_model', actions, polygon: region.polygon };
}
function cloneRegion(region: Region): Region {
  return { kind: 'per_model', actions: [...region.actions],
    polygon: region.polygon.map(point => [...point] as [number, number]) };
}
function cancelBoundaryChanges() {
  regions.value = persistedRegions.value.map(cloneRegion);
  drawing.value = [];
  drawingMode.value = false;
  activeRegion.value = null;
  editingRegion.value = false;
  selectedVertex.value = null;
  vertexDragChanged = false;
  undoVertices.length = 0;
  redoVertices.length = 0;
}
function relativeOffset(index: number): string {
  if (!task.value) return '';
  if (registrationMatrices.value[index]) return '已由配准矩阵替代';
  const source = task.value.models[index].offset;
  const origin = task.value.models[targetModel.value].offset;
  return source && origin ? source.map((value, axis) => (value - origin[axis]).toFixed(4)).join('／') : '未知，使用三维手柄匹配';
}
function matrixText(matrix: number[][] | null): string {
  return matrix?.map(row => row.join(' ')).join('\n') ?? '';
}
async function applyRegistrationMatrix(index: number) {
  if (!task.value || index === targetModel.value || busy.value) return;
  try {
    const matrix = registrationDrafts.value[index].trim()
      ? parseRegistrationMatrix(registrationDrafts.value[index]) : null;
    const firstApplication = matrix !== null && registrationMatrices.value[index] === null;
    const previousCorrection = [...corrections.value[index]];
    const previousRotation = [...rotations.value[index]];
    registrationErrors.value[index] = '';
    registrationMatrices.value[index] = matrix;
    if (firstApplication) {
      corrections.value[index] = [0, 0, 0];
      rotations.value[index] = [1, 0, 0, 0];
    }
    await save();
    if (JSON.stringify(task.value.models[index].registration_matrix ?? null) !== JSON.stringify(matrix)) {
      registrationMatrices.value[index] = task.value.models[index].registration_matrix ?? null;
      corrections.value[index] = previousCorrection;
      rotations.value[index] = previousRotation;
      registrationErrors.value[index] = '矩阵未保存，请检查上方错误提示';
    } else if (firstApplication) message.value = '配准矩阵已应用；旧手柄位移和旋转已重置';
  } catch (error) { registrationErrors.value[index] = error instanceof Error ? error.message : String(error); }
}
function changeTargetModel() {
  if (!task.value) return;
  if (registrationMatrices.value.some(Boolean) && targetModel.value !== (task.value.target_model ?? 0)) {
    targetModel.value = task.value.target_model ?? 0;
    message.value = '切换合并目标前，请先清除待合入模型的配准矩阵';
    return;
  }
  void save();
}
const gaussianUrls = computed(() => !task.value ? [] : mergedPreview.value
  ? [mergedSource.value === 'streamed' ? task.value.cache_url ?? '' : mergedLodUrl(task.value.task_id, previewLevel.value)]
  : task.value.models.map((_, index) => mergeLodUrl(task.value!.task_id, gaussianLevels.value[index] ?? 0, index)));
const gaussianFilenames = computed(() => mergedPreview.value && mergedSource.value === 'streamed'
  ? ['lod-meta.json'] : gaussianUrls.value.map((_, index) => `model-${index}.ply`));
function insidePolygon(polygon: [number, number][], x: number, y: number): boolean {
  let inside = false;
  let previous = polygon[polygon.length - 1];
  for (const current of polygon) {
    const [x1, y1] = previous, [x2, y2] = current;
    const cross = (x - x1) * (y2 - y1) - (y - y1) * (x2 - x1);
    if (Math.abs(cross) <= 1e-9 && Math.min(x1, x2) - 1e-9 <= x && x <= Math.max(x1, x2) + 1e-9 &&
        Math.min(y1, y2) - 1e-9 <= y && y <= Math.max(y1, y2) + 1e-9) return true;
    if ((y1 > y) !== (y2 > y) && x < (x2 - x1) * (y - y1) / (y2 - y1) + x1) inside = !inside;
    previous = current;
  }
  return inside;
}
function keepPreviewPoint(point: number[], model: number): boolean {
  for (const region of regions.value) {
    const action = region.actions[model];
    if (action === 'none') continue;
    const inside = insidePolygon(region.polygon, point[0], point[1]);
    if ((action === 'remove_inside' && inside) || (action === 'remove_outside' && !inside)) return false;
  }
  return true;
}
const sceneSamples = computed(() => mergedPreview.value ? mergedSamples.value :
  samples.value.map((points, index) => previewTrimmed.value[index]
    ? points.filter(point => keepPreviewPoint(point, index)) : points));
const sceneDisplays = computed(() => mergedPreview.value ? [mergedDisplay.value] : modelDisplays.value);
const sceneTranslations = computed<[number, number, number][]>(() => mergedPreview.value ? [[0, 0, 0]] : modelTranslations.value);
function sceneMatrix(index: number): number[][] | null {
  return registrationMatrices.value[index] ?? null;
}
const sceneRotations = computed(() => mergedPreview.value ? [[1, 0, 0, 0]] :
  rotations.value.map((rotation, index) => multiplyQuaternions(rotation,
    registrationComponents(sceneMatrix(index)).rotation)));
const sceneAxes = computed(() => mergedPreview.value ? [modelSettings.value[targetModel.value]?.axes ?? [1, 2, 3]] :
  modelSettings.value.map(item => item.axes));
const sceneScales = computed(() => mergedPreview.value ? [modelFactor(targetModel.value)] :
  modelSettings.value.map((_, index) => modelFactor(index) *
    registrationComponents(sceneMatrix(index)).scale));
const allTrimmed = computed(() => previewTrimmed.value.length > 0 && previewTrimmed.value.every(Boolean));
function toggleTrimmedAll() { previewTrimmed.value = previewTrimmed.value.map(() => !allTrimmed.value); }
function toggleMergedDisplay() {
  mergedDisplay.value = mergedDisplay.value === 'points' ? 'gaussian' : 'points';
  if (!mergedPreview.value) void showPreview(true);
}
function setGaussianLoading(index: number, loading: boolean) { gaussianLoading.value[index] = loading; }
const unitMeters = { m: 1, cm: 0.01, mm: 0.001 };
function modelFactor(index: number): number {
  const setting = modelSettings.value[index];
  const factor = setting ? unitMeters[setting.unit] * setting.scale : 1;
  return Number.isFinite(factor) && factor > 0 ? factor : 1;
}
function changeModelRule(index: number) {
  modelSettings.value[index].confirmed = true;
  void save();
}
function preventNumberWheel(event: WheelEvent) {
  const input = event.currentTarget as HTMLInputElement;
  if (document.activeElement === input) input.blur();
}
const modelTranslations = computed<[number, number, number][]>(() => {
  if (!task.value) return [];
  const origin = task.value.models[targetModel.value]?.offset;
  return task.value.models.map((model, index) => (modelSettings.value[index]?.axes ?? [1, 2, 3]).map((fileAxis, projected) => {
    const fileIndex = Math.abs(fileAxis) - 1;
    const matrix = sceneMatrix(index);
    const geo = !matrix && origin && model.offset ? model.offset[projected] - origin[projected] : 0;
    const base = rotateVector(rotations.value[index] ?? [1, 0, 0, 0],
      registrationComponents(matrix).translation)[projected];
    return (corrections.value[index]?.[fileIndex] ?? 0) * Math.sign(fileAxis) * modelFactor(index) + geo + base;
  }) as [number, number, number]);
});
function stopDrawing() {
  if (!drawingMode.value && !drawing.value.length) return;
  drawing.value = [];
  drawingMode.value = false;
  undoVertices.length = 0;
  redoVertices.length = 0;
}
function addPoint(point: [number, number]) { snapshotVertices(); drawing.value.push(point); }
function startDrawing() {
  if (drawingMode.value || mergedPreview.value) return;
  sceneViewport.value?.top();
  undoVertices.length = 0; redoVertices.length = 0; selectedVertex.value = null;
  drawing.value = [];
  drawingMode.value = true;
  editingRegion.value = false;
  activeRegion.value = null;
  regionPanel.value = true;
}
function editRegion(index: number) {
  if (editingRegion.value && activeRegion.value === index) {
    undoVertices.length = 0; redoVertices.length = 0; selectedVertex.value = null;
    editingRegion.value = false;
    activeRegion.value = null;
    return;
  }
  sceneViewport.value?.top();
  undoVertices.length = 0; redoVertices.length = 0; selectedVertex.value = null;
  activeRegion.value = index;
  editingRegion.value = true;
  drawing.value = [];
  drawingMode.value = false;
  regionPanel.value = true;
}
function updateVertex(index: number, point: [number, number]) {
  if (activeRegion.value === null) return;
  const region = regions.value[activeRegion.value];
  if (!region || !region.polygon[index] ||
      (region.polygon[index][0] === point[0] && region.polygon[index][1] === point[1])) return;
  if (!vertexDragChanged) { snapshotVertices(); vertexDragChanged = true; }
  region.polygon[index] = point;
}
function endVertexEdit() { vertexDragChanged = false; }
function removeRegion(index: number) {
  regions.value.splice(index, 1);
  if (activeRegion.value === index) { activeRegion.value = null; editingRegion.value = false; }
  else if (activeRegion.value !== null && activeRegion.value > index) activeRegion.value--;
}
function moveModel(model: number, delta: [number, number, number]) {
  if (model === targetModel.value) return;
  correctionsDirty = true;
  modelSettings.value[model].axes.forEach((axis, projected) => {
    corrections.value[model][Math.abs(axis) - 1] += delta[projected] * Math.sign(axis) / modelFactor(model);
  });
}
function resetModelPosition(model: number) {
  if (!task.value || model === targetModel.value || busy.value) return;
  corrections.value[model] = [0, 0, 0];
  rotations.value[model] = [1, 0, 0, 0];
  correctionsDirty = true;
  void save();
}
function rotateVector(rotation: number[], point: number[]): number[] {
  const [w, x, y, z] = rotation;
  const cross = [2 * (y * point[2] - z * point[1]),
    2 * (z * point[0] - x * point[2]), 2 * (x * point[1] - y * point[0])];
  return [point[0] + w * cross[0] + y * cross[2] - z * cross[1],
    point[1] + w * cross[1] + z * cross[0] - x * cross[2],
    point[2] + w * cross[2] + x * cross[1] - y * cross[0]];
}
function rotateModel(model: number, delta: [number, number, number, number], pivot: [number, number, number]) {
  if (model === targetModel.value || !task.value) return;
  correctionsDirty = true;
  const translation = modelTranslations.value[model];
  const rotated = rotateVector(delta, translation.map((value, axis) => value - pivot[axis]))
    .map((value, axis) => value + pivot[axis]);
  const source = task.value.models[model].offset;
  const origin = task.value.models[targetModel.value].offset;
  const [a, b, c, d] = delta;
  const [w, x, y, z] = rotations.value[model];
  const next = [a * w - b * x - c * y - d * z, a * x + b * w + c * z - d * y,
    a * y - b * z + c * w + d * x, a * z + b * y - c * x + d * w];
  const length = Math.hypot(...next);
  rotations.value[model] = next.map(value => value / length);
  const matrix = sceneMatrix(model);
  const base = rotateVector(rotations.value[model], registrationComponents(matrix).translation);
  modelSettings.value[model].axes.forEach((fileAxis, projected) => {
    const geo = !matrix && source && origin ? source[projected] - origin[projected] : 0;
    corrections.value[model][Math.abs(fileAxis) - 1] = (rotated[projected] - geo - base[projected]) * Math.sign(fileAxis) / modelFactor(model);
  });
}
async function selectModelRow(index: number) {
  propertyPanelOpen.value = true;
  await selectModelCard(index);
}
async function selectModelCard(index: number) {
  if (busy.value || (selectedModel.value === index && !mergedPreview.value)) return;
  if (correctionsDirty) await save();
  if (mergedPreview.value) await showPreview(false);
  selectedModel.value = index;
  stopDrawing();
  editingRegion.value = false;
}
function finishPolygon() {
  if (drawing.value.length < 3) { message.value = '至少绘制三个顶点'; return; }
  regions.value.push({ kind: 'per_model', actions: task.value?.models.map(() => 'none') ?? [], polygon: [...drawing.value] });
  activeRegion.value = regions.value.length - 1;
  drawing.value = [];
  drawingMode.value = false;
  editingRegion.value = true;
  undoVertices.length = 0; redoVertices.length = 0;
}
let selectionTokenSeq = 0;
const modelSelectionTokens: number[] = [];
function nextModelSelectionToken(model: number): number {
  const next = ++selectionTokenSeq;
  modelSelectionTokens[model] = next;
  return next;
}
function hasModelSelection(model: number): boolean {
  return (hostInputs.value[model]?.length ?? 0) > 0 || (inputs.value[model]?.length ?? 0) > 0;
}
function clearModelSelection(model: number) {
  if (busy.value) return;
  nextModelSelectionToken(model);
  inputs.value[model] = [];
  hostInputs.value[model] = [];
  headers.value[model] = [];
  coordinates.value[model] = { epsg: '', offset: ['', '', ''], confirmed: false };
  if (model === targetModel.value) approved.value = {};
  else delete approved.value[model];
  coordinateProjected.value[model] = null;
  coordinatePreviewError.value[model] = '';
}
function removeModelSlot(model: number) {
  if (busy.value || inputs.value.length <= 2) return;
  modelSelectionTokens.splice(model, 1);
  inputs.value.splice(model, 1);
  hostInputs.value.splice(model, 1);
  headers.value.splice(model, 1);
  coordinates.value.splice(model, 1);
  coordinateProjected.value.splice(model, 1);
  coordinatePreviewError.value.splice(model, 1);
  if (targetModel.value === model) {
    targetModel.value = Math.min(model, inputs.value.length - 1);
    approved.value = {};
  } else {
    if (targetModel.value > model) targetModel.value -= 1;
    const nextApproved: Record<number, string> = {};
    for (const [key, val] of Object.entries(approved.value)) {
      const idx = Number(key);
      if (idx < model) nextApproved[idx] = val;
      else if (idx > model) nextApproved[idx - 1] = val;
    }
    approved.value = nextApproved;
  }
}
async function choose(model: number, event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? [])
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  input.value = '';
  if (!files.length) return;
  const token = nextModelSelectionToken(model);
  if (model === targetModel.value) approved.value = {};
  else delete approved.value[model];
  hostInputs.value[model] = [];
  inputs.value[model] = files;
  headers.value[model] = [];
  coordinates.value[model] = { epsg: '', offset: ['', '', ''], confirmed: false };
  const values = await Promise.all(files.map(file => readPlyHeader(file).catch(error => ({
    epsg: '', offset: ['', '', ''] as [string, string, string], source: '', count: 0,
    format: '', fields: [], error: String(error),
  }))));
  if (modelSelectionTokens[model] !== token) return;
  headers.value[model] = values;
  if (values[0]) {
    const first = { epsg: values[0].epsg, offset: [...values[0].offset] as [string, string, string], confirmed: false };
    const consistent = coordinateComplete(first) && values.every(header => header.epsg === first.epsg &&
      header.offset.every((value, axis) => Number(value) === Number(first.offset[axis])));
    coordinates.value[model] = consistent ? first : { epsg: '', offset: ['', '', ''], confirmed: false };
  }
}
function move(model: number, index: number, step: number) {
  const files = inputs.value[model];
  [files[index], files[index + step]] = [files[index + step], files[index]];
  const details = headers.value[model];
  if (details.length === files.length)
    [details[index], details[index + step]] = [details[index + step], details[index]];
}
let refreshInFlight = false;
async function refresh(options: { includeHistory?: boolean } = {}) {
  const includeHistory = options.includeHistory ?? true;
  if (refreshInFlight && !includeHistory) return;
  const id = route.params.taskId;
  refreshInFlight = true;
  try {
    if (includeHistory) history.value = await listMerges(workspace.workspaceId);
    if (typeof id !== 'string') { task.value = null; return; }
    const previous = task.value?.task_id;
    const previousMergeStatus = task.value?.merge_status;
    const previousCacheStatus = task.value?.cache_status;
    task.value = await loadMerge(id);
    if (task.value.merge_status !== 'ready' || !task.value.merged_lods?.length) mergedPreview.value = false;
    if (previousMergeStatus && previousMergeStatus !== 'failed' && task.value.merge_status === 'failed')
      message.value = task.value.merge_error || 'PLY 合并失败';
    if (previousCacheStatus && previousCacheStatus !== 'failed' && task.value.cache_status === 'failed')
      message.value = task.value.cache_error || '流式生成失败';
    if (previous !== id) {
      downloadState.value = null;
      samples.value = [];
      persistedRegions.value = task.value.regions.map(region => cloneRegion(normalizeRegion(region, task.value!.models.length)));
      regions.value = persistedRegions.value.map(cloneRegion);
      targetModel.value = task.value.target_model ?? 0;
      selectedModel.value = -1;
      visibleModels.value = task.value.models.map(() => true);
      previewTrimmed.value = task.value.models.map(() => false);
      gaussianLoading.value = task.value.models.map(() => false);
      mergedSamples.value = [];
      mergedPreview.value = false;
      mergedSource.value = 'ply';
      mergedDisplay.value = 'points';
      modelDisplays.value = task.value.models.map(() => 'points');
      gaussianLevels.value = task.value.models.map(model => model.lods.length - 1);
      modelSettings.value = task.value.models.map(model => ({ axes: [...(model.axes ?? task.value!.axes)],
        unit: model.unit ?? 'm', scale: model.scale ?? 1, confirmed: true }));
      corrections.value = task.value.models.map(model => [...model.correction]);
      rotations.value = task.value.models.map(model => [...(model.rotation ?? [1, 0, 0, 0])]);
      registrationMatrices.value = task.value.models.map(model => model.registration_matrix ?? null);
      registrationDrafts.value = registrationMatrices.value.map(matrixText);
      registrationErrors.value = task.value.models.map(() => '');
      selectedLevels.value = task.value.selected_levels ?? task.value.models[0].lods.map((_, level) => level);
      const taskDegrees = taskShDegrees.value;
      outputShDegree.value = typeof task.value.output_sh_degree === 'number'
        ? task.value.output_sh_degree
        : (taskDegrees.length ? taskDegrees[0] : 0);
      await refreshOrigin();
      const loadedPreview = await loadMergePreview(id);
      if (route.params.taskId === id) {
        samples.value = loadedPreview.models;
      }
    }
    if (task.value.merge_status === 'ready' && task.value.merged_lods?.length &&
        (previous !== id || previousMergeStatus !== 'ready' ||
         !task.value.merged_lods.some(item => item.level === previewLevel.value)))
      previewLevel.value = task.value.merged_lods[task.value.merged_lods.length - 1].level;
  } catch (error) { message.value = String(error); }
  finally { refreshInFlight = false; }
}
async function applyHostSelection(model: number, picked: PickedHostFile[]) {
  hostPickerModel.value = null;
  if (!picked.length) return;
  const token = nextModelSelectionToken(model);
  if (model === targetModel.value) approved.value = {};
  else delete approved.value[model];
  inputs.value[model] = [];
  hostInputs.value[model] = picked;
  headers.value[model] = [];
  coordinates.value[model] = { epsg: '', offset: ['', '', ''], confirmed: false };
  const probed: PlyHeader[] = [];
  for (const item of picked) {
    try {
      const info = await probeSourcePlyHeader(item.root_id, item.relative_path);
      probed.push({
        count: info.count,
        format: 'binary_little_endian',
        fields: [],
        shDegree: info.sh_degree,
        source: info.source || '主机直读',
        epsg: info.epsg || '',
        offset: [
          info.offset[0] !== null ? String(info.offset[0]) : '',
          info.offset[1] !== null ? String(info.offset[1]) : '',
          info.offset[2] !== null ? String(info.offset[2]) : '',
        ],
      });
    } catch (err) {
      probed.push({
        count: 0,
        format: 'unknown',
        fields: [],
        source: '读取失败',
        epsg: '',
        offset: ['', '', ''],
        error: err instanceof Error ? err.message : String(err),
      });
    }
  }
  if (modelSelectionTokens[model] !== token) return;
  headers.value[model] = probed;
  if (probed.length) {
    const first = probed[0];
    const consistent = Boolean(first.epsg && first.offset.every(Boolean)) && probed.every((h) => h.epsg === first.epsg && h.offset.every((v, axis) => Number(v) === Number(first.offset[axis])));
    coordinates.value[model] = consistent
      ? { epsg: first.epsg, offset: [...first.offset] as [string, string, string], confirmed: true }
      : { epsg: '', offset: ['', '', ''], confirmed: false };
  }
}

async function create() {
  if (busy.value) return;
  busy.value = true; message.value = ''; createError.value = '';
  createPhase.value = 'preparing'; uploadLoaded.value = 0; uploadTotal.value = null;
  try {
    const coordsPayload = coordinates.value.map((item, index) => ({ ...item, confirmed: coordinateComplete(item),
      convert_to: mismatch(index) && approved.value[index] === approvalKey(index) ? coordinates.value[targetModel.value].epsg : undefined }));
    const created = allModelsLinked.value
      ? await createMergeFromSources({
        workspace: workspace.workspaceId,
        target_model: targetModel.value,
        models: inputs.value.map((_, idx) => {
          const lods = hostInputs.value[idx] ?? [];
          return {
            name: lods[0]?.name,
            lods: lods.map((f) => ({ root_id: f.root_id, relative_path: f.relative_path })),
            coordinates: coordsPayload[idx],
          };
        }),
      })
      : await createMerge(workspace.workspaceId, inputs.value, targetModel.value, coordsPayload, progress => {
        if (progress.phase === 'processing') createPhase.value = 'processing';
        else {
          createPhase.value = 'uploading';
          uploadLoaded.value = progress.loaded;
          uploadTotal.value = progress.total;
        }
      });
    createPhase.value = 'loading';
    await router.push({ name: 'merge-task', params: { taskId: created.task_id } });
    await refresh();
  } catch (error) { createError.value = String(error); createPhase.value = 'error'; }
  finally { busy.value = false; }
}
const addModalOpen = ref(false);
const addModalTargetIndex = ref<number | null>(null);
const addFiles = ref<File[]>([]);
const addHostFiles = ref<PickedHostFile[]>([]);
const addHostPickerOpen = ref(false);
const addProbing = ref(false);
const addHeaders = ref<PlyHeader[]>([]);
const addCoordinate = ref<ModelCoordinates>({ epsg: '', offset: ['', '', ''], confirmed: false });
const addProjected = ref<number[] | null>(null);
const addPreviewError = ref('');
const addApprovedKey = ref('');
const addBusy = ref(false);
const addError = ref('');
const addPhase = ref<'idle' | 'uploading' | 'processing' | 'loading'>('idle');
const addLoaded = ref(0);
const addTotal = ref<number | null>(null);
const addUsingHost = computed(() => addHostFiles.value.length > 0);
const addSelectedCount = computed(() => addUsingHost.value ? addHostFiles.value.length : addFiles.value.length);
const addTargetEpsg = computed(() => {
  const target = task.value?.models[targetModel.value];
  return String(originEpsg.value || target?.epsg || '').trim().replace(/^EPSG:/i, '');
});
const addMismatch = computed(() => Boolean(addModalTargetIndex.value !== targetModel.value
  && addTargetEpsg.value && coordinateComplete(addCoordinate.value)
  && addCoordinate.value.epsg.trim() !== addTargetEpsg.value));
const addCurrentApprovalKey = computed(() => JSON.stringify([addTargetEpsg.value, addCoordinate.value]));
watch([addCoordinate, addTargetEpsg, addModalOpen], async () => {
  addProjected.value = null;
  addPreviewError.value = '';
  if (!addModalOpen.value || !addMismatch.value) return;
  try {
    addProjected.value = await previewMergeCoordinates(addCoordinate.value.epsg.trim(), addCoordinate.value.offset, addTargetEpsg.value);
  } catch (error) {
    addPreviewError.value = error instanceof Error ? error.message : '坐标换算失败，请检查 EPSG 与投影坐标';
  }
}, { deep: true });
function resetAddModalState() {
  addFiles.value = [];
  addHostFiles.value = [];
  addHostPickerOpen.value = false;
  addProbing.value = false;
  addHeaders.value = [];
  addCoordinate.value = { epsg: '', offset: ['', '', ''], confirmed: false };
  addProjected.value = null;
  addPreviewError.value = '';
  addApprovedKey.value = '';
  addError.value = '';
  addPhase.value = 'idle';
  addLoaded.value = 0;
  addTotal.value = null;
}
function openAddModelModal() {
  resetAddModalState();
  addModalTargetIndex.value = null;
  addModalOpen.value = true;
}
function openReplaceModelModal(index: number) {
  resetAddModalState();
  addModalTargetIndex.value = index;
  addModalOpen.value = true;
}
async function selectAddModelFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  const selected = Array.from(input.files ?? []).sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  input.value = '';
  addHostFiles.value = [];
  addFiles.value = selected;
  addError.value = '';
  addHeaders.value = await Promise.all(selected.map(file => readPlyHeader(file)));
  const first = addHeaders.value[0];
  const parsedOffset = first?.offset.map(value => value === null ? '' : String(value));
  addCoordinate.value = {
    epsg: first?.epsg ?? '',
    offset: parsedOffset?.length === 3 ? [parsedOffset[0], parsedOffset[1], parsedOffset[2]] : ['', '', ''],
    confirmed: false,
  };
  addApprovedKey.value = '';
}
async function applyAddHostSelection(picked: PickedHostFile[]) {
  addHostPickerOpen.value = false;
  addFiles.value = [];
  addHostFiles.value = picked;
  addError.value = '';
  addHeaders.value = [];
  addApprovedKey.value = '';
  if (!picked.length) {
    addCoordinate.value = { epsg: '', offset: ['', '', ''], confirmed: false };
    return;
  }
  addProbing.value = true;
  try {
    const probed: PlyHeader[] = [];
    for (const item of picked) {
      try {
        const info = await probeSourcePlyHeader(item.root_id, item.relative_path);
        probed.push({
          count: info.count,
          format: 'binary_little_endian',
          fields: [],
          shDegree: info.sh_degree,
          source: info.source || '主机直读',
          epsg: info.epsg || '',
          offset: [
            info.offset[0] !== null ? String(info.offset[0]) : '',
            info.offset[1] !== null ? String(info.offset[1]) : '',
            info.offset[2] !== null ? String(info.offset[2]) : '',
          ],
        });
      } catch (err) {
        probed.push({
          count: 0,
          format: 'unknown',
          fields: [],
          source: '读取失败',
          epsg: '',
          offset: ['', '', ''],
          error: err instanceof Error ? err.message : String(err),
        });
      }
    }
    addHeaders.value = probed;
    const first = probed[0];
    addCoordinate.value = {
      epsg: first?.epsg ?? '',
      offset: first?.offset.length === 3 ? [first.offset[0], first.offset[1], first.offset[2]] : ['', '', ''],
      confirmed: false,
    };
  } finally {
    addProbing.value = false;
  }
}
function moveAddModelFile(index: number, delta: number) {
  const list = addUsingHost.value ? addHostFiles.value : addFiles.value;
  const next = index + delta;
  if (next < 0 || next >= list.length) return;
  [list[index], list[next]] = [list[next], list[index]];
  if (addHeaders.value.length === list.length)
    [addHeaders.value[index], addHeaders.value[next]] = [addHeaders.value[next], addHeaders.value[index]];
}
const taskLevelCount = computed(() => task.value?.models[0]?.lods.length ?? 1);
const createShNotice = computed(() => {
  const degrees = new Set<number>();
  for (const modelHeaders of headers.value) {
    for (const h of modelHeaders) {
      if (typeof h?.shDegree === 'number' && !h.error) degrees.add(h.shDegree);
    }
  }
  if (degrees.size <= 1) return '';
  const sorted = [...degrees].sort((a, b) => a - b);
  const minDegree = sorted[0];
  return `所选模型包含不同 SH 阶数（${sorted.map(d => `SH${d}`).join('、')}），合并时默认向最低 SH${minDegree} 对齐（也可在合并前自选 SH0～SH3），可继续创建。`;
});
const taskShDegrees = computed(() => {
  const degrees = new Set<number>();
  for (const model of task.value?.models ?? []) {
    for (const lod of model.lods) {
      if (typeof lod.sh_degree === 'number') degrees.add(lod.sh_degree);
    }
  }
  return [...degrees].sort((a, b) => a - b);
});
const taskShNotice = computed(() => {
  if (taskShDegrees.value.length <= 1) return '';
  const minDegree = taskShDegrees.value[0];
  return `当前任务包含不同 SH 阶数模型（${taskShDegrees.value.map(d => `SH${d}`).join('、')}），默认向最低 SH${minDegree} 对齐，可在下方自选输出 SH 阶数。`;
});
const addShNotice = computed(() => {
  const pickedDegrees = new Set<number>();
  for (const h of addHeaders.value) {
    if (typeof h?.shDegree === 'number' && !h.error) pickedDegrees.add(h.shDegree);
  }
  const existingDegrees = new Set<number>();
  (task.value?.models ?? []).forEach((model, idx) => {
    if (addModalTargetIndex.value !== null && idx === addModalTargetIndex.value) return;
    for (const lod of model.lods) {
      if (typeof lod.sh_degree === 'number') existingDegrees.add(lod.sh_degree);
    }
  });
  if (!pickedDegrees.size || !existingDegrees.size) return '';
  const combined = new Set<number>([...existingDegrees, ...pickedDegrees]);
  if (combined.size <= 1) return '';
  const pickedList = [...pickedDegrees].sort((a, b) => a - b);
  const existingList = [...existingDegrees].sort((a, b) => a - b);
  const minDegree = Math.min(...combined);
  const actionLabel = addModalTargetIndex.value !== null ? '替换' : '添加';
  return `当前所选模型为 ${pickedList.map(d => `SH${d}`).join('、')}，与任务中其他模型（${existingList.map(d => `SH${d}`).join('、')}）不一致；合并时默认向最低 SH${minDegree} 对齐（也可在合并前自选 SH0～SH3），可继续${actionLabel}。`;
});
const addPreflightError = computed(() => {
  if (!task.value) return '任务未加载';
  if (addProbing.value) return '正在读取所选文件的坐标头…';
  if (addSelectedCount.value !== taskLevelCount.value) return `请选择 ${taskLevelCount.value} 个对应的 LOD PLY 文件`;
  const item = addCoordinate.value;
  if ((item.epsg !== '' || item.offset.some(value => value.trim() !== '')) && !coordinateComplete(item))
    return '模型原点须填写有效 EPSG 和完整 XYZ；未知时全部留空';
  if (addPreviewError.value) return '请检查模型原点的 EPSG 与投影坐标';
  if (addMismatch.value && addApprovedKey.value !== addCurrentApprovalKey.value)
    return `模型 EPSG 与目标投影（EPSG:${addTargetEpsg.value}）不同，请先确认自动转换`;
  return '';
});
async function submitAddModel() {
  if (!task.value || addBusy.value || addPreflightError.value) return;
  addBusy.value = true;
  addError.value = '';
  addPhase.value = addUsingHost.value ? 'processing' : 'uploading';
  addLoaded.value = 0;
  addTotal.value = null;
  const currentTaskId = task.value.task_id;
  const replaceIdx = addModalTargetIndex.value;
  try {
    const item = addCoordinate.value;
    const coordPayload = {
      epsg: item.epsg.trim(),
      offset: item.offset.map(value => value.trim()),
      confirmed: coordinateComplete(item),
      convert_to: addMismatch.value && addApprovedKey.value === addCurrentApprovalKey.value ? addTargetEpsg.value : undefined,
    };
    const onProgress = (progress: { phase: 'upload'; loaded: number; total: number | null } | { phase: 'processing' }) => {
      if (progress.phase === 'processing') addPhase.value = 'processing';
      else {
        addPhase.value = 'uploading';
        addLoaded.value = progress.loaded;
        addTotal.value = progress.total;
      }
    };
    const updated = replaceIdx !== null
      ? (addUsingHost.value
        ? await replaceMergeModelFromSources(currentTaskId, replaceIdx, {
          name: addHostFiles.value[0]?.name,
          lods: addHostFiles.value.map(file => ({ root_id: file.root_id, relative_path: file.relative_path })),
          coordinate: coordPayload,
        })
        : await replaceMergeModel(currentTaskId, replaceIdx, addFiles.value, coordPayload, onProgress))
      : (addUsingHost.value
        ? await addMergeModelFromSources(currentTaskId, {
          name: addHostFiles.value[0]?.name,
          lods: addHostFiles.value.map(file => ({ root_id: file.root_id, relative_path: file.relative_path })),
          coordinate: coordPayload,
        })
        : await addMergeModel(currentTaskId, addFiles.value, coordPayload, onProgress));
    addPhase.value = 'loading';
    task.value = updated;
    if (replaceIdx !== null) {
      const replaced = updated.models[replaceIdx];
      modelDisplays.value[replaceIdx] = 'points';
      gaussianLoading.value[replaceIdx] = false;
      gaussianLevels.value[replaceIdx] = replaced.lods.length - 1;
      modelSettings.value[replaceIdx] = { axes: [...(replaced.axes ?? updated.axes)], unit: replaced.unit ?? 'm', scale: replaced.scale ?? 1, confirmed: true };
      corrections.value[replaceIdx] = [...replaced.correction];
      rotations.value[replaceIdx] = [...(replaced.rotation ?? [1, 0, 0, 0])];
      registrationMatrices.value[replaceIdx] = replaced.registration_matrix ?? null;
      registrationDrafts.value[replaceIdx] = matrixText(replaced.registration_matrix ?? null);
      registrationErrors.value[replaceIdx] = '';
      mergedPreview.value = false;
      await refreshOrigin();
      samples.value = (await loadMergePreview(currentTaskId)).models;
      addModalOpen.value = false;
      message.value = `已替换模型 ${replaceIdx + 1}`;
    } else {
      const added = updated.models[updated.models.length - 1];
      visibleModels.value.push(true);
      previewTrimmed.value.push(false);
      gaussianLoading.value.push(false);
      modelDisplays.value.push('points');
      gaussianLevels.value.push(added.lods.length - 1);
      modelSettings.value.push({ axes: [...(added.axes ?? updated.axes)], unit: added.unit ?? 'm', scale: added.scale ?? 1, confirmed: true });
      corrections.value.push([...added.correction]);
      rotations.value.push([...(added.rotation ?? [1, 0, 0, 0])]);
      registrationMatrices.value.push(added.registration_matrix ?? null);
      registrationDrafts.value.push(matrixText(added.registration_matrix ?? null));
      registrationErrors.value.push('');
      persistedRegions.value = updated.regions.map(region => cloneRegion(normalizeRegion(region, updated.models.length)));
      regions.value = regions.value.map(region => normalizeRegion(region, updated.models.length));
      mergedPreview.value = false;
      samples.value = (await loadMergePreview(currentTaskId)).models;
      addModalOpen.value = false;
      message.value = `已添加模型 ${updated.models.length}`;
    }
  } catch (error) {
    addError.value = error instanceof Error ? error.message : String(error);
  } finally {
    addBusy.value = false;
    addPhase.value = 'idle';
  }
}
async function removeTaskModel(index: number) {
  if (!task.value || busy.value) return;
  if (task.value.models.length <= 2) return;
  const target = task.value.models[index];
  if (!target) return;
  const label = target.lods[0]?.name ? `模型 ${index + 1}（${target.lods[0].name}）` : `模型 ${index + 1}`;
  const isTarget = index === targetModel.value;
  const confirmText = isTarget
    ? `确定删除目标模型 ${label} 吗？删除后将自动切换新的目标模型，移除该模型在边界中的规则，并需重新合并。`
    : `确定删除 ${label} 吗？删除后将移除该模型在边界中的规则，并需重新合并。`;
  if (!window.confirm(confirmText)) return;
  const currentTaskId = task.value.task_id;
  busy.value = true;
  message.value = '';
  try {
    const updated = await deleteMergeModel(currentTaskId, index);
    task.value = updated;
    visibleModels.value.splice(index, 1);
    previewTrimmed.value.splice(index, 1);
    gaussianLoading.value.splice(index, 1);
    modelDisplays.value.splice(index, 1);
    gaussianLevels.value.splice(index, 1);
    targetModel.value = updated.target_model ?? 0;
    if (selectedModel.value === index) selectedModel.value = -1;
    else if (selectedModel.value > index) selectedModel.value -= 1;
    modelSettings.value = updated.models.map(model => ({
      axes: [...(model.axes ?? updated.axes)],
      unit: model.unit ?? 'm',
      scale: model.scale ?? 1,
      confirmed: true,
    }));
    corrections.value = updated.models.map(model => [...model.correction]);
    rotations.value = updated.models.map(model => [...(model.rotation ?? [1, 0, 0, 0])]);
    registrationMatrices.value = updated.models.map(model => model.registration_matrix ?? null);
    registrationDrafts.value = registrationMatrices.value.map(matrixText);
    registrationErrors.value = updated.models.map(() => '');
    persistedRegions.value = updated.regions.map(region => cloneRegion(normalizeRegion(region, updated.models.length)));
    regions.value = persistedRegions.value.map(cloneRegion);
    mergedPreview.value = false;
    if (isTarget) {
      samples.value = samples.value.filter((_, i) => i !== index);
      await refreshOrigin();
      samples.value = (await loadMergePreview(currentTaskId)).models;
    } else {
      samples.value = samples.value.filter((_, i) => i !== index);
    }
    message.value = `已删除 ${label}`;
  } catch (error) {
    message.value = error instanceof Error ? error.message : String(error);
  } finally {
    busy.value = false;
  }
}
function save(includeRegions = false): Promise<void> {
  if (!task.value) return Promise.resolve();
  if (savePromise && includeRegions) return savePromise.then(() => save(true));
  if (savePromise) { saveQueued = true; return savePromise; }
  savePromise = (async () => {
    busy.value = true; message.value = '';
    try {
      do {
        saveQueued = false;
        const saved = await saveMergeRegions(task.value!.task_id, includeRegions ? regions.value : persistedRegions.value, corrections.value, rotations.value,
          modelSettings.value[targetModel.value].axes, unitsConfirmed.value, targetModel.value, modelSettings.value,
          registrationMatrices.value);
        if (includeRegions) persistedRegions.value = saved.regions.map(region => cloneRegion(normalizeRegion(region, saved.models.length)));
        if (saveQueued) continue;
        task.value = saved;
        if (includeRegions) regions.value = persistedRegions.value.map(cloneRegion);
        corrections.value = saved.models.map(model => [...model.correction]);
        rotations.value = saved.models.map(model => [...(model.rotation ?? [1, 0, 0, 0])]);
        registrationMatrices.value = saved.models.map(model => model.registration_matrix ?? null);
        modelSettings.value = saved.models.map(model => ({ axes: [...(model.axes ?? saved.axes)],
          unit: model.unit ?? 'm', scale: model.scale ?? 1, confirmed: model.confirmed ?? Boolean(saved.units_confirmed) }));
        correctionsDirty = false;
        if (!includeRegions) {
          await refreshOrigin();
          samples.value = (await loadMergePreview(saved.task_id)).models;
        }
        mergedPreview.value = false;
        message.value = includeRegions ? '边界规则与模型设置已保存' : '模型设置已保存';
      } while (saveQueued);
    } catch (error) { message.value = String(error); }
    finally { busy.value = false; savePromise = null; }
  })();
  return savePromise;
}
const outputDirModalOpen = ref(false);
const outputDirModalOperation = ref<'merge' | 'generate'>('merge');
const sogDialogOpen = ref(false);
const sogDialogSubmitting = ref(false);
const sogDialogError = ref('');

async function probeMergeOutputDir(): Promise<boolean> {
  if (!task.value) return false;
  const cap = await pickMergeOutputDir(task.value.task_id, 'generate');
  return Boolean(cap.supported);
}

async function executeRun(
  operation: 'merge' | 'generate',
  chosenDir: string | null,
  sogPayload?: StreamedSogConfirmPayload,
) {
  if (!task.value) return;
  busy.value = true; message.value = ''; submittingOperation.value = operation;
  try {
    let outputGrant: string | null = null;
    if (chosenDir) {
      const granted = await pickMergeOutputDir(task.value.task_id, operation, chosenDir);
      if (!granted.grant_token) {
        throw new Error('未能获取所选保存目录的写入授权，请重新选择目录');
      }
      outputGrant = granted.grant_token;
    }
    task.value = await saveMergeRegions(task.value.task_id, operation === 'merge' ? regions.value : persistedRegions.value, corrections.value, rotations.value,
      modelSettings.value[targetModel.value].axes, unitsConfirmed.value, targetModel.value, modelSettings.value,
      registrationMatrices.value);
    if (operation === 'merge') {
      persistedRegions.value = task.value.regions.map(region => cloneRegion(normalizeRegion(region, task.value!.models.length)));
      regions.value = persistedRegions.value.map(cloneRegion);
    }
    task.value = await startMerge(
      task.value.task_id,
      operation,
      operation === 'merge' ? selectedLevels.value : undefined,
      operation === 'merge' && taskShDegrees.value.length > 1 ? outputShDegree.value : undefined,
      outputGrant,
      operation === 'generate' && sogPayload
        ? { backend: sogPayload.backend, quality: sogPayload.quality, lod_levels: sogPayload.lodLevels }
        : undefined,
    );
  }
  catch (error) {
    if (operation === 'generate') throw error;
    message.value = String(error);
  }
  finally { busy.value = false; submittingOperation.value = null; }
}
async function run(operation: 'merge' | 'generate') {
  if (!task.value) return;
  if (operation === 'generate') {
    sogDialogError.value = '';
    sogDialogOpen.value = true;
    return;
  }
  if (operation === 'merge' && task.value.merge_path && task.value.capabilities?.can_download_result !== false &&
      !window.confirm('此任务已有合并记录。再次执行会创建新一轮成果；若模型位置与边界未变化，结果也不会变化。中途终止时，设置一致的旧成果可恢复下载。确定继续吗？')) return;
  try {
    const cap = await pickMergeOutputDir(task.value.task_id, operation);
    if (cap.supported) {
      outputDirModalOperation.value = operation;
      outputDirModalOpen.value = true;
      return;
    }
  } catch {
    /* fallback to default runtime mode when capability check fails */
  }
  await executeRun(operation, null);
}
function handleOutputDirConfirm(directory: string | null) {
  outputDirModalOpen.value = false;
  void executeRun(outputDirModalOperation.value, directory);
}
async function handleSogDialogConfirm(payload: StreamedSogConfirmPayload) {
  sogDialogSubmitting.value = true;
  sogDialogError.value = '';
  try {
    await executeRun('generate', payload.directory, payload);
    sogDialogOpen.value = false;
  } catch (error) {
    sogDialogError.value = error instanceof Error ? error.message : String(error);
  } finally {
    sogDialogSubmitting.value = false;
  }
}
async function stopMerge() {
  if (!task.value || !window.confirm('确定终止当前合并任务吗？已完成的成果文件会保留。')) return;
  busy.value = true;
  try {
    task.value = await cancelMerge(task.value.task_id);
    message.value = '正在终止合并任务';
  } catch (error) { message.value = String(error); }
  finally { busy.value = false; }
}
async function download(kind: 'ply' | 'streamed', level?: number) {
  if (!task.value || busy.value) return;
  const taskId = task.value.task_id;
  const key = downloadKey(kind, level);
  busy.value = true; message.value = '';
  downloadState.value = { key, phase: 'preparing', received: 0, total: null };
  try { await downloadMerge(taskId, kind, progress => {
    if (task.value?.task_id === taskId) downloadState.value = { key, ...progress };
  }, level);
    if (task.value?.task_id === taskId && downloadState.value?.key === key)
      downloadState.value = { ...downloadState.value, phase: 'complete' };
    message.value = level === undefined ? '下载完成' : `LOD ${level} 下载完成`; }
  catch (error) {
    message.value = String(error);
    if (task.value?.task_id === taskId) downloadState.value = { key, phase: 'error', received: downloadState.value?.received ?? 0,
      total: downloadState.value?.total ?? null, error: String(error) };
  }
  finally { busy.value = false; }
}
async function showPreview(merged: boolean, source: 'ply' | 'streamed' = 'ply') {
  if (!task.value || previewLoading.value) return;
  previewLoading.value = true;
  try {
    if (merged && source === 'streamed' && !task.value.cache_url) throw new Error('流式缓存尚未就绪');
    if (merged) mergedSamples.value = (await loadMergedPreview(task.value.task_id, previewLevel.value)).models;
    mergedSource.value = source;
    if (merged && source === 'streamed') mergedDisplay.value = 'gaussian';
    mergedPreview.value = merged;
    stopDrawing();
  } catch (error) { message.value = String(error); }
  finally { previewLoading.value = false; }
}
async function swapDirection() {
  if (inputs.value.length !== 2) return;
  targetModel.value = 1 - targetModel.value;
  selectedModel.value = -1;
  if (task.value) await save();
}
watch(mergedPreview, (active) => {
  if (active && rightPanel.value === 'regions') closeRightPanel();
});
watch(targetModel, () => { approved.value = {}; selectedModel.value = -1; });
watch(() => route.params.taskId, () => { void refresh(); });
function refreshSourceRootsFlag() {
  void listSourceRoots().then((res) => { hostSourcesEnabled.value = Boolean(res.enabled); }).catch(() => { hostSourcesEnabled.value = false; });
}
onMounted(() => {
  window.addEventListener('keydown', onDrawingKey);
  window.addEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
  void refresh();
  refreshSourceRootsFlag();
  perfHwInfo.value = detectGlobalHardwareBudgetLimit();
  unsubPerfBudget = subscribeGlobalSplatBudget((s) => {
    perfBudgetMillion.value = s.budgetMillion;
    perfMaxMillion.value = s.maxMillion;
  });
  timer = setInterval(() => {
    if (task.value && (['queued', 'running', 'cancelling'].includes(task.value.merge_status) ||
      ['queued', 'running'].includes(task.value.cache_status))) void refresh({ includeHistory: false });
  }, 3000);
});
onUnmounted(() => {
  window.removeEventListener('keydown', onDrawingKey);
  window.removeEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
  if (timer) clearInterval(timer);
  unsubPerfBudget?.();
  if (messageTimer) clearTimeout(messageTimer);
  if (coordinatePreviewTimer) clearTimeout(coordinatePreviewTimer);
});
</script>

<template>
  <main class="merge-page" :class="{ 'merge-task-page': task }">
    <ModuleTopbar v-if="!task" title="高斯合并" mark="M"><template #actions><RouterLink to="/merge">新建任务</RouterLink></template></ModuleTopbar>
    <p v-if="!task && message" role="status">{{ message }}</p>
    <div v-if="!task" class="module-entry-content module-entry-single merge-entry">
      <div class="module-entry-intro"><h1>创建高斯合并任务</h1>
        <p>每个模型至少一份 Gaussian PLY，请按精细到粗略确认 LOD 顺序；最粗层用于预览和边界调整。</p></div>
      <section class="module-entry-card merge-create-card">
      <h2>新建任务</h2>
      <div class="merge-direction"><span>模型 {{ targetModel + 1 }} 为目标模型；地理原点未知时，以目标模型的文件原点作为相对参照。</span>
        <label>目标模型<select v-model.number="targetModel"><option v-for="(_, index) in inputs" :key="index" :value="index">模型 {{ index + 1 }}</option></select></label>
        <button v-if="inputs.length === 2" type="button" @click="swapDirection">交换方向</button></div>
      <div class="merge-model-grid"><div v-for="(files, model) in inputs" :key="model" class="model-input module-entry-tile"
        :style="{ '--entry-accent': colors[model % colors.length] }">
        <h3 class="entry-model-heading">
          <span class="entry-model-title"><span class="merge-model-mark">{{ model + 1 }}</span>模型 {{ model + 1 }}（{{ model === targetModel ? '目标模型' : '待合入模型' }}）</span>
          <button v-if="inputs.length > 2" type="button" class="entry-danger-btn entry-remove-model-btn" :disabled="busy"
            title="删除此模型槽位" @click="removeModelSlot(model)">删除此模型</button>
        </h3>
        <div class="model-input-content"><div class="model-files">
          <div class="entry-action-bar">
            <button v-if="hostSourcesEnabled" type="button" class="entry-primary-btn" :disabled="busy"
              :title="hasModelSelection(model) ? '从本机数据目录整组重选该模型的全部 LOD 文件' : '直接读取本机数据目录'"
              @click="hostPickerModel = model">{{ hasModelSelection(model) ? '从数据目录重选' : '从数据目录选择' }}</button>
            <label class="entry-file-btn" :class="{ disabled: busy }"
              :title="hasModelSelection(model) ? '整组重传本地文件，替换该模型已选的全部 LOD' : '会复制上传到项目目录'">
              <span>{{ hasModelSelection(model) ? '重新上传本地文件' : '选择本地文件' }}</span>
              <input type="file" accept=".ply" multiple :disabled="busy" @change="choose(model, $event)">
            </label>
            <button v-if="hasModelSelection(model)" type="button" class="entry-danger-btn" :disabled="busy"
              title="整组删除该模型已选的全部 LOD 文件"
              @click="clearModelSelection(model)">删除已选</button>
            <span class="entry-action-status">
              <template v-if="hostInputs[model]?.length">已从数据目录选择 {{ hostInputs[model].length }} 个文件</template>
              <template v-else-if="files.length">已选择 {{ files.length }} 个本地文件</template>
              <template v-else>未选择文件</template>
            </span>
          </div>
          <ol v-if="hostInputs[model]?.length"><li v-for="(hfile, index) in hostInputs[model]" :key="hfile.relative_path">LOD {{ index }}：{{ hfile.name }}（数据目录）
            <span v-if="headers[model]?.[index]">；{{ headers[model][index].count.toLocaleString() }} 点；{{ (hfile.bytes / 1024 / 1024).toFixed(1) }} MB
              <strong v-if="headers[model][index].error">；{{ headers[model][index].error }}</strong></span>
          </li></ol>
          <ol v-else><li v-for="(file, index) in files" :key="file.name + index">LOD {{ index }}：{{ file.name }}
            <span v-if="headers[model]?.[index]">；{{ headers[model][index].count.toLocaleString() }} 点；{{ (file.size / 1024 / 1024).toFixed(1) }} MB
              <strong v-if="headers[model][index].error">；{{ headers[model][index].error }}</strong></span>
            <button type="button" :disabled="index === 0" @click="move(model, index, -1)">上移</button>
            <button type="button" :disabled="index === files.length - 1" @click="move(model, index, 1)">下移</button>
          </li></ol>
        </div><div v-if="headers[model]?.length" class="coordinate-preview">
          <div class="coordinate-table-scroll"><table><thead><tr><th>LOD</th><th>来源</th><th>EPSG</th><th>offsetx</th><th>offsety</th><th>offsetz</th><th>格式</th></tr></thead>
            <tbody><tr v-for="(header, index) in headers[model]" :key="index">
              <td>{{ index }}</td><td>{{ header.source || '未知' }}</td><td>{{ header.epsg || '—' }}</td>
              <td v-for="(value, axis) in header.offset" :key="axis" :title="value">{{ value ? Number(value).toFixed(4) : '—' }}</td><td>{{ header.format }}</td>
            </tr></tbody></table></div>
          <p v-if="headers[model].some(header => header.epsg !== headers[model][0].epsg ||
            header.offset.some((value, axis) => value !== headers[model][0].offset[axis]))" class="coordinate-warning">
            此模型各 LOD 的预读坐标不一致，请核实后填写模型原点。</p>
          <div class="coordinate-origin-grid"><div class="coordinate-fields">
            <strong class="coordinate-title">模型原点坐标</strong>
            <label>EPSG<input v-model.trim="coordinates[model].epsg" inputmode="numeric" placeholder="可留空"></label>
            <label v-for="(axis, index) in 'xyz'" :key="axis">{{ ['东 X', '北 Y', '高 Z'][index] }}
              <input v-model.trim="coordinates[model].offset[index]" inputmode="decimal" placeholder="可留空"></label></div>
            <div v-if="mismatch(model)" class="coordinate-conversion">
              <strong>EPSG 不一致：{{ coordinates[model].epsg }} → {{ coordinates[targetModel].epsg }}</strong>
              <span>目标投影原点（东／北／高）：{{ coordinateProjected[model] ? displayOffset(coordinateProjected[model]) + ' m' : '等待坐标预览' }}</span>
              <label>源文件坐标<select :value="coordinates[model].source_settings?.axes?.[1] ?? 2"
                @change="coordinates[model].source_settings = { ...coordinates[model].source_settings, axes: Number(($event.target as HTMLSelectElement).value) === 2 ? [1,2,3] : [1,-3,2] }">
                <option :value="2">＋Z 向上</option><option :value="-3">＋Y 向上</option></select></label>
              <label>源文件单位<select :value="coordinates[model].source_settings?.unit ?? 'm'"
                @change="coordinates[model].source_settings = { ...coordinates[model].source_settings, unit: ($event.target as HTMLSelectElement).value as MergeModelSetting['unit'] }">
                <option value="m">米</option><option value="cm">厘米</option><option value="mm">毫米</option></select></label>
              <button type="button" :disabled="!coordinateProjected[model] || approved[model] === approvalKey(model)"
                @click="approved[model] = approvalKey(model)">{{ approved[model] === approvalKey(model) ? '已确认自动转换' : '确认自动转换到目标坐标系' }}</button>
            </div><div v-if="coordinatePreviewError[model]" class="coordinate-warning">{{ coordinatePreviewError[model] }}
              <button type="button" @click="previewRetry++">重试坐标预览</button></div></div>
        </div></div>
      </div></div>
      <div class="merge-create-footer"><div class="merge-model-controls">
        <button type="button" :disabled="inputs.length >= 32" @click="inputs.push([]); hostInputs.push([]); headers.push([]); coordinates.push({ epsg: '', offset: ['', '', ''], confirmed: false })">增加模型</button>
        <button type="button" :disabled="busy || inputs.length <= 2" @click="removeModelSlot(inputs.length - 1)">移除末尾模型</button>
      </div><div class="merge-create-submit"><p v-if="preflightError">{{ preflightError }}</p>
        <button type="button" :disabled="busy || !!preflightError" @click="create">{{ busy && createPhase !== 'idle' ? '正在创建合并任务…' : allModelsLinked ? '创建合并任务' : '上传并创建合并任务' }}</button></div></div>
      <div v-if="createStatus || createError" class="create-progress" role="status" aria-live="polite">
        <span v-if="createStatus">{{ createStatus }}</span>
        <span v-if="createError" class="create-error">{{ createError }}</span>
        <progress v-if="createPhase === 'uploading' && uploadTotal" :value="uploadLoaded" :max="uploadTotal"></progress>
        <progress v-else-if="createPhase === 'preparing' || createPhase === 'uploading' || createPhase === 'processing' || createPhase === 'loading'"></progress>
      </div>
      <p v-if="createShNotice" class="sh-mismatch-notice" role="status">{{ createShNotice }}</p>
      <p>上传与合并结果会同时占用磁盘；合并前服务会检查至少具有输入 PLY 总大小的可用空间。</p>
      </section>
      <section class="module-entry-card merge-history-card"><h2>历史任务</h2><ul class="merge-history-list module-entry-history-list"><li v-for="item in history" :key="item.task_id">
        <div class="history-item-main">
          <RouterLink :to="`/merge/${item.task_id}`">{{ item.task_id }}</RouterLink>
          <span>PLY 合并：{{ item.merge_status === 'ready' ? '已完成' : statusLabel(item.merge_status) }}；流式缓存：{{ statusLabel(item.cache_status) }}</span>
          <small>创建时间：<time>{{ formatTaskTime(item.created_at_unix) }}</time>　最近更新：<time>{{ formatTaskTime(item.updated_at_unix) }}</time></small>
        </div>
        <div class="history-storage-row">
          <span v-if="item.capabilities?.storage_state === 'released'" class="storage-badge released">已释放</span>
          <template v-else>
            <span v-if="item.capabilities?.storage_state === 'partial'" class="storage-badge partial">已部分释放</span>
            <button type="button" class="merge-release-btn" @click="releaseTarget = { taskId: item.task_id, label: `合并任务 ${item.task_id}` }">
              {{ item.capabilities?.storage_state === 'partial' ? '继续释放' : '释放空间' }}<template v-if="formatStorageBytes(item.capabilities?.reclaimable_bytes)">（{{ formatStorageBytes(item.capabilities?.reclaimable_bytes) }}）</template>
            </button>
          </template>
        </div>
      </li></ul></section>
      <TaskStorageReleaseModal
        :open="Boolean(releaseTarget)"
        kind="gaussian_merge"
        :task-id="releaseTarget?.taskId ?? ''"
        :task-label="releaseTarget?.label ?? ''"
        @close="releaseTarget = null"
        @released="void refresh()"
      />
      <HostSourcePickerModal
        :open="hostPickerModel !== null"
        title="从数据目录选择模型文件"
        ext=".ply"
        @close="hostPickerModel = null"
        @confirm="hostPickerModel !== null && applyHostSelection(hostPickerModel, $event)"
      />
    </div>
    <div v-else class="merge-stage">
      <MergeViewport
        ref="sceneViewport"
        :task-id="task.task_id"
        :reference-origin="referenceOrigin"
        :samples="sceneSamples"
        :regions="mergedPreview ? [] : regions"
        :drawing="drawing"
        :selected="mergedPreview ? -1 : selectedModel"
        :target-model="targetModel"
        :drawing-mode="drawingMode && !mergedPreview"
        :displays="sceneDisplays"
        :gaussian-urls="gaussianUrls"
        :gaussian-filenames="gaussianFilenames"
        :trimmed="previewTrimmed"
        :model-translations="sceneTranslations"
        :model-rotations="sceneRotations"
        :model-axes="sceneAxes"
        :model-scales="sceneScales"
        :visible-models="mergedPreview ? [true] : visibleModels"
        :selected-vertex="selectedVertex"
        :operation-hint="operationHint"
        :editing-region="editingRegion && !mergedPreview ? activeRegion : null"
        @point="addPoint"
        @finish="finishPolygon"
        @vertex="updateVertex"
        @vertex-start="vertexDragChanged = false"
        @vertex-select="selectedVertex = $event"
        @vertex-insert="insertVertex"
        @vertex-delete="deleteVertex"
        @vertex-end="endVertexEdit"
        @move="moveModel"
        @rotate="rotateModel"
        @move-end="save()"
        @gaussian-loading="setGaussianLoading"
        @notify="message = $event"
      >
        <template #overlay="{ viewMode, compassDegrees, referenceApp, fit, isometric, perspective, cycleViewMode, centerModels, resetView }">
          <div class="bars">
            <div class="bar primary">
              <nav aria-label="当前位置">
                <RouterLink to="/">高斯视界</RouterLink>
                <span aria-hidden="true">›</span>
                <RouterLink to="/merge" title="返回高斯合并任务列表与新建任务"><b>高斯合并</b></RouterLink>
              </nav>
              <button
                type="button"
                :disabled="busy || task.models.length >= 32 || ['queued', 'running', 'cancelling'].includes(task.merge_status) || ['queued', 'running'].includes(task.cache_status)"
                title="向当前任务添加新的合并模型"
                @click="openAddModelModal"
              >
                <SceneIcon name="plus" />添加模型
              </button>
              <MergeReferences
                :app="referenceApp"
                :origin="referenceOrigin"
                :task-id="task.task_id"
                label="参考矢量"
                @notify="message = $event"
              >
                <template #icon><SceneIcon name="map" /></template>
              </MergeReferences>
              <i class="divider" aria-hidden="true" />
              <button
                type="button"
                :aria-expanded="leftPanel === 'models'"
                title="展开或收起模型管理面板"
                @click="openLeftPanel('models')"
              >
                <SceneIcon name="layers" />模型
                <span class="bar-count">{{ task.models.length }}</span>
              </button>
              <button
                type="button"
                :aria-expanded="leftPanel === 'merge'"
                title="展开或收起合并执行与成果导出面板"
                @click="openLeftPanel('merge')"
              >
                <SceneIcon name="merge" />合并
                <span v-if="mergeStatusActive" class="bar-status-dot" aria-label="合并任务进行中" />
              </button>
            </div>

            <div class="bar tools" role="group" aria-label="视图与合并工具">
              <button type="button" title="居中显示全部模型" @click="centerModels">
                <SceneIcon name="center" />回中
              </button>
              <button type="button" title="重置视角到原点俯视" @click="resetView">
                <SceneIcon name="reset" />重置
              </button>
              <label class="projection" title="切换俯视正交（2D）、斜视轴测（2.5D）或三维透视（3D）">
                <SceneIcon name="cube" />
                <select
                  aria-label="视图模式"
                  :value="viewMode"
                  @change="onProjectionChange($event, fit, isometric, perspective)"
                >
                  <option value="2d">俯视正交</option>
                  <option value="2.5d">斜视轴测</option>
                  <option value="3d">三维透视</option>
                </select>
              </label>

              <i class="divider" aria-hidden="true" />

              <button
                type="button"
                :class="{ 'is-active': drawingMode }"
                :disabled="mergedPreview || drawingMode"
                title="在俯视图中绘制新的裁剪边界"
                @click="startDrawing"
              >
                <SceneIcon name="polygon" />绘制
              </button>
              <button
                type="button"
                :aria-expanded="rightPanel === 'regions'"
                :disabled="mergedPreview"
                title="展开或收起边界管理面板"
                @click="openRightPanel('regions')"
              >
                <SceneIcon name="boundary" />边界
                <span class="bar-count">{{ regions.length }}</span>
              </button>

              <details
                ref="previewMenu"
                class="load"
                @keydown.esc="onPreviewMenuEsc"
                @focusout="event => { if (previewMenu && !previewMenu.contains(event.relatedTarget as Node)) previewMenu.open = false; }"
              >
                <summary :class="{ 'is-active': previewActive }" title="原模型删减预览与合并成果预览">
                  <SceneIcon name="preview" />预览<SceneIcon name="down" :size="14" />
                </summary>
                <div class="choices" @wheel.stop>
                  <div class="preview-menu-group">
                    <span class="preview-menu-title">原模型</span>
                    <button
                      type="button"
                      :disabled="mergedPreview || !regions.length"
                      :aria-pressed="allTrimmed"
                      @click="toggleTrimmedAll"
                    >
                      {{ allTrimmed ? '恢复全部原模型' : '全部预览删减' }}
                    </button>
                    <p v-if="!mergedPreview && previewTrimmed.some(Boolean)" class="preview-menu-note">
                      点云与高斯按当前边界实时预览删减；合并按完整 PLY 执行。
                    </p>
                  </div>

                  <div v-if="task.merge_status === 'ready' && task.merged_lods?.length" class="preview-menu-group">
                    <span class="preview-menu-title">合并成果</span>
                    <div class="preview-menu-row">
                      <select
                        v-model.number="previewLevel"
                        aria-label="成果层级"
                        :disabled="previewLoading || (mergedPreview && mergedSource === 'streamed')"
                        @change="mergedPreview && showPreview(true, 'ply')"
                      >
                        <option v-for="level in task.merged_lods" :key="level.level" :value="level.level">
                          LOD {{ level.level }}
                        </option>
                      </select>
                      <button
                        type="button"
                        :disabled="previewLoading"
                        :aria-pressed="mergedDisplay === 'gaussian'"
                        @click="toggleMergedDisplay"
                      >
                        {{ mergedDisplay === 'gaussian' ? '切换点云' : '切换高斯' }}
                      </button>
                    </div>
                    <button
                      type="button"
                      :class="{ 'is-active': mergedPreview && mergedSource === 'ply' }"
                      :disabled="previewLoading"
                      @click="showPreview(!mergedPreview || mergedSource !== 'ply', 'ply')"
                    >
                      {{ previewLoading ? '加载中…' : mergedPreview && mergedSource === 'ply' ? '返回原模型' : '查看合并结果' }}
                    </button>
                  </div>

                  <div v-if="task.cache_status === 'ready' && task.cache_url" class="preview-menu-group">
                    <span class="preview-menu-title">流式缓存</span>
                    <button
                      type="button"
                      :class="{ 'is-active': mergedPreview && mergedSource === 'streamed' }"
                      :disabled="previewLoading"
                      @click="showPreview(!mergedPreview || mergedSource !== 'streamed', 'streamed')"
                    >
                      {{ previewLoading ? '加载中…' : mergedPreview && mergedSource === 'streamed' ? '返回原模型' : '预览流式缓存' }}
                    </button>
                  </div>
                </div>
              </details>

              <i class="divider" aria-hidden="true" />

              <ViewportPerfControls align="right" variant="bar" :show-settings="false" />

              <button
                type="button"
                :aria-expanded="rightPanel === 'settings'"
                title="数据目录与性能上限设置"
                @click="openRightPanel('settings')"
              >
                <SceneIcon name="settings" />设置
              </button>
            </div>
          </div>

          <!-- Centered contextual bar: drawing or merged preview -->
          <div v-if="drawingMode && !mergedPreview" class="merge-context-bar" role="region" aria-label="边界绘制控制">
            <span class="context-title">绘制边界</span>
            <span class="context-badge">已选 {{ drawing.length }} 点</span>
            <button type="button" class="primary" :disabled="drawing.length < 3" @click="finishPolygon">完成边界</button>
            <button type="button" @click="stopDrawing">取消</button>
          </div>
          <div v-else-if="mergedPreview" class="merge-context-bar" role="region" aria-label="成果预览状态">
            <span class="context-title">
              {{ mergedSource === 'streamed' ? '流式缓存预览' : `合并成果 · LOD ${previewLevel}` }}
            </span>
            <span class="context-badge">
              {{ mergedDisplay === 'gaussian' ? '高斯' : '点云' }}<template v-if="mergedDisplay === 'gaussian' && gaussianLoading[0]"> · 加载中…</template>
            </span>
            <button type="button" class="primary" :disabled="previewLoading" @click="showPreview(false)">返回原模型</button>
          </div>

          <!-- Left floating dock: Mutually exclusive Model management OR Merge & Export -->
          <aside v-if="leftPanel" class="dock" @wheel.stop>
            <template v-if="leftPanel === 'models'">
            <section class="viewer-panel layer-panel" aria-label="模型列表">
              <header>
                <div class="panel-head-title">
                  <h2>模型（{{ task.models.length }}）</h2>
                </div>
                <div class="panel-head-actions">
                  <button
                    type="button"
                    title="添加合并模型"
                    aria-label="添加合并模型"
                    :disabled="busy || task.models.length >= 32 || ['queued', 'running', 'cancelling'].includes(task.merge_status) || ['queued', 'running'].includes(task.cache_status)"
                    @click="openAddModelModal"
                  >
                    <SceneIcon name="plus" :size="16" />
                  </button>
                  <button type="button" aria-label="关闭模型面板" @click="leftPanel = null">
                    <SceneIcon name="close" :size="16" />
                  </button>
                </div>
              </header>
              <div class="layer-list">
                <div
                  v-for="(model, index) in task.models"
                  :key="index"
                  class="layer-row"
                  :class="{ selected: selectedModel === index }"
                >
                  <button
                    type="button"
                    class="layer-name"
                    :title="`模型 ${index + 1}${modelSourceName(model) ? ` · ${modelSourceName(model)}` : ''}`"
                    @click="selectModelRow(index)"
                  >
                    <span class="model-dot" :style="{ backgroundColor: colors[index % colors.length] }" />
                    <span class="layer-title-wrap">
                      <span class="layer-title">模型 {{ index + 1 }}</span>
                      <span v-if="modelSourceName(model)" class="layer-sub">{{ modelSourceName(model) }}</span>
                    </span>
                    <span v-if="index === targetModel" class="mini-badge target">目标</span>
                    <span v-if="modelMissingLevels(model).length > 0" class="mini-badge missing" title="存在已释放的源 PLY 文件">缺源</span>
                    <span v-if="gaussianLoading[index]" class="mini-badge gaussian-loading">加载中</span>
                  </button>
                  <button
                    type="button"
                    class="row-act-btn"
                    :class="{ on: modelDisplays[index] === 'gaussian' }"
                    :aria-pressed="modelDisplays[index] === 'gaussian'"
                    :disabled="mergedPreview"
                    :title="modelDisplays[index] === 'points' ? '切换为高斯预览' : '切换为点云预览'"
                    :aria-label="`模型 ${index + 1} 切换${modelDisplays[index] === 'points' ? '高斯' : '点云'}`"
                    @click.stop="modelDisplays[index] = modelDisplays[index] === 'points' ? 'gaussian' : 'points'"
                  >
                    {{ modelDisplays[index] === 'points' ? '点' : '高' }}
                  </button>
                  <button
                    type="button"
                    class="row-act-btn"
                    :class="{ on: Boolean(previewTrimmed[index]) }"
                    :aria-pressed="Boolean(previewTrimmed[index])"
                    :disabled="mergedPreview || !regions.length"
                    :title="previewTrimmed[index] ? '恢复此模型预览' : '按边界预览删减此模型'"
                    :aria-label="`模型 ${index + 1} ${previewTrimmed[index] ? '恢复预览' : '预览删减'}`"
                    @click.stop="previewTrimmed[index] = !previewTrimmed[index]"
                  >
                    <SceneIcon name="trim" :size="15" />
                  </button>
                  <button
                    type="button"
                    class="row-act-btn"
                    :class="visibleModels[index] === false ? 'muted-off' : 'vis-on'"
                    :aria-pressed="visibleModels[index] !== false"
                    :disabled="mergedPreview"
                    :title="visibleModels[index] === false ? '显示模型' : '隐藏模型'"
                    :aria-label="`${visibleModels[index] === false ? '显示' : '隐藏'}模型 ${index + 1}`"
                    @click.stop="visibleModels[index] = visibleModels[index] === false"
                  >
                    <SceneIcon :name="visibleModels[index] === false ? 'hidden' : 'eye'" :size="15" />
                  </button>
                </div>
              </div>
            </section>

            <section
              v-if="propertyPanelOpen && selectedModel >= 0 && task.models[selectedModel]"
              class="viewer-panel"
              aria-label="模型属性"
            >
              <header>
                <div class="panel-head-title" :title="modelSourceName(task.models[selectedModel])">
                  <span class="model-dot" :style="{ backgroundColor: colors[selectedModel % colors.length] }" />
                  <h2>模型 {{ selectedModel + 1 }} · {{ selectedModel === targetModel ? '目标模型' : '待合入模型' }}</h2>
                </div>
                <div class="panel-head-actions">
                  <button
                    type="button"
                    title="重选并替换此模型"
                    :disabled="busy || ['queued', 'running', 'cancelling'].includes(task.merge_status) || ['queued', 'running'].includes(task.cache_status)"
                    @click="openReplaceModelModal(selectedModel)"
                  >
                    重选
                  </button>
                  <button
                    type="button"
                    class="danger-btn"
                    :disabled="busy || task.models.length <= 2 || ['queued', 'running', 'cancelling'].includes(task.merge_status) || ['queued', 'running'].includes(task.cache_status)"
                    :title="task.models.length <= 2 ? '合并任务至少需保留 2 个模型' : `删除模型 ${selectedModel + 1}`"
                    @click="removeTaskModel(selectedModel)"
                  >
                    删除
                  </button>
                  <button type="button" aria-label="收起模型属性" @click="propertyPanelOpen = false">
                    <SceneIcon name="close" :size="16" />
                  </button>
                </div>
              </header>
              <div class="panel-body">
                <p v-if="modelSourceName(task.models[selectedModel])" class="meta-note">
                  源文件：{{ modelSourceName(task.models[selectedModel]) }}（共 {{ task.models[selectedModel].lods.length }} 层）
                </p>

                <div v-if="modelMissingLevels(task.models[selectedModel]).length > 0" class="reattach-card">
                  <strong>原始 PLY 已释放（缺 {{ modelMissingLevels(task.models[selectedModel]).length }}/{{ task.models[selectedModel].lods.length }} 层），请按原文件重新挂载：</strong>
                  <ul>
                    <li v-for="lvl in modelMissingLevels(task.models[selectedModel])" :key="lvl">
                      LOD {{ lvl }}：{{ task.models[selectedModel].lods[lvl]?.name }}<template v-if="formatStorageBytes(task.models[selectedModel].lods[lvl]?.source_bytes ?? task.models[selectedModel].lods[lvl]?.bytes)"> · {{ formatStorageBytes(task.models[selectedModel].lods[lvl]?.source_bytes ?? task.models[selectedModel].lods[lvl]?.bytes) }}</template> · {{ task.models[selectedModel].lods[lvl]?.count?.toLocaleString() }} 高斯
                    </li>
                  </ul>
                  <button
                    type="button"
                    :disabled="busy || ['queued', 'running', 'cancelling'].includes(task.merge_status) || ['queued', 'running'].includes(task.cache_status)"
                    @click="openReattachModal(selectedModel)"
                  >
                    重新挂载此模型
                  </button>
                </div>

                <div v-if="modelDisplays[selectedModel] === 'gaussian'" class="settings-group">
                  <div class="settings-group-head"><span>高斯预览</span></div>
                  <label class="field">
                    <span>预览 LOD</span>
                    <select
                      v-model.number="gaussianLevels[selectedModel]"
                      :aria-label="`模型 ${selectedModel + 1} Gaussian LOD 层级`"
                      :disabled="mergedPreview"
                    >
                      <option v-for="(lod, level) in task.models[selectedModel].lods" :key="level" :value="level">
                        LOD {{ level }}：{{ lod.name }}
                      </option>
                    </select>
                  </label>
                  <p v-if="gaussianLoading[selectedModel]" class="meta-note">正在加载 Gaussian LOD…</p>
                </div>

                <div class="settings-group">
                  <div class="settings-group-head"><span>基础规则</span></div>
                  <label class="field">
                    <span>文件单位</span>
                    <select v-model="modelSettings[selectedModel].unit" @change="changeModelRule(selectedModel)">
                      <option value="m">米</option>
                      <option value="cm">厘米</option>
                      <option value="mm">毫米</option>
                    </select>
                  </label>
                  <label class="field">
                    <span>放缩比例</span>
                    <input
                      v-model.number="modelSettings[selectedModel].scale"
                      type="number"
                      min="0.000001"
                      step="any"
                      @wheel="preventNumberWheel"
                      @change="changeModelRule(selectedModel)"
                    />
                  </label>
                  <label class="field">
                    <span>上方向</span>
                    <select
                      :value="modelSettings[selectedModel].axes[1] === -3 ? 'y' : 'z'"
                      @change="modelSettings[selectedModel].axes = ($event.target as HTMLSelectElement).value === 'y' ? [1, -3, 2] : [1, 2, 3]; changeModelRule(selectedModel)"
                    >
                      <option value="z">＋Z 向上</option>
                      <option value="y">＋Y 向上</option>
                    </select>
                  </label>
                  <p v-if="task.models[selectedModel].source_geography" class="meta-note">
                    已由 EPSG:{{ task.models[selectedModel].source_geography?.epsg }} 转为 EPSG:{{ task.models[selectedModel].epsg }}（米，＋Z 向上）
                  </p>
                </div>

                <!-- Target model origin -->
                <div v-if="selectedModel === targetModel" class="settings-group">
                  <div class="settings-group-head"><span>目标原点坐标</span></div>
                  <label class="field">
                    <span>EPSG</span>
                    <input v-model.trim="originEpsg" inputmode="numeric" placeholder="投影 EPSG" />
                  </label>
                  <div class="seg-group" role="group" aria-label="目标原点坐标格式">
                    <button type="button" :class="{ active: originMode === 'projected' }" @click="originMode = 'projected'">投影 XYZ</button>
                    <button type="button" :class="{ active: originMode === 'wgs84' }" @click="originMode = 'wgs84'">WGS84 经纬度</button>
                  </div>
                  <label
                    v-for="(label, axis) in originMode === 'projected' ? ['东 X', '北 Y', '高 Z'] : ['经度', '纬度', '高度']"
                    :key="label"
                    class="field"
                  >
                    <span>{{ label }}</span>
                    <input
                      v-model="(originMode === 'projected' ? originProjected : originWgs84)[axis]"
                      inputmode="decimal"
                      placeholder="输入坐标"
                    />
                  </label>
                  <div class="action-row">
                    <button type="button" class="apply-origin" :disabled="busy" @click="applyOrigin">应用</button>
                    <button type="button" class="cancel-origin" :disabled="busy" @click="resetOrigin">重置</button>
                  </div>
                </div>

                <!-- Non-target model offset & corrections -->
                <div v-else class="settings-group">
                  <div class="settings-group-head"><span>空间位置与微调</span></div>
                  <p class="meta-note">
                    EPSG:{{ task.models[selectedModel].epsg || '未知' }} · 投影原点：{{ displayOffset(task.models[selectedModel].offset) }}
                  </p>
                  <p class="meta-note">
                    相对目标差值（东／北／高）：{{ relativeOffset(selectedModel) }}
                  </p>
                  <label v-for="axis in 3" :key="axis" class="field">
                    <span>{{ 'XYZ'[axis - 1] }} 位移（{{ { m: '米', cm: '厘米', mm: '毫米' }[modelSettings[selectedModel].unit] }}）</span>
                    <input
                      v-model.number="corrections[selectedModel][axis - 1]"
                      type="number"
                      step="any"
                      @wheel="preventNumberWheel"
                      @change="save()"
                    />
                  </label>
                  <details
                    v-if="!task.models[selectedModel].offset || registrationMatrices[selectedModel]"
                    class="disclosure"
                  >
                    <summary>配准矩阵{{ registrationMatrices[selectedModel] ? '（已应用）' : '（未设置）' }}</summary>
                    <p class="meta-note">
                      粘贴视界转换结果中的「复制矩阵」。应用后可在预览中检查与模型 {{ targetModel + 1 }} 的位置和方向，仍可继续微调。
                    </p>
                    <textarea
                      v-model="registrationDrafts[selectedModel]"
                      rows="4"
                      spellcheck="false"
                      aria-label="4×4 配准矩阵"
                      placeholder="1 0 0 0&#10;0 1 0 0&#10;0 0 1 0&#10;0 0 0 1"
                    />
                    <p v-if="registrationErrors[selectedModel]" class="meta-note danger" role="alert">
                      {{ registrationErrors[selectedModel] }}
                    </p>
                    <button type="button" class="apply-origin" :disabled="busy" @click="applyRegistrationMatrix(selectedModel)">
                      {{ registrationDrafts[selectedModel]?.trim() ? '应用并预览' : '清除矩阵' }}
                    </button>
                  </details>
                  <button
                    type="button"
                    class="cancel-origin"
                    :disabled="busy || (corrections[selectedModel]?.every(value => value === 0) && rotations[selectedModel]?.every((value, axis) => value === (axis === 0 ? 1 : 0)))"
                    @click="resetModelPosition(selectedModel)"
                  >
                    {{ registrationMatrices[selectedModel] ? '重置手柄微调' : '重置位置' }}
                  </button>
                </div>
              </div>
            </section>
            </template>

            <section
              v-else-if="leftPanel === 'merge'"
              class="viewer-panel"
              aria-label="合并与导出"
            >
              <header>
                <div class="panel-head-title">
                  <h2>合并与导出</h2>
                </div>
                <div class="panel-head-actions">
                  <button type="button" aria-label="关闭合并面板" @click="leftPanel = null">
                    <SceneIcon name="close" :size="16" />
                  </button>
                </div>
              </header>
              <div class="panel-body">
                <div class="settings-group">
                  <div class="settings-group-head"><span>目标与层级</span></div>
                  <label class="field">
                    <span>合并目标</span>
                    <select v-model.number="targetModel" @change="changeTargetModel">
                      <option v-for="(_, index) in task.models" :key="index" :value="index">模型 {{ index + 1 }}</option>
                    </select>
                  </label>
                  <div v-for="(lod, level) in task.models[0].lods" :key="level" class="merge-level-card">
                    <label class="merge-level-check">
                      <input
                        v-model="selectedLevels"
                        type="checkbox"
                        :value="level"
                        :disabled="['queued', 'running', 'cancelling'].includes(task.merge_status)"
                      />
                      <span>LOD {{ level }}：{{ lod.name }}</span>
                    </label>
                    <div class="merge-level-meta">
                      <span>
                        {{ statusLabel(task.level_progress?.[level]?.status) }}<template v-if="task.level_progress?.[level]?.status === 'running' && task.level_progress[level].total"> · {{ Math.floor(task.level_progress[level].processed / task.level_progress[level].total * 100) }}%</template><template v-if="task.merged_lods?.some(item => item.level === level)"> · {{ task.merged_lods.find(item => item.level === level)?.count.toLocaleString() }} 高斯</template>
                      </span>
                      <button
                        v-if="task.capabilities?.can_download_result !== false && (task.level_progress?.[level]?.status === 'ready' || (task.merge_status === 'ready' && task.merged_lods?.some(item => item.level === level)))"
                        type="button"
                        class="apply-origin"
                        :disabled="busy || (task.merge_status !== 'ready' && !task.partial_lod_downloads)"
                        :title="task.merge_status !== 'ready' && !task.partial_lod_downloads ? '当前服务待合并任务结束后更新，避免中断处理' : ''"
                        @click="download('ply', level)"
                      >
                        {{ task.merge_status !== 'ready' && !task.partial_lod_downloads ? '待完成' : '下载 PLY' }}
                      </button>
                    </div>
                    <progress
                      v-if="task.level_progress?.[level]?.status === 'running'"
                      :value="task.level_progress[level].processed"
                      :max="task.level_progress[level].total || 1"
                    />
                    <template v-if="downloadState?.key === downloadKey('ply', level)">
                      <p class="meta-note" role="status" aria-live="polite">{{ downloadText(downloadState) }}</p>
                      <progress
                        v-if="downloadState.phase !== 'complete' && downloadState.phase !== 'error'"
                        :value="downloadState.phase === 'downloading' && downloadPercent(downloadState) !== null ? downloadState.received : undefined"
                        :max="downloadState.total ?? undefined"
                      />
                    </template>
                  </div>

                  <p v-if="taskShNotice" class="sh-banner" role="status">{{ taskShNotice }}</p>
                  <label v-if="taskShDegrees.length > 1" class="field">
                    <span>输出 SH</span>
                    <select v-model.number="outputShDegree" :disabled="busy || ['queued', 'running', 'cancelling'].includes(task.merge_status)">
                      <option v-for="deg in [0, 1, 2, 3]" :key="deg" :value="deg">
                        SH{{ deg }}{{ deg === taskShDegrees[0] ? '（默认·最低对齐）' : taskShDegrees.includes(deg) ? '（已有）' : '' }}
                      </option>
                    </select>
                  </label>
                </div>

                <div class="settings-group">
                  <div class="settings-group-head">
                    <span>PLY 合并</span>
                    <span class="meta-note">{{ statusLabel(task.merge_status) }}</span>
                  </div>
                  <button
                    type="button"
                    class="apply-origin primary-fill"
                    :disabled="busy || ['queued', 'running', 'cancelling'].includes(task.merge_status) || !selectedLevels.length || !unitsConfirmed || !selectedLevelsRunnable"
                    :title="!selectedLevelsRunnable ? '所选层级存在已释放的源模型，请先在对应模型属性重新挂载' : ''"
                    @click="run('merge')"
                  >
                    {{ mergeActive ? (mergePercent === null ? '正在准备合并…' : `合并中 ${mergePercent}%`) : '合并选中层级' }}
                  </button>
                  <template v-if="mergeActive">
                    <p class="meta-note" role="status" aria-live="polite">
                      {{ mergePercent === null ? '正在提交或等待合并任务…' : `选中层级已处理 ${mergePercent}%` }}
                    </p>
                    <progress :value="mergePercent ?? undefined" max="100" />
                  </template>
                  <button
                    v-if="['queued', 'running', 'cancelling'].includes(task.merge_status)"
                    type="button"
                    class="cancel-origin danger-btn"
                    :disabled="busy || task.merge_status === 'cancelling'"
                    @click="stopMerge"
                  >
                    {{ task.merge_status === 'cancelling' ? '正在终止…' : '终止任务' }}
                  </button>
                  <p v-if="task.external_merge_dir" class="meta-note" :class="task.external_merge_available === false ? 'danger' : 'ok'">
                    {{ task.external_merge_available === false ? '外部合并目录暂不可用：' : '已保存至本机目录：' }}{{ task.external_merge_dir }}
                  </p>
                  <button
                    v-if="!task.external_merge_dir"
                    type="button"
                    class="apply-origin"
                    :disabled="busy || task.merge_status !== 'ready' || task.capabilities?.can_download_result === false"
                    @click="download('ply')"
                  >
                    下载合并成果集（zip）
                  </button>
                  <template v-if="downloadState?.key === downloadKey('ply')">
                    <p class="meta-note" role="status" aria-live="polite">{{ downloadText(downloadState) }}</p>
                    <progress
                      v-if="downloadState.phase !== 'complete' && downloadState.phase !== 'error'"
                      :value="downloadState.phase === 'downloading' && downloadPercent(downloadState) !== null ? downloadState.received : undefined"
                      :max="downloadState.total ?? undefined"
                    />
                  </template>
                </div>

                <div class="settings-group">
                  <div class="settings-group-head">
                    <span>流式缓存</span>
                    <span class="meta-note">{{ statusLabel(task.cache_status) }}</span>
                  </div>
                  <p v-if="task.merge_status === 'ready' && task.cache_status === 'not_requested'" class="meta-note">
                    PLY 已合并。流式数据不会自动生成，需要时请手动确认。
                  </p>
                  <button
                    type="button"
                    class="apply-origin"
                    :disabled="busy || !canGenerate || task.cache_status === 'running'"
                    @click="run('generate')"
                  >
                    生成 LOD 流式数据缓存
                  </button>
                  <p v-if="task.merge_status === 'ready' && !canGenerate" class="meta-note warn">
                    所选成果层级不连续，需合并连续层级后才能生成流式数据。
                  </p>
                  <p v-if="task.external_cache_dir" class="meta-note" :class="task.external_cache_available === false ? 'danger' : 'ok'">
                    {{ task.external_cache_available === false ? '外部流式目录暂不可用：' : '流式已保存至：' }}{{ task.external_cache_dir }}
                  </p>
                  <button
                    v-if="!task.external_cache_dir"
                    type="button"
                    class="apply-origin"
                    :disabled="busy || task.cache_status !== 'ready'"
                    @click="download('streamed')"
                  >
                    下载 LOD 流式数据缓存
                  </button>
                  <template v-if="downloadState?.key === downloadKey('streamed')">
                    <p class="meta-note" role="status" aria-live="polite">{{ downloadText(downloadState) }}</p>
                    <progress
                      v-if="downloadState.phase !== 'complete' && downloadState.phase !== 'error'"
                      :value="downloadState.phase === 'downloading' && downloadPercent(downloadState) !== null ? downloadState.received : undefined"
                      :max="downloadState.total ?? undefined"
                    />
                  </template>
                </div>
              </div>
            </section>
          </aside>

          <!-- Right floating dock: Flat dark compass + Mutually exclusive drawer -->
          <div class="merge-right-dock">
            <button
              class="merge-compass"
              type="button"
              :aria-label="`当前 ${viewMode.toUpperCase()}，点击轮回切换 2D／2.5D／3D`"
              :title="`当前 ${viewMode.toUpperCase()}，点击切换为 ${viewMode === '2d' ? '2.5D' : viewMode === '2.5d' ? '3D' : '2D'}`"
              @click="cycleViewMode"
            >
              <svg viewBox="0 0 64 64" aria-hidden="true">
                <g :transform="`rotate(${compassDegrees} 32 32)`">
                  <text x="32" y="15" class="compass-north">N</text>
                  <path v-if="viewMode === '2d'" class="compass-flat-arrow" d="M32 20L39 41L32 37L25 41Z" />
                  <path v-else class="compass-arrow" d="M32 20L42 41L32 36L22 41Z" />
                </g>
                <rect x="15" y="45" width="34" height="13" rx="6" class="compass-mode-bg" />
                <text x="32" y="55" class="compass-mode">{{ viewMode === '2d' ? '2D' : viewMode === '2.5d' ? '2.5D' : '3D' }}</text>
              </svg>
            </button>

            <!-- Drawer 1: Region Management -->
            <section
              v-if="rightPanel === 'regions' && !mergedPreview"
              class="viewer-panel merge-drawer"
              aria-label="边界管理"
              @wheel.stop
            >
              <header>
                <div class="panel-head-title">
                  <h2>边界管理（{{ regions.length }}）</h2>
                </div>
                <div class="panel-head-actions">
                  <button
                    type="button"
                    :disabled="drawingMode || mergedPreview"
                    title="绘制新的裁剪边界"
                    @click="startDrawing"
                  >
                    <SceneIcon name="plus" :size="15" />绘制
                  </button>
                  <button type="button" aria-label="关闭边界管理" @click="closeRightPanel">
                    <SceneIcon name="close" :size="16" />
                  </button>
                </div>
              </header>
              <div class="panel-body">
                <p v-if="!regions.length" class="meta-note">暂无裁剪边界，点击「绘制」在俯视图中逐点绘制多边形。</p>
                <div v-else class="region-list">
                  <div v-for="(region, index) in regions" :key="index" class="region-card">
                    <div class="region-card-head">
                      <button
                        type="button"
                        :class="{ active: activeRegion === index && editingRegion }"
                        :aria-expanded="activeRegion === index && editingRegion"
                        @click="editRegion(index)"
                      >
                        边界 {{ index + 1 }}（{{ region.polygon.length }} 点）
                      </button>
                      <button
                        type="button"
                        class="danger-btn"
                        :aria-label="`删除边界 ${index + 1}`"
                        @click="removeRegion(index)"
                      >
                        删除
                      </button>
                    </div>
                    <div v-if="activeRegion === index && editingRegion" class="region-detail">
                      <div class="settings-group">
                        <div class="settings-group-head"><span>各模型裁剪规则</span></div>
                        <label v-for="(_, modelIdx) in task.models" :key="modelIdx" class="field">
                          <span>模型 {{ modelIdx + 1 }}</span>
                          <select v-model="region.actions[modelIdx]">
                            <option value="none">不处理</option>
                            <option value="remove_inside">删除边界内</option>
                            <option value="remove_outside">删除边界外</option>
                          </select>
                        </label>
                      </div>
                      <div class="settings-group">
                        <div class="settings-group-head"><span>顶点坐标</span></div>
                        <label class="field">
                          <span>坐标系</span>
                          <select v-model="vertexMode" aria-label="边界顶点坐标类型">
                            <option value="scene">场景 X／Y</option>
                            <option value="projected" :disabled="!originEpsg || !originPoint">源文件投影 东／北</option>
                            <option value="wgs84" :disabled="!originEpsg || !originPoint">WGS84 经／纬度</option>
                          </select>
                        </label>
                        <p v-if="vertexMode !== 'scene'" class="meta-note">
                          EPSG:{{ originEpsg }}；以目标模型原点换算，边界贯穿全部高度。
                        </p>
                        <p v-if="vertexConverting" class="meta-note">正在换算坐标…</p>
                        <div class="region-vertex-row region-vertex-header">
                          <span>顶点</span>
                          <span>{{ vertexMode === 'wgs84' ? '经度' : vertexMode === 'projected' ? '投影东' : '场景 X' }}</span>
                          <span>{{ vertexMode === 'wgs84' ? '纬度' : vertexMode === 'projected' ? '投影北' : '场景 Y' }}</span>
                        </div>
                        <div v-for="(point, vertex) in vertexInputs" :key="vertex" class="region-vertex-row">
                          <span>点 {{ vertex + 1 }}</span>
                          <input
                            v-model="point[0]"
                            :aria-label="`边界 ${index + 1} 顶点 ${vertex + 1} ${vertexMode === 'wgs84' ? '经度' : vertexMode === 'projected' ? '投影东' : '场景 X'}`"
                            inputmode="decimal"
                            @change="applyVertexInput(vertex)"
                          />
                          <input
                            v-model="point[1]"
                            :aria-label="`边界 ${index + 1} 顶点 ${vertex + 1} ${vertexMode === 'wgs84' ? '纬度' : vertexMode === 'projected' ? '投影北' : '场景 Y'}`"
                            inputmode="decimal"
                            @change="applyVertexInput(vertex)"
                          />
                        </div>
                        <p v-if="vertexInputError" class="meta-note warn">{{ vertexInputError }}</p>
                      </div>
                    </div>
                  </div>
                </div>
              </div>
              <div class="panel-footer">
                <p v-if="boundaryDirty" class="meta-note warn">边界修改尚未保存，现有合并成果与下载保持原样。</p>
                <div class="action-row">
                  <button type="button" class="apply-origin primary-fill" :disabled="busy || !boundaryDirty" @click="save(true)">
                    保存边界规则
                  </button>
                  <button type="button" class="cancel-origin" :disabled="busy || (!boundaryDirty && !drawing.length)" @click="cancelBoundaryChanges">
                    取消修改
                  </button>
                </div>
              </div>
            </section>

            <!-- Drawer 2: Unified Settings (Data Directory + Performance) -->
            <section
              v-else-if="rightPanel === 'settings'"
              class="viewer-panel merge-drawer"
              aria-label="设置"
              @wheel.stop
            >
              <header>
                <div class="panel-head-title">
                  <h2>设置</h2>
                </div>
                <div class="panel-head-actions">
                  <button type="button" aria-label="关闭设置" @click="closeRightPanel">
                    <SceneIcon name="close" :size="16" />
                  </button>
                </div>
              </header>
              <div class="panel-body">
                <div class="settings-group">
                  <div class="settings-group-head"><span>本地数据</span></div>
                  <button type="button" class="apply-origin" @click="sourceRootsOpen = true">设置数据目录</button>
                  <p class="meta-note">配置本机数据目录后，添加、重选与补挂模型时支持直接零拷贝读取。</p>
                </div>

                <div class="settings-group">
                  <div class="settings-group-head"><span>渲染与性能</span></div>
                  <label class="field" title="性能刻度尺最右端（精细）对应的高斯点预算上限，单位：万点">
                    <span>性能上限</span>
                    <div class="quality-max-row">
                      <input
                        v-model.number="perfMaxMillion"
                        type="number"
                        min="300"
                        max="6000"
                        step="100"
                        @change="commitPerfMaxMillion"
                      />
                      <span class="quality-max-unit">万</span>
                      <button
                        v-if="perfHwInfo"
                        type="button"
                        class="apply-origin"
                        title="按当前显卡自动填入推荐上限"
                        @click="resetPerfMaxToHardware"
                      >
                        推荐
                      </button>
                    </div>
                  </label>
                  <div v-if="perfHwInfo" class="hw-hint-card">
                    <div class="hw-hint-title">当前硬件</div>
                    <div class="hw-hint-gpu">{{ perfHwInfo.gpu }}</div>
                    <div class="hw-hint-meta">建议上限 {{ perfHwInfo.recommendedMaxMillion }} 万点 · 纹理上限 {{ perfHwInfo.maxTextureSize }}</div>
                  </div>
                </div>
              </div>
            </section>
          </div>

          <!-- Bottom floating status bar & transient toast -->
          <footer class="merge-footer">
            <span role="status">{{ operationHint || `${task.models.length} 个模型 · ${regions.length} 个边界` }}</span>
            <span class="guide">
              {{ viewMode === '2d' ? '2D · 左键／中键平移 · 滚轮缩放 · 点击模型行选中编辑' : viewMode === '2.5d' ? '2.5D · 左键平移 · 右键拖拽旋转与倾角 · 滚轮缩放' : '3D · WASD 移动 · +/- 调速 · 左键旋转 · 中键平移 · 滚轮缩放' }}
            </span>
          </footer>
          <div v-if="message" class="world-limit" role="status">{{ message }}</div>
        </template>
      </MergeViewport>
      <SourceRootsModal :open="sourceRootsOpen" @close="sourceRootsOpen = false" />
      <div v-if="addModalOpen" class="merge-modal-backdrop" @click.self="!addBusy && (addModalOpen = false)">
        <section class="merge-modal" role="dialog" aria-modal="true" :aria-label="addModalTargetIndex !== null ? `重选模型 ${addModalTargetIndex + 1}` : '添加合并模型'">
          <header class="merge-modal-header">
            <h2>{{ addModalTargetIndex !== null ? `重选模型（模型 ${addModalTargetIndex + 1}）` : `添加合并模型（模型 ${task.models.length + 1}）` }}</h2>
            <button type="button" :disabled="addBusy" aria-label="关闭" @click="addModalOpen = false">×</button>
          </header>
          <p class="merge-modal-desc">
            <template v-if="addModalTargetIndex !== null">请选择 {{ taskLevelCount }} 个新的 Gaussian PLY 文件（LOD 0 为最精细层）替换当前模型；将保留该模型的边界规则与位姿设置，替换后需重新合并。</template>
            <template v-else>请选择 {{ taskLevelCount }} 个与当前任务层级对应的 Gaussian PLY 文件（LOD 0 为最精细层）。</template>
          </p>
          <div class="merge-modal-source-actions">
            <button v-if="hostSourcesEnabled" type="button" class="merge-modal-host-btn" :disabled="addBusy"
              @click="addHostPickerOpen = true">从数据目录选择</button>
            <label class="modal-file-btn" :class="{ disabled: addBusy }">
              <span>选择本地文件</span>
              <input type="file" accept=".ply" multiple :disabled="addBusy" @change="selectAddModelFiles">
            </label>
            <span class="modal-file-status">
              <template v-if="addHostFiles.length">已从数据目录选择 {{ addHostFiles.length }} 个文件</template>
              <template v-else-if="addFiles.length">已选择 {{ addFiles.length }} 个本地文件</template>
              <template v-else>未选择文件</template>
            </span>
          </div>
          <ol v-if="addHostFiles.length" class="merge-modal-files">
            <li v-for="(hfile, index) in addHostFiles" :key="`${index}-${hfile.root_id}-${hfile.relative_path}`">
              <span>LOD {{ index }}：{{ hfile.name }}（{{ (hfile.bytes / 1048576).toFixed(1) }} MiB）</span>
              <button v-if="addHostFiles.length > 1" type="button" :disabled="addBusy || index === 0" @click="moveAddModelFile(index, -1)">上移</button>
              <button v-if="addHostFiles.length > 1" type="button" :disabled="addBusy || index === addHostFiles.length - 1" @click="moveAddModelFile(index, 1)">下移</button>
            </li>
          </ol>
          <ol v-else-if="addFiles.length" class="merge-modal-files">
            <li v-for="(file, index) in addFiles" :key="`${index}-${file.name}`">
              <span>LOD {{ index }}：{{ file.name }}（{{ (file.size / 1048576).toFixed(1) }} MiB）</span>
              <button v-if="addFiles.length > 1" type="button" :disabled="addBusy || index === 0" @click="moveAddModelFile(index, -1)">上移</button>
              <button v-if="addFiles.length > 1" type="button" :disabled="addBusy || index === addFiles.length - 1" @click="moveAddModelFile(index, 1)">下移</button>
            </li>
          </ol>
          <div v-if="addSelectedCount" class="merge-modal-coords">
            <h3>模型原点坐标（自动预读，可修改或全部留空）</h3>
            <div class="coordinate-fields">
              <label>EPSG<input v-model.trim="addCoordinate.epsg" inputmode="numeric" placeholder="投影 EPSG" :disabled="addBusy || addProbing"></label>
              <label v-for="(axis, idx) in ['东 X', '北 Y', '高 Z']" :key="axis">{{ axis }}
                <input v-model.trim="addCoordinate.offset[idx]" inputmode="decimal" placeholder="未知请留空" :disabled="addBusy || addProbing">
              </label>
            </div>
            <div v-if="addMismatch" class="merge-modal-convert">
              <p v-if="addProjected">目标投影 EPSG:{{ addTargetEpsg }} 原点：{{ addProjected.map(v => v.toFixed(4)).join(' / ') }}</p>
              <button type="button" :disabled="addBusy || !addProjected || addApprovedKey === addCurrentApprovalKey"
                @click="addApprovedKey = addCurrentApprovalKey">{{ addApprovedKey === addCurrentApprovalKey ? '已确认自动转换' : `确认自动转换到 EPSG:${addTargetEpsg}` }}</button>
            </div>
            <p v-if="addPreviewError" class="coordinate-warning">{{ addPreviewError }}</p>
          </div>
          <p v-if="addPreflightError && addSelectedCount" class="coordinate-warning">{{ addPreflightError }}</p>
          <p v-if="addShNotice && addSelectedCount" class="sh-mismatch-notice" role="status">{{ addShNotice }}</p>
          <div v-if="addBusy" class="create-progress" role="status">
            <span>{{ addPhase === 'uploading' ? `正在上传${addTotal ? `：${Math.round(addLoaded * 100 / addTotal)}%` : '…'}` : addPhase === 'processing' ? '服务端校验与转换中…' : '正在更新三维场景…' }}</span>
            <progress v-if="addPhase === 'uploading' && addTotal" :value="addLoaded" :max="addTotal"></progress>
            <progress v-else></progress>
          </div>
          <p v-if="addError" class="create-error">{{ addError }}</p>
          <footer class="merge-modal-footer">
            <button type="button" :disabled="addBusy" @click="addModalOpen = false">取消</button>
            <button type="button" class="merge-modal-submit" :disabled="addBusy || !!addPreflightError" @click="submitAddModel">
              {{ addBusy ? (addModalTargetIndex !== null ? '正在替换…' : '正在添加…') : addUsingHost ? (addModalTargetIndex !== null ? '从数据目录替换' : '从数据目录添加') : (addModalTargetIndex !== null ? '上传并替换' : '上传并添加') }}
            </button>
          </footer>
        </section>
      </div>
      <HostSourcePickerModal
        :open="addHostPickerOpen"
        :title="`为模型 ${addModalTargetIndex !== null ? addModalTargetIndex + 1 : task.models.length + 1} 从数据目录选择 PLY`"
        ext=".ply"
        @close="addHostPickerOpen = false"
        @confirm="applyAddHostSelection($event)"
      />
      <div v-if="reattachModalModel !== null && task.models[reattachModalModel]" class="merge-modal-backdrop" @click.self="closeReattachModal">
        <section class="merge-modal" role="dialog" aria-modal="true" :aria-label="`重新挂载模型 ${reattachModalModel + 1}`">
          <header class="merge-modal-header">
            <h2>重新挂载源模型（模型 {{ reattachModalModel + 1 }}）</h2>
            <button type="button" aria-label="关闭" @click="closeReattachModal">×</button>
          </header>
          <p class="merge-modal-desc">可一次性选择该模型目录或批量多选全部 LOD PLY（自动按原文件大小从大到小精准匹配填入，支持上移／下移调整层级），也可逐层单独选择；服务端将严格校验高斯数量与 SHA-256 指纹一致后挂回。</p>
          <div v-if="task.models[reattachModalModel].lods.length > 1" class="reattach-batch-bar">
            <button v-if="hostSourcesEnabled" type="button" :disabled="reattachBusy"
              @click="reattachHostTarget = { modelIndex: reattachModalModel!, level: null }">从数据目录批量选择</button>
            <label class="reattach-file-label">
              <span>选择整个 LOD 目录</span>
              <input type="file" webkitdirectory :disabled="reattachBusy" @change="onReattachBatchUploadChange">
            </label>
            <label class="reattach-file-label">
              <span>本地多选 PLY 文件</span>
              <input type="file" accept=".ply" multiple :disabled="reattachBusy" @change="onReattachBatchUploadChange">
            </label>
          </div>
          <div class="reattach-lod-list">
            <div v-for="(lod, level) in task.models[reattachModalModel].lods" :key="level" class="reattach-lod-row">
              <div class="reattach-lod-meta">
                <strong>LOD {{ level }}：{{ lod.name }}</strong>
                <small><template v-if="formatStorageBytes(lod.source_bytes ?? lod.bytes)">{{ formatStorageBytes(lod.source_bytes ?? lod.bytes) }} · </template>{{ lod.count.toLocaleString() }} 高斯 · {{ lod.file_available === false ? '待重新挂载' : '当前可用' }}</small>
              </div>
              <div class="reattach-lod-actions">
                <button v-if="hostSourcesEnabled" type="button" :disabled="reattachBusy"
                  @click="reattachHostTarget = { modelIndex: reattachModalModel!, level }">从数据目录选择</button>
                <label class="reattach-file-label">
                  <span>本地选择 PLY</span>
                  <input type="file" accept=".ply" :disabled="reattachBusy" @change="onReattachUploadChange(level, $event)">
                </label>
                <template v-if="task.models[reattachModalModel].lods.length > 1 && (reattachHostFiles[level] || reattachUploadFiles[level])">
                  <button type="button" :disabled="reattachBusy || level === 0" @click="moveReattachSlot(level, -1)">上移</button>
                  <button type="button" :disabled="reattachBusy || level === task.models[reattachModalModel].lods.length - 1" @click="moveReattachSlot(level, 1)">下移</button>
                  <button type="button" :disabled="reattachBusy" @click="clearReattachSlot(level)">清除</button>
                </template>
              </div>
              <p v-if="reattachHostFiles[level]" class="reattach-picked">
                已选主机文件：{{ reattachHostFiles[level].name }}（零拷贝）
                <span v-if="reattachSizeMatch(lod, level) === 'match'" class="reattach-size-tag match">大小一致</span>
                <span v-else-if="reattachSizeMatch(lod, level) === 'mismatch'" class="reattach-size-tag mismatch">大小不符</span>
              </p>
              <p v-else-if="reattachUploadFiles[level]" class="reattach-picked">
                已选本地文件：{{ reattachUploadFiles[level].name }}（{{ formatStorageBytes(reattachUploadFiles[level].size) }}）
                <span v-if="reattachSizeMatch(lod, level) === 'match'" class="reattach-size-tag match">大小一致</span>
                <span v-else-if="reattachSizeMatch(lod, level) === 'mismatch'" class="reattach-size-tag mismatch">大小不符</span>
              </p>
            </div>
          </div>
          <div v-if="reattachBusy" class="create-progress" role="status" aria-live="polite">
            <span>
              <template v-if="reattachPhase === 'precheck'">正在浏览器预检文件大小与高斯点数…</template>
              <template v-else-if="reattachPhase === 'uploading'">
                正在上传<template v-if="reattachTotal">：{{ Math.round(reattachLoaded * 100 / reattachTotal) }}%（{{ formatStorageBytes(reattachLoaded) || '0 KiB' }}／{{ formatStorageBytes(reattachTotal) }}）</template><template v-else>…</template>
              </template>
              <template v-else>服务端正在校验 SHA-256 指纹并挂载…</template>
            </span>
            <progress v-if="reattachPhase === 'uploading' && reattachTotal" :value="reattachLoaded" :max="reattachTotal"></progress>
            <progress v-else></progress>
          </div>
          <p v-if="reattachError" class="create-error" role="alert">{{ reattachError }}</p>
          <footer class="merge-modal-footer">
            <button type="button" @click="closeReattachModal">{{ reattachBusy ? '取消挂载' : '取消' }}</button>
            <button type="button" class="merge-modal-submit" :disabled="reattachBusy || !reattachPendingCount" @click="submitReattach">
              {{ reattachBusy ? '正在校验并挂载…' : `校验并挂载（${reattachPendingCount} 层）` }}
            </button>
          </footer>
        </section>
      </div>
      <HostSourcePickerModal
        :open="reattachHostTarget !== null"
        :title="reattachHostTarget ? (reattachHostTarget.level === null ? `为模型 ${reattachHostTarget.modelIndex + 1} 选择全部 LOD PLY` : `为模型 ${reattachHostTarget.modelIndex + 1} · LOD ${reattachHostTarget.level} 选择原始 PLY`) : '选择原始 PLY'"
        ext=".ply"
        @close="reattachHostTarget = null"
        @confirm="applyReattachHostSelection($event)"
      />
    </div>
    <LocalOutputDirModal
      :open="outputDirModalOpen"
      :operation="outputDirModalOperation"
      @cancel="outputDirModalOpen = false"
      @confirm="handleOutputDirConfirm"
    />
    <StreamedSogDialog
      :open="sogDialogOpen"
      :can-derive-lods="Boolean(task?.can_derive_lods)"
      :existing-lod-count="task?.existing_lod_count ?? (task?.merged_lods?.length ?? 0)"
      api-prefix="/api/v2/gaussian-merges"
      :probe-local-output-dir="probeMergeOutputDir"
      :submitting="sogDialogSubmitting"
      :external-error="sogDialogError"
      @cancel="sogDialogOpen = false"
      @confirm="handleSogDialogConfirm"
    />
  </main>
</template>

<style scoped src="./merge-workspace.css"></style>

<style scoped>
.merge-page { min-height: 100vh; padding: 0; background: #08111d; color: #edf5ff; }
.merge-entry .merge-direction { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 12px; margin: 0 0 12px; color: #adbed2; }
.merge-entry .merge-direction > span { flex: 1 1 400px; }
.merge-entry .merge-direction label { display: flex; align-items: center; gap: 6px; margin: 0; white-space: nowrap; }
.merge-entry .merge-direction :is(select, button) { margin: 0; }
.merge-model-grid { display: grid; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.merge-entry .model-input { margin: 0; box-shadow: none; }
.merge-entry .model-input h3.entry-model-heading { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 0 0 12px; font-size: 16px; }
.merge-entry .entry-model-title { display: inline-flex; align-items: center; gap: 8px; }
.merge-page .merge-entry .entry-remove-model-btn { height: 28px; padding: 0 10px; font-size: 12px; }
.merge-model-mark { display: grid; place-items: center; width: 28px; height: 28px; flex: none; border-radius: 6px; color: #08111d; background: var(--entry-accent); font-weight: 700; }
.merge-entry .model-input-content { grid-template-columns: minmax(0, 1fr); }
.merge-entry .model-files { display: grid; gap: 10px; }
.merge-entry .model-files input[type=file] { box-sizing: border-box; width: 100%; margin: 0; padding: 0; border: 0; background: transparent; }
.merge-entry .model-files input[type=file]::file-selector-button { margin-right: 10px; padding: 7px 11px; border: 1px solid #385574; border-radius: 6px; color: #78d6b8; background: #122238; cursor: pointer; }
.merge-page .merge-entry .entry-danger-btn { border-color: #593540; background: #1b1620; color: #fca5a5; }
.merge-page .merge-entry .entry-danger-btn:not(:disabled):hover { border-color: #f87171; background-color: #2c1820; color: #fecaca; box-shadow: 0 0 0 1px #f871713d, 0 3px 10px #0004; }
.merge-entry label.entry-file-btn.disabled { opacity: .48; cursor: not-allowed; pointer-events: none; }
.merge-create-footer { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 12px; margin-top: 12px; padding-top: 12px; border-top: 1px solid #29394e; }
.merge-model-controls { display: flex; flex-wrap: wrap; align-items: start; gap: 6px; }
.merge-model-controls button { margin: 0; }
.merge-create-submit { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 8px; }
.merge-create-submit p { max-width: 400px; margin: 0; color: #adbed2; }
.merge-create-submit button { min-width: 190px; margin: 0; }
.merge-history-card .merge-history-list li { margin: 0; }
.merge-history-card .merge-history-list li > span { margin: 2px 0; }
.merge-task-page { height: 100vh; min-height: 0; padding: 0; display: flex; flex-direction: column; overflow: hidden; font-size: 14px; line-height: 1.45; }
.merge-task-page > [role=status] { position: absolute; z-index: 10; right: 16px; bottom: 16px; margin: 0; padding: 8px 12px; background: #173c32; border: 1px solid #4dbb92; border-radius: 6px; }
a { color: #78d6b8; } .merge-workspace { display: grid; grid-template-columns: minmax(340px, 420px) minmax(0, 1fr); gap: 16px; }
.merge-task-page .merge-workspace { flex: 1; min-height: 0; grid-template-columns: 320px minmax(0, 1fr); gap: 0; }
.merge-task-page .merge-panel { min-width: 0; min-height: 0; border: 0; border-radius: 0; }
.merge-task-page .controls { max-height: none; overflow: auto; padding: 12px; border-right: 1px solid #29394e; scrollbar-width: thin; scrollbar-color: #48617b #132235; }
.merge-task-page .controls::-webkit-scrollbar { width: 8px; }
.merge-task-page .controls::-webkit-scrollbar-track { background: #132235; }
.merge-task-page .controls::-webkit-scrollbar-thumb { border: 2px solid #132235; border-radius: 8px; background: #48617b; }
.merge-task-page .controls h2 { margin: 0 0 14px; font-size: 18px; line-height: 1.3; }
.merge-task-page .scene { position: relative; display: flex; flex-direction: column; overflow: hidden; padding: 0; }
.merge-task-page .scene .merge-viewport { flex: 1; min-height: 0; }
.region-editor { position: absolute; z-index: 5; top: 86px; right: 12px; left: auto; width: min(420px, calc(100% - 24px)); max-height: calc(100% - 102px); overflow-y: auto; padding: 12px; background: #17283df2; border: 1px solid #385574; border-radius: 8px; box-shadow: 0 12px 30px #0008; scrollbar-width: thin; scrollbar-color: #48617b #132235; }
.region-editor.with-operation-hint { max-height: calc(100% - 142px); }
.region-editor::-webkit-scrollbar { width: 6px; }
.region-editor::-webkit-scrollbar-track { background: #132235; }
.region-editor::-webkit-scrollbar-thumb { background: #48617b; border-radius: 6px; }
.region-editor ol { padding-left: 20px; } .region-editor li { margin: 8px 0; }
.region-model-actions { display: grid; gap: 6px; }
.region-model-actions label { display: grid; grid-template-columns: 62px minmax(0, 1fr); gap: 6px; align-items: center; }
.region-model-actions select { min-width: 0; margin: 0; }
.region-detail { padding: 8px; background: #102036; }
.region-coordinate-mode { display: flex; align-items: center; gap: 8px; margin-top: 10px; }
.region-coordinate-hint { margin: 4px 0 8px; color: #adbed2; font-size: 12px; }
.region-vertex-row { display: grid; grid-template-columns: 46px minmax(0, 1fr) minmax(0, 1fr); gap: 6px; align-items: center; }
.region-vertex-header { color: #adbed2; font-size: 12px; }
.region-vertex-row input { width: 100%; min-width: 0; box-sizing: border-box; margin: 2px 0; font-size: 13px; }
.region-editor button.active { border-color: #65d9b4; color: #65d9b4; }
.region-editor-actions { display: flex; gap: 8px; }
.region-editor-actions button { flex: 1; min-width: 0; }
.merge-history-list li { margin: 10px 0; overflow-wrap: anywhere; }
.merge-history-list li > span, .merge-history-list li > small { display: block; }
.merge-history-list li > small { color: #adbed2; }
.merge-panel { padding: 20px; border: 1px solid #385574; border-radius: 12px; background: #17283d; }
.create-progress { display: grid; gap: 8px; max-width: 560px; margin: 10px 5px 16px; padding: 12px; border: 1px solid #385574; border-radius: 8px; background: #102036; color: #c7e8df; }
.create-progress progress { width: 100%; accent-color: #65d9b4; }
.create-error { color: #ffad9f; overflow-wrap: anywhere; }
.controls { max-height: calc(100vh - 110px); overflow: auto; } .model-input { padding: 12px; border: 1px solid #385574; margin: 12px 0; }
.merge-task-page .model-input { padding: 10px; margin: 8px 0; }
.merge-task-page .controls > .model-input:first-child { margin-top: 0; }
.model-input.selected { border-color: #65d9b4; }
.model-coordinate-rules { display: grid; gap: 2px; }
.reset-model-position { display: block; width: calc(100% - 16px); margin: 12px 8px 5px; }
.model-input h3 { display: flex; align-items: center; gap: 8px; }
.merge-task-page .model-input h3 { margin: 2px 0 8px; font-size: 16px; line-height: 1.35; }
.merge-task-page .model-input p { margin: 10px 0; color: #adbed2; font-size: 13px; line-height: 1.45; overflow-wrap: anywhere; }
.merge-task-page .model-input button, .merge-task-page .model-input input,
.merge-task-page .model-input select { font-size: 14px; }
.model-card-color { display: inline-block; width: 12px; height: 12px; flex: none; border-radius: 50%; }
.model-preview-row { display: flex; align-items: center; gap: 8px; min-height: 38px; max-width: 100%; white-space: nowrap; }
.scene-preview-section { display: flex; align-items: center; gap: 6px; }
.scene-toolbar-divider { flex: none; width: 1px; height: 26px; margin: 0 2px; background: #49627b; }
.scene-preview-actions { display: flex; align-items: center; gap: 8px; min-height: 34px; }
.scene-result-actions { display: flex; align-items: center; gap: 6px; }
.scene-preview-action-group { display: flex; align-items: center; gap: 5px; white-space: nowrap; }
.scene-preview-action-group > span, .scene-preview-action-group > label { color: #a9c5da; font-size: 13px; }
.scene-preview-action-group > select { width: 84px; min-width: 0; margin: 0; }
.scene-preview-action-group > button { margin: 0; }
.scene-preview-action-group button[aria-pressed="true"] { border-color: #65d9b4; color: #65d9b4; }
.preview-loading, .preview-note { color: #a9c5da; font-size: 12px; }
.preview-note { padding: 0 4px; }
.merged-preview-label { padding: 8px 12px; border: 1px solid #65d9b4; border-radius: 6px; background: #173c32; color: #c7f5e6; }
.model-preview-name { display: inline-flex; align-items: center; gap: 6px; min-width: 76px; }
.model-preview-row button[aria-pressed="false"] { color: #9babc0; }
.target-origin { padding: 7px; margin-top: 6px; background: #102036; border-radius: 6px; }
.target-origin-actions { display: flex; gap: 4px; }
.target-origin-actions button { flex: 1; min-width: 0; margin: 4px 0; }
.origin-mode { display: flex; gap: 4px; }
.origin-mode button { flex: 1; min-width: 0; margin: 3px 0; padding: 6px 3px; font-size: 13px; white-space: nowrap; }
.origin-mode button.active { border-color: #65d9b4; color: #65d9b4; }
.merge-confirm { margin-top: 16px; padding: 12px; border: 1px solid #385574; border-radius: 8px; background: #102036; }
.merge-task-page .merge-confirm h2 { margin-bottom: 10px; }
.merge-sh-select { display: flex; align-items: center; gap: 8px; margin: 8px 5px; white-space: nowrap; }
.merge-sh-select select { flex: 1; min-width: 0; margin: 0; }
.external-output-path { margin: 6px 5px; font-size: 12px; color: #8fe3c4; word-break: break-all; }
.external-output-path.unavailable { color: #ff9f87; }
.merge-task-page .merge-workflow-action { display: block; box-sizing: border-box; width: calc(100% - 10px); margin: 8px 5px; text-align: center; }
.merge-level { display: grid; gap: 4px; padding: 8px 0; border-top: 1px solid #385574; }
.merge-level progress { width: 100%; }
.merge-action-progress { display: grid; gap: 5px; margin: 4px 5px 10px; color: #b9d9e6; font-size: 12px; }
.merge-action-progress progress { width: 100%; accent-color: #65d9b4; }
.merge-level-status { display: flex; align-items: center; gap: 8px; }
.merge-level-status button { margin: 0; padding: 3px 8px; font-size: 13px; }
.model-input label:not(.entry-file-btn) { display: inline-block; margin-right: 8px; } .model-input input[type=number] { width: 90px; appearance: textfield; -moz-appearance: textfield; }
.model-input input[type=number]::-webkit-inner-spin-button, .model-input input[type=number]::-webkit-outer-spin-button { margin: 0; -webkit-appearance: none; }
.model-input .model-coordinate-rules label { display: grid; grid-template-columns: 80px minmax(0, 1fr); align-items: center; min-width: 0; margin: 0; white-space: nowrap; }
.model-input .model-coordinate-rules select, .model-input .model-coordinate-rules input[type=number] { width: 100%; min-width: 0; box-sizing: border-box; margin: 2px 0; }
.model-input .target-origin > label { display: grid; grid-template-columns: 48px minmax(0, 1fr); align-items: center; margin: 0; }
.target-origin > label input { width: 100%; min-width: 0; box-sizing: border-box; margin: 2px 0; }
.model-input .coordinate-fields label { display: grid; grid-template-columns: 48px minmax(0, 1fr); align-items: center; margin: 0; white-space: nowrap; }
.model-input .coordinate-fields input { width: 100%; min-width: 0; box-sizing: border-box; margin: 2px 0; }
.model-input .model-corrections { display: grid; gap: 2px; margin-top: 4px; }
.model-input .model-corrections label.model-correction { display: grid; grid-template-columns: 80px minmax(0, 1fr); align-items: center; gap: 6px; min-width: 0; margin: 0; font-size: 13px; white-space: nowrap; }
.model-input .model-corrections label.model-correction input[type=number] { width: 100%; min-width: 0; box-sizing: border-box; margin: 1px 0; padding: 5px 7px; }
.registration-matrix-editor { margin: 10px 0; padding: 8px; border: 1px solid #385574; border-radius: 6px; font-size: 12px; }
.registration-matrix-editor summary { cursor: pointer; font-weight: 600; }
.registration-matrix-editor p { margin: 8px 0; color: #adbed2; }
.registration-matrix-editor label { display: block; }
.registration-matrix-editor textarea { display: block; box-sizing: border-box; width: 100%; resize: vertical; margin: 6px 0; padding: 8px; border: 1px solid #385574; border-radius: 6px; color: #edf5ff; background: #122238; font: 12px/1.4 monospace; }
.model-input-content { display: grid; grid-template-columns: minmax(0, 9fr) minmax(0, 11fr); align-items: start; gap: 16px; }
.model-input-content:not(:has(.coordinate-preview)) { grid-template-columns: 1fr; }
.model-files { min-width: 0; }
.model-files input[type=file] { margin-top: 0; }
.model-files ol { padding-left: 24px; }
.coordinate-preview { min-width: 0; padding: 8px 12px; border: 1px solid #29394e; border-radius: 6px; background: #102036; }
.coordinate-table-scroll { max-width: 100%; overflow-x: auto; }
.coordinate-preview table { width: 100%; border-collapse: collapse; font-size: 12px; }
.coordinate-preview th, .coordinate-preview td { padding: 6px; border-bottom: 1px solid #385574; text-align: left; white-space: nowrap; }
.coordinate-origin-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 2px 16px; margin-top: 14px; }
.coordinate-fields { display: grid; gap: 2px; }
.coordinate-origin-grid > .coordinate-fields, .coordinate-conversion { display: grid; grid-row: span 5; grid-template-rows: subgrid; align-items: center; min-width: 0; }
.model-input .coordinate-title { color: inherit; }
.coordinate-conversion { font-size: 13px; }
.model-input .coordinate-conversion label { display: grid; grid-template-columns: max-content minmax(0, 1fr); align-items: center; gap: 8px; margin: 0; }
.coordinate-conversion select, .coordinate-conversion button { box-sizing: border-box; width: 100%; margin: 2px 0; }
.coordinate-origin-grid > .coordinate-warning { grid-column: 1 / -1; }
.coordinate-warning { color: #ffbd80; }
.sh-mismatch-notice { margin: 8px 0; padding: 8px 10px; border: 1px solid rgba(251, 191, 36, 0.38); border-radius: 6px; background: rgba(245, 158, 11, 0.1); color: #fde68a; font-size: 12px; line-height: 1.5; }
.model-input strong { color: #ff9b91; }
.merge-entry button, .merge-entry select, .merge-entry input { margin: 5px; padding: 7px; color: #edf5ff; background: #122238; border: 1px solid #385574; border-radius: 6px; }
.merge-entry button { cursor: pointer; transition: border-color .16s ease, background-color .16s ease, box-shadow .16s ease, transform .16s ease; } .merge-entry button:disabled { opacity: .5; cursor: default; }
@media (hover: hover) { .merge-entry button:not(:disabled):hover { border-color: #65d9b4; background-color: #1b3a4b; box-shadow: 0 0 0 1px #65d9b43d, 0 3px 10px #0004; transform: translateY(-1px); } }
.merge-add-model-btn { width: 100%; margin: 0 0 10px; padding: 9px 12px; border: 1px dashed #65d9b4; border-radius: 7px; background: #102a38; color: #78e6a2; font-weight: 600; }
.merge-modal-backdrop { position: fixed; inset: 0; z-index: 40; display: grid; place-items: center; padding: 16px; background: #040a12b8; }
.merge-modal { box-sizing: border-box; width: min(520px, 100%); max-height: 90vh; overflow-y: auto; padding: 18px; border: 1px solid #3f6082; border-radius: 10px; background: #0e1e31; box-shadow: 0 18px 48px #000b; }
.merge-modal-header { display: flex; align-items: center; justify-content: space-between; margin-bottom: 10px; }
.merge-modal-header h2 { margin: 0; font-size: 17px; }
.merge-modal-header button { margin: 0; padding: 4px 10px; }
.merge-modal-desc { margin: 0 0 10px; font-size: 13px; color: #adbed2; }
.merge-modal-source-actions { display: flex; flex-direction: column; gap: 8px; margin-bottom: 10px; }
.merge-modal-host-btn { align-self: flex-start; margin: 0; padding: 7px 12px; border-color: #4f799e; background: #142a42; color: #9eead0; font-size: 13px; }
.merge-modal input[type=file] { box-sizing: border-box; width: 100%; margin: 0; border-style: dashed; }
.merge-modal-files { margin: 0 0 12px; padding-left: 20px; font-size: 13px; }
.merge-modal-files li { margin: 4px 0; }
.merge-modal-coords { padding: 10px 12px; margin-bottom: 10px; border: 1px solid #2e4963; border-radius: 8px; background: #091727; }
.merge-modal-coords h3 { margin: 0 0 8px; font-size: 13px; color: #c7daec; }
.merge-modal-coords .coordinate-fields label { display: grid; grid-template-columns: 52px minmax(0, 1fr); align-items: center; margin: 2px 0; font-size: 13px; }
.merge-modal-coords .coordinate-fields input { width: 100%; box-sizing: border-box; margin: 2px 0; }
.merge-modal-convert { margin-top: 8px; font-size: 13px; color: #c7daec; }
.merge-modal-convert p { margin: 0 0 6px; }
.merge-modal-footer { display: flex; justify-content: flex-end; gap: 8px; margin-top: 14px; }
.merge-modal-footer button { margin: 0; }
.merge-modal-submit { border-color: #65d9b4; background: #143a33; color: #d8fff0; }
.scene canvas { display: block; max-width: 100%; height: auto; margin: auto; cursor: crosshair; border: 1px solid #385574; }
@media (max-width: 950px) { .model-input-content { grid-template-columns: 1fr; } }
@media (max-width: 1050px) { .coordinate-origin-grid { grid-template-columns: 1fr; } }
@media (max-width: 900px) {
  .merge-entry .merge-direction > span { flex-basis: 100%; }
}
.history-storage-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.merge-release-btn { margin: 0; }
.storage-badge { box-sizing: border-box; display: inline-flex; align-items: center; justify-content: center; height: 34px; padding: 0 12px; border-radius: 7px; font-size: 13px; font-weight: 500; line-height: 1; white-space: nowrap; }
.storage-badge.released { background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(52, 211, 153, 0.35); color: #86efac; }
.storage-badge.partial { background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(251, 191, 36, 0.38); color: #fde68a; }
.model-card-heading { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.model-card-heading-actions { display: inline-flex; align-items: center; gap: 6px; }
.model-replace-btn { margin: 0; padding: 2px 8px; border-color: rgba(96, 165, 250, 0.42); background: rgba(59, 130, 246, 0.14); color: #bfdbfe; font-size: 11px; line-height: 1.4; }
.model-delete-btn { margin: 0; padding: 2px 8px; border-color: rgba(248, 113, 113, 0.35); background: rgba(239, 68, 68, 0.12); color: #fca5a5; font-size: 11px; line-height: 1.4; }
.merge-task-page .model-input .model-replace-btn,
.merge-task-page .model-input .model-delete-btn { font-size: 11px; }
.model-source-badge { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: 11px; font-weight: 500; }
.model-source-badge.ready { background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(52, 211, 153, 0.35); color: #86efac; }
.model-source-badge.missing { background: rgba(245, 158, 11, 0.14); border: 1px solid rgba(251, 191, 36, 0.38); color: #fde68a; }
.model-reattach-bar { display: flex; flex-direction: column; align-items: stretch; gap: 6px; margin: 6px 0 8px; padding: 8px 10px; border: 1px solid rgba(251, 191, 36, 0.35); border-radius: 8px; background: rgba(245, 158, 11, 0.08); font-size: 12px; color: #fde68a; }
.model-reattach-info { display: flex; flex-direction: column; gap: 4px; }
.model-reattach-lods { margin: 0; padding-left: 16px; display: flex; flex-direction: column; gap: 2px; color: #fef3c7; }
.model-reattach-btn { align-self: flex-start; margin: 0; padding: 4px 10px; border-color: rgba(251, 191, 36, 0.55); background: rgba(245, 158, 11, 0.18); color: #fef3c7; font-size: 12px; }
.reattach-lod-list { display: flex; flex-direction: column; gap: 10px; margin: 10px 0 12px; max-height: 46vh; overflow-y: auto; }
.reattach-lod-row { padding: 10px 12px; border: 1px solid #2e4963; border-radius: 8px; background: #091727; }
.reattach-lod-meta { display: flex; flex-direction: column; gap: 2px; margin-bottom: 8px; font-size: 13px; }
.reattach-lod-meta small { color: #9fb7ce; font-size: 12px; }
.reattach-lod-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.reattach-lod-actions button { margin: 0; }
.reattach-file-label { display: inline-flex; align-items: center; padding: 5px 10px; border: 1px solid #385574; border-radius: 6px; background: #122238; color: #d6e9ff; font-size: 13px; cursor: pointer; }
.reattach-file-label input[type=file] { display: none; }
.reattach-batch-bar { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 10px; padding: 8px 10px; border: 1px dashed #385574; border-radius: 8px; background: #091727; }
.reattach-batch-bar button { margin: 0; }
.reattach-picked { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; margin: 6px 0 0; font-size: 12px; color: #86efac; }
.reattach-size-tag { padding: 1px 6px; border-radius: 999px; font-size: 11px; }
.reattach-size-tag.match { background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(52, 211, 153, 0.4); color: #86efac; }
.reattach-size-tag.mismatch { background: rgba(245, 158, 11, 0.16); border: 1px solid rgba(251, 191, 36, 0.45); color: #fde68a; }
</style>
