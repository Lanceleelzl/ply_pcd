<template>
  <div v-if="open" class="sem-modal-backdrop" @click.self="emit('close')">
    <div class="sem-modal" role="dialog" aria-modal="true" aria-label="高斯单体语义化配置">
      <header class="sem-modal-head">
        <h3>高斯单体语义化</h3>
        <button type="button" class="close-btn" @click="emit('close')">✕</button>
      </header>

      <div class="sem-modal-body">
        <p class="hint">
          请确认已完成 GIM 与高斯的坐标对准。提交后由后端异步执行设备合并/拆解与高斯表面距离消歧，完成后自动加载语义图层。
        </p>

        <!-- 1. GIM 模型 -->
        <div class="field-block">
          <div class="block-title">1. GIM 模型</div>
          <div class="gim-status-row">
            <span class="status-dot" :class="{ ok: Boolean(effectiveDigest) }" />
            <span class="status-text">
              {{ effectiveGimName ? `${effectiveGimName}（后端缓存已就绪）` : '尚未关联 GIM，请先在场景加载或在此上传' }}
            </span>
            <button type="button" class="sub-btn" :disabled="uploadingGim" @click="triggerGimUpload">
              {{ uploadingGim ? '上传中...' : (effectiveDigest ? '更换 GIM' : '上传 GIM') }}
            </button>
          </div>
        </div>

        <!-- 2. 原始 PLY 模型 -->
        <div class="field-block">
          <div class="block-title-row">
            <span class="block-title">2. 原始高斯 PLY（用于高精度消歧）</span>
            <div class="tab-switch">
              <button type="button" :class="{ active: plySourceMode === 'path' }" @click="plySourceMode = 'path'">本机路径</button>
              <button type="button" :class="{ active: plySourceMode === 'upload' }" @click="plySourceMode = 'upload'">上传 PLY</button>
            </div>
          </div>

          <div v-if="plySourceMode === 'path'" class="path-input-wrap">
            <input
              v-model.trim="plyPathText"
              type="text"
              :disabled="skipPly"
              placeholder="如：E:\GeosvWork\GSPJ\瑞安变\...\point_cloud.ply（零拷贝秒读）"
            />
          </div>
          <div v-else class="upload-wrap">
            <button type="button" class="sub-btn" :disabled="skipPly || uploadingPly" @click="triggerPlyUpload">
              {{ uploadingPly ? `上传中 ${plyUploadPercent}%` : (selectedPlyFile ? `已选：${selectedPlyFile.name}` : '选择本地原始 .ply 文件') }}
            </button>
            <small v-if="selectedPlyFile" class="file-size">{{ (selectedPlyFile.size / 1024 / 1024).toFixed(1) }} MB</small>
          </div>

          <label class="skip-opt">
            <input v-model="skipPly" type="checkbox" />
            <span>高级：暂不传 PLY，仅基于 GIM 生成设备线框（快速预览，无逐点消歧）</span>
          </label>
        </div>

        <!-- 3. 当前 4x4 配准矩阵 -->
        <div class="field-block">
          <div class="block-title-row">
            <span class="block-title">3. 当前 4×4 配准矩阵（世界米制，行主序）</span>
            <button type="button" class="link-btn" @click="resetMatrixText">重置为当前场景矩阵</button>
          </div>
          <textarea v-model="matrixText" rows="4" class="matrix-area" spellcheck="false" />
        </div>

        <!-- 4. 可选间隔筛选 -->
        <div class="field-block inline-row">
          <label class="block-title" for="bay-filter-input">间隔/区域筛选（选填）</label>
          <input
            id="bay-filter-input"
            v-model.trim="bayFilter"
            type="text"
            placeholder="留空=全站，如：220kV 或 主变本体01"
          />
        </div>

        <p v-if="localError" class="err-msg">{{ localError }}</p>
      </div>

      <footer class="sem-modal-foot">
        <button type="button" class="btn-cancel" @click="emit('close')">取消</button>
        <button
          type="button"
          class="btn-submit"
          :disabled="submitting || uploadingGim || uploadingPly || !effectiveDigest"
          @click="handleSubmit"
        >
          {{ submitting ? '正在提交...' : '开始单体语义化' }}
        </button>
      </footer>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue';
import { apiFetch } from '../../api/api-auth';
import { gimFingerprint } from './gim-data';

const props = defineProps<{
  open: boolean;
  gimName?: string;
  gimDigest?: string;
  initialMatrix?: number[][];
}>();

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'submitted', payload: {
    taskId: string;
    gimDigest: string;
    gimName: string;
    matrix: number[][];
    bayFilter: string;
  }): void;
}>();

const customGimDigest = ref('');
const customGimName = ref('');
const uploadingGim = ref(false);

