import { strFromU8, strToU8, unzipSync, zipSync } from 'fflate';
import {
  exportDocument57Xml,
  exportSemanticLedgerJson,
  type SemanticDataset,
  type SemanticEntity,
  type SemanticLedgerEntry,
} from './semantic-layer.ts';

export type ExportScope = 'all' | 'bay' | 'selected';
export type ExportFormat = 'xlsx' | 'csv' | 'json' | 'xml';

export interface XlsxImportResult {
  nextLedger: Record<number, SemanticLedgerEntry>;
  addedVirtualPoints: Record<number, string[]>;
  updatedCount: number;
  addedPointCount: number;
  errors: string[];
  warnings: string[];
}

export function filterEntitiesByScope(
  dataset: SemanticDataset,
  scope: ExportScope,
  activeBay?: string,
  selectedId?: number,
): SemanticEntity[] {
  if (scope === 'selected') {
    return selectedId !== undefined ? dataset.entities.filter(e => e.label_id === selectedId) : [];
  }
  if (scope === 'bay' && activeBay) {
    return dataset.entities.filter(e => e.bay_name === activeBay);
  }
  return dataset.entities;
}

function sanitizeFormulaCell(value: string): string {
  const cleaned = value.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '');
  if (/^[=+\-@\t\r]/.test(cleaned)) {
    return `'${cleaned}`;
  }
  return cleaned;
}

