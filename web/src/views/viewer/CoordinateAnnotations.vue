<script setup lang="ts">
import { computed, markRaw, onMounted, onUnmounted, reactive, ref, toRaw, watch } from 'vue';
import type { GaussianViewer } from '../../engine/modules/GaussianViewer';
import type { XYZ } from '../../coordinate-math';
import { ensureHandlePermission, type PickedDirectoryHandle, type PickedFileHandle } from '../../shared/directory-selection';
import { issueHostMediaTicket } from '../../api/merge-api';
import HostSourcePickerModal, { type PickedHostFile } from '../../components/HostSourcePickerModal.vue';
import {
  getHostRootDirectoryHandle,
  isValidAnnotationMediaUrl,
  sanitizeAnnotationMedia,
  saveAnnotationMediaHandles,
  saveHostRootDirectoryHandle,
  type AnnotationMediaKind,
  type SavedAnnotationMedia,
} from '../gim/gim-scene-store';
import { convertOrigin, definition, isGeographic, metricCode, type GeoOrigin } from './viewer-origin';
import { annotationCoordinates } from './annotation-coordinates';
import { computeAnnotationDistanceOpacity, DEFAULT_ANNOTATION_MAX_DIST } from './annotation-visibility';
import {
  HOST_MEDIA_EXT_FILTER,
  captureVideoPoster,
  createMediaId,
  extractHostSourceFromMediaUrl,
  formatMediaErrorMessage,
  formatVideoDuration,
  inferMediaKind,
  isTransientMediaFetchError,
  normalizeRuntimeMediaUrl,
  pickHostRootDirectory,
  pickLocalMediaFiles,
  resolveFileFromDirectoryHandle,
  supportsDirectoryPicker,
} from './annotation-media';
import AnnotationMediaLightbox, { type LightboxMediaEntry } from './AnnotationMediaLightbox.vue';

export interface AnnotationMarkData {
  id: string;
  modelId: number;
  point: XYZ;
  title: string;
  content: string;
  showTitle: boolean;
  showCoords: boolean;
  showContent: boolean;
  showMedia: boolean;
  visible: boolean;
  color: string;
  media: SavedAnnotationMedia[];
}

interface AnnotationMark extends AnnotationMarkData {
  screen?: { x: number; y: number; opacity: number };
}

interface RuntimeMediaState {
  url?: string;
  posterUrl?: string;
  duration?: number;
  isObjectUrl?: boolean;
  status: 'idle' | 'loading' | 'ready' | 'needs-permission' | 'missing' | 'error';
  error?: string;
  handle?: PickedFileHandle;
  file?: File;
  version: number;
  retriedMediaError?: boolean;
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
  teleportTarget?: string;
  editorTarget?: string;
  editorOpen?: boolean;
  maxDist?: number;
}>();
const emit = defineEmits<{
  select: [];
  'count-change': [count: number];
  'editor-open': [open: boolean];
}>();

const marks = reactive<AnnotationMark[]>([]);
const index = ref(0);
const selected = computed(() => marks[index.value]);
const expandedId = ref<string | null>(null);
const targetId = ref(0);
const creating = ref(false);
const error = ref('');
const editing = computed(() => (creating.value ? undefined : marks.find((m) => m.id === expandedId.value)));
const showEditor = computed(() => creating.value || Boolean(editing.value));
const allVisible = computed(() => marks.length > 0 && marks.every((m) => m.visible));
const model = computed(() => props.models.find((m) => m.id === (editing.value?.modelId ?? targetId.value)));

watch(
  () => marks.length,
  (count) => emit('count-change', count),
  { immediate: true },
);

watch(
  () => props.editorOpen,
  (open) => {
    if (!open && (creating.value || expandedId.value)) {
      creating.value = false;
      expandedId.value = null;
      error.value = '';
    }
  },
);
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
  showMedia: true,
  color: DEFAULT_COLOR as string,
  media: [] as SavedAnnotationMedia[],
});

const mediaRuntime = reactive<Record<string, RuntimeMediaState>>({});
const cardMediaIndex = reactive<Record<string, number>>({});
const activeInlineVideoKey = ref<string | null>(null);
const inlineVideoRef = ref<HTMLVideoElement | HTMLVideoElement[] | null>(null);
let mediaGeneration = 0;

const hostPickerOpen = ref(false);
const lightbox = reactive({
  open: false,
  markId: '' as string,
  fromDraft: false,
  index: 0,
  initialTime: 0,
});

function releaseMediaRuntime(mediaId: string) {
  const rt = mediaRuntime[mediaId];
  if (!rt) return;
  if (rt.isObjectUrl && rt.url) {
    URL.revokeObjectURL(rt.url);
  }
  if (rt.posterUrl) {
    URL.revokeObjectURL(rt.posterUrl);
  }
  delete mediaRuntime[mediaId];
}

function releaseAllMediaRuntime() {
  mediaGeneration++;
  activeInlineVideoKey.value = null;
  lightbox.open = false;
  for (const id of Object.keys(mediaRuntime)) {
    releaseMediaRuntime(id);
  }
  for (const key of Object.keys(cardMediaIndex)) {
    delete cardMediaIndex[key];
  }
}

function getRuntime(mediaId: string): RuntimeMediaState {
  if (!mediaRuntime[mediaId]) {
    mediaRuntime[mediaId] = { status: 'idle', version: 0 };
  }
  return mediaRuntime[mediaId];
}

function startVideoPosterCapture(item: SavedAnnotationMedia, url: string, gen: number, ver: number) {
  if (item.kind !== 'video' || !url) return;
  void captureVideoPoster(url).then(({ posterUrl, duration }) => {
    const rt = mediaRuntime[item.id];
    if (!rt || gen !== mediaGeneration || rt.version !== ver) {
      if (posterUrl) URL.revokeObjectURL(posterUrl);
      return;
    }
    if (rt.posterUrl) URL.revokeObjectURL(rt.posterUrl);
    if (posterUrl) rt.posterUrl = posterUrl;
    if (duration !== undefined) rt.duration = duration;
  });
}

const HOST_MEDIA_RETRY_DELAYS_MS = [1200, 2500];
const canBindLocalDir = supportsDirectoryPicker();
const hostRootHandles = new Map<string, PickedDirectoryHandle>();

async function loadHostRootHandle(rootId: string): Promise<PickedDirectoryHandle | undefined> {
  const cached = hostRootHandles.get(rootId);
  if (cached) return cached;
  const stored = await getHostRootDirectoryHandle(rootId);
  if (stored) {
    const raw = markRaw(stored);
    hostRootHandles.set(rootId, raw);
    return raw;
  }
  return undefined;
}

async function tryResolveHostMediaFromLocalDir(
  item: SavedAnnotationMedia,
  rt: RuntimeMediaState,
  gen: number,
  ver: number,
): Promise<boolean> {
  if (!item.rootId || !item.relativePath) return false;
  const dirHandle = await loadHostRootHandle(item.rootId);
  if (gen !== mediaGeneration || rt.version !== ver) return true;
  if (!dirHandle) return false;

  let granted = true;
  if (typeof dirHandle.queryPermission === 'function') {
    try {
      const perm = await dirHandle.queryPermission({ mode: 'read' });
      granted = perm === 'granted';
    } catch {
      granted = false;
    }
  }
  if (gen !== mediaGeneration || rt.version !== ver) return true;
  if (!granted) {
    rt.status = 'needs-permission';
    rt.error = '本地服务未启动，点击授权本地目录即可直接读取';
    return true;
  }

  try {
    const loadedFile = await resolveFileFromDirectoryHandle(dirHandle, item.relativePath);
    if (gen !== mediaGeneration || rt.version !== ver) return true;
    if (rt.isObjectUrl && rt.url) URL.revokeObjectURL(rt.url);
    rt.file = markRaw(loadedFile);
    rt.url = URL.createObjectURL(loadedFile);
    rt.isObjectUrl = true;
    rt.status = 'ready';
    rt.error = undefined;
    startVideoPosterCapture(item, rt.url, gen, ver);
    return true;
  } catch {
    if (gen !== mediaGeneration || rt.version !== ver) return true;
    rt.status = 'error';
    rt.error = `本地目录中未找到 ${item.relativePath}，请重新选择对应根目录`;
    return true;
  }
}

