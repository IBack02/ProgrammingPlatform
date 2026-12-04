import { describe, expect, it } from 'vitest';
import { buildPreview, commitImport, parseCsv, parseJson, suggestMapping, toCanonicalCsv, CANONICAL_CSV_HEADER } from './importPipeline';
import type { ResourceRecord } from './types';

const IDS = new Set(['b-1', 'b-2', 'b-3', 'demo-house']);
const D = '2026-12-04T00:00:00+05:00,2026-12-05T00:00:00+05:00';
const csv = (lines: string[]) => [CANONICAL_CSV_HEADER, ...lines].join('\n');
const run = (text: string, ids = IDS) => {
  const p = parseCsv(text, ',');
  return buildPreview(p, suggestMapping(p.headers), ids);
};
const codes = (pv: ReturnType<typeof run>) => pv.issues.map((i) => i.code);

describe('import pipeline', () => {
  it('accepts a canonical row; empty value → null, 0 stays 0', () => {
    const pv = run(csv([`b-1,electricity,${D},12.5,kWh,synthetic,s`, `b-1,water,${D},,m3,synthetic,s`, `b-2,water,${D},0,m3,observed,s`]));
    expect(pv.issues).toEqual([]);
    expect(pv.accepted.map((r) => r.record.value)).toEqual([12.5, null, 0]);
  });
  it('parses quoted fields with commas (real CSV parser)', () => {
    const pv = run(csv([`b-1,electricity,${D},5,kWh,synthetic,"src, with comma"`]));
    expect(pv.accepted[0].record.source_id).toBe('src, with comma');
  });
  it('unknown id is reported, not auto-matched', () => {
    const pv = run(csv([`zzz,electricity,${D},5,kWh,synthetic,s`]));
    expect(pv.unknownIds).toEqual(['zzz']);
    expect(codes(pv)).toEqual(['unknown_id']);
    expect(pv.accepted).toHaveLength(0);
  });
  it('negative, NaN, wrong unit, power instead of energy', () => {
    const pv = run(
      csv([
        `b-1,electricity,${D},-1,kWh,synthetic,s`,
        `b-1,water,${D},abc,m3,synthetic,s`,
        `b-2,water,${D},3,kWh,synthetic,s`,
        `b-3,electricity,${D},3,kW,synthetic,s`,
      ]),
    );
    expect(codes(pv)).toEqual(['negative_value', 'invalid_value', 'unit_mismatch', 'power_not_energy']);
    expect(pv.accepted).toHaveLength(0);
  });
  it('rejects conflicting duplicates (never sums) and overlapping intervals', () => {
    const pv = run(
      csv([
        `b-1,electricity,${D},10,kWh,synthetic,s`,
        `b-1,electricity,${D},11,kWh,synthetic,s`,
        `b-2,water,2026-12-04T00:00:00+05:00,2026-12-04T18:00:00+05:00,1,m3,synthetic,s`,
        `b-2,water,2026-12-04T12:00:00+05:00,2026-12-05T00:00:00+05:00,1,m3,synthetic,s`,
        `b-3,water,${D},1,m3,synthetic,s`,
      ]),
    );
    expect(pv.accepted.map((r) => r.record.building_id)).toEqual(['b-3']);
    expect(codes(pv)).toContain('conflicting_duplicate');
    expect(codes(pv)).toContain('overlap');
  });
  it('requires explicit timezone and end > start', () => {
    const pv = run(csv([`b-1,electricity,2026-12-04T00:00:00,2026-12-05T00:00:00,1,kWh,synthetic,s`, `b-1,water,2026-12-05T00:00:00+05:00,2026-12-04T00:00:00+05:00,1,m3,synthetic,s`]));
    expect(codes(pv)).toEqual(['bad_timestamp', 'bad_timestamp', 'period_order']);
  });
  it('rejects impossible calendar dates and invalid clock/offset values without changing current records', () => {
    const current = run(csv([`b-1,electricity,${D},12,kWh,synthetic,s`])).accepted.map((r) => r.record);
    for (const bad of ['2026-02-30T00:00:00+05:00', '2026-04-31T00:00:00+05:00', '2026-02-29T00:00:00Z', '2026-12-04T24:00:00Z', '2026-12-04T12:00:00+05:60']) {
      const preview = run(csv([`b-1,electricity,${bad},2027-01-01T00:00:00Z,99,kWh,observed,s`]));
      expect(codes(preview)).toContain('bad_timestamp');
      expect(preview.accepted).toHaveLength(0);
      expect(commitImport(current, preview.accepted, 'merge_reject_conflicts').next).toEqual(current);
    }
  });
  it('accepts a leap day and recognises equivalent offset timestamps as conflicting', () => {
    const leap = run(csv(['b-1,electricity,2028-02-29T00:00:00+05:00,2028-03-01T00:00:00+05:00,1,kWh,observed,s']));
    expect(leap.issues).toEqual([]);
    const equivalent = run(csv([`b-1,electricity,${D},1,kWh,observed,s`, 'b-1,electricity,2026-12-03T19:00:00Z,2026-12-04T19:00:00Z,2,kWh,observed,s']));
    expect(equivalent.accepted).toHaveLength(0);
    expect(codes(equivalent)).toContain('conflicting_duplicate');
  });
  it('external columns + litres need explicit conversion', () => {
    const text = ['ID здания;Ресурс;Начало;Конец;Расход;Ед.', 'b-1;вода;2026-12-04T00:00:00+05:00;2026-12-05T00:00:00+05:00;1500;л', 'b-1;электроэнергия;2026-12-04T00:00:00+05:00;2026-12-05T00:00:00+05:00;30,5;кВт·ч'].join('\n');
    const p = parseCsv(text, ';');
    const m = suggestMapping(p.headers);
    expect(m.columns.building_id).toBe('ID здания');
    m.defaults = { data_kind: 'observed', source_id: 'ext' };
    const noConv = buildPreview(p, m, IDS);
    expect(noConv.issues.map((i) => i.code)).toEqual(['liters_need_conversion']);
    const conv = buildPreview(p, { ...m, convertLitersToM3: true }, IDS);
    expect(conv.issues).toEqual([]);
    expect(conv.accepted.map((r) => [r.record.metric, r.record.value, r.record.unit])).toEqual([
      ['water', 1.5, 'm3'],
      ['electricity', 30.5, 'kWh'],
    ]);
  });
  it('missing period is not guessed', () => {
    const p = parseCsv('building_id,metric,value,unit,data_kind,source_id\nb-1,electricity,1,kWh,synthetic,s', ',');
    const pv = buildPreview(p, suggestMapping(p.headers), IDS);
    expect(pv.issues.map((i) => i.code)).toEqual(['missing_period']);
  });
  it('JSON: array or {records}; non-array is an error', () => {
    const rec = { building_id: 'b-1', metric: 'water', period_start: '2026-12-04T00:00:00+05:00', period_end: '2026-12-05T00:00:00+05:00', value: 2, unit: 'm3', data_kind: 'synthetic', source_id: 's' };
    for (const text of [JSON.stringify([rec]), JSON.stringify({ records: [rec] })]) {
      const p = parseJson(text);
      expect(buildPreview(p, suggestMapping(p.headers), IDS).accepted).toHaveLength(1);
    }
    expect(parseJson('{"a":1}').issues[0].code).toBe('not_array');
    expect(parseJson('not json').issues[0].code).toBe('parse_error');
  });
});

