<script setup lang="ts">
import { ref, watch } from 'vue';
import { listLocalMergeDirs, mkdirLocalMergeDir, type LocalDirListing } from '../api/merge-api';

const LAST_DIR_KEY = 'geosv-merge-last-output-dir';

const props = defineProps<{
  open: boolean;
  operation: 'merge' | 'generate';
  apiPrefix?: string;
}>();

const emit = defineEmits<{
  cancel: [];
  confirm: [directory: string | null];
}>();

const loading = ref(false);
const error = ref('');
const pathInput = ref('');
const newFolderName = ref('');
const creatingFolder = ref(false);
const listing = ref<LocalDirListing>({
  supported: true,
  path: '',
  parent: null,
  free_gb: null,
  drives: [],
  entries: [],
});

async function browse(targetPath: string) {
  loading.value = true;
  error.value = '';
  try {
    const res = await listLocalMergeDirs(targetPath, props.apiPrefix);
    listing.value = res;
    pathInput.value = res.path || '';
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

watch(() => props.open, async (opened) => {
  if (!opened) return;
  newFolderName.value = '';
  error.value = '';
  const remembered = localStorage.getItem(LAST_DIR_KEY) || '';
  if (remembered) {
    try {
      const res = await listLocalMergeDirs(remembered, props.apiPrefix);
      listing.value = res;
      pathInput.value = res.path;
      return;
    } catch {
      /* fallback to drives */
    }
  }
  await browse('');
  if (listing.value.drives.length && !listing.value.path) {
    const preferred = listing.value.drives.find(d => d.name.toUpperCase() === 'D:') ?? listing.value.drives[0];
    if (preferred) await browse(preferred.path);
  }
});

async function goInputPath() {
  if (!pathInput.value.trim()) {
    await browse('');
    return;
  }
  await browse(pathInput.value.trim());
}

async function createFolder() {
  if (!listing.value.path || !newFolderName.value.trim()) return;
  creatingFolder.value = true;
  error.value = '';
  try {
    const created = await mkdirLocalMergeDir(listing.value.path, newFolderName.value.trim(), props.apiPrefix);
    newFolderName.value = '';
    await browse(created.path);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    creatingFolder.value = false;
  }
}

function submitSelected() {
  const chosen = pathInput.value.trim() || listing.value.path;
  if (!chosen) {
    error.value = '请先选择一个保存目录';
    return;
  }
  localStorage.setItem(LAST_DIR_KEY, chosen);
  emit('confirm', chosen);
}
</script>

<template>
  <div v-if="open" class="local-dir-backdrop" @click.self="emit('cancel')">
    <div class="local-dir-modal" role="dialog" aria-modal="true">
      <header class="local-dir-header">
        <h3>{{ operation === 'merge' ? '选择合并 PLY 保存目录' : '选择 LOD 流式数据保存目录' }}</h3>
        <button type="button" class="local-dir-close" @click="emit('cancel')">×</button>
      </header>
      <p class="local-dir-hint">将在所选目录下自动新建独立子目录直接落盘，不重复占用 runtime 空间。</p>

      <div class="local-dir-drives">
        <button
          v-for="drive in listing.drives"
          :key="drive.path"
          type="button"
          class="local-dir-drive-btn"
          :class="{ active: listing.path.toUpperCase().startsWith(drive.name.toUpperCase()) }"
          @click="browse(drive.path)"
        >
          <strong>{{ drive.name }}</strong>
          <span v-if="drive.free_gb !== null">剩 {{ drive.free_gb }} GB</span>
        </button>
      </div>

      <div class="local-dir-path-bar">
        <button type="button" :disabled="loading || !listing.parent" @click="browse(listing.parent || '')">上一级</button>
        <input
          v-model="pathInput"
          type="text"
          placeholder="输入或粘贴本机目录，如 D:\temp"
          @keydown.enter.prevent="goInputPath"
        >
        <button type="button" :disabled="loading" @click="goInputPath">进入</button>
      </div>

      <div class="local-dir-list">
        <div v-if="loading" class="local-dir-empty">正在读取目录…</div>
        <div v-else-if="!listing.entries.length" class="local-dir-empty">当前目录下无子文件夹（可直接保存到此目录）</div>
        <button
          v-for="entry in listing.entries"
          :key="entry.path"
          type="button"
          class="local-dir-row"
          @click="browse(entry.path)"
        >
          <span>📁 {{ entry.name }}</span>
        </button>
      </div>

      <div class="local-dir-mkdir">
        <input
          v-model="newFolderName"
          type="text"
          placeholder="在当前目录新建子文件夹…"
          :disabled="!listing.path || creatingFolder"
          @keydown.enter.prevent="createFolder"
        >
        <button type="button" :disabled="!listing.path || !newFolderName.trim() || creatingFolder" @click="createFolder">新建文件夹</button>
      </div>

      <p v-if="error" class="local-dir-error" role="alert">{{ error }}</p>

      <footer class="local-dir-footer">
        <button type="button" class="local-dir-secondary" @click="emit('confirm', null)">使用默认任务目录</button>
        <div class="local-dir-actions">
          <button type="button" @click="emit('cancel')">取消</button>
          <button type="button" class="local-dir-primary" :disabled="loading || !(pathInput.trim() || listing.path)" @click="submitSelected">
            {{ operation === 'merge' ? '确认并开始合并' : '确认并生成流式' }}
          </button>
        </div>
      </footer>
    </div>
  </div>
</template>

<style scoped>
.local-dir-backdrop { position: fixed; inset: 0; z-index: 9999; background: rgba(4, 10, 20, 0.72); backdrop-filter: blur(4px); display: grid; place-items: center; padding: 16px; }
.local-dir-modal { width: min(620px, 95vw); max-height: 84vh; display: flex; flex-direction: column; gap: 10px; padding: 16px; border-radius: 10px; border: 1px solid #3c5b7c; background: #0e1d31; color: #e6f2ff; box-shadow: 0 20px 50px rgba(0, 0, 0, 0.55); }
.local-dir-header { display: flex; align-items: center; justify-content: space-between; }
.local-dir-header h3 { margin: 0; font-size: 16px; }
.local-dir-close { background: transparent; border: none; color: #9ec0df; font-size: 20px; cursor: pointer; padding: 0 6px; }
.local-dir-hint { margin: 0; font-size: 12px; color: #9fc2e0; }
.local-dir-drives { display: flex; flex-wrap: wrap; gap: 6px; }
.local-dir-drive-btn { display: inline-flex; align-items: center; gap: 6px; padding: 5px 10px; border-radius: 6px; border: 1px solid #355474; background: #142842; color: #d6e9fb; font-size: 12px; cursor: pointer; }
.local-dir-drive-btn.active { border-color: #65d9b4; background: #183a4a; color: #ffffff; }
.local-dir-path-bar, .local-dir-mkdir { display: flex; gap: 6px; }
.local-dir-path-bar input, .local-dir-mkdir input { flex: 1; min-width: 0; padding: 6px 8px; border-radius: 6px; border: 1px solid #385574; background: #091525; color: #e6f2ff; font-size: 13px; }
.local-dir-path-bar button, .local-dir-mkdir button, .local-dir-footer button { padding: 6px 12px; border-radius: 6px; border: 1px solid #3b5b7c; background: #17304d; color: #e6f2ff; font-size: 13px; cursor: pointer; }
.local-dir-path-bar button:disabled, .local-dir-mkdir button:disabled, .local-dir-footer button:disabled { opacity: 0.45; cursor: not-allowed; }
.local-dir-list { flex: 1; min-height: 200px; max-height: 300px; overflow-y: auto; border: 1px solid #2b4562; border-radius: 6px; background: #091525; padding: 4px; display: flex; flex-direction: column; gap: 2px; }
.local-dir-row { text-align: left; padding: 6px 8px; border: none; border-radius: 4px; background: transparent; color: #dcecff; font-size: 13px; cursor: pointer; }
.local-dir-row:hover { background: #183250; }
.local-dir-empty { padding: 24px 12px; text-align: center; font-size: 12px; color: #84a6c6; }
.local-dir-error { margin: 0; font-size: 12px; color: #ff9f87; }
.local-dir-footer { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding-top: 4px; }
.local-dir-actions { display: flex; gap: 8px; }
.local-dir-primary { border-color: #4dc89f !important; background: #1d6b56 !important; font-weight: 600; }
.local-dir-secondary { background: transparent !important; color: #9fc2e0 !important; }
</style>
