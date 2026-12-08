<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import { useWorkspaceStore } from '../../stores/workspace-store';
import TransformEditor from '../../components/home/TransformEditor.vue';
import ModuleTopbar from '../../components/ModuleTopbar.vue';
import HostSourcePickerModal, { type PickedHostFile } from '../../components/HostSourcePickerModal.vue';
import SingleModelViewport from './SingleModelViewport.vue';
import './streaming-workbench.css';
import '../../styles/module-entry.css';
import type { TransformParameters } from '../../coordinate-math';
import { pickDirectory } from '../../shared/directory-selection';
import { formatTaskTime } from '../../shared/task-time';
import { listSourceRoots } from '../../api/merge-api';
import { createStreamingTask, createStreamingTaskFromSources, downloadStreamingCache, generateStreamedCache,
  listStreamingTasks, loadStreamingTask, pickStreamingOutputDir, saveStreamingTransform, type StreamingInputKind,
  releaseStreamingSource, retainStreamingSource, type StreamingTask } from '../../api/streaming-api';
import StreamedSogDialog, { type StreamedSogConfirmPayload } from '../../components/StreamedSogDialog.vue';

const route = useRoute();
const router = useRouter();
const workspace = useWorkspaceStore();
const kind = ref<StreamingInputKind>('single');
const selected = ref<File[]>([]);
const hostSourcesEnabled = ref(false);
const hostPickerOpen = ref(false);
const hostFiles = ref<PickedHostFile[]>([]);
const paths = ref<string[]>([]);
const tasks = ref<StreamingTask[]>([]);
const task = ref<StreamingTask | null>(null);
const transform = ref<TransformParameters>({ translation: [0, 0, 0], rotation_degrees: [0, 0, 0], scale: [1, 1, 1] });
const busy = ref(false);
const historyOpen = ref(false);
const message = ref('');
let toastTimer: ReturnType<typeof setTimeout> | undefined;
const fallbackDirectoryInput = ref<HTMLInputElement>();
const downloadHandles = new Map<string, Awaited<ReturnType<typeof downloadStreamingCache>>>();
const downloads = ref<Record<string, { received: number; status: 'downloading' | 'ready' | 'failed'; error: string }>>({});
const downloadState = computed(() => task.value ? downloads.value[task.value.task_id] : undefined);
let timer: ReturnType<typeof setInterval> | undefined;
let loadedTaskId = '';

