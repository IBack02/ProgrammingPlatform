// Period selection and per-building aggregation. Sums only within one metric and unit,
// only intervals fully inside the window; coverage and gaps are reported, never hidden.

import type { DataKind, Metric, ResourceRecord, Unit } from './types';
import { UNIT_FOR_METRIC } from './types';
import { fullyInside, type PeriodWindow } from './period';

const dateCache = new Map<string, number>();
function epoch(value: string): number {
  let result = dateCache.get(value);
  if (result === undefined) {
    result = Date.parse(value);
    if (dateCache.size > 10000) dateCache.clear();
    dateCache.set(value, result);
  }
  return result;
}

export interface BuildingValue {
  building_id: string;
  /** null = no data ("Нет данных"); 0 is a valid zero */
  value: number | null;
  unit: Unit;
  /** seconds of the window covered by non-null records */
  coveredMs: number;
  windowMs: number;
  complete: boolean;
  records: number;
  nullRecords: number;
  kinds: DataKind[];
  sources: string[];
}

export function aggregateByBuilding(records: readonly ResourceRecord[], metric: Metric, w: PeriodWindow): Map<string, BuildingValue> {
  const unit = UNIT_FOR_METRIC[metric];
  const map = new Map<string, BuildingValue>();
  const windowMs = w.endMs - w.startMs;
  for (const r of records) {
    if (r.metric !== metric || r.unit !== unit) continue;
    const s = epoch(r.period_start);
    const e = epoch(r.period_end);
    if (!fullyInside(s, e, w)) continue;
    let bv = map.get(r.building_id);
    if (!bv) {
      bv = { building_id: r.building_id, value: null, unit, coveredMs: 0, windowMs, complete: false, records: 0, nullRecords: 0, kinds: [], sources: [] };
      map.set(r.building_id, bv);
    }
    bv.records++;
    if (!bv.kinds.includes(r.data_kind)) bv.kinds.push(r.data_kind);
    if (!bv.sources.includes(r.source_id)) bv.sources.push(r.source_id);
    if (r.value === null) {
      bv.nullRecords++;
      continue;
    }
    bv.value = (bv.value ?? 0) + r.value;
    bv.coveredMs += e - s;
  }
  for (const bv of map.values()) bv.complete = bv.coveredMs >= windowMs;
  return map;
}

export interface Summary {
  metric: Metric;
  unit: Unit;
  total: number;
  buildings: number;
  withData: number;
  complete: number;
  noData: number;
}

/** Summary over exactly the given (visible) ids — the same set that is drawn. */
export function summarize(values: Map<string, BuildingValue>, ids: readonly string[], metric: Metric): Summary {
  let total = 0,
    withData = 0,
    complete = 0;
  for (const id of ids) {
    const v = values.get(id);
    if (!v || v.value === null) continue;
    total += v.value;
    withData++;
    if (v.complete) complete++;
  }
  return { metric, unit: UNIT_FOR_METRIC[metric], total, buildings: ids.length, withData, complete, noData: ids.length - withData };
}
