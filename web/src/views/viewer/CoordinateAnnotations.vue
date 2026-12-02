<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue';
import type { GaussianViewer } from '../../engine/modules/GaussianViewer';
import type { XYZ } from '../../coordinate-math';
import { convertOrigin, definition, isGeographic, metricCode, type GeoOrigin } from './viewer-origin';
import { annotationCoordinates } from './annotation-coordinates';

export interface AnnotationMarkData {
  id: string;
  modelId: number;
  point: XYZ;
  title: string;
  content: string;
  showTitle: boolean;
  showCoords: boolean;
  showContent: boolean;
  color: string;
}

interface AnnotationMark extends AnnotationMarkData {
  screen?: { x: number; y: number };
}

interface Model {
  id: number;
  name: string;
  origin?: GeoOrigin;
  heightDatum: string;
  visible: boolean;
}

const COLORS = ['#057894', '#d97706', '#dc2626', '#059669', '#7c3aed'] as const;
const DEFAULT_COLOR = COLORS[0];

const props = defineProps<{
  canvas: HTMLCanvasElement;
  engine: () => GaussianViewer | undefined;
  active: boolean;
  models: Model[];
  preferred: number;
}>();
const emit = defineEmits<{ select: [] }>();

const marks = reactive<AnnotationMark[]>([]);
const index = ref(0);
const selected = computed(() => marks[index.value]);
const targetId = ref(0);
const creating = ref(false);
const error = ref('');
const editing = computed(() => (creating.value ? undefined : selected.value));
const model = computed(() => props.models.find((m) => m.id === (editing.value?.modelId ?? targetId.value)));
const origin = computed(() => model.value?.origin);
const frame = computed(() => origin.value && convertOrigin(origin.value, metricCode(origin.value)));

type CoordOption = { key: string; epsg: number; label: string };
function crsFamily(epsg: number): string {
  if (epsg >= 4490 && epsg <= 4554) return 'CGCS2000';
  if (isGeographic(epsg) || [326, 327].includes(Math.floor(epsg / 100)) || epsg === 3857) return 'WGS 84';
  return '模型坐标系';
}
const coordOptions = computed<CoordOption[]>(() => {
  const o = origin.value;
  if (!o) return [];
  const projEpsg = metricCode(o);
  const projOption: CoordOption = {
    key: `proj:${projEpsg}`,
    epsg: projEpsg,
    label: `投影坐标 · ${crsFamily(projEpsg)}（EPSG:${projEpsg}）`,
  };
  const isCgcs = o.epsg >= 4490 && o.epsg <= 4554;
  const geoOptions: CoordOption[] = isCgcs
    ? [
        { key: 'geo:4490', epsg: 4490, label: '经纬度 · CGCS2000（EPSG:4490）' },
        { key: 'geo:4326', epsg: 4326, label: '经纬度 · WGS 84（EPSG:4326）' },
      ]
    : [{ key: 'geo:4326', epsg: 4326, label: '经纬度 · WGS 84（EPSG:4326）' }];
  return isGeographic(o.epsg) ? [...geoOptions, projOption] : [projOption, ...geoOptions];
});
const selectedCoordKey = ref('');
watch(
  [() => model.value?.id, () => origin.value?.epsg],
  () => {
    const opts = coordOptions.value;
    if (!opts.length) {
      selectedCoordKey.value = '';
      return;
    }
    if (!opts.some((opt) => opt.key === selectedCoordKey.value)) {
      selectedCoordKey.value = opts[0].key;
    }
  },
  { immediate: true },
);
const activeEpsg = computed(() => {
  const opts = coordOptions.value;
  return opts.find((opt) => opt.key === selectedCoordKey.value)?.epsg ?? origin.value?.epsg;
});
const geographic = computed(() => activeEpsg.value !== undefined && isGeographic(activeEpsg.value));
const northFirst = computed(() => activeEpsg.value !== undefined && activeEpsg.value >= 4491 && activeEpsg.value <= 4554);

const draft = reactive({
  title: '',
  content: '',
  showTitle: true,
  showCoords: false,
  showContent: false,
  color: DEFAULT_COLOR as string,
});

