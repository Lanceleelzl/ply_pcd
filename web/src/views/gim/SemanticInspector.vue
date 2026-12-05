<template>
  <aside v-if="entity" class="semantic-inspector">
    <div class="inspector-header">
      <div class="inspector-title">
        <span class="pill-id">#{{ entity.label_id }}</span>
        <strong>{{ draft.ledgerName || entity.component_name || entity.main_device_name }}</strong>
      </div>
      <button type="button" class="close-btn" title="关闭属性面板" @click="emit('close')">✕</button>
    </div>

    <!-- 高斯联动高亮模式 -->
    <div class="mode-bar">
      <button
        type="button"
        class="mode-btn"
        :class="{ active: highlightMode === 'highlight' }"
        @click="emit('update:highlightMode', 'highlight')"
      >
        选中高亮
      </button>
      <button
        type="button"
        class="mode-btn"
        :class="{ active: highlightMode === 'isolate' }"
        @click="emit('update:highlightMode', 'isolate')"
      >
        孤立该设备
      </button>
      <button
        type="button"
        class="mode-btn"
        :class="{ active: highlightMode === 'none' }"
        @click="emit('update:highlightMode', 'none')"
      >
        仅线框
      </button>
      <button type="button" class="mode-btn" @click="emit('focus')">定位</button>
    </div>

    <!-- 卡片 1：巡视设备颗粒层级 -->
    <section class="inspector-card">
      <div class="card-title">巡视设备颗粒层级</div>
      <div class="kv-grid">
        <span class="k">区域 (area)</span><span class="v">{{ entity.area_name }}</span>
        <span class="k">间隔 (bay)</span><span class="v">{{ entity.bay_name }}</span>
        <span class="k">主设备</span><span class="v">{{ entity.main_device_name }}</span>
        <span class="k">部件</span><span class="v">{{ entity.component_name || '本体（主设备级）' }}</span>
        <span class="k">设备类型</span><span class="v">&lt;{{ entity.device_type }}&gt; {{ entity.device_type_name }}</span>
        <span class="k">命中高斯</span><span class="v">{{ entity.gaussian_count != null ? `${entity.gaussian_count.toLocaleString()} 点` : '未统计（仅 OBB 先验）' }} · {{ entity.obbs.length }} 个 OBB</span>
        <span v-if="primaryObb" class="k">OBB 尺寸</span>
        <span v-if="primaryObb" class="v">{{ primaryObb.size.map(v => v.toFixed(2)).join(' × ') }} m</span>
        <span v-if="primaryObb" class="k">中心坐标</span>
        <span v-if="primaryObb" class="v">{{ primaryObb.center.map(v => v.toFixed(2)).join(', ') }}</span>
      </div>
    </section>

    <!-- 卡片 2：独立站区运维台账框 -->
    <section class="inspector-card ledger-card">
      <div class="card-title-row">
        <span class="card-title">站区运维台账（巡检规划绑定）</span>
        <span class="review-pill" :class="draft.reviewStatus">{{ reviewText(draft.reviewStatus) }}</span>
      </div>
      <div class="form-field">
        <label>设备台账编号 / 实物 ID</label>
        <input v-model="draft.ledgerCode" type="text" placeholder="如：PMS-220kV-GIS-01" @input="commitDraft" />
      </div>
      <div class="form-field">
        <label>调度 / 运行名称</label>
        <input v-model="draft.ledgerName" type="text" placeholder="如：220kV 瑞安线 2512 断路器" @input="commitDraft" />
      </div>
      <div class="form-field">
        <label>电压等级</label>
        <input v-model="draft.voltageLevel" type="text" placeholder="如：220kV / 500kV / 35kV" @input="commitDraft" />
      </div>
      <div class="form-field">
        <label>巡检规划备注</label>
        <textarea v-model="draft.inspectionNote" rows="2" placeholder="记录无人机观测方位、表计朝向或核对说明..." @input="commitDraft" />
      </div>
      <div class="review-actions">
        <button type="button" class="btn-ok" @click="setReview('confirmed')">✓ 标记已核对</button>
        <button type="button" class="btn-warn" @click="setReview('needs_review')">! 标记待复核</button>
      </div>
    </section>

    <!-- 卡片 3：独立子面板 -- 子级语义体补注 -->
    <section class="inspector-card subvol-card">
      <div class="card-title-row">
        <span class="card-title">子级语义体补注</span>
        <span class="subvol-count">{{ drawnCount }}/{{ allPointNames.length }} 已补注</span>
      </div>
      <div v-if="drawingPointName" class="draw-banner">
        <span>正在场景绘制「{{ drawingPointName }}」：可在顶部切换对角线／三点拉伸</span>
        <div class="subvol-acts">
          <button
            type="button"
            class="mini-btn primary"
            :disabled="!canConfirmDraw"
            @click="emit('confirm-draw')"
          >
            完成确认
          </button>
          <button type="button" class="mini-btn danger" @click="emit('cancel-draw')">取消</button>
        </div>
      </div>
      <div class="subvol-list">
        <div
          v-for="name in allPointNames"
          :key="name"
          class="subvol-row"
          :class="{
            drawing: drawingPointName === name,
            editing: editingSubVolumeName === name,
            active: activeSubVolumeName === name,
          }"
        >
          <div class="subvol-info" @click="onSelectSubVolume(name)">
            <span class="subvol-name">{{ name }}</span>
            <small v-if="subVolumes[name]" class="subvol-dim">
              已补注 · {{ subVolumes[name].obb.size.map(v => v.toFixed(2)).join('×') }}m
            </small>
            <small v-else class="subvol-dim muted">未补注（点击右侧在场景框选）</small>
          </div>
          <div class="subvol-acts">
            <template v-if="drawingPointName === name">
              <button
                type="button"
                class="mini-btn primary"
                :disabled="!canConfirmDraw"
                @click="emit('confirm-draw')"
              >
                确认
              </button>
              <button
                type="button"
                class="mini-btn danger"
                @click="emit('cancel-draw')"
              >
                取消
              </button>
            </template>
            <template v-else-if="subVolumes[name]">
              <button
                type="button"
                class="mini-btn"
                :class="{ primary: editingSubVolumeName === name }"
                :title="editingSubVolumeName === name ? '完成确认当前编辑' : '激活编辑框（平移/旋转/面柄推拉）'"
                @click="editingSubVolumeName === name ? emit('finish-sub-edit') : emit('edit-sub-volume', name)"
              >
                {{ editingSubVolumeName === name ? '完成' : '编辑' }}
              </button>
              <button
                type="button"
                class="mini-btn"
                title="重新绘制并激活二次编辑"
                @click="emit('start-draw', name)"
              >
                重绘
              </button>
              <button
                type="button"
                class="mini-btn danger"
                title="删除该补绘语义体"
                @click="emit('delete-sub-volume', name)"
              >
                删
              </button>
            </template>
            <button
              v-else
              type="button"
              class="mini-btn"
              @click="emit('start-draw', name)"
            >
              绘制
            </button>
          </div>
        </div>
      </div>
      <div class="custom-point-bar">
        <input
          v-model.trim="customPointName"
          type="text"
          placeholder="自定义补充巡视点名称（如：油温表）"
          @keydown.enter.prevent="addCustomAndDraw"
        />
        <button type="button" class="mini-btn primary" :disabled="!customPointName" @click="addCustomAndDraw">+ 绘制</button>
      </div>
    </section>
  </aside>
