import type { TransformParameters } from '../../coordinate-math';
import type { PickedDirectoryHandle, PickedFileHandle, PickedHandle } from '../../shared/directory-selection';
import type { GeoOrigin } from '../viewer/viewer-origin';
import type { ViewerSection } from '../viewer/viewer-sections';
import type { VectorData } from '../viewer/vector-data';
import type {
  CoordDisplayFormat,
  CoordLabelMode,
  GaussianProjectionMode,
  LabelLeaderMode,
  TowerLabelStyle,
  TowerOverride,
} from '../viewer/vector-projection';

export interface SavedLayerRecord {
  layerId?: string;
  kind: 'gim' | 'file' | 'directory';
  name: string;
  fileName: string;
  format?: string;
  visible: boolean;
  environmentVisible?: boolean;
  transform: TransformParameters;
  baseline?: TransformParameters;
  origin?: GeoOrigin;
  projected?: boolean;
  heightDatum?: string;
  gimAzimuth?: number;
  gimHiddenIds?: number[];
  gimLoadedIfcs?: string[];
  pointPixels?: number;
  sections: ViewerSection[];
  /** Persisted in IndexedDB only; omitted when exporting portable JSON files. */
  handle?: PickedHandle;
}

export interface SavedSceneSettings {
  gaussianToneMapping?: boolean | 'none' | 'agx' | 'neutral' | 'aces' | 'filmic';
  exposure?: number;
  gaussianAntiAlias?: 'on' | 'auto' | 'off';
  gaussianAntiAliasFilterSize?: number;
  alphaClipForward?: number;
  viewerBackground?: 'navy' | 'black' | 'charcoal' | 'light';
  contrast?: number;
  saturation?: number;
  highlights?: number;
  shadows?: number;
  sharpness?: number;
  cameraFov?: number;
  shUpdateAngle?: number;
  minPixelSize?: number;
  highPrecisionBuffer?: boolean;
  radialSorting?: boolean;
  nativeResolution?: boolean;
  renderQuality?: 'eco' | 'performance' | 'standard' | 'high' | 'fine' | 'super' | 'ultra';
  showGrid?: boolean;
  showAxes?: boolean;
  projection?: 'perspective' | 'ortho';
  labelMaxDist?: number;
}

export interface SavedSceneMapState {
  visible: boolean;
  imagery: boolean;
  labels: boolean;
  dem: boolean;
  lng?: number;
  lat?: number;
  altitude?: number;
}

export type AnnotationMediaKind = 'image' | 'video';
export type AnnotationMediaSourceType = 'url' | 'host-source' | 'local-handle';

export interface SavedAnnotationMedia {
  id: string;
  kind: AnnotationMediaKind;
  sourceType: AnnotationMediaSourceType;
  name: string;
  mimeType?: string;
  url?: string;
  rootId?: string;
  relativePath?: string;
}

export interface SavedAnnotationRecord {
  id: string;
  layerId?: string;
  layerIndex: number;
  layerName?: string;
  point: [number, number, number];
  title: string;
  content: string;
  showTitle: boolean;
  showCoords: boolean;
  showContent: boolean;
  showMedia?: boolean;
  visible?: boolean;
  color?: string;
  media?: SavedAnnotationMedia[];
}

export interface SavedVectorRecord {
  name: string;
  format: string;
  crs: string;
  visible: boolean;
  overlay: boolean;
  projectToGaussian: boolean;
  projectionMode: GaussianProjectionMode;
  coordLabelMode: CoordLabelMode;
  coordFormat: CoordDisplayFormat;
  sideLabel: boolean;
  sideLabelOffset: number;
  labelLeaderMode?: LabelLeaderMode;
  poleHeight?: number;
  showLineLabels: boolean;
  showTowerFrames?: boolean;
  showFrameCorners?: boolean;
  showOuterAuxPoints?: boolean;
  heightOffset?: number;
  clampFrameToSlope?: boolean;
  elevationFileName?: string;
  elevationSummary?: string;
  towerOverrides?: Record<string, TowerOverride>;
  data: VectorData;
}

const TOWER_LABEL_STYLES = new Set<TowerLabelStyle>(['inherit', 'side', 'pole', 'above', 'hidden']);