function resetDraft() {
  draft.title = '';
  draft.content = '';
  draft.showTitle = true;
  draft.showCoords = false;
  draft.showContent = false;
  draft.color = DEFAULT_COLOR;
}

const formTitle = computed({
  get: () => (editing.value ? editing.value.title : draft.title),
  set: (v: string) => {
    if (editing.value) editing.value.title = v;
    else draft.title = v;
  },
});
const formContent = computed({
  get: () => (editing.value ? editing.value.content : draft.content),
  set: (v: string) => {
    if (editing.value) editing.value.content = v;
    else draft.content = v;
  },
});
const formShowTitle = computed({
  get: () => (editing.value ? editing.value.showTitle : draft.showTitle),
  set: (v: boolean) => {
    if (editing.value) editing.value.showTitle = v;
    else draft.showTitle = v;
  },
});
const formShowCoords = computed({
  get: () => (editing.value ? editing.value.showCoords : draft.showCoords),
  set: (v: boolean) => {
    if (editing.value) editing.value.showCoords = v;
    else draft.showCoords = v;
  },
});
const formShowContent = computed({
  get: () => (editing.value ? editing.value.showContent : draft.showContent),
  set: (v: boolean) => {
    if (editing.value) editing.value.showContent = v;
    else draft.showContent = v;
  },
});
const formColor = computed({
  get: () => (editing.value ? editing.value.color : draft.color),
  set: (v: string) => {
    if (editing.value) editing.value.color = v;
    else draft.color = v;
  },
});

function chooseModel(id: number) {
  const previous = marks.findIndex((mark) => mark.modelId === id);
  targetId.value = id;
  creating.value = previous < 0;
  if (previous >= 0) index.value = previous;
}

watch(
  [() => props.preferred, () => props.models.map((m) => m.id).join(',')],
  () => {
    const ids = props.models.map((m) => m.id);
    const current = selected.value;
    for (let i = marks.length - 1; i >= 0; i--) {
      if (!ids.includes(marks[i].modelId)) marks.splice(i, 1);
    }
    if (current && marks.includes(current)) {
      index.value = marks.indexOf(current);
    } else if (index.value >= marks.length) {
      index.value = Math.max(0, marks.length - 1);
    }
    if (!marks.length) {
      creating.value = false;
      targetId.value = ids.includes(props.preferred) ? props.preferred : ids.includes(targetId.value) ? targetId.value : ids[0] ?? 0;
    } else if (!selected.value || !ids.includes(selected.value.modelId)) {
      chooseModel(ids.includes(props.preferred) ? props.preferred : ids.includes(targetId.value) ? targetId.value : ids[0] ?? 0);
    }
  },
  { immediate: true },
);

const values = ref<string[]>([]);
const displayed = computed(() => {
  if (!editing.value) return;
  const epsg = activeEpsg.value;
  const p =
    frame.value && epsg !== undefined
      ? annotationCoordinates(frame.value, definition(epsg), editing.value.point, false)
      : [...editing.value.point];
  return northFirst.value ? [p[1], p[0], p[2]] : p;
});

watch(
  [displayed, model],
  () => {
    values.value = displayed.value?.map(String) ?? ['', '', ''];
    error.value = '';
  },
  { immediate: true },
);

watch(editing, (mark) => {
  if (mark) targetId.value = mark.modelId;
});

function formatMarkCoords(mark: AnnotationMark): string {
  const m = props.models.find((item) => item.id === mark.modelId);
  const mOrigin = m?.origin;
  if (!mOrigin) {
    return `X ${mark.point[0].toFixed(3)}  Y ${mark.point[1].toFixed(3)}  Z ${mark.point[2].toFixed(3)}`;
  }
  try {
    const mFrame = convertOrigin(mOrigin, metricCode(mOrigin));
    const preferGeo = geographic.value;
    const targetEpsg = preferGeo
      ? activeEpsg.value === 4326
        ? 4326
        : mOrigin.epsg >= 4490 && mOrigin.epsg <= 4554
          ? 4490
          : 4326
      : metricCode(mOrigin);
    const p = annotationCoordinates(mFrame, definition(targetEpsg), mark.point, false);
    if (isGeographic(targetEpsg)) {
      return `${p[0].toFixed(6)}°, ${p[1].toFixed(6)}°, ${p[2].toFixed(2)} m`;
    }
    if (targetEpsg >= 4491 && targetEpsg <= 4554) {
      return `X ${p[1].toFixed(3)}  Y ${p[0].toFixed(3)}  H ${p[2].toFixed(2)} m`;
    }
    return `E ${p[0].toFixed(3)}  N ${p[1].toFixed(3)}  H ${p[2].toFixed(2)} m`;
  } catch {
    return `X ${mark.point[0].toFixed(3)}  Y ${mark.point[1].toFixed(3)}  Z ${mark.point[2].toFixed(3)}`;
  }
}

