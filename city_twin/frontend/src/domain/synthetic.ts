// Deterministic synthetic consumption (DemoProvider). Same config + same building ids → same numbers,
// on every render and every machine. Independent from geometry objects: it only receives scalar features.

import type { BuildingType, Metric, ResourceRecord } from './types';
import type { PeriodWindow } from './period';

export const SYNTHETIC_SOURCE_ID = 'demo-synthetic-v1';
export const SYNTHETIC_SEED = 20261204;

export interface SyntheticFeatures {
  building_id: string;
  type: BuildingType;
  /** footprint area, m² (from geometry) */
  footprint_m2: number;
  /** storeys used ONLY for the synthetic intensity, never shown as a fact */
  storeys_for_synthetic: number;
}

/** FNV-1a 32-bit */
export function hash32(s: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/** uniform [0,1) from string key + seed */
export function rand01(key: string, seed = SYNTHETIC_SEED): number {
  let t = (hash32(key) ^ seed) >>> 0;
  t = (t + 0x6d2b79f5) >>> 0;
  let r = Math.imul(t ^ (t >>> 15), 1 | t);
  r = (r + Math.imul(r ^ (r >>> 7), 61 | r)) ^ r;
  return ((r ^ (r >>> 14)) >>> 0) / 4294967296;
}

// Illustrative daily intensities per m² of (synthetic) floor area. Not measured, not norms.
const INTENSITY: Record<BuildingType, Record<Metric, number>> = {
  detached: { electricity: 0.09, water: 0.0035 },
  apartments: { electricity: 0.1, water: 0.0045 },
  public: { electricity: 0.16, water: 0.0018 },
  commercial: { electricity: 0.2, water: 0.002 },
  industrial: { electricity: 0.25, water: 0.003 },
  unknown: { electricity: 0.12, water: 0.0028 },
};

const round = (v: number, d: number) => Math.round(v * 10 ** d) / 10 ** d;

export interface SyntheticOptions {
  seed?: number;
  /** share of building/metric streams without any data (to demo "Нет данных") */
  missingStreamRate?: number;
  /** share of single days with explicit null value */
  missingDayRate?: number;
}

export function generateSynthetic(features: SyntheticFeatures[], days: PeriodWindow[], opt: SyntheticOptions = {}): ResourceRecord[] {
  const seed = opt.seed ?? SYNTHETIC_SEED;
  const missStream = opt.missingStreamRate ?? 0.06;
  const missDay = opt.missingDayRate ?? 0.03;
  const out: ResourceRecord[] = [];
  for (const f of features) {
    const floor = Math.max(1, f.footprint_m2) * Math.max(1, f.storeys_for_synthetic);
    for (const metric of ['electricity', 'water'] as Metric[]) {
      if (rand01(`${f.building_id}|${metric}|stream`, seed) < missStream) continue; // no records at all
      const bias = 0.75 + 0.5 * rand01(`${f.building_id}|${metric}|bias`, seed);
      for (const d of days) {
        const dow = new Date(d.startMs + 5 * 3600_000).getUTCDay(); // local weekday
        const weekend = dow === 0 || dow === 6;
        const weekFactor = f.type === 'public' || f.type === 'commercial' ? (weekend ? 0.45 : 1.05) : weekend ? 1.08 : 0.97;
        const noise = 0.9 + 0.2 * rand01(`${f.building_id}|${metric}|${d.id}`, seed);
        const missing = rand01(`${f.building_id}|${metric}|${d.id}|null`, seed) < missDay;
        const value = missing ? null : round(floor * INTENSITY[f.type][metric] * bias * weekFactor * noise, metric === 'water' ? 3 : 1);
        out.push({
          schema_version: '1.0',
          building_id: f.building_id,
          metric,
          period_start: d.start,
          period_end: d.end,
          value,
          unit: metric === 'electricity' ? 'kWh' : 'm3',
          data_kind: 'synthetic',
          source_id: SYNTHETIC_SOURCE_ID,
        });
      }
    }
  }
  return out;
}
