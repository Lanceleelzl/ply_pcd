<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  loadMergeReleasePlan,
  releaseMergeStorage,
  type ReleaseScopeKey,
  type TaskReleasePlan,
  type TaskReleaseReport,
} from '../api/merge-api';
import { loadEditorReleasePlan, releaseEditorStorage } from '../api/gaussian-editor-api';

const props = defineProps<{
  open: boolean;
  kind: 'gaussian_merge' | 'gaussian_editor';
  taskId: string;
  taskLabel: string;
}>();

const emit = defineEmits<{
  close: [];
  released: [report: TaskReleaseReport];
}>();

const loading = ref(false);
const executing = ref(false);
const error = ref('');
const plan = ref<TaskReleasePlan | null>(null);
const selectedScopes = ref<ReleaseScopeKey[]>([]);
const confirmDiscardResults = ref(false);
const report = ref<TaskReleaseReport | null>(null);

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  if (bytes >= 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
  return `${bytes} B`;
}

async function fetchPlan() {
  if (!props.open || !props.taskId) return;
  loading.value = true;
  error.value = '';
  report.value = null;
  confirmDiscardResults.value = false;
  try {
    plan.value =
      props.kind === 'gaussian_merge'
        ? await loadMergeReleasePlan(props.taskId)
        : await loadEditorReleasePlan(props.taskId);
    selectedScopes.value = plan.value.scopes
      .filter((s) => s.key !== 'results' && s.bytes > 0)
      .map((s) => s.key);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

watch(
  () => [props.open, props.taskId, props.kind] as const,
  ([isOpen]) => {
    if (isOpen) void fetchPlan();
  },
  { immediate: true },
);

const resultsScope = computed(() => plan.value?.scopes.find((s) => s.key === 'results') ?? null);

const needsResultConfirm = computed(() => {
  if (!plan.value) return false;
  return (
    (selectedScopes.value.includes('results') && Boolean(resultsScope.value?.requires_result_confirmation)) ||
    plan.value.pending_cleanup.some((item) => item.scope === 'results')
  );
});

const estimatedBytes = computed(() => {
  if (!plan.value) return 0;
  return plan.value.scopes
    .filter((s) => selectedScopes.value.includes(s.key))
    .reduce((sum, s) => sum + s.bytes, 0);
});

const canSubmit = computed(() => {
  if (!plan.value || plan.value.busy || executing.value) return false;
  const hasSelection = selectedScopes.value.length > 0 || plan.value.pending_cleanup.length > 0;
  if (!hasSelection) return false;
  if (needsResultConfirm.value && !confirmDiscardResults.value) return false;
  return true;
});

function toggleScope(key: ReleaseScopeKey) {
  if (selectedScopes.value.includes(key)) {
    selectedScopes.value = selectedScopes.value.filter((item) => item !== key);
  } else {
    selectedScopes.value = [...selectedScopes.value, key];
  }
}

async function runRelease() {
  if (!canSubmit.value) return;
  executing.value = true;
  error.value = '';
  try {
    const payload = {
      scopes: selectedScopes.value,
      confirm_discard_results: needsResultConfirm.value ? confirmDiscardResults.value : false,
    };
    const res =
      props.kind === 'gaussian_merge'
        ? await releaseMergeStorage(props.taskId, payload)
        : await releaseEditorStorage(props.taskId, payload);
    report.value = res;
    emit('released', res);
    await fetchPlan();
    report.value = res;
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    executing.value = false;
  }
}
</script>

<template>
  <div v-if="open" class="release-backdrop" role="dialog" aria-modal="true" aria-label="释放任务存储空间" @click.self="emit('close')">
    <section class="release-modal">
      <header class="release-head">
        <div>
          <h3>释放任务存储空间（保留边界与轻预览）</h3>
          <p class="release-sub">{{ taskLabel }}</p>
        </div>
        <button type="button" class="release-close" aria-label="关闭" @click="emit('close')">×</button>
      </header>

      <div class="release-body">
        <p v-if="loading" class="release-info">正在盘点可释放文件…</p>
        <p v-else-if="error" class="release-err">{{ error }}</p>

        <template v-else-if="plan">
          <div v-if="plan.busy" class="release-warn">
            <strong>当前无法释放：</strong>{{ plan.busy_reason }}
          </div>
          <div v-else-if="!plan.archive_ready" class="release-tip">
            释放前会自动保留裁剪边界、参数与轻预览，释放后仍可随时打开查看。
          </div>

          <div v-if="plan.pending_cleanup.length" class="release-warn">
            上次释放有 {{ plan.pending_cleanup.length }} 个文件因占用未删除，本次执行将自动重试清理。
          </div>

          <div class="release-scopes">
            <label v-for="scope in plan.scopes" :key="scope.key" class="release-scope" :class="{ empty: scope.file_count === 0 }">
              <div class="scope-top">
                <input
                  type="checkbox"
                  :checked="selectedScopes.includes(scope.key)"
                  :disabled="scope.file_count === 0 || plan.busy"
                  @change="toggleScope(scope.key)"
                />
                <span class="scope-title">{{ scope.label }}</span>
                <span class="scope-size">{{ formatBytes(scope.bytes) }}（{{ scope.file_count }} 个文件）</span>
              </div>
              <div class="scope-meta">
                <div><strong>保留：</strong>{{ scope.keeps.join('、') }}</div>
                <div><strong>失去：</strong>{{ scope.loses.join('、') }}</div>
                <div v-if="scope.warning && scope.file_count > 0" class="scope-warn">{{ scope.warning }}</div>
              </div>
            </label>
          </div>

          <label v-if="needsResultConfirm" class="release-confirm">
            <input v-model="confirmDiscardResults" type="checkbox" />
            <span>确认删除当前任务内的成果文件（边界与预览会保留，需要时可重新生成）</span>
          </label>

          <div v-if="report" class="release-result" :class="{ partial: !report.completed }">
            <strong>释放完成：</strong>实际删除 {{ report.deleted_files }} 个文件，回收 {{ formatBytes(report.freed_bytes) }}。
            <span v-if="report.pending_files.length">
              另有 {{ report.pending_files.length }} 个文件正被占用，已记入待重试队列。
            </span>
          </div>
        </template>
      </div>

      <footer class="release-foot">
        <span v-if="plan && !loading" class="release-est">预计回收：{{ formatBytes(estimatedBytes) }}</span>
        <div class="release-actions">
          <button type="button" class="btn-cancel" @click="emit('close')">关闭</button>
          <button type="button" class="btn-primary" :disabled="!canSubmit" @click="runRelease">
            {{ executing ? '正在释放…' : '确认释放' }}
          </button>
        </div>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.release-backdrop {
  position: fixed;
  inset: 0;
  z-index: 60;
  background: rgba(5, 10, 18, 0.72);
  display: grid;
  place-items: center;
  padding: 16px;
}
.release-modal {
  width: min(560px, 100%);
  max-height: 85vh;
  display: flex;
  flex-direction: column;
  background: #141a24;
  border: 1px solid #303c4e;
  border-radius: 8px;
  color: #e2ecf7;
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.55);
}
.release-head {
  display: flex;
  justify-content: space-between;
  align-items: start;
  padding: 14px 16px 10px;
  border-bottom: 1px solid #293445;
}
.release-head h3 {
  margin: 0;
  font-size: 15px;
}
.release-sub {
  margin: 4px 0 0;
  font-size: 12px;
  color: #9cb0c9;
}
.release-close {
  background: transparent;
  border: 0;
  color: #9cb0c9;
  font-size: 20px;
  cursor: pointer;
  padding: 0 6px;
}
.release-body {
  padding: 14px 16px;
  overflow: auto;
  display: grid;
  gap: 10px;
  font-size: 13px;
}
.release-tip {
  padding: 8px 10px;
  border-radius: 5px;
  background: rgba(56, 189, 248, 0.12);
  border: 1px solid rgba(56, 189, 248, 0.32);
  color: #bae6fd;
  font-size: 12px;
}
.release-warn {
  padding: 8px 10px;
  border-radius: 5px;
  background: rgba(245, 158, 11, 0.14);
  border: 1px solid rgba(245, 158, 11, 0.4);
  color: #fde68a;
  font-size: 12px;
}
.release-err {
  color: #fca5a5;
  margin: 0;
}
.release-scopes {
  display: grid;
  gap: 8px;
}
.release-scope {
  display: grid;
  gap: 6px;
  padding: 10px;
  border-radius: 6px;
  background: #1a2230;
  border: 1px solid #2e3b4e;
  cursor: pointer;
}
.release-scope.empty {
  opacity: 0.52;
  cursor: default;
}
.scope-top {
  display: flex;
  align-items: center;
  gap: 8px;
}
.scope-title {
  font-weight: 600;
  flex: 1;
}
.scope-size {
  font-size: 12px;
  color: #7dd3fc;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.scope-meta {
  padding-left: 22px;
  font-size: 12px;
  color: #a9b9ce;
  display: grid;
  gap: 2px;
}
.scope-warn {
  color: #fcd34d;
  margin-top: 2px;
}
.release-confirm {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 10px;
  border-radius: 5px;
  background: rgba(220, 38, 38, 0.14);
  border: 1px solid rgba(248, 113, 113, 0.4);
  color: #fecaca;
  font-size: 12px;
  cursor: pointer;
}
.release-result {
  padding: 8px 10px;
  border-radius: 5px;
  background: rgba(16, 185, 129, 0.14);
  border: 1px solid rgba(52, 211, 153, 0.4);
  color: #a7f3d0;
  font-size: 12px;
}
.release-result.partial {
  background: rgba(245, 158, 11, 0.14);
  border-color: rgba(245, 158, 11, 0.45);
  color: #fde68a;
}
.release-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 16px;
  border-top: 1px solid #293445;
}
.release-est {
  font-size: 12px;
  color: #7dd3fc;
  font-weight: 600;
}
.release-actions {
  display: flex;
  gap: 8px;
}
.btn-cancel,
.btn-primary {
  padding: 6px 14px;
  border-radius: 4px;
  font: inherit;
  font-size: 13px;
  cursor: pointer;
}
.btn-cancel {
  background: #202d40;
  border: 1px solid #35445a;
  color: #d6e4f5;
}
.btn-primary {
  background: #135572;
  border: 1px solid #38bdf8;
  color: #ffffff;
}
.btn-primary:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
</style>
