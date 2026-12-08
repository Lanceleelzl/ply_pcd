<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import {
  fetchSogCapabilities,
  type SogBackendId,
  type SogCapabilities,
  type SogQualityId,
} from '../api/sog-api';
import LocalOutputDirModal from './LocalOutputDirModal.vue';

export interface StreamedSogConfirmPayload {
  backend: SogBackendId;
  quality: SogQualityId;
  lodLevels?: number;
  directory: string | null;
}

const props = defineProps<{
  open: boolean;
  canDeriveLods: boolean;
  existingLodCount: number;
  apiPrefix: string;
  probeLocalOutputDir: () => Promise<boolean>;
  submitting?: boolean;
  externalError?: string;
}>();

const emit = defineEmits<{
  cancel: [];
  confirm: [payload: StreamedSogConfirmPayload];
}>();

const loadingCaps = ref(false);
const capsError = ref('');
const caps = ref<SogCapabilities | null>(null);
const localDirSupported = ref(false);
const dirPickerOpen = ref(false);

const selectedBackend = ref<SogBackendId>('auto');
const selectedQuality = ref<SogQualityId>('balanced');
const lodLevelsInput = ref<number>(4);
const chosenDirectory = ref<string | null>(null);
const validationError = ref('');

const lodPreviewText = computed(() => {
  const n = Number(lodLevelsInput.value);
  if (!Number.isInteger(n) || n < 1 || n > 8) {
    return '请输入 1 到 8 之间的整数';
  }
  if (n === 1) {
    return '不生成额外 LOD，仅按单层 LOD 0 编码为流式 SOG';
  }
  const names = Array.from({ length: n }, (_, i) => `LOD ${i}`).join('、');
  return `将保留 LOD 0，自动派生 ${names}（共 ${n} 层），再编码为流式 SOG`;
});

const effectiveRouteLabel = computed(() => {
  if (!caps.value) return '正在探测处理服务器计算线路...';
  if (selectedBackend.value === 'auto') {
    return caps.value.recommended_label;
  }
  const found = caps.value.backends.find(item => item.id === selectedBackend.value);
  return found ? found.label : selectedBackend.value;
});

async function loadCapabilities(refresh = false) {
  loadingCaps.value = true;
  capsError.value = '';
  try {
    caps.value = await fetchSogCapabilities(refresh);
  } catch (error) {
    capsError.value = error instanceof Error ? error.message : String(error);
  } finally {
    loadingCaps.value = false;
  }
}

watch(() => props.open, async (opened) => {
  if (!opened) return;
  validationError.value = '';
  chosenDirectory.value = null;
  selectedBackend.value = 'auto';
  selectedQuality.value = 'balanced';
  lodLevelsInput.value = 4;

  await loadCapabilities(false);
  try {
    localDirSupported.value = await props.probeLocalOutputDir();
  } catch {
    localDirSupported.value = false;
  }
});

function handleDirPicked(directory: string | null) {
  dirPickerOpen.value = false;
  if (directory) {
    chosenDirectory.value = directory;
  }
}

function submit() {
  validationError.value = '';
  if (props.canDeriveLods) {
    const n = Number(lodLevelsInput.value);
    if (!Number.isInteger(n) || n < 1 || n > 8) {
      validationError.value = 'LOD 总层级数必须为 1 到 8 之间的整数';
      return;
    }
  }
  if (caps.value) {
    const picked = caps.value.backends.find(b => b.id === selectedBackend.value);
    if (picked && !picked.available && !(selectedBackend.value === 'auto' && selectedQuality.value === 'fast' && caps.value.cpp_worker_available)) {
      validationError.value = `所选计算线路当前不可用：${picked.detail}`;
      return;
    }
  }
  emit('confirm', {
    backend: selectedBackend.value,
    quality: selectedQuality.value,
    lodLevels: props.canDeriveLods ? Number(lodLevelsInput.value) : undefined,
    directory: localDirSupported.value ? chosenDirectory.value : null,
  });
}
</script>

