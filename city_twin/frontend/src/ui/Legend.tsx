import type { Dict } from '../i18n';
import type { ColorScale } from '../domain/colorScale';
import { NO_DATA_COLOR } from '../domain/colorScale';
import type { Metric } from '../domain/types';
import { fmtValue, unitLabel } from './format';

export function Legend({ t, metric, scale, scenarioActive, periodLabel }: { t: Dict; metric: Metric; scale: ColorScale; scenarioActive: boolean; periodLabel: string }) {
  return (
    <div className="legend">
      <div className="legend-title">
        {metric === 'electricity' ? '⚡ ' + t.electricity : '💧 ' + t.water}, {unitLabel(metric)} · {periodLabel}
      </div>
      <div className="legend-classes">
        {scale.classes.map((c, i) => (
          <div key={i} className="legend-class">
            <span className="swatch" style={{ background: c.color }} />
            <span>
              {i === scale.classes.length - 1 ? `> ${fmtValue(c.from, metric)}` : `${i === 0 ? '0' : fmtValue(c.from, metric)} – ${fmtValue(c.to, metric)}`}
            </span>
          </div>
        ))}
      </div>
      <div className="legend-nodata">
        <span className="swatch" style={{ background: NO_DATA_COLOR }} /> {t.noData}
        <span className="swatch ghost" /> {t.hiddenByFilter}
      </div>
      <div className="muted tiny">
        {t.scaleNote}
        {scenarioActive ? ' · ' + t.scenarioActive : ''}
      </div>
    </div>
  );
}
