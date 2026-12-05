<template>
  <div class="semantic-tree-root">
    <div class="semantic-tree-toolbar">
      <input
        v-model="keyword"
        class="semantic-search"
        type="text"
        placeholder="搜索间隔 / 设备 / 部件 / 编码..."
      />
      <label class="semantic-check">
        <input v-model="onlyPending" type="checkbox" />
        <span>仅看待复核</span>
      </label>
    </div>
    <div class="semantic-tree-list">
      <div v-if="!filteredNodes.length" class="semantic-empty">无匹配的设备语义实体</div>
      <div v-for="item in flatRows" :key="item.node.key" class="semantic-row-wrap">
        <div
          class="semantic-row"
          :class="{
            active: isRowActive(item.node),
            'inherited-active': isRowInheritedActive(item.node),
            group: !item.node.entity,
          }"
          :style="{ paddingLeft: `${8 + item.depth * 14}px` }"
          @click="onRowClick(item.node)"
          @mouseenter="item.node.entity && emit('hover', item.node.entity.label_id)"
          @mouseleave="emit('hover', undefined)"
        >
          <span
            v-if="item.node.children.length"
            class="semantic-caret"
            @click.stop="toggleOpen(item.node.key)"
          >
            {{ isOpen(item.node.key) ? '▾' : '▸' }}
          </span>
          <span v-else class="semantic-caret leaf">•</span>
          <span class="semantic-kind-tag" :class="`kind-${item.node.kind}`">{{ kindText(item.node.kind) }}</span>
          <span class="semantic-label" :title="item.node.label">{{ item.node.label }}</span>
          <span v-if="item.node.kind === 'sub_volume'" class="semantic-meta">
            <span class="semantic-badge sub">补注</span>
          </span>
          <span v-else-if="item.node.entity" class="semantic-meta">
            <span v-if="isConfirmed(item.node.entity)" class="semantic-badge ok">已核</span>
            <span v-else-if="isNeedsReview(item.node.entity)" class="semantic-badge warn">复核</span>
          </span>
          <span v-else class="semantic-meta">
            <span class="cnt">{{ item.node.entityIds.length }}</span>
          </span>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import {
  buildSemanticTree,
  type SemanticEntity,
  type SemanticLedgerEntry,
  type SemanticTreeNode,
} from './semantic-layer';

const props = defineProps<{
  entities: SemanticEntity[];
  ledger: Record<number, SemanticLedgerEntry>;
  selectedId?: number;
  activeSubVolumeName?: string;
}>();

const emit = defineEmits<{
  (e: 'select', entity: SemanticEntity): void;
  (e: 'select-sub', entity: SemanticEntity, subName: string): void;
  (e: 'hover', labelId: number | undefined): void;
  (e: 'select-bay', bayName: string): void;
}>();

const keyword = ref('');
const onlyPending = ref(false);
const opened = reactive<Record<string, boolean>>({});

const tree = computed(() => buildSemanticTree(props.entities, props.ledger));

// Auto-expand first area and first bay on load
watch(
  tree,
  (areas) => {
    if (areas.length && Object.keys(opened).length === 0) {
      opened[areas[0].key] = true;
      if (areas[0].children.length) opened[areas[0].children[0].key] = true;
    }
  },
  { immediate: true },
);

// Auto-expand ancestors when selectedId or activeSubVolumeName changes
watch(
  [() => props.selectedId, () => props.activeSubVolumeName],
  ([id, subName]) => {
    if (id === undefined) return;
    const expandPath = (nodes: SemanticTreeNode[]): boolean => {
      for (const n of nodes) {
        if (n.entity?.label_id === id && !n.subVolumeName) {
          if (subName && n.children.length) opened[n.key] = true;
          return true;
        }
        if (n.children.length && expandPath(n.children)) {
          opened[n.key] = true;
          return true;
        }
      }
      return false;
    };
    expandPath(tree.value);
  },
);

const isRowActive = (node: SemanticTreeNode) => {
  if (props.selectedId === undefined || !node.entity) return false;
  if (node.kind === 'sub_volume') {
    return node.entity.label_id === props.selectedId && node.subVolumeName === props.activeSubVolumeName;
  }
  return node.entity.label_id === props.selectedId && !props.activeSubVolumeName;
};

const isRowInheritedActive = (node: SemanticTreeNode) => (
  node.kind === 'sub_volume'
  && props.selectedId !== undefined
  && !props.activeSubVolumeName
  && node.entity?.label_id === props.selectedId
);

const isConfirmed = (ent: SemanticEntity) => props.ledger[ent.label_id]?.reviewStatus === 'confirmed';
const isNeedsReview = (ent: SemanticEntity) => {
  const st = props.ledger[ent.label_id]?.reviewStatus;
  if (st) return st === 'needs_review';
  return ent.status === 'needs_review';
};

