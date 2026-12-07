import type { PickedFileHandle } from '../../shared/directory-selection';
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
