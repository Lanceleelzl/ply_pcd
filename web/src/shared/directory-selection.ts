export interface PickedFileHandle {
  kind: 'file';
  name: string;
  getFile(): Promise<File>;
  queryPermission?(descriptor?: { mode?: 'read' | 'readwrite' }): Promise<PermissionState>;
  requestPermission?(descriptor?: { mode?: 'read' | 'readwrite' }): Promise<PermissionState>;
}

export interface PickedDirectoryHandle {
  kind: 'directory';
  name: string;
  values(): AsyncIterableIterator<PickedFileHandle | PickedDirectoryHandle>;
  getFileHandle?(name: string): Promise<PickedFileHandle>;
  getDirectoryHandle?(name: string): Promise<PickedDirectoryHandle>;
  queryPermission?(descriptor?: { mode?: 'read' | 'readwrite' }): Promise<PermissionState>;
  requestPermission?(descriptor?: { mode?: 'read' | 'readwrite' }): Promise<PermissionState>;
}

export type PickedHandle = PickedFileHandle | PickedDirectoryHandle;

export async function ensureHandlePermission(handle: PickedHandle): Promise<boolean> {
  try {
    if (typeof handle.queryPermission === 'function') {
      const current = await handle.queryPermission({ mode: 'read' });
      if (current === 'granted') return true;
    }
    if (typeof handle.requestPermission === 'function') {
      const next = await handle.requestPermission({ mode: 'read' });
      return next === 'granted';
    }
    return true;
  } catch {
    return false;
  }
}

export async function collectDirectoryFiles(
  directory: PickedDirectoryHandle,
  prefix: string,
  files: File[],
  paths: string[],
  onProgress?: (scannedCount: number) => void,
): Promise<void> {
  const fileTasks: { handle: PickedFileHandle; path: string }[] = [];
  const walk = async (dir: PickedDirectoryHandle, currentPrefix: string): Promise<void> => {
    const entries: (PickedFileHandle | PickedDirectoryHandle)[] = [];
    for await (const entry of dir.values()) entries.push(entry);
    entries.sort((left, right) => left.name.localeCompare(right.name));
    for (const entry of entries) {
      const relative = `${currentPrefix}/${entry.name}`;
      if (entry.kind === 'file') {
        fileTasks.push({ handle: entry, path: relative });
      } else {
        await walk(entry, relative);
      }
    }
  };

  await walk(directory, prefix);
  if (!fileTasks.length) return;

  // Fetch File metadata concurrently in batches to eliminate serial IPC bottleneck
  const CONCURRENCY = 32;
  const resolved = new Array<File>(fileTasks.length);
  let nextIndex = 0;
  let completed = 0;
  const worker = async () => {
    while (true) {
      const idx = nextIndex++;
      if (idx >= fileTasks.length) return;
      resolved[idx] = await fileTasks[idx].handle.getFile();
      completed++;
      if (onProgress && (completed === fileTasks.length || completed % 64 === 0)) {
        onProgress(completed);
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, fileTasks.length) }, worker));

  for (let i = 0; i < fileTasks.length; i++) {
    files.push(resolved[i]);
    paths.push(fileTasks[i].path);
  }
}

export async function pickFile(
  options: { description: string; extensions: string[] },
  fallback: () => void,
): Promise<{ file: File; handle: PickedFileHandle } | null> {
  const picker = (window as unknown as {
    showOpenFilePicker?: (opts?: {
      multiple?: boolean;
      types?: { description?: string; accept: Record<string, string[]> }[];
      excludeAcceptAllOption?: boolean;
    }) => Promise<PickedFileHandle[]>;
  }).showOpenFilePicker;
  if (!picker) {
    fallback();
    return null;
  }
  try {
    const [handle] = await picker.call(window, {
      multiple: false,
      types: [{ description: options.description, accept: { 'application/octet-stream': options.extensions } }],
    });
    if (!handle) return null;
    const file = await handle.getFile();
    return { file, handle };
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null;
    fallback();
    return null;
  }
}

export async function pickDirectoryHandle(fallback: () => void): Promise<PickedDirectoryHandle | null> {
  const picker = (window as unknown as {
    showDirectoryPicker?: () => Promise<PickedDirectoryHandle>;
  }).showDirectoryPicker;
  if (!picker) {
    fallback();
    return null;
  }
  try {
    return await picker.call(window);
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null;
    throw error;
  }
}

export async function pickDirectory(
  fallback: () => void,
  onProgress?: (scannedCount: number, directoryName: string) => void,
): Promise<{
  name: string; files: File[]; paths: string[]; handle: PickedDirectoryHandle;
} | null> {
  const directory = await pickDirectoryHandle(fallback);
  if (!directory) return null;
  onProgress?.(0, directory.name);
  const files: File[] = [];
  const paths: string[] = [];
  await collectDirectoryFiles(directory, directory.name, files, paths, (count) => {
    onProgress?.(count, directory.name);
  });
  return { name: directory.name, files, paths, handle: directory };
}
