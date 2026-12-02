import { apiFetch, authenticateRequest } from './api-auth';

export type RegionAction = 'none' | 'remove_inside' | 'remove_outside';
export type Region = { kind: 'per_model'; actions: RegionAction[]; polygon: [number, number][] };
export type LegacyRegion = { kind: 'keep' | 'remove'; model: number; polygon: [number, number][] }
  | { kind: 'clip' | 'select'; models: number[]; side: 'inside' | 'outside'; polygon: [number, number][] };
export type ModelCoordinates = { epsg: string; offset: [string, string, string]; confirmed: boolean; convert_to?: string; source_settings?: Partial<MergeModelSetting> };
export type MergeModelSetting = { axes: number[]; unit: 'm' | 'cm' | 'mm'; scale: number; confirmed: boolean };
export type MergeTask = {
  task_id: string; created_at_unix?: number; updated_at_unix?: number;
  models: ({ lods: { name: string; count: number }[]; epsg: string; offset: number[] | null; source?: string; source_geography?: { epsg: string }; correction: number[]; rotation?: number[]; registration_matrix?: number[][] | null } & Partial<MergeModelSetting>)[];
  regions: (Region | LegacyRegion)[]; axes: number[]; units_confirmed: boolean; target_model?: number;
  merge_status: string; merge_error?: string; cache_status: string; cache_error?: string;
  cache_url?: string | null;
  merge_path?: string;
  partial_lod_downloads?: boolean;
  level_progress?: { level: number; status: string; processed: number; total: number; error?: string }[];
  selected_levels?: number[];
  merged_lods?: { level: number; count: number; by_model: number[] }[];
};
export type MergeOrigin = { epsg: string; projected: number[] | null; wgs84: number[] | null };
export type MergeUploadProgress = { phase: 'upload'; loaded: number; total: number | null } | { phase: 'processing' };
export type MergeDownloadProgress = { phase: 'downloading' | 'saving'; received: number; total: number | null };

export async function previewMergeCoordinates(epsg: string, offset: string[], target: string): Promise<number[]> {
  const query = new URLSearchParams({ epsg, target_epsg: target, x: offset[0], y: offset[1], z: offset[2] });
  const result = await json<{ projected: number[] }>(await apiFetch(`/api/v2/gaussian-merges/coordinate-preview?${query}`));
  if (!Array.isArray(result.projected) || result.projected.length !== 3 || !result.projected.every(Number.isFinite))
    throw new Error('坐标预览接口未返回目标投影坐标，请重启本地服务后重试');
  return result.projected;
}

export async function convertMergeCoordinates(epsg: string, mode: 'projected' | 'wgs84',
  points: [number, number][]): Promise<[number, number][]> {
  const result = await json<{ points: [number, number][] }>(await apiFetch('/api/v2/gaussian-merges/coordinates/convert', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ epsg, mode, points }),
  }));
  return result.points;
}

async function json<T>(response: Response): Promise<T> {
  const body = await response.json() as T & { detail?: string };
  if (!response.ok) throw new Error(body.detail ?? `HTTP ${response.status}`);
  return body;
}

export async function createMerge(workspace: string, models: File[][],
  targetModel: number,
  coordinates: ModelCoordinates[], onProgress: (progress: MergeUploadProgress) => void): Promise<MergeTask> {
  const form = new FormData();
  form.set('workspace', workspace);
  form.set('model_levels', JSON.stringify(models.map(model => model.length)));
  form.set('target_model', String(targetModel));
  form.set('model_coordinates', JSON.stringify(coordinates));
  models.forEach(model => model.forEach(file => form.append('files', file)));
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', '/api/v2/gaussian-merges');
    authenticateRequest(request);
    request.upload.addEventListener('loadstart', () => onProgress({ phase: 'upload', loaded: 0, total: null }));
    request.upload.addEventListener('progress', event => onProgress({ phase: 'upload', loaded: event.loaded,
      total: event.lengthComputable ? event.total : null }));
    request.upload.addEventListener('load', () => onProgress({ phase: 'processing' }));
    request.addEventListener('load', () => {
      let body: (MergeTask & { detail?: string }) | null = null;
      try { body = JSON.parse(request.responseText) as MergeTask & { detail?: string }; } catch { /* handled below */ }
      if (request.status >= 200 && request.status < 300 && body?.task_id) resolve(body);
      else reject(new Error(body?.detail ?? `HTTP ${request.status}`));
    });
    request.addEventListener('error', () => reject(new Error('上传连接中断，请检查网络后重试')));
    request.addEventListener('abort', () => reject(new Error('上传已中断')));
    request.send(form);
  });
}