function choose(event: Event) {
  hostFiles.value = [];
  const files = Array.from((event.target as HTMLInputElement).files ?? []);
  selected.value = files;
  paths.value = files.map(file => (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name);
  if (kind.value === 'lod_group') {
    const numbered = files.map((file, index) => ({ file, path: paths.value[index] }));
    numbered.sort((a, b) => b.file.size - a.file.size);
    selected.value = numbered.map(item => item.file);
    paths.value = numbered.map(item => item.path);
  }
}
function applyHostSelection(picked: PickedHostFile[]) {
  hostPickerOpen.value = false;
  if (!picked.length) return;
  selected.value = [];
  paths.value = [];
  hostFiles.value = kind.value === 'lod_group'
    ? [...picked].sort((a, b) => (b.bytes ?? 0) - (a.bytes ?? 0))
    : [picked[0]];
}
function moveHost(index: number, direction: number) {
  const target = index + direction;
  if (target < 0 || target >= hostFiles.value.length) return;
  const copy = [...hostFiles.value];
  [copy[index], copy[target]] = [copy[target], copy[index]];
  hostFiles.value = copy;
}
const hostPickerExt = computed(() => kind.value === 'lod_group' ? '.ply' : kind.value === 'dataset' ? '.zip' : '.ply,.spz,.sog');
function refreshSourceRootsFlag() {
  void listSourceRoots().then(res => { hostSourcesEnabled.value = Boolean(res.enabled); }).catch(() => { hostSourcesEnabled.value = false; });
}
async function chooseDirectory() {
  try {
    const selection = await pickDirectory(
      () => fallbackDirectoryInput.value?.click(),
      (count, name) => {
        message.value = count > 0 ? `正在扫描目录「${name}」（已读取 ${count} 个文件）…` : `正在扫描目录「${name}」…`;
      },
    );
    if (!selection) return;
    selected.value = selection.files;
    paths.value = selection.paths;
    message.value = selection.files.length ? '' : '所选目录中没有文件';
  } catch (error) { fail(error); }
}
function cacheProgress(value: number | null): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 && value <= 100 ? value : undefined;
}
function taskStatusLabel(value: StreamingTask['status']): string {
  return { queued: '排队中', preparing: '准备中', ready: '已就绪', failed: '失败' }[value];
}
function cacheStatusLabel(value: StreamingTask['cache_status']): string {
  return { not_requested: '未生成', queued: '排队中', converting: '生成中', ready: '已完成', failed: '失败' }[value];
}
function move(index: number, direction: number) {
  const target = index + direction;
  if (target < 0 || target >= selected.value.length) return;
  [selected.value[index], selected.value[target]] = [selected.value[target], selected.value[index]];
  [paths.value[index], paths.value[target]] = [paths.value[target], paths.value[index]];
}
function fail(error: unknown) { message.value = error instanceof Error ? error.message : String(error); }
function notify(value: string) { message.value = ''; message.value = value; }
watch(message, value => {
  if (toastTimer) clearTimeout(toastTimer);
  if (value) toastTimer = setTimeout(() => { message.value = ''; }, 5000);
}, { flush: 'sync' });
async function refresh() {
  try {
    tasks.value = await listStreamingTasks(workspace.workspaceId);
    const id = route.params.taskId;
    if (typeof id === 'string') {
      task.value = await loadStreamingTask(id);
      if (loadedTaskId !== id) {
        transform.value = task.value.business_transform;
        loadedTaskId = id;
      }
    } else { task.value = null; loadedTaskId = ''; }
  } catch (error) { fail(error); }
}
async function submit() {
  if (!selected.value.length && !hostFiles.value.length) { message.value = '请先选择文件'; return; }
  busy.value = true; message.value = '';
  try {
    const created = hostFiles.value.length
      ? await createStreamingTaskFromSources({
        workspace_id: workspace.workspaceId,
        input_kind: kind.value,
        files: hostFiles.value.map(f => ({ root_id: f.root_id, relative_path: f.relative_path })),
        business_transform: transform.value,
      })
      : await createStreamingTask({ kind: kind.value, workspaceId: workspace.workspaceId,
        file: kind.value === 'single' || (kind.value === 'dataset' && selected.value.length === 1 && selected.value[0].name.toLowerCase().endsWith('.zip')) ? selected.value[0] : undefined,
        files: kind.value === 'lod_group' || (kind.value === 'dataset' && !selected.value[0].name.toLowerCase().endsWith('.zip')) ? selected.value : undefined,
        paths: paths.value, transform: transform.value });
    await router.push({ name: 'streaming-task', params: { taskId: created.task_id } });
    await refresh();
  } catch (error) { fail(error); }
  finally { busy.value = false; }
}
let transformSaves = Promise.resolve();
watch(transform, value => {
  const id = task.value?.task_id;
  if (!id || loadedTaskId !== id || route.params.taskId !== id) return;
  const snapshot = JSON.parse(JSON.stringify(value)) as TransformParameters;
  transformSaves = transformSaves.then(async () => {
    try { await saveStreamingTransform(id, snapshot); }
    catch (error) { notify(`业务矩阵自动保存失败：${error instanceof Error ? error.message : String(error)}，请重新编辑后重试`); }
  });
}, { deep: true, flush: 'sync' });
const sogDialogOpen = ref(false);
const sogDialogSubmitting = ref(false);
const sogDialogError = ref('');

async function probeStreamingOutputDir(): Promise<boolean> {
  if (!task.value) return false;
  const cap = await pickStreamingOutputDir(task.value.task_id);
  return Boolean(cap.supported);
}

function generate() {
  if (!task.value) return;
  sogDialogError.value = '';
  sogDialogOpen.value = true;
}

