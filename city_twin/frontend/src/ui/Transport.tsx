import type { Dict, Lang } from '../i18n';
import type { RoadLocal } from '../data/repository';
import { TRAFFIC_CLASSES } from '../domain/transport';

export function TransportLegend({ t, hour }: { t: Dict; hour: number }) {
  return (
    <div className="legend transport-legend">
      <div className="legend-title">
        🚗 {t.transport}, {t.vehPerHour} · {String(hour).padStart(2, '0')}:00
      </div>
      <div className="legend-classes">
        {TRAFFIC_CLASSES.map((c) => (
          <div key={c.from} className="legend-class">
            <span className="swatch" style={{ background: c.color }} />
            <span>{c.to === null ? `≥ ${c.from}` : `${c.from} – ${c.to}`}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

export function TransportSummary({ t, roads, traffic }: { t: Dict; lang: Lang; roads: RoadLocal[]; traffic: Map<string, number | null>; hour: number }) {
  const modelled = roads.filter((r) => traffic.get(r.road_id) != null);
  const top = [...modelled].sort((a, b) => (traffic.get(b.road_id) ?? 0) - (traffic.get(a.road_id) ?? 0)).slice(0, 3);
  return (
    <div className="card summary">
      <div className="card-title">🚗 {t.transport}</div>
      <div className="muted small-note">
        {modelled.length} {t.segments}; {roads.length - modelled.length} — {t.noFlow}
      </div>
      <div className="small-note">{t.busiest}:</div>
      <table className="sum">
        <tbody>
          {top.map((r) => (
            <tr key={r.road_id}>
              <th>
                {r.name ?? r.highway} <span className="muted tiny">({r.highway})</span>
              </th>
              <td>
                {traffic.get(r.road_id)} {t.vehPerHour}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="muted tiny">{t.transportNote}</div>
    </div>
  );
}