async function issueHostTicketWithRetry(
  rootId: string,
  relativePath: string,
  isStale: () => boolean,
) {
  let lastError: unknown;
  for (let attempt = 0; attempt <= HOST_MEDIA_RETRY_DELAYS_MS.length; attempt++) {
    try {
      return await issueHostMediaTicket({ root_id: rootId, relative_path: relativePath });
    } catch (err) {
      lastError = err;
      if (isStale() || !isTransientMediaFetchError(err) || attempt === HOST_MEDIA_RETRY_DELAYS_MS.length) {
        throw err;
      }
      await new Promise((resolve) => setTimeout(resolve, HOST_MEDIA_RETRY_DELAYS_MS[attempt]));
      if (isStale()) throw err;
    }
  }
  throw lastError;
}

async function resolveMediaRuntime(
  item: SavedAnnotationMedia,
  handle?: PickedFileHandle,
  file?: File,
  preserveRetryFlag = false,
  preferLocalDir = false,
) {
  const gen = mediaGeneration;
  const rt = getRuntime(item.id);
  const ver = ++rt.version;
  if (!preserveRetryFlag) rt.retriedMediaError = false;
  if (handle) rt.handle = markRaw(toRaw(handle));
  if (file) rt.file = markRaw(toRaw(file));

  if (item.sourceType === 'url') {
    if (item.url && isValidAnnotationMediaUrl(item.url)) {
      const resolvedUrl = normalizeRuntimeMediaUrl(item.url);
      rt.url = resolvedUrl;
      rt.isObjectUrl = false;
      rt.status = 'ready';
      rt.error = undefined;
      startVideoPosterCapture(item, resolvedUrl, gen, ver);
    } else {
      rt.status = 'error';
      rt.error = '地址格式无效';
    }
    return;
  }

  if (item.sourceType === 'host-source') {
    if (!item.rootId || !item.relativePath) {
      rt.status = 'missing';
      rt.error = '缺少主机目录路径';
      return;
    }
    rt.status = 'loading';
    rt.error = undefined;
    if (preferLocalDir) {
      const resolvedLocally = await tryResolveHostMediaFromLocalDir(item, rt, gen, ver);
      if (resolvedLocally) return;
    }
    try {
      const ticket = await issueHostTicketWithRetry(
        item.rootId,
        item.relativePath,
        () => gen !== mediaGeneration || rt.version !== ver,
      );
      if (gen !== mediaGeneration || rt.version !== ver) return;
      if (rt.isObjectUrl && rt.url) URL.revokeObjectURL(rt.url);
      rt.url = ticket.url;
      rt.isObjectUrl = false;
      rt.status = 'ready';
      rt.error = undefined;
      startVideoPosterCapture(item, ticket.url, gen, ver);
    } catch (err) {
      if (gen !== mediaGeneration || rt.version !== ver) return;
      if (isTransientMediaFetchError(err)) {
        const resolvedLocally = await tryResolveHostMediaFromLocalDir(item, rt, gen, ver);
        if (resolvedLocally) return;
      }
      rt.status = 'error';
      rt.error = formatMediaErrorMessage(err);
    }
    return;
  }

  if (item.sourceType === 'local-handle') {
    if (rt.file) {
      if (rt.isObjectUrl && rt.url) URL.revokeObjectURL(rt.url);
      rt.url = URL.createObjectURL(rt.file);
      rt.isObjectUrl = true;
      rt.status = 'ready';
      rt.error = undefined;
      startVideoPosterCapture(item, rt.url, gen, ver);
      return;
    }
    const h = rt.handle ? (toRaw(rt.handle) as PickedFileHandle) : undefined;
    if (!h) {
      rt.status = 'missing';
      rt.error = '未关联本地文件，请重新定位';
      return;
    }
    rt.status = 'loading';
    try {
      let granted = true;
      if (typeof h.queryPermission === 'function') {
        const perm = await h.queryPermission({ mode: 'read' });
        granted = perm === 'granted';
      }
      if (gen !== mediaGeneration || rt.version !== ver) return;
      if (!granted) {
        rt.status = 'needs-permission';
        rt.error = '需要点击授权读取本地文件';
        return;
      }
      const loadedFile = await h.getFile();
      if (gen !== mediaGeneration || rt.version !== ver) return;
      if (rt.isObjectUrl && rt.url) URL.revokeObjectURL(rt.url);
      rt.file = loadedFile;
      rt.url = URL.createObjectURL(loadedFile);
      rt.isObjectUrl = true;
      rt.status = 'ready';
      rt.error = undefined;
      startVideoPosterCapture(item, rt.url, gen, ver);
    } catch {
      if (gen !== mediaGeneration || rt.version !== ver) return;
      rt.status = 'missing';
      rt.error = '原文件已移动或无法读取，请重新定位';
    }
  }
}

function resolveHostItemsForRoot(rootId: string, preferLocalDir: boolean) {
  const seen = new Set<string>();
  const allItems: SavedAnnotationMedia[] = [...draft.media];
  for (const mark of marks) allItems.push(...mark.media);
  for (const item of allItems) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    if (item.sourceType !== 'host-source' || item.rootId !== rootId) continue;
    const rt = mediaRuntime[item.id];
    if (!rt || rt.status === 'error' || rt.status === 'needs-permission' || rt.status === 'idle') {
      void resolveMediaRuntime(item, undefined, undefined, false, preferLocalDir);
    }
  }
}

async function bindHostRootDirectory(item: SavedAnnotationMedia) {
  if (!item.rootId) return;
  try {
    const picked = await pickHostRootDirectory();
    if (!picked) return;
    const raw = markRaw(picked);
    hostRootHandles.set(item.rootId, raw);
    void saveHostRootDirectoryHandle(item.rootId, picked).catch(() => {
      // Ignore IndexedDB persistence errors
    });
    resolveHostItemsForRoot(item.rootId, true);
  } catch (err) {
    const rt = getRuntime(item.id);
    rt.status = 'error';
    rt.error = err instanceof Error && err.message ? err.message : '无法打开本地目录选择器';
  }
}

async function authorizeLocalMedia(mediaId: string) {
  const item = findMediaById(mediaId);
  const rt = mediaRuntime[mediaId];
  if (item?.sourceType === 'host-source' && item.rootId) {
    const dirHandle = await loadHostRootHandle(item.rootId);
    if (!dirHandle) {
      await bindHostRootDirectory(item);
      return;
    }
    const ok = await ensureHandlePermission(toRaw(dirHandle) as PickedDirectoryHandle);
    if (!ok) {
      if (rt) {
        rt.status = 'needs-permission';
        rt.error = '未获得本地目录读取权限';
      }
      return;
    }
    resolveHostItemsForRoot(item.rootId, true);
    return;
  }
  if (!item || !rt?.handle) {
    if (item) await relinkLocalMedia(item);
    return;
  }
  const rawHandle = toRaw(rt.handle) as PickedFileHandle;
  const ok = await ensureHandlePermission(rawHandle);
  if (!ok) {
    rt.status = 'needs-permission';
    rt.error = '未获得文件读取权限';
    return;
  }
  await resolveMediaRuntime(item, rawHandle);
}

