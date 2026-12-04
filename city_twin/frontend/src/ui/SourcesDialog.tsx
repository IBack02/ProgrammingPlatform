import type { Dict, Lang } from '../i18n';
import { TYPE_LABELS } from '../i18n';
import type { Dataset } from '../data/repository';
import type { AppEnv } from '../config/env';
import { maskKey } from '../config/env';
import osmMeta from '../data/osm/akimat-area.meta.json';
import type { ResourceRecord } from '../domain/types';
import { toCanonicalCsv } from '../domain/importPipeline';
import { LANDMARKS } from '../data/landmarks';

const NL = String.fromCharCode(10);

function download(name: string, text: string, type: string) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function SourcesDialog(p: {
  t: Dict;
  lang: Lang;
  dataset: Dataset;
  env: AppEnv;
  mode: string;
  failure: string | null;
  records: readonly ResourceRecord[];
  onClose(): void;
}) {
  const { t, dataset: ds } = p;
  const counts = new Map<string, number>();
  const hq = new Map<string, number>();
  for (const b of ds.buildings) {
    const k = `${TYPE_LABELS[p.lang][b.type.type]} (${b.type.quality})`;
    counts.set(k, (counts.get(k) ?? 0) + 1);
    hq.set(b.height.rule, (hq.get(b.height.rule) ?? 0) + 1);
  }
  const ru = p.lang === 'ru';
  return (
    <div className="modal-back" onClick={p.onClose}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={t.sourcesTitle} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{t.sourcesTitle}</h2>
          <button className="x" onClick={p.onClose} aria-label={t.close}>
            ×
          </button>
        </div>
        <section>
          <h3>{ru ? 'Режим и данные' : 'Режим және деректер'}</h3>
          <ul>
            <li>
              {ru ? 'Карта' : 'Карта'}: <b>{p.mode === 'google' ? t.modeGoogle : t.modeLocal}</b>
              {p.failure && <span className="warn-text"> — {p.failure}</span>}
            </li>
            <li>Maps key: {maskKey(p.env.apiKey)} · Map ID: {p.env.mapIdSource === 'env' ? '✓ .env.local' : p.env.mapIdSource === 'demo' ? (ru ? 'DEMO_MAP_ID (тестовый ID Google)' : 'DEMO_MAP_ID (Google тест ID)') : '—'}</li>
            <li>
              {ru ? 'Показатели' : 'Көрсеткіштер'}: <b>{ru ? 'синтетические (детерминированные, seed 20261204)' : 'синтетикалық (детерминирленген, seed 20261204)'}</b>{' '}
              {ru ? 'или импортированные пользователем. Это не реальные счётчики и не мониторинг в реальном времени.' : 'немесе пайдаланушы импорттаған. Бұл нақты есептегіштер емес.'}
            </li>
            <li>{ru ? 'Сценарий — иллюстративный расчёт, не инженерный прогноз.' : 'Сценарий — иллюстративтік есеп, инженерлік болжам емес.'}</li>
          </ul>
        </section>
        {!ds.synthetic && ds.id !== 'regional' && (
          <section>
            <h3>{ru ? 'Геометрия участка' : 'Учаске геометриясы'}</h3>
            <ul>
              <li>
                {ds.buildings.length} {ru ? 'зданий' : 'ғимарат'}: 1 {ru ? 'проверено координатором (областной акимат, OSM relation 6745419)' : 'үйлестіруші тексерген (облыс әкімдігі)'},{' '}
                {ru ? 'остальные — кандидаты OSM без проверки координатором' : 'қалғаны — тексерілмеген OSM үміткерлері'}.
              </li>
              <li>
                {ds.id === 'city' ? `${t.dataDate}: ${ds.snapshot}; городской снимок с неполным покрытием` : `bbox S,W,N,E = ${osmMeta.bbox.join(', ')} · ${t.dataDate}: ${osmMeta.osm_base_timestamp}`} · endpoint: {osmMeta.endpoint}
              </li>
              <li>
                {ru ? 'Типы' : 'Түрлері'}:{' '}
                {[...counts.entries()].map(([k, v]) => `${k}: ${v}`).join('; ')}
              </li>
              <li>
                {ru ? 'Правила высоты' : 'Биіктік ережелері'}: {[...hq.entries()].map(([k, v]) => `${k}: ${v}`).join('; ')}
              </li>
              <li>
                {ru
                  ? 'Тип «частный дом» для зданий без тега — оценка по площади контура 40–350 m² (не факт). Высоты — правила контракта (3.0/3.6 m на этаж, 5 m дом, 8 m условный объём). Акимат: документирован 6-й этаж → оценка для визуализации 6 × условные 3.6 m; полная этажность и реальная высота неизвестны.'
                  : '«Жеке үй» түрі тегсіз ғимараттар үшін контур ауданы бойынша бағалау (40–350 m²). Әкімдік: 6-қабат құжатталған → көрнекілік үшін бағалау: 6 × шартты 3.6 m. Толық қабат саны мен нақты биіктік белгісіз.'}
              </li>
              {ds.rejected.length > 0 && (
                <li>
                  {t.rejectedBuildings}: {ds.rejected.map((r) => `${r.building_id} (${r.errors.join('; ')})`).join(', ')}
                </li>
              )}
              {ds.adapterDropped.length > 0 && (
                <li>
                  OSM adapter: {ds.adapterDropped.map((r) => `${r.osm_id}: ${r.reason}`).join(', ')}
                </li>
              )}
              <li>
                <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">
                  © OpenStreetMap contributors
                </a>
                , ODbL-1.0.
              </li>
            </ul>
          </section>
        )}
        {ds.id === 'city' && <div className="muted small-note">{ds.notes.slice(0, 6).join(' · ')}</div>}
        {ds.id === 'regional' && <section><h3>{ru ? 'Региональный памятник' : 'Облыстық ескерткіш'}</h3>
          <p>{ru ? 'Локация комплекса подтверждена независимым реестром/OSM. Геопривязка центра модели и пропорции оценочные; это не обмер. Ресурсных показателей у памятника нет.' : 'Кешен орны тәуелсіз дереккөзбен расталған. Үлгінің орны мен пропорциялары бағаланған. Ресурс көрсеткіштері жоқ.'}</p></section>}
        {ds.synthetic && (
          <section>
            <h3>{t.dsTemplates}</h3>
            <p>{t.dsTemplatesNote}</p>
            <p className="muted">models/examples/*.glb + manifest (Forma 0.4.5 WASM): house 8×6×5 m, apartment-5f 30×12×17 m, basis east-up-south, pivot footprint-center-ground.</p>
          </section>
        )}
        <section>
          <h3>{ru ? 'Выгрузка' : 'Жүктеп алу'}</h3>
          <div className="row">
            <button className="btn" onClick={() => download('landmarks.json', JSON.stringify(LANDMARKS, null, 2), 'application/json')}>⬇ {ru ? 'Памятники и источники (JSON)' : 'Ескерткіштер (JSON)'}</button>
            <button
              className="btn"
              disabled={ds.buildings.length === 0}
              onClick={() =>
                download(`buildings-${ds.id}.v1.json`, JSON.stringify(ds.buildings.map((b) => b.record), null, 1) + NL, 'application/json')
              }
            >
              ⬇ {ru ? 'Каталог зданий (контракт v1, JSON)' : 'Ғимараттар каталогы (v1, JSON)'}
            </button>
            <button
              className="btn"
              disabled={ds.buildings.length === 0}
              onClick={() => {
                const ids = new Set(ds.buildings.map((b) => b.record.building_id));
                download(`resources-${ds.id}.csv`, toCanonicalCsv(p.records.filter((r) => ids.has(r.building_id))) + NL, 'text/csv');
              }}
            >
              ⬇ {ru ? 'Показатели набора (канонический CSV)' : 'Көрсеткіштер (канондық CSV)'}
            </button>
          </div>
          <div className="muted tiny">
            {ru
              ? 'Каталог — записи после адаптера OSM и проверки; resolveHeight/тип-оценка в файл не пишутся. Показатели — текущий набор (синтетика или импорт).'
              : 'Каталог — OSM адаптері мен тексеруден кейінгі жазбалар; бағалаулар файлға жазылмайды.'}
          </div>
        </section>
        <section>
          <h3>{ru ? 'Источники' : 'Дереккөздер'}</h3>
          <div className="src-list">
            {ds.sources.slice(0, 60).map((s) => (
              <div key={s.source_id} className="src">
                <a href={s.url} target="_blank" rel="noreferrer">
                  {s.source_id}
                </a>{' '}
                <span className="muted">
                  {s.license} · {s.accessed_at}
                </span>
              </div>
            ))}
          </div>
        </section>
      </div>
    </div>
  );
}