export function sanitizeTowerOverrides(raw: unknown): Record<string, TowerOverride> | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const result: Record<string, TowerOverride> = {};
  for (const [key, val] of Object.entries(raw as Record<string, unknown>)) {
    const id = key.trim();
    if (!id || !val || typeof val !== 'object' || Array.isArray(val)) continue;
    const item = val as Record<string, unknown>;
    const cleaned: TowerOverride = {};
    if (typeof item.visible === 'boolean') cleaned.visible = item.visible;
    if (typeof item.labelStyle === 'string' && TOWER_LABEL_STYLES.has(item.labelStyle as TowerLabelStyle)) {
      cleaned.labelStyle = item.labelStyle as TowerLabelStyle;
    }
    if (typeof item.labelOffset === 'number' && Number.isFinite(item.labelOffset) && item.labelOffset > 0) {
      cleaned.labelOffset = item.labelOffset;
    }
    if (typeof item.showFrameVertices === 'boolean') cleaned.showFrameVertices = item.showFrameVertices;
    if (Object.keys(cleaned).length > 0) result[id] = cleaned;
  }
  return Object.keys(result).length > 0 ? result : undefined;
}

export interface SavedSceneRecord {
  schemaVersion: 1;
  id: string;
  name: string;
  savedAt: number;
  base?: GeoOrigin;
  settings?: SavedSceneSettings;
  map?: SavedSceneMapState;
  sceneSections: ViewerSection[];
  layers: SavedLayerRecord[];
  vectors?: SavedVectorRecord[];
  annotations?: SavedAnnotationRecord[];
}

export function sanitizeVectorDataForSave(data: VectorData): VectorData {
  return {
    name: data.name,
    crs: data.crs,
    format: data.format,
    features: data.features.map((f) => ({
      name: f.name,
      attributes: { ...f.attributes },
      shapes: f.shapes.map((s) => ({
        kind: s.kind,
        rings: s.rings.map((r) => r.map((p) => [p[0], p[1], p[2]] as [number, number, number])),
        mode: s.mode,
        color: s.color,
        fill: s.fill,
        iconScale: s.iconScale,
        label: s.label ? { ...s.label } : undefined,
      })),
    })),
  };
}

const DB_NAME = 'gim-viewer-scenes-v1';
const DB_VERSION = 3;
const STORE_NAME = 'scenes';
const MEDIA_HANDLE_STORE = 'annotation_media_handles';
const HOST_ROOT_HANDLE_STORE = 'host_root_handles';
const MAX_SAVED_SCENES = 100;

interface StoredMediaHandleRecord {
  id: string;
  name?: string;
  handle: PickedFileHandle;
  updatedAt: number;
}

interface StoredHostRootHandleRecord {
  rootId: string;
  name?: string;
  handle: PickedDirectoryHandle;
  updatedAt: number;
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains(MEDIA_HANDLE_STORE)) {
        db.createObjectStore(MEDIA_HANDLE_STORE, { keyPath: 'id' });
      }
      if (!db.objectStoreNames.contains(HOST_ROOT_HANDLE_STORE)) {
        db.createObjectStore(HOST_ROOT_HANDLE_STORE, { keyPath: 'rootId' });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error('无法打开本地场景数据库'));
  });
}

export function isValidAnnotationMediaUrl(raw: string): boolean {
  const trimmed = raw.trim();
  if (!trimmed) return false;
  if (trimmed.startsWith('//')) return false;
  if (trimmed.startsWith('/')) return !/[\r\n\0]/.test(trimmed);
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
    if (parsed.username || parsed.password) return false;
    return true;
  } catch {
    return false;
  }
}

export function sanitizeAnnotationMedia(media?: SavedAnnotationMedia[]): SavedAnnotationMedia[] | undefined {
  if (!Array.isArray(media) || !media.length) return undefined;
  const cleaned: SavedAnnotationMedia[] = [];
  for (let i = 0; i < media.length; i++) {
    const item = media[i];
    if (!item || typeof item !== 'object') continue;
    const kind: AnnotationMediaKind = item.kind === 'video' ? 'video' : 'image';
    const id = typeof item.id === 'string' && item.id.trim() ? item.id.trim() : `med-${i + 1}`;
    const name = typeof item.name === 'string' && item.name.trim() ? item.name.trim() : kind === 'video' ? '视频' : '图片';
    const mimeType = typeof item.mimeType === 'string' && item.mimeType.trim() ? item.mimeType.trim() : undefined;
    if (item.sourceType === 'url') {
      const url = typeof item.url === 'string' ? item.url.trim() : '';
      if (!isValidAnnotationMediaUrl(url)) continue;
      cleaned.push({ id, kind, sourceType: 'url', name, mimeType, url });
    } else if (item.sourceType === 'host-source') {
      const rootId = typeof item.rootId === 'string' ? item.rootId.trim() : '';
      const relativePath = typeof item.relativePath === 'string' ? item.relativePath.trim() : '';
      if (!rootId || !relativePath) continue;
      cleaned.push({ id, kind, sourceType: 'host-source', name, mimeType, rootId, relativePath });
    } else if (item.sourceType === 'local-handle') {
      cleaned.push({ id, kind, sourceType: 'local-handle', name, mimeType });
    }
  }
  return cleaned.length ? cleaned : undefined;
}

