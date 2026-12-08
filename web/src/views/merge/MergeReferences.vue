<script setup lang="ts">
import type * as pc from 'playcanvas';
import proj4 from 'proj4';
import { onBeforeUnmount, ref, watch } from 'vue';
import type { VectorData } from '../viewer/vector-data';
import { VectorLayer } from '../viewer/vector-layer';
import { definition, isGeographic } from '../viewer/viewer-origin';

export interface MergeReferenceOrigin {
  epsg: number;
  offset: [number, number, number];
}

const props = defineProps<{ app?: pc.Application; origin?: MergeReferenceOrigin; taskId?: string; buttonClass?: string; label?: string }>();
const emit = defineEmits<{ notify: [message: string] }>();
const picker = ref<HTMLInputElement>();
const busy = ref(false);
const datasets: VectorData[] = [];
const layers = new Set<VectorLayer>();
let request = new AbortController();

function clearLayers() {
  request.abort();
  for (const layer of layers) layer.destroy();
  layers.clear();
}

async function display(data: VectorData, signal: AbortSignal) {
  const { app, origin } = props;
  if (!app || !origin || signal.aborted) return;
  const projection = proj4.defs('EPSG:' + origin.epsg);
  if (isGeographic(origin.epsg) || projection?.projName === 'longlat')
    throw Error('请在目标模型卡片中设置有效的投影 EPSG');
  definition(origin.epsg);
  const layer = new VectorLayer(app, data, { epsg: origin.epsg, offset: origin.offset });
  layers.add(layer);
  try {
    await layer.loadIcons(signal);
    if (signal.aborted) return;
    const horizontalUnit = projection?.to_meter ?? 1;
    layer.rebuild(() => 0, point => {
      point.set(point.x * horizontalUnit, point.y * horizontalUnit, point.z);
    });
    app.root.addChild(layer.root);
  } catch (error) {
    if (layers.delete(layer)) layer.destroy();
    throw error;
  }
}

watch(() => props.taskId, () => {
  datasets.length = 0;
  clearLayers();
  request = new AbortController();
});

watch([() => props.app, () => JSON.stringify(props.origin)], async () => {
  clearLayers();
  request = new AbortController();
  const { signal } = request;
  try {
    for (const data of [...datasets]) await display(data, signal);
  } catch (error) {
    if (!signal.aborted) emit('notify', error instanceof Error ? error.message : String(error));
  }
}, { flush: 'sync' });
onBeforeUnmount(clearLayers);

function choose() {
  if (!props.origin) {
    emit('notify', '请先在目标模型卡片中设置并保存投影 EPSG 与原点，再加载参考文件');
    return;
  }
  picker.value?.click();
}

async function load(event: Event) {
  const input = event.target as HTMLInputElement;
  const files = Array.from(input.files ?? []);
  input.value = '';
  if (!files.length || busy.value) return;
  busy.value = true;
  const { signal } = request;
  try {
    if (files.some(file => !/\.(kmz|kml)$/i.test(file.name))) throw Error('请选择 KMZ 或 KML 文件');
    const { readVectors } = await import('../viewer/vector-data');
    for (const file of files) {
      const [data] = await readVectors([file], () => null);
      if (signal.aborted) return;
      await display(data, signal);
      if (signal.aborted) return;
      datasets.push(data);
      emit('notify', '已加载参考文件 ' + data.name);
    }
  } catch (error) {
    if (!signal.aborted) emit('notify', error instanceof Error ? error.message : String(error));
  } finally { busy.value = false; }
}
</script>

<template>
  <button type="button" :class="buttonClass" :disabled="!app || busy" @click="choose">
    <slot name="icon" />{{ busy ? '加载参考中…' : (label ?? '加载 KMZ／KML') }}
  </button>
  <input ref="picker" type="file" accept=".kmz,.kml" multiple hidden @change="load">
</template>
