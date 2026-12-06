<script setup lang="ts">
import { ref, watch } from 'vue';
import {
  browseHostDirectories,
  getSourceRootsConfig,
  saveSourceRootsConfig,
  type HostDirBrowseResult,
  type SourceRootConfigItem,
} from '../api/merge-api';

const props = defineProps<{ open: boolean }>();
const emit = defineEmits<{ (e: 'close'): void; (e: 'saved', enabled: boolean): void }>();

const loading = ref(false);
const saving = ref(false);
const editable = ref(true);
const error = ref('');
const notice = ref('');
const rows = ref<SourceRootConfigItem[]>([]);

// Built-in directory browser state (null = closed, -1 = add new row, >=0 = replace row index)
const browserTarget = ref<number | null>(null);
const browserLoading = ref(false);
const browserError = ref('');
const browserData = ref<HostDirBrowseResult>({ path: '', parent_path: null, entries: [] });

async function load() {
  loading.value = true;
  error.value = '';
  notice.value = '';
  browserTarget.value = null;
  try {
    const res = await getSourceRootsConfig();
    editable.value = res.editable;
    rows.value = res.roots.map(item => ({ ...item }));
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

watch(() => props.open, open => {
  if (open) void load();
}, { immediate: true });

async function loadBrowserPath(path = '') {
  browserLoading.value = true;
  browserError.value = '';
  try {
    browserData.value = await browseHostDirectories(path);
  } catch (err) {
    browserError.value = err instanceof Error ? err.message : String(err);
  } finally {
    browserLoading.value = false;
  }
}

function openBrowser(targetIndex: number, initialPath = '') {
  if (saving.value || !editable.value) return;
  browserTarget.value = targetIndex;
  error.value = '';
  notice.value = '';
  void loadBrowserPath(initialPath);
}

function confirmBrowserPick(pickedPath: string, pickedLabel?: string) {
  const normalizedPath = pickedPath.trim();
  if (!normalizedPath || browserTarget.value === null) return;
  const target = browserTarget.value;
  browserTarget.value = null;
  if (target < 0) {
    if (rows.value.some(item => item.path.trim().toLowerCase() === normalizedPath.toLowerCase())) {
      notice.value = `目录已在列表中：${normalizedPath}`;
      return;
    }
    rows.value.push({
      label: pickedLabel?.trim() || normalizedPath,
      path: normalizedPath,
      available: true,
    });
  } else {
    const row = rows.value[target];
    if (row) {
      row.path = normalizedPath;
      if (!row.label.trim()) row.label = pickedLabel?.trim() || normalizedPath;
      row.available = true;
    }
  }
}

function addManualRow() {
  rows.value.push({ label: '', path: '' });
  error.value = '';
  notice.value = '';
}

function removeRow(index: number) {
  rows.value.splice(index, 1);
  error.value = '';
  notice.value = '';
}

async function save() {
  if (saving.value || !editable.value) return;
  saving.value = true;
  error.value = '';
  notice.value = '';
  try {
    const payload = rows.value
      .map(item => ({
        ...(item.id ? { id: item.id } : {}),
        label: item.label.trim(),
        path: item.path.trim(),
      }))
      .filter(item => item.path.length > 0);
    const res = await saveSourceRootsConfig(payload);
    rows.value = res.roots.map(item => ({ ...item }));
    notice.value = res.enabled
      ? `已保存 ${res.roots.length} 个数据目录并立即生效，无需重启服务。`
      : '已清空数据目录配置（主机硬盘直选已关闭）。';
    window.dispatchEvent(new CustomEvent('geosv:source-roots-updated', { detail: res }));
    emit('saved', res.enabled);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    saving.value = false;
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="sr-backdrop" role="dialog" aria-modal="true" aria-label="数据目录配置" @click.self="!saving && emit('close')">
      <section class="sr-modal">
        <header class="sr-header">
          <div>
            <h3>数据目录配置</h3>
            <p>配置存放原始模型或工程数据的本机目录（支持多个）；配置后新建任务与重新挂载均可直接从硬盘勾选，无需上传复制。</p>
          </div>
          <button type="button" class="sr-close" :disabled="saving" aria-label="关闭" @click="emit('close')">×</button>
        </header>

        <div class="sr-body">
          <template v-if="browserTarget !== null">
            <div class="sr-browser-bar">
              <button type="button" class="sr-btn" :disabled="browserLoading || browserData.parent_path === null"
                @click="loadBrowserPath(browserData.parent_path ?? '')">返回上级</button>
              <span class="sr-browser-path" :title="browserData.path || '此电脑'">{{ browserData.path || '此电脑（选择盘符）' }}</span>
              <button v-if="browserData.path" type="button" class="sr-btn primary" :disabled="browserLoading"
                @click="confirmBrowserPick(browserData.path, browserData.label)">选择当前目录</button>
              <button type="button" class="sr-btn" @click="browserTarget = null">返回列表</button>
            </div>
            <p v-if="browserError" class="sr-error" role="alert">{{ browserError }}</p>
            <p v-if="browserLoading" class="sr-state">正在读取目录…</p>
            <div v-else class="sr-dir-list">
              <div v-if="!browserData.entries.length" class="sr-empty">当前目录下没有子文件夹，可点击上方「选择当前目录」。</div>
              <div v-for="entry in browserData.entries" :key="entry.path" class="sr-dir-item">
                <button type="button" class="sr-dir-enter" @click="loadBrowserPath(entry.path)">📁 {{ entry.name }}</button>
                <button type="button" class="sr-dir-pick" @click="confirmBrowserPick(entry.path, entry.label)">选定</button>
              </div>
            </div>
          </template>
          <template v-else>
            <p v-if="loading" class="sr-state">正在读取已配置的数据目录…</p>
            <template v-else>
              <div v-if="!rows.length" class="sr-empty">尚未配置数据目录，点击下方「＋ 添加目录」浏览并选择。</div>
              <div v-for="(row, index) in rows" :key="index" class="sr-row">
                <div class="sr-row-fields">
                  <label class="sr-field sr-label-field">
                    <span>显示名称</span>
                    <input v-model="row.label" type="text" :disabled="saving || !editable" placeholder="例如：E盘工程数据" />
                  </label>
                  <label class="sr-field sr-path-field">
                    <span>本机路径</span>
                    <input v-model="row.path" type="text" :disabled="saving || !editable" placeholder="例如：E:\Projects 或 D:\Models" />
                  </label>
                </div>
                <div class="sr-row-meta">
                  <span v-if="row.available === true" class="sr-badge ok">可读</span>
                  <span v-else-if="row.available === false" class="sr-badge warn">不可访问</span>
                  <button v-if="editable" type="button" class="sr-browse" :disabled="saving" @click="openBrowser(index, row.path)">浏览目录…</button>
                  <button v-if="editable" type="button" class="sr-remove" :disabled="saving" @click="removeRow(index)">删除</button>
                </div>
              </div>
              <div v-if="editable" class="sr-add-bar">
                <button type="button" class="sr-add" :disabled="saving" @click="openBrowser(-1)">＋ 添加目录</button>
                <button type="button" class="sr-manual" :disabled="saving" @click="addManualRow">手动输入路径</button>
              </div>
            </template>
            <p v-if="error" class="sr-error" role="alert">{{ error }}</p>
            <p v-if="notice" class="sr-notice" role="status">{{ notice }}</p>
          </template>
        </div>

        <footer v-if="browserTarget === null" class="sr-footer">
          <button type="button" class="sr-btn" :disabled="saving" @click="emit('close')">关闭</button>
          <button v-if="editable" type="button" class="sr-btn primary" :disabled="saving || loading" @click="save">
            {{ saving ? '正在校验并保存…' : '保存并立即生效' }}
          </button>
        </footer>
      </section>
    </div>
  </Teleport>
</template>

<style scoped>
.sr-backdrop { position: fixed; inset: 0; z-index: 1200; display: grid; place-items: center; padding: 20px; background: rgba(4, 10, 18, 0.72); backdrop-filter: blur(4px); }
.sr-modal { width: min(700px, 100%); max-height: 86vh; display: flex; flex-direction: column; border: 1px solid #35506d; border-radius: 12px; background: #0c1828; color: #edf5ff; box-shadow: 0 22px 54px rgba(0, 0, 0, 0.6); }
.sr-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; padding: 16px 20px; border-bottom: 1px solid #22364c; }
.sr-header h3 { margin: 0 0 4px; font-size: 16px; }
.sr-header p { margin: 0; font-size: 12px; color: #9fb7ce; line-height: 1.5; }
.sr-close { border: 1px solid #35506d; border-radius: 6px; background: #13253a; color: #c7daec; width: 30px; height: 30px; font-size: 18px; line-height: 1; cursor: pointer; flex: none; }
.sr-body { padding: 16px 20px; overflow-y: auto; display: flex; flex-direction: column; gap: 10px; }
.sr-state, .sr-empty { margin: 0; padding: 12px; border: 1px dashed #2e4963; border-radius: 8px; color: #9fb7ce; font-size: 13px; text-align: center; }
.sr-browser-bar { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.sr-browser-path { flex: 1 1 200px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; padding: 6px 10px; border: 1px solid #29415a; border-radius: 6px; background: #091422; color: #c7daec; font-size: 12px; }
.sr-dir-list { display: flex; flex-direction: column; gap: 6px; max-height: 48vh; overflow-y: auto; }
.sr-dir-item { display: flex; align-items: center; gap: 8px; padding: 4px 6px; border: 1px solid #22364c; border-radius: 7px; background: #091422; }
.sr-dir-item:hover { border-color: #3d6287; background: #0f2034; }
.sr-dir-enter { flex: 1 1 auto; text-align: left; padding: 6px 8px; border: none; background: transparent; color: #edf5ff; font-size: 13px; cursor: pointer; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.sr-dir-pick { flex: none; padding: 5px 12px; border: 1px solid #4d8a7a; border-radius: 6px; background: #143a33; color: #d8fff0; font-size: 12px; cursor: pointer; }
.sr-row { display: flex; flex-direction: column; gap: 8px; padding: 10px 12px; border: 1px solid #29415a; border-radius: 8px; background: #091422; }
.sr-row-fields { display: grid; grid-template-columns: 180px minmax(0, 1fr); gap: 10px; }
.sr-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: #a8b9cd; }
.sr-field input { box-sizing: border-box; width: 100%; padding: 7px 9px; border: 1px solid #35506d; border-radius: 6px; background: #0f2034; color: #edf5ff; font-size: 13px; }
.sr-row-meta { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.sr-badge { padding: 2px 8px; border-radius: 999px; font-size: 11px; }
.sr-badge.ok { background: rgba(16, 185, 129, 0.16); border: 1px solid rgba(52, 211, 153, 0.4); color: #86efac; }
.sr-badge.warn { background: rgba(245, 158, 11, 0.16); border: 1px solid rgba(251, 191, 36, 0.45); color: #fde68a; }
.sr-browse { padding: 4px 10px; border: 1px solid #35506d; border-radius: 6px; background: #13253a; color: #c7daec; font-size: 12px; cursor: pointer; }
.sr-remove { padding: 4px 10px; border: 1px solid #593540; border-radius: 6px; background: #26141a; color: #fda4af; font-size: 12px; cursor: pointer; }
.sr-add-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.sr-add { padding: 6px 12px; border: 1px dashed #45688c; border-radius: 7px; background: #102135; color: #93c5fd; font-size: 13px; cursor: pointer; }
.sr-manual { padding: 6px 10px; border: 1px solid #2b4560; border-radius: 7px; background: transparent; color: #9fb7ce; font-size: 12px; cursor: pointer; }
.sr-manual:hover { color: #edf5ff; border-color: #45688c; }
.sr-error { margin: 4px 0 0; padding: 8px 10px; border: 1px solid rgba(248, 113, 113, 0.45); border-radius: 6px; background: rgba(127, 29, 29, 0.35); color: #fecaca; font-size: 13px; }
.sr-notice { margin: 4px 0 0; padding: 8px 10px; border: 1px solid rgba(52, 211, 153, 0.4); border-radius: 6px; background: rgba(16, 185, 129, 0.14); color: #86efac; font-size: 13px; }
.sr-footer { display: flex; justify-content: flex-end; gap: 10px; padding: 14px 20px; border-top: 1px solid #22364c; }
.sr-btn { padding: 7px 14px; border: 1px solid #385574; border-radius: 7px; background: #13253a; color: #d9e6f3; font-size: 13px; cursor: pointer; }
.sr-btn.primary { border-color: #65d9b4; background: #143a33; color: #d8fff0; }
.sr-btn:disabled, .sr-add:disabled, .sr-manual:disabled, .sr-browse:disabled, .sr-remove:disabled { opacity: 0.55; cursor: not-allowed; }
@media (max-width: 640px) { .sr-row-fields { grid-template-columns: 1fr; } }
</style>