function escapeCsvCell(value: string | number | null | undefined): string {
  if (value === null || value === undefined) return '';
  const raw = typeof value === 'number' ? String(value) : sanitizeFormulaCell(String(value));
  if (/[",\r\n]/.test(raw)) {
    return `"${raw.replace(/"/g, '""')}"`;
  }
  return raw;
}

function reviewLabel(status?: string): string {
  if (status === 'confirmed') return '已核对';
  if (status === 'needs_review') return '待复核';
  return '未核对';
}

function parseReviewStatus(raw: string): SemanticLedgerEntry['reviewStatus'] | undefined {
  const v = raw.trim();
  if (!v || v === '未核对' || v === 'pending') return 'pending';
  if (v === '已核对' || v === 'confirmed') return 'confirmed';
  if (v === '待复核' || v === 'needs_review') return 'needs_review';
  return undefined;
}

function formatVec3(vec?: [number, number, number]): string {
  if (!vec) return '';
  return vec.map(v => v.toFixed(3)).join(', ');
}

/** Flat CSV (UTF-8 BOM + formula-injection safe) for BI / script exchange. */
export function exportSemanticCsv(
  entities: SemanticEntity[],
  ledger: Record<number, SemanticLedgerEntry>,
): string {
  const headers = [
    '序号', '行类型', 'entity_id', 'label_id', '区域', '间隔', '主设备', '部件/巡视点',
    '设备类型编码', '设备大类', '设备台账编号/实物ID', '调度/运行名称',
    '电压等级', '核对状态', '巡检规划备注', 'OBB数量', 'OBB中心XYZ(m)', 'OBB尺寸XYZ(m)', '命中高斯点数',
  ];
  const lines = [headers.map(escapeCsvCell).join(',')];
  let seq = 1;
  for (const ent of entities) {
    const led = ledger[ent.label_id];
    const obb = ent.obbs[0];
    lines.push([
      seq++,
      ent.level === 'component' ? '部件' : '主设备',
      ent.entity_id,
      ent.label_id,
      ent.area_name,
      ent.bay_name,
      ent.main_device_name,
      ent.component_name || '本体',
      ent.device_type,
      ent.device_type_name,
      led?.ledgerCode ?? '',
      led?.ledgerName ?? '',
      led?.voltageLevel ?? '',
      reviewLabel(led?.reviewStatus ?? ent.status),
      led?.inspectionNote ?? '',
      ent.obbs.length,
      formatVec3(obb?.center),
      formatVec3(obb?.size),
      ent.gaussian_count ?? '未统计',
    ].map(escapeCsvCell).join(','));

    if (led?.subVolumes) {
      for (const sub of Object.values(led.subVolumes)) {
        lines.push([
          seq++,
          '补绘小型巡视点',
          `${ent.entity_id}#${sub.name}`,
          ent.label_id,
          ent.area_name,
          ent.bay_name,
          led.ledgerName || ent.main_device_name,
          sub.name,
          ent.device_type,
          ent.device_type_name,
          led.ledgerCode ?? '',
          led.ledgerName ?? '',
          led.voltageLevel ?? '',
          reviewLabel(led.reviewStatus),
          led.inspectionNote ?? '',
          1,
          formatVec3(sub.obb.center),
          formatVec3(sub.obb.size),
          '人工补绘',
        ].map(escapeCsvCell).join(','));
      }
    }
  }
  return '\uFEFF' + lines.join('\r\n');
}

// ---------------------------------------------------------------------------
// Standard 3-sheet OOXML .xlsx generator using fflate (zero extra dependencies)
// ---------------------------------------------------------------------------

function xmlEscape(text: string): string {
  const cleaned = text.replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, '');
  return cleaned
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function colLetters(colIndex0: number): string {
  let n = colIndex0 + 1;
  let out = '';
  while (n > 0) {
    const rem = (n - 1) % 26;
    out = String.fromCharCode(65 + rem) + out;
    n = Math.floor((n - 1) / 26);
  }
  return out;
}

function buildWorksheetXml(rows: (string | number | null | undefined)[][], colWidths: number[], headerStyleId = 1): string {
  const colsXml = colWidths
    .map((w, i) => `<col min="${i + 1}" max="${i + 1}" width="${w}" customWidth="1"/>`)
    .join('');
  const rowsXml = rows.map((row, rIdx) => {
    const rNum = rIdx + 1;
    const cellsXml = row.map((cell, cIdx) => {
      const ref = `${colLetters(cIdx)}${rNum}`;
      const style = rIdx === 0 ? ` s="${headerStyleId}"` : '';
      if (cell === null || cell === undefined || cell === '') {
        return `<c r="${ref}"${style} t="inlineStr"><is><t></t></is></c>`;
      }
      if (typeof cell === 'number' && Number.isFinite(cell)) {
        return `<c r="${ref}"${style}><v>${cell}</v></c>`;
      }
      const safe = xmlEscape(sanitizeFormulaCell(String(cell)));
      return `<c r="${ref}"${style} t="inlineStr"><is><t xml:space="preserve">${safe}</t></is></c>`;
    }).join('');
    return `<row r="${rNum}">${cellsXml}</row>`;
  }).join('');

  return '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    + `<cols>${colsXml}</cols>`
    + `<sheetData>${rowsXml}</sheetData>`
    + '</worksheet>';
}

/** Generate standard 3-sheet OOXML .xlsx workbook designed for human review & round-trip re-import. */
export function exportSemanticXlsxBytes(
  entities: SemanticEntity[],
  ledger: Record<number, SemanticLedgerEntry>,
): Uint8Array {
  const sheet1Rows: (string | number | null | undefined)[][] = [[
    'entity_id(主键勿改)', 'label_id(主键勿改)', '区域', '间隔', '主设备(GIM)', '部件(GIM)',
    '设备类型编码', '设备大类', '设备台账编号/实物ID(可填)', '调度/运行名称(可填)',
    '电压等级(可填)', '核对状态(已核对/待复核/未核对)', '巡检规划备注(可填)',
    'OBB数量', 'OBB中心XYZ(m)', 'OBB尺寸XYZ(m)', '命中高斯点数',
  ]];
  const sheet2Rows: (string | number | null | undefined)[][] = [[
    'entity_id(宿主主键勿改)', 'label_id(宿主主键勿改)', '宿主设备名称',
    '巡视点位名称(可新增)', '来源', '是否已绘3D框', '3D中心XYZ(m)', '3D尺寸XYZ(m)',
  ]];

  for (const ent of entities) {
    const led = ledger[ent.label_id];
    const obb = ent.obbs[0];
    sheet1Rows.push([
      ent.entity_id,
      String(ent.label_id),
      ent.area_name,
      ent.bay_name,
      ent.main_device_name,
      ent.component_name || '本体',
      String(ent.device_type),
      ent.device_type_name,
      led?.ledgerCode ?? '',
      led?.ledgerName ?? '',
      led?.voltageLevel ?? (ent.area_name.match(/\d+kV/i)?.[0] ?? ''),
      reviewLabel(led?.reviewStatus ?? ent.status),
      led?.inspectionNote ?? '',
      ent.obbs.length,
      formatVec3(obb?.center),
      formatVec3(obb?.size),
      ent.gaussian_count ?? '未统计',
    ]);

    const pointNames = new Set<string>(ent.virtual_inspection_points ?? []);
    const subs = led?.subVolumes ?? {};
    for (const key of Object.keys(subs)) pointNames.add(key);
    for (const ptName of pointNames) {
      const sub = subs[ptName];
      sheet2Rows.push([
        ent.entity_id,
        String(ent.label_id),
        led?.ledgerName || ent.main_device_name,
        ptName,
        sub ? '人工补绘' : '规范模板',
        sub ? '是' : '否',
        sub ? formatVec3(sub.obb.center) : '',
        sub ? formatVec3(sub.obb.size) : '',
      ]);
    }
  }

  const sheet3Rows: (string | number)[][] = [
    ['填报项', '说明'],
    ['主键保护', 'Sheet 1 与 Sheet 2 中的 entity_id 与 label_id 为反导回填唯一匹配主键，请勿修改或删除。'],
    ['可编辑业务列', '设备台账编号/实物ID、调度/运行名称、电压等级、核对状态、巡检规划备注均可直接在 Excel 中批量修改，保存后在系统顶部工具栏点击「导出语义 -> 导入 Excel 回填更新」。'],
    ['核对状态合法值', '仅支持：已核对、待复核、未核对。'],
    ['小型巡视点位增补', '可在 Sheet 2 中填好宿主 entity_id、label_id 与新巡视点位名称，反导后会自动挂载到对应设备的补绘子面板中。'],
  ];

  const sheet1Xml = buildWorksheetXml(sheet1Rows, [30, 14, 14, 22, 24, 20, 14, 20, 24, 26, 12, 18, 28, 10, 22, 22, 14]);
  const sheet2Xml = buildWorksheetXml(sheet2Rows, [30, 14, 24, 24, 16, 12, 22, 22]);
  const sheet3Xml = buildWorksheetXml(sheet3Rows, [20, 72]);

  const contentTypes = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    + '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    + '<Default Extension="xml" ContentType="application/xml"/>'
    + '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    + '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
    + '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    + '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    + '<Override PartName="/xl/worksheets/sheet3.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
    + '</Types>';

  const rootRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
    + '</Relationships>';

  const workbookXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    + '<sheets>'
    + '<sheet name="主设备与部件台账核对表" sheetId="1" r:id="rId1"/>'
    + '<sheet name="小型巡视点位清单" sheetId="2" r:id="rId2"/>'
    + '<sheet name="填报说明与字典" sheetId="3" r:id="rId3"/>'
    + '</sheets></workbook>';

  const workbookRels = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    + '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    + '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
    + '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet3.xml"/>'
    + '<Relationship Id="rId4" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    + '</Relationships>';

  const stylesXml = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    + '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    + '<fonts count="2">'
    + '<font><sz val="10"/><name val="Microsoft YaHei"/></font>'
    + '<font><b/><sz val="10"/><color rgb="FFFFFFFF"/><name val="Microsoft YaHei"/></font>'
    + '</fonts>'
    + '<fills count="3">'
    + '<fill><patternFill patternType="none"/></fill>'
    + '<fill><patternFill patternType="gray125"/></fill>'
    + '<fill><patternFill patternType="solid"><fgColor rgb="FF1E3A5F"/></patternFill></fill>'
    + '</fills>'
    + '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
    + '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    + '<cellXfs count="2">'
    + '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
    + '<xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/>'
    + '</cellXfs>'
    + '</styleSheet>';

  return zipSync({
    '[Content_Types].xml': strToU8(contentTypes),
    '_rels/.rels': strToU8(rootRels),
    'xl/workbook.xml': strToU8(workbookXml),
    'xl/_rels/workbook.xml.rels': strToU8(workbookRels),
    'xl/styles.xml': strToU8(stylesXml),
    'xl/worksheets/sheet1.xml': strToU8(sheet1Xml),
    'xl/worksheets/sheet2.xml': strToU8(sheet2Xml),
    'xl/worksheets/sheet3.xml': strToU8(sheet3Xml),
  });
}

// ---------------------------------------------------------------------------
// OOXML .xlsx round-trip importer (supports inlineStr + Excel sharedStrings)
// ---------------------------------------------------------------------------

function xmlUnescape(text: string): string {
  return text
    .replace(/&apos;/g, "'")
    .replace(/&quot;/g, '"')
    .replace(/&gt;/g, '>')
    .replace(/&lt;/g, '<')
    .replace(/&amp;/g, '&');
}

function colRefToIndex(ref: string): number {
  const letters = ref.replace(/\d+$/, '');
  let idx = 0;
  for (let i = 0; i < letters.length; i++) {
    idx = idx * 26 + (letters.charCodeAt(i) - 64);
  }
  return Math.max(0, idx - 1);
}

function parseSharedStrings(xml: string): string[] {
  const out: string[] = [];
  const siRegex = /<si\b[^>]*>([\s\S]*?)<\/si>/g;
  let m: RegExpExecArray | null;
  while ((m = siRegex.exec(xml)) !== null) {
    const tParts: string[] = [];
    const tRegex = /<t\b[^>]*>([\s\S]*?)<\/t>/g;
    let tm: RegExpExecArray | null;
    while ((tm = tRegex.exec(m[1])) !== null) {
      tParts.push(xmlUnescape(tm[1]));
    }
    out.push(tParts.join(''));
  }
  return out;
}

function parseSheetRows(sheetXml: string, sharedStrings: string[]): string[][] {
  const rows: string[][] = [];
  const rowRegex = /<row\b[^>]*>([\s\S]*?)<\/row>/g;
  let rm: RegExpExecArray | null;
  while ((rm = rowRegex.exec(sheetXml)) !== null) {
    const rowArr: string[] = [];
    const cellRegex = /<c\b([^>]*)>([\s\S]*?)<\/c>/g;
    let cm: RegExpExecArray | null;
    while ((cm = cellRegex.exec(rm[1])) !== null) {
      const attrs = cm[1];
      const body = cm[2];
      const refMatch = /\br="([A-Z]+\d+)"/.exec(attrs);
      const colIdx = refMatch ? colRefToIndex(refMatch[1]) : rowArr.length;
      const typeMatch = /\bt="([^"]+)"/.exec(attrs);
      const cellType = typeMatch ? typeMatch[1] : '';
      let value = '';
      if (cellType === 'inlineStr') {
        const tParts: string[] = [];
        const tRegex = /<t\b[^>]*>([\s\S]*?)<\/t>/g;
        let tm: RegExpExecArray | null;
        while ((tm = tRegex.exec(body)) !== null) tParts.push(xmlUnescape(tm[1]));
        value = tParts.join('');
      } else if (cellType === 's') {
        const vMatch = /<v>([\s\S]*?)<\/v>/.exec(body);
        const sIdx = vMatch ? Number(vMatch[1]) : -1;
        value = sharedStrings[sIdx] ?? '';
      } else {
        const vMatch = /<v>([\s\S]*?)<\/v>/.exec(body);
        value = vMatch ? xmlUnescape(vMatch[1]) : '';
      }
      rowArr[colIdx] = value;
    }
    rows.push(rowArr);
  }
  return rows;
}

