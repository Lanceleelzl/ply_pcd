export const MERGE_MODEL_COLORS = [
  '#65d9b4',
  '#f4aa6a',
  '#8bbdff',
  '#da9ef7',
  '#ffe080',
  '#ff8eac',
  '#9ce1dc',
  '#d7bd96',
] as const;

export function mergeModelColorHex(index: number): string {
  const normalized = ((index % MERGE_MODEL_COLORS.length) + MERGE_MODEL_COLORS.length) % MERGE_MODEL_COLORS.length;
  return MERGE_MODEL_COLORS[normalized];
}

export function mergeModelColorRgb(index: number): [number, number, number] {
  const hex = mergeModelColorHex(index).slice(1);
  return [
    Number.parseInt(hex.slice(0, 2), 16) / 255,
    Number.parseInt(hex.slice(2, 4), 16) / 255,
    Number.parseInt(hex.slice(4, 6), 16) / 255,
  ];
}