const plySourceMode = ref<'path' | 'upload'>('path');
const plyPathText = ref('');
const selectedPlyFile = ref<File>();
const uploadingPly = ref(false);
const plyUploadPercent = ref(0);
const skipPly = ref(false);

const matrixText = ref('');
const bayFilter = ref('');
const submitting = ref(false);
const localError = ref('');

const effectiveDigest = computed(() => customGimDigest.value || props.gimDigest || '');
const effectiveGimName = computed(() => customGimName.value || props.gimName || '');

function formatMatrix(mat?: number[][]): string {
  const m = mat && mat.length === 4 ? mat : [
    [1, 0, 0, 0],
    [0, 1, 0, 0],
    [0, 0, 1, 0],
    [0, 0, 0, 1],
  ];
  return m.map(row => row.map(v => Number(v.toFixed(6))).join(' ')).join('\n');
}

function resetMatrixText() {
  matrixText.value = formatMatrix(props.initialMatrix);
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) {
      localError.value = '';
      resetMatrixText();
    }
  },
);

function parseMatrixText(raw: string): number[][] {
  const nums = raw.trim().split(/[\s,;]+/).map(Number);
  if (nums.length !== 16 || !nums.every(Number.isFinite)) {
    throw new Error('配准矩阵格式无效，需包含 16 个有效数值（4×4 行主序）');
  }
  return [
    nums.slice(0, 4),
    nums.slice(4, 8),
    nums.slice(8, 12),
    nums.slice(12, 16),
  ];
}

function triggerGimUpload() {
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.gim';
  input.onchange = async () => {
    const file = input.files?.[0];
    if (!file) return;
    uploadingGim.value = true;
    localError.value = '';
    try {
      const digest = await gimFingerprint(file);
      const cached = await apiFetch(`/api/v2/gim/cache/${digest}`, { method: 'GET' });
      if (!cached.ok) {
        const form = new FormData();
        form.append('file', file);
        const res = await apiFetch('/api/v2/gim/parse', { method: 'POST', body: form });
        if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || 'GIM 上传解析失败');
      }
      customGimDigest.value = digest;
      customGimName.value = file.name;
    } catch (err) {
      localError.value = err instanceof Error ? err.message : String(err);
    } finally {
      uploadingGim.value = false;
    }
  };
  input.click();
}

function triggerPlyUpload() {
  const input = document.createElement('input');
  input.type = 'file';
  input.accept = '.ply';
  input.onchange = () => {
    const file = input.files?.[0];
    if (file) selectedPlyFile.value = file;
  };
  input.click();
}

function uploadPlyWithProgress(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', '/api/v2/gim/semantic-tasks/upload-ply');
    xhr.upload.onprogress = (ev) => {
      if (ev.lengthComputable && ev.total > 0) {
        plyUploadPercent.value = Math.round((ev.loaded / ev.total) * 100);
      }
    };
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        try {
          const body = JSON.parse(xhr.responseText);
          resolve(String(body.upload_id));
        } catch {
          reject(new Error('上传响应解析失败'));
        }
      } else {
        try {
          const err = JSON.parse(xhr.responseText);
          reject(new Error(err.detail || `PLY 上传失败 (${xhr.status})`));
        } catch {
          reject(new Error(`PLY 上传失败 (${xhr.status})`));
        }
      }
    };
    xhr.onerror = () => reject(new Error('PLY 上传网络中断'));
    const form = new FormData();
    form.append('file', file);
    xhr.send(form);
  });
}

async function handleSubmit() {
  localError.value = '';
  let matrix: number[][];
  try {
    matrix = parseMatrixText(matrixText.value);
  } catch (err) {
    localError.value = err instanceof Error ? err.message : String(err);
    return;
  }

  if (!skipPly.value) {
    if (plySourceMode.value === 'path' && !plyPathText.value) {
      localError.value = '请填写原始 .ply 路径，或切换「上传 PLY」（或勾选下方仅生成 GIM 线框）';
      return;
    }
    if (plySourceMode.value === 'upload' && !selectedPlyFile.value) {
      localError.value = '请先选择本地原始 .ply 文件';
      return;
    }
  }

  submitting.value = true;
  try {
    let uploadId: string | undefined;
    if (!skipPly.value && plySourceMode.value === 'upload' && selectedPlyFile.value) {
      uploadingPly.value = true;
      plyUploadPercent.value = 0;
      try {
        uploadId = await uploadPlyWithProgress(selectedPlyFile.value);
      } finally {
        uploadingPly.value = false;
      }
    }

    const res = await apiFetch('/api/v2/gim/semantic-tasks', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        gim_digest: effectiveDigest.value,
        explicit_matrix_row_major: matrix,
        gaussian_upload_id: uploadId,
        gaussian_ply_path: !skipPly.value && plySourceMode.value === 'path' ? plyPathText.value : undefined,
        bay_filter: bayFilter.value || undefined,
      }),
    });
    if (!res.ok) {
      const detail = (await res.json().catch(() => ({}))).detail;
      throw new Error(detail || `提交任务失败 (${res.status})`);
    }
    const task = await res.json();
    emit('submitted', {
      taskId: String(task.task_id),
      gimDigest: effectiveDigest.value,
      gimName: effectiveGimName.value.replace(/\.gim$/i, ''),
      matrix,
      bayFilter: bayFilter.value,
    });
    emit('close');
  } catch (err) {
    localError.value = err instanceof Error ? err.message : String(err);
  } finally {
    submitting.value = false;
  }
}
</script>