function hasCardContent(mark: AnnotationMark): boolean {
  return Boolean((mark.showTitle && mark.title.trim()) || mark.showCoords || (mark.showContent && mark.content.trim()));
}

function addPoint(point: XYZ, modelId: number) {
  targetId.value = modelId;
  const fromDraft = creating.value || !marks.length;
  marks.push({
    id: `ann-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
    point: [...point] as XYZ,
    modelId,
    title: fromDraft ? draft.title.trim() : '',
    content: fromDraft ? draft.content.trim() : '',
    showTitle: fromDraft ? draft.showTitle : true,
    showCoords: fromDraft ? draft.showCoords : false,
    showContent: fromDraft ? draft.showContent : false,
    color: fromDraft ? draft.color : DEFAULT_COLOR,
  });
  if (fromDraft) resetDraft();
  creating.value = false;
  index.value = marks.length - 1;
  if (!animation) updateScreen();
}

function removeCurrentMark() {
  if (!editing.value) return;
  const i = index.value;
  marks.splice(i, 1);
  if (!marks.length) {
    index.value = 0;
    handleActive.value = false;
  } else {
    index.value = Math.min(i, marks.length - 1);
  }
  syncHandle();
}

function startCreateByCoord() {
  setPicking(false);
  resetDraft();
  creating.value = true;
}

function apply() {
  setPicking(false);
  if (!model.value) return;
  const numbers = values.value.map((v) => (String(v).trim() ? Number(v) : NaN)) as XYZ;
  try {
    if (numbers.length !== 3 || !numbers.every(Number.isFinite)) throw Error('请填写三个有效坐标值');
    if (geographic.value && frame.value && (Math.abs(numbers[0]) > 180 || Math.abs(numbers[1]) > 90)) {
      throw Error('经纬度超出有效范围');
    }
    const input: XYZ = northFirst.value ? [numbers[1], numbers[0], numbers[2]] : numbers;
    const epsg = activeEpsg.value;
    const point = frame.value && epsg !== undefined ? annotationCoordinates(frame.value, definition(epsg), input, true) : input;
    if (!point.every(Number.isFinite)) throw Error('坐标超出投影范围');
    if (editing.value && displayed.value) {
      if (numbers[0] === displayed.value[0] && numbers[1] === displayed.value[1]) [point[0], point[1]] = editing.value.point;
      if (numbers[2] === displayed.value[2]) point[2] = editing.value.point[2];
      editing.value.point = point;
    } else {
      addPoint(point, model.value.id);
    }
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
  }
}

function exportMarks(): AnnotationMarkData[] {
  return marks.map((m) => ({
    id: m.id,
    modelId: m.modelId,
    point: [...m.point] as XYZ,
    title: m.title,
    content: m.content,
    showTitle: m.showTitle,
    showCoords: m.showCoords,
    showContent: m.showContent,
    color: m.color,
  }));
}

function clearMarks() {
  setPicking(false);
  handleActive.value = false;
  creating.value = false;
  marks.splice(0, marks.length);
  index.value = 0;
  resetDraft();
  syncHandle();
}

function restoreMarks(items: AnnotationMarkData[]) {
  setPicking(false);
  handleActive.value = false;
  creating.value = false;
  marks.splice(0, marks.length);
  for (const item of items) {
    marks.push({
      id: item.id || `ann-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      modelId: item.modelId,
      point: [...item.point] as XYZ,
      title: item.title ?? '',
      content: item.content ?? '',
      showTitle: item.showTitle !== false,
      showCoords: Boolean(item.showCoords),
      showContent: Boolean(item.showContent),
      color: item.color || DEFAULT_COLOR,
    });
  }
  index.value = 0;
  if (marks.length) {
    targetId.value = marks[0].modelId;
    if (!animation) updateScreen();
  }
  syncHandle();
}