</template>

<script setup lang="ts">
import { computed, reactive, ref, watch } from 'vue';
import type {
  SemanticEntity,
  SemanticHighlightMode,
  SemanticLedgerEntry,
  SemanticSubVolume,
} from './semantic-layer';

const props = defineProps<{
  entity?: SemanticEntity;
  ledgerEntry?: SemanticLedgerEntry;
  highlightMode: SemanticHighlightMode;
  drawingPointName?: string;
  canConfirmDraw?: boolean;
  activeSubVolumeName?: string;
  editingSubVolumeName?: string;
}>();

const emit = defineEmits<{
  (e: 'close'): void;
  (e: 'focus'): void;
  (e: 'update:highlightMode', mode: SemanticHighlightMode): void;
  (e: 'update-ledger', labelId: number, entry: SemanticLedgerEntry): void;
  (e: 'start-draw', pointName: string): void;
  (e: 'confirm-draw'): void;
  (e: 'cancel-draw'): void;
  (e: 'select-sub-volume', pointName: string | undefined): void;
  (e: 'edit-sub-volume', pointName: string): void;
  (e: 'finish-sub-edit'): void;
  (e: 'delete-sub-volume', pointName: string): void;
  (e: 'export-xml'): void;
  (e: 'export-json'): void;
}>();

