import type { Dict, Lang } from '../i18n';
import { TYPE_LABELS } from '../i18n';
import type { DatasetId } from '../data/repository';
import type { BuildingType, Metric } from '../domain/types';
import type { PeriodWindow } from '../domain/period';
import type { Scenario } from '../domain/scenario';
import { clampPct } from '../domain/scenario';
import type { ScenarioDraft } from '../App';
import { fmtDay } from './format';
import { LANDMARKS } from '../data/landmarks';

export interface ControlPanelProps {
  t: Dict;
  lang: Lang;
  datasetId: DatasetId;
  setDatasetId(id: DatasetId): void;
  cityLoading: boolean;
  cityError: string | null;
  onLandmark(id: string): void;
  templateHeading: number;
  setTemplateHeading(h: number): void;
  metric: Metric;
  setMetric(m: Metric): void;
  periodId: string;
  setPeriodId(id: string): void;
  days: PeriodWindow[];
  presentTypes: BuildingType[];
  typeFilter: BuildingType[];
  setTypeFilter(t: BuildingType[]): void;
  typeCounts: number[];
  draft: ScenarioDraft;
  setDraft(d: ScenarioDraft): void;
  picked: string[];
  scenario: Scenario | null;
  scenarioTargetCount: number;
  onApply(): void;
  onReset(): void;
  onImport(): void;
  resourcesOrigin: string;
  onRestoreSynthetic(): void;
  transportAvailable: boolean;
  transportOn: boolean;
  setTransportOn(v: boolean): void;
  hour: number;
  setHour(h: number): void;
  floorAreaKnown: number;
  buildingCount: number;
}