<style scoped>
.sem-modal-backdrop {
  position: fixed;
  inset: 0;
  z-index: 60;
  background: rgba(2, 6, 23, 0.65);
  backdrop-filter: blur(4px);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 16px;
}
.sem-modal {
  width: 520px;
  max-width: 100%;
  border-radius: 12px;
  border: 1px solid rgba(56, 189, 248, 0.35);
  background: #0f172a;
  color: #e2e8f0;
  box-shadow: 0 20px 50px rgba(0, 0, 0, 0.6);
  display: flex;
  flex-direction: column;
}
.sem-modal-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.18);
}
.sem-modal-head h3 {
  margin: 0;
  font-size: 15px;
  color: #f8fafc;
}
.close-btn {
  border: none;
  background: transparent;
  color: #94a3b8;
  cursor: pointer;
  font-size: 15px;
}
.sem-modal-body {
  padding: 14px 16px;
  display: flex;
  flex-direction: column;
  gap: 12px;
  font-size: 12.5px;
}
.hint {
  margin: 0;
  color: #94a3b8;
  line-height: 1.5;
  font-size: 12px;
}
.field-block {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px;
  border-radius: 8px;
  background: rgba(30, 41, 59, 0.55);
  border: 1px solid rgba(148, 163, 184, 0.18);
}
.field-block.inline-row {
  flex-direction: row;
  align-items: center;
  gap: 10px;
}
.field-block.inline-row input {
  flex: 1;
}
.block-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.block-title {
  font-weight: 600;
  color: #7dd3fc;
  font-size: 12px;
}
.gim-status-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.status-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #f59e0b;
  flex-shrink: 0;
}
.status-dot.ok { background: #22c55e; }
.status-text {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: #e2e8f0;
}
.tab-switch {
  display: flex;
  gap: 4px;
}
.tab-switch button {
  padding: 3px 8px;
  border-radius: 4px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: rgba(15, 23, 42, 0.6);
  color: #94a3b8;
  font-size: 11px;
  cursor: pointer;
}
.tab-switch button.active {
  border-color: #22d3ee;
  background: rgba(6, 182, 212, 0.25);
  color: #ecfeff;
}
.path-input-wrap input, .field-block input[type="text"], .matrix-area {
  width: 100%;
  box-sizing: border-box;
  padding: 6px 8px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: rgba(15, 23, 42, 0.85);
  color: #f8fafc;
  font-size: 12px;
}
.matrix-area {
  font-family: Consolas, monospace;
  font-size: 11.5px;
  line-height: 1.45;
  resize: vertical;
}
.upload-wrap {
  display: flex;
  align-items: center;
  gap: 8px;
}
.file-size {
  color: #94a3b8;
  font-size: 11px;
}
.sub-btn {
  padding: 5px 10px;
  border-radius: 5px;
  border: 1px solid rgba(56, 189, 248, 0.4);
  background: rgba(14, 165, 233, 0.18);
  color: #bae6fd;
  font-size: 11.5px;
  cursor: pointer;
}
.sub-btn:disabled { opacity: 0.45; cursor: not-allowed; }
.link-btn {
  border: none;
  background: transparent;
  color: #38bdf8;
  font-size: 11px;
  cursor: pointer;
}
.skip-opt {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 11.5px;
  color: #cbd5e1;
  cursor: pointer;
}
.err-msg {
  margin: 0;
  padding: 6px 10px;
  border-radius: 5px;
  background: rgba(239, 68, 68, 0.16);
  border: 1px solid rgba(248, 113, 113, 0.4);
  color: #fecaca;
  font-size: 12px;
}
.sem-modal-foot {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  padding: 12px 16px;
  border-top: 1px solid rgba(148, 163, 184, 0.18);
}
.btn-cancel, .btn-submit {
  padding: 7px 14px;
  border-radius: 6px;
  font-size: 12.5px;
  cursor: pointer;
}
.btn-cancel {
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: transparent;
  color: #cbd5e1;
}
.btn-submit {
  border: 1px solid #06b6d4;
  background: #0891b2;
  color: #ffffff;
  font-weight: 600;
}
.btn-submit:disabled { opacity: 0.45; cursor: not-allowed; }
</style>