export async function saveAnnotationMediaHandles(
  entries: { id: string; handle: PickedFileHandle; name?: string }[],
): Promise<void> {
  if (!entries.length) return;
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(MEDIA_HANDLE_STORE, 'readwrite');
    const store = tx.objectStore(MEDIA_HANDLE_STORE);
    const now = Date.now();
    for (const entry of entries) {
      if (!entry.id || !entry.handle) continue;
      const rec: StoredMediaHandleRecord = {
        id: entry.id,
        name: entry.name,
        handle: entry.handle,
        updatedAt: now,
      };
      store.put(rec);
    }
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('保存标注媒体文件句柄失败'));
  });
}

export async function getAnnotationMediaHandles(
  queries: (string | { id: string; name?: string })[],
): Promise<Map<string, PickedFileHandle>> {
  const result = new Map<string, PickedFileHandle>();
  if (!queries.length) return result;
  const normalized = queries
    .map((q) => (typeof q === 'string' ? { id: q } : q))
    .filter((q) => Boolean(q.id));
  if (!normalized.length) return result;
  try {
    const db = await openDb();
    const missingWithNames: { id: string; nameKey: string }[] = [];
    await new Promise<void>((resolve) => {
      const tx = db.transaction(MEDIA_HANDLE_STORE, 'readonly');
      const store = tx.objectStore(MEDIA_HANDLE_STORE);
      for (const q of normalized) {
        const req = store.get(q.id);
        req.onsuccess = () => {
          const rec = req.result as StoredMediaHandleRecord | undefined;
          if (rec?.handle) {
            result.set(q.id, rec.handle);
          } else if (q.name?.trim()) {
            missingWithNames.push({ id: q.id, nameKey: q.name.trim().toLowerCase() });
          }
        };
      }
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
    if (missingWithNames.length) {
      const allRecs = await new Promise<StoredMediaHandleRecord[]>((resolve) => {
        const tx = db.transaction(MEDIA_HANDLE_STORE, 'readonly');
        const req = tx.objectStore(MEDIA_HANDLE_STORE).getAll();
        req.onsuccess = () => resolve((req.result as StoredMediaHandleRecord[]) ?? []);
        req.onerror = () => resolve([]);
      });
      const byName = new Map<string, StoredMediaHandleRecord>();
      for (const rec of allRecs) {
        if (!rec?.handle || !rec.name?.trim()) continue;
        const key = rec.name.trim().toLowerCase();
        const prev = byName.get(key);
        if (!prev || (rec.updatedAt ?? 0) > (prev.updatedAt ?? 0)) {
          byName.set(key, rec);
        }
      }
      for (const miss of missingWithNames) {
        const matched = byName.get(miss.nameKey);
        if (matched?.handle) result.set(miss.id, matched.handle);
      }
    }
  } catch {
    // IndexedDB unavailable
  }
  return result;
}

export async function saveHostRootDirectoryHandle(
  rootId: string,
  handle: PickedDirectoryHandle,
): Promise<void> {
  const key = rootId.trim();
  if (!key) return;
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(HOST_ROOT_HANDLE_STORE, 'readwrite');
    const rec: StoredHostRootHandleRecord = {
      rootId: key,
      name: handle.name,
      handle,
      updatedAt: Date.now(),
    };
    tx.objectStore(HOST_ROOT_HANDLE_STORE).put(rec);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('保存本地目录句柄失败'));
  });
}

export async function getHostRootDirectoryHandle(
  rootId: string,
): Promise<PickedDirectoryHandle | undefined> {
  const key = rootId.trim();
  if (!key) return undefined;
  try {
    const db = await openDb();
    return await new Promise<PickedDirectoryHandle | undefined>((resolve) => {
      const tx = db.transaction(HOST_ROOT_HANDLE_STORE, 'readonly');
      const req = tx.objectStore(HOST_ROOT_HANDLE_STORE).get(key);
      req.onsuccess = () => {
        const rec = req.result as StoredHostRootHandleRecord | undefined;
        resolve(rec?.handle);
      };
      req.onerror = () => resolve(undefined);
    });
  } catch {
    return undefined;
  }
}

