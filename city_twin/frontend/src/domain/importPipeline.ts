// Resource import: parse → normalize (column mapping) → validate → join (by building_id) → commit.
// Every stage is a pure function. A bad file never touches the current dataset: commit() returns a
// new array and is only called after the user has seen the preview.

import Papa from 'papaparse';
import type { DataKind, Metric, ResourceRecord, Unit } from './types';
import { UNIT_FOR_METRIC } from './types';
import { overlaps, parseIsoWithOffset } from './period';

export type CanonicalField =
  | 'building_id'
  | 'metric'
  | 'period_start'
  | 'period_end'
  | 'value'
  | 'unit'
  | 'data_kind'
  | 'source_id';

export const CANONICAL_FIELDS: CanonicalField[] = [
  'building_id',
  'metric',
  'period_start',
  'period_end',
  'value',
  'unit',
  'data_kind',
  'source_id',
];
export const CANONICAL_CSV_HEADER = CANONICAL_FIELDS.join(',');

export type IssueCode =
  | 'parse_error'
  | 'not_array'
  | 'missing_field'
  | 'bad_id'
  | 'unknown_metric'
  | 'unknown_unit'
  | 'power_not_energy'
  | 'flow_not_volume'
  | 'unit_mismatch'
  | 'liters_need_conversion'
  | 'invalid_value'
  | 'negative_value'
  | 'missing_period'
  | 'bad_timestamp'
  | 'period_order'
  | 'bad_data_kind'
  | 'duplicate_key'
  | 'conflicting_duplicate'
  | 'overlap'
  | 'unknown_id'
  | 'conflict_existing';

export interface RowIssue {
  row: number; // 1-based data row (header excluded); 0 = whole file
  code: IssueCode;
  field?: string;
  detail?: string;
}

export type RawRow = Record<string, unknown>;

export interface ParseResult {
  headers: string[];
  rows: RawRow[];
  issues: RowIssue[];
}

export type Delimiter = ',' | ';' | '\t';

// ---------- 1. parse ----------

export function parseCsv(text: string, delimiter: Delimiter = ','): ParseResult {
  const res = Papa.parse<RawRow>(text.replace(/^﻿/, ''), {
    header: true,
    delimiter,
    skipEmptyLines: 'greedy',
    transformHeader: (h) => h.trim(),
  });
  const issues: RowIssue[] = res.errors.map((e) => ({
    row: typeof e.row === 'number' ? e.row + 1 : 0,
    code: 'parse_error' as const,
    detail: `${e.code}: ${e.message}`,
  }));
  return { headers: res.meta.fields ?? [], rows: res.data, issues };
}

export function parseJson(text: string): ParseResult {
  let data: unknown;
  try {
    data = JSON.parse(text.replace(/^﻿/, ''));
  } catch (e) {
    return { headers: [], rows: [], issues: [{ row: 0, code: 'parse_error', detail: (e as Error).message }] };
  }
  const arr = Array.isArray(data)
    ? data
    : data && typeof data === 'object' && Array.isArray((data as { records?: unknown }).records)
      ? (data as { records: unknown[] }).records
      : null;
  if (!arr) return { headers: [], rows: [], issues: [{ row: 0, code: 'not_array', detail: 'expected array or {records:[...]}' }] };
  const headers = new Set<string>();
  const rows: RawRow[] = [];
  const issues: RowIssue[] = [];
  arr.forEach((r, i) => {
    if (r && typeof r === 'object' && !Array.isArray(r)) {
      Object.keys(r).forEach((k) => headers.add(k));
      rows.push(r as RawRow);
    } else {
      rows.push({});
      issues.push({ row: i + 1, code: 'parse_error', detail: 'row is not an object' });
    }
  });
  return { headers: [...headers], rows, issues };
}

// ---------- 2. normalize (mapping of external columns) ----------

export interface ColumnMapping {
  /** canonical field → source column name ('' = not mapped) */
  columns: Partial<Record<CanonicalField, string>>;
  /** constants used when a column is not mapped */
  defaults: { metric?: Metric; unit?: Unit; data_kind?: DataKind; source_id?: string };
  /** explicit opt-in: litres are divided by 1000 to m³ */
  convertLitersToM3: boolean;
}