async function relinkLocalMedia(item: SavedAnnotationMedia) {
  const picked = await pickLocalMediaFiles(item.kind);
  if (!picked.length) return;
  const first = picked[0];
  item.name = first.file.name || item.name;
  item.mimeType = first.file.type || item.mimeType;
  if (first.handle) {
    void saveAnnotationMediaHandles([{ id: item.id, handle: toRaw(first.handle), name: item.name }]).catch(() => {
      // Ignore IndexedDB persistence errors
    });
  }
  await resolveMediaRuntime(item, first.handle, first.file);
}

function findMediaById(mediaId: string): SavedAnnotationMedia | undefined {
  for (const m of draft.media) if (m.id === mediaId) return m;
  for (const mark of marks) {
    for (const m of mark.media) if (m.id === mediaId) return m;
  }
  return undefined;
}

function resetDraft(releaseMedia = true) {
  if (releaseMedia) {
    for (const m of draft.media) releaseMediaRuntime(m.id);
  }
  draft.title = '';
  draft.content = '';
  draft.showTitle = true;
  draft.showCoords = false;
  draft.showContent = false;
  draft.showMedia = true;
  draft.color = DEFAULT_COLOR;
  draft.media = [];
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
const formShowMedia = computed({
  get: () => (editing.value ? editing.value.showMedia : draft.showMedia),
  set: (v: boolean) => {
    if (editing.value) editing.value.showMedia = v;
    else draft.showMedia = v;
  },
});
const formMedia = computed<SavedAnnotationMedia[]>(() => (editing.value ? editing.value.media : draft.media));
const formColor = computed({
  get: () => (editing.value ? editing.value.color : draft.color),
  set: (v: string) => {
    if (editing.value) editing.value.color = v;
    else draft.color = v;
  },
});

function appendMediaItems(items: SavedAnnotationMedia[]) {
  const target = editing.value ? editing.value.media : draft.media;
  for (const item of items) {
    target.push(item);
  }
  if (editing.value && items.length) {
    editing.value.showMedia = true;
  } else if (items.length) {
    draft.showMedia = true;
  }
}

async function attachLocalMedia(kind: AnnotationMediaKind) {
  error.value = '';
  const picked = await pickLocalMediaFiles(kind);
  if (!picked.length) return;
  for (const entry of picked) {
    const item: SavedAnnotationMedia = {
      id: createMediaId(),
      kind,
      sourceType: 'local-handle',
      name: entry.file.name || (kind === 'video' ? '视频' : '图片'),
      mimeType: entry.file.type || undefined,
    };
    appendMediaItems([item]);
    void resolveMediaRuntime(item, entry.handle, entry.file);
  }
}

async function handleHostFilesPicked(files: PickedHostFile[]) {
  hostPickerOpen.value = false;
  if (!files.length) return;
  error.value = '';
  for (const f of files) {
    const kind = inferMediaKind(f.name, 'image');
    const item: SavedAnnotationMedia = {
      id: createMediaId(),
      kind,
      sourceType: 'host-source',
      name: f.name,
      rootId: f.root_id,
      relativePath: f.relative_path,
    };
    appendMediaItems([item]);
    void resolveMediaRuntime(item);
  }
}

function removeMediaItem(mediaIndex: number) {
  const list = editing.value ? editing.value.media : draft.media;
  const [removed] = list.splice(mediaIndex, 1);
  if (!removed) return;
  if (activeInlineVideoKey.value?.endsWith(`:${removed.id}`)) {
    activeInlineVideoKey.value = null;
  }
  releaseMediaRuntime(removed.id);
  if (editing.value) {
    const cur = cardMediaIndex[editing.value.id] ?? 0;
    if (cur >= list.length) cardMediaIndex[editing.value.id] = Math.max(0, list.length - 1);
  }
}

function getCardMediaIndex(mark: AnnotationMark): number {
  if (!mark.media.length) return 0;
  const idx = cardMediaIndex[mark.id] ?? 0;
  return Math.min(Math.max(0, idx), mark.media.length - 1);
}

function stepCardMedia(mark: AnnotationMark, delta: number) {
  if (mark.media.length <= 1) return;
  const next = (getCardMediaIndex(mark) + delta + mark.media.length) % mark.media.length;
  cardMediaIndex[mark.id] = next;
  if (activeInlineVideoKey.value?.startsWith(`${mark.id}:`)) {
    activeInlineVideoKey.value = null;
  }
}

function toggleInlineVideo(mark: AnnotationMark, media: SavedAnnotationMedia) {
  const key = `${mark.id}:${media.id}`;
  activeInlineVideoKey.value = activeInlineVideoKey.value === key ? null : key;
}

function openLightboxForMark(mark: AnnotationMark, mediaIdx: number, fromInlineVideo = false) {
  let handoffTime = 0;
  if (fromInlineVideo) {
    const rawRef = inlineVideoRef.value;
    const videoEl = Array.isArray(rawRef) ? rawRef.find((el): el is HTMLVideoElement => Boolean(el)) : rawRef;
    if (videoEl && typeof videoEl.pause === 'function') {
      if (Number.isFinite(videoEl.currentTime)) {
        handoffTime = videoEl.currentTime;
      }
      videoEl.pause();
    }
  }
  activeInlineVideoKey.value = null;
  lightbox.fromDraft = false;
  lightbox.markId = mark.id;
  lightbox.index = Math.min(Math.max(0, mediaIdx), Math.max(0, mark.media.length - 1));
  lightbox.initialTime = handoffTime;
  lightbox.open = true;
}

function openLightboxForForm(mediaIdx: number) {
  activeInlineVideoKey.value = null;
  if (editing.value) {
    openLightboxForMark(editing.value, mediaIdx, false);
    return;
  }
  lightbox.fromDraft = true;
  lightbox.markId = '';
  lightbox.index = Math.min(Math.max(0, mediaIdx), Math.max(0, draft.media.length - 1));
  lightbox.initialTime = 0;
  lightbox.open = true;
}

const lightboxMark = computed(() => (lightbox.fromDraft ? undefined : marks.find((m) => m.id === lightbox.markId)));
const lightboxEntries = computed<LightboxMediaEntry[]>(() => {
  const list = lightbox.fromDraft ? draft.media : lightboxMark.value?.media ?? [];
  return list.map((item) => {
    const rt = mediaRuntime[item.id];
    return {
      item,
      url: rt?.url,
      posterUrl: rt?.posterUrl,
      status: rt?.status ?? 'idle',
      error: rt?.error,
    };
  });
});

function retryMediaItem(item: SavedAnnotationMedia) {
  void resolveMediaRuntime(item);
}

function retryErroredHostMedia() {
  const seen = new Set<string>();
  const allItems: SavedAnnotationMedia[] = [...draft.media];
  for (const mark of marks) allItems.push(...mark.media);
  for (const item of allItems) {
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    if (item.sourceType !== 'host-source') continue;
    const rt = mediaRuntime[item.id];
    if (rt?.status === 'error') {
      void resolveMediaRuntime(item);
    }
  }
}

function onMediaLoadError(item: SavedAnnotationMedia) {
  const rt = getRuntime(item.id);
  if (item.sourceType === 'host-source' && !rt.retriedMediaError) {
    rt.retriedMediaError = true;
    void resolveMediaRuntime(item, undefined, undefined, true);
    return;
  }
  if (item.sourceType === 'url' && item.url && !rt.retriedMediaError) {
    const hostRef = extractHostSourceFromMediaUrl(item.url);
    if (hostRef) {
      rt.retriedMediaError = true;
      const gen = mediaGeneration;
      const ver = ++rt.version;
      rt.status = 'loading';
      rt.error = undefined;
      void issueHostTicketWithRetry(
        hostRef.rootId,
        hostRef.relativePath,
        () => gen !== mediaGeneration || rt.version !== ver,
      )
        .then((ticket) => {
          if (gen !== mediaGeneration || rt.version !== ver) return;
          rt.url = ticket.url;
          rt.isObjectUrl = false;
          rt.status = 'ready';
          rt.error = undefined;
          startVideoPosterCapture(item, ticket.url, gen, ver);
        })
        .catch((err) => {
          if (gen !== mediaGeneration || rt.version !== ver) return;
          rt.status = 'error';
          rt.error = formatMediaErrorMessage(err);
        });
      return;
    }
  }
  rt.status = 'error';
  rt.error = item.kind === 'video' ? '视频无法加载或当前浏览器不支持该编码' : '图片加载失败，请检查地址或权限';
}

function sourceTypeLabel(sourceType: SavedAnnotationMedia['sourceType']): string {
  if (sourceType === 'url') return '网络地址';
  if (sourceType === 'host-source') return '本地目录';
  return '本地文件';
}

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
  return Boolean(
    (mark.showTitle && mark.title.trim()) ||
      mark.showCoords ||
      (mark.showContent && mark.content.trim()) ||
      (mark.showMedia && mark.media.length > 0),
  );
}

