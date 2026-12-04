import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useTheme } from './state/theme';
import { LANDMARKS } from './data/landmarks';
import { LandmarkCard } from './ui/LandmarkCard';
import { readEnv } from './config/env';
import { DICTS, TYPE_LABELS, type Lang } from './i18n';
import { cachedCityDataset, loadCityDataset, loadDataset, type DatasetId } from './data/repository';
import type { BuildingType, Metric } from './domain/types';
import { BUILDING_TYPES } from './domain/types';
import { aggregateByBuilding, summarize } from './domain/aggregate';
import { applyScenario, type Scenario } from './domain/scenario';
import { makeColorScale } from './domain/colorScale';
import { DAYS, DEFAULT_PERIOD_ID, periodById, useResources } from './state/useResources';
import { MapView } from './ui/MapView';
import { ControlPanel } from './ui/ControlPanel';
import { BuildingCard } from './ui/BuildingCard';
import { Legend } from './ui/Legend';
import { SummaryPanel } from './ui/SummaryPanel';
import { ImportDialog } from './ui/ImportDialog';
import { fmtDay, fmtValue, unitLabel } from './ui/format';
import { syntheticTraffic, trafficColor } from './domain/transport';
import { TransportLegend, TransportSummary } from './ui/Transport';
import { TopList } from './ui/TopList';
import { SourcesDialog } from './ui/SourcesDialog';
import type { GoogleFailure } from './scene/googleMap';
import type { ModelStatus } from './scene/buildingLayer';

const ENV = readEnv();

export interface ScenarioDraft {
  target: 'type' | 'picked';
  types: BuildingType[];
  energyPct: number;
  waterPct: number;
}

