<script setup lang="ts">
const paths = {
  copy: 'M8 8h12v13H8z M16 8V3H3v13h5',
  map: 'm2 5 6-2 8 3 6-2v15l-6 2-8-3-6 2z M8 3v15m8-12v15',
  folder: 'M3 7V5h6l2 2h9v3 M3 9h18l-3 10H3z',
  unload: 'm12 3 9 5-9 5-9-5z M3 12l9 5 3-1.7 M3 16l9 5 M16 19h6',
  center: 'M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5 M12 9v6m-3-3h6',
  cube: 'M12 2 3 7v10l9 5 9-5V7z M3 7l9 5 9-5m-9 5v10',
  clip: 'M3 16 13 4h7L10 16z M3 20h18',
  layers: 'm12 3 9 5-9 5-9-5z M3 12l9 5 9-5 M3 16l9 5 9-5',
  settings: 'm10 3 4 0 .6 2.5 2 .9 2.2-.9 2 3.4-1.8 1.7v2.8l1.8 1.7-2 3.4-2.2-.9-2 .9L14 21h-4l-.6-2.5-2-.9-2.2.9-2-3.4L5 13.4v-2.8L3.2 8.9l2-3.4 2.2.9 2-.9z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0z',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z M15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0z',
  hidden: 'm3 3 18 18 M10 5c7-1 12 7 12 7l-3 4 M6 7l-4 5s5 8 13 7',
  close: 'm6 6 12 12 M18 6 6 18',
  down: 'm6 9 6 6 6-6',
  ruler: 'M3 17 17 3l4 4L7 21H3v-4z M13 7l2 2 M10 10l2 2 M7 13l2 2',
  plus: 'M12 5v14 M5 12h14',
  reset: 'M4 12a8 8 0 1 0 2.3-5.6L4 8.7 M4 4v4.7h4.7',
  polygon: 'M5 17 8 6l9 2 3 10-10 2z',
  boundary: 'M4 6h4M10 6h4M16 6h4M20 10v4M20 16v4h-4M14 20h-4M8 20H4v-4M4 14v-4',
  merge: 'M6 4v5a4 4 0 0 0 4 4h4a4 4 0 0 0 4-4V4 M12 13v7 M9 17l3 3 3-3',
  preview: 'M3 6h18v12H3z M8 14l2.5-3 2.5 2.5 2-2 2.5 2.5',
  trim: 'M6 7a2 2 0 1 0 0 4 2 2 0 0 0 0-4z M6 13a2 2 0 1 0 0 4 2 2 0 0 0 0-4z M20 6 8.5 14 M8.5 10 20 18',
  replace: 'M4 9h14l-3.5-3.5 M20 15H6l3.5 3.5',
  trash: 'M4 7h16 M9 7V4h6v3 M7 7l1 13h8l1-13',
  external: 'M14 4h6v6 M10 14 20 4 M18 13v6H5V6h6',
} as const;

export type SceneIconName = keyof typeof paths | 'locate';

defineProps<{ name: SceneIconName; size?: number }>();
</script>

<template>
  <svg
    aria-hidden="true"
    :width="size ?? 18"
    :height="size ?? 18"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.6"
    stroke-linecap="round"
    stroke-linejoin="round"
  >
    <template v-if="name === 'locate'">
      <circle cx="12" cy="12" r="8.5" />
      <circle cx="12" cy="12" r="2.6" fill="currentColor" stroke="none" />
    </template>
    <path v-else :d="paths[name]" />
  </svg>
</template>