defineExpose({ exportMarks, restoreMarks, clearMarks });

let start: PointerEvent | undefined;
let dismissStart: PointerEvent | undefined;
let revision = 0;
let animation = 0;
const picking = ref(false);
const handleActive = ref(false);
const hover = ref<{ x: number; y: number }>();
let pointer: { x: number; y: number } | undefined;
let hoverTimer: ReturnType<typeof setTimeout> | undefined;
let readingHover = false;
let hoverRevision = 0;

function clearHover() {
  hoverRevision++;
  clearTimeout(hoverTimer);
  hoverTimer = undefined;
  pointer = undefined;
  hover.value = undefined;
}

function scheduleHover() {
  if (!pointer || readingHover || hoverTimer !== undefined) return;
  hoverTimer = setTimeout(async () => {
    hoverTimer = undefined;
    const sample = pointer;
    if (!sample) return;
    const request = hoverRevision;
    readingHover = true;
    try {
      const engine = props.engine();
      const hit = await engine?.annotationPick(sample.x, sample.y);
      if (request !== hoverRevision || !pointer) return;
      if (Math.hypot(pointer.x - sample.x, pointer.y - sample.y) > 4) {
        hover.value = undefined;
        return;
      }
      hover.value = hit ? hit.screen : undefined;
    } catch {
      if (pointer === sample) hover.value = undefined;
    } finally {
      readingHover = false;
      if (pointer !== sample) scheduleHover();
    }
  }, 25);
}

function setPicking(value: boolean) {
  clearHover();
  revision++;
  start = undefined;
  dismissStart = undefined;
  error.value = '';
  picking.value = value;
  if (value) handleActive.value = false;
  props.canvas.classList.toggle('annotation-picking', value);
}

function down(e: PointerEvent) {
  clearHover();
  start = props.active && picking.value && e.button === 0 ? e : undefined;
  dismissStart = props.active && !picking.value && handleActive.value && e.button === 0 ? e : undefined;
}

function moved(e: PointerEvent) {
  if (start && Math.hypot(e.clientX - start.clientX, e.clientY - start.clientY) > 4) start = undefined;
  if (dismissStart && Math.hypot(e.clientX - dismissStart.clientX, e.clientY - dismissStart.clientY) > 4) dismissStart = undefined;
  if (!picking.value || e.buttons || e.pointerType === 'touch') return;
  const rect = props.canvas.getBoundingClientRect();
  if (hover.value && Math.hypot(e.clientX - rect.left - hover.value.x, e.clientY - rect.top - hover.value.y) > 4) {
    hover.value = undefined;
  }
  pointer = { x: e.clientX, y: e.clientY };
  scheduleHover();
}

async function up(e: PointerEvent) {
  const dismiss = dismissStart;
  dismissStart = undefined;
  if (dismiss && dismiss.pointerId === e.pointerId && e.button === 0) {
    if (!props.engine()?.consumeAnnotationInteraction()) handleActive.value = false;
  }
  const initial = start;
  start = undefined;
  if (!props.active || initial?.pointerId !== e.pointerId || e.button !== 0) return;
  const request = ++revision;
  try {
    const point = await props.engine()?.annotationPick(e.clientX, e.clientY);
    if (request !== revision) return;
    if (!point) {
      error.value = '此处未拾取到高斯模型';
      return;
    }
    setPicking(false);
    addPoint(point.point, point.id);
  } catch {
    if (request === revision) error.value = '读取模型深度失败';
  }
}

function updateScreen() {
  for (const mark of marks) {
    const engine = props.engine();
    const world = props.models.find((m) => m.id === mark.modelId)?.visible && engine?.annotationPosition(mark.modelId, mark.point);
    const s = world && engine?.annotationScreen(world);
    if (!s) mark.screen = undefined;
    else if (mark.screen?.x !== s.x || mark.screen?.y !== s.y) mark.screen = { x: s.x, y: s.y };
  }
  animation = requestAnimationFrame(updateScreen);
}

