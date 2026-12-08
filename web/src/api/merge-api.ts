import { apiFetch, authenticateRequest } from './api-auth';
import type { StreamedSogGenerateOptions } from './sog-api';

export type RegionAction = 'none' | 'remove_inside' | 'remove_outside';
export type Region = { kind: 'per_model'; actions: RegionAction[]; polygon: [number, number][] };
export type LegacyRegion = { kind: 'keep' | 'remove'; model: number; polygon: [number, number][] }
  | { kind: 'clip' | 'select'; models: number[]; side: 'inside' | 'outside'; polygon: [number, number][] };
export type ModelCoordinates = { epsg: string; offset: [string, string, string]; confirmed: boolean; convert_to?: string; source_settings?: Partial<MergeModelSetting> };
export type MergeModelSetting = { axes: number[]; unit: 'm' | 'cm' | 'mm'; scale: number; confirmed: boolean };
export type MergeTaskCapabilities = {
  can_view_bounds: boolean;
  can_view_gaussian: boolean;
  can_download_result: boolean;
  can_rerun: boolean;
  runnable_levels?: number[];
  can_reattach_source: boolean;
  archive_ready: boolean;
  reclaimable_bytes?: number;
  storage_state?: 'active' | 'partial' | 'released';
};
export type MergeTask = {
  task_id: string; created_at_unix?: number; updated_at_unix?: number;
  models: ({ lods: { name: string; count: number; bytes?: number; source_bytes?: number; file_available?: boolean; source_kind?: 'host' | 'editor' | 'local' | 'missing'; sh_degree?: number }[]; epsg: string; offset: number[] | null; source?: string; source_geography?: { epsg: string }; correction: number[]; rotation?: number[]; registration_matrix?: number[][] | null } & Partial<MergeModelSetting>)[];
  regions: (Region | LegacyRegion)[]; axes: number[]; units_confirmed: boolean; target_model?: number;
  merge_status: string; merge_error?: string; cache_status: string; cache_error?: string;
  cache_backend?: string | null;
  cache_quality?: string | null;
  cache_lod_levels?: number | null;
  existing_lod_count?: number;
  can_derive_lods?: boolean;
  cache_url?: string | null;
  merge_path?: string;
  external_merge_dir?: string | null;
  external_merge_available?: boolean | null;
  external_cache_dir?: string | null;
  external_cache_available?: boolean | null;
  partial_lod_downloads?: boolean;
  level_progress?: { level: number; status: string; processed: number; total: number; error?: string }[];
  selected_levels?: number[];
  output_sh_degree?: number | null;
  merged_lods?: { level: number; count: number; by_model: number[] }[];
  capabilities?: MergeTaskCapabilities;
  archived_batches?: { batch_name: string; mtime_unix: number; manifest: Record<string, unknown> }[];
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

export async function addMergeModelFromSources(
  id: string,
  payload: {
    name?: string;
    lods: { root_id: string; relative_path: string }[];
    coordinate?: { epsg: string; offset: string[]; confirmed: boolean; convert_to?: string };
  },
): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/models/from-sources`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }));
}

export async function deleteMergeModel(id: string, modelIndex: number): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/models/${modelIndex}`, {
    method: 'DELETE',
  }));
}

