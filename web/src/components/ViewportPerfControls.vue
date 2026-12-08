<template>
  <div ref="rootEl" class="vp-perf-controls" :class="{ 'align-left': align === 'left', 'variant-bar': variant === 'bar' }">
    <button
      v-if="showSpeed"
      type="button"
      class="vp-speed-btn"
      :class="{ dragging: speedDragging }"
      title="按住左右拖拽调速 · 滚轮微调 · 双击复位 · 键盘 +/-"
      @pointerdown="onSpeedPointerDown"
      @pointermove="onSpeedPointerMove"
      @pointerup="onSpeedPointerUp"
      @pointercancel="onSpeedPointerUp"
      @wheel.prevent="onSpeedWheel"
      @dblclick="resetSpeed"
    >
      <span class="vp-scrub-arrow" aria-hidden="true">‹</span>
      <span class="vp-speed-text">速度 <b class="vp-speed-val">{{ formatSpeed(speedFactor) }}</b></span>
      <span class="vp-scrub-arrow" aria-hidden="true">›</span>
    </button>

    <div class="vp-ruler-wrap">
      <button
        type="button"
        class="vp-perf-btn"
        :class="{ active: rulerOpen }"
        :aria-expanded="rulerOpen"
        :title="`当前性能：${budgetMillion}万 / 上限 ${maxMillion}万，点击展开流畅-精细刻度尺`"
        @click="toggleRuler"
      >
        性能
      </button>
      <div v-if="rulerOpen" class="vp-ruler-pop" role="group" aria-label="性能刻度尺">
        <span class="vp-ruler-end">流畅</span>
        <div
          class="vp-ruler-track"
          :title="`当前：${budgetMillion}万 / 上限 ${maxMillion}万`"
          @pointerdown="onRulerPointerDown"
          @pointermove="onRulerPointerMove"
          @pointerup="onRulerPointerUp"
          @pointercancel="onRulerPointerUp"
        >
          <div class="vp-ruler-fill" :style="{ width: `${(activeTick / TICKS) * 100}%` }" />
          <div class="vp-ruler-ticks">
            <span
              v-for="i in TICKS + 1"
              :key="i"
              class="vp-ruler-tick"
              :class="{
                major: (i - 1) % 5 === 0,
                active: (i - 1) <= activeTick,
                current: (i - 1) === activeTick,
              }"
            />
          </div>
        </div>
        <span class="vp-ruler-end">精细</span>
      </div>
    </div>

    <div v-if="showSettings" class="vp-settings-wrap">
      <button
        type="button"
        class="vp-settings-btn"
        :class="{ active: settingsOpen }"
        :aria-expanded="settingsOpen"
        title="性能上限与硬件检测设置"
        @click="toggleSettings"
      >
        设置
      </button>
      <div v-if="settingsOpen" class="vp-settings-pop" role="dialog" aria-label="性能上限设置">
        <label class="vp-set-field" title="性能刻度尺最右端（精细）对应的高斯点预算上限，单位：万点">
          <span class="vp-set-label">性能上限</span>
          <div class="vp-set-row">
            <input
              v-model.number="maxMillion"
              type="number"
              min="300"
              max="6000"
              step="100"
              @change="commitMaxMillion"
            />
            <span class="vp-set-unit">万</span>
            <button
              v-if="hwInfo"
              type="button"
              class="vp-rec-btn"
              title="按当前显卡自动填入推荐上限"
              @click="resetMaxToHardware"
            >
              推荐
            </button>
          </div>
        </label>
        <div v-if="hwInfo" class="vp-hw-card">
          <div class="vp-hw-title">当前硬件</div>
          <div class="vp-hw-gpu">{{ hwInfo.gpu }}</div>
          <div class="vp-hw-meta">建议上限 {{ hwInfo.recommendedMaxMillion }} 万点 · 纹理上限 {{ hwInfo.maxTextureSize }}</div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue';
import {
  detectGlobalHardwareBudgetLimit,
  getGlobalNavSpeed,
  getGlobalSplatBudget,
  setGlobalNavSpeed,
  setGlobalSplatBudget,
  subscribeGlobalNavSpeed,
  subscribeGlobalSplatBudget,
  type GlobalHardwareBudgetInfo,
} from '../engine/core/Application';

withDefaults(defineProps<{
  showSpeed?: boolean;
  showSettings?: boolean;
  align?: 'right' | 'left';
  variant?: 'standalone' | 'bar';
}>(), {
  showSpeed: true,
  showSettings: true,
  align: 'right',
  variant: 'standalone',
});

const TICKS = 20;
const MIN_MILLION = 100;