const filteredNodes = computed(() => {
  const q = keyword.value.trim().toLowerCase();
  const filterTree = (nodes: SemanticTreeNode[]): SemanticTreeNode[] => {
    const out: SemanticTreeNode[] = [];
    for (const node of nodes) {
      if (node.entity && node.kind !== 'sub_volume') {
        if (onlyPending.value && isConfirmed(node.entity)) continue;
        const led = props.ledger[node.entity.label_id];
        const hay = `${node.label} ${node.entity.bay_name} ${node.entity.main_device_name} ${node.entity.component_name} ${node.entity.device_type_name} ${led?.ledgerCode ?? ''} ${led?.ledgerName ?? ''}`.toLowerCase();
        const selfMatch = !q || hay.includes(q);
        const matchedSubs = node.children.filter(c => !q || c.label.toLowerCase().includes(q));
        if (selfMatch) {
          out.push(node);
        } else if (matchedSubs.length) {
          out.push({ ...node, children: matchedSubs });
        }
      } else {
        const kids = filterTree(node.children);
        if (kids.length) out.push({ ...node, children: kids });
      }
    }
    return out;
  };
  return filterTree(tree.value);
});

const isOpen = (key: string) => Boolean(keyword.value.trim()) || Boolean(opened[key]);
const toggleOpen = (key: string) => { opened[key] = !opened[key]; };

const flatRows = computed(() => {
  const rows: { node: SemanticTreeNode; depth: number }[] = [];
  const walk = (nodes: SemanticTreeNode[], depth: number) => {
    for (const node of nodes) {
      rows.push({ node, depth });
      if (node.children.length && isOpen(node.key)) {
        walk(node.children, depth + 1);
      }
    }
  };
  walk(filteredNodes.value, 0);
  return rows;
});

function onRowClick(node: SemanticTreeNode) {
  if (node.kind === 'sub_volume' && node.entity && node.subVolumeName) {
    emit('select-sub', node.entity, node.subVolumeName);
  } else if (node.entity) {
    emit('select', node.entity);
  } else {
    toggleOpen(node.key);
    if (node.kind === 'bay') emit('select-bay', node.label);
  }
}

function kindText(kind: SemanticTreeNode['kind']): string {
  if (kind === 'area') return '区';
  if (kind === 'bay') return '间';
  if (kind === 'main_device') return '主';
  if (kind === 'sub_volume') return '子';
  return '部';
}
</script>

<style scoped>
.semantic-tree-root {
  display: flex;
  flex-direction: column;
  gap: 6px;
  flex: 1;
  min-height: 0;
}
.semantic-tree-toolbar {
  display: flex;
  gap: 6px;
  align-items: center;
}
.semantic-search {
  flex: 1;
  min-width: 0;
  padding: 4px 8px;
  border-radius: 4px;
  border: 1px solid rgba(148, 163, 184, 0.28);
  background: rgba(15, 23, 42, 0.7);
  color: #e2e8f0;
  font-size: 12px;
}
.semantic-check {
  display: flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: #cbd5e1;
  white-space: nowrap;
  cursor: pointer;
}
.semantic-tree-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  background: transparent;
  padding: 2px 0;
}
.semantic-empty {
  padding: 12px;
  text-align: center;
  font-size: 12px;
  color: #94a3b8;
}
.semantic-row {
  display: flex;
  align-items: center;
  gap: 5px;
  padding: 4px 8px;
  font-size: 12px;
  color: #e2e8f0;
  cursor: pointer;
  user-select: none;
}
.semantic-row:hover {
  background: rgba(56, 189, 248, 0.12);
}
.semantic-row.active {
  background: rgba(6, 182, 212, 0.28);
  color: #f0f9ff;
}
.semantic-row.inherited-active {
  background: rgba(6, 182, 212, 0.14);
  color: #e0f2fe;
  box-shadow: inset 2px 0 0 rgba(34, 211, 238, 0.65);
}
.semantic-caret {
  width: 12px;
  text-align: center;
  color: #94a3b8;
  flex-shrink: 0;
}
.semantic-kind-tag {
  font-size: 10px;
  padding: 0 4px;
  border-radius: 3px;
  flex-shrink: 0;
}
.kind-area { background: rgba(99, 102, 241, 0.25); color: #c7d2fe; }
.kind-bay { background: rgba(59, 130, 246, 0.25); color: #bfdbfe; }
.kind-main_device { background: rgba(14, 165, 233, 0.25); color: #bae6fd; }
.kind-component { background: rgba(20, 184, 166, 0.25); color: #99f6e4; }
.kind-sub_volume { background: rgba(245, 158, 11, 0.26); color: #fde68a; }
.semantic-label {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.semantic-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-shrink: 0;
  font-size: 10px;
}
.semantic-badge {
  padding: 1px 4px;
  border-radius: 3px;
}
.semantic-badge.ok { background: rgba(34, 197, 94, 0.25); color: #86efac; }
.semantic-badge.warn { background: rgba(245, 158, 11, 0.25); color: #fde68a; }
.semantic-badge.sub { background: rgba(245, 158, 11, 0.2); color: #fcd34d; }
.pts, .cnt { color: #94a3b8; }
</style>