function addPoint(point: XYZ, modelId: number) {
  targetId.value = modelId;
  const fromDraft = creating.value || !marks.length;
  const movedMedia = fromDraft ? draft.media.map((m) => ({ ...m })) : [];
  const newId = `ann-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
  marks.push({
    id: newId,
    point: [...point] as XYZ,
    modelId,
    title: fromDraft ? draft.title.trim() : '',
    content: fromDraft ? draft.content.trim() : '',
    showTitle: fromDraft ? draft.showTitle : true,
    showCoords: fromDraft ? draft.showCoords : false,
    showContent: fromDraft ? draft.showContent : false,
    showMedia: fromDraft ? draft.showMedia : true,
    visible: true,
    color: fromDraft ? draft.color : DEFAULT_COLOR,
    media: movedMedia,
  });
  if (fromDraft) resetDraft(false);
  creating.value = false;
  index.value = marks.length - 1;
  expandedId.value = newId;
  handleActive.value = true;
  emit('editor-open', true);
  if (!animation) updateScreen();
  syncHandle();
}

function stopInlineVideoForMark(markId: string) {
  if (!activeInlineVideoKey.value?.startsWith(`${markId}:`)) return;
  const rawRef = inlineVideoRef.value;
  const videoEl = Array.isArray(rawRef) ? rawRef.find((el): el is HTMLVideoElement => Boolean(el)) : rawRef;
  if (videoEl && typeof videoEl.pause === 'function') videoEl.pause();
  activeInlineVideoKey.value = null;
}

function setMarkVisible(markId: string, nextVisible: boolean) {
  const mark = marks.find((m) => m.id === markId);
  if (!mark || mark.visible === nextVisible) return;
  mark.visible = nextVisible;
  if (!nextVisible) {
    mark.screen = undefined;
    stopInlineVideoForMark(mark.id);
    if (selected.value?.id === mark.id) {
      handleActive.value = false;
    }
  } else if (!animation) {
    updateScreen();
  }
  syncHandle();
}

function toggleAllVisible() {
  const target = !allVisible.value;
  for (const mark of marks) {
    setMarkVisible(mark.id, target);
  }
}

function removeMarkById(markId: string) {
  const i = marks.findIndex((m) => m.id === markId);
  if (i < 0) return;
  const currentSelectedId = selected.value?.id;
  const [removed] = marks.splice(i, 1);
  if (removed) {
    stopInlineVideoForMark(removed.id);
    for (const m of removed.media) releaseMediaRuntime(m.id);
    delete cardMediaIndex[removed.id];
    if (expandedId.value === removed.id) {
      expandedId.value = null;
      emit('editor-open', false);
    }
    if (lightbox.open && lightbox.markId === removed.id) lightbox.open = false;
  }
  if (!marks.length) {
    index.value = 0;
    handleActive.value = false;
  } else if (currentSelectedId === markId) {
    index.value = Math.min(i, marks.length - 1);
    handleActive.value = false;
  } else if (currentSelectedId) {
    const nextIdx = marks.findIndex((m) => m.id === currentSelectedId);
    index.value = nextIdx >= 0 ? nextIdx : Math.min(index.value, marks.length - 1);
  }
  syncHandle();
}

function locateMarkById(markId: string) {
  const i = marks.findIndex((m) => m.id === markId);
  if (i < 0) return;
  const mark = marks[i];
  setPicking(false);
  creating.value = false;
  index.value = i;
  mark.visible = true;
  handleActive.value = true;
  syncHandle();
  const engine = props.engine();
  if (!engine) return;
  const world = engine.annotationPosition(mark.modelId, mark.point, false);
  if (!world) return;
  const pad = 2.0;
  engine.focusBounds(
    [world[0] - pad, world[1] - pad, world[2] - pad],
    [world[0] + pad, world[1] + pad, world[2] + pad],
  );
}

function focusRowById(markId: string) {
  locateMarkById(markId);
}

function toggleEditById(markId: string) {
  const i = marks.findIndex((m) => m.id === markId);
  if (i < 0) return;
  setPicking(false);
  creating.value = false;
  index.value = i;
  if (expandedId.value === markId) {
    finishEditForm();
    return;
  }
  expandedId.value = markId;
  handleActive.value = marks[i].visible;
  emit('editor-open', true);
  syncHandle();
}

function finishEditForm() {
  if (editing.value && displayed.value) {
    const changed = displayed.value.some((v, idx) => String(values.value[idx] ?? '').trim() !== String(v));
    if (changed) {
      const ok = apply();
      if (!ok) return;
    }
  }
  creating.value = false;
  expandedId.value = null;
  error.value = '';
  emit('editor-open', false);
}

function startCreateByCoord() {
  setPicking(false);
  resetDraft();
  expandedId.value = null;
  creating.value = true;
  emit('editor-open', true);
}

function apply(): boolean {
  setPicking(false);
  if (!model.value) return false;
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
    error.value = '';
    return true;
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : String(cause);
    return false;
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
    showMedia: m.showMedia,
    visible: m.visible,
    color: m.color,
    media: sanitizeAnnotationMedia(m.media) ?? [],
  }));
}

function exportMediaHandles(): { id: string; handle: PickedFileHandle; name: string }[] {
  const handles: { id: string; handle: PickedFileHandle; name: string }[] = [];
  for (const mark of marks) {
    for (const m of mark.media) {
      if (m.sourceType !== 'local-handle') continue;
      const rt = mediaRuntime[m.id];
      if (rt?.handle) {
        handles.push({ id: m.id, handle: toRaw(rt.handle), name: m.name });
      }
    }
  }
  return handles;
}

function clearMarks() {
  setPicking(false);
  handleActive.value = false;
  creating.value = false;
  expandedId.value = null;
  emit('editor-open', false);
  releaseAllMediaRuntime();
  marks.splice(0, marks.length);
  index.value = 0;
  resetDraft(false);
  syncHandle();
}

function restoreMarks(
  items: AnnotationMarkData[],
  handles?: Map<string, PickedFileHandle>,
  files?: Map<string, File>,
) {
  setPicking(false);
  handleActive.value = false;
  creating.value = false;
  expandedId.value = null;
  releaseAllMediaRuntime();
  marks.splice(0, marks.length);
  for (const item of items) {
    const media = sanitizeAnnotationMedia(item.media) ?? [];
    marks.push({
      id: item.id || `ann-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`,
      modelId: item.modelId,
      point: [...item.point] as XYZ,
      title: item.title ?? '',
      content: item.content ?? '',
      showTitle: item.showTitle !== false,
      showCoords: Boolean(item.showCoords),
      showContent: Boolean(item.showContent),
      showMedia: item.showMedia !== false,
      visible: item.visible !== false,
      color: item.color || DEFAULT_COLOR,
      media,
    });
    for (const m of media) {
      const h = m.sourceType === 'local-handle' ? handles?.get(m.id) : undefined;
      const f = m.sourceType === 'local-handle' ? files?.get(m.id) : undefined;
      void resolveMediaRuntime(m, h, f);
    }
  }
  index.value = 0;
  if (marks.length) {
    targetId.value = marks[0].modelId;
    if (!animation) updateScreen();
  }
  syncHandle();
}

defineExpose({ exportMarks, exportMediaHandles, restoreMarks, clearMarks });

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
  const maxDist = props.maxDist ?? DEFAULT_ANNOTATION_MAX_DIST;
  for (const mark of marks) {
    if (!mark.visible) {
      mark.screen = undefined;
      stopInlineVideoForMark(mark.id);
      continue;
    }
    const engine = props.engine();
    const world = props.models.find((m) => m.id === mark.modelId)?.visible && engine?.annotationPosition(mark.modelId, mark.point);
    const s = world && engine?.annotationScreen(world);
    const dist = world ? engine?.annotationDistance(world) : undefined;
    const opacity = computeAnnotationDistanceOpacity(dist, maxDist);
    if (!s || opacity <= 0) {
      mark.screen = undefined;
      stopInlineVideoForMark(mark.id);
    } else if (mark.screen?.x !== s.x || mark.screen?.y !== s.y || mark.screen?.opacity !== opacity) {
      mark.screen = { x: s.x, y: s.y, opacity };
    }
  }
  animation = requestAnimationFrame(updateScreen);
}

function selectMark(i: number) {
  setPicking(false);
  creating.value = false;
  index.value = i;
  handleActive.value = Boolean(marks[i]?.visible);
  emit('select');
}

function syncHandle() {
  const engine = props.engine();
  if (!engine) return;
  const mark = props.active && handleActive.value && !picking.value && !creating.value ? selected.value : undefined;
  const visible = mark && mark.visible && props.models.find((m) => m.id === mark.modelId)?.visible;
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
    () => selected.value?.id,
    () => selected.value?.visible,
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
  document.addEventListener(
    'visibilitychange',
    () => {
      if (document.visibilityState === 'visible') retryErroredHostMedia();
    },
    { signal: events.signal },
  );
  window.addEventListener('online', () => retryErroredHostMedia(), { signal: events.signal });
});

onUnmounted(() => {
  props.engine()?.setAnnotationHandle(undefined);
  setPicking(false);
  events.abort();
  cancelAnimationFrame(animation);
  releaseAllMediaRuntime();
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
    :style="{
      left: mark.screen?.x + 'px',
      top: mark.screen?.y + 'px',
      opacity: mark.screen?.opacity,
      '--mark-color': mark.color,
    }"
  >
    <svg v-if="hasCardContent(mark)" class="marker-leader" width="46" height="28" viewBox="0 -26 46 28" aria-hidden="true">
      <polyline points="0,0 26,-24 44,-24" fill="none" stroke="rgba(10,16,25,0.75)" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" />
      <polyline class="leader-stroke" points="0,0 26,-24 44,-24" fill="none" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
    <div v-if="hasCardContent(mark)" class="marker-card" :class="{ 'has-media': mark.showMedia && mark.media.length > 0 }">
      <div
        v-if="(mark.showTitle && mark.title.trim()) || mark.showCoords || (mark.showContent && mark.content.trim())"
        class="marker-card-text"
        role="button"
        tabindex="0"
        @click="selectMark(i)"
        @keydown.enter="selectMark(i)"
      >
        <div v-if="mark.showTitle && mark.title.trim()" class="marker-title">{{ mark.title }}</div>
        <div v-if="mark.showCoords" class="marker-coords">{{ formatMarkCoords(mark) }}</div>
        <div v-if="mark.showContent && mark.content.trim()" class="marker-content">{{ mark.content }}</div>
      </div>

      <div
        v-if="mark.showMedia && mark.media.length > 0"
        class="marker-media-box"
        @pointerdown.stop
        @wheel.stop
        @click.stop
      >
        <template v-for="currentMedia in [mark.media[getCardMediaIndex(mark)]]" :key="currentMedia.id">
          <div v-if="currentMedia.kind === 'image'" class="marker-media-frame">
            <div v-if="mediaRuntime[currentMedia.id]?.status === 'ready' && mediaRuntime[currentMedia.id]?.url" class="marker-media-visual">
              <img
                :src="mediaRuntime[currentMedia.id].url"
                :alt="currentMedia.name"
                loading="lazy"
                class="marker-media-img"
                title="点击放大查看"
                @click="openLightboxForMark(mark, getCardMediaIndex(mark))"
                @error="onMediaLoadError(currentMedia)"
              />
              <button
                type="button"
                class="marker-expand-btn"
                title="放大查看"
                @click="openLightboxForMark(mark, getCardMediaIndex(mark))"
              >
                ⤢ 放大
              </button>
            </div>
            <div v-else class="marker-media-state">
              <span v-if="mediaRuntime[currentMedia.id]?.status === 'loading'">加载图片中…</span>
              <template v-else-if="mediaRuntime[currentMedia.id]?.status === 'needs-permission'">
                <span>{{ currentMedia.sourceType === 'host-source' ? (mediaRuntime[currentMedia.id]?.error || '需授权本地目录') : `需授权读取：${currentMedia.name}` }}</span>
                <button type="button" class="media-mini-btn" @click="authorizeLocalMedia(currentMedia.id)">
                  {{ currentMedia.sourceType === 'host-source' ? '授权目录' : '授权读取' }}
                </button>
              </template>
              <template v-else>
                <span>{{ mediaRuntime[currentMedia.id]?.error || '图片暂不可用' }}</span>
                <button
                  v-if="currentMedia.sourceType === 'local-handle'"
                  type="button"
                  class="media-mini-btn"
                  @click="relinkLocalMedia(currentMedia)"
                >
                  重新定位
                </button>
                <div v-else class="media-state-actions">
                  <button
                    type="button"
                    class="media-mini-btn"
                    @click="retryMediaItem(currentMedia)"
                  >
                    重试
                  </button>
                  <button
                    v-if="currentMedia.sourceType === 'host-source' && canBindLocalDir"
                    type="button"
                    class="media-mini-btn"
                    title="选择本机数据根目录直接读取，无需依赖后端服务"
                    @click="bindHostRootDirectory(currentMedia)"
                  >
                    本地目录
                  </button>
                </div>
              </template>
            </div>
          </div>

          <div v-else class="marker-media-frame">
            <template v-if="mediaRuntime[currentMedia.id]?.status === 'ready' && mediaRuntime[currentMedia.id]?.url">
              <div v-if="activeInlineVideoKey === `${mark.id}:${currentMedia.id}`" class="marker-video-inline">
                <video
                  ref="inlineVideoRef"
                  :src="mediaRuntime[currentMedia.id].url"
                  :poster="mediaRuntime[currentMedia.id].posterUrl"
                  controls
                  autoplay
                  playsinline
                  preload="metadata"
                  @error="onMediaLoadError(currentMedia)"
                ></video>
                <div class="marker-overlay-actions">
                  <button
                    type="button"
                    class="marker-overlay-btn"
                    title="放大全屏播放"
                    @click="openLightboxForMark(mark, getCardMediaIndex(mark), true)"
                  >
                    ⤢ 放大
                  </button>
                  <button type="button" class="marker-overlay-btn" title="收起播放" @click="activeInlineVideoKey = null">收起</button>
                </div>
              </div>
              <div v-else class="marker-video-poster">
                <img
                  v-if="mediaRuntime[currentMedia.id]?.posterUrl"
                  :src="mediaRuntime[currentMedia.id].posterUrl"
                  :alt="currentMedia.name"
                  class="marker-media-img"
                />
                <video
                  v-else
                  :src="mediaRuntime[currentMedia.id].url + '#t=0.5'"
                  muted
                  playsinline
                  preload="metadata"
                  class="marker-media-img"
                ></video>
                <button
                  type="button"
                  class="marker-video-play-center"
                  aria-label="在场景小视口播放视频"
                  title="点击播放视频"
                  @click="toggleInlineVideo(mark, currentMedia)"
                >
                  <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">
                    <polygon points="4.5,2.5 13.5,8 4.5,13.5" fill="currentColor" />
                  </svg>
                </button>
                <button
                  type="button"
                  class="marker-expand-btn"
                  title="放大全屏播放"
                  @click="openLightboxForMark(mark, getCardMediaIndex(mark))"
                >
                  ⤢ 放大
                </button>
                <div class="marker-video-overlay-foot">
                  <span class="marker-video-name">{{ currentMedia.name }}</span>
                  <span v-if="formatVideoDuration(mediaRuntime[currentMedia.id]?.duration)" class="marker-video-duration">
                    {{ formatVideoDuration(mediaRuntime[currentMedia.id]?.duration) }}
                  </span>
                </div>
              </div>
            </template>
            <div v-else class="marker-media-state">
              <span v-if="mediaRuntime[currentMedia.id]?.status === 'loading'">加载视频中…</span>
              <template v-else-if="mediaRuntime[currentMedia.id]?.status === 'needs-permission'">
                <span>{{ currentMedia.sourceType === 'host-source' ? (mediaRuntime[currentMedia.id]?.error || '需授权本地目录') : `需授权读取：${currentMedia.name}` }}</span>
                <button type="button" class="media-mini-btn" @click="authorizeLocalMedia(currentMedia.id)">
                  {{ currentMedia.sourceType === 'host-source' ? '授权目录' : '授权读取' }}
                </button>
              </template>
              <template v-else>
                <span>{{ mediaRuntime[currentMedia.id]?.error || '视频暂不可用' }}</span>
                <button
                  v-if="currentMedia.sourceType === 'local-handle'"
                  type="button"
                  class="media-mini-btn"
                  @click="relinkLocalMedia(currentMedia)"
                >
                  重新定位
                </button>
                <div v-else class="media-state-actions">
                  <button
                    type="button"
                    class="media-mini-btn"
                    @click="retryMediaItem(currentMedia)"
                  >
                    重试
                  </button>
                  <button
                    v-if="currentMedia.sourceType === 'host-source' && canBindLocalDir"
                    type="button"
                    class="media-mini-btn"
                    title="选择本机数据根目录直接读取，无需依赖后端服务"
                    @click="bindHostRootDirectory(currentMedia)"
                  >
                    本地目录
                  </button>
                </div>
              </template>
            </div>
          </div>

          <div v-if="mark.media.length > 1" class="marker-media-pager">
            <button type="button" class="media-mini-btn" aria-label="上一项媒体" @click="stepCardMedia(mark, -1)">‹</button>
            <span>{{ getCardMediaIndex(mark) + 1 }} / {{ mark.media.length }}</span>
            <button type="button" class="media-mini-btn" aria-label="下一项媒体" @click="stepCardMedia(mark, 1)">›</button>
          </div>
        </template>
      </div>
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
  <Teleport v-if="active" :to="teleportTarget || '#annotation-manager-slot'">
    <div class="annotation-manager">
      <div class="ann-mgr-ctrl">
        <button class="ann-act primary" type="button" :disabled="!models.length" :aria-pressed="picking" @click="setPicking(!picking)">
          {{ picking ? '取消拾取' : '+ 拾取新建' }}
        </button>
        <button class="ann-act" type="button" :disabled="!models.length" :aria-pressed="creating" @click="creating ? finishEditForm() : startCreateByCoord()">
          {{ creating ? '取消新建' : '+ 坐标新建' }}
        </button>
      </div>
      <p v-if="picking" role="status" class="ann-status-tip">请单击高斯模型上要标注的位置。</p>

      <div class="ann-mgr-subhead">
        <span>已绘标注 ({{ marks.length }})</span>
        <div v-if="marks.length" class="ann-mgr-head-acts">
          <button type="button" @click="toggleAllVisible">{{ allVisible ? '全隐' : '全显' }}</button>
          <button type="button" @click="clearMarks">清空</button>
        </div>
      </div>

      <div v-if="!marks.length && !creating" class="ann-mgr-empty">
        {{ models.length ? '暂无标注，点击上方「+ 拾取新建」或「+ 坐标新建」添加' : '请先加载模型后再添加标注' }}
      </div>

      <div v-else-if="marks.length" class="ann-mgr-list">
        <div
          v-for="(m, i) in marks"
          :key="m.id"
          class="ann-mgr-row"
          :class="{
            active: !creating && selected?.id === m.id,
            editing: !creating && expandedId === m.id,
            hidden: !m.visible,
          }"
          @click="focusRowById(m.id)"
        >
          <button
            type="button"
            class="ann-eye"
            :aria-label="`${m.visible ? '隐藏' : '显示'}标注 ${m.title.trim() || '标注 ' + (i + 1)}`"
            :aria-pressed="m.visible"
            :title="m.visible ? '隐藏该标注' : '显示该标注'"
            @click.stop="setMarkVisible(m.id, !m.visible)"
          >
            {{ m.visible ? '●' : '○' }}
          </button>
          <span class="ann-dot" :style="{ background: m.color }">{{ i + 1 }}</span>
          <div class="ann-row-info">
            <span class="ann-row-name" :title="m.title.trim() || '标注 ' + (i + 1)">
              {{ m.title.trim() || '标注 ' + (i + 1) }}
            </span>
          </div>
          <div class="ann-row-acts">
            <button
              type="button"
              :class="{ active: !creating && expandedId === m.id }"
              :aria-expanded="!creating && expandedId === m.id"
              @click.stop="toggleEditById(m.id)"
            >
              {{ !creating && expandedId === m.id ? '完成' : '编辑' }}
            </button>
            <button type="button" aria-label="删除标注" title="删除标注" @click.stop="removeMarkById(m.id)">×</button>
          </div>
        </div>
      </div>
    </div>
  </Teleport>

  <Teleport v-if="editorOpen && showEditor" :to="editorTarget || '#annotation-editor-slot'">
    <div class="annotation-form">
      <div class="ann-editor-head">
        <strong>{{ creating ? '新建标注' : `编辑：${editing?.title.trim() || '标注 ' + (marks.findIndex((x) => x.id === editing?.id) + 1)}` }}</strong>
        <button type="button" class="media-mini-btn" @click="finishEditForm">完成</button>
      </div>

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
            <label><input v-model="formShowMedia" type="checkbox" />媒体</label>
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

        <div class="media-section">
          <div class="media-header">
            <span class="option-label">附加媒体（{{ formMedia.length }}）</span>
          </div>
          <div class="media-add-actions">
            <button type="button" class="media-add-btn" @click="attachLocalMedia('image')">附加图片</button>
            <button type="button" class="media-add-btn" @click="attachLocalMedia('video')">附加视频</button>
            <button type="button" class="media-add-btn" @click="hostPickerOpen = true">本地目录</button>
          </div>

          <div v-if="formMedia.length" class="media-list">
            <div v-for="(item, idx) in formMedia" :key="item.id" class="media-item">
              <div class="media-thumb" @click="openLightboxForForm(idx)">
                <img
                  v-if="item.kind === 'image' && mediaRuntime[item.id]?.url"
                  :src="mediaRuntime[item.id].url"
                  :alt="item.name"
                />
                <template v-else-if="item.kind === 'video' && mediaRuntime[item.id]?.posterUrl">
                  <img :src="mediaRuntime[item.id].posterUrl" :alt="item.name" />
                  <span class="media-thumb-play">▶</span>
                </template>
                <span v-else>{{ item.kind === 'video' ? '▶' : '🖼' }}</span>
              </div>
              <div class="media-info">
                <strong :title="item.name">{{ item.name }}</strong>
                <small>
                  {{ item.kind === 'video' ? '视频' : '图片' }} · {{ sourceTypeLabel(item.sourceType) }}
                  <template v-if="mediaRuntime[item.id]?.status === 'needs-permission'"> · 需授权</template>
                  <template v-else-if="mediaRuntime[item.id]?.status === 'missing'"> · 未定位</template>
                  <template v-else-if="mediaRuntime[item.id]?.status === 'error'"> · 加载失败</template>
                </small>
              </div>
              <div class="media-item-ops">
                <button
                  v-if="mediaRuntime[item.id]?.status === 'needs-permission'"
                  type="button"
                  class="media-mini-btn"
                  @click="authorizeLocalMedia(item.id)"
                >
                  授权
                </button>
                <button
                  v-else-if="item.sourceType === 'local-handle' && mediaRuntime[item.id]?.status === 'missing'"
                  type="button"
                  class="media-mini-btn"
                  @click="relinkLocalMedia(item)"
                >
                  定位
                </button>
                <template v-else-if="(item.sourceType === 'host-source' || item.sourceType === 'url') && mediaRuntime[item.id]?.status === 'error'">
                  <button
                    type="button"
                    class="media-mini-btn"
                    @click="retryMediaItem(item)"
                  >
                    重试
                  </button>
                  <button
                    v-if="item.sourceType === 'host-source' && canBindLocalDir"
                    type="button"
                    class="media-mini-btn"
                    title="选择本机数据根目录直接读取"
                    @click="bindHostRootDirectory(item)"
                  >
                    目录
                  </button>
                </template>
                <button v-else type="button" class="media-mini-btn" @click="openLightboxForForm(idx)">预览</button>
                <button type="button" class="media-mini-btn danger" title="移除附件" @click="removeMediaItem(idx)">删</button>
              </div>
            </div>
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

  <HostSourcePickerModal
    :open="hostPickerOpen"
    title="从本地目录选择标注图片 / 视频"
    :ext="HOST_MEDIA_EXT_FILTER"
    @close="hostPickerOpen = false"
    @confirm="handleHostFilesPicked"
  />

  <AnnotationMediaLightbox
    :open="lightbox.open"
    :title="lightbox.fromDraft ? draft.title : lightboxMark?.title"
    :coords="lightboxMark ? formatMarkCoords(lightboxMark) : undefined"
    :content="lightbox.fromDraft ? draft.content : lightboxMark?.content"
    :entries="lightboxEntries"
    :index="lightbox.index"
    :initial-time="lightbox.initialTime"
    @update:index="lightbox.index = $event"
    @authorize="authorizeLocalMedia"
    @close="lightbox.open = false"
  />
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
  width: max-content;
  max-width: 260px;
  padding: 5px 9px;
  border-radius: 5px;
  background: rgba(15, 23, 36, 0.9);
  border: 1px solid rgba(148, 163, 184, 0.38);
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.52);
  color: #f1f5f9;
  display: grid;
  gap: 5px;
  text-align: left;
  backdrop-filter: blur(6px);
}
.marker-card.has-media {
  width: 268px;
  max-width: 280px;
  padding: 6px;
  gap: 6px;
}
.marker-card-text {
  cursor: pointer;
  display: grid;
  gap: 2px;
}
.marker-card.has-media .marker-card-text {
  padding: 6px 8px;
  border-radius: 4px;
  background: linear-gradient(135deg, rgba(25, 45, 70, 0.95), rgba(18, 33, 52, 0.92));
  border: 1px solid rgba(125, 211, 252, 0.22);
}
.marker-card.has-media .marker-card-text:hover {
  background: linear-gradient(135deg, rgba(30, 54, 84, 0.96), rgba(22, 40, 64, 0.94));
  border-color: rgba(101, 238, 255, 0.42);
}
.marker-media-box {
  display: grid;
  gap: 4px;
}
.marker-media-frame {
  border-radius: 4px;
  overflow: hidden;
  background: #070b12;
  border: 1px solid rgba(148, 163, 184, 0.22);
}
.marker-media-visual {
  position: relative;
  width: 100%;
  height: 144px;
  background: #070b12;
}
.marker-media-img {
  display: block;
  width: 100%;
  height: 144px;
  object-fit: cover;
  cursor: zoom-in;
}
.marker-video-poster {
  position: relative;
  width: 100%;
  height: 144px;
  background: linear-gradient(160deg, rgba(14, 116, 144, 0.28), rgba(7, 11, 18, 0.96));
  overflow: hidden;
}
.marker-video-poster .marker-media-img {
  cursor: default;
}
.marker-video-play-center {
  position: absolute;
  left: 50%;
  top: 50%;
  transform: translate(-50%, -50%);
  width: 44px;
  height: 44px;
  padding: 0;
  border-radius: 50%;
  border: 2px solid rgba(255, 255, 255, 0.9);
  background: rgba(5, 120, 148, 0.78);
  color: #ffffff;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.55);
  transition: transform 0.14s ease, background 0.14s ease;
}
.marker-video-play-center svg {
  display: block;
}
.marker-video-play-center:hover {
  transform: translate(-50%, -50%) scale(1.08);
  background: rgba(8, 145, 178, 0.95);
}
.marker-expand-btn {
  position: absolute;
  top: 6px;
  right: 6px;
  background: rgba(10, 16, 28, 0.74);
  border: 1px solid rgba(148, 163, 184, 0.42);
  color: #f1f5f9;
  border-radius: 4px;
  padding: 2px 7px;
  font-size: 11px;
  line-height: 1.4;
  cursor: pointer;
  backdrop-filter: blur(4px);
}
.marker-expand-btn:hover {
  border-color: #65eeff;
  background: rgba(5, 120, 148, 0.85);
  color: #ffffff;
}
.marker-overlay-actions {
  position: absolute;
  top: 6px;
  right: 6px;
  z-index: 2;
  display: flex;
  align-items: center;
  gap: 4px;
}
.marker-overlay-btn {
  background: rgba(10, 16, 28, 0.74) !important;
  border: 1px solid rgba(148, 163, 184, 0.42) !important;
  color: #f1f5f9 !important;
  border-radius: 4px !important;
  padding: 2px 7px !important;
  font-size: 11px !important;
  line-height: 1.4 !important;
  min-height: 22px !important;
  cursor: pointer;
  backdrop-filter: blur(4px);
}
.marker-overlay-btn:hover {
  border-color: #65eeff !important;
  background: rgba(5, 120, 148, 0.85) !important;
  color: #ffffff !important;
}
.marker-video-overlay-foot {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 14px 7px 5px;
  background: linear-gradient(to top, rgba(6, 10, 18, 0.88), rgba(6, 10, 18, 0));
  pointer-events: none;
}
.marker-video-duration {
  flex-shrink: 0;
  font-size: 10px;
  color: #e2e8f0;
  background: rgba(15, 23, 36, 0.82);
  border-radius: 3px;
  padding: 1px 5px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
}
.marker-video-inline {
  position: relative;
  width: 100%;
  height: 144px;
  background: #000;
}
.marker-video-inline video {
  display: block;
  width: 100%;
  height: 144px;
  background: #000;
}
.marker-video-bar {
  width: 100%;
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 4px 6px;
  box-sizing: border-box;
  background: rgba(10, 16, 28, 0.85);
}
.marker-video-name {
  flex: 1;
  min-width: 0;
  font-size: 11px;
  color: #cbd5e1;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.marker-media-state {
  padding: 10px 8px;
  display: grid;
  gap: 6px;
  justify-items: center;
  text-align: center;
  font-size: 11px;
  color: #cbd5e1;
}
.media-state-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 6px;
}
.marker-media-pager {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 11px;
  color: #94a3b8;
}
.media-mini-btn {
  background: rgba(30, 41, 59, 0.9) !important;
  border: 1px solid rgba(148, 163, 184, 0.35) !important;
  color: #e2e8f0 !important;
  border-radius: 4px !important;
  padding: 2px 7px !important;
  font-size: 11px !important;
  line-height: 1.4 !important;
  min-height: 22px !important;
  cursor: pointer;
}
.media-mini-btn:hover {
  border-color: #65eeff !important;
  color: #ffffff !important;
}
.media-mini-btn.danger {
  background: rgba(220, 38, 38, 0.14) !important;
  border-color: rgba(248, 113, 113, 0.4) !important;
  color: #fca5a5 !important;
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
.media-section {
  display: grid;
  gap: 7px;
  padding-top: 8px;
  border-top: 1px solid var(--line);
}
.media-add-actions {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 6px;
}
.media-add-btn {
  background: rgba(30, 41, 59, 0.78) !important;
  border: 1px solid rgba(148, 163, 184, 0.35) !important;
  color: #e2e8f0 !important;
  border-radius: 4px !important;
  padding: 5px 4px !important;
  font-size: 12px !important;
  min-height: 28px !important;
  white-space: nowrap;
  cursor: pointer;
}
.media-add-btn:hover {
  border-color: #65eeff !important;
  background: rgba(14, 116, 144, 0.35) !important;
  color: #ffffff !important;
}
.media-list {
  display: grid;
  gap: 5px;
}
.media-item {
  display: grid;
  grid-template-columns: 36px minmax(0, 1fr) auto;
  gap: 7px;
  align-items: center;
  padding: 4px 6px;
  border-radius: 5px;
  background: rgba(15, 23, 36, 0.78);
  border: 1px solid rgba(148, 163, 184, 0.22);
}
.media-thumb {
  position: relative;
  width: 36px;
  height: 30px;
  border-radius: 4px;
  overflow: hidden;
  background: #070b12;
  display: grid;
  place-items: center;
  cursor: pointer;
  font-size: 13px;
  color: #7dd3fc;
}
.media-thumb-play {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  background: rgba(7, 11, 18, 0.35);
  color: #ffffff;
  font-size: 11px;
}
.media-thumb img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.media-info {
  min-width: 0;
  display: grid;
  gap: 1px;
}
.media-info strong {
  font-size: 12px;
  font-weight: 500;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.media-info small {
  font-size: 11px;
  color: var(--muted);
}
.media-item-ops {
  display: flex;
  gap: 4px;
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
.annotation-manager {
  display: flex;
  flex-direction: column;
  gap: 8px;
  min-height: 0;
}
.ann-mgr-ctrl {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 6px;
}
.ann-act {
  background: rgba(30, 41, 59, 0.82);
  border: 1px solid rgba(148, 163, 184, 0.32);
  color: #e2e8f0;
  border-radius: 5px;
  padding: 5px 8px;
  font-size: 12px;
  cursor: pointer;
}
.ann-act.primary {
  background: rgba(5, 120, 148, 0.55);
  border-color: rgba(56, 189, 248, 0.5);
  color: #ffffff;
}
.ann-act[aria-pressed='true'],
.ann-act:hover:not(:disabled) {
  border-color: #65eeff;
  color: #ffffff;
}
.ann-act:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.ann-status-tip {
  margin: 0;
  font-size: 12px;
  color: #7dd3fc;
}
.ann-mgr-subhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: #94a3b8;
}
.ann-mgr-head-acts {
  display: flex;
  align-items: center;
  gap: 4px;
}
.ann-mgr-head-acts button {
  background: rgba(30, 41, 59, 0.78);
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 4px;
  color: #cbd5e1;
  font-size: 11px;
  padding: 2px 7px;
  cursor: pointer;
}
.ann-mgr-head-acts button:hover {
  border-color: #65eeff;
  color: #ffffff;
}
.ann-mgr-empty {
  padding: 12px 8px;
  border-radius: 5px;
  background: rgba(15, 23, 36, 0.55);
  border: 1px dashed rgba(148, 163, 184, 0.24);
  font-size: 12px;
  color: #94a3b8;
  text-align: center;
}
.ann-mgr-list {
  display: grid;
  gap: 5px;
  max-height: 220px;
  overflow-y: auto;
  padding-right: 2px;
}
.ann-mgr-row {
  display: grid;
  grid-template-columns: auto auto minmax(0, 1fr) auto;
  align-items: center;
  gap: 6px;
  padding: 5px 7px;
  border-radius: 5px;
  background: rgba(20, 30, 46, 0.78);
  border: 1px solid rgba(148, 163, 184, 0.2);
  cursor: pointer;
}
.ann-mgr-row:hover {
  border-color: rgba(101, 238, 255, 0.35);
}
.ann-mgr-row.active {
  border-color: rgba(101, 238, 255, 0.55);
  background: rgba(14, 116, 144, 0.22);
}
.ann-mgr-row.editing {
  border-color: #65eeff;
  box-shadow: 0 0 0 1px rgba(101, 238, 255, 0.25);
}
.ann-mgr-row.hidden {
  opacity: 0.55;
}
.ann-eye {
  background: transparent;
  border: none;
  color: #7dd3fc;
  font-size: 12px;
  padding: 0 2px;
  cursor: pointer;
}
.ann-dot {
  min-width: 18px;
  height: 18px;
  padding: 0 4px;
  border-radius: 999px;
  color: #ffffff;
  font-size: 11px;
  font-weight: 600;
  display: grid;
  place-items: center;
}
.ann-row-info {
  min-width: 0;
  display: grid;
  gap: 1px;
}
.ann-row-name {
  font-size: 12px;
  font-weight: 500;
  color: #f1f5f9;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ann-row-acts {
  display: flex;
  align-items: center;
  gap: 4px;
}
.ann-row-acts button {
  background: rgba(30, 41, 59, 0.86);
  border: 1px solid rgba(148, 163, 184, 0.28);
  border-radius: 4px;
  color: #e2e8f0;
  font-size: 11px;
  padding: 2px 6px;
  cursor: pointer;
}
.ann-row-acts button.active,
.ann-row-acts button:hover {
  border-color: #65eeff;
  color: #ffffff;
}
.ann-editor-drawer {
  padding-top: 8px;
  border-top: 1px solid rgba(148, 163, 184, 0.24);
}
.ann-editor-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-size: 12px;
  color: #e2e8f0;
}
.ann-editor-head strong {
  min-width: 0;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.annotation-form .field {
  display: grid;
  grid-template-columns: 62px minmax(0, 1fr);
  gap: 6px;
  align-items: center;
  font-size: 12px;
  color: #cbd5e1;
}
.annotation-form input,
.annotation-form select {
  width: 100%;
  box-sizing: border-box;
  padding: 4px 7px;
  border-radius: 4px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: #0d1420;
  color: #f1f5f9;
  font-size: 12px;
}
.annotation-form .apply-origin,
.annotation-form .cancel-origin {
  padding: 5px 10px;
  border-radius: 4px;
  font-size: 12px;
  cursor: pointer;
}
.annotation-form .apply-origin {
  background: rgba(5, 120, 148, 0.65);
  border: 1px solid rgba(56, 189, 248, 0.5);
  color: #ffffff;
}
.annotation-form .cancel-origin {
  background: rgba(30, 41, 59, 0.78);
  border: 1px solid rgba(148, 163, 184, 0.32);
  color: #cbd5e1;
}
</style>