function selectMark(i: number) {
  setPicking(false);
  creating.value = false;
  index.value = i;
  handleActive.value = true;
  emit('select');
}

function syncHandle() {
  const engine = props.engine();
  if (!engine) return;
  const mark = props.active && handleActive.value && !picking.value && !creating.value ? selected.value : undefined;
  const visible = mark && props.models.find((m) => m.id === mark.modelId)?.visible;
  const world = mark && visible ? engine.annotationPosition(mark.modelId, mark.point) : undefined;
  if (!mark || !world) {
    engine.setAnnotationHandle(undefined);
    return;
  }
  engine.setAnnotationHandle(world, (nextWorld) => {
    const local = engine.annotationPosition(mark.modelId, nextWorld, true);
    if (local) mark.point = local;
  });
}

watch(
  [
    () => props.active,
    handleActive,
    picking,
    creating,
    () => selected.value?.modelId,
    () => selected.value?.point,
    () => props.models.map((m) => `${m.id}:${m.visible}`).join(','),
  ],
  syncHandle,
  { immediate: true },
);

watch(
  () => props.active,
  (active) => {
    setPicking(false);
    if (!active) handleActive.value = false;
    syncHandle();
  },
);

const events = new AbortController();
onMounted(() => {
  const opts = { capture: true, signal: events.signal };
  props.canvas.addEventListener('pointerdown', down, opts);
  props.canvas.addEventListener('pointermove', moved, opts);
  props.canvas.addEventListener('pointerleave', clearHover, opts);
  props.canvas.addEventListener('wheel', clearHover, opts);
  props.canvas.addEventListener('keydown', clearHover, opts);
  props.canvas.addEventListener('pointerup', up, opts);
  props.canvas.addEventListener(
    'pointercancel',
    () => {
      start = undefined;
      dismissStart = undefined;
    },
    opts,
  );
  syncHandle();
});

onUnmounted(() => {
  props.engine()?.setAnnotationHandle(undefined);
  setPicking(false);
  events.abort();
  cancelAnimationFrame(animation);
});
</script>

