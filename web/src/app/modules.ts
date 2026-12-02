export const ALL_MODULE_IDS = [
  'viewer',
  'gim',
  'registration',
  'streaming',
  'merge',
  'editor',
] as const;

export type ModuleId = (typeof ALL_MODULE_IDS)[number];

const MODULE_SET = new Set<string>(ALL_MODULE_IDS);

function parseEnabledModules(raw: string | undefined): ReadonlySet<ModuleId> {
  const trimmed = (raw ?? '').trim();
  if (!trimmed || trimmed.toLowerCase() === 'all') {
    return new Set<ModuleId>(ALL_MODULE_IDS);
  }
  const parsed = trimmed
    .split(',')
    .map((item) => item.trim().toLowerCase())
    .filter((item): item is ModuleId => MODULE_SET.has(item));
  return new Set<ModuleId>(parsed.length > 0 ? parsed : ALL_MODULE_IDS);
}

export const ENABLED_MODULES: ReadonlySet<ModuleId> = parseEnabledModules(
  import.meta.env.VITE_ENABLED_MODULES,
);

export function isModuleEnabled(moduleId: ModuleId): boolean {
  return ENABLED_MODULES.has(moduleId);
}