async function handleSogDialogConfirm(payload: StreamedSogConfirmPayload) {
  if (!task.value) return;
  sogDialogSubmitting.value = true;
  sogDialogError.value = '';
  busy.value = true; message.value = '';
  try {
    let outputGrant: string | null = null;
    if (payload.directory) {
      const granted = await pickStreamingOutputDir(task.value.task_id, payload.directory);
      if (!granted.grant_token) {
        throw new Error('未能获取所选保存目录的写入授权，请重新选择目录');
      }
      outputGrant = granted.grant_token;
    }
    task.value = await generateStreamedCache(task.value.task_id, {
      backend: payload.backend,
      quality: payload.quality,
      lod_levels: payload.lodLevels,
      output_grant: outputGrant,
    });
    sogDialogOpen.value = false;
  }
  catch (error) {
    sogDialogError.value = error instanceof Error ? error.message : String(error);
  }
  finally {
    sogDialogSubmitting.value = false;
    busy.value = false;
  }
}
async function download() {
  if (!task.value) return;
  const current = task.value;
  downloads.value[current.task_id] = { received: 0, status: 'downloading', error: '' };
  const state = downloads.value[current.task_id];
  busy.value = true; message.value = '';
  try {
    await downloadStreamingCache(current.task_id, current.filename, {
      handle: downloadHandles.get(current.task_id),
      onHandle: handle => { downloadHandles.set(current.task_id, handle); },
      onProgress: received => { state.received = received; },
    });
    downloadHandles.delete(current.task_id);
    state.status = 'ready';
    notify('流式数据下载完成');
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError' && !downloadHandles.has(current.task_id)) {
      delete downloads.value[current.task_id];
      return;
    }
    state.status = 'failed';
    state.error = `下载失败：${error instanceof Error ? error.message : String(error)}。残缺文件未保存，可从头重试。`;
  }
  finally { busy.value = false; }
}
async function retain() {
  if (!task.value) return;
  busy.value = true; message.value = '';
  try { task.value = await retainStreamingSource(task.value.task_id); message.value = '已延长保留 24 小时'; }
  catch (error) { fail(error); } finally { busy.value = false; }
}
async function releaseTask(targetId: string) {
  if (!confirm('不会删除您本地的原始文件，仅清理任务内上传的模型副本与中间缓存，已生成的流式输出会保留。是否继续？')) return;
  busy.value = true; message.value = '';
  try {
    const updated = await releaseStreamingSource(targetId);
    if (task.value?.task_id === targetId) task.value = updated;
    await refresh();
    message.value = '已释放任务空间';
  }
  catch (error) { fail(error); } finally { busy.value = false; }
}
async function release() {
  if (!task.value) return;
  await releaseTask(task.value.task_id);
}
watch(() => route.params.taskId, refresh);
onMounted(() => {
  void refresh();
  refreshSourceRootsFlag();
  window.addEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
  timer = setInterval(() => { void refresh(); }, 2500);
});
onUnmounted(() => {
  window.removeEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
  if (timer) clearInterval(timer);
  if (toastTimer) clearTimeout(toastTimer);
});
</script>