const customPointName = ref('');
const draft = reactive<SemanticLedgerEntry>({
  ledgerCode: '',
  ledgerName: '',
  voltageLevel: '',
  inspectionNote: '',
  reviewStatus: 'pending',
});

const primaryObb = computed(() => props.entity?.obbs[0]);
const subVolumes = computed<Record<string, SemanticSubVolume>>(() => props.ledgerEntry?.subVolumes ?? {});

const allPointNames = computed(() => {
  const names = new Set<string>(props.entity?.virtual_inspection_points ?? []);
  for (const key of Object.keys(subVolumes.value)) names.add(key);
  return [...names];
});

const drawnCount = computed(() => Object.keys(subVolumes.value).length);

watch(
  () => [props.entity, props.ledgerEntry] as const,
  ([ent, entry]) => {
    if (!ent) return;
    draft.ledgerCode = entry?.ledgerCode ?? '';
    draft.ledgerName = entry?.ledgerName ?? '';
    draft.voltageLevel = entry?.voltageLevel ?? (ent.area_name.match(/\d+kV/i)?.[0] ?? '');
    draft.inspectionNote = entry?.inspectionNote ?? '';
    draft.reviewStatus = entry?.reviewStatus ?? (ent.status === 'needs_review' ? 'needs_review' : 'pending');
  },
  { immediate: true },
);

function commitDraft() {
  if (!props.entity) return;
  emit('update-ledger', props.entity.label_id, {
    ...draft,
    subVolumes: props.ledgerEntry?.subVolumes,
  });
}

function setReview(status: SemanticLedgerEntry['reviewStatus']) {
  draft.reviewStatus = status;
  commitDraft();
}

function onSelectSubVolume(name: string) {
  if (!subVolumes.value[name]) {
    emit('start-draw', name);
    return;
  }
  emit('select-sub-volume', name);
}

function addCustomAndDraw() {
  const name = customPointName.value.trim();
  if (!name) return;
  customPointName.value = '';
  emit('start-draw', name);
}

function reviewText(status: SemanticLedgerEntry['reviewStatus']): string {
  if (status === 'confirmed') return '已核对';
  if (status === 'needs_review') return '待复核';
  return '未核对';
}
</script>