export function addMergeModel(id: string, files: File[],
  coordinate?: { epsg: string; offset: string[]; confirmed: boolean; convert_to?: string },
  onProgress: (event: MergeUploadProgress) => void = () => {}): Promise<MergeTask> {
  const form = new FormData();
  if (coordinate) form.append('coordinate', JSON.stringify(coordinate));
  files.forEach(file => form.append('files', file));
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', `/api/v2/gaussian-merges/${encodeURIComponent(id)}/models`);
    authenticateRequest(request);
    request.upload.addEventListener('loadstart', () => onProgress({ phase: 'upload', loaded: 0, total: null }));
    request.upload.addEventListener('progress', event => onProgress({ phase: 'upload', loaded: event.loaded,
      total: event.lengthComputable ? event.total : null }));
    request.upload.addEventListener('load', () => onProgress({ phase: 'processing' }));
    request.addEventListener('load', () => {
      let body: (MergeTask & { detail?: string }) | null = null;
      try { body = JSON.parse(request.responseText) as MergeTask & { detail?: string }; } catch { /* handled below */ }
      if (request.status >= 200 && request.status < 300 && body?.task_id) resolve(body);
      else reject(new Error(body?.detail ?? `HTTP ${request.status}`));
    });
    request.addEventListener('error', () => reject(new Error('上传连接中断，请检查网络后重试')));
    request.addEventListener('abort', () => reject(new Error('上传已中断')));
    request.send(form);
  });
}

export async function loadMerge(id: string): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}`));
}

export async function listMerges(workspace: string): Promise<MergeTask[]> {
  return json<MergeTask[]>(await apiFetch(`/api/v2/gaussian-merges?workspace=${encodeURIComponent(workspace)}`));
}

export async function loadMergePreview(id: string, level?: number): Promise<{ models: number[][][] }> {
  return json(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/preview${level === undefined ? '' : `?level=${level}`}`));
}

export function mergeLodUrl(id: string, level: number, model: number): string {
  return `/api/v2/gaussian-merges/${encodeURIComponent(id)}/lod/${level}/${model}`;
}

export function mergedLodUrl(id: string, level: number): string {
  return `/api/v2/gaussian-merges/${encodeURIComponent(id)}/download/ply/${level}`;
}

export async function loadMergedPreview(id: string, level: number): Promise<{ models: number[][][] }> {
  return json(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/preview-merged/${level}`));
}

export async function saveMergeRegions(id: string, regions: Region[], corrections: number[][], rotations: number[][],
  axes: number[], unitsConfirmed: boolean, targetModel: number, modelSettings?: MergeModelSetting[],
  registrationMatrices?: (number[][] | null)[]): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/regions`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ regions, corrections, rotations, axes, units_confirmed: unitsConfirmed, target_model: targetModel,
      ...(modelSettings ? { model_settings: modelSettings } : {}),
      ...(registrationMatrices ? { registration_matrices: registrationMatrices } : {}) }),
  }));
}

export async function loadMergeOrigin(id: string): Promise<MergeOrigin> {
  return json<MergeOrigin>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/origin`));
}
export async function saveMergeOrigin(id: string, epsg: string, mode: 'projected' | 'wgs84', values: number[]): Promise<MergeOrigin> {
  return json<MergeOrigin>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/origin`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ epsg, mode, values }),
  }));
}
export async function resetMergeOrigin(id: string): Promise<MergeOrigin> {
  return json<MergeOrigin>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/origin`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'reset' }),
  }));
}
export async function startMerge(id: string, operation: 'merge' | 'generate', levels?: number[]): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/${operation}`, {
    method: 'POST', ...(operation === 'merge' ? {
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ levels }),
    } : {}),
  }));
}

export async function cancelMerge(id: string): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/cancel`, {
    method: 'POST',
  }));
}

export async function downloadMerge(id: string, kind: 'ply' | 'streamed', onProgress: (progress: MergeDownloadProgress) => void,
  level?: number): Promise<void> {
  const picker = (window as typeof window & { showSaveFilePicker?: (options: { suggestedName: string }) => Promise<{
    createWritable(): Promise<{ write(value: Uint8Array): Promise<void>; close(): Promise<void>; abort(): Promise<void> }>;
  }> }).showSaveFilePicker;
  if (!picker) throw new Error('请使用支持流式保存的 Chrome 或 Edge');
  const handle = await picker({ suggestedName: level === undefined ? `gaussian-merge-${kind}.zip` : `gaussian-merge-lod-${level}.ply` });
  const response = await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/download/${kind}${level === undefined ? '' : `/${level}`}`);
  if (!response.ok || !response.body) throw new Error(`下载失败：HTTP ${response.status}`);
  const contentLength = Number(response.headers.get('Content-Length'));
  const total = !response.headers.get('Content-Encoding') && Number.isSafeInteger(contentLength) && contentLength > 0
    ? contentLength : null;
  const writer = await handle.createWritable();
  const reader = response.body.getReader();
  let received = 0;
  try {
    onProgress({ phase: 'downloading', received, total });
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      await writer.write(value);
      received += value.byteLength;
      onProgress({ phase: 'downloading', received, total });
    }
    onProgress({ phase: 'saving', received, total });
    await writer.close();
  } catch (error) {
    await reader.cancel().catch(() => {});
    await writer.abort().catch(() => {});
    throw error;
  } finally { reader.releaseLock(); }
}
