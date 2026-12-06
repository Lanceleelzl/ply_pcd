import type { CoarseRegistrationResult, CreateSessionInput, HistoryItem, ModelId, RegistrationResult, RegistrationSession } from './contracts';
import type { TransformParameters } from '../coordinate-math';
import { apiFetch, authenticateRequest } from './api-auth.ts';

export async function loadRegistrationResult(url: string, signal: AbortSignal): Promise<RegistrationResult> {
  signal.throwIfAborted();
  const response = await apiFetch(url, { signal });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  const result = await response.json() as RegistrationResult;
  signal.throwIfAborted();
  return result;
}

export async function saveBusinessTransforms(
  sessionId: string,
  transforms: Record<ModelId, TransformParameters>,
  signal: AbortSignal,
): Promise<void> {
  signal.throwIfAborted();
  const response = await apiFetch(`/api/v2/registration-sessions/${encodeURIComponent(sessionId)}/business-transforms`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model_a: transforms.a, model_b: transforms.b }), signal,
  });
  const body = await responseBody(response);
  signal.throwIfAborted();
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
}

function waitForPoll(signal: AbortSignal): Promise<void> {
  signal.throwIfAborted();
  return new Promise((resolve, reject) => {
    const abort = () => {
      clearTimeout(timer);
      reject(signal.reason);
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', abort);
      resolve();
    }, 1000);
    signal.addEventListener('abort', abort, { once: true });
  });
}

export async function waitForSession(
  sessionId: string,
  signal: AbortSignal,
  onStatus: (status: string, session?: RegistrationSession) => void,
): Promise<RegistrationSession> {
  while (true) {
    signal.throwIfAborted();
    const response = await apiFetch(`/api/v2/registration-sessions/${encodeURIComponent(sessionId)}`, { signal });
    const body = await responseBody(response);
    signal.throwIfAborted();
    if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
    if (typeof body.status !== 'string') throw new Error('会话响应缺少预览状态');
    const session = body as unknown as RegistrationSession;
    onStatus(session.status, session);
    if (session.status === 'ready') return session;
    if (session.status === 'failed') throw new Error(session.error ?? '预览生成失败');
    await waitForPoll(signal);
  }
}

async function responseBody(response: Response): Promise<Record<string, unknown>> {
  try {
    return await response.json() as Record<string, unknown>;
  } catch {
    return {};
  }
}

export async function listHistory(workspaceId: string): Promise<HistoryItem[]> {
  const response = await apiFetch(`/api/v2/registration-history?workspace_id=${encodeURIComponent(workspaceId)}`);
  const body = await responseBody(response);
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
  return (body.items ?? []) as HistoryItem[];
}

export async function loadRegistrationSession(sessionId: string, signal?: AbortSignal): Promise<RegistrationSession> {
  const response = await apiFetch(`/api/v2/registration-sessions/${encodeURIComponent(sessionId)}`, { signal });
  const body = await responseBody(response);
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
  return body as unknown as RegistrationSession;
}

interface StreamCacheWritableFile {
  write(data: Uint8Array): Promise<void>;
  close(): Promise<void>;
  abort(reason?: unknown): Promise<void>;
}
export interface StreamCacheDownloadHandle {
  createWritable(): Promise<StreamCacheWritableFile>;
}
type SaveFilePicker = (options: {
  suggestedName: string;
  types: Array<{ description: string; accept: Record<string, string[]> }>;
}) => Promise<StreamCacheDownloadHandle>;

export interface StreamCacheDownloadProgress {
  receivedBytes: number;
  sourceBytes: number;
  fileCount: number;
}