<style scoped>
.semantic-inspector {
  position: fixed;
  top: 64px;
  right: 16px;
  width: 336px;
  max-height: calc(100vh - 88px);
  overflow-y: auto;
  z-index: 35;
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding: 12px;
  border-radius: 10px;
  border: 1px solid rgba(56, 189, 248, 0.32);
  background: rgba(15, 23, 42, 0.92);
  backdrop-filter: blur(10px);
  color: #e2e8f0;
  box-shadow: 0 12px 32px rgba(2, 6, 23, 0.55);
  font-size: 12px;
}
.inspector-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.inspector-title {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.inspector-title strong {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: 13px;
}
.pill-id {
  padding: 1px 6px;
  border-radius: 4px;
  background: rgba(6, 182, 212, 0.25);
  color: #67e8f9;
  font-family: monospace;
  font-size: 11px;
}
.close-btn {
  border: none;
  background: transparent;
  color: #94a3b8;
  cursor: pointer;
  font-size: 14px;
  padding: 2px 6px;
}
.close-btn:hover { color: #f8fafc; }
.mode-bar {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 4px;
}
.mode-btn {
  padding: 5px 4px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: rgba(30, 41, 59, 0.7);
  color: #cbd5e1;
  font-size: 11px;
  cursor: pointer;
}
.mode-btn.active {
  border-color: #22d3ee;
  background: rgba(6, 182, 212, 0.28);
  color: #ecfeff;
}
.inspector-card {
  padding: 10px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.2);
  background: rgba(30, 41, 59, 0.5);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ledger-card {
  border-color: rgba(56, 189, 248, 0.35);
  background: rgba(14, 116, 144, 0.12);
}
.subvol-card {
  border-color: rgba(251, 191, 36, 0.35);
  background: rgba(180, 83, 9, 0.1);
}
.card-title-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.card-title {
  font-weight: 600;
  color: #7dd3fc;
  font-size: 12px;
}
.subvol-card .card-title {
  color: #fcd34d;
}
.subvol-count {
  font-size: 10.5px;
  color: #fde68a;
}
.draw-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 6px 8px;
  border-radius: 5px;
  background: rgba(245, 158, 11, 0.22);
  border: 1px solid rgba(251, 191, 36, 0.5);
  color: #fef3c7;
  font-size: 11px;
}
.subvol-list {
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.subvol-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  padding: 5px 7px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.18);
  background: rgba(15, 23, 42, 0.55);
}
.subvol-row.active {
  border-color: #fbbf24;
  background: rgba(245, 158, 11, 0.2);
}
.subvol-row.editing {
  border-color: #38bdf8;
  background: rgba(14, 165, 233, 0.22);
}
.subvol-row.drawing {
  border-color: #38bdf8;
  background: rgba(14, 165, 233, 0.2);
}
.subvol-info {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
  flex: 1;
  cursor: pointer;
}
.subvol-name {
  font-size: 11.5px;
  color: #f1f5f9;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subvol-dim {
  font-size: 10px;
  color: #86efac;
}
.subvol-dim.muted {
  color: #94a3b8;
}
.subvol-acts {
  display: flex;
  gap: 4px;
  flex-shrink: 0;
}
.mini-btn {
  padding: 3px 7px;
  border-radius: 4px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: rgba(30, 41, 59, 0.85);
  color: #e2e8f0;
  font-size: 11px;
  cursor: pointer;
}
.mini-btn.primary {
  border-color: rgba(251, 191, 36, 0.55);
  background: rgba(217, 119, 6, 0.3);
  color: #fef3c7;
}
.mini-btn.danger {
  border-color: rgba(248, 113, 113, 0.45);
  background: rgba(185, 28, 28, 0.28);
  color: #fecaca;
}
.mini-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
.custom-point-bar {
  display: flex;
  gap: 5px;
}
.custom-point-bar input {
  flex: 1;
  min-width: 0;
  padding: 4px 7px;
  border-radius: 4px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: rgba(15, 23, 42, 0.8);
  color: #f8fafc;
  font-size: 11.5px;
}
.review-pill {
  font-size: 10px;
  padding: 1px 6px;
  border-radius: 99px;
}
.review-pill.confirmed { background: rgba(34, 197, 94, 0.25); color: #86efac; }
.review-pill.needs_review { background: rgba(245, 158, 11, 0.25); color: #fde68a; }
.review-pill.pending { background: rgba(148, 163, 184, 0.25); color: #cbd5e1; }
.kv-grid {
  display: grid;
  grid-template-columns: 78px 1fr;
  gap: 4px 8px;
  font-size: 11.5px;
}
.kv-grid .k { color: #94a3b8; }
.kv-grid .v { color: #f1f5f9; word-break: break-all; }
.form-field {
  display: flex;
  flex-direction: column;
  gap: 3px;
}
.form-field label {
  font-size: 11px;
  color: #cbd5e1;
}
.form-field input, .form-field textarea {
  padding: 5px 8px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.3);
  background: rgba(15, 23, 42, 0.8);
  color: #f8fafc;
  font-size: 12px;
  font-family: inherit;
}
.review-actions, .export-bar {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
}
.btn-ok, .btn-warn, .btn-export {
  padding: 6px 8px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.28);
  font-size: 11.5px;
  cursor: pointer;
}
.btn-ok { background: rgba(22, 163, 74, 0.28); color: #bbf7d0; border-color: rgba(34, 197, 94, 0.45); }
.btn-warn { background: rgba(217, 119, 6, 0.28); color: #fef08a; border-color: rgba(245, 158, 11, 0.45); }
.btn-export { background: rgba(30, 41, 59, 0.85); color: #bae6fd; border-color: rgba(56, 189, 248, 0.4); }
.btn-export:hover { background: rgba(14, 165, 233, 0.25); }
</style>