const rootEl = ref<HTMLElement>();
const initialBudget = getGlobalSplatBudget();
const budgetMillion = ref(initialBudget.budgetMillion);
const maxMillion = ref(initialBudget.maxMillion);
const speedFactor = ref(getGlobalNavSpeed());
const hwInfo = ref<GlobalHardwareBudgetInfo>();
const rulerOpen = ref(false);
const settingsOpen = ref(false);
const speedDragging = ref(false);

let unsubBudget: (() => void) | undefined;
let unsubSpeed: (() => void) | undefined;

const activeTick = computed(() => {
  const span = Math.max(1, maxMillion.value - MIN_MILLION);
  const ratio = Math.max(0, Math.min(1, (budgetMillion.value - MIN_MILLION) / span));
  return Math.round(ratio * TICKS);
});

function formatSpeed(v: number): string {
  if (v >= 10) return `${v.toFixed(0)}x`;
  if (v >= 1) return `${v.toFixed(1)}x`;
  return `${v.toFixed(2)}x`;
}

function toggleRuler() {
  rulerOpen.value = !rulerOpen.value;
  if (rulerOpen.value) settingsOpen.value = false;
}

function toggleSettings() {
  settingsOpen.value = !settingsOpen.value;
  if (settingsOpen.value) {
    rulerOpen.value = false;
    if (!hwInfo.value) hwInfo.value = detectGlobalHardwareBudgetLimit();
  }
}

let speedDragStartX = 0;
let speedDragStartFactor = 1;