<template>
  <main class="streaming-page" :class="{ 'streaming-workbench': task }">
    <ModuleTopbar title="高斯流式数据处理" mark="S"><template #actions>
      <button type="button" @click="historyOpen = !historyOpen" :aria-expanded="historyOpen">历史任务</button>
      <RouterLink v-if="task" to="/streaming">新建任务</RouterLink>
    </template></ModuleTopbar>
    <div v-if="!task" class="module-entry-content module-entry-single streaming-entry">
    <div class="module-entry-intro"><h1>创建高斯流式任务</h1><p>导入模型或按精细到粗略排序的 LOD 文件组，生成 LOD 流式数据。</p></div>
    <p v-if="message" class="page-message" role="status">{{ message }}</p>
    <section class="module-entry-card new-task-panel">
      <h2>新建任务</h2>
      <div class="module-entry-tile streaming-upload-tile">
      <label class="entry-kind-label"><span>输入方式</span>
        <select v-model="kind" @change="selected = []; hostFiles = []; paths = []">
          <option value="single">单个高斯文件</option><option value="dataset">完整数据集目录或 ZIP</option>
          <option value="lod_group">已有 LOD 文件组</option>
        </select>
      </label>
      <div class="entry-action-bar">
        <button v-if="hostSourcesEnabled" type="button" class="entry-primary-btn" title="直接读取本机数据目录" @click="hostPickerOpen = true">从数据目录选择</button>
        <label v-if="kind === 'single'" class="entry-file-btn" title="会复制上传到项目目录">
          <span>选择本地文件</span>
          <input type="file" accept=".ply,.spz,.sog" @change="choose">
        </label>
        <label v-else-if="kind === 'lod_group'" class="entry-file-btn" title="会复制上传到项目目录">
          <span>选择本地 PLY</span>
          <input type="file" multiple accept=".ply" @change="choose">
        </label>
        <template v-else>
          <label class="entry-file-btn" title="会复制上传到项目目录">
            <span>选择 ZIP 文件</span>
            <input type="file" accept=".zip" @change="choose">
          </label>
          <button type="button" title="会复制上传到项目目录" @click="hostFiles = []; chooseDirectory()">选择数据集目录</button>
          <input ref="fallbackDirectoryInput" hidden type="file" webkitdirectory multiple @change="choose">
        </template>
        <span class="entry-action-status">
          <template v-if="hostFiles.length">已选 {{ hostFiles.length }} 个文件：{{ hostFiles[0].name }}</template>
          <template v-else-if="selected.length">已选 {{ selected.length }} 个文件</template>
          <template v-else>未选择文件</template>
        </span>
      </div>
      <ol v-if="kind === 'lod_group' && hostFiles.length">
        <li v-for="(file, index) in hostFiles" :key="file.relative_path">
          LOD {{ index }}：{{ file.name }}
          <button type="button" :disabled="index === 0" @click="moveHost(index, -1)">上移</button>
          <button type="button" :disabled="index === hostFiles.length - 1" @click="moveHost(index, 1)">下移</button>
        </li>
      </ol>
      <ol v-else-if="kind === 'lod_group' && selected.length">
        <li v-for="(file, index) in selected" :key="file.name + index">
          LOD {{ index }}：{{ file.name }}
          <button type="button" :disabled="index === 0" @click="move(index, -1)">上移</button>
          <button type="button" :disabled="index === selected.length - 1" @click="move(index, 1)">下移</button>
        </li>
      </ol>
      <p v-if="hostFiles.length">已从数据目录选择 {{ hostFiles.length }} 个文件：{{ hostFiles[0].name }}<template v-if="hostFiles.length > 1"> 等</template>。<template v-if="kind === 'lod_group'">LOD 0 为最精细层，请确认顺序。</template></p>
      <p v-else-if="selected.length">已选择 {{ selected.length }} 个文件。<template v-if="kind === 'lod_group'">LOD 0 为最精细层，请确认顺序。</template></p>
      </div>
      <TransformEditor model="a" v-model="transform" external-feedback @notify="notify" />
      <button class="create-task-action" type="button" :disabled="busy || (!selected.length && !hostFiles.length)" @click="submit">{{ hostFiles.length ? '创建任务' : '上传并创建任务' }}</button>
    </section>
    <HostSourcePickerModal
      :open="hostPickerOpen"
      title="从数据目录选择模型文件"
      :ext="hostPickerExt"
      @close="hostPickerOpen = false"
      @confirm="applyHostSelection($event)"
    />
    </div>
    <section v-else class="streaming-panel task-workspace">
      <aside class="task-sidebar">
      <h2>{{ task.filename }}</h2>
      <p>模型状态：{{ task.status }}；流式数据：{{ task.cache_status }}<span v-if="cacheProgress(task.cache_progress) !== undefined">（{{ cacheProgress(task.cache_progress) }}%）</span></p>
      <progress v-if="task.cache_status === 'queued' || task.cache_status === 'converting'"
        aria-label="流式数据生成进度" :value="cacheProgress(task.cache_progress)" max="100" />
      <p v-if="task.metadata">原始点数：{{ task.metadata.source_point_count.toLocaleString() }}；预览点数：{{ task.metadata.preview_point_count.toLocaleString() }}</p>
      <TransformEditor model="a" v-model="transform" external-feedback @notify="notify" />
      <button v-if="task.cache_status === 'ready'" type="button" :disabled="busy" @click="download">{{ downloadState?.status === 'failed' ? '重新下载 ZIP' : '下载 ZIP' }}</button>
      <p v-if="downloadState">已接收 {{ downloadState.received.toLocaleString() }} 字节（{{ (downloadState.received / 1024 / 1024).toFixed(1) }} MB）<span v-if="downloadState.status === 'ready'">，下载完成</span></p>
      <div id="streaming-coordinate-settings"></div>
      </aside>
      <div class="scene-stage">
      <SingleModelViewport v-if="task.status === 'ready' && task.preview_url && task.metadata" :key="task.task_id" :task-id="task.task_id"
        @notify="notify"
        :url="task.preview_url" :origin="task.metadata.origin" v-model:transform="transform"
        :original-url="task.gaussian_url" :original-filename="task.gaussian_filename"
        :cache-url="task.cache_url" :lods="task.lods"><template #task-actions>
        <button type="button" :disabled="busy || task.status !== 'ready' || task.cache_status === 'queued' || task.cache_status === 'converting'" @click="generate">{{ task.cache_status === 'failed' ? '重试生成' : '生成流式数据' }}</button>
        <span v-if="task.source_available === false" class="storage-badge released">已释放</span>
        <template v-else>
          <button type="button" :disabled="busy" @click="retain">再保留 24 小时</button>
          <button type="button" :disabled="busy" @click="release">释放空间</button>
        </template>
      </template></SingleModelViewport>
      <div v-else class="scene-placeholder"><div class="task-actions-fallback">
        <button type="button" :disabled="busy || task.status !== 'ready' || task.cache_status === 'queued' || task.cache_status === 'converting'" @click="generate">{{ task.cache_status === 'failed' ? '重试生成' : '生成流式数据' }}</button>
        <span v-if="task.source_available === false" class="storage-badge released">已释放</span>
        <template v-else>
          <button type="button" :disabled="busy" @click="retain">再保留 24 小时</button>
          <button type="button" :disabled="busy" @click="release">释放空间</button>
        </template>
      </div>{{ task.source_available === false ? '任务内模型副本已释放，仍可下载已生成的流式数据' : task.status === 'failed' ? '模型准备失败，请查看任务提示' : '正在准备三维模型……' }}</div>
      <div class="scene-notifications">
        <p v-if="message" role="status">{{ message }}</p>
        <p v-if="task.error || task.cache_error" role="alert">{{ task.error || task.cache_error }}</p>
        <p v-if="downloadState?.status === 'failed'" role="alert">{{ downloadState.error }}</p>
      </div>
      </div>
    </section>
    <section v-if="!task || historyOpen" class="streaming-panel history-panel module-entry-card"><header><h2>历史任务</h2><button v-if="task" @click="historyOpen = false" aria-label="关闭历史任务">×</button></header><p v-if="!tasks.length">暂无任务</p>
      <ul class="streaming-history-list module-entry-history-list"><li v-for="item in tasks" :key="item.task_id">
        <div class="history-item-main">
          <RouterLink :to="`/streaming/${item.task_id}`">{{ item.filename }}</RouterLink>
          <span>模型：{{ taskStatusLabel(item.status) }}；流式缓存：{{ cacheStatusLabel(item.cache_status) }}<template v-if="cacheProgress(item.cache_progress) !== undefined && item.cache_status !== 'ready'">（{{ cacheProgress(item.cache_progress) }}%）</template></span>
          <small>创建时间：<time>{{ formatTaskTime(item.created_at_unix) }}</time>　最近更新：<time>{{ formatTaskTime(item.updated_at_unix) }}</time></small>
        </div>
        <div class="history-storage-row">
          <span v-if="item.source_available === false" class="storage-badge released">已释放</span>
          <button v-else type="button" class="history-release-btn" :disabled="busy" @click="releaseTask(item.task_id)">释放空间</button>
        </div>
      </li></ul>
    </section>
    <StreamedSogDialog
      :open="sogDialogOpen"
      :can-derive-lods="Boolean(task?.can_derive_lods ?? (task?.input_kind !== 'lod_group' && !['streamed_sog', 'lcc', 'lcc2'].includes(task?.format ?? '')))"
      :existing-lod-count="task?.existing_lod_count ?? (task?.lods?.length ?? 1)"
      api-prefix="/api/v2/streaming-tasks"
      :probe-local-output-dir="probeStreamingOutputDir"
      :submitting="sogDialogSubmitting"
      :external-error="sogDialogError"
      @cancel="sogDialogOpen = false"
      @confirm="handleSogDialogConfirm"
    />
  </main>