export function replaceMergeModel(
  id: string,
  modelIndex: number,
  files: File[],
  coordinate?: { epsg: string; offset: string[]; confirmed: boolean; convert_to?: string },
  onProgress: (event: MergeUploadProgress) => void = () => {},
): Promise<MergeTask> {
  const form = new FormData();
  if (coordinate) form.append('coordinate', JSON.stringify(coordinate));
  files.forEach(file => form.append('files', file));
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('PUT', `/api/v2/gaussian-merges/${encodeURIComponent(id)}/models/${modelIndex}`);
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

export async function replaceMergeModelFromSources(
  id: string,
  modelIndex: number,
  payload: {
    name?: string;
    lods: { root_id: string; relative_path: string }[];
    coordinate?: { epsg: string; offset: string[]; confirmed: boolean; convert_to?: string };
  },
): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/models/${modelIndex}/from-sources`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }));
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
export type LocalDirListing = {
  supported: boolean;
  path: string;
  parent: string | null;
  free_gb: number | null;
  drives: { name: string; path: string; free_gb: number | null; total_gb: number | null }[];
  entries: { name: string; path: string }[];
};
export async function listLocalMergeDirs(path = '', apiPrefix = '/api/v2/gaussian-merges'): Promise<LocalDirListing> {
  return json<LocalDirListing>(await apiFetch(`${apiPrefix}/local-dirs?path=${encodeURIComponent(path)}`));
}
export async function mkdirLocalMergeDir(parent: string, name: string, apiPrefix = '/api/v2/gaussian-merges'): Promise<{ path: string; name: string }> {
  return json<{ path: string; name: string }>(await apiFetch(`${apiPrefix}/local-dirs/mkdir`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ parent, name }),
  }));
}
export type PickOutputDirResult = {
  supported: boolean;
  cancelled: boolean;
  grant_token?: string;
  display_dir?: string;
};
export async function pickMergeOutputDir(id: string, operation: 'merge' | 'generate', directory?: string): Promise<PickOutputDirResult> {
  return json<PickOutputDirResult>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/pick-output-dir`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ operation, ...(directory ? { directory } : {}) }),
  }));
}
export async function startMerge(
  id: string,
  operation: 'merge' | 'generate',
  levels?: number[],
  outputShDegree?: number | null,
  outputGrant?: string | null,
  sogOptions?: StreamedSogGenerateOptions,
): Promise<MergeTask> {
  const payload: Record<string, unknown> = {};
  if (operation === 'merge') {
    payload.levels = levels;
    if (outputShDegree !== undefined && outputShDegree !== null) payload.output_sh_degree = outputShDegree;
  } else if (sogOptions) {
    if (sogOptions.backend) payload.backend = sogOptions.backend;
    if (sogOptions.quality) payload.quality = sogOptions.quality;
    if (sogOptions.lod_levels !== undefined) payload.lod_levels = sogOptions.lod_levels;
  }
  if (outputGrant) payload.output_grant = outputGrant;
  const hasBody = Object.keys(payload).length > 0;
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/${operation}`, {
    method: 'POST',
    ...(hasBody ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) } : {}),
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

export type ReleaseScopeKey = 'input' | 'derived' | 'results';
export type ReleaseScopePlan = {
  key: ReleaseScopeKey;
  label: string;
  file_count: number;
  bytes: number;
  files_sample: { path: string; bytes: number }[];
  keeps: string[];
  loses: string[];
  warning: string | null;
  requires_result_confirmation: boolean;
};
export type TaskReleasePlan = {
  kind: string;
  busy: boolean;
  busy_reason: string | null;
  archive_ready: boolean;
  total_reclaimable_bytes: number;
  scopes: ReleaseScopePlan[];
  pending_cleanup: { scope: string; path: string; bytes: number; error: string }[];
};
export type TaskReleaseReport = {
  task_id: string;
  scopes: string[];
  deleted_files: number;
  freed_bytes: number;
  pending_files: { scope: string; path: string; bytes: number; error: string }[];
  completed: boolean;
};

export async function loadMergeReleasePlan(taskId: string): Promise<TaskReleasePlan> {
  return json<TaskReleasePlan>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(taskId)}/release-plan`));
}

