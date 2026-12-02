<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue';
import { collectDevices, treeChildren, treeNodeFor, type Part } from './gim-data';

const props = defineProps<{ root: Part; ifcGroup?: Part; hidden: Set<number>; chosen?: Part; loadingId?: number; revision?: number }>();
defineEmits<{ select: [part: Part]; focus: [part: Part]; visible: [part: Part, value: boolean] }>();

const mode = ref<'system' | 'device'>('system');
const tree = ref<HTMLElement>();
const expanded = ref(new Set<number>());

const allDevices = computed(() => collectDevices(props.root));

watch(() => props.root, root => {
  const initial = new Set<number>([root.id]);
  for (const child of treeChildren(root)) {
    if (child.kind !== 'ifc-group') initial.add(child.id);
  }
  expanded.value = initial;
}, { immediate: true });

watch(() => props.chosen, async part => {
  if (!part) return;
  for (let n = part.parent; n; n = n.parent) {
    expanded.value.add(treeNodeFor(n).id);
  }
  await nextTick();
  tree.value?.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: 'nearest' });
});

function isVisible(part: Part) {
  for (let p: Part | undefined = part; p; p = p.parent) {
    if (props.hidden.has(p.id)) return false;
  }
  return true;
}

function toggleExpand(id: number) {
  if (expanded.value.has(id)) expanded.value.delete(id);
  else expanded.value.add(id);
}

const visible = computed(() => {
  void props.revision;
  const rows: { part: Part; depth: number; childCount: number }[] = [];
  function visit(part: Part, depth: number) {
    const children = treeChildren(part);
    rows.push({ part, depth, childCount: children.length });
    if (expanded.value.has(part.id)) children.forEach(child => visit(child, depth + 1));
  }
  if (mode.value === 'system') {
    visit(props.root, 0);
  } else {
    for (const dev of allDevices.value) visit(dev, 0);
    if (props.ifcGroup) visit(props.ifcGroup, 0);
  }
  return rows;
});
</script>
<template>
  <div class="tree-mode" role="tablist" aria-label="构件树视图">
    <button type="button" role="tab" :aria-selected="mode === 'system'" @click="mode = 'system'">按系统</button>
    <button type="button" role="tab" :aria-selected="mode === 'device'" @click="mode = 'device'">按设备 ({{ allDevices.length }})</button>
  </div>
  <div ref="tree" class="tree" role="tree">
    <div v-for="{ part, depth, childCount } in visible" :key="part.id" class="row" role="treeitem"
      :aria-selected="chosen?.id === part.id" :style="{ paddingLeft: Math.min(8, depth) * 12 + 4 + 'px' }">
      <button v-if="childCount" class="arrow" :aria-label="'展开或折叠 ' + part.label"
        @click="toggleExpand(part.id)">{{ expanded.has(part.id) ? '▾' : '▸' }}</button>
      <span v-else class="arrow" aria-hidden="true"></span>
      <input type="checkbox" :aria-label="'显示 ' + part.label" :disabled="loadingId === part.id"
        :checked="isVisible(part)" @change="$emit('visible', part, ($event.target as HTMLInputElement).checked)">
      <button class="label" @click="$emit('select', part)" @dblclick="$emit('focus', part)"
        :title="part.label + '（双击定位聚焦）'">
        <span>{{ part.label }}</span>
        <em v-if="loadingId === part.id" class="count">加载中…</em>
        <em v-else-if="childCount" class="count">({{ childCount }})</em>
      </button>
    </div>
  </div>
</template>
<style scoped>
.tree-mode { display: grid; grid-template-columns: 1fr 1fr; gap: 4px; padding: 6px 8px 4px; border-bottom: 1px solid rgba(148, 163, 184, 0.16); }
.tree-mode button { padding: 4px 6px; border-radius: 6px; border: 1px solid rgba(148, 163, 184, 0.2); background: transparent; color: #94a3b8; font-size: 12px; cursor: pointer; }
.tree-mode button[aria-selected="true"] { background: #184d65; border-color: #38bdf8; color: #f8fafc; font-weight: 600; }
.tree { overflow: auto; max-height: calc(100vh - var(--dock-top) - 148px); padding: 4px 2px 8px; }
.row { display: flex; align-items: center; gap: 3px; min-height: 24px; border-radius: 4px; }
.row:hover { background: rgba(255, 255, 255, 0.06); }
.arrow { width: 16px; flex: 0 0 16px; padding: 0; text-align: center; background: transparent; border: 0; color: inherit; cursor: pointer; }
.label { flex: 1; min-width: 0; display: flex; align-items: baseline; gap: 4px; padding: 2px 4px; background: transparent; border: 0; color: inherit; text-align: left; cursor: pointer; font: inherit; }
.label span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.count { font-style: normal; font-size: 11px; opacity: 0.65; flex: 0 0 auto; }
.tree [aria-selected="true"] { background: #184d65; color: white; }
</style>
