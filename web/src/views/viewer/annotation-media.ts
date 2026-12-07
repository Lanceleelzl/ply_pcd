import type { PickedDirectoryHandle, PickedFileHandle } from '../../shared/directory-selection';
import type { AnnotationMediaKind } from '../gim/gim-scene-store';

export const IMAGE_EXTENSIONS = ['.jpg', '.jpeg', '.png', '.webp', '.gif', '.bmp'] as const;
export const VIDEO_EXTENSIONS = ['.mp4', '.webm', '.mov', '.m4v', '.ogg'] as const;
export const ALL_MEDIA_EXTENSIONS = [...IMAGE_EXTENSIONS, ...VIDEO_EXTENSIONS] as const;
export const HOST_MEDIA_EXT_FILTER = ALL_MEDIA_EXTENSIONS.join(',');

export function inferMediaKind(nameOrUrl: string, fallback: AnnotationMediaKind = 'image'): AnnotationMediaKind {
  const clean = nameOrUrl.trim().split('?')[0].split('#')[0].toLowerCase();
  if (VIDEO_EXTENSIONS.some((ext) => clean.endsWith(ext))) return 'video';
  if (IMAGE_EXTENSIONS.some((ext) => clean.endsWith(ext))) return 'image';
  return fallback;
}

export function isLocalAbsolutePath(raw: string): boolean {
  const trimmed = raw.trim().replace(/^['"]|['"]$/g, '');
  if (!trimmed) return false;
  if (/^file:\/\//i.test(trimmed)) return true;
  if (/^[a-zA-Z]:[\\/]/.test(trimmed)) return true;
  if (/^\\\\[^\\]+\\[^\\]+/.test(trimmed)) return true;
  return false;
}

export function extractMediaName(raw: string, fallbackKind: AnnotationMediaKind): string {
  const trimmed = raw.trim().replace(/^['"]|['"]$/g, '');
  const withoutQuery = trimmed.split('?')[0].split('#')[0];
  const segments = withoutQuery.split(/[\\/]/).filter(Boolean);
  const last = segments[segments.length - 1];
  if (last) {
    try {
      return decodeURIComponent(last);
    } catch {
      return last;
    }
  }
  return fallbackKind === 'video' ? '视频' : '图片';
}

export interface PickedLocalMedia {
  file: File;
  handle?: PickedFileHandle;
}

export async function pickLocalMediaFiles(kind: AnnotationMediaKind): Promise<PickedLocalMedia[]> {
  const extensions = kind === 'video' ? [...VIDEO_EXTENSIONS] : [...IMAGE_EXTENSIONS];
  const acceptMime = kind === 'video' ? 'video/*' : 'image/*';
  const description = kind === 'video' ? '视频文件' : '图片文件';
  const picker = (window as unknown as {
    showOpenFilePicker?: (opts?: {
      multiple?: boolean;
      types?: { description?: string; accept: Record<string, string[]> }[];
      excludeAcceptAllOption?: boolean;
    }) => Promise<PickedFileHandle[]>;
  }).showOpenFilePicker;

  if (picker) {
    try {
      const handles = await picker.call(window, {
        multiple: true,
        types: [{ description, accept: { [acceptMime]: extensions } }],
      });
      const picked: PickedLocalMedia[] = [];
      for (const handle of handles) {
        const file = await handle.getFile();
        picked.push({ file, handle });
      }
      return picked;
    } catch (error) {
      if (error instanceof DOMException && error.name === 'AbortError') return [];
      // Fall through to standard file input when File System Access fails
    }
  }

  return new Promise((resolve) => {
    const input = document.createElement('input');
    input.type = 'file';
    input.multiple = true;
    input.accept = extensions.join(',');
    input.onchange = () => {
      const files = Array.from(input.files ?? []);
      resolve(files.map((file) => ({ file })));
    };
    input.oncancel = () => resolve([]);
    input.click();
  });
}

export function createMediaId(): string {
  return `med-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}

export function formatVideoDuration(seconds?: number): string {
  if (!seconds || !Number.isFinite(seconds) || seconds <= 0) return '';
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

export async function captureVideoPoster(url: string): Promise<{ posterUrl?: string; duration?: number }> {
  if (typeof document === 'undefined' || !url) return {};
  return new Promise((resolve) => {
    const video = document.createElement('video');
    video.muted = true;
    video.playsInline = true;
    video.preload = 'auto';
    if (/^https?:\/\//i.test(url)) {
      try {
        if (new URL(url).origin !== window.location.origin) {
          video.crossOrigin = 'anonymous';
        }
      } catch {
        // Ignore URL parse error
      }
    }
    let settled = false;
    const cleanup = () => {
      video.pause();
      video.removeAttribute('src');
      video.load();
    };
    const done = (result: { posterUrl?: string; duration?: number }) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      cleanup();
      resolve(result);
    };
    const timer = setTimeout(() => done({}), 8000);

    const captureFrame = () => {
      const duration = Number.isFinite(video.duration) && video.duration > 0 ? video.duration : undefined;
      const vw = video.videoWidth;
      const vh = video.videoHeight;
      if (!vw || !vh) {
        done({ duration });
        return;
      }
      const maxEdge = 480;
      const ratio = Math.min(1, maxEdge / Math.max(vw, vh));
      const canvas = document.createElement('canvas');
      canvas.width = Math.max(1, Math.round(vw * ratio));
      canvas.height = Math.max(1, Math.round(vh * ratio));
      const ctx = canvas.getContext('2d');
      if (!ctx) {
        done({ duration });
        return;
      }
      try {
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        canvas.toBlob(
          (blob) => {
            if (blob) done({ posterUrl: URL.createObjectURL(blob), duration });
            else done({ duration });
          },
          'image/jpeg',
          0.82,
        );
      } catch {
        // Cross-origin tainted canvas fallback
        done({ duration });
      }
    };

    video.addEventListener(
      'loadeddata',
      () => {
        const hasFiniteDuration = Number.isFinite(video.duration) && video.duration > 0;
        const targetTime = hasFiniteDuration ? Math.min(0.5, video.duration * 0.1) : 0;
        if (targetTime > 0.05) {
          let seekDone = false;
          const fallbackTimer = setTimeout(() => {
            if (!seekDone) captureFrame();
          }, 1200);
          video.addEventListener(
            'seeked',
            () => {
              seekDone = true;
              clearTimeout(fallbackTimer);
              captureFrame();
            },
            { once: true },
          );
          try {
            video.currentTime = targetTime;
          } catch {
            clearTimeout(fallbackTimer);
            captureFrame();
          }
        } else {
          captureFrame();
        }
      },
      { once: true },
    );
    video.addEventListener('error', () => done({}), { once: true });
    video.src = url;
  });
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1', '[::1]']);
const SERVICE_PATH_PREFIXES = [
  '/api/',
  '/gaussian-resources/',
  '/streaming-resources/',
  '/merge-resources/',
  '/gaussian-editor-resources/',
];

export function normalizeRuntimeMediaUrl(rawUrl: string): string {
  const trimmed = rawUrl.trim();
  if (!trimmed || trimmed.startsWith('/')) return trimmed;
  try {
    const parsed = new URL(trimmed);
    const host = parsed.hostname.toLowerCase();
    if (
      (parsed.protocol === 'http:' || parsed.protocol === 'https:') &&
      LOOPBACK_HOSTS.has(host) &&
      SERVICE_PATH_PREFIXES.some((prefix) => parsed.pathname.startsWith(prefix))
    ) {
      return `${parsed.pathname}${parsed.search}${parsed.hash}`;
    }
  } catch {
    // Keep original string if not a valid absolute URL
  }
  return trimmed;
}

function decodeBase64UrlToUtf8(encoded: string): string | null {
  try {
    const normalized = encoded.replace(/-/g, '+').replace(/_/g, '/');
    const padLen = (4 - (normalized.length % 4)) % 4;
    const padded = normalized + '='.repeat(padLen);
    if (typeof atob === 'function') {
      const binary = atob(padded);
      const bytes = Uint8Array.from(binary, (c) => c.charCodeAt(0));
      return new TextDecoder().decode(bytes);
    }
    return Buffer.from(padded, 'base64').toString('utf8');
  } catch {
    return null;
  }
}

export function extractHostSourceFromMediaUrl(
  rawUrl: string,
): { rootId: string; relativePath: string } | null {
  const normalized = normalizeRuntimeMediaUrl(rawUrl);
  let pathname = normalized;
  if (!pathname.startsWith('/')) {
    try {
      pathname = new URL(normalized).pathname;
    } catch {
      return null;
    }
  }
  const match = pathname.match(/^\/api\/v2\/sources\/media\/([^/?#]+)$/);
  if (!match) return null;
  const ticket = match[1];
  const dotIdx = ticket.indexOf('.');
  if (dotIdx <= 0) return null;
  const decoded = decodeBase64UrlToUtf8(ticket.slice(0, dotIdx));
  if (!decoded) return null;
  try {
    const payload = JSON.parse(decoded) as { r?: unknown; p?: unknown };
    if (typeof payload.r === 'string' && payload.r && typeof payload.p === 'string' && payload.p) {
      return { rootId: payload.r, relativePath: payload.p };
    }
  } catch {
    // Ignore malformed payload
  }
  return null;
}

export function isTransientMediaFetchError(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : String(err ?? '');
  return /failed to fetch|networkerror|load failed|fetch failed|econnrefused|http\s*(502|503|504)\b/i.test(msg);
}

export function formatMediaErrorMessage(err: unknown): string {
  if (isTransientMediaFetchError(err)) {
    return '本地媒体服务暂不可达（服务可能正在重启或端口已变更），可点击重试或绑定本地目录直接读取';
  }
  if (err instanceof Error && err.message.trim()) return err.message.trim();
  return '主机媒体加载失败';
}

export function supportsDirectoryPicker(): boolean {
  return (
    typeof window !== 'undefined' &&
    typeof (window as unknown as { showDirectoryPicker?: unknown }).showDirectoryPicker === 'function'
  );
}

export async function pickHostRootDirectory(): Promise<PickedDirectoryHandle | null> {
  const picker = (window as unknown as {
    showDirectoryPicker?: (opts?: { mode?: 'read' | 'readwrite' }) => Promise<PickedDirectoryHandle>;
  }).showDirectoryPicker;
  if (!picker) return null;
  try {
    return await picker.call(window, { mode: 'read' });
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null;
    throw error;
  }
}

export function splitSafeRelativePath(relativePath: string): string[] | null {
  const parts = relativePath
    .replace(/\\/g, '/')
    .split('/')
    .map((p) => p.trim())
    .filter(Boolean);
  if (!parts.length) return null;
  if (parts.some((p) => p === '.' || p === '..')) return null;
  return parts;
}

export async function resolveFileFromDirectoryHandle(
  dirHandle: PickedDirectoryHandle,
  relativePath: string,
): Promise<File> {
  const parts = splitSafeRelativePath(relativePath);
  if (!parts) {
    throw new Error('相对路径格式无效');
  }
  let current: PickedDirectoryHandle = dirHandle;
  for (let i = 0; i < parts.length - 1; i++) {
    if (typeof current.getDirectoryHandle !== 'function') {
      throw new Error('当前浏览器不支持按路径读取子目录');
    }
    current = await current.getDirectoryHandle(parts[i]);
  }
  if (typeof current.getFileHandle !== 'function') {
    throw new Error('当前浏览器不支持按路径读取文件');
  }
  const fileHandle = await current.getFileHandle(parts[parts.length - 1]);
  return fileHandle.getFile();
}