export default function App() {
  const { theme, toggleTheme } = useTheme();
  const [lang, setLang] = useState<Lang>(() => localStorage.getItem('kyzylorda:lang') === 'kk' ? 'kk' : 'ru');
  const t = DICTS[lang];
  useEffect(() => {
    localStorage.setItem('kyzylorda:lang', lang);
    document.documentElement.lang = lang;
  }, [lang]);

  const [datasetId, setDatasetId] = useState<DatasetId>('akimat-area');
  const [templateHeading, setTemplateHeading] = useState(0);
  const dataset = useMemo(() => loadDataset(datasetId, templateHeading), [datasetId, templateHeading]);

  const wantGoogle = ENV.provider === 'google' && !!ENV.apiKey && !!ENV.mapId;
  const [mode, setMode] = useState<'google' | 'local'>(wantGoogle ? 'google' : 'local');
  const [googleFailure, setGoogleFailure] = useState<GoogleFailure | null>(
    ENV.provider === 'google' && !ENV.apiKey ? { code: 'no_key' } : ENV.provider === 'google' && !ENV.mapId ? { code: 'no_map_id' } : null,
  );

  const [metric, setMetric] = useState<Metric>('electricity');
  const [periodId, setPeriodId] = useState(DEFAULT_PERIOD_ID);
  const period = periodById(periodId);
  const presentTypes = useMemo(() => BUILDING_TYPES.filter((ty) => dataset.buildings.some((b) => b.type.type === ty)), [dataset]);
  const [typeFilter, setTypeFilter] = useState<BuildingType[]>(BUILDING_TYPES);
  const [selected, setSelected] = useState<string | null>(null);
  const [selectedLandmark, setSelectedLandmark] = useState<string | null>(null);
  const [picked, setPicked] = useState<string[]>([]);
  const [draft, setDraft] = useState<ScenarioDraft>({ target: 'type', types: ['detached'], energyPct: 20, waterPct: 20 });
  const [scenario, setScenario] = useState<Scenario | null>(null);
  const [showImport, setShowImport] = useState(false);
  const [showSources, setShowSources] = useState(false);
  const [modelStatus, setModelStatus] = useState<Map<string, ModelStatus>>(new Map());
  const [transportOn, setTransportOn] = useState(false);
  const [hour, setHour] = useState(8);
  const [focus, setFocus] = useState<{ id: string; n: number } | null>(null);
  const focusOn = (id: string) => {
    setSelectedLandmark(null);
    setSelected(id);
    setFocus((f) => ({ id, n: (f?.n ?? 0) + 1 }));
  };

  const resources = useResources();
  const [cityLoading, setCityLoading] = useState(false);
  const [cityError, setCityError] = useState<string | null>(null);
  const datasetRequest = useRef(0);
  function chooseDataset(id: DatasetId) {
    const request = ++datasetRequest.current;
    if (id !== 'city' || cachedCityDataset()) { setDatasetId(id); return; }
    setCityLoading(true);
    setCityError(null);
    void loadCityDataset().then(() => {
      resources.refreshSynthetic();
      if (request === datasetRequest.current) setDatasetId('city');
    }).catch((error: Error) => setCityError(error.message)).finally(() => setCityLoading(false));
  }
  useEffect(() => { chooseDataset('city'); }, []);

  function focusLandmark(id: string) {
    const monument = LANDMARKS.find((m) => m.landmark_id === id);
    if (!monument) return;
    setSelected(null);
    setSelectedLandmark(id);
    chooseDataset(monument.scope === 'regional' ? 'regional' : 'city');
    setFocus((f) => ({ id, n: (f?.n ?? 0) + 1 }));
  }
  function pickFeature(id: string | null) {
    if (id && LANDMARKS.some((m) => m.landmark_id === id)) { setSelected(null); setSelectedLandmark(id); }
    else { setSelectedLandmark(null); setSelected(id); }
  }

  // reset selection when dataset changes
  useEffect(() => {
    setSelected(null);
    setPicked([]);
    setScenario(null);
  }, [datasetId]);

  const visibleIds = useMemo(
    () => dataset.buildings.filter((b) => typeFilter.includes(b.type.type)).map((b) => b.record.building_id),
    [dataset, typeFilter],
  );
  const visibleSet = useMemo(() => new Set(visibleIds), [visibleIds]);

  const baseline = resources.state.records;
  const scenarioRecords = useMemo(() => (scenario ? applyScenario(baseline, scenario) : null), [baseline, scenario]);

  const values = useMemo(
    () => ({
      electricity: aggregateByBuilding(baseline, 'electricity', period),
      water: aggregateByBuilding(baseline, 'water', period),
    }),
    [baseline, period],
  );
  const scenarioValues = useMemo(
    () =>
      scenarioRecords
        ? { electricity: aggregateByBuilding(scenarioRecords, 'electricity', period), water: aggregateByBuilding(scenarioRecords, 'water', period) }
        : null,
    [scenarioRecords, period],
  );

  // colour domain fixed by baseline of the visible set → baseline and scenario on the same scale
  const scale = useMemo(() => makeColorScale(metric, visibleIds.map((id) => values[metric].get(id)?.value ?? null)), [metric, visibleIds, values]);
  const colors = useMemo(() => {
    const src = scenarioValues ? scenarioValues[metric] : values[metric];
    const m = new Map<string, string>();
    for (const b of dataset.buildings) m.set(b.record.building_id, scale.color(src.get(b.record.building_id)?.value ?? null));
    return m;
  }, [dataset, scale, values, scenarioValues, metric]);

  const summaries = useMemo(
    () => ({
      electricity: summarize(values.electricity, visibleIds, 'electricity'),
      water: summarize(values.water, visibleIds, 'water'),
      sElectricity: scenarioValues ? summarize(scenarioValues.electricity, visibleIds, 'electricity') : null,
      sWater: scenarioValues ? summarize(scenarioValues.water, visibleIds, 'water') : null,
    }),
    [values, scenarioValues, visibleIds],
  );

  const applyDraft = useCallback(() => {
    const ids =
      draft.target === 'type'
        ? dataset.buildings.filter((b) => visibleSet.has(b.record.building_id) && draft.types.includes(b.type.type)).map((b) => b.record.building_id)
        : picked.filter((id) => visibleSet.has(id));
    setScenario({ ids, reduction: { electricity: draft.energyPct, water: draft.waterPct } });
  }, [draft, dataset, visibleSet, picked]);

  const traffic = useMemo(() => (transportOn && dataset.roads.length ? syntheticTraffic(dataset.roads, hour) : null), [transportOn, dataset, hour]);
  const roadColors = useMemo(() => {
    if (!traffic) return null;
    const m = new Map<string, string>();
    for (const [id, v] of traffic) m.set(id, trafficColor(v));
    return m;
  }, [traffic]);

  const selectedBuilding = selected ? (dataset.buildings.find((b) => b.record.building_id === selected) ?? null) : null;
  const knownIds = useMemo(() => {
    const s = new Set<string>();
    for (const id of ['akimat-area', 'templates'] as DatasetId[]) for (const b of loadDataset(id, 0).buildings) s.add(b.record.building_id);
    for (const b of cachedCityDataset()?.buildings ?? []) s.add(b.record.building_id);
    return s;
  }, [dataset]);

  const failureText = googleFailure ? describeFailure(googleFailure, lang) : null;

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <h1>{t.title}</h1>
          <div className="sub">
            {t.subtitle} · <span className="muted">{dataset.id === 'regional' ? (lang === 'ru' ? 'Мемориал Коркыт ата · область' : 'Қорқыт ата мемориалы · облыс') : dataset.id === 'city' ? (lang === 'ru' ? 'Кызылорда · неполное покрытие OSM' : 'Қызылорда · OSM қамтуы толық емес') : t.area}</span>
          </div>
        </div>
        <div className="top-right">
          <button className="btn-small theme-toggle" onClick={toggleTheme} aria-pressed={theme === 'dark'}
            aria-label={lang === 'ru' ? 'Тёмный режим' : 'Қараңғы режим'}>
            {theme === 'dark' ? '☀' : '☾'} {lang === 'ru' ? (theme === 'dark' ? 'Светлая тема' : 'Тёмная тема') : (theme === 'dark' ? 'Жарық тақырып' : 'Қараңғы тақырып')}
          </button>
          <span className={`badge ${resources.state.origin === 'synthetic' ? 'badge-demo' : 'badge-import'}`} title={t.realQ}>
            {dataset.id === 'regional' ? (lang === 'ru' ? 'ДЕМО: модель по референсам' : 'ДЕМО: референс бойынша үлгі') : resources.state.origin === 'synthetic' ? t.demoBadge : `${t.importedBadge}: ${resources.state.label}`}
          </span>
          <span className={`badge ${mode === 'google' ? 'badge-google' : 'badge-local'}`}>{mode === 'google' ? t.modeGoogle : t.modeLocal}</span>
          {wantGoogle && (
            <button className="btn-small" onClick={() => setMode(mode === 'google' ? 'local' : 'google')}>
              {mode === 'google' ? t.useLocal : t.tryGoogle}
            </button>
          )}
          <button className="btn-small" onClick={() => setShowSources(true)}>
            {t.sourcesTitle}
          </button>
          <div className="lang-switch" role="group" aria-label={t.lang}>
            <button className={lang === 'kk' ? 'on' : ''} onClick={() => setLang('kk')}>
              ҚАЗ
            </button>
            <button className={lang === 'ru' ? 'on' : ''} onClick={() => setLang('ru')}>
              РУС
            </button>
          </div>
        </div>
      </header>

      <div className="main">
        <ControlPanel
          t={t}
          lang={lang}
          datasetId={datasetId}
          setDatasetId={(id) => { setSelectedLandmark(null); setFocus(null); chooseDataset(id); }}
          onLandmark={focusLandmark}
          cityLoading={cityLoading}
          cityError={cityError}
          templateHeading={templateHeading}
          setTemplateHeading={setTemplateHeading}
          metric={metric}
          setMetric={setMetric}
          periodId={periodId}
          setPeriodId={setPeriodId}
          days={DAYS}
          presentTypes={presentTypes}
          typeFilter={typeFilter}
          setTypeFilter={setTypeFilter}
          typeCounts={presentTypes.map((ty) => dataset.buildings.filter((b) => b.type.type === ty).length)}
          draft={draft}
          setDraft={setDraft}
          picked={picked}
          scenario={scenario}
          scenarioTargetCount={draft.target === 'picked' ? picked.filter((id) => visibleSet.has(id)).length : dataset.buildings.filter((b) => visibleSet.has(b.record.building_id) && draft.types.includes(b.type.type)).length}
          onApply={applyDraft}
          onReset={() => setScenario(null)}
          onImport={() => setShowImport(true)}
          floorAreaKnown={dataset.buildings.filter((b) => (b.record.dimensions.floor_area_m2 ?? 0) > 0).length}
          buildingCount={dataset.buildings.length}
          transportAvailable={dataset.roads.length > 0}
          transportOn={transportOn}
          setTransportOn={setTransportOn}
          hour={hour}
          setHour={setHour}
          resourcesOrigin={resources.state.origin}
          onRestoreSynthetic={() => {
            resources.restoreSynthetic();
            setScenario(null);
          }}
        />

        <section className="map-area">
          {dataset.id === 'regional' && <div className="map-banner">{lang === 'ru' ? 'Коркыт ата · региональный мемориал возле Жосалы. Позиция комплекса по реестру; размещение модели оценочное.' : 'Қорқыт ата · Жосалы маңындағы мемориал. Үлгінің орналасуы бағаланған.'}</div>}
          {dataset.id === 'city' && <div className="map-banner">{lang === 'ru' ? `Городской снимок: ${dataset.buildings.length.toLocaleString('ru')} зданий · 12 из 16 участков выгрузки; покрытие неполное` : `Қала: ${dataset.buildings.length.toLocaleString('ru')} ғимарат · 16 учаскенің 12-сі; қамту толық емес`}</div>}
          {mode === 'local' && (
            <div className="map-banner">
              <b>{t.modeLocal}</b> — {t.modeLocalNote}
              {failureText && (
                <span className="warn-inline">
                  {' '}
                  · {t.googleFailed}: {failureText}
                </span>
              )}
            </div>
          )}
          {mode === 'google' && ENV.mapIdSource === 'demo' && <div className="map-banner">{t.demoMapIdNote}</div>}
          {dataset.synthetic && (
            <div className="map-banner synthetic">
              {t.dsTemplatesNote} {t.headingTest}
            </div>
          )}
          <MapView
            theme={theme}
            dataset={dataset}
            mode={mode}
            env={ENV}
            colors={colors}
            visible={visibleSet}
            selected={selected}
            roadColors={roadColors}
            focus={focus}
            describe={(id) => {
              const b = dataset.buildings.find((x) => x.record.building_id === id);
              if (!b) return null;
              const v = (scenarioValues ?? values)[metric].get(id)?.value ?? null;
              return {
                title: b.record.name,
                line: `${TYPE_LABELS[lang][b.type.type]} · ${metric === 'electricity' ? '⚡' : '💧'} ${v === null ? t.noData : `${fmtValue(v, metric)} ${unitLabel(metric)}`}`,
              };
            }}
            t={t}
            onPick={pickFeature}
            onGoogleFailure={(f) => {
              setGoogleFailure(f);
              setMode('local');
            }}
            onGoogleReady={() => setGoogleFailure(null)}
            onModelStatus={setModelStatus}
          />
          {traffic && <TransportLegend t={t} hour={hour} />}
          {dataset.id !== 'regional' && <Legend t={t} metric={metric} scale={scale} scenarioActive={!!scenario} periodLabel={periodId === 'week' ? t.week : fmtDay(periodId, lang)} />}
          <div className="attribution">
            {!dataset.synthetic && dataset.id !== 'regional' && <span>{t.attributionOsm}</span>}
            {!dataset.synthetic && dataset.snapshot && (
              <span>
                {' '}
                · {t.dataDate}: {dataset.snapshot.slice(0, 10)}
              </span>
            )}
            <span> · {dataset.id === 'regional' ? (lang === 'ru' ? 'Памятник · источники и точность в карточке; ресурсных показателей нет' : 'Ескерткіш · деректер карточкада; ресурс көрсеткіштері жоқ') : dataset.synthetic ? (lang === 'ru' ? 'Геометрия и показатели учебных моделей синтетические' : 'Үлгілердің геометриясы мен көрсеткіштері синтетикалық') : t.realQ}</span>
          </div>
        </section>

        <aside className="right">
          {selectedLandmark && LANDMARKS.find((m) => m.landmark_id === selectedLandmark) && <LandmarkCard
            landmark={LANDMARKS.find((m) => m.landmark_id === selectedLandmark)!} lang={lang} status={modelStatus.get(selectedLandmark)}
            onClose={() => setSelectedLandmark(null)} onFocus={() => focusLandmark(selectedLandmark)} />}
          {dataset.id !== 'regional' && <>
          {!selectedLandmark && <BuildingCard
            t={t}
            lang={lang}
            building={selectedBuilding}
            values={values}
            scenarioValues={scenarioValues}
            metric={metric}
            period={period}
            inScenario={selected ? (scenario?.ids.includes(selected) ?? false) : false}
            picked={selected ? picked.includes(selected) : false}
            onTogglePick={() => {
              if (!selected) return;
              setPicked((p) => (p.includes(selected) ? p.filter((x) => x !== selected) : [...p, selected]));
            }}
            modelStatus={selected ? modelStatus.get(selected) : undefined}
            onClose={() => setSelected(null)}
            onFocus={() => selected && focusOn(selected)}
          />}
          <SummaryPanel t={t} summaries={summaries} scenario={scenario} visibleCount={visibleIds.length} typeLabel={TYPE_LABELS[lang]} />
          <TopList
            t={t}
            metric={metric}
            ids={visibleIds}
            names={new Map(dataset.buildings.map((b) => [b.record.building_id, b.record.name]))}
            values={(scenarioValues ?? values)[metric]}
            selected={selected}
            onSelect={focusOn}
          />
          {traffic && <TransportSummary t={t} lang={lang} roads={dataset.roads} traffic={traffic} hour={hour} />}
          </>}
        </aside>
      </div>

      {showImport && (
        <ImportDialog
          t={t}
          lang={lang}
          knownIds={knownIds}
          current={baseline}
          onClose={() => setShowImport(false)}
          onCommit={(records, label, strategy) => {
            if (strategy === 'replace') resources.replace(records, label);
            else resources.merge(records, label);
            setScenario(null);
          }}
        />
      )}
      {showSources && <SourcesDialog t={t} lang={lang} dataset={dataset} env={ENV} mode={mode} failure={failureText} records={baseline} onClose={() => setShowSources(false)} />}
    </div>
  );
}

