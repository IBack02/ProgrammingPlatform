// Scenario engine «Экономия ресурсов»: new = baseline × (1 − pct/100) for the fixed list of ids,
// same metric and window. Pure: the baseline array is never mutated; re-applying recomputes from
// baseline (no compounding); reset = drop the scenario.

import type { Metric, ResourceRecord } from './types';

export interface Scenario {
  /** ids fixed at the moment of applying */
  ids: readonly string[];
  reduction: Record<Metric, number>; // percent 0..100
}

export function clampPct(v: number): number {
  if (!Number.isFinite(v)) return 0;
  return Math.min(100, Math.max(0, v));
}

export function applyScenario(baseline: readonly ResourceRecord[], sc: Scenario): ResourceRecord[] {
  const ids = new Set(sc.ids);
  const factor: Record<Metric, number> = {
    electricity: 1 - clampPct(sc.reduction.electricity) / 100,
    water: 1 - clampPct(sc.reduction.water) / 100,
  };
  return baseline.map((r) => {
    if (!ids.has(r.building_id) || r.value === null) return r;
    const v = r.value * factor[r.metric];
    return { ...r, value: Math.abs(v) < 1e-12 ? 0 : v };
  });
}

export interface Delta {
  baseline: number;
  scenario: number;
  delta: number;
  pct: number | null;
}

export function delta(baseline: number, scenario: number): Delta {
  const d = scenario - baseline;
  return { baseline, scenario, delta: d, pct: baseline > 0 ? (d / baseline) * 100 : null };
}
