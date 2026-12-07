import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  extractHostSourceFromMediaUrl,
  formatMediaErrorMessage,
  isTransientMediaFetchError,
  normalizeRuntimeMediaUrl,
  resolveFileFromDirectoryHandle,
  splitSafeRelativePath,
} from './annotation-media.ts';
import type { PickedDirectoryHandle, PickedFileHandle } from '../../shared/directory-selection.ts';

function encodePayload(obj: Record<string, unknown>): string {
  return Buffer.from(JSON.stringify(obj), 'utf8').toString('base64url');
}

test('normalizeRuntimeMediaUrl strips loopback origin when service port changed', () => {
  assert.equal(
    normalizeRuntimeMediaUrl('http://127.0.0.1:8865/api/v2/sources/media/abc.def?x=1'),
    '/api/v2/sources/media/abc.def?x=1',
  );
  assert.equal(
    normalizeRuntimeMediaUrl('http://localhost:5273/api/v2/sources/media/abc.def'),
    '/api/v2/sources/media/abc.def',
  );
  assert.equal(
    normalizeRuntimeMediaUrl('/api/v2/sources/media/abc.def'),
    '/api/v2/sources/media/abc.def',
  );
  // External URLs and non-service paths are preserved untouched
  assert.equal(
    normalizeRuntimeMediaUrl('https://cdn.example.com/images/a.jpg'),
    'https://cdn.example.com/images/a.jpg',
  );
  assert.equal(
    normalizeRuntimeMediaUrl('http://127.0.0.1:9999/other/file.jpg'),
    'http://127.0.0.1:9999/other/file.jpg',
  );
});

test('extractHostSourceFromMediaUrl recovers rootId and relativePath from relative or old-port ticket URLs', () => {
  const payload = encodePayload({ r: 'geosvwork', p: '巡检/塔基01.jpg', e: 1700000000 });
  const ticketUrl = `http://127.0.0.1:8865/api/v2/sources/media/${payload}.fakesig`;
  assert.deepEqual(extractHostSourceFromMediaUrl(ticketUrl), {
    rootId: 'geosvwork',
    relativePath: '巡检/塔基01.jpg',
  });
  assert.deepEqual(extractHostSourceFromMediaUrl(`/api/v2/sources/media/${payload}.fakesig`), {
    rootId: 'geosvwork',
    relativePath: '巡检/塔基01.jpg',
  });
  assert.equal(extractHostSourceFromMediaUrl('https://cdn.example.com/photo.jpg'), null);
  assert.equal(extractHostSourceFromMediaUrl('/api/v2/sources/media/invalid'), null);
});

test('isTransientMediaFetchError and formatMediaErrorMessage handle network and proxy failures', () => {
  assert.equal(isTransientMediaFetchError(new TypeError('Failed to fetch')), true);
  assert.equal(isTransientMediaFetchError(new Error('HTTP 502')), true);
  assert.equal(isTransientMediaFetchError(new Error('HTTP 403')), false);
  assert.match(formatMediaErrorMessage(new TypeError('Failed to fetch')), /本地媒体服务暂不可达/);
  assert.equal(formatMediaErrorMessage(new Error('文件不存在')), '文件不存在');
});

test('splitSafeRelativePath normalizes slashes and blocks traversal segments', () => {
  assert.deepEqual(splitSafeRelativePath('巡检/2026\\塔基01.jpg'), ['巡检', '2026', '塔基01.jpg']);
  assert.equal(splitSafeRelativePath(''), null);
  assert.equal(splitSafeRelativePath('../secret.jpg'), null);
  assert.equal(splitSafeRelativePath('a/./b.jpg'), null);
  assert.equal(splitSafeRelativePath('a/../b.jpg'), null);
});

test('resolveFileFromDirectoryHandle traverses nested folders by relative path', async () => {
  const fakeFile = new File(['hello'], '塔基01.jpg', { type: 'image/jpeg' });
  const fileHandle: PickedFileHandle = {
    kind: 'file',
    name: '塔基01.jpg',
    async getFile() {
      return fakeFile;
    },
  };
  const subDir: PickedDirectoryHandle = {
    kind: 'directory',
    name: '巡检',
    async *values() {},
    async getFileHandle(name: string) {
      if (name === '塔基01.jpg') return fileHandle;
      throw new Error('NotFoundError');
    },
  };
  const rootDir: PickedDirectoryHandle = {
    kind: 'directory',
    name: 'GeosvWork',
    async *values() {},
    async getDirectoryHandle(name: string) {
      if (name === '巡检') return subDir;
      throw new Error('NotFoundError');
    },
  };

  const resolved = await resolveFileFromDirectoryHandle(rootDir, '巡检/塔基01.jpg');
  assert.equal(resolved, fakeFile);
  await assert.rejects(() => resolveFileFromDirectoryHandle(rootDir, '../escape.jpg'), /相对路径格式无效/);
  await assert.rejects(() => resolveFileFromDirectoryHandle(rootDir, '巡检/missing.jpg'), /NotFoundError/);
});
