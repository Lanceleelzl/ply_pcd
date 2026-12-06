<script setup lang="ts">
import { ref, watch } from 'vue';
import { listEditorTasks, type EditorTask } from '../api/gaussian-editor-api';

export type PickedEditorVersion = {
  task_id: string;
  filename: string;
  version: string;
  levels: { level: number; count: number; bytes: number; coordinate_mode?: string }[];
  epsg: string;
  offset: [string, string, string];
};

const props = defineProps<{
  open: boolean;
  workspaceId: string;
}>();

const emit = defineEmits<{
  close: [];
  confirm: [picked: PickedEditorVersion];
}>();

const loading = ref(false);
const error = ref('');
const choices = ref<PickedEditorVersion[]>([]);

function extractChoices(tasks: EditorTask[]): PickedEditorVersion[] {
  const list: PickedEditorVersion[] = [];
  for (const t of tasks) {
    for (const v of t.versions ?? []) {
      const available = (v.levels ?? []).filter((lvl) => lvl.file_available !== false);
      if (!available.length) continue;
      const geo = v.state?.geography;
      const epsg = geo?.source_epsg ? String(geo.source_epsg) : (t.coordinate_metadata?.epsg || '');
      const rawOffset = geo?.projected_origin ?? t.coordinate_metadata?.offset ?? [null, null, null];
      const offset: [string, string, string] = [
        rawOffset[0] != null ? String(rawOffset[0]) : '',
        rawOffset[1] != null ? String(rawOffset[1]) : '',
        rawOffset[2] != null ? String(rawOffset[2]) : '',
      ];
      list.push({
        task_id: t.task_id,
        filename: t.filename,
        version: v.version,
        levels: available.map((lvl) => ({
          level: lvl.level,
          count: lvl.count,
          bytes: lvl.bytes,
          coordinate_mode: lvl.coordinate_mode,
        })),
        epsg,
        offset,
      });
    }
  }
  return list;
}

async function load() {
  if (!props.open || !props.workspaceId) return;
  loading.value = true;
  error.value = '';
  try {
    const tasks = await listEditorTasks(props.workspaceId);
    choices.value = extractChoices(tasks);
  } catch (err) {
    error.value = err instanceof Error ? err.message : String(err);
  } finally {
    loading.value = false;
  }
}

watch(
  () => props.open,
  (isOpen) => {
    if (isOpen) void load();
  },
  { immediate: true },
);
</script>

<template>
  <div v-if="open" class="ed-picker-backdrop" role="dialog" aria-modal="true" @click.self="emit('close')">
    <section class="ed-picker-modal">
      <header class="ed-picker-head">
        <h3>从同工作区编辑成果直选（免下载上传）</h3>
        <button type="button" class="close-btn" @click="emit('close')">×</button>
      </header>
      <div class="ed-picker-body">
        <p v-if="loading" class="info">正在加载可用编辑成果版本…</p>
        <p v-else-if="error" class="err">{{ error }}</p>
        <p v-else-if="!choices.length" class="info">当前工作区暂无可直连的已完成编辑成果版本</p>
        <ul v-else class="choice-list">
          <li v-for="item in choices" :key="`${item.task_id}-${item.version}`" @click="emit('confirm', item)">
            <div class="choice-main">
              <strong>{{ item.filename }} · {{ item.version }}</strong>
              <span class="badge">{{ item.levels.length }} 个 LOD</span>
            </div>
            <small>
              EPSG: {{ item.epsg || '待确认' }} · 总点数 {{ item.levels[0]?.count.toLocaleString() }}
            </small>
          </li>
        </ul>
      </div>
      <footer class="ed-picker-foot">
        <button type="button" class="btn-cancel" @click="emit('close')">取消</button>
      </footer>
    </section>
  </div>
</template>

<style scoped>
.ed-picker-backdrop {
  position: fixed;
  inset: 0;
  z-index: 65;
  background: rgba(5, 10, 18, 0.72);
  display: grid;
  place-items: center;
  padding: 16px;
}
.ed-picker-modal {
  width: min(560px, 100%);
  max-height: 80vh;
  display: flex;
  flex-direction: column;
  background: #141a24;
  border: 1px solid #303c4e;
  border-radius: 8px;
  color: #e2ecf7;
}
.ed-picker-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 12px 16px;
  border-bottom: 1px solid #293445;
}
.ed-picker-head h3 {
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
.ed-picker-body {
  padding: 10px 16px;
  overflow: auto;
  min-height: 180px;
}
.choice-list {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 6px;
}
.choice-list li {
  display: grid;
  gap: 3px;
  padding: 8px 10px;
  border-radius: 5px;
  background: #1a2230;
  border: 1px solid #2e3b4e;
  cursor: pointer;
}
.choice-list li:hover {
  background: #233044;
  border-color: #38bdf8;
}
.choice-main {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
.badge {
  font-size: 11px;
  padding: 1px 6px;
  border-radius: 3px;
  background: #163a4c;
  color: #7dd3fc;
}
.choice-list small {
  color: #9cb0c9;
  font-size: 12px;
}
.info {
  color: #9cb0c9;
  font-size: 13px;
}
.err {
  color: #fca5a5;
  font-size: 13px;
}
.ed-picker-foot {
  display: flex;
  justify-content: flex-end;
  padding: 10px 16px;
  border-top: 1px solid #293445;
}
.btn-cancel {
  background: #202d40;
  border: 1px solid #35445a;
  color: #d6e4f5;
  border-radius: 4px;
  padding: 6px 14px;
  cursor: pointer;
}
</style>