export async function downloadStreamCache(
  sessionId: string,
  model: ModelId,
  workspaceId: string,
  options: {
    handle?: StreamCacheDownloadHandle;
    onHandle?(handle: StreamCacheDownloadHandle): void;
    onProgress?(progress: StreamCacheDownloadProgress): void;
  } = {},
): Promise<StreamCacheDownloadHandle> {
  const picker = (window as typeof window & { showSaveFilePicker?: SaveFilePicker }).showSaveFilePicker;
  if (!options.handle && !picker) throw new Error('当前浏览器不支持流式保存，请使用 Chrome 或 Edge');
  const filename = `${sessionId}-model-${model}-streamed-sog.zip`;
  const handle = options.handle ?? await picker!({
    suggestedName: filename,
    types: [{ description: 'ZIP 压缩包', accept: { 'application/zip': ['.zip'] } }],
  });
  options.onHandle?.(handle);
  const response = await apiFetch(
    `/api/v2/registration-history/${encodeURIComponent(sessionId)}/stream-cache/${model}?workspace_id=${encodeURIComponent(workspaceId)}`,
  );
  if (!response.ok) {
    const body = await responseBody(response);
    throw new Error(String(body.detail ?? `HTTP ${response.status}`));
  }
  if (!response.body) throw new Error('下载响应不支持流式读取');
  const sourceBytes = Number(response.headers.get('X-Cache-Source-Bytes')) || 0;
  const fileCount = Number(response.headers.get('X-Cache-File-Count')) || 0;
  let receivedBytes = 0;
  options.onProgress?.({ receivedBytes, sourceBytes, fileCount });
  const writable = await handle.createWritable();
  const reader = response.body.getReader();
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      await writable.write(value);
      receivedBytes += value.byteLength;
      options.onProgress?.({ receivedBytes, sourceBytes, fileCount });
    }
    await writable.close();
    return handle;
  } catch (error) {
    await reader.cancel(error).catch(() => {});
    await writable.abort(error).catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
}

export async function runSessionAction(sessionId: string, action: 'retain' | 'release' | 'resume', workspaceId: string): Promise<void> {
  const response = await apiFetch(`/api/v2/registration-sessions/${encodeURIComponent(sessionId)}/${action}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ workspace_id: workspaceId }),
  });
  const body = await responseBody(response);
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
}

export async function requestStreamCache(sessionId: string, model: ModelId): Promise<void> {
  const response = await apiFetch(`/api/v2/registration-sessions/${encodeURIComponent(sessionId)}/gaussian-cache/${model}`, { method: 'POST' });
  const body = await responseBody(response);
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
}

export async function createCoarseRegistration(sessionId: string, movingModel: ModelId, signal: AbortSignal) {
  const response = await apiFetch(`/api/v2/registration-sessions/${encodeURIComponent(sessionId)}/coarse-register`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, signal,
    body: JSON.stringify({ moving_model: movingModel }),
  });
  const body = await responseBody(response);
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
  return body as unknown as { job_id: string; status_url: string; result_url: string };
}

export async function loadCoarseRegistrationResult(url: string, signal: AbortSignal): Promise<CoarseRegistrationResult> {
  const response = await apiFetch(url, { signal });
  const body = await responseBody(response);
  if (!response.ok) throw new Error(String(body.detail ?? `HTTP ${response.status}`));
  return body as unknown as CoarseRegistrationResult;
}

export async function cancelCoarseRegistration(jobId: string, signal: AbortSignal): Promise<void> {
  const response = await apiFetch(`/api/v2/coarse-registrations/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST', signal,
  });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
}

export function createSession(input: CreateSessionInput, onProgress: (percent: number) => void): Promise<string> {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest();
    request.open('POST', '/api/v2/registration-sessions');
    authenticateRequest(request);
    request.upload.addEventListener('progress', event => {
      if (event.lengthComputable) onProgress(Math.round(event.loaded / event.total * 100));
    });
    request.addEventListener('load', () => {
      let body: { session_id?: string; detail?: string } = {};
      try { body = JSON.parse(request.responseText || '{}') as typeof body; } catch { /* handled below */ }
      if (request.status >= 200 && request.status < 300 && body.session_id) resolve(body.session_id);
      else reject(new Error(body.detail ?? `HTTP ${request.status}`));
    });
    request.addEventListener('error', () => reject(new Error('网络连接失败')));

    const data = new FormData();
    for (const [model, selection] of [['a', input.modelA], ['b', input.modelB]] as const) {
      if (selection.hostSource) {
        data.append(`model_${model}_source_ref`, JSON.stringify(selection.hostSource));
      } else if (selection.shape === 'file') {
        data.append(`model_${model}`, selection.files[0]);
      } else {
        for (const [index, file] of selection.files.entries()) {
          data.append(`model_${model}_files`, file, selection.paths?.[index] || file.webkitRelativePath || file.name);
        }
      }
    }
    data.append('output_direction', input.outputDirection);
    data.append('moving_model', input.movingModel);
    data.append('model_a_stream_cache', String(Boolean(input.modelA.streamCache)));
    data.append('model_b_stream_cache', String(Boolean(input.modelB.streamCache)));
    data.append('workspace_id', input.workspaceId);
    data.append('model_a_transform', JSON.stringify(input.modelATransform));
    data.append('model_b_transform', JSON.stringify(input.modelBTransform));
    request.send(data);
  });
}
