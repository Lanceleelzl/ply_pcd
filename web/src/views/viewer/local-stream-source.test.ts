import assert from 'node:assert/strict';
import { test } from 'node:test';
import type { PickedDirectoryHandle, PickedFileHandle } from '../../shared/directory-selection.ts';
import {
  isLocalDirUrl,
  openLazyStreamDirectory,
  releaseLocalDirMount,
  resolveLocalDirAssetUrl,
} from './local-stream-source.ts';
import type { GeoOrigin } from './viewer-origin.ts';

function mockFile(name: string, content: string, onRead?: () => void): PickedFileHandle {
  return {
    kind: 'file',
    name,
    async getFile() {
      onRead?.();
      return new File([content], name, { type: 'application/octet-stream' });
    },
  };
}

function mockDir(name: string, entries: (PickedFileHandle | PickedDirectoryHandle)[]): PickedDirectoryHandle {
  const byName = new Map(entries.map((e) => [e.name, e]));
  return {
    kind: 'directory',
    name,
    async *values() {
      for (const e of entries) yield e;
    },
    async getFileHandle(childName: string) {
      const hit = byName.get(childName);
      if (!hit || hit.kind !== 'file') throw new Error('NotFound: ' + childName);
      return hit;
    },
    async getDirectoryHandle(childName: string) {
      const hit = byName.get(childName);
      if (!hit || hit.kind !== 'directory') throw new Error('NotFound: ' + childName);
      return hit;
    },
  };
}

test('openLazyStreamDirectory reads only lod-meta.json up front and resolves chunks strictly on demand', async () => {
  let chunkReads = 0;
  let webpReads = 0;
  const chunkFiles = Array.from({ length: 200 }, (_, i) =>
    mockFile(`chunk_${i}.sog`, `sog-bytes-${i}`, () => {
      chunkReads++;
    }),
  );
  const unpackedDir = mockDir('tile_0', [
    mockFile(
      'meta.json',
      JSON.stringify({
        version: 2,
        means: { files: ['means_l.webp', 'means_u.webp'] },
        scales: { files: ['scales.webp'] },
      }),
    ),
    mockFile('means_l.webp', 'w1', () => {
      webpReads++;
    }),
    mockFile('means_u.webp', 'w2', () => {
      webpReads++;
    }),
    mockFile('scales.webp', 'w3', () => {
      webpReads++;
    }),
  ]);
  const lodMeta = {
    lodLevels: 2,
    epsg: 4549,
    offset: [552387.2128, 3080092.8966, 207.9082],
    filenames: ['chunks/chunk_0.sog', 'chunks/chunk_199.sog', 'tile_0/meta.json'],
    tree: { bound: { min: [0, 0, 0], max: [1, 1, 1] }, lods: { 0: { file: 0, count: 100 } } },
  };
  const root = mockDir('stream-scene', [
    mockFile('lod-meta.json', JSON.stringify(lodMeta)),
    mockDir('chunks', chunkFiles),
    unpackedDir,
  ]);

  const urls: string[] = [];
  let capturedOrigin: GeoOrigin | undefined;
  let capturedFormat = '';
  const opened = await openLazyStreamDirectory(
    root,
    urls,
    new AbortController().signal,
    (o) => {
      capturedOrigin = o;
    },
    undefined,
    (fmt) => {
      capturedFormat = fmt;
    },
  );

  assert.ok(opened);
  assert.equal(capturedFormat, '流式 SOG');
  assert.deepEqual(capturedOrigin, { epsg: 4549, offset: [552387.2128, 3080092.8966, 207.9082] });
  // Zero chunks or webps were read during open!
  assert.equal(chunkReads, 0);
  assert.equal(webpReads, 0);

  // Verify rewritten lod-meta.json uses local-dir:// URLs
  const rewritten = await (await fetch(opened.model.url.split('#')[0])).json();
  assert.equal(rewritten.filenames.length, 3);
  assert.ok(rewritten.filenames.every((u: string) => isLocalDirUrl(u)));

  // Resolve a single .sog chunk on demand
  const url0 = await resolveLocalDirAssetUrl(rewritten.filenames[0]);
  assert.ok(url0.startsWith('blob:'));
  assert.equal(chunkReads, 1);
  // Second resolve hits cache
  const url0Again = await resolveLocalDirAssetUrl(rewritten.filenames[0]);
  assert.equal(url0Again, url0);
  assert.equal(chunkReads, 1);

  // Resolve an unpacked meta.json chunk on demand (fetches its webps)
  const tileMetaUrl = await resolveLocalDirAssetUrl(rewritten.filenames[2]);
  assert.equal(webpReads, 3);
  const tileMeta = await (await fetch(tileMetaUrl.split('#')[0])).json();
  assert.ok(tileMeta.means.files.every((u: string) => u.startsWith('blob:')));

  // Cleanup releases mount
  releaseLocalDirMount(opened.mountId);
  await assert.rejects(() => resolveLocalDirAssetUrl(rewritten.filenames[1]));
  for (const u of urls) URL.revokeObjectURL(u);
});

test('openLazyStreamDirectory returns null for non-stream directories so caller falls back cleanly', async () => {
  const root = mockDir('single-ply', [mockFile('model.ply', 'ply')]);
  const opened = await openLazyStreamDirectory(root, [], new AbortController().signal, () => {});
  assert.equal(opened, null);
});