const HEADER_ALIASES: Record<CanonicalField, string[]> = {
  building_id: ['building_id', 'id', 'building', 'здание', 'id здания', 'ид', 'ғимарат', 'ғимарат id', 'объект'],
  metric: ['metric', 'resource', 'ресурс', 'показатель', 'көрсеткіш', 'вид', 'type'],
  period_start: ['period_start', 'start', 'from', 'начало', 'с', 'басы', 'date_from'],
  period_end: ['period_end', 'end', 'to', 'конец', 'по', 'соңы', 'date_to'],
  value: ['value', 'значение', 'расход', 'объем', 'объём', 'мән', 'шығын', 'consumption', 'amount'],
  unit: ['unit', 'ед', 'ед.', 'единица', 'единицы', 'бірлік', 'units'],
  data_kind: ['data_kind', 'kind', 'тип данных', 'деректер түрі'],
  source_id: ['source_id', 'source', 'источник', 'дереккөз'],
};

/** Suggest a mapping from headers (case/space-insensitive aliases). User can edit it in the preview. */
export function suggestMapping(headers: string[]): ColumnMapping {
  const norm = (s: string) => s.trim().toLowerCase().replace(/\s+/g, ' ');
  const columns: Partial<Record<CanonicalField, string>> = {};
  for (const f of CANONICAL_FIELDS) {
    const hit = headers.find((h) => HEADER_ALIASES[f].includes(norm(h)));
    if (hit) columns[f] = hit;
  }
  return { columns, defaults: {}, convertLitersToM3: false };
}

const METRIC_ALIASES: Record<string, Metric> = {
  electricity: 'electricity',
  energy: 'electricity',
  power_energy: 'electricity',
  электроэнергия: 'electricity',
  электричество: 'electricity',
  энергия: 'electricity',
  электр: 'electricity',
  'электр энергиясы': 'electricity',
  энергиясы: 'electricity',
  water: 'water',
  вода: 'water',
  су: 'water',
};

type UnitToken = Unit | 'L' | 'kW' | 'm3/h';
const UNIT_ALIASES: Record<string, UnitToken> = {
  kwh: 'kWh',
  'квт·ч': 'kWh',
  'квт*ч': 'kWh',
  квтч: 'kWh',
  'квт.ч': 'kWh',
  'квт ч': 'kWh',
  m3: 'm3',
  'm³': 'm3',
  м3: 'm3',
  'м³': 'm3',
  'куб.м': 'm3',
  'куб. м': 'm3',
  l: 'L',
  л: 'L',
  литр: 'L',
  liters: 'L',
  kw: 'kW',
  квт: 'kW',
  'm3/h': 'm3/h',
  'м3/ч': 'm3/h',
  'm³/h': 'm3/h',
};

export interface NormalizedRow {
  row: number;
  record: ResourceRecord;
  startMs: number;
  endMs: number;
}

function cell(row: RawRow, col: string | undefined): unknown {
  if (!col) return undefined;
  return row[col];
}

function str(v: unknown): string | null {
  if (v === undefined || v === null) return null;
  const s = String(v).trim();
  return s === '' ? null : s;
}

export function parseValue(v: unknown): { ok: true; value: number | null } | { ok: false; code: 'invalid_value' | 'negative_value' } {
  if (v === undefined || v === null) return { ok: true, value: null };
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) return { ok: false, code: 'invalid_value' };
    return v < 0 ? { ok: false, code: 'negative_value' } : { ok: true, value: v };
  }
  const s = String(v).trim();
  if (s === '' || s.toLowerCase() === 'null') return { ok: true, value: null };
  if (!/^-?\d+([.,]\d+)?([eE][-+]?\d+)?$/.test(s)) return { ok: false, code: 'invalid_value' };
  const n = Number(s.replace(',', '.'));
  if (!Number.isFinite(n)) return { ok: false, code: 'invalid_value' };
  return n < 0 ? { ok: false, code: 'negative_value' } : { ok: true, value: n };
}