<template>
  <div v-if="open" class="sog-modal-backdrop" @click.self="emit('cancel')">
    <div class="sog-modal" role="dialog" aria-modal="true" aria-label="生成流式数据配置">
      <header class="sog-modal-header">
        <h3>生成流式数据（Streamed SOG）</h3>
        <button type="button" class="sog-icon-btn" :disabled="submitting" @click="emit('cancel')">×</button>
      </header>

      <div class="sog-modal-body">
        <div class="sog-route-banner" :class="{ warn: Boolean(capsError) }">
          <div class="sog-route-banner-main">
            <span class="sog-banner-tag">处理服务器线路</span>
            <strong>{{ effectiveRouteLabel }}</strong>
          </div>
          <button type="button" class="sog-link-btn" :disabled="loadingCaps" @click="loadCapabilities(true)">
            {{ loadingCaps ? '探测中...' : '刷新探测' }}
          </button>
        </div>
        <p v-if="capsError" class="sog-error">线路探测失败：{{ capsError }}（可点击「刷新探测」重试）</p>

        <div
          v-if="caps?.gpu_diagnostic && caps.gpu_diagnostic.status !== 'ready'"
          class="sog-gpu-guide"
          :class="{
            'is-warn': caps.gpu_diagnostic.status === 'driver_too_old' || caps.gpu_diagnostic.status === 'cuda_runtime_missing',
            'is-info': caps.gpu_diagnostic.status === 'non_nvidia' || caps.gpu_diagnostic.status === 'unknown',
          }"
        >
          <p class="sog-gpu-guide-msg">{{ caps.gpu_diagnostic.message }}</p>
          <div v-if="caps.gpu_diagnostic.action_url && caps.gpu_diagnostic.action_label" class="sog-gpu-guide-actions">
            <a
              :href="caps.gpu_diagnostic.action_url"
              target="_blank"
              rel="noopener noreferrer"
              class="sog-download-link"
            >
              {{ caps.gpu_diagnostic.action_label }} ↗
            </a>
          </div>
        </div>

        <section v-if="canDeriveLods" class="sog-section sog-lod-highlight">
          <div class="sog-section-title">
            <span>LOD 总层级数（当前仅含单层 LOD 0）</span>
          </div>
          <p class="sog-hint">
            检测到当前仅上传/合并了单层 <code>LOD 0</code>，请输入需要生成的最终总 LOD 层级数（例如输入 <strong>3</strong>，将自动调用 C++ 模块生成 <code>LOD 0</code>、<code>LOD 1</code>、<code>LOD 2</code> 共 3 层来生成流式数据）。
          </p>
          <div class="sog-lod-input-row">
            <input
              v-model.number="lodLevelsInput"
              type="number"
              min="1"
              max="8"
              step="1"
              class="sog-number-input"
              :disabled="submitting"
            />
            <div class="sog-quick-pills">
              <button
                v-for="preset in [3, 4, 5]"
                :key="preset"
                type="button"
                class="sog-pill"
                :class="{ active: lodLevelsInput === preset }"
                :disabled="submitting"
                @click="lodLevelsInput = preset"
              >
                {{ preset }} 层
              </button>
            </div>
          </div>
          <p class="sog-preview">{{ lodPreviewText }}</p>
        </section>

        <section v-else class="sog-section">
          <div class="sog-section-title"><span>LOD 层级</span></div>
          <p class="sog-hint">
            {{ existingLodCount >= 2 ? `已具备 ${existingLodCount} 层 LOD，将直接使用现有层级编码流式数据。` : '将按当前源数据既有层级结构生成流式数据。' }}
          </p>
        </section>

        <section class="sog-section">
          <div class="sog-section-title"><span>计算线路</span></div>
          <select v-model="selectedBackend" class="sog-select" :disabled="submitting || loadingCaps">
            <option
              v-for="opt in (caps?.backends ?? [{ id: 'auto', label: '自动推荐（优先 C++ CUDA，次之 splat-transform GPU）', available: true, status: 'candidate', detail: '' }])"
              :key="opt.id"
              :value="opt.id"
              :disabled="!opt.available"
            >
              {{ opt.label }}{{ opt.available ? '' : '（不可用）' }}
            </option>
          </select>
        </section>

        <section class="sog-section">
          <div class="sog-section-title"><span>生成档位</span></div>
          <div class="sog-quality-list">
            <label
              v-for="q in (caps?.qualities ?? [
                { id: 'balanced', label: '标准（保留源 SH 阶数，CUDA 下为精确聚类）' },
                { id: 'fast', label: '极速（纯 sh0，无高阶反光）' },
                { id: 'high', label: '精细（保留源 SH 阶数，CPU 下强制精确 KD-tree）' },
              ])"
              :key="q.id"
              class="sog-radio-row"
            >
              <input v-model="selectedQuality" type="radio" :value="q.id" :disabled="submitting" />
              <span>{{ q.label }}</span>
            </label>
          </div>
        </section>

        <section class="sog-section">
          <div class="sog-section-title"><span>保存目录</span></div>
          <template v-if="localDirSupported">
            <div class="sog-dir-row">
              <div class="sog-dir-path" :title="chosenDirectory ?? '默认：服务端任务缓存目录'">
                {{ chosenDirectory ? chosenDirectory : '默认：服务端任务缓存目录（完成后可预览与下载）' }}
              </div>
              <button type="button" class="sog-btn-secondary" :disabled="submitting" @click="dirPickerOpen = true">
                选择保存目录
              </button>
              <button
                v-if="chosenDirectory"
                type="button"
                class="sog-link-btn"
                :disabled="submitting"
                @click="chosenDirectory = null"
              >
                恢复默认
              </button>
            </div>
            <p v-if="chosenDirectory" class="sog-hint">
              将在所选目录下新建独立子文件夹写入 <code>lod-meta.json</code> 与分块文件，不会覆盖已有文件。
            </p>
          </template>
          <p v-else class="sog-hint">
            当前为远程浏览器访问，流式成果将保存到服务端任务缓存，生成完成后可直接在线预览或下载 ZIP。
          </p>
        </section>

        <p v-if="validationError" class="sog-error">{{ validationError }}</p>
        <p v-if="externalError" class="sog-error">{{ externalError }}</p>
      </div>

      <footer class="sog-modal-footer">
        <button type="button" class="sog-btn-secondary" :disabled="submitting" @click="emit('cancel')">取消</button>
        <button type="button" class="sog-btn-primary" :disabled="submitting || loadingCaps" @click="submit">
          {{ submitting ? '提交中...' : '开始生成流式数据' }}
        </button>
      </footer>
    </div>

    <LocalOutputDirModal
      :open="dirPickerOpen"
      operation="generate"
      :api-prefix="apiPrefix"
      @cancel="dirPickerOpen = false"
      @confirm="handleDirPicked"
    />
  </div>