/** Validate and import user-edited Excel (.xlsx) back into semantic ledger & virtual inspection points. */
export function parseReviewXlsxImport(
  bytes: Uint8Array,
  dataset: SemanticDataset,
  currentLedger: Record<number, SemanticLedgerEntry>,
): XlsxImportResult {
  const errors: string[] = [];
  const warnings: string[] = [];
  const nextLedger: Record<number, SemanticLedgerEntry> = {};
  for (const [k, v] of Object.entries(currentLedger)) {
    nextLedger[Number(k)] = { ...v, subVolumes: v.subVolumes ? { ...v.subVolumes } : undefined };
  }
  const addedVirtualPoints: Record<number, string[]> = {};

  let files: Record<string, Uint8Array>;
  try {
    files = unzipSync(bytes);
  } catch {
    return { nextLedger, addedVirtualPoints, updatedCount: 0, addedPointCount: 0, errors: ['无法解压 .xlsx 文件，请确认是标准 Excel 工作簿'], warnings };
  }

  const sheet1Raw = files['xl/worksheets/sheet1.xml'];
  if (!sheet1Raw) {
    return { nextLedger, addedVirtualPoints, updatedCount: 0, addedPointCount: 0, errors: ['工作簿缺少 Sheet 1（主设备与部件台账核对表）'], warnings };
  }
  const sharedStrings = files['xl/sharedStrings.xml'] ? parseSharedStrings(strFromU8(files['xl/sharedStrings.xml'])) : [];
  const rows1 = parseSheetRows(strFromU8(sheet1Raw), sharedStrings);
  if (rows1.length < 2) {
    return { nextLedger, addedVirtualPoints, updatedCount: 0, addedPointCount: 0, errors: ['Sheet 1 没有可导入的数据行'], warnings };
  }

  const byEntityId = new Map<string, SemanticEntity>();
  const byLabelId = new Map<number, SemanticEntity>();
  for (const ent of dataset.entities) {
    byEntityId.set(ent.entity_id, ent);
    byLabelId.set(ent.label_id, ent);
  }

  const seenKeys = new Set<number>();
  let updatedCount = 0;

  for (let r = 1; r < rows1.length; r++) {
    const row = rows1[r];
    if (!row || row.every(c => !c?.trim())) continue;
    const entityId = (row[0] ?? '').trim();
    const labelIdNum = Number((row[1] ?? '').trim());
    const matched = byEntityId.get(entityId) ?? (Number.isFinite(labelIdNum) ? byLabelId.get(labelIdNum) : undefined);
    if (!matched) {
      errors.push(`Sheet 1 第 ${r + 1} 行：主键 entity_id="${entityId}" / label_id="${row[1] ?? ''}" 未匹配当前语义图层中的任何设备`);
      continue;
    }
    if (seenKeys.has(matched.label_id)) {
      errors.push(`Sheet 1 第 ${r + 1} 行：主键 #${matched.label_id} 重复出现`);
      continue;
    }
    seenKeys.add(matched.label_id);

    const statusRaw = (row[11] ?? '').trim();
    const parsedStatus = parseReviewStatus(statusRaw);
    if (!parsedStatus) {
      errors.push(`Sheet 1 第 ${r + 1} 行：核对状态「${statusRaw}」非法（仅允许 已核对 / 待复核 / 未核对）`);
      continue;
    }
    const prev = nextLedger[matched.label_id];
    nextLedger[matched.label_id] = {
      ledgerCode: (row[8] ?? '').trim(),
      ledgerName: (row[9] ?? '').trim(),
      voltageLevel: (row[10] ?? '').trim(),
      reviewStatus: parsedStatus,
      inspectionNote: (row[12] ?? '').trim(),
      subVolumes: prev?.subVolumes,
    };
    updatedCount++;
  }

  let addedPointCount = 0;
  const sheet2Raw = files['xl/worksheets/sheet2.xml'];
  if (sheet2Raw) {
    const rows2 = parseSheetRows(strFromU8(sheet2Raw), sharedStrings);
    const dedupPt = new Set<string>();
    for (let r = 1; r < rows2.length; r++) {
      const row = rows2[r];
      if (!row || row.every(c => !c?.trim())) continue;
      const entityId = (row[0] ?? '').trim();
      const labelIdNum = Number((row[1] ?? '').trim());
      const pointName = (row[3] ?? '').trim();
      if (!pointName) continue;
      const matched = byEntityId.get(entityId) ?? (Number.isFinite(labelIdNum) ? byLabelId.get(labelIdNum) : undefined);
      if (!matched) {
        warnings.push(`Sheet 2 第 ${r + 1} 行：未找到宿主设备「${entityId}」，已跳过`);
        continue;
      }
      const key = `${matched.label_id}::${pointName}`;
      if (dedupPt.has(key)) continue;
      dedupPt.add(key);
      const existingPts = new Set(matched.virtual_inspection_points ?? []);
      if (!existingPts.has(pointName)) {
        if (!addedVirtualPoints[matched.label_id]) addedVirtualPoints[matched.label_id] = [];
        addedVirtualPoints[matched.label_id].push(pointName);
        addedPointCount++;
      }
    }
  }

  return { nextLedger, addedVirtualPoints, updatedCount, addedPointCount, errors, warnings };
}