export async function pruneOrphanAnnotationMediaHandles(): Promise<void> {
  try {
    const scenes = await listSavedScenes();
    const referenced = new Set<string>();
    for (const s of scenes) {
      for (const ann of s.annotations ?? []) {
        for (const m of ann.media ?? []) {
          if (m.sourceType === 'local-handle' && m.id) referenced.add(m.id);
        }
      }
    }
    const db = await openDb();
    const allKeys = await new Promise<string[]>((resolve) => {
      const tx = db.transaction(MEDIA_HANDLE_STORE, 'readonly');
      const req = tx.objectStore(MEDIA_HANDLE_STORE).getAllKeys();
      req.onsuccess = () => resolve((req.result as string[]) ?? []);
      req.onerror = () => resolve([]);
    });
    const orphans = allKeys.filter((k) => !referenced.has(k));
    if (!orphans.length) return;
    await new Promise<void>((resolve) => {
      const tx = db.transaction(MEDIA_HANDLE_STORE, 'readwrite');
      const store = tx.objectStore(MEDIA_HANDLE_STORE);
      for (const key of orphans) store.delete(key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => resolve();
    });
  } catch {
    // Ignore cleanup failure
  }
}

export async function listSavedScenes(): Promise<SavedSceneRecord[]> {
  try {
    const db = await openDb();
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, 'readonly');
      const req = tx.objectStore(STORE_NAME).getAll();
      req.onsuccess = () => {
        const items = (req.result as SavedSceneRecord[]).slice().sort((a, b) => b.savedAt - a.savedAt);
        resolve(items);
      };
      req.onerror = () => reject(req.error ?? new Error('读取最近场景失败'));
    });
  } catch {
    return [];
  }
}

export async function saveSceneRecord(record: SavedSceneRecord): Promise<SavedSceneRecord[]> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, 'readwrite');
    tx.objectStore(STORE_NAME).put(record);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('保存场景失败'));
  });
  const all = await listSavedScenes();
  if (all.length > MAX_SAVED_SCENES) {
    const stale = all.slice(MAX_SAVED_SCENES);
    const pruneTx = db.transaction(STORE_NAME, 'readwrite');
    for (const item of stale) pruneTx.objectStore(STORE_NAME).delete(item.id);
    await new Promise<void>((resolve) => {
      pruneTx.oncomplete = () => resolve();
      pruneTx.onerror = () => resolve();
    });
    void pruneOrphanAnnotationMediaHandles();
    return all.slice(0, MAX_SAVED_SCENES);
  }
  return all;
}

export async function deleteSceneRecord(id: string): Promise<SavedSceneRecord[]> {
  const db = await openDb();
  await new Promise<void>((resolve, reject) => {
    const tx = db.transaction(STORE_NAME, 'readwrite');
    tx.objectStore(STORE_NAME).delete(id);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error ?? new Error('删除场景失败'));
  });
  void pruneOrphanAnnotationMediaHandles();
  return listSavedScenes();
}

export function serializeSceneConfig(record: SavedSceneRecord): string {
  const portable: SavedSceneRecord = {
    schemaVersion: 1,
    id: record.id,
    name: record.name,
    savedAt: record.savedAt,
    base: record.base,
    settings: record.settings,
    map: record.map,
    sceneSections: record.sceneSections,
    layers: record.layers.map(({ handle: _handle, ...rest }) => rest),
    vectors: record.vectors?.length
      ? record.vectors.map((v) => {
          const towerOverrides = sanitizeTowerOverrides(v.towerOverrides);
          const { towerOverrides: _origOverrides, ...rest } = v;
          return {
            ...rest,
            ...(towerOverrides ? { towerOverrides } : {}),
            data: sanitizeVectorDataForSave(v.data),
          };
        })
      : undefined,
    annotations: record.annotations?.length
      ? record.annotations.map((a) => {
          const media = sanitizeAnnotationMedia(a.media);
          return {
            id: a.id,
            ...(a.layerId ? { layerId: a.layerId } : {}),
            layerIndex: a.layerIndex,
            ...(a.layerName ? { layerName: a.layerName } : {}),
            point: [...a.point] as [number, number, number],
            title: a.title,
            content: a.content,
            showTitle: a.showTitle,
            showCoords: a.showCoords,
            showContent: a.showContent,
            ...(a.showMedia !== undefined ? { showMedia: a.showMedia } : {}),
            ...(typeof a.visible === 'boolean' ? { visible: a.visible } : {}),
            ...(a.color ? { color: a.color } : {}),
            ...(media ? { media } : {}),
          };
        })
      : undefined,
  };
  return JSON.stringify(portable, null, 2);
}

