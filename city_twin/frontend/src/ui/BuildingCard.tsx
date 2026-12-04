import type { Dict, Lang } from '../i18n';
import { TYPE_LABELS } from '../i18n';
import type { SceneBuilding } from '../data/repository';
import type { BuildingValue } from '../domain/aggregate';
import type { Metric } from '../domain/types';
import type { PeriodWindow } from '../domain/period';
import type { ModelStatus } from '../scene/buildingLayer';
import { delta } from '../domain/scenario';
import { fmtArea, fmtPct, fmtValue, unitLabel } from './format';
import { heightReason, typeReason } from './reasons';

type Vals = Record<Metric, Map<string, BuildingValue>>;

export function BuildingCard(p: {
  t: Dict;
  lang: Lang;
  building: SceneBuilding | null;
  values: Vals;
  scenarioValues: Vals | null;
  metric: Metric;
  period: PeriodWindow;
  inScenario: boolean;
  picked: boolean;
  onTogglePick(): void;
  modelStatus?: ModelStatus;
  onClose(): void;
  onFocus(): void;
}) {
  const { t, building: b } = p;
  if (!b) {
    return (
      <div className="card empty">
        <div className="card-title">{t.card}</div>
        <p className="muted">{t.selectHint}</p>
      </div>
    );
  }
  const id = b.record.building_id;
  const qual = (q: string) => (t as Record<string, string>)[q] ?? q;
  const statusLabel = b.record.record_status === 'verified' ? t.verifiedSt : b.record.record_status === 'candidate' ? t.candidateSt : t.syntheticSt;
  const kind = b.record.model ? (p.modelStatus?.state === 'ok' ? t.glb : `${t.rectProxy} (${p.modelStatus?.state ?? '…'})`) : t.extrusion;

  return (
    <div className="card">
      <div className="card-head">
        <div>
          <div className="card-title">{b.record.name}</div>
          <code className="id">{id}</code>
        </div>
        <button className="x" onClick={p.onClose} aria-label={t.close}>
          ×
        </button>
      </div>

      <table className="kv">
        <tbody>
          <tr>
            <th>{t.type}</th>
            <td>
              <span className={`type-dot type-${b.type.type}`} /> {TYPE_LABELS[p.lang][b.type.type]}{' '}
              <span className={`q q-${b.type.quality}`}>{qual(b.type.quality)}</span>
              {typeReason(b, p.lang) && <div className="reason">{typeReason(b, p.lang)}</div>}
            </td>
          </tr>
          <tr>
            <th>{t.status}</th>
            <td>{statusLabel}</td>
          </tr>
          <tr>
            <th>{t.height}</th>
            <td>
              {b.height.render_height_m.toFixed(1)} m <span className={`q q-${b.height.quality}`}>{qual(b.height.quality)}</span>
              {b.height.quality === 'unknown' && <div className="warn-text">{t.heightUnknown}</div>}
              <div className="reason">{heightReason(b, p.lang)}</div>
            </td>
          </tr>
          <tr>
            <th>{t.levels}</th>
            <td>
              {b.record.dimensions.levels ?? '—'}
              {b.record.dimension_evidence.levels && <span className={`q q-${b.record.dimension_evidence.levels.quality}`}>{qual(b.record.dimension_evidence.levels.quality)}</span>}
            </td>
          </tr>
          <tr>
            <th>{t.footprint}</th>
            <td>{fmtArea(b.footprintAreaM2)}</td>
          </tr>
          <tr>
            <th>3D</th>
            <td>
              {kind}
              {p.modelStatus?.state === 'ok' && (
                <div className="reason">
                  bbox E×N×U = {p.modelStatus.size.east.toFixed(2)} × {p.modelStatus.size.north.toFixed(2)} × {p.modelStatus.size.up.toFixed(2)} m · min U ={' '}
                  {p.modelStatus.minUp.toFixed(2)} · {p.modelStatus.triangles} tris · heading {b.heading_deg}°
                </div>
              )}
              {p.modelStatus?.state === 'failed' && <div className="warn-text">{p.modelStatus.reason}</div>}
            </td>
          </tr>
        </tbody>
      </table>

      <div className="metric-rows">
        {(['electricity', 'water'] as Metric[]).map((m) => {
          const v = p.values[m].get(id);
          const sv = p.scenarioValues?.[m].get(id);
          const showScenario = !!p.scenarioValues && p.inScenario && v?.value != null;
          const d = showScenario ? delta(v!.value!, sv?.value ?? 0) : null;
          return (
            <div key={m} className={`metric-row ${m === p.metric ? 'active' : ''}`}>
              <div className="metric-name">
                {m === 'electricity' ? '⚡' : '💧'} {m === 'electricity' ? t.electricity : t.water}
              </div>
              <div className="metric-val">
                {v?.value != null ? (
                  <>
                    <b>{fmtValue(v.value, m)}</b> {unitLabel(m)}
                  </>
                ) : (
                  <span className="nodata">{t.noData}</span>
                )}
                {v && !v.complete && v.value !== null && (
                  <div className="warn-text">
                    {t.partial}: {Math.round((v.coveredMs / v.windowMs) * p.period.days * 10) / 10}/{p.period.days}
                  </div>
                )}
                {d && (
                  <div className="scen">
                    → <b>{fmtValue(d.scenario, m)}</b> {unitLabel(m)} ({fmtPct(d.pct)})
                  </div>
                )}
                {v && <div className="reason">{v.kinds.join(', ')} · {v.sources.join(', ')}</div>}
              </div>
            </div>
          );
        })}
      </div>

      <div className="row">
        <button className={`btn ${p.picked ? '' : 'primary'}`} onClick={p.onTogglePick}>
          {p.picked ? t.removeFromScenario : `+ ${t.addToScenario}`}
        </button>
        <button className="btn" onClick={p.onFocus}>
          ⌖ {t.showOnMap}
        </button>
      </div>

      {b.record.sources.length > 0 && (
        <div className="sources">
          <div className="muted">{t.sources}:</div>
          {b.record.sources.map((s) => (
            <div key={s.source_id} className="src">
              <a href={s.url} target="_blank" rel="noreferrer">
                {s.source_id}
              </a>{' '}
              <span className="muted">· {s.license}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
