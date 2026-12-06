<script setup lang="ts">
import type { TransformParameters } from '../../coordinate-math';
import type { ModelUploadSelection } from '../../api/contracts';
import { onMounted, onUnmounted, ref } from 'vue';
import TransformEditor from './TransformEditor.vue';
import HostSourcePickerModal, { type PickedHostFile } from '../HostSourcePickerModal.vue';
import { listSourceRoots } from '../../api/merge-api';
import { pickDirectory } from '../../shared/directory-selection';

const props = defineProps<{ model: 'a' | 'b'; file?: ModelUploadSelection; transform: TransformParameters }>();
const emit = defineEmits<{
  'update:file': [value: ModelUploadSelection | undefined];
  'update:transform': [value: TransformParameters];
}>();
const fallbackDirectoryInput = ref<HTMLInputElement>();
const scanningText = ref('');
const hostSourcesEnabled = ref(false);
const hostPickerOpen = ref(false);

function refreshSourceRootsFlag(): void {
  void listSourceRoots().then(res => { hostSourcesEnabled.value = Boolean(res.enabled); }).catch(() => { hostSourcesEnabled.value = false; });
}

onMounted(() => {
  refreshSourceRootsFlag();
  window.addEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
});
onUnmounted(() => {
  window.removeEventListener('geosv:source-roots-updated', refreshSourceRootsFlag);
});

async function applySelection(
  selected: File[],
  shape: 'file' | 'directory',
  label?: string,
  paths?: string[],
): Promise<void> {
  if (!selected.length) {
    emit('update:file', undefined);
    return;
  }
  const relative = selected[0].webkitRelativePath;
  emit('update:file', {
    files: selected,
    shape,
    label: label ?? (shape === 'directory' ? (relative.split('/')[0] || '数据集目录') : selected[0].name),
    bytes: selected.reduce((total, item) => total + item.size, 0),
    paths,
  });
}

async function choose(event: Event, shape: 'file' | 'directory'): Promise<void> {
  const selected = Array.from((event.target as HTMLInputElement).files ?? []);
  await applySelection(selected, shape);
}

async function chooseDirectory(): Promise<void> {
  try {
    const selection = await pickDirectory(
      () => fallbackDirectoryInput.value?.click(),
      (count, name) => {
        scanningText.value = count > 0 ? `正在扫描「${name}」（已读取 ${count} 个文件）…` : `正在扫描「${name}」…`;
      },
    );
    if (selection) await applySelection(selection.files, 'directory', selection.name, selection.paths);
  } finally {
    scanningText.value = '';
  }
}

function applyHostSelection(picked: PickedHostFile[]): void {
  hostPickerOpen.value = false;
  if (!picked.length) return;
  const item = picked[0];
  emit('update:file', {
    files: [],
    shape: 'host',
    label: item.name,
    bytes: item.bytes ?? 0,
    hostSource: { root_id: item.root_id, relative_path: item.relative_path },
  });
}
</script>

<template>
  <article class="model-upload-card" :class="`model-${model}`">
    <div class="model-card-heading">
      <span class="model-letter">{{ model.toUpperCase() }}</span>
      <div>
        <h3>模型 {{ model.toUpperCase() }}</h3>
        <p>PLY、PCD、LAS、LAZ、SOG、SPZ 或数据集 ZIP</p>
      </div>
    </div>
    <div class="file-dropzone">
      <div class="file-source-row">
        <button v-if="hostSourcesEnabled" type="button" class="file-action" :class="{ active: file?.shape === 'host' }" title="直接读取本机数据目录" @click="hostPickerOpen = true">
          从数据目录选择
        </button>
        <label class="file-action" :class="{ active: file?.shape === 'file' }" title="会复制上传到项目目录">
          <input type="file" accept=".ply,.pcd,.las,.laz,.sog,.spz,.zip" @change="choose($event, 'file')">
          选择文件／ZIP
        </label>
        <button type="button" class="file-action" :class="{ active: file?.shape === 'directory' }" title="会复制上传到项目目录" @click="chooseDirectory">
          选择数据集目录
        </button>
        <input ref="fallbackDirectoryInput" class="directory-input-fallback" type="file" webkitdirectory multiple @change="choose($event, 'directory')">
      </div>
      <div class="file-selection-status">
        <strong>{{ scanningText || (file ? `${file.shape === 'host' ? '已从数据目录选择' : file.shape === 'directory' ? '已选择目录' : '已选择文件'}：${file.label}` : '尚未选择数据') }}</strong>
        <small v-if="file">{{ file.shape === 'host' ? `${(file.bytes / 1024 / 1024).toFixed(1)} MB` : `${file.files.length} 个文件，${(file.bytes / 1024 / 1024).toFixed(1)} MB` }}</small>
      </div>
      <p class="dataset-guidance">
        LCC：选择包含唯一 <code>.lcc</code>、<code>Index.bin</code>、<code>Data.bin</code> 的目录；
        LCC2：选择包含唯一 <code>.lcc2</code> 和完整 <code>data/</code> 的目录。
      </p>
    </div>
    <TransformEditor :model="model" :model-value="transform" @update:model-value="emit('update:transform', $event)" />
    <HostSourcePickerModal
      :open="hostPickerOpen"
      :title="`为模型 ${model.toUpperCase()} 从数据目录选择文件`"
      ext=".ply,.pcd,.las,.laz,.sog,.spz,.zip"
      @close="hostPickerOpen = false"
      @confirm="applyHostSelection($event)"
    />
  </article>
</template>
