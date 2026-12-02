<script setup lang="ts">
import { computed, onMounted, ref } from 'vue';
import { fetchUiConfig, formatWatermark, type WatermarkConfig } from '../api/ui-config';

const props = defineProps<{
  module?: string;
  bottomOffset?: number;
  rightOffset?: number;
}>();

const watermark = ref<WatermarkConfig | null>(null);
const display = computed(() => formatWatermark(watermark.value, props.module));
const offsetStyle = computed(() => {
  const style: Record<string, string> = {};
  if (props.bottomOffset !== undefined) style.bottom = `${props.bottomOffset}px`;
  if (props.rightOffset !== undefined) style.right = `${props.rightOffset}px`;
  return style;
});

onMounted(async () => {
  const config = await fetchUiConfig();
  watermark.value = config?.watermark ?? null;
});
</script>

<template>
  <div v-if="display" class="viewport-watermark" :style="offsetStyle" aria-hidden="true">
    <span class="viewport-watermark-text">{{ display.text }}</span>
    <span v-if="display.version" class="viewport-watermark-version">{{ display.version }}</span>
  </div>
</template>

<style scoped>
.viewport-watermark {
  position: absolute;
  right: 14px;
  bottom: 10px;
  z-index: 3;
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  pointer-events: none;
  user-select: none;
  color: rgba(226, 236, 247, 0.48);
  font: 600 12px/1.2 ui-monospace, SFMono-Regular, Consolas, "Microsoft YaHei UI", sans-serif;
  letter-spacing: 0.08em;
  text-shadow: 0 1px 3px rgba(0, 0, 0, 0.65);
  white-space: nowrap;
}

.viewport-watermark-version {
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.04em;
  opacity: 0.88;
}
</style>
