<script setup lang="ts">
import proj4 from 'proj4';
import { onBeforeUnmount, ref, watch } from 'vue';
import type { EditorGeography } from '../../api/gaussian-editor-api';
import type { SingleModelEngine } from '../../engine/core/SingleModelEngine';
import type { VectorData } from '../viewer/vector-data';
import { VectorLayer } from '../viewer/vector-layer';
import { isGeographic } from '../viewer/viewer-origin';

const props = defineProps<{ engine?: SingleModelEngine; geography?: EditorGeography }>();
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
  const { engine, geography } = props;
  if (!engine || !geography || signal.aborted) return;
  const projection = proj4.defs('EPSG:' + geography.source_epsg);
  if (isGeographic(geography.source_epsg) || projection?.projName === 'longlat') throw Error('请在「坐标」中设置模型的投影 EPSG');
  const base = { epsg: geography.source_epsg, offset: geography.projected_origin };
  const layer = new VectorLayer(engine.application.app, data, base);
  layers.add(layer);
  try {
    await layer.loadIcons(signal);
    if (signal.aborted) return;
    const anchor = geography.reference.map((v, i) => v - engine.scene.displayOrigin[i]);
    layer.rebuild(() => 0, point => {
      const local = [...anchor];
      const horizontalUnit = projection?.to_meter ?? 1;
      const enu = [point.x * horizontalUnit, point.y * horizontalUnit, point.z];
      geography.axes.forEach((axis, i) => {
        local[Math.abs(axis) - 1] += Math.sign(axis) * enu[i] / geography.metres_per_unit;
      });
      point.set(local[0], local[1], local[2]);
    });
    engine.application.app.root.addChild(layer.root);
  } catch (error) {
    if (layers.delete(layer)) layer.destroy();
    throw error;
  }
}

watch([() => props.engine, () => JSON.stringify(props.geography)], async () => {
  clearLayers();
  request = new AbortController();
  const { signal } = request;
  try {
    for (const data of [...datasets]) await display(data, signal);
  } catch (error) {
    if (!signal.aborted) emit('notify', String(error));
  }
}, { flush: 'sync' });
onBeforeUnmount(clearLayers);

function choose() {
  if (!props.geography) {
    emit('notify', '请先在「坐标」中补全并保存模型的投影 EPSG 和参考点，再加载参考文件');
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
  <button type="button" :disabled="!engine || busy" @click="choose">{{ busy ? '正在加载参考文件…' : '加载 KMZ／KML' }}</button>
  <input ref="picker" type="file" accept=".kmz,.kml" multiple hidden @change="load">
</template>
