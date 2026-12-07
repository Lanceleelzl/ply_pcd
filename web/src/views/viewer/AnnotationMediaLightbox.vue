<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue';
import type { SavedAnnotationMedia } from '../gim/gim-scene-store';

export interface LightboxMediaEntry {
  item: SavedAnnotationMedia;
  url?: string;
  posterUrl?: string;
  status: string;
  error?: string;
}

const props = defineProps<{
  open: boolean;
  title?: string;
  coords?: string;
  content?: string;
  entries: LightboxMediaEntry[];
  index: number;
  initialTime?: number;
}>();

const emit = defineEmits<{
  close: [lastTime?: number];
  'update:index': [value: number];
  authorize: [mediaId: string];
}>();

const scale = ref(1);
const rotation = ref(0);
const offsetX = ref(0);
const offsetY = ref(0);
const dragging = ref(false);
const playbackRate = ref(1);
const saving = ref(false);
const videoRef = ref<HTMLVideoElement>();
const dialogRef = ref<HTMLElement>();
let dragStartX = 0;
let dragStartY = 0;
let dragOriginX = 0;
let dragOriginY = 0;

const current = computed(() => props.entries[props.index]);
const hasPrev = computed(() => props.entries.length > 1);
const hasNext = computed(() => props.entries.length > 1);

function resetView() {
  scale.value = 1;
  rotation.value = 0;
  offsetX.value = 0;
  offsetY.value = 0;
  dragging.value = false;
}

watch(
  [() => props.open, () => props.index],
  async ([isOpen]) => {
    resetView();
    if (!isOpen) return;
    await nextTick();
    const el = videoRef.value;
    if (el) {
      el.playbackRate = playbackRate.value;
      if (props.initialTime && Number.isFinite(props.initialTime) && props.initialTime > 0) {
        const applyTime = () => {
          try {
            el.currentTime = props.initialTime!;
          } catch {
            // Ignore seek failure before metadata
          }
        };
        if (el.readyState >= 1) applyTime();
        else el.addEventListener('loadedmetadata', applyTime, { once: true });
      }
    }
  },
);

watch(playbackRate, (rate) => {
  if (videoRef.value) videoRef.value.playbackRate = rate;
});

function close() {
  const t = videoRef.value && !Number.isNaN(videoRef.value.currentTime) ? videoRef.value.currentTime : undefined;
  videoRef.value?.pause();
  if (document.fullscreenElement && dialogRef.value?.contains(document.fullscreenElement)) {
    void document.exitFullscreen().catch(() => {});
  } else if (document.fullscreenElement === dialogRef.value) {
    void document.exitFullscreen().catch(() => {});
  }
  emit('close', t);
}

function toggleNativeFullscreen() {
  const el = dialogRef.value;
  if (!el) return;
  if (document.fullscreenElement) {
    void document.exitFullscreen().catch(() => {});
  } else {
    void el.requestFullscreen?.().catch(() => {});
  }
}

