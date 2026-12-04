import { describe, expect, it } from 'vitest';
import fixture from '../../data/examples/resources.json';
import { applyScenario } from './scenario';
import { aggregateByBuilding, summarize } from './aggregate';
import { localDay, localDays, spanWindow } from './period';
import type { ResourceRecord } from './types';
import { generateSynthetic } from './synthetic';
import { makeColorScale, NO_DATA_COLOR } from './colorScale';

const base = fixture as unknown as ResourceRecord[];
const DAY = localDay('2026-12-04');
const ids = ['demo-house', 'demo-apartment-5f'];
const total = (recs: ResourceRecord[], m: 'electricity' | 'water') => summarize(aggregateByBuilding(recs, m, DAY), ids, m).total;

describe('scenario engine', () => {
  it('fixture control sums: 252 kWh / 12.6 m³ → −20% → 201.6 / 10.08', () => {
    expect(total(base, 'electricity')).toBeCloseTo(252, 9);
    expect(total(base, 'water')).toBeCloseTo(12.6, 9);
    const s = applyScenario(base, { ids, reduction: { electricity: 20, water: 20 } });
    expect(total(s, 'electricity')).toBeCloseTo(201.6, 9);
    expect(total(s, 'water')).toBeCloseTo(10.08, 9);
  });
  it('0% = baseline, 100% = 0 for selected, unselected unchanged', () => {
    const zero = applyScenario(base, { ids, reduction: { electricity: 0, water: 0 } });
    expect(zero.map((r) => r.value)).toEqual(base.map((r) => r.value));
    const full = applyScenario(base, { ids: ['demo-house'], reduction: { electricity: 100, water: 100 } });
    for (const r of full) {
      const orig = base.find((b) => b.building_id === r.building_id && b.metric === r.metric)!;
      expect(r.value).toBe(r.building_id === 'demo-house' ? 0 : orig.value);
    }
  });
  it('does not mutate baseline; re-applying does not compound', () => {
    const snap = JSON.stringify(base);
    const sc = { ids, reduction: { electricity: 50, water: 10 } };
    const a = applyScenario(base, sc);
    const b = applyScenario(base, sc);
    expect(JSON.stringify(base)).toBe(snap);
    expect(a).toEqual(b);
    expect(total(a, 'electricity')).toBeCloseTo(126, 9);
  });
  it('null stays null (no data is not zero)', () => {
    const recs: ResourceRecord[] = [{ ...base[0], value: null }];
    expect(applyScenario(recs, { ids, reduction: { electricity: 50, water: 50 } })[0].value).toBeNull();
  });
  it('clamps percentages to 0..100', () => {
    const s = applyScenario(base, { ids, reduction: { electricity: 150, water: -10 } });
    expect(total(s, 'electricity')).toBe(0);
    expect(total(s, 'water')).toBeCloseTo(12.6, 9);
  });
});

describe('period aggregation', () => {
  const days = localDays('2026-11-28', 7);
  const week = spanWindow('week', days);
  const rec = (start: string, end: string, value: number | null): ResourceRecord => ({ ...base[0], period_start: start, period_end: end, value });
  it('only fully contained intervals are selected; coverage is reported', () => {
    const recs = [
      rec('2026-12-03T00:00:00+05:00', '2026-12-04T00:00:00+05:00', 5),
      rec('2026-12-04T00:00:00+05:00', '2026-12-05T00:00:00+05:00', null),
      rec('2026-12-04T12:00:00+05:00', '2026-12-05T12:00:00+05:00', 99), // crosses the window end
    ];
    const v = aggregateByBuilding(recs, 'electricity', week).get('demo-house')!;
    expect(v.value).toBe(5);
    expect(v.complete).toBe(false);
    expect(v.nullRecords).toBe(1);
    expect(v.coveredMs).toBe(86_400_000);
  });
  it('day windows use +05:00', () => {
    expect(DAY.start).toBe('2026-12-04T00:00:00+05:00');
    expect(DAY.endMs - DAY.startMs).toBe(86_400_000);
    expect(new Date(DAY.startMs).toISOString()).toBe('2026-12-03T19:00:00.000Z');
  });
});

describe('synthetic provider & colour scale', () => {
  const feats = [
    { building_id: 'a', type: 'detached' as const, footprint_m2: 120, storeys_for_synthetic: 1 },
    { building_id: 'b', type: 'public' as const, footprint_m2: 4000, storeys_for_synthetic: 6 },
  ];
  it('is deterministic and labelled synthetic', () => {
    const x = generateSynthetic(feats, localDays('2026-11-28', 7));
    const y = generateSynthetic(feats, localDays('2026-11-28', 7));
    expect(x).toEqual(y);
    expect(x.every((r) => r.data_kind === 'synthetic' && (r.unit === 'kWh') === (r.metric === 'electricity'))).toBe(true);
  });
  it('no data colour differs from a real zero', () => {
    const s = makeColorScale('water', [0, 1, 2]);
    expect(s.color(null)).toBe(NO_DATA_COLOR);
    expect(s.color(0)).not.toBe(NO_DATA_COLOR);
    expect(s.color(2)).toBe(s.color(5)); // above max clamps, same scale for scenario
    expect(s.color(0)).not.toBe(s.color(2));
  });
});
