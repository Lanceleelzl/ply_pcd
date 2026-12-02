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
): Promise<void> {
  const entries: (PickedFileHandle | PickedDirectoryHandle)[] = [];
  for await (const entry of directory.values()) entries.push(entry);
  entries.sort((left, right) => left.name.localeCompare(right.name));
  for (const entry of entries) {
    const relative = `${prefix}/${entry.name}`;
    if (entry.kind === 'file') {
      files.push(await entry.getFile());
      paths.push(relative);
    } else {
      await collectDirectoryFiles(entry, relative, files, paths);
    }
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

export async function pickDirectory(fallback: () => void): Promise<{
  name: string; files: File[]; paths: string[]; handle: PickedDirectoryHandle;
} | null> {
  const picker = (window as unknown as {
    showDirectoryPicker?: () => Promise<PickedDirectoryHandle>;
  }).showDirectoryPicker;
  if (!picker) {
    fallback();
    return null;
  }
  try {
    const directory = await picker.call(window);
    const files: File[] = [];
    const paths: string[] = [];
    await collectDirectoryFiles(directory, directory.name, files, paths);
    return { name: directory.name, files, paths, handle: directory };
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') return null;
    throw error;
  }
}
