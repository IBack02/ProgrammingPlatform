// ResourceProvider state: DemoProvider (deterministic synthetic) or imported records.
import { useMemo, useState } from 'react';
import type { ResourceRecord } from '../domain/types';
import { generateSynthetic } from '../domain/synthetic';
import { localDays, spanWindow, type PeriodWindow } from '../domain/period';
import { cachedCityDataset, loadAkimatArea, loadTemplates, syntheticFeatures } from '../data/repository';
import fixtureJson from '../../data/examples/resources.json';

/** Demo window: 7 local days ending with the contract's demo day 2026-12-04 (+05:00). */
export const DAYS: PeriodWindow[] = localDays('2026-11-28', 7);
export const WEEK: PeriodWindow = spanWindow('week', DAYS);
export const DEFAULT_PERIOD_ID = '2026-12-04';

export function periodById(id: string): PeriodWindow {
  return id === 'week' ? WEEK : (DAYS.find((d) => d.id === id) ?? DAYS[DAYS.length - 1]);
}

let syntheticCache: ResourceRecord[] | null = null;
let cityAdded = false;
/**
 * Synthetic baseline: generated (deterministic) for the akimat area; for the template scene the
 * coordinator's fixture data/examples/resources.json (one day, control sums 252 kWh / 12.6 m³).
 */
export function syntheticBaseline(): ResourceRecord[] {
  if (!syntheticCache) {
    const templateIds = new Set(loadTemplates(0).buildings.map((b) => b.record.building_id));
    const fixture = (fixtureJson as unknown as ResourceRecord[]).filter((r) => templateIds.has(r.building_id));
    syntheticCache = [...generateSynthetic(syntheticFeatures(loadAkimatArea()), DAYS), ...fixture];
  }
  const city = cachedCityDataset();
  if (city && !cityAdded) {
    const existing = new Set(syntheticCache.map((r) => r.building_id));
    // Keep shared building IDs on the same baseline in both city and district views.
    const features = syntheticFeatures(city).filter((b) => !existing.has(b.building_id));
    syntheticCache = [...syntheticCache, ...generateSynthetic(features, DAYS)];
    cityAdded = true;
  }
  return syntheticCache;
}

export interface ResourceState {
  records: ResourceRecord[];
  origin: 'synthetic' | 'imported' | 'synthetic+imported';
  label: string;
}

export function useResources() {
  const initial = useMemo<ResourceState>(() => ({ records: syntheticBaseline(), origin: 'synthetic', label: 'demo-synthetic-v1' }), []);
  const [state, setState] = useState<ResourceState>(initial);
  return {
    state,
    refreshSynthetic() {
      const records = syntheticBaseline();
      setState((s) => s.origin === 'synthetic' ? { ...s, records } : s);
    },
    replace(records: ResourceRecord[], label: string) {
      setState({ records, origin: 'imported', label });
    },
    merge(records: ResourceRecord[], label: string) {
      setState((s) => ({ records, origin: s.origin === 'synthetic' ? 'synthetic+imported' : s.origin, label: `${s.label} + ${label}` }));
    },
    restoreSynthetic() {
      setState({ records: syntheticBaseline(), origin: 'synthetic', label: 'demo-synthetic-v1' });
    },
  };
}