export async function releaseMergeStorage(
  taskId: string,
  payload: {
    scopes: ReleaseScopeKey[];
    confirm_discard_results?: boolean;
    external_verifications?: { relative_path: string; external_path: string }[];
  },
): Promise<TaskReleaseReport> {
  return json<TaskReleaseReport>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(taskId)}/release`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }));
}

export type SourceRootInfo = { id: string; label: string; available: boolean };
export type SourceBrowseEntry = {
  kind: 'directory' | 'file';
  name: string;
  relative_path: string;
  bytes?: number;
  mtime_unix: number;
};
export type SourceBrowseResult = {
  root_id: string;
  root_label: string;
  path: string;
  parent_path: string | null;
  entries: SourceBrowseEntry[];
};
export type SourcePlyHeader = {
  root_id: string;
  relative_path: string;
  name: string;
  bytes: number;
  count: number;
  sh_degree?: number;
  epsg: string;
  offset: [number | null, number | null, number | null];
  source: string;
};

export type SourceRootConfigItem = {
  id?: string;
  label: string;
  path: string;
  available?: boolean;
};

export async function listSourceRoots(): Promise<{ enabled: boolean; roots: SourceRootInfo[] }> {
  return json<{ enabled: boolean; roots: SourceRootInfo[] }>(await apiFetch('/api/v2/sources/roots'));
}

export async function getSourceRootsConfig(): Promise<{ enabled: boolean; editable: boolean; roots: SourceRootConfigItem[] }> {
  return json<{ enabled: boolean; editable: boolean; roots: SourceRootConfigItem[] }>(await apiFetch('/api/v2/sources/roots/config'));
}

export async function saveSourceRootsConfig(
  roots: { id?: string; label: string; path: string }[],
): Promise<{ enabled: boolean; roots: SourceRootConfigItem[] }> {
  return json<{ enabled: boolean; roots: SourceRootConfigItem[] }>(await apiFetch('/api/v2/sources/roots', {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ roots }),
  }));
}

export type HostDirEntry = { name: string; path: string; label: string };
export type HostDirBrowseResult = {
  path: string;
  label?: string;
  parent_path: string | null;
  entries: HostDirEntry[];
};

export async function browseHostDirectories(path = ''): Promise<HostDirBrowseResult> {
  const query = new URLSearchParams();
  if (path) query.set('path', path);
  const suffix = query.toString() ? `?${query}` : '';
  return json<HostDirBrowseResult>(await apiFetch(`/api/v2/sources/roots/browse-host${suffix}`));
}

export async function browseSourceDirectory(rootId: string, path = '', ext?: string): Promise<SourceBrowseResult> {
  const query = new URLSearchParams({ root_id: rootId, path });
  if (ext) query.set('ext', ext);
  return json<SourceBrowseResult>(await apiFetch(`/api/v2/sources/browse?${query}`));
}

export async function probeSourcePlyHeader(rootId: string, path: string): Promise<SourcePlyHeader> {
  const query = new URLSearchParams({ root_id: rootId, path });
  return json<SourcePlyHeader>(await apiFetch(`/api/v2/sources/ply-header?${query}`));
}

export async function createMergeFromSources(payload: {
  workspace: string;
  target_model: number;
  models: {
    name?: string;
    lods?: { root_id: string; relative_path: string }[];
    editor_source?: { task_id: string; version: string; levels?: number[] };
    coordinates?: ModelCoordinates;
  }[];
}): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch('/api/v2/gaussian-merges/from-sources', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  }));
}

export async function reattachMergeModelFromHost(
  id: string,
  modelIndex: number,
  files: { level: number; root_id: string; relative_path: string }[],
  signal?: AbortSignal,
): Promise<MergeTask> {
  return json<MergeTask>(await apiFetch(`/api/v2/gaussian-merges/${encodeURIComponent(id)}/models/${modelIndex}/reattach-host`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ files }),
    signal,
  }));
}

export function reattachMergeModelFromUpload(
  id: string,
  modelIndex: number,
  levels: number[],
  files: File[],
  onProgress: (event: MergeUploadProgress) => void = () => {},
  signal?: AbortSignal,
): Promise<MergeTask> {
  const form = new FormData();
  form.append('levels', JSON.stringify(levels));
  files.forEach(file => form.append('files', file, file.name));
  return new Promise((resolve, reject) => {
    if (signal?.aborted) {
      reject(new DOMException('上传已取消', 'AbortError'));
      return;
    }
    const request = new XMLHttpRequest();
    const onAbort = () => request.abort();
    signal?.addEventListener('abort', onAbort, { once: true });
    const cleanup = () => signal?.removeEventListener('abort', onAbort);
    request.open('POST', `/api/v2/gaussian-merges/${encodeURIComponent(id)}/models/${modelIndex}/reattach-upload`);
    authenticateRequest(request);
    request.upload.addEventListener('loadstart', () => onProgress({ phase: 'upload', loaded: 0, total: null }));
    request.upload.addEventListener('progress', event => onProgress({
      phase: 'upload',
      loaded: event.loaded,
      total: event.lengthComputable ? event.total : null,
    }));
    request.upload.addEventListener('load', () => onProgress({ phase: 'processing' }));
    request.addEventListener('load', () => {
      cleanup();
      let body: (MergeTask & { detail?: string }) | null = null;
      try { body = JSON.parse(request.responseText) as MergeTask & { detail?: string }; } catch { /* handled below */ }
      if (request.status >= 200 && request.status < 300 && body?.task_id) resolve(body);
      else reject(new Error(body?.detail ?? `HTTP ${request.status}`));
    });
    request.addEventListener('error', () => {
      cleanup();
      reject(new Error('上传连接中断，请检查网络后重试'));
    });
    request.addEventListener('abort', () => {
      cleanup();
      reject(new DOMException('上传已取消', 'AbortError'));
    });
    request.send(form);
  });
}

export type HostMediaTicketResult = {
  root_id: string;
  relative_path: string;
  name: string;
  kind: 'image' | 'video';
  mime_type: string;
  bytes: number;
  ticket: string;
  url: string;
  expires_at: number;
};

export async function issueHostMediaTicket(
  params: { root_id: string; relative_path: string } | { local_path: string },
  signal?: AbortSignal,
): Promise<HostMediaTicketResult> {
  return json<HostMediaTicketResult>(
    await apiFetch('/api/v2/sources/media-ticket', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params),
      signal,
    }),
  );
}