</template>

<style scoped>
.sog-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 1200;
  background: rgba(8, 12, 20, 0.72);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.sog-modal {
  width: min(620px, 100%);
  max-height: 90vh;
  display: flex;
  flex-direction: column;
  background: #111827;
  border: 1px solid #2b384e;
  border-radius: 10px;
  color: #e5edf8;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.55);
}
.sog-modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 18px;
  border-bottom: 1px solid #243044;
}
.sog-modal-header h3 {
  margin: 0;
  font-size: 16px;
  font-weight: 600;
}
.sog-icon-btn {
  background: transparent;
  border: none;
  color: #94a3b8;
  font-size: 20px;
  cursor: pointer;
}
.sog-modal-body {
  padding: 16px 18px;
  overflow-y: auto;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.sog-route-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 12px;
  background: #0f2537;
  border: 1px solid #1e4b6e;
  border-radius: 8px;
}
.sog-route-banner.warn {
  background: #301b1b;
  border-color: #7f2f2f;
}
.sog-gpu-guide {
  padding: 10px 12px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.5;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.sog-gpu-guide.is-warn {
  background: rgba(245, 158, 11, 0.12);
  border: 1px solid rgba(245, 158, 11, 0.45);
  color: #fde68a;
}
.sog-gpu-guide.is-info {
  background: rgba(56, 189, 248, 0.1);
  border: 1px solid rgba(56, 189, 248, 0.35);
  color: #bae6fd;
}
.sog-gpu-guide-msg {
  margin: 0;
}
.sog-gpu-guide-actions {
  display: flex;
  align-items: center;
  gap: 10px;
}
.sog-download-link {
  display: inline-flex;
  align-items: center;
  padding: 5px 10px;
  border-radius: 6px;
  background: #d97706;
  color: #ffffff;
  font-size: 12px;
  font-weight: 600;
  text-decoration: none;
}
.sog-download-link:hover {
  background: #f59e0b;
}
.sog-route-banner-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 13px;
}
.sog-banner-tag {
  font-size: 11px;
  color: #7dd3fc;
}
.sog-section {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  background: #172133;
  border: 1px solid #25334a;
  border-radius: 8px;
}
.sog-lod-highlight {
  border-color: #2f6c9c;
  background: #142438;
}
.sog-section-title {
  font-size: 13px;
  font-weight: 600;
  color: #f1f5f9;
}
.sog-hint {
  margin: 0;
  font-size: 12px;
  line-height: 1.5;
  color: #9fb0c7;
}
.sog-lod-input-row {
  display: flex;
  align-items: center;
  gap: 10px;
}
.sog-number-input {
  width: 96px;
  padding: 6px 10px;
  border-radius: 6px;
  border: 1px solid #354764;
  background: #0d1522;
  color: #f8fafc;
  font-size: 14px;
}
.sog-quick-pills {
  display: flex;
  gap: 6px;
}
.sog-pill {
  padding: 5px 10px;
  border-radius: 6px;
  border: 1px solid #334561;
  background: #111b2b;
  color: #cbd5e1;
  font-size: 12px;
  cursor: pointer;
}
.sog-pill.active {
  background: #1d4ed8;
  border-color: #3b82f6;
  color: #ffffff;
}
.sog-preview {
  margin: 0;
  font-size: 12px;
  color: #7dd3fc;
}
.sog-select {
  width: 100%;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid #354764;
  background: #0d1522;
  color: #f8fafc;
  font-size: 13px;
}
.sog-quality-list {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.sog-radio-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13px;
  cursor: pointer;
}
.sog-dir-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.sog-dir-path {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 7px 10px;
  border-radius: 6px;
  background: #0d1522;
  border: 1px solid #2b3a52;
  font-size: 12px;
  color: #cbd5e1;
}
.sog-error {
  margin: 0;
  font-size: 12px;
  color: #fca5a5;
}
.sog-modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  padding: 12px 18px;
  border-top: 1px solid #243044;
}
.sog-btn-primary {
  padding: 8px 16px;
  border-radius: 6px;
  border: none;
  background: #2563eb;
  color: #ffffff;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
}
.sog-btn-primary:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.sog-btn-secondary {
  padding: 7px 12px;
  border-radius: 6px;
  border: 1px solid #3b4d6b;
  background: #1e293b;
  color: #e2e8f0;
  font-size: 12px;
  cursor: pointer;
}
.sog-link-btn {
  background: transparent;
  border: none;
  color: #60a5fa;
  font-size: 12px;
  cursor: pointer;
}
</style>
