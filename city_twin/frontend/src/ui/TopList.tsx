import type { Dict } from '../i18n';
import type { BuildingValue } from '../domain/aggregate';
import type { Metric } from '../domain/types';
import { fmtValue, unitLabel } from './format';

/** Top-5 of the shown buildings for the active metric (scenario values if a scenario is applied). */
export function TopList(p: {
  t: Dict;
  metric: Metric;
  ids: string[];
  names: Map<string, string>;
  values: Map<string, BuildingValue>;
  selected: string | null;
  onSelect(id: string): void;
}) {
  const rows = p.ids
    .map((id) => ({ id, v: p.values.get(id)?.value ?? null }))
    .filter((r): r is { id: string; v: number } => r.v !== null)
    .sort((a, b) => b.v - a.v)
    .slice(0, 5);
  if (!rows.length) return null;
  return (
    <div className="card summary">
      <div className="card-title">
        {p.metric === 'electricity' ? '⚡' : '💧'} {p.t.topConsumers}
      </div>
      <ol className="toplist">
        {rows.map((r) => (
          <li key={r.id} className={p.selected === r.id ? 'sel' : ''} onClick={() => p.onSelect(r.id)}>
            <span className="nm">{p.names.get(r.id) ?? r.id}</span>
            <b>
              {fmtValue(r.v, p.metric)} {unitLabel(p.metric)}
            </b>
          </li>
        ))}
      </ol>
    </div>
  );
}