describe('commit', () => {
  const base: ResourceRecord[] = [
    { schema_version: '1.0', building_id: 'b-1', metric: 'electricity', period_start: '2026-12-04T00:00:00+05:00', period_end: '2026-12-05T00:00:00+05:00', value: 10, unit: 'kWh', data_kind: 'synthetic', source_id: 'demo' },
  ];
  const incoming = run(csv([`b-1,electricity,${D},99,kWh,observed,imp`, `b-2,electricity,${D},5,kWh,observed,imp`])).accepted;

  it('replace swaps the whole set; current array is not mutated', () => {
    const snapshot = JSON.stringify(base);
    const r = commitImport(base, incoming, 'replace');
    expect(r.next.map((x) => x.value)).toEqual([99, 5]);
    expect(JSON.stringify(base)).toBe(snapshot);
  });
  it('merge rejects conflicts with existing rows instead of summing', () => {
    const r = commitImport(base, incoming, 'merge_reject_conflicts');
    expect(r.added).toBe(1);
    expect(r.rejected.map((x) => x.code)).toEqual(['conflict_existing']);
    expect(r.next.find((x) => x.building_id === 'b-1')!.value).toBe(10);
  });
  it('canonical CSV round-trip keeps null distinct from 0', () => {
    const recs: ResourceRecord[] = [
      { ...base[0], value: null },
      { ...base[0], building_id: 'b-2', value: 0 },
    ];
    const pv = run(toCanonicalCsv(recs));
    expect(pv.accepted.map((r) => r.record.value)).toEqual([null, 0]);
  });
});
