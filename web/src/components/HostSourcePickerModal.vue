<script setup lang="ts">
import { ref, watch } from 'vue';
import {
  browseSourceDirectory,
  listSourceRoots,
  type SourceBrowseEntry,
  type SourceBrowseResult,
  type SourceRootInfo,
} from '../api/merge-api';

export type PickedHostFile = { root_id: string; relative_path: string; name: string; bytes: number };

const props = defineProps<{
  open: boolean;
  title?: string;
  ext?: string;
}>();

const emit = defineEmits<{
  close: [];
  confirm: [files: PickedHostFile[]];
}>();

const roots = ref<SourceRootInfo[]>([]);
const currentRootId = ref('');
const current = ref<SourceBrowseResult | null>(null);
const selected = ref<PickedHostFile[]>([]);
const loading = ref(false);
const error = ref('');
let browseSeq = 0;

function formatBytes(bytes?: number): string {
  if (!bytes || bytes <= 0) return '';
  if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(2)} GiB`;
  if (bytes >= 1024 ** 2) return `${(bytes / 1024 ** 2).toFixed(1)} MiB`;
  return `${(bytes / 1024).toFixed(1)} KiB`;
}

async function openDir(rootId: string, path = '') {
  if (!rootId) return;
  const seq = ++browseSeq;
  loading.value = true;
  error.value = '';
  try {
    const result = await browseSourceDirectory(rootId, path, props.ext ?? '.ply');
    if (seq !== browseSeq) return;
    currentRootId.value = result.root_id;
    current.value = result;
  } catch (err) {
    if (seq !== browseSeq) return;
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    if (seq === browseSeq) {
      loading.value = false;
    }
  }
}

async function init() {
  selected.value = [];
  error.value = '';
  loading.value = true;
  try {
    const info = await listSourceRoots();
    roots.value = info.roots.filter((r) => r.available);
    if (roots.value.length) {
      await openDir(roots.value[0].id, '');
    } else {
      current.value = null;
      error.value = '未配置可用的主机受控数据根目录（请在 config/local.json 的 source_roots 或环境变量 REGISTRATION_SOURCE_ROOTS 中配置）';
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) void init();
  },
  { immediate: true },
);

function activeRootId(): string {
  return current.value?.root_id || currentRootId.value;
}

function isSelected(entry: SourceBrowseEntry): boolean {
  const rid = activeRootId();
  return selected.value.some((s) => s.root_id === rid && s.relative_path === entry.relative_path);
}

function toggleEntry(entry: SourceBrowseEntry) {
  const rid = activeRootId();
  if (entry.kind === 'directory') {
    void openDir(rid, entry.relative_path);
    return;
  }
  const idx = selected.value.findIndex((s) => s.root_id === rid && s.relative_path === entry.relative_path);
  if (idx >= 0) {
    selected.value.splice(idx, 1);
  } else {
    selected.value.push({
      root_id: rid,
      relative_path: entry.relative_path,
      name: entry.name,
      bytes: entry.bytes ?? 0,
    });
  }
}
</script>

<template>
  <div v-if="open" class="host-picker-backdrop" role="dialog" aria-modal="true" @click.self="emit('close')">
    <section class="host-picker-modal">
      <header class="host-picker-head">
        <h3>{{ title || '从主机硬盘直选模型（只读零拷贝）' }}</h3>
        <button type="button" class="close-btn" @click="emit('close')">×</button>
      </header>

      <div class="host-picker-bar">
        <select v-if="roots.length" :value="currentRootId" @change="openDir(($event.target as HTMLSelectElement).value, '')">
          <option v-for="r in roots" :key="r.id" :value="r.id">{{ r.label }}</option>
        </select>
        <button v-if="current && current.parent_path !== null" type="button" @click="openDir(current.root_id, current.parent_path ?? '')">
          ↑ 上一级
        </button>
        <span class="path-crumb">/{{ current?.path || '' }}</span>
      </div>

      <div class="host-picker-body">
        <p v-if="loading" class="picker-info">正在读取目录…</p>
        <p v-else-if="error" class="picker-err">{{ error }}</p>
        <ul v-else-if="current" class="picker-list">
          <li
            v-for="entry in current.entries"
            :key="entry.relative_path"
            :class="{ dir: entry.kind === 'directory', active: isSelected(entry) }"
            @click="toggleEntry(entry)"
          >
            <span class="entry-name">{{ entry.kind === 'directory' ? '📁' : '📄' }} {{ entry.name }}</span>
            <span v-if="entry.kind === 'file'" class="entry-size">{{ formatBytes(entry.bytes) }}</span>
          </li>
          <li v-if="!current.entries.length" class="picker-empty">当前目录下无匹配文件</li>
        </ul>
      </div>

      <footer class="host-picker-foot">
        <span class="picked-summary">已选 {{ selected.length }} 个文件（零拷贝直读）</span>
        <div class="foot-actions">
          <button type="button" class="btn-cancel" @click="emit('close')">取消</button>
          <button type="button" class="btn-ok" :disabled="!selected.length" @click="emit('confirm', [...selected])">确定</button>
        </div>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.host-picker-backdrop {
  position: fixed;
  inset: 0;
  z-index: 65;
  background: rgba(5, 10, 18, 0.72);
  display: grid;
  place-items: center;
  padding: 16px;
}
.host-picker-modal {
  width: min(620px, 100%);
  max-height: 82vh;
  display: flex;
  flex-direction: column;
  background: #141a24;
  border: 1px solid #303c4e;
  border-radius: 8px;
  color: #e2ecf7;
}
.host-picker-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 16px;
  border-bottom: 1px solid #293445;
}
.host-picker-head h3 {
  margin: 0;
  font-size: 15px;
}
.close-btn {
  background: transparent;
  border: 0;
  color: #9cb0c9;
  font-size: 20px;
  cursor: pointer;
}
.host-picker-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 16px;
  border-bottom: 1px solid #243040;
  font-size: 12px;
}
.host-picker-bar select,
.host-picker-bar button {
  background: #1b2432;
  border: 1px solid #35445a;
  color: #e2ecf7;
  border-radius: 4px;
  padding: 4px 8px;
}
.path-crumb {
  color: #9cb0c9;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.host-picker-body {
  padding: 8px 16px;
  overflow: auto;
  min-height: 220px;
}
.picker-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 4px;
}
.picker-list li {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 6px 10px;
  border-radius: 4px;
  background: #1a2230;
  border: 1px solid transparent;
  cursor: pointer;
  font-size: 13px;
}
.picker-list li:hover {
  background: #233044;
}
.picker-list li.active {
  background: #163a4c;
  border-color: #38bdf8;
  color: #e0f7ff;
}
.entry-size {
  font-size: 12px;
  color: #7dd3fc;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.picker-err {
  color: #fca5a5;
  font-size: 13px;
}
.picker-info,
.picker-empty {
  color: #9cb0c9;
  font-size: 13px;
}
.host-picker-foot {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 10px 16px;
  border-top: 1px solid #293445;
  font-size: 12px;
}
.foot-actions {
  display: flex;
  gap: 8px;
}
.btn-cancel,
.btn-ok {
  padding: 6px 14px;
  border-radius: 4px;
  cursor: pointer;
}
.btn-cancel {
  background: #202d40;
  border: 1px solid #35445a;
  color: #d6e4f5;
}
.btn-ok {
  background: #135572;
  border: 1px solid #38bdf8;
  color: #ffffff;
}
.btn-ok:disabled {
  opacity: 0.4;
  cursor: not-allowed;
}
</style>
