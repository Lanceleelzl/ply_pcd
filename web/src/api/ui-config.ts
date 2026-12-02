export interface WatermarkConfig {
  enabled: boolean;
  text: string;
  show_version: boolean;
  version: string;
  module_versions: Record<string, string>;
}

export interface UiConfig {
  watermark: WatermarkConfig;
}

export interface WatermarkDisplay {
  text: string;
  version: string;
}

let cachedConfig: UiConfig | null = null;
let pendingRequest: Promise<UiConfig | null> | null = null;

export function formatWatermark(
  config: WatermarkConfig | null | undefined,
  moduleId?: string,
): WatermarkDisplay | null {
  if (!config || !config.enabled) return null;
  const text = typeof config.text === 'string' ? config.text.trim() : '';
  if (!text) return null;
  if (!config.show_version) {
    return { text, version: '' };
  }
  const rawVersion =
    (moduleId && config.module_versions?.[moduleId]) || config.version || '';
  const trimmed = typeof rawVersion === 'string' ? rawVersion.trim() : '';
  const version = trimmed
    ? /^v/i.test(trimmed)
      ? trimmed
      : `v${trimmed}`
    : '';
  return { text, version };
}

export async function fetchUiConfig(force = false): Promise<UiConfig | null> {
  if (!force && cachedConfig) return cachedConfig;
  if (!force && pendingRequest) return pendingRequest;

  const request = (async (): Promise<UiConfig | null> => {
    try {
      const response = await fetch('/api/ui-config', {
        cache: 'no-store',
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) return null;
      const data = (await response.json()) as Partial<UiConfig>;
      if (!data || typeof data !== 'object' || !data.watermark) return null;
      cachedConfig = {
        watermark: {
          enabled: Boolean(data.watermark.enabled),
          text: typeof data.watermark.text === 'string' ? data.watermark.text : '',
          show_version: data.watermark.show_version !== false,
          version: typeof data.watermark.version === 'string' ? data.watermark.version : '',
          module_versions:
            data.watermark.module_versions && typeof data.watermark.module_versions === 'object'
              ? data.watermark.module_versions
              : {},
        },
      };
      return cachedConfig;
    } catch {
      return null;
    }
  })();

  pendingRequest = request;
  void request.finally(() => {
    if (pendingRequest === request) {
      pendingRequest = null;
    }
  });
  return request;
}

export function resetUiConfigCache(): void {
  cachedConfig = null;
  pendingRequest = null;
}