export function normalizeRows(rows: RawRow[], mapping: ColumnMapping): { rows: NormalizedRow[]; issues: RowIssue[] } {
  const out: NormalizedRow[] = [];
  const issues: RowIssue[] = [];
  const c = mapping.columns;
  rows.forEach((raw, i) => {
    const row = i + 1;
    const rowIssues: RowIssue[] = [];
    const bid = str(cell(raw, c.building_id));
    if (!bid) rowIssues.push({ row, code: 'missing_field', field: 'building_id' });
    else if (!/^[a-z0-9][a-z0-9_-]*$/.test(bid)) rowIssues.push({ row, code: 'bad_id', field: 'building_id', detail: bid });

    const metricRaw = str(cell(raw, c.metric)) ?? mapping.defaults.metric ?? null;
    let metric: Metric | null = null;
    if (!metricRaw) rowIssues.push({ row, code: 'missing_field', field: 'metric' });
    else {
      metric = METRIC_ALIASES[metricRaw.toLowerCase()] ?? null;
      if (!metric) rowIssues.push({ row, code: 'unknown_metric', field: 'metric', detail: metricRaw });
    }

    const unitRaw = str(cell(raw, c.unit)) ?? mapping.defaults.unit ?? null;
    let unitTok: UnitToken | null = null;
    if (!unitRaw) rowIssues.push({ row, code: 'missing_field', field: 'unit' });
    else {
      unitTok = UNIT_ALIASES[unitRaw.toLowerCase().replace(/\s+/g, ' ')] ?? null;
      if (!unitTok) rowIssues.push({ row, code: 'unknown_unit', field: 'unit', detail: unitRaw });
      else if (unitTok === 'kW') rowIssues.push({ row, code: 'power_not_energy', field: 'unit', detail: unitRaw });
      else if (unitTok === 'm3/h') rowIssues.push({ row, code: 'flow_not_volume', field: 'unit', detail: unitRaw });
    }

    const pv = parseValue(cell(raw, c.value));
    let value: number | null = null;
    if (!pv.ok) rowIssues.push({ row, code: pv.code, field: 'value', detail: String(cell(raw, c.value)) });
    else value = pv.value;

    let unit: Unit | null = null;
    if (metric && unitTok && unitTok !== 'kW' && unitTok !== 'm3/h') {
      if (unitTok === 'L') {
        if (metric !== 'water') rowIssues.push({ row, code: 'unit_mismatch', field: 'unit', detail: `${metric}/${unitRaw}` });
        else if (!mapping.convertLitersToM3) rowIssues.push({ row, code: 'liters_need_conversion', field: 'unit', detail: unitRaw ?? '' });
        else {
          unit = 'm3';
          if (value !== null) value = value / 1000;
        }
      } else if (UNIT_FOR_METRIC[metric] !== unitTok) {
        rowIssues.push({ row, code: 'unit_mismatch', field: 'unit', detail: `${metric}/${unitRaw}` });
      } else unit = unitTok;
    }

    const ps = str(cell(raw, c.period_start));
    const pe = str(cell(raw, c.period_end));
    let startMs: number | null = null;
    let endMs: number | null = null;
    if (!ps || !pe) rowIssues.push({ row, code: 'missing_period', field: !ps ? 'period_start' : 'period_end' });
    else {
      startMs = parseIsoWithOffset(ps);
      endMs = parseIsoWithOffset(pe);
      if (startMs === null) rowIssues.push({ row, code: 'bad_timestamp', field: 'period_start', detail: ps });
      if (endMs === null) rowIssues.push({ row, code: 'bad_timestamp', field: 'period_end', detail: pe });
      if (startMs !== null && endMs !== null && endMs <= startMs) rowIssues.push({ row, code: 'period_order', detail: `${ps} → ${pe}` });
    }

    const kindRaw = str(cell(raw, c.data_kind)) ?? mapping.defaults.data_kind ?? null;
    if (!kindRaw) rowIssues.push({ row, code: 'missing_field', field: 'data_kind' });
    else if (!['synthetic', 'observed', 'estimated'].includes(kindRaw)) rowIssues.push({ row, code: 'bad_data_kind', field: 'data_kind', detail: kindRaw });

    const source = str(cell(raw, c.source_id)) ?? mapping.defaults.source_id ?? null;
    if (!source) rowIssues.push({ row, code: 'missing_field', field: 'source_id' });

    if (rowIssues.length) {
      issues.push(...rowIssues);
      return;
    }
    out.push({
      row,
      startMs: startMs!,
      endMs: endMs!,
      record: {
        schema_version: '1.0',
        building_id: bid!,
        metric: metric!,
        period_start: ps!,
        period_end: pe!,
        value,
        unit: unit!,
        data_kind: kindRaw as DataKind,
        source_id: source!,
      },
    });
  });
  return { rows: out, issues };
}

// ---------- 3. validate (cross-record inside the file) ----------

export function validateRows(rows: NormalizedRow[]): { rows: NormalizedRow[]; issues: RowIssue[] } {
  const issues: RowIssue[] = [];
  const bad = new Set<number>();
  const byKey = new Map<string, NormalizedRow>();
  const byStream = new Map<string, NormalizedRow[]>();
  for (const r of rows) {
    const k = `${r.record.building_id}|${r.record.metric}|${r.startMs}|${r.endMs}`;
    const prev = byKey.get(k);
    if (prev) {
      const same = prev.record.value === r.record.value;
      // Conflicting duplicates: both rows rejected; exact repeats: the repeat is rejected. Never summed.
      issues.push({ row: r.row, code: same ? 'duplicate_key' : 'conflicting_duplicate', detail: `row ${prev.row}` });
      bad.add(r.row);
      if (!same) bad.add(prev.row);
      continue;
    }
    byKey.set(k, r);
    const s = `${r.record.building_id}|${r.record.metric}`;
    const list = byStream.get(s) ?? [];
    for (const o of list) {
      if (overlaps(o.startMs, o.endMs, r.startMs, r.endMs)) {
        issues.push({ row: r.row, code: 'overlap', detail: `row ${o.row}` });
        bad.add(r.row);
        bad.add(o.row);
      }
    }
    list.push(r);
    byStream.set(s, list);
  }
  for (const r of rows) {
    if (bad.has(r.row) && !issues.some((i) => i.row === r.row)) {
      issues.push({ row: r.row, code: 'conflicting_duplicate', detail: 'conflicts with a later row' });
    }
  }
  return { rows: rows.filter((r) => !bad.has(r.row)), issues };
}