</template>

<style scoped>
.streaming-page { min-height: 100vh; padding: 0; background: #08111d; color: #edf5ff; }
.streaming-entry { padding-bottom: 0; }
.streaming-page:not(.streaming-workbench) > .history-panel { box-sizing: border-box; width: min(1040px, calc(100% - 40px)); margin: 16px auto 32px; }
header a, a { color: #78d6b8; } h1 { margin: 14px 0; } h2 { margin-top: 0; }
.streaming-panel { margin: 24px 0; padding: 24px; border: 1px solid #385574; border-radius: 14px; background: #17283d; }
.streaming-entry .new-task-panel { margin: 0; }
.streaming-entry .streaming-upload-tile { display: grid; gap: 12px; box-shadow: none; }
.streaming-entry .streaming-upload-tile > p { margin: 0; color: #9ab2ca; font-size: 13px; }
.streaming-entry .create-task-action { display: block; width: min(220px, 100%); margin: 14px 0 0 auto; }
.streaming-page:not(.streaming-workbench) > .history-panel { padding: 18px 20px; border-color: #24374d; border-radius: 10px; background: linear-gradient(160deg, #101d2de6, #0b1624f5); }
.streaming-page:not(.streaming-workbench) .history-panel h2 { margin-bottom: 14px; }
.streaming-history-list li { margin: 0; overflow-wrap: anywhere; }
.streaming-history-list li > span, .streaming-history-list li > small { display: block; }
.streaming-history-list li > small { color: #849bb3; }
.streaming-page.streaming-workbench { padding: 0; }
.streaming-workbench .task-workspace { margin: 0; padding: 0; border: 0; border-radius: 0; }
.streaming-workbench label { display: block; margin: 12px 0; }
.streaming-workbench input, .streaming-workbench select, .streaming-workbench button { margin: 6px; padding: 8px; }
button { cursor: pointer; } button:disabled { cursor: default; opacity: .5; }
.new-task-panel button.create-task-action { color: #06140f; border-color: #6be0ba; background: linear-gradient(135deg, #65d9b4, #35b388); font-weight: 700; }
.new-task-panel button.create-task-action:not(:disabled):hover { border-color: #a3f5d8; filter: brightness(1.08); }
.new-task-panel button:disabled { border-color: #2b3c4f; color: #6e8196; background: #141f2d; cursor: not-allowed; }
.new-task-panel :is(select, button, input):focus-visible { outline: 2px solid #75d6b8; outline-offset: 2px; }
li { margin: 8px 0; }
.history-storage-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.history-release-btn { margin: 0; }
.storage-badge { box-sizing: border-box; display: inline-flex; align-items: center; justify-content: center; height: 34px; padding: 0 12px; border-radius: 7px; font-size: 13px; font-weight: 500; line-height: 1; white-space: nowrap; }
.storage-badge.released { background: rgba(16, 185, 129, 0.14); border: 1px solid rgba(52, 211, 153, 0.35); color: #86efac; }
@media (max-width: 720px) { .streaming-page:not(.streaming-workbench) > .history-panel { width: calc(100% - 24px); } }
</style>