function onSpeedPointerDown(e: PointerEvent) {
  if (e.button !== 0) return;
  speedDragging.value = true;
  speedDragStartX = e.clientX;
  speedDragStartFactor = speedFactor.value;
  (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
}

function onSpeedPointerMove(e: PointerEvent) {
  if (!speedDragging.value) return;
  const dx = e.clientX - speedDragStartX;
  const next = speedDragStartFactor * Math.pow(2, dx / 80);
  setGlobalNavSpeed(next);
}

function onSpeedPointerUp(e: PointerEvent) {
  if (!speedDragging.value) return;
  speedDragging.value = false;
  try { (e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId); } catch {}
}

function onSpeedWheel(e: WheelEvent) {
  const factor = e.deltaY < 0 ? 1.15 : 1 / 1.15;
  setGlobalNavSpeed(speedFactor.value * factor);
}

function resetSpeed() {
  setGlobalNavSpeed(1);
}

let rulerDragging = false;

function scrubRuler(e: PointerEvent) {
  const el = e.currentTarget as HTMLElement;
  const rect = el.getBoundingClientRect();
  if (rect.width <= 0) return;
  const ratio = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
  const tick = Math.round(ratio * TICKS);
  const raw = MIN_MILLION + (tick / TICKS) * (maxMillion.value - MIN_MILLION);
  const next = Math.round(raw / 50) * 50 || MIN_MILLION;
  setGlobalSplatBudget(next, maxMillion.value);
}

function onRulerPointerDown(e: PointerEvent) {
  if (e.button !== 0) return;
  rulerDragging = true;
  (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
  scrubRuler(e);
}

function onRulerPointerMove(e: PointerEvent) {
  if (!rulerDragging) return;
  scrubRuler(e);
}

function onRulerPointerUp(e: PointerEvent) {
  if (!rulerDragging) return;
  rulerDragging = false;
  try { (e.currentTarget as HTMLElement).releasePointerCapture(e.pointerId); } catch {}
}

function commitMaxMillion() {
  const safe = Math.round(Math.max(300, Math.min(6000, Number(maxMillion.value) || 2000)));
  maxMillion.value = safe;
  const isCustom = hwInfo.value ? safe !== hwInfo.value.recommendedMaxMillion : true;
  setGlobalSplatBudget(Math.min(budgetMillion.value, safe), safe, isCustom);
}

function resetMaxToHardware() {
  const hw = hwInfo.value ?? detectGlobalHardwareBudgetLimit();
  hwInfo.value = hw;
  maxMillion.value = hw.recommendedMaxMillion;
  setGlobalSplatBudget(Math.min(budgetMillion.value, hw.recommendedMaxMillion), hw.recommendedMaxMillion, false);
}

function onWindowPointerDown(e: PointerEvent) {
  if (!rulerOpen.value && !settingsOpen.value) return;
  const target = e.target as Node | null;
  if (target && rootEl.value?.contains(target)) return;
  rulerOpen.value = false;
  settingsOpen.value = false;
}

function onWindowKeyDown(e: KeyboardEvent) {
  const tag = (e.target as HTMLElement | null)?.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
  if (e.key === '+' || e.key === '=' || e.code === 'NumpadAdd') {
    setGlobalNavSpeed(speedFactor.value * 1.25);
  } else if (e.key === '-' || e.key === '_' || e.code === 'NumpadSubtract') {
    setGlobalNavSpeed(speedFactor.value * 0.8);
  }
}

onMounted(() => {
  hwInfo.value = detectGlobalHardwareBudgetLimit();
  const stored = getGlobalSplatBudget();
  if (!stored.hasCustomMax && hwInfo.value) {
    setGlobalSplatBudget(stored.budgetMillion, hwInfo.value.recommendedMaxMillion, false);
  }
  unsubBudget = subscribeGlobalSplatBudget((s) => {
    budgetMillion.value = s.budgetMillion;
    maxMillion.value = s.maxMillion;
  });
  unsubSpeed = subscribeGlobalNavSpeed((f) => {
    speedFactor.value = f;
  });
  window.addEventListener('pointerdown', onWindowPointerDown, true);
  window.addEventListener('keydown', onWindowKeyDown);
});

onUnmounted(() => {
  unsubBudget?.();
  unsubSpeed?.();
  window.removeEventListener('pointerdown', onWindowPointerDown, true);
  window.removeEventListener('keydown', onWindowKeyDown);
});
</script>

<style scoped>
.vp-perf-controls {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  position: relative;
}
.vp-speed-btn,
.vp-perf-btn,
.vp-settings-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: 28px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: rgba(15, 23, 42, 0.72);
  color: #cbd5e1;
  font-size: 12px;
  cursor: pointer;
  white-space: nowrap;
  transition: border-color 0.15s, background 0.15s, color 0.15s;
}
.vp-speed-btn {
  cursor: ew-resize;
  user-select: none;
  font-variant-numeric: tabular-nums;
  width: 102px;
  flex-shrink: 0;
  justify-content: space-between;
  padding: 0 6px;
  gap: 2px;
}
.vp-speed-text {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  white-space: nowrap;
}
.vp-speed-val {
  width: 36px;
  text-align: right;
  display: inline-block;
  font-weight: 500;
}
.vp-scrub-arrow {
  font-size: 13px;
  line-height: 1;
  color: #38bdf8;
  opacity: 0.3;
  transition: opacity 0.15s, transform 0.15s;
}
.vp-speed-btn:hover,
.vp-speed-btn.dragging {
  border-color: rgba(56, 189, 248, 0.65);
  background: rgba(14, 165, 233, 0.18);
  color: #e0f2fe;
}
.vp-speed-btn:hover .vp-scrub-arrow,
.vp-speed-btn.dragging .vp-scrub-arrow {
  opacity: 1;
}
.vp-speed-btn:hover .vp-scrub-arrow:first-child,
.vp-speed-btn.dragging .vp-scrub-arrow:first-child {
  transform: translateX(-1px);
}
.vp-speed-btn:hover .vp-scrub-arrow:last-child,
.vp-speed-btn.dragging .vp-scrub-arrow:last-child {
  transform: translateX(1px);
}
.vp-perf-btn,
.vp-settings-btn {
  padding: 0 10px;
}
.vp-perf-btn:hover,
.vp-settings-btn:hover {
  border-color: rgba(56, 189, 248, 0.55);
  background: rgba(30, 41, 59, 0.9);
  color: #fff;
}
.vp-perf-btn.active,
.vp-settings-btn.active {
  border-color: rgba(56, 189, 248, 0.7);
  background: #193644;
  color: #67e8f9;
}
.vp-ruler-wrap,
.vp-settings-wrap {
  display: inline-flex;
  align-items: center;
}
.vp-ruler-pop {
  position: absolute;
  top: calc(100% + 10px);
  right: 0;
  z-index: 40;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 12px;
  border-radius: 6px;
  border: 1px solid rgba(56, 189, 248, 0.45);
  background: rgba(15, 23, 42, 0.95);
  backdrop-filter: blur(8px);
  box-shadow: 0 8px 24px rgba(0, 0, 0, 0.48);
  white-space: nowrap;
  transform-origin: right center;
  animation: vpRulerSlide 0.16s ease-out;
}
.vp-perf-controls.align-left .vp-ruler-pop,
.vp-perf-controls.align-left .vp-settings-pop {
  right: auto;
  left: 0;
  transform-origin: left center;
}
@keyframes vpRulerSlide {
  from { opacity: 0; transform: scaleX(0.86) translateX(6px); }
  to { opacity: 1; transform: scaleX(1) translateX(0); }
}
.vp-ruler-end {
  font-size: 11px;
  color: #94a3b8;
  user-select: none;
}
.vp-ruler-track {
  position: relative;
  width: 168px;
  height: 22px;
  display: flex;
  align-items: center;
  cursor: ew-resize;
  user-select: none;
}
.vp-ruler-fill {
  position: absolute;
  left: 0;
  bottom: 3px;
  height: 3px;
  border-radius: 2px;
  background: linear-gradient(90deg, #0284c7, #22d3ee);
  pointer-events: none;
}
.vp-ruler-ticks {
  position: relative;
  width: 100%;
  height: 100%;
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
  padding-bottom: 3px;
  pointer-events: none;
}
.vp-ruler-tick {
  width: 1.5px;
  height: 7px;
  background: rgba(148, 163, 184, 0.45);
  border-radius: 1px;
}
.vp-ruler-tick.major {
  width: 2px;
  height: 13px;
  background: rgba(148, 163, 184, 0.78);
}
.vp-ruler-tick.active {
  background: #38bdf8;
}
.vp-ruler-tick.current {
  width: 2.5px;
  height: 16px;
  background: #22d3ee;
  box-shadow: 0 0 6px rgba(34, 211, 238, 0.85);
}
.vp-settings-pop {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 40;
  width: 268px;
  display: grid;
  gap: 8px;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: rgba(15, 23, 42, 0.96);
  backdrop-filter: blur(10px);
  box-shadow: 0 12px 32px rgba(0, 0, 0, 0.55);
  color: #e2e8f0;
  font-size: 12px;
}
.vp-set-field {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: 8px;
}
.vp-set-label {
  white-space: nowrap;
  color: #cbd5e1;
}
.vp-set-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.vp-set-row input {
  flex: 1 1 auto;
  min-width: 0;
  height: 28px;
  padding: 0 8px;
  border-radius: 4px;
  border: 1px solid rgba(148, 163, 184, 0.35);
  background: rgba(30, 41, 59, 0.85);
  color: #f8fafc;
  font-size: 12px;
}
.vp-set-unit {
  flex: 0 0 auto;
  font-size: 12px;
  color: #94a3b8;
}
.vp-rec-btn {
  flex: 0 0 auto;
  height: 28px;
  padding: 0 10px;
  border-radius: 4px;
  border: 1px solid rgba(56, 189, 248, 0.48);
  background: rgba(2, 132, 199, 0.22);
  color: #e0f2fe;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
}
.vp-rec-btn:hover {
  background: rgba(14, 165, 233, 0.34);
  border-color: rgba(56, 189, 248, 0.8);
  color: #fff;
}
.vp-hw-card {
  display: grid;
  gap: 4px;
  padding: 8px 10px;
  border-radius: 6px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: rgba(15, 23, 36, 0.6);
  font-size: 11px;
  line-height: 1.45;
  color: #94a3b8;
}
.vp-hw-title {
  font-size: 11px;
  font-weight: 600;
  color: #cbd5e1;
}
.vp-hw-gpu {
  color: #94a3b8;
  word-break: break-word;
}
.vp-hw-meta {
  color: #67e8f9;
}
.vp-perf-controls.variant-bar {
  gap: 2px;
}
.vp-perf-controls.variant-bar .vp-speed-btn,
.vp-perf-controls.variant-bar .vp-perf-btn,
.vp-perf-controls.variant-bar .vp-settings-btn {
  height: auto;
  min-height: 32px;
  border: 0;
  border-radius: 3px;
  background: transparent;
  color: #b9d2f0;
  font: inherit;
  font-size: 14px;
}
.vp-perf-controls.variant-bar .vp-speed-btn {
  width: 112px;
  padding: 5px 6px;
}
.vp-perf-controls.variant-bar .vp-perf-btn,
.vp-perf-controls.variant-bar .vp-settings-btn {
  padding: 5px 8px;
}
.vp-perf-controls.variant-bar .vp-speed-btn:hover,
.vp-perf-controls.variant-bar .vp-speed-btn.dragging,
.vp-perf-controls.variant-bar .vp-perf-btn:hover,
.vp-perf-controls.variant-bar .vp-settings-btn:hover {
  background: #263448;
  color: #ffffff;
  box-shadow: inset 0 0 0 1px #7797ba;
}
.vp-perf-controls.variant-bar .vp-perf-btn.active,
.vp-perf-controls.variant-bar .vp-settings-btn.active {
  background: #193644;
  color: #50d6f5;
  box-shadow: inset 0 0 0 1px rgba(80, 214, 245, 0.42);
}
.vp-perf-controls.variant-bar .vp-ruler-pop {
  border-color: #303b4b;
  border-radius: 5px;
  background: #141922;
  box-shadow: 0 3px 12px #0004;
}
</style>