// ---------- 4. join ----------

export function joinRows(rows: NormalizedRow[], knownIds: ReadonlySet<string>): { rows: NormalizedRow[]; issues: RowIssue[]; unknownIds: string[] } {
  const unknown = new Set<string>();
  const issues: RowIssue[] = [];
  const ok: NormalizedRow[] = [];
  for (const r of rows) {
    if (knownIds.has(r.record.building_id)) ok.push(r);
    else {
      unknown.add(r.record.building_id);
      issues.push({ row: r.row, code: 'unknown_id', field: 'building_id', detail: r.record.building_id });
    }
  }
  return { rows: ok, issues, unknownIds: [...unknown] };
}

// ---------- preview = parse+normalize+validate+join, no side effects ----------

export interface ImportPreview {
  totalRows: number;
  accepted: NormalizedRow[];
  issues: RowIssue[];
  unknownIds: string[];
}

export function buildPreview(parsed: ParseResult, mapping: ColumnMapping, knownIds: ReadonlySet<string>): ImportPreview {
  const fileLevel = parsed.issues.filter((i) => i.row === 0);
  const rowParseIssues = parsed.issues.filter((i) => i.row > 0);
  const badParseRows = new Set(rowParseIssues.map((i) => i.row));
  const rowsForNormalize = parsed.rows.map((r, i) => (badParseRows.has(i + 1) ? null : r));
  const n = normalizeRows(
    rowsForNormalize.map((r) => r ?? {}),
    mapping,
  );
  const nRows = n.rows.filter((r) => !badParseRows.has(r.row));
  const nIssues = n.issues.filter((i) => !badParseRows.has(i.row));
  const v = validateRows(nRows);
  const j = joinRows(v.rows, knownIds);
  const issues = [...fileLevel, ...rowParseIssues, ...nIssues, ...v.issues, ...j.issues].sort((a, b) => a.row - b.row);
  return { totalRows: parsed.rows.length, accepted: j.rows, issues, unknownIds: j.unknownIds };
}

// ---------- 5. commit ----------

export type CommitStrategy = 'replace' | 'merge_reject_conflicts';

export interface CommitResult {
  next: ResourceRecord[];
  added: number;
  rejected: RowIssue[];
}

/**
 * replace: the imported rows become the whole dataset.
 * merge_reject_conflicts: keep current rows; incoming rows with the same key or an overlapping
 * interval for the same building/metric are rejected (never summed, never silently overwritten).
 */
export function commitImport(current: readonly ResourceRecord[], incoming: NormalizedRow[], strategy: CommitStrategy): CommitResult {
  if (strategy === 'replace') return { next: incoming.map((r) => r.record), added: incoming.length, rejected: [] };
  const streams = new Map<string, { s: number; e: number }[]>();
  for (const r of current) {
    const k = `${r.building_id}|${r.metric}`;
    const list = streams.get(k) ?? [];
    list.push({ s: Date.parse(r.period_start), e: Date.parse(r.period_end) });
    streams.set(k, list);
  }
  const next = [...current];
  const rejected: RowIssue[] = [];
  let added = 0;
  for (const r of incoming) {
    const k = `${r.record.building_id}|${r.record.metric}`;
    const list = streams.get(k) ?? [];
    if (list.some((x) => overlaps(x.s, x.e, r.startMs, r.endMs))) {
      rejected.push({ row: r.row, code: 'conflict_existing', detail: `${r.record.building_id} ${r.record.metric} ${r.record.period_start}` });
      continue;
    }
    list.push({ s: r.startMs, e: r.endMs });
    streams.set(k, list);
    next.push(r.record);
    added++;
  }
  return { next, added, rejected };
}

/** Serialize records to the canonical CSV (quotes handled by Papa). */
export function toCanonicalCsv(records: readonly ResourceRecord[]): string {
  return Papa.unparse(
    records.map((r) => ({ ...r, value: r.value === null ? '' : r.value })),
    { columns: CANONICAL_FIELDS, newline: '\n' },
  );
}
