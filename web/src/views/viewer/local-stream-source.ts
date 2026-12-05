import type { PickedDirectoryHandle, PickedFileHandle } from '../../shared/directory-selection';
import type { ModelFile } from './local-model';
import type { GeoOrigin } from './viewer-origin';

export const LOCAL_DIR_SCHEME = 'local-dir://';

export function isLocalDirUrl(url?: string | null): url is string {
  return typeof url === 'string' && url.startsWith(LOCAL_DIR_SCHEME);
}

interface LocalDirMount {
  id: string;
  root: PickedDirectoryHandle;
  dirCache: Map<string, Promise<PickedDirectoryHandle>>;
  fileCache: Map<string, Promise<PickedFileHandle>>;
  urlCache: Map<string, Promise<string>>;
  createdUrls: string[];
  released: boolean;
}

let nextMountSeq = 1;
const activeMounts = new Map<string, LocalDirMount>();

function normalizeRelativePath(raw: string): string {
  const cleaned = raw.replace(/\\/g, '/').replace(/^\.\//, '');
  if (!cleaned || cleaned.includes(':') || cleaned.startsWith('/')) {
    throw new Error('无效的资源路径：' + raw);
  }
  const parts = cleaned.split('/').filter(Boolean);
  if (!parts.length || parts.some((p) => p === '..' || p === '.')) {
    throw new Error('无效的资源路径：' + raw);
  }
  return parts.join('/');
}

function joinRelative(baseFile: string, childName: string): string {
  const slash = baseFile.lastIndexOf('/');
  const dir = slash >= 0 ? baseFile.slice(0, slash + 1) : '';
  return normalizeRelativePath(dir + childName.replace(/^\.\//, ''));
}

function basename(p: string): string {
  const i = p.lastIndexOf('/');
  return i >= 0 ? p.slice(i + 1) : p;
}

function encodeVirtualUrl(mountId: string, relativePath: string): string {
  const encoded = relativePath
    .split('/')
    .map((seg) => encodeURIComponent(seg))
    .join('/');
  return `${LOCAL_DIR_SCHEME}${mountId}/${encoded}`;
}

function parseVirtualUrl(url: string): { mountId: string; relativePath: string } | null {
  if (!isLocalDirUrl(url)) return null;
  const withoutHash = url.split('#')[0];
  const rest = withoutHash.slice(LOCAL_DIR_SCHEME.length);
  const slash = rest.indexOf('/');
  if (slash <= 0) return null;
  const mountId = rest.slice(0, slash);
  const rawPath = rest.slice(slash + 1);
  if (!rawPath) return null;
  const decoded = rawPath
    .split('/')
    .map((seg) => decodeURIComponent(seg))
    .join('/');
  return { mountId, relativePath: normalizeRelativePath(decoded) };
}

async function getChildDirectory(parent: PickedDirectoryHandle, name: string): Promise<PickedDirectoryHandle> {
  if (typeof parent.getDirectoryHandle === 'function') {
    return parent.getDirectoryHandle(name);
  }
  for await (const entry of parent.values()) {
    if (entry.kind === 'directory' && entry.name === name) return entry;
  }
  throw new Error(`缺少本地目录：${name}`);
}

async function getChildFile(parent: PickedDirectoryHandle, name: string): Promise<PickedFileHandle> {
  if (typeof parent.getFileHandle === 'function') {
    return parent.getFileHandle(name);
  }
  for await (const entry of parent.values()) {
    if (entry.kind === 'file' && entry.name === name) return entry;
  }
  throw new Error(`缺少本地文件：${name}`);
}

function resolveDirectoryHandle(mount: LocalDirMount, dirPath: string): Promise<PickedDirectoryHandle> {
  if (!dirPath) return Promise.resolve(mount.root);
  const cached = mount.dirCache.get(dirPath);
  if (cached) return cached;
  const slash = dirPath.lastIndexOf('/');
  const parentPath = slash >= 0 ? dirPath.slice(0, slash) : '';
  const name = slash >= 0 ? dirPath.slice(slash + 1) : dirPath;
  const promise = resolveDirectoryHandle(mount, parentPath).then((parent) => getChildDirectory(parent, name));
  mount.dirCache.set(dirPath, promise);
  return promise;
}

function resolveFileHandle(mount: LocalDirMount, relativePath: string): Promise<PickedFileHandle> {
  const cached = mount.fileCache.get(relativePath);
  if (cached) return cached;
  const slash = relativePath.lastIndexOf('/');
  const dirPath = slash >= 0 ? relativePath.slice(0, slash) : '';
  const name = slash >= 0 ? relativePath.slice(slash + 1) : relativePath;
  const promise = resolveDirectoryHandle(mount, dirPath).then((dir) => getChildFile(dir, name));
  mount.fileCache.set(relativePath, promise);
  return promise;
}

function createTrackedBlobUrl(mount: LocalDirMount, blob: Blob, path: string): string {
  if (mount.released) throw new Error('本地流式目录已卸载');
  const url = URL.createObjectURL(blob);
  mount.createdUrls.push(url);
  return `${url}#/${encodeURIComponent(basename(path))}`;
}

async function resolveMountResourceUrl(mount: LocalDirMount, relativePath: string): Promise<string> {
  if (mount.released) throw new Error('本地流式目录已卸载');
  const cached = mount.urlCache.get(relativePath);
  if (cached) return cached;

  const task = (async () => {
    const fileHandle = await resolveFileHandle(mount, relativePath);
    const file = await fileHandle.getFile();
    if (mount.released) throw new Error('本地流式目录已卸载');
    if (basename(relativePath).toLowerCase() === 'meta.json') {
      const meta = JSON.parse(await file.text());
      for (const item of [meta.means, meta.scales, meta.quats, meta.sh0, meta.shN, ...(meta.blind ?? [])]) {
        if (Array.isArray(item?.files)) {
          item.files = await Promise.all(
            item.files.map(async (name: string) => {
              if (!/\.webp$/i.test(name)) throw new Error('不支持的资源类型：' + name);
              const nextPath = joinRelative(relativePath, name);
              return resolveMountResourceUrl(mount, nextPath);
            }),
          );
        }
      }
      return createTrackedBlobUrl(
        mount,
        new Blob([JSON.stringify(meta)], { type: 'application/json' }),
        relativePath,
      );
    }
    return createTrackedBlobUrl(mount, file, relativePath);
  })();

  mount.urlCache.set(relativePath, task);
  task.catch(() => {
    if (mount.urlCache.get(relativePath) === task) {
      mount.urlCache.delete(relativePath);
    }
  });
  return task;
}

export async function resolveLocalDirAssetUrl(virtualUrl: string): Promise<string> {
  const parsed = parseVirtualUrl(virtualUrl);
  if (!parsed) throw new Error('无效的本地流式地址：' + virtualUrl);
  const mount = activeMounts.get(parsed.mountId);
  if (!mount || mount.released) throw new Error('本地流式目录已卸载或不存在');
  return resolveMountResourceUrl(mount, parsed.relativePath);
}

export function releaseLocalDirMount(mountId?: string) {
  if (!mountId) return;
  const mount = activeMounts.get(mountId);
  if (!mount) return;
  mount.released = true;
  activeMounts.delete(mountId);
  for (const url of mount.createdUrls) {
    URL.revokeObjectURL(url);
  }
  mount.createdUrls.length = 0;
  mount.dirCache.clear();
  mount.fileCache.clear();
  mount.urlCache.clear();
}

async function listTopLevel(dir: PickedDirectoryHandle): Promise<{
  files: PickedFileHandle[];
  dirs: PickedDirectoryHandle[];
}> {
  const files: PickedFileHandle[] = [];
  const dirs: PickedDirectoryHandle[] = [];
  for await (const entry of dir.values()) {
    if (entry.kind === 'file') files.push(entry);
    else dirs.push(entry);
  }
  return { files, dirs };
}

function extractCoordinateManifestOrigin(
  manifest: Record<string, unknown>,
  index: { lodLevels?: number; tree?: { children?: unknown[]; lods?: Record<string, { count: number }> } },
): GeoOrigin {
  const levels = manifest.levels;
  if (
    manifest.schema_version !== 1 ||
    manifest.result_format !== 'streamed_sog' ||
    !Array.isArray(levels) ||
    !levels.length ||
    levels.length !== index.lodLevels
  ) {
    throw new Error('坐标说明与流式索引不匹配');
  }
  const counts = Array<number>(index.lodLevels).fill(0);
  const stack: Array<{ children?: unknown[]; lods?: Record<string, { count: number }> }> = index.tree ? [index.tree] : [];
  while (stack.length) {
    const node = stack.pop()!;
    if (Array.isArray(node.children)) {
      for (const child of node.children) {
        if (child && typeof child === 'object') {
          stack.push(child as { children?: unknown[]; lods?: Record<string, { count: number }> });
        }
      }
    }
    for (const [lod, info] of Object.entries(node.lods ?? {})) {
      counts[Number(lod)] += info.count;
    }
  }
  let shared: GeoOrigin | undefined;
  const isTriple = (v: unknown): v is [number, number, number] =>
    Array.isArray(v) &&
    v.length === 3 &&
    v.every((n) => (typeof n === 'number' || (typeof n === 'string' && n.trim())) && Number.isFinite(Number(n)));
  for (let i = 0; i < levels.length; i++) {
    const level = levels[i] as Record<string, unknown>;
    const hints = level.result_ply_coordinate_hints as Record<string, unknown> | undefined;
    if (
      level.streamed_lod !== i ||
      level.result_gaussians !== counts[i] ||
      !['source', 'embedded'].includes(String(level.coordinate_mode)) ||
      !Number.isInteger(Number(hints?.epsg)) ||
      !isTriple(hints?.offset) ||
      !isTriple(hints?.shift) ||
      !hints.shift.every((n) => Number(n) === 0) ||
      !isTriple(hints?.scale) ||
      !hints.scale.every((n) => Number(n) === 1)
    ) {
      throw new Error('坐标说明中存在无法还原的层级');
    }
    const value: GeoOrigin = {
      epsg: Number(hints.epsg),
      offset: hints.offset.map(Number) as [number, number, number],
    };
    if (shared && (shared.epsg !== value.epsg || shared.offset.some((n, j) => n !== value.offset[j]))) {
      throw new Error('各 LOD 层的地理原点不一致');
    }
    shared = value;
  }
  if (!shared) throw new Error('坐标说明未包含有效地理原点');
  return shared;
}

export async function openLazyStreamDirectory(
  directory: PickedDirectoryHandle,
  urls: string[],
  signal: AbortSignal,
  onOrigin: (origin: GeoOrigin) => void,
  onLocationMissing?: (reason: string) => void,
  onFormat?: (format: string) => void,
): Promise<{ model: ModelFile; mountId: string } | null> {
  signal.throwIfAborted();
  let targetDir = directory;
  let top = await listTopLevel(targetDir);
  signal.throwIfAborted();

  const findLazyEntries = (files: PickedFileHandle[]) =>
    files.filter((f) => /^(lod-meta\.json|.*\.lcc2)$/i.test(f.name));
  const findOtherEntries = (files: PickedFileHandle[]) =>
    files.filter((f) => /\.lcc$/i.test(f.name));

  let lazyEntries = findLazyEntries(top.files);
  if (!lazyEntries.length && !findOtherEntries(top.files).length && top.files.length === 0 && top.dirs.length === 1) {
    targetDir = top.dirs[0];
    top = await listTopLevel(targetDir);
    signal.throwIfAborted();
    lazyEntries = findLazyEntries(top.files);
  }

  if (lazyEntries.length !== 1 || findOtherEntries(top.files).length > 0) {
    return null;
  }

  const entryHandle = lazyEntries[0];
  const entryName = entryHandle.name;
  const isLodMeta = entryName.toLowerCase() === 'lod-meta.json';
  onFormat?.(isLodMeta ? '流式 SOG' : 'LCC2');

  const entryFile = await entryHandle.getFile();
  signal.throwIfAborted();

  const mountId = String(nextMountSeq++);
  const mount: LocalDirMount = {
    id: mountId,
    root: targetDir,
    dirCache: new Map(),
    fileCache: new Map(),
    urlCache: new Map(),
    createdUrls: [],
    released: false,
  };
  activeMounts.set(mountId, mount);

  try {
    const entryText = await entryFile.text();
    signal.throwIfAborted();
    const meta = JSON.parse(entryText);

    const readEmbeddedOrigin = (obj: Record<string, unknown>): GeoOrigin | undefined => {
      const epsg = Number(obj.epsg);
      const offset = obj.offset;
      if (
        Number.isInteger(epsg) &&
        Array.isArray(offset) &&
        offset.length === 3 &&
        offset.every((n) => typeof n === 'number' && Number.isFinite(n))
      ) {
        return { epsg, offset: [offset[0], offset[1], offset[2]] };
      }
      return undefined;
    };
    let origin = readEmbeddedOrigin(meta);
    if (!origin && isLodMeta) {
      const sidecarHandle = top.files.find((f) => f.name === 'coordinate-manifest.json');
      if (sidecarHandle) {
        try {
          const sidecarFile = await sidecarHandle.getFile();
          const manifest = JSON.parse(await sidecarFile.text());
          origin = extractCoordinateManifestOrigin(manifest, meta);
        } catch (error) {
          signal.throwIfAborted();
          onLocationMissing?.(String(error));
        }
      } else {
        onLocationMissing?.('流式索引未记录地理原点');
      }
    }
    if (origin) onOrigin(origin);

    let environment: ModelFile['environment'];
    if (isLodMeta) {
      if (!Array.isArray(meta.filenames)) throw new Error('流式索引缺少 filenames 列表');
      meta.filenames = meta.filenames.map((name: string) => {
        if (!/(?:^|\/)meta\.json$|\.sog$/i.test(name)) throw new Error('不支持的资源类型：' + name);
        return encodeVirtualUrl(mountId, normalizeRelativePath(name));
      });
      if (typeof meta.environment === 'string' && meta.environment) {
        if (!/(?:^|\/)meta\.json$|\.sog$/i.test(meta.environment)) {
          throw new Error('不支持的环境资源类型：' + meta.environment);
        }
        meta.environment = encodeVirtualUrl(mountId, normalizeRelativePath(meta.environment));
      }
    } else {
      const envIndex = meta.root?.data?.env?.name;
      const rawEnvName = Array.isArray(meta.root?.splatFiles) ? meta.root.splatFiles[envIndex] : undefined;
      if (!Array.isArray(meta.root?.splatFiles)) throw new Error('LCC2 索引缺少 splatFiles 列表');
      meta.root.splatFiles = meta.root.splatFiles.map((name: string) => {
        if (!/\.(sog|ply)$/i.test(name)) throw new Error('不支持的资源类型：' + name);
        return encodeVirtualUrl(mountId, normalizeRelativePath(name));
      });
      if (typeof rawEnvName === 'string') {
        environment = { filename: basename(rawEnvName), url: meta.root.splatFiles[envIndex] };
        delete meta.root.data.env;
      }
    }

    const entryBlobUrl = URL.createObjectURL(new Blob([JSON.stringify(meta)], { type: 'application/json' }));
    urls.push(entryBlobUrl);
    return {
      mountId,
      model: {
        filename: entryName,
        url: `${entryBlobUrl}#/${encodeURIComponent(entryName)}`,
        environment,
      },
    };
  } catch (error) {
    releaseLocalDirMount(mountId);
    throw error;
  }
}