function describeFailure(f: GoogleFailure, lang: Lang): string {
  const ru: Record<GoogleFailure['code'], string> = {
    no_key: 'нет VITE_GOOGLE_MAPS_API_KEY в .env.local',
    no_map_id: 'нет VITE_GOOGLE_MAPS_MAP_ID (векторный Map ID)',
    load_failed: 'скрипт API не загрузился (сеть/блокировщик)',
    auth_failed: 'ключ отклонён (ограничения referrer/API, биллинг)',
    not_vector: 'Map ID не векторный — WebGL overlay недоступен',
    no_webgl: 'нет WebGL',
  };
  const kk: Record<GoogleFailure['code'], string> = {
    no_key: '.env.local ішінде VITE_GOOGLE_MAPS_API_KEY жоқ',
    no_map_id: 'VITE_GOOGLE_MAPS_MAP_ID жоқ (векторлық Map ID)',
    load_failed: 'API скрипті жүктелмеді (желі/блоктаушы)',
    auth_failed: 'кілт қабылданбады (referrer/API шектеулері, биллинг)',
    not_vector: 'Map ID векторлық емес — WebGL overlay қолжетімсіз',
    no_webgl: 'WebGL жоқ',
  };
  const base = (lang === 'kk' ? kk : ru)[f.code];
  return 'detail' in f && f.detail ? `${base} (${f.detail})` : base;
}