export function buildScopedExportPayload(
  dataset: SemanticDataset,
  ledger: Record<number, SemanticLedgerEntry>,
  scope: ExportScope,
  format: ExportFormat,
  activeBay?: string,
  selectedId?: number,
): { filename: string; data: string | Uint8Array; mime: string; count: number } {
  const scopedEntities = filterEntitiesByScope(dataset, scope, activeBay, selectedId);
  const scopedDataset: SemanticDataset = { ...dataset, entities: scopedEntities };
  const suffix = scope === 'all' ? '全站' : scope === 'bay' ? (activeBay || '当前间隔') : `设备${selectedId ?? ''}`;
  const baseName = `${dataset.name}_${suffix}`;

  if (format === 'xlsx') {
    return {
      filename: `${baseName}_台账核对表.xlsx`,
      data: exportSemanticXlsxBytes(scopedEntities, ledger),
      mime: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      count: scopedEntities.length,
    };
  }
  if (format === 'csv') {
    return {
      filename: `${baseName}_结构化清单.csv`,
      data: exportSemanticCsv(scopedEntities, ledger),
      mime: 'text/csv;charset=utf-8',
      count: scopedEntities.length,
    };
  }
  if (format === 'xml') {
    return {
      filename: `${baseName}_点位模型.xml`,
      data: exportDocument57Xml(scopedDataset, ledger),
      mime: 'application/xml;charset=utf-8',
      count: scopedEntities.length,
    };
  }
  return {
    filename: `${baseName}_语义与OBB.json`,
    data: exportSemanticLedgerJson(scopedDataset, ledger),
    mime: 'application/json;charset=utf-8',
    count: scopedEntities.length,
  };
}