<template>
  <span v-if="hover" aria-hidden="true" class="annotation-hit" :style="{ left: hover.x + 'px', top: hover.y + 'px' }"></span>
  <div
    v-for="(mark, i) in marks"
    :key="mark.id"
    v-show="mark.screen"
    class="marker"
    :class="{ active: active && handleActive && !creating && index === i }"
    :style="{ left: mark.screen?.x + 'px', top: mark.screen?.y + 'px', '--mark-color': mark.color }"
  >
    <svg v-if="hasCardContent(mark)" class="marker-leader" width="46" height="28" viewBox="0 -26 46 28" aria-hidden="true">
      <polyline points="0,0 26,-24 44,-24" fill="none" stroke="rgba(10,16,25,0.75)" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" />
      <polyline class="leader-stroke" points="0,0 26,-24 44,-24" fill="none" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
    <div v-if="hasCardContent(mark)" class="marker-card" role="button" tabindex="0" @click="selectMark(i)" @keydown.enter="selectMark(i)">
      <div v-if="mark.showTitle && mark.title.trim()" class="marker-title">{{ mark.title }}</div>
      <div v-if="mark.showCoords" class="marker-coords">{{ formatMarkCoords(mark) }}</div>
      <div v-if="mark.showContent && mark.content.trim()" class="marker-content">{{ mark.content }}</div>
    </div>
    <button
      type="button"
      class="marker-pin"
      :aria-label="(mark.title.trim() || '标注 ' + (i + 1))"
      :aria-pressed="active && handleActive && !creating && index === i"
      title="点击选中并显示三维平移手柄"
      @click="selectMark(i)"
    >
      {{ i + 1 }}
    </button>
  </div>
  <Teleport v-if="active" to="#annotation-fields">
    <div class="annotation-form">
      <label class="field">
        目标模型
        <select
          aria-label="目标模型"
          :value="model?.id"
          @change="setPicking(false); chooseModel(Number(($event.target as HTMLSelectElement).value))"
        >
          <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }}</option>
        </select>
      </label>
      <div class="annotation-actions">
        <button class="apply-origin" type="button" :disabled="!models.length" :aria-pressed="picking" @click="setPicking(!picking)">
          {{ picking ? '取消拾取' : '拾取位置' }}
        </button>
        <button v-if="selected && !creating" class="apply-origin" type="button" @click="startCreateByCoord">按坐标新建</button>
        <button v-if="creating && selected" class="cancel-origin" type="button" @click="setPicking(false); creating = false">返回当前</button>
      </div>
      <p v-if="picking" role="status">请单击高斯模型上要标注的位置。</p>

      <div v-if="editing" class="annotation-selector">
        <label class="field">
          当前标注
          <select v-model.number="index" aria-label="当前标注">
            <option v-for="(m, i) in marks" :key="m.id" :value="i">{{ i + 1 }}. {{ m.title.trim() || '标注 ' + (i + 1) }}</option>
          </select>
        </label>
        <button type="button" class="delete-mark" title="删除当前标注" @click="removeCurrentMark">删除</button>
      </div>

      <template v-if="model">
        <label class="field">
          文字标题
          <input v-model="formTitle" type="text" placeholder="如：11号塔基、缺陷位置" maxlength="60" />
        </label>
        <label class="field field-stack">
          <span>标注内容</span>
          <textarea v-model="formContent" rows="2" placeholder="可选，填写详细备注说明" maxlength="500"></textarea>
        </label>
        <div class="display-options">
          <span class="option-label">场景显示</span>
          <div class="option-checks">
            <label><input v-model="formShowTitle" type="checkbox" />标题</label>
            <label><input v-model="formShowCoords" type="checkbox" />坐标</label>
            <label><input v-model="formShowContent" type="checkbox" />内容</label>
          </div>
        </div>
        <div class="color-picker">
          <span class="option-label">标记颜色</span>
          <div class="color-swatches">
            <button
              v-for="c in COLORS"
              :key="c"
              type="button"
              class="swatch"
              :class="{ selected: formColor === c }"
              :style="{ background: c }"
              :aria-label="'颜色 ' + c"
              :aria-pressed="formColor === c"
              @click="formColor = c"
            ></button>
          </div>
        </div>
      </template>

      <div class="coord-meta">
        <label v-if="origin && coordOptions.length" class="field">
          坐标系
          <select v-model="selectedCoordKey" aria-label="坐标系">
            <option v-for="opt in coordOptions" :key="opt.key" :value="opt.key">{{ opt.label }}</option>
          </select>
        </label>
        <p v-else>{{ model ? '模型未设置地理原点，使用模型局部 XYZ。' : '请先加载模型。' }}</p>
        <p v-if="model">模型高程基准：{{ model.heightDatum }}</p>
      </div>

      <form v-if="model" @submit.prevent="apply">
        <label
          v-for="(label, i) in frame
            ? geographic
              ? ['经度（°）', '纬度（°）', '高程（米）']
              : northFirst
                ? ['北坐标 X', '东坐标 Y', '高程（米）']
                : ['东坐标 E', '北坐标 N', '高程（米）']
            : ['X', 'Y', 'Z']"
          :key="i"
          class="field"
        >
          {{ label }}
          <input v-model="values[i]" required type="number" step="any" />
        </label>
        <button class="apply-origin" type="submit">{{ editing ? '应用坐标' : '添加标注' }}</button>
      </form>
      <p v-if="error" role="status" class="annotation-error">{{ error }}</p>
    </div>
  </Teleport>
</template>

