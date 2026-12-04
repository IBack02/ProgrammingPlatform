// Generates demo import files in public/samples from the OSM snapshot ids (Claude-owned script).
// The numbers are SYNTHETIC illustrations for testing the import path, not meter readings.
import { readFileSync, writeFileSync, mkdirSync } from 'node:fs';
const raw = JSON.parse(readFileSync('src/data/osm/akimat-area.overpass.json', 'utf8'));
const ids = raw.elements.filter((e) => e.tags?.building && e.type !== 'node').map((e) => `osm-${e.type}-${e.id}`);
const akimat = 'osm-relation-6745419';
const school = 'osm-relation-6679386';
const day = ['2026-12-04T00:00:00+05:00', '2026-12-05T00:00:00+05:00'];
const rows = [['building_id', 'metric', 'period_start', 'period_end', 'value', 'unit', 'data_kind', 'source_id']];
const pick = ids.slice(0, 12);
pick.forEach((id, i) => {
  rows.push([id, 'electricity', ...day, String(id === akimat ? 5200 : 40 + i * 17), 'kWh', 'synthetic', 'sample-import-v1']);
  rows.push([id, 'water', ...day, i === 3 ? '' : i === 4 ? '0' : String(1.5 + i * 0.4), 'm3', 'synthetic', 'sample-import-v1']);
});
for (const id of [akimat, school]) if (!pick.includes(id)) {
  rows.push([id, 'electricity', ...day, id === akimat ? '5200' : '1900', 'kWh', 'synthetic', 'sample-import-v1']);
  rows.push([id, 'water', ...day, id === akimat ? '41.5' : '22', 'm3', 'synthetic', 'sample-import-v1']);
}
const csv = (r) => r.map((c) => (/[",\n;]/.test(c) ? `"${c.replace(/"/g, '""')}"` : c)).join(',');
mkdirSync('public/samples', { recursive: true });
writeFileSync('public/samples/akimat-area-2026-12-04.csv', rows.map(csv).join('\n') + '\n');
const hdr = rows[0];
writeFileSync(
  'public/samples/akimat-area-2026-12-04.json',
  JSON.stringify(rows.slice(1).map((r) => {
    const o = { schema_version: '1.0' };
    hdr.forEach((h, k) => (o[h] = h === 'value' ? (r[k] === '' ? null : Number(r[k])) : r[k]));
    return o;
  }), null, 1) + '\n',
);
// Error demo: each bad row demonstrates one contract rule.
const err = [
  hdr,
  [ids[0], 'electricity', ...day, '55', 'kWh', 'synthetic', 'errors-demo'], // ok
  ['osm-way-999999999', 'electricity', ...day, '10', 'kWh', 'synthetic', 'errors-demo'], // unknown id
  [ids[1], 'electricity', ...day, '-4', 'kWh', 'synthetic', 'errors-demo'], // negative
  [ids[2], 'water', ...day, '3', 'kWh', 'synthetic', 'errors-demo'], // wrong unit for water
  [ids[3], 'electricity', ...day, '12', 'kW', 'synthetic', 'errors-demo'], // power not energy
  [ids[4], 'electricity', ...day, '20', 'kWh', 'synthetic', 'errors-demo'], // dup A
  [ids[4], 'electricity', ...day, '25', 'kWh', 'synthetic', 'errors-demo'], // conflicting dup
  [ids[5], 'water', '2026-12-04T00:00:00+05:00', '2026-12-04T18:00:00+05:00', '1.2', 'm3', 'synthetic', 'errors-demo'], // overlap A
  [ids[5], 'water', '2026-12-04T12:00:00+05:00', '2026-12-05T00:00:00+05:00', '1.1', 'm3', 'synthetic', 'errors-demo'], // overlap B
  [ids[6], 'electricity', '2026-12-04T00:00:00', '2026-12-05T00:00:00', '9', 'kWh', 'synthetic', 'errors-demo'], // no timezone
  [ids[7], 'electricity', ...day, 'abc', 'kWh', 'synthetic', 'errors-demo'], // NaN
  [ids[8], 'water', ...day, '', 'm3', 'synthetic', 'errors-demo'], // ok: null (missing)
  [ids[9], 'water', ...day, '0', 'm3', 'synthetic', 'errors-demo'], // ok: real zero
  ['"quoted, id"', 'electricity', ...day, '1', 'kWh', 'synthetic', 'errors-demo'], // bad id with comma inside quotes
];
writeFileSync('public/samples/errors-demo.csv', err.map(csv).join('\n') + '\n');
// External export with other column names, semicolon delimiter, decimal comma, litres.
const ext = [['ID здания', 'Ресурс', 'Начало', 'Конец', 'Расход', 'Ед.']];
ids.slice(10, 20).forEach((id, i) => {
  ext.push([id, 'электроэнергия', ...day, `${(30 + i * 6.5).toFixed(1).replace('.', ',')}`, 'кВт·ч']);
  ext.push([id, 'вода', ...day, String(900 + i * 120), 'л']);
});
writeFileSync('public/samples/external-semicolon.csv', ext.map((r) => r.join(';')).join('\n') + '\n');
writeFileSync('public/samples/demo-templates.csv', readFileSync('data/examples/resources.csv', 'utf8'));
console.log('ids', ids.length, 'csv rows', rows.length - 1, 'errors rows', err.length - 1, 'external rows', ext.length - 1);