export function downloadSceneConfig(record: SavedSceneRecord, extension = '.scene.json') {
  const json = serializeSceneConfig(record);
  const blob = new Blob([json], { type: 'application/json;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  const safeName = (record.name || 'scene').replace(/[\\/:*?"<>|]+/g, '_').trim() || 'scene';
  a.href = url;
  a.download = safeName.endsWith(extension) || safeName.endsWith('.json') ? safeName : `${safeName}${extension}`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function isVec3(v: unknown): v is [number, number, number] {
  return Array.isArray(v) && v.length === 3 && v.every((n) => typeof n === 'number' && Number.isFinite(n));
}

function isTransform(v: unknown): v is TransformParameters {
  if (!v || typeof v !== 'object') return false;
  const t = v as Record<string, unknown>;
  return isVec3(t.translation) && isVec3(t.rotation_degrees) && isVec3(t.scale) && !t.scale.includes(0);
}

function isOrigin(v: unknown): v is GeoOrigin {
  if (!v || typeof v !== 'object') return false;
  const o = v as Record<string, unknown>;
  return typeof o.epsg === 'number' && Number.isInteger(o.epsg) && o.epsg > 0 && isVec3(o.offset);
}

export function parseSceneConfig(raw: string): SavedSceneRecord {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    throw new Error('场景配置文件不是有效的 JSON 格式');
  }
  if (!parsed || typeof parsed !== 'object') throw new Error('场景配置文件格式无效');
  const obj = parsed as Record<string, unknown>;
  const rawLayers = Array.isArray(obj.layers) ? obj.layers : [];
  const rawVectors = Array.isArray(obj.vectors) ? obj.vectors : [];
  if (!rawLayers.length && !rawVectors.length) throw new Error('场景配置中不包含任何模型或矢量图层');
  const layers: SavedLayerRecord[] = rawLayers.map((item, idx) => {
    if (!item || typeof item !== 'object') throw new Error(`第 ${idx + 1} 个图层配置无效`);
    const l = item as Record<string, unknown>;
    const kind = l.kind === 'gim' || l.kind === 'directory' ? l.kind : 'file';
    const fileName = typeof l.fileName === 'string' && l.fileName.trim() ? l.fileName.trim() : typeof l.name === 'string' ? l.name.trim() : '';
    if (!fileName) throw new Error(`第 ${idx + 1} 个图层缺少文件名`);
    if (!isTransform(l.transform)) throw new Error(`图层「${fileName}」的变换矩阵无效`);
    return {
      ...(typeof l.layerId === 'string' && l.layerId.trim() ? { layerId: l.layerId.trim() } : {}),
      kind,
      name: typeof l.name === 'string' && l.name.trim() ? l.name.trim() : fileName,
      fileName,
      format: typeof l.format === 'string' ? l.format : undefined,
      visible: l.visible !== false,
      environmentVisible: typeof l.environmentVisible === 'boolean' ? l.environmentVisible : undefined,
      transform: {
        translation: [...l.transform.translation] as [number, number, number],
        rotation_degrees: [...l.transform.rotation_degrees] as [number, number, number],
        scale: [...l.transform.scale] as [number, number, number],
      },
      baseline: isTransform(l.baseline)
        ? {
            translation: [...l.baseline.translation] as [number, number, number],
            rotation_degrees: [...l.baseline.rotation_degrees] as [number, number, number],
            scale: [...l.baseline.scale] as [number, number, number],
          }
        : undefined,
      origin: isOrigin(l.origin) ? { epsg: l.origin.epsg, offset: [...l.origin.offset] as [number, number, number] } : undefined,
      projected: typeof l.projected === 'boolean' ? l.projected : undefined,
      heightDatum: typeof l.heightDatum === 'string' ? l.heightDatum : '待确认',
      gimAzimuth: typeof l.gimAzimuth === 'number' && Number.isFinite(l.gimAzimuth) ? l.gimAzimuth : undefined,
      gimHiddenIds: Array.isArray(l.gimHiddenIds) ? l.gimHiddenIds.filter((n): n is number => typeof n === 'number' && Number.isInteger(n)) : undefined,
      gimLoadedIfcs: Array.isArray(l.gimLoadedIfcs) ? l.gimLoadedIfcs.filter((s): s is string => typeof s === 'string' && s.length > 0) : undefined,
      pointPixels: typeof l.pointPixels === 'number' && Number.isFinite(l.pointPixels) ? l.pointPixels : undefined,
      sections: Array.isArray(l.sections) ? (l.sections as ViewerSection[]) : [],
    };
  });
  const rawSettings = obj.settings && typeof obj.settings === 'object' ? (obj.settings as Record<string, unknown>) : undefined;
  const settings: SavedSceneSettings | undefined = rawSettings
    ? {
        gaussianToneMapping:
          typeof rawSettings.gaussianToneMapping === 'boolean' ||
          rawSettings.gaussianToneMapping === 'none' ||
          rawSettings.gaussianToneMapping === 'agx' ||
          rawSettings.gaussianToneMapping === 'neutral' ||
          rawSettings.gaussianToneMapping === 'aces' ||
          rawSettings.gaussianToneMapping === 'filmic'
            ? rawSettings.gaussianToneMapping
            : undefined,
        exposure:
          typeof rawSettings.exposure === 'number' && Number.isFinite(rawSettings.exposure) && rawSettings.exposure >= 0.2 && rawSettings.exposure <= 2
            ? rawSettings.exposure
            : undefined,
        gaussianAntiAlias:
          rawSettings.gaussianAntiAlias === 'on' ||
          rawSettings.gaussianAntiAlias === 'auto' ||
          rawSettings.gaussianAntiAlias === 'off'
            ? rawSettings.gaussianAntiAlias
            : undefined,
        gaussianAntiAliasFilterSize:
          typeof rawSettings.gaussianAntiAliasFilterSize === 'number' &&
          Number.isFinite(rawSettings.gaussianAntiAliasFilterSize) &&
          rawSettings.gaussianAntiAliasFilterSize >= 0.05 &&
          rawSettings.gaussianAntiAliasFilterSize <= 0.5
            ? rawSettings.gaussianAntiAliasFilterSize
            : undefined,
        alphaClipForward:
          typeof rawSettings.alphaClipForward === 'number' &&
          Number.isFinite(rawSettings.alphaClipForward) &&
          rawSettings.alphaClipForward >= 0.003 &&
          rawSettings.alphaClipForward <= 0.2
            ? rawSettings.alphaClipForward
            : undefined,
        viewerBackground:
          rawSettings.viewerBackground === 'navy' ||
          rawSettings.viewerBackground === 'black' ||
          rawSettings.viewerBackground === 'charcoal' ||
          rawSettings.viewerBackground === 'light'
            ? rawSettings.viewerBackground
            : undefined,
        contrast:
          typeof rawSettings.contrast === 'number' && Number.isFinite(rawSettings.contrast) && rawSettings.contrast >= 0.5 && rawSettings.contrast <= 1.5
            ? rawSettings.contrast
            : undefined,
        saturation:
          typeof rawSettings.saturation === 'number' && Number.isFinite(rawSettings.saturation) && rawSettings.saturation >= 0 && rawSettings.saturation <= 2
            ? rawSettings.saturation
            : undefined,
        highlights:
          typeof rawSettings.highlights === 'number' && Number.isFinite(rawSettings.highlights) && rawSettings.highlights >= -2 && rawSettings.highlights <= 2
            ? rawSettings.highlights
            : undefined,
        shadows:
          typeof rawSettings.shadows === 'number' && Number.isFinite(rawSettings.shadows) && rawSettings.shadows >= -2 && rawSettings.shadows <= 2
            ? rawSettings.shadows
            : undefined,
        sharpness:
          typeof rawSettings.sharpness === 'number' && Number.isFinite(rawSettings.sharpness) && rawSettings.sharpness >= 0 && rawSettings.sharpness <= 1
            ? rawSettings.sharpness
            : undefined,
        cameraFov:
          typeof rawSettings.cameraFov === 'number' && Number.isFinite(rawSettings.cameraFov) && rawSettings.cameraFov >= 25 && rawSettings.cameraFov <= 85
            ? rawSettings.cameraFov
            : undefined,
        shUpdateAngle:
          typeof rawSettings.shUpdateAngle === 'number' && Number.isFinite(rawSettings.shUpdateAngle) && rawSettings.shUpdateAngle >= 0 && rawSettings.shUpdateAngle <= 45
            ? rawSettings.shUpdateAngle
            : undefined,
        minPixelSize:
          typeof rawSettings.minPixelSize === 'number' &&
          Number.isFinite(rawSettings.minPixelSize) &&
          rawSettings.minPixelSize >= 0.5 &&
          rawSettings.minPixelSize <= 8
            ? rawSettings.minPixelSize
            : undefined,
        highPrecisionBuffer: typeof rawSettings.highPrecisionBuffer === 'boolean' ? rawSettings.highPrecisionBuffer : undefined,
        radialSorting: typeof rawSettings.radialSorting === 'boolean' ? rawSettings.radialSorting : undefined,
        nativeResolution: typeof rawSettings.nativeResolution === 'boolean' ? rawSettings.nativeResolution : undefined,
        renderQuality:
          rawSettings.renderQuality === 'eco' ||
          rawSettings.renderQuality === 'performance' ||
          rawSettings.renderQuality === 'standard' ||
          rawSettings.renderQuality === 'high' ||
          rawSettings.renderQuality === 'fine' ||
          rawSettings.renderQuality === 'super' ||
          rawSettings.renderQuality === 'ultra'
            ? rawSettings.renderQuality
            : undefined,
        showGrid: typeof rawSettings.showGrid === 'boolean' ? rawSettings.showGrid : undefined,
        showAxes: typeof rawSettings.showAxes === 'boolean' ? rawSettings.showAxes : undefined,
        projection: rawSettings.projection === 'ortho' ? 'ortho' : rawSettings.projection === 'perspective' ? 'perspective' : undefined,
        labelMaxDist:
          typeof rawSettings.labelMaxDist === 'number' && Number.isFinite(rawSettings.labelMaxDist) && rawSettings.labelMaxDist >= 0
            ? rawSettings.labelMaxDist
            : undefined,
      }
    : undefined;
  const rawMap = obj.map && typeof obj.map === 'object' ? (obj.map as Record<string, unknown>) : undefined;
  const map: SavedSceneMapState | undefined = rawMap
    ? {
        visible: Boolean(rawMap.visible),
        imagery: Boolean(rawMap.imagery),
        labels: Boolean(rawMap.labels),
        dem: Boolean(rawMap.dem),
        lng: typeof rawMap.lng === 'number' && Number.isFinite(rawMap.lng) ? rawMap.lng : undefined,
        lat: typeof rawMap.lat === 'number' && Number.isFinite(rawMap.lat) ? rawMap.lat : undefined,
        altitude: typeof rawMap.altitude === 'number' && Number.isFinite(rawMap.altitude) ? rawMap.altitude : undefined,
      }
    : undefined;
  const annotations: SavedAnnotationRecord[] | undefined = Array.isArray(obj.annotations)
    ? obj.annotations.flatMap((item, idx): SavedAnnotationRecord[] => {
        if (!item || typeof item !== 'object') return [];
        const a = item as Record<string, unknown>;
        if (!isVec3(a.point)) return [];
        const rawIndex = typeof a.layerIndex === 'number' && Number.isInteger(a.layerIndex) ? a.layerIndex : 0;
        const layerIndex = rawIndex >= 0 && rawIndex < layers.length ? rawIndex : 0;
        const media = sanitizeAnnotationMedia(a.media as SavedAnnotationMedia[] | undefined);
        return [
          {
            id: typeof a.id === 'string' && a.id.trim() ? a.id.trim() : `ann-${idx + 1}`,
            ...(typeof a.layerId === 'string' && a.layerId.trim() ? { layerId: a.layerId.trim() } : {}),
            layerIndex,
            layerName: typeof a.layerName === 'string' && a.layerName.trim() ? a.layerName.trim() : undefined,
            point: [...a.point] as [number, number, number],
            title: typeof a.title === 'string' ? a.title : '',
            content: typeof a.content === 'string' ? a.content : '',
            showTitle: typeof a.showTitle === 'boolean' ? a.showTitle : true,
            showCoords: typeof a.showCoords === 'boolean' ? a.showCoords : false,
            showContent: typeof a.showContent === 'boolean' ? a.showContent : false,
            ...(typeof a.showMedia === 'boolean' ? { showMedia: a.showMedia } : {}),
            ...(typeof a.visible === 'boolean' ? { visible: a.visible } : {}),
            color: typeof a.color === 'string' && a.color.trim() ? a.color.trim() : undefined,
            ...(media ? { media } : {}),
          },
        ];
      })
    : undefined;
  const vectors: SavedVectorRecord[] | undefined = rawVectors.length
    ? rawVectors.flatMap((item): SavedVectorRecord[] => {
        if (!item || typeof item !== 'object') return [];
        const v = item as Record<string, unknown>;
        const rawData = v.data as VectorData | undefined;
        if (!rawData || typeof rawData !== 'object' || !Array.isArray(rawData.features) || !rawData.features.length) return [];
        const projectionMode: GaussianProjectionMode =
          v.projectionMode === 'off' ||
          v.projectionMode === 'points-only' ||
          v.projectionMode === 'ground-under-canopy' ||
          v.projectionMode === 'points-and-smooth-lines' ||
          v.projectionMode === 'points-and-straight-lines'
            ? v.projectionMode
            : v.projectToGaussian === false
              ? 'off'
              : 'points-only';
        const coordLabelMode: CoordLabelMode =
          v.coordLabelMode === 'off' || v.coordLabelMode === 'all' || v.coordLabelMode === 'tower-default'
            ? v.coordLabelMode
            : 'tower-default';
        const coordFormat: CoordDisplayFormat =
          v.coordFormat === 'auto' || v.coordFormat === 'projected' || v.coordFormat === 'wgs84' || v.coordFormat === 'local'
            ? v.coordFormat
            : 'auto';
        const offset = typeof v.sideLabelOffset === 'number' && Number.isFinite(v.sideLabelOffset) ? v.sideLabelOffset : 64;
        return [
          {
            name: typeof v.name === 'string' && v.name.trim() ? v.name.trim() : rawData.name || '矢量图层',
            format: typeof v.format === 'string' && v.format ? v.format : rawData.format || 'KML',
            crs: typeof v.crs === 'string' && v.crs ? v.crs : rawData.crs || 'WGS 84',
            visible: v.visible !== false,
            overlay: Boolean(v.overlay),
            projectToGaussian: projectionMode !== 'off',
            projectionMode,
            coordLabelMode,
            coordFormat,
            sideLabel: v.sideLabel !== false,
            sideLabelOffset: offset,
            labelLeaderMode:
              v.labelLeaderMode === 'pole' || v.labelLeaderMode === 'side' || v.labelLeaderMode === 'above'
                ? v.labelLeaderMode
                : v.sideLabel !== false
                  ? 'side'
                  : 'above',
            poleHeight:
              typeof v.poleHeight === 'number' && Number.isFinite(v.poleHeight) && v.poleHeight > 0
                ? v.poleHeight
                : 1.5,
            showLineLabels: v.showLineLabels !== false,
            showTowerFrames: v.showTowerFrames === true,
            showFrameCorners: v.showFrameCorners === true,
            showOuterAuxPoints: v.showOuterAuxPoints === true,
            heightOffset:
              typeof v.heightOffset === 'number' && Number.isFinite(v.heightOffset) ? v.heightOffset : 0,
            clampFrameToSlope: v.clampFrameToSlope === true,
            elevationFileName: typeof v.elevationFileName === 'string' && v.elevationFileName ? v.elevationFileName : undefined,
            elevationSummary: typeof v.elevationSummary === 'string' && v.elevationSummary ? v.elevationSummary : undefined,
            towerOverrides: sanitizeTowerOverrides(v.towerOverrides),
            data: sanitizeVectorDataForSave(rawData),
          },
        ];
      })
    : undefined;
  return {
    schemaVersion: 1,
    id: typeof obj.id === 'string' && obj.id ? obj.id : `scene-${Date.now()}`,
    name:
      typeof obj.name === 'string' && obj.name.trim()
        ? obj.name.trim()
        : [...layers.map((l) => l.name), ...(vectors ?? []).map((v) => v.name)].join(' + '),
    savedAt: typeof obj.savedAt === 'number' && Number.isFinite(obj.savedAt) ? obj.savedAt : Date.now(),
    base: isOrigin(obj.base) ? { epsg: obj.base.epsg, offset: [...obj.base.offset] as [number, number, number] } : undefined,
    settings,
    map,
    sceneSections: Array.isArray(obj.sceneSections) ? (obj.sceneSections as ViewerSection[]) : [],
    layers,
    vectors: vectors?.length ? vectors : undefined,
    annotations: annotations?.length ? annotations : undefined,
  };
}

/**
 * Try to attach previously-saved FileSystemHandles from IndexedDB onto an imported JSON scene
 * (matching first by exact scene id, then by kind + fileName across all saved scenes).
 */
export async function attachStoredHandles(record: SavedSceneRecord): Promise<SavedSceneRecord> {
  const stored = await listSavedScenes();
  if (!stored.length) return record;
  const exact = stored.find((s) => s.id === record.id);
  const byKey = new Map<string, PickedHandle>();
  for (const s of stored) {
    for (const l of s.layers) {
      if (!l.handle) continue;
      const key = `${l.kind}:${l.fileName.toLowerCase()}`;
      if (!byKey.has(key)) byKey.set(key, l.handle);
    }
  }
  return {
    ...record,
    layers: record.layers.map((layer, idx) => {
      if (layer.handle) return layer;
      const exactHandle = exact?.layers[idx]?.fileName === layer.fileName ? exact.layers[idx]?.handle : undefined;
      const matched = exactHandle ?? byKey.get(`${layer.kind}:${layer.fileName.toLowerCase()}`);
      return matched ? { ...layer, handle: matched } : layer;
    }),
  };
}