<style scoped>
:global(canvas.annotation-picking) {
  cursor: crosshair;
}
.marker {
  position: absolute;
  width: 0;
  height: 0;
  z-index: 1;
  pointer-events: none;
}
.marker.active {
  z-index: 2;
}
.marker-leader {
  position: absolute;
  left: 0;
  top: -26px;
  overflow: visible;
  pointer-events: none;
}
.marker-leader .leader-stroke {
  stroke: var(--mark-color, #057894);
}
.marker.active .marker-leader .leader-stroke {
  stroke: #65eeff;
}
.marker-pin {
  position: absolute;
  left: 0;
  top: 0;
  transform: translate(-50%, -50%);
  pointer-events: auto;
  border: 2px solid white;
  border-radius: 50%;
  background: var(--mark-color, #057894);
  color: white;
  min-width: 24px;
  height: 24px;
  padding: 0 5px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  box-shadow: 0 2px 6px rgba(0, 0, 0, 0.45);
}
.marker.active .marker-pin {
  border-color: #65eeff;
  box-shadow: 0 0 0 2px #143040, 0 2px 8px rgba(0, 0, 0, 0.55);
}
.marker-card {
  position: absolute;
  left: 44px;
  top: -24px;
  transform: translateY(-50%);
  pointer-events: auto;
  cursor: pointer;
  width: max-content;
  max-width: 260px;
  padding: 5px 9px;
  border-radius: 5px;
  background: rgba(15, 23, 36, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.38);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.52);
  color: #f1f5f9;
  display: grid;
  gap: 2px;
  text-align: left;
  backdrop-filter: blur(6px);
}
.marker.active .marker-card {
  border-color: #65eeff;
  box-shadow: 0 0 0 1px rgba(101, 238, 255, 0.4), 0 4px 16px rgba(0, 0, 0, 0.6);
}
.marker-title {
  font-size: 12px;
  font-weight: 600;
  line-height: 1.3;
  color: #ffffff;
  overflow-wrap: anywhere;
}
.marker-coords {
  font-size: 11px;
  line-height: 1.3;
  color: #7dd3fc;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  white-space: nowrap;
}
.marker-content {
  font-size: 11px;
  line-height: 1.35;
  color: #cbd5e1;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.annotation-form,
.annotation-form form {
  display: grid;
  gap: 9px;
}
.annotation-form p {
  margin: 0;
}
.annotation-form button[aria-pressed='true'] {
  color: var(--active);
  border-color: var(--active);
}
.annotation-actions {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(96px, 1fr));
  gap: 6px;
}
.annotation-selector {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 6px;
  align-items: center;
}
.delete-mark {
  background: rgba(220, 38, 38, 0.14) !important;
  border: 1px solid rgba(248, 113, 113, 0.35) !important;
  color: #fca5a5 !important;
  padding: 5px 10px !important;
}
.delete-mark:hover {
  background: rgba(220, 38, 38, 0.28) !important;
  color: #ffffff !important;
}
.field-stack {
  display: grid !important;
  grid-template-columns: 1fr !important;
  gap: 4px;
}
.field-stack textarea {
  width: 100%;
  box-sizing: border-box;
  resize: vertical;
  min-height: 48px;
  padding: 6px 8px;
  border-radius: 4px;
  border: 1px solid var(--line);
  background: #0d1420;
  color: inherit;
  font: inherit;
  font-size: 13px;
}
.display-options,
.color-picker {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 13px;
}
.option-label {
  color: var(--muted);
  white-space: nowrap;
}
.option-checks {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: nowrap;
}
.option-checks label {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  cursor: pointer;
  white-space: nowrap;
}
.color-swatches {
  display: flex;
  align-items: center;
  gap: 6px;
}
.swatch {
  width: 18px;
  height: 18px;
  min-height: 18px !important;
  padding: 0 !important;
  border-radius: 50% !important;
  border: 2px solid transparent !important;
}
.swatch.selected {
  border-color: #ffffff !important;
  box-shadow: 0 0 0 1px #65eeff !important;
}
.coord-meta {
  display: grid;
  gap: 6px;
  padding-top: 8px;
  border-top: 1px solid var(--line);
}
.coord-meta p {
  font-size: 12px;
  color: var(--muted);
}
.annotation-error {
  color: #fca5a5;
  font-size: 12px;
}
.annotation-hit {
  position: absolute;
  pointer-events: none;
  transform: translate(-50%, -50%);
  width: 16px;
  height: 16px;
  border: 2px solid #65eeff;
  border-radius: 50%;
  box-shadow: 0 0 0 1px #143040, inset 0 0 0 1px #143040;
  display: grid;
  place-items: center;
}
.annotation-hit::after {
  content: '';
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: white;
  box-shadow: 0 0 0 1px #143040;
}
</style>
