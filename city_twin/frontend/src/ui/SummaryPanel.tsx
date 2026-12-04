import type { Dict } from '../i18n';
import type { Summary } from '../domain/aggregate';
import type { Scenario } from '../domain/scenario';
import { delta } from '../domain/scenario';
import type { BuildingType, Metric } from '../domain/types';
import { fmtPct, fmtValue, unitLabel } from './format';

export function SummaryPanel(p: {
  t: Dict;
  summaries: { electricity: Summary; water: Summary; sElectricity: Summary | null; sWater: Summary | null };
  scenario: Scenario | null;
  visibleCount: number;
  typeLabel: Record<BuildingType, string>;
}) {
  const { t } = p;
  const rows: { m: Metric; b: Summary; s: Summary | null }[] = [
    { m: 'electricity', b: p.summaries.electricity, s: p.summaries.sElectricity },
    { m: 'water', b: p.summaries.water, s: p.summaries.sWater },
  ];
  return (
    <div className="card summary">
      <div className="card-title">{t.summary}</div>
      <div className="muted small-note">
        {p.visibleCount} {t.buildings}
      </div>
      <table className="sum">
        <thead>
          <tr>
            <th />
            <th>{t.baseline}</th>
            {p.scenario && <th>{t.newValue}</th>}
            {p.scenario && <th>{t.delta}</th>}
          </tr>
        </thead>
        <tbody>
          {rows.map(({ m, b, s }) => {
            const d = s ? delta(b.total, s.total) : null;
            return (
              <tr key={m}>
                <th>
                  {m === 'electricity' ? '⚡' : '💧'} {unitLabel(m)}
                </th>
                <td>{fmtValue(b.total, m)}</td>
                {d && <td className="scen">{fmtValue(d.scenario, m)}</td>}
                {d && (
                  <td className={d.delta < 0 ? 'neg' : ''}>
                    {fmtValue(d.delta, m)} <small>({fmtPct(d.pct)})</small>
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      <div className="muted tiny">
        ⚡ {t.coverage}: {p.summaries.electricity.withData}/{p.summaries.electricity.buildings} · 💧 {t.coverage}: {p.summaries.water.withData}/
        {p.summaries.water.buildings}. {t.noData}: ⚡ {p.summaries.electricity.noData}, 💧 {p.summaries.water.noData}. {t.noSum}
      </div>
    </div>
  );
}