async function saveCurrentToLocal() {
  const entry = current.value;
  if (!entry?.url || saving.value) return;
  const fallbackExt = entry.item.kind === 'video' ? '.mp4' : '.png';
  const rawName = (entry.item.name || (entry.item.kind === 'video' ? 'video' : 'image')).trim();
  const safeName = (rawName.replace(/[\\/:*?"<>|]+/g, '_') || 'media') + (/\.[a-z0-9]{2,5}$/i.test(rawName) ? '' : fallbackExt);
  saving.value = true;
  try {
    const savePicker = (window as unknown as {
      showSaveFilePicker?: (opts?: { suggestedName?: string }) => Promise<{
        createWritable(): Promise<{ write(data: Blob): Promise<void>; close(): Promise<void> }>;
      }>;
    }).showSaveFilePicker;

    const response = await fetch(entry.url);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const blob = await response.blob();

    if (savePicker) {
      try {
        const handle = await savePicker.call(window, { suggestedName: safeName });
        const writable = await handle.createWritable();
        await writable.write(blob);
        await writable.close();
        return;
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
      }
    }

    const blobUrl = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = blobUrl;
    a.download = safeName;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(blobUrl), 1500);
  } catch {
    // Fallback for cross-origin URLs without CORS
    const a = document.createElement('a');
    a.href = entry.url;
    a.download = safeName;
    a.target = '_blank';
    a.rel = 'noopener noreferrer';
    document.body.appendChild(a);
    a.click();
    a.remove();
  } finally {
    saving.value = false;
  }
}

function step(delta: number) {
  if (props.entries.length <= 1) return;
  const next = (props.index + delta + props.entries.length) % props.entries.length;
  emit('update:index', next);
}

function zoomBy(factor: number) {
  scale.value = Math.min(4, Math.max(0.5, Number((scale.value * factor).toFixed(2))));
  if (scale.value <= 1) {
    offsetX.value = 0;
    offsetY.value = 0;
  }
}

function onWheel(e: WheelEvent) {
  if (current.value?.item.kind !== 'image') return;
  e.preventDefault();
  zoomBy(e.deltaY < 0 ? 1.15 : 1 / 1.15);
}

function onPointerDown(e: PointerEvent) {
  if (current.value?.item.kind !== 'image' || e.button !== 0) return;
  dragging.value = true;
  dragStartX = e.clientX;
  dragStartY = e.clientY;
  dragOriginX = offsetX.value;
  dragOriginY = offsetY.value;
  (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
}

function onPointerMove(e: PointerEvent) {
  if (!dragging.value) return;
  offsetX.value = dragOriginX + (e.clientX - dragStartX);
  offsetY.value = dragOriginY + (e.clientY - dragStartY);
}

function onPointerUp() {
  dragging.value = false;
}

function onKeydown(e: KeyboardEvent) {
  if (!props.open) return;
  if (e.key === 'Escape') {
    e.preventDefault();
    close();
  } else if (e.key === 'ArrowLeft') {
    e.preventDefault();
    step(-1);
  } else if (e.key === 'ArrowRight') {
    e.preventDefault();
    step(1);
  } else if (current.value?.item.kind === 'image' && (e.key === '+' || e.key === '=')) {
    e.preventDefault();
    zoomBy(1.2);
  } else if (current.value?.item.kind === 'image' && e.key === '-') {
    e.preventDefault();
    zoomBy(1 / 1.2);
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown));
onUnmounted(() => window.removeEventListener('keydown', onKeydown));
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open && current"
      class="ann-lightbox-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label="标注媒体预览"
      @click.self="close"
      @pointerdown.stop
      @wheel.stop
    >
      <div ref="dialogRef" class="ann-lightbox">
        <header class="ann-lightbox-head">
          <div class="ann-lightbox-meta">
            <strong>{{ title || current.item.name }}</strong>
            <span class="ann-lightbox-sub">
              {{ current.item.name }}
              <template v-if="entries.length > 1"> · {{ index + 1 }} / {{ entries.length }}</template>
              <template v-if="coords"> · {{ coords }}</template>
            </span>
          </div>
          <div class="ann-lightbox-tools">
            <template v-if="current.item.kind === 'image' && current.url">
              <button type="button" title="缩小" @click="zoomBy(1 / 1.25)">-</button>
              <span class="ann-zoom-label">{{ Math.round(scale * 100) }}%</span>
              <button type="button" title="放大" @click="zoomBy(1.25)">+</button>
              <button type="button" title="顺时针旋转 90°" @click="rotation = (rotation + 90) % 360">旋转</button>
              <button type="button" title="重置视图" @click="resetView">1:1</button>
            </template>
            <template v-else-if="current.item.kind === 'video' && current.url">
              <label class="ann-rate-select">
                倍速
                <select v-model.number="playbackRate" aria-label="播放倍速">
                  <option :value="0.5">0.5x</option>
                  <option :value="1">1x</option>
                  <option :value="1.5">1.5x</option>
                  <option :value="2">2x</option>
                </select>
              </label>
            </template>
            <button
              v-if="current.url"
              type="button"
              :disabled="saving"
              title="另存到本地"
              @click="saveCurrentToLocal"
            >
              {{ saving ? '保存中…' : '另存' }}
            </button>
            <button type="button" title="切换浏览器全屏" @click="toggleNativeFullscreen">全屏</button>
            <button type="button" class="ann-lightbox-close" aria-label="关闭预览" @click="close">✕</button>
          </div>
        </header>

        <div class="ann-lightbox-stage" @wheel="onWheel">
          <button v-if="hasPrev" type="button" class="ann-nav ann-nav-prev" aria-label="上一个" @click="step(-1)">‹</button>

          <div
            v-if="current.item.kind === 'image' && current.url"
            class="ann-stage-canvas"
            :class="{ dragging }"
            @pointerdown="onPointerDown"
            @pointermove="onPointerMove"
            @pointerup="onPointerUp"
            @pointercancel="onPointerUp"
          >
            <img
              :src="current.url"
              :alt="current.item.name"
              draggable="false"
              :style="{
                transform: `translate(${offsetX}px, ${offsetY}px) scale(${scale}) rotate(${rotation}deg)`,
              }"
            />
          </div>

          <video
            v-else-if="current.item.kind === 'video' && current.url"
            ref="videoRef"
            :key="current.item.id + ':' + current.url"
            class="ann-stage-video"
            :src="current.url"
            :poster="current.posterUrl"
            controls
            autoplay
            playsinline
          ></video>

          <div v-else class="ann-stage-fallback">
            <p v-if="current.status === 'loading'">正在加载媒体…</p>
            <template v-else-if="current.status === 'needs-permission'">
              <p>需要授权读取本地文件：{{ current.item.name }}</p>
              <button type="button" class="ann-auth-btn" @click="emit('authorize', current.item.id)">授权读取</button>
            </template>
            <p v-else>{{ current.error || '媒体暂时无法加载，请检查地址或重新定位文件。' }}</p>
          </div>

          <button v-if="hasNext" type="button" class="ann-nav ann-nav-next" aria-label="下一个" @click="step(1)">›</button>
        </div>

        <footer v-if="content || entries.length > 1" class="ann-lightbox-foot">
          <p v-if="content" class="ann-lightbox-desc">{{ content }}</p>
          <div v-if="entries.length > 1" class="ann-lightbox-strip">
            <button
              v-for="(entry, idx) in entries"
              :key="entry.item.id"
              type="button"
              class="ann-strip-item"
              :class="{ active: idx === index }"
              @click="emit('update:index', idx)"
            >
              <div class="ann-strip-thumb">
                <img v-if="entry.item.kind === 'image' && entry.url" :src="entry.url" :alt="entry.item.name" />
                <template v-else-if="entry.item.kind === 'video' && entry.posterUrl">
                  <img :src="entry.posterUrl" :alt="entry.item.name" />
                  <span class="ann-strip-play">▶</span>
                </template>
                <span v-else class="ann-strip-badge">{{ entry.item.kind === 'video' ? '▶ 视频' : '图片' }}</span>
              </div>
              <span class="ann-strip-name">{{ entry.item.name }}</span>
            </button>
          </div>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.ann-lightbox-backdrop {
  position: fixed;
  inset: 0;
  z-index: 9000;
  background: rgba(6, 10, 18, 0.84);
  backdrop-filter: blur(8px);
  display: grid;
  place-items: center;
  padding: 20px;
}
.ann-lightbox {
  width: min(1280px, 96vw);
  height: min(880px, 94vh);
  background: #0d1523;
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 10px;
  box-shadow: 0 24px 64px rgba(0, 0, 0, 0.7);
  display: grid;
  grid-template-rows: auto minmax(0, 1fr) auto;
  overflow: hidden;
  color: #f1f5f9;
}
.ann-lightbox:fullscreen {
  width: 100vw;
  height: 100vh;
  border-radius: 0;
  border: none;
}
.ann-lightbox-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 14px;
  border-bottom: 1px solid rgba(148, 163, 184, 0.18);
  background: rgba(15, 23, 38, 0.92);
}
.ann-lightbox-meta {
  min-width: 0;
  display: grid;
  gap: 2px;
}
.ann-lightbox-meta strong {
  font-size: 14px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-lightbox-sub {
  font-size: 12px;
  color: #94a3b8;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-lightbox-tools {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-shrink: 0;
}
.ann-lightbox-tools button,
.ann-lightbox-tools select {
  background: rgba(30, 41, 59, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.3);
  color: #e2e8f0;
  border-radius: 5px;
  padding: 4px 9px;
  font-size: 12px;
  cursor: pointer;
}
.ann-lightbox-tools button:hover {
  border-color: #65eeff;
  color: #ffffff;
}
.ann-zoom-label {
  font-size: 12px;
  color: #7dd3fc;
  min-width: 40px;
  text-align: center;
}
.ann-rate-select {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  color: #cbd5e1;
}
.ann-lightbox-close {
  font-weight: 700;
}
.ann-lightbox-stage {
  position: relative;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  padding: 14px;
  box-sizing: border-box;
  background: #070b12;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
}
.ann-stage-canvas {
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: grab;
  overflow: hidden;
}
.ann-stage-canvas.dragging {
  cursor: grabbing;
}
.ann-stage-canvas img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  user-select: none;
  transition: transform 0.06s linear;
}
.ann-stage-video {
  display: block;
  width: 100%;
  height: 100%;
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  background: #000;
  border-radius: 6px;
  outline: none;
}
.ann-stage-fallback {
  display: grid;
  gap: 10px;
  justify-items: center;
  color: #cbd5e1;
  font-size: 13px;
  padding: 20px;
  text-align: center;
}
.ann-auth-btn {
  background: #057894;
  border: 1px solid #38bdf8;
  color: #ffffff;
  border-radius: 6px;
  padding: 6px 14px;
  cursor: pointer;
}
.ann-nav {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  z-index: 2;
  width: 36px;
  height: 56px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.32);
  background: rgba(15, 23, 38, 0.78);
  color: #f8fafc;
  font-size: 26px;
  line-height: 1;
  cursor: pointer;
}
.ann-nav:hover {
  border-color: #65eeff;
  background: rgba(15, 23, 38, 0.96);
}
.ann-nav-prev {
  left: 12px;
}
.ann-nav-next {
  right: 12px;
}
.ann-lightbox-foot {
  padding: 8px 14px 10px;
  border-top: 1px solid rgba(148, 163, 184, 0.18);
  background: rgba(15, 23, 38, 0.92);
  display: grid;
  gap: 8px;
}
.ann-lightbox-desc {
  margin: 0;
  font-size: 12px;
  color: #cbd5e1;
  white-space: pre-wrap;
  max-height: 54px;
  overflow-y: auto;
}
.ann-lightbox-strip {
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding-bottom: 2px;
}
.ann-strip-item {
  flex: 0 0 auto;
  width: 112px;
  display: grid;
  gap: 4px;
  padding: 4px;
  border-radius: 6px;
  border: 1px solid rgba(148, 163, 184, 0.24);
  background: rgba(30, 41, 59, 0.65);
  color: #e2e8f0;
  cursor: pointer;
  text-align: left;
}
.ann-strip-item.active {
  border-color: #65eeff;
  background: rgba(14, 116, 144, 0.35);
}
.ann-strip-thumb {
  position: relative;
  width: 100%;
  height: 54px;
  border-radius: 4px;
  overflow: hidden;
  background: #070b12;
}
.ann-strip-thumb img,
.ann-strip-badge {
  width: 100%;
  height: 100%;
  object-fit: cover;
  display: grid;
  place-items: center;
  background: #070b12;
  font-size: 11px;
  color: #7dd3fc;
}
.ann-strip-play {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgba(7, 11, 18, 0.32);
  color: #ffffff;
  font-size: 16px;
  text-shadow: 0 1px 4px rgba(0, 0, 0, 0.8);
}
.ann-strip-name {
  font-size: 11px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
</style>