export function ControlPanel(p: ControlPanelProps) {
  const { t } = p;
  const labels = TYPE_LABELS[p.lang];
  const toggleType = (ty: BuildingType) =>
    p.setTypeFilter(p.typeFilter.includes(ty) ? p.typeFilter.filter((x) => x !== ty) : [...p.typeFilter, ty]);
  const toggleScenarioType = (ty: BuildingType) =>
    p.setDraft({ ...p.draft, types: p.draft.types.includes(ty) ? p.draft.types.filter((x) => x !== ty) : [...p.draft.types, ty] });

  return (
    <nav className="panel">
      <div className="group">
        <label className="group-title">{t.dataset}</label>
        <button className={`btn wide ${p.datasetId === 'city' ? 'primary' : ''}`} disabled={p.cityLoading} onClick={() => p.setDatasetId('city')}>
          {p.cityLoading ? (p.lang === 'ru' ? 'Загружаем город…' : 'Қала жүктелуде…') : (p.lang === 'ru' ? 'Кызылорда · городской снимок' : 'Қызылорда · қала көрінісі')}
        </button>
        {p.cityError && <div className="warn-text">{p.cityError}</div>}
        <div className="seg">
          <button className={p.datasetId === 'akimat-area' ? 'on' : ''} onClick={() => p.setDatasetId('akimat-area')}>
            {t.dsAkimat}
          </button>
          <button className={p.datasetId === 'templates' ? 'on' : ''} onClick={() => p.setDatasetId('templates')}>
            {t.dsTemplates}
          </button>
        </div>
        {p.datasetId === 'templates' && (
          <div className="row">
            <span className="muted">{t.heading}:</span>
            {[0, 90].map((h) => (
              <button key={h} className={`chip ${p.templateHeading === h ? 'on' : ''}`} onClick={() => p.setTemplateHeading(h)}>
                {h}°
              </button>
            ))}
          </div>
        )}
      </div>

      {LANDMARKS.length > 0 && <div className="group">
        <label className="group-title">{p.lang === 'ru' ? 'Памятники и монументы' : 'Ескерткіштер'}</label>
        <div className="landmark-buttons">{LANDMARKS.map((m) => <button className="btn wide" key={m.landmark_id} onClick={() => p.onLandmark(m.landmark_id)}>
          ◇ {m.name}{m.scope === 'regional' && <small className="muted"> · {p.lang === 'ru' ? 'область' : 'облыс'}</small>}
        </button>)}</div>
      </div>}

      <div hidden={p.datasetId === 'regional'}>

      <div className="group">
        <label className="group-title">{t.metric}</label>
        <div className="seg metric-seg">
          <button className={`el ${p.metric === 'electricity' ? 'on' : ''}`} onClick={() => p.setMetric('electricity')}>
            ⚡ {t.electricity} <small>kWh</small>
          </button>
          <button className={`wa ${p.metric === 'water' ? 'on' : ''}`} onClick={() => p.setMetric('water')}>
            💧 {t.water} <small>m³</small>
          </button>
        </div>
        <label className="check disabled-check" title={t.perAreaOff.replace('{n}', String(p.buildingCount - p.floorAreaKnown)).replace('{m}', String(p.buildingCount))}>
          <input type="checkbox" disabled={p.floorAreaKnown === 0} checked={false} readOnly /> {t.perArea}
        </label>
        {p.floorAreaKnown === 0 && (
          <div className="muted small-note">{t.perAreaOff.replace('{n}', String(p.buildingCount - p.floorAreaKnown)).replace('{m}', String(p.buildingCount))}</div>
        )}
      </div>

      <div className="group">
        <label className="group-title" htmlFor="period">
          {t.period}
        </label>
        <select id="period" value={p.periodId} onChange={(e) => p.setPeriodId(e.target.value)}>
          {p.days.map((d) => (
            <option key={d.id} value={d.id}>
              {fmtDay(d.id, p.lang)} · 00:00–24:00 (+05)
            </option>
          ))}
          <option value="week">
            {t.week}: {fmtDay(p.days[0].id, p.lang)} – {fmtDay(p.days[p.days.length - 1].id, p.lang)}
          </option>
        </select>
      </div>

      <div className="group">
        <label className="group-title">
          {t.types}{' '}
          <button className="link" onClick={() => p.setTypeFilter([...p.presentTypes])}>
            ({t.all})
          </button>
        </label>
        <div className="checks">
          {p.presentTypes.map((ty, i) => (
            <label key={ty} className="check">
              <input type="checkbox" checked={p.typeFilter.includes(ty)} onChange={() => toggleType(ty)} />
              <span className={`type-dot type-${ty}`} />
              {labels[ty]} <span className="muted">({p.typeCounts[i]})</span>
            </label>
          ))}
        </div>
        {p.datasetId !== 'templates' && <div className="muted small-note">{p.lang === 'ru'
          ? 'Типы: теги OSM и оценки по площади. Числа включают непроверенные оценки.'
          : 'Түрлер: OSM тегтері және аудан бойынша бағалау. Сандарға тексерілмеген бағалар кіреді.'}</div>}
      </div>

      <div className="group scenario">
        <label className="group-title">{t.scenario}</label>
        <div className="seg small">
          <button className={p.draft.target === 'type' ? 'on' : ''} onClick={() => p.setDraft({ ...p.draft, target: 'type' })}>
            {t.byType}
          </button>
          <button className={p.draft.target === 'picked' ? 'on' : ''} onClick={() => p.setDraft({ ...p.draft, target: 'picked' })}>
            {t.picked} ({p.picked.length})
          </button>
        </div>
        {p.draft.target === 'type' ? (
          <div className="checks compact">
            {p.presentTypes.map((ty) => (
              <label key={ty} className="check">
                <input type="checkbox" checked={p.draft.types.includes(ty)} onChange={() => toggleScenarioType(ty)} />
                {labels[ty]}
              </label>
            ))}
          </div>
        ) : (
          <div className="muted small-note">{p.picked.length ? `${p.picked.length} ${t.pickedCount}` : t.selectHint}</div>
        )}
        <PctInput label={t.energyPct} value={p.draft.energyPct} onChange={(v) => p.setDraft({ ...p.draft, energyPct: v })} />
        <PctInput label={t.waterPct} value={p.draft.waterPct} onChange={(v) => p.setDraft({ ...p.draft, waterPct: v })} />
        <div className="row">
          <button className="btn primary" onClick={p.onApply} disabled={p.scenarioTargetCount === 0}>
            {t.apply}
          </button>
          <button className="btn" onClick={p.onReset} disabled={!p.scenario}>
            {t.reset}
          </button>
        </div>
        {p.scenario && (
          <div className="scenario-state">
            ✓ {t.scenarioActive}: {p.scenario.ids.length} {t.scenarioIds}; ⚡ −{p.scenario.reduction.electricity}% · 💧 −{p.scenario.reduction.water}%
          </div>
        )}
        <div className="muted small-note">{t.scenarioHint}</div>
        {p.scenarioTargetCount === 0 && <div className="muted small-note">{p.lang === 'ru' ? 'Выберите здания или типы среди показанных на карте.' : 'Картадан ғимараттарды немесе олардың түрлерін таңдаңыз.'}</div>}
      </div>

      {p.transportAvailable && (
        <div className="group">
          <label className="check group-title-check">
            <input type="checkbox" checked={p.transportOn} onChange={(e) => p.setTransportOn(e.target.checked)} />
            <b>🚗 {t.transport}</b>
          </label>
          {p.transportOn && (
            <div className="pct">
              <label>
                {t.hour}: <b>{String(p.hour).padStart(2, '0')}:00–{String((p.hour + 1) % 24).padStart(2, '0')}:00</b>
              </label>
              <input type="range" min={0} max={23} step={1} value={p.hour} onChange={(e) => p.setHour(Number(e.target.value))} style={{ width: '100%' }} />
              <div className="muted small-note">{t.transportNote}</div>
            </div>
          )}
        </div>
      )}

      <div className="group">
        <button className="btn wide" onClick={p.onImport}>
          ⬆ {t.import}
        </button>
        {p.resourcesOrigin !== 'synthetic' && (
          <button className="btn wide subtle" onClick={p.onRestoreSynthetic}>
            {t.restoreDemo}
          </button>
        )}
      </div>
      </div>
    </nav>
  );
}

function PctInput({ label, value, onChange }: { label: string; value: number; onChange(v: number): void }) {
  return (
    <div className="pct">
      <label>{label}</label>
      <div className="pct-row">
        <input type="range" min={0} max={100} step={1} value={value} onChange={(e) => onChange(clampPct(Number(e.target.value)))} />
        <input
          type="number"
          min={0}
          max={100}
          step={1}
          value={value}
          onChange={(e) => onChange(clampPct(Number(e.target.value)))}
          aria-label={label}
        />
      </div>
    </div>
  );
}
