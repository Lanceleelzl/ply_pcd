import assert from 'node:assert/strict';
import test from 'node:test';
import { fetchUiConfig, formatWatermark, resetUiConfigCache } from './ui-config.ts';

test('formatWatermark formats text with module or app version', () => {
  const base = {
    enabled: true,
    text: 'ZKMP·GEOSV',
    show_version: true,
    version: '1.0.0',
    module_versions: { viewer: '1.2.0', editor: 'v2.0.1' },
  };
  assert.deepEqual(formatWatermark(base, 'viewer'), { text: 'ZKMP·GEOSV', version: 'v1.2.0' });
  assert.deepEqual(formatWatermark(base, 'editor'), { text: 'ZKMP·GEOSV', version: 'v2.0.1' });
  assert.deepEqual(formatWatermark(base, 'merge'), { text: 'ZKMP·GEOSV', version: 'v1.0.0' });
  assert.deepEqual(formatWatermark({ ...base, show_version: false }, 'viewer'), {
    text: 'ZKMP·GEOSV',
    version: '',
  });
  assert.equal(formatWatermark({ ...base, enabled: false }, 'viewer'), null);
  assert.equal(formatWatermark({ ...base, text: '   ' }, 'viewer'), null);
  assert.equal(formatWatermark(null, 'viewer'), null);
});

test('fetchUiConfig reads backend config, caches it, and returns null on failure', async t => {
  resetUiConfigCache();
  let calls = 0;
  t.mock.method(globalThis, 'fetch', async () => {
    calls += 1;
    return new Response(
      JSON.stringify({
        watermark: {
          enabled: true,
          text: 'ZKMP·GEOSV',
          show_version: true,
          version: '1.0.0',
          module_versions: { viewer: '1.0.0' },
        },
      }),
      { status: 200, headers: { 'Content-Type': 'application/json' } },
    );
  });

  const first = await fetchUiConfig();
  const second = await fetchUiConfig();
  assert.equal(calls, 1);
  assert.equal(first?.watermark.text, 'ZKMP·GEOSV');
  assert.equal(second?.watermark.version, '1.0.0');

  resetUiConfigCache();
  t.mock.method(globalThis, 'fetch', async () => new Response('error', { status: 500 }));
  assert.equal(await fetchUiConfig(), null);
});
