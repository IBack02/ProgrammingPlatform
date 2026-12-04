import type { Landmark } from '../data/landmarks';
import type { Lang } from '../i18n';
import type { ModelStatus } from '../scene/buildingLayer';

export function LandmarkCard({ landmark, status, lang, onClose, onFocus }: {
  landmark: Landmark; status?: ModelStatus; lang: Lang; onClose(): void; onFocus(): void;
}) {
  const ru = lang === 'ru';
  return <div className="card landmark-card">
    <div className="card-head"><div><div className="card-title">{landmark.name}</div><code className="id">{landmark.landmark_id}</code></div>
      <button className="x" aria-label={ru ? 'Закрыть' : 'Жабу'} onClick={onClose}>×</button></div>
    <p className="small-note">{ru ? (landmark.scope === 'regional' ? 'Областной объект · за пределами городской карты' : 'Городской памятник') : (landmark.scope === 'regional' ? 'Облыстық нысан · қала сыртында' : 'Қала ескерткіші')}</p>
    <p>{landmark.note}</p>
    <div className="small-note">{status?.state === 'ok'
      ? (ru ? 'Упрощённая 3D-модель · пропорции оценочные; документированные размеры — в источниках' : 'Жеңілдетілген 3D үлгі · пропорциялар бағаланған, құжатталған өлшемдер дереккөздерде')
      : status?.state === 'loading' ? (ru ? 'Загрузка модели…' : 'Үлгі жүктелуде…')
      : (ru ? 'Показана метка местоположения; 3D-модель пока недоступна' : 'Орын белгісі көрсетілген; 3D үлгі қолжетімсіз')}</div>
    {status?.state === 'failed' && <div className="warn-text">{status.reason}</div>}
    <p className="muted small-note">{ru ? 'Памятник не участвует в расчётах потребления и сценариях экономии.' : 'Ескерткіш тұтыну мен үнемдеу есебіне кірмейді.'}</p>
    <button className="btn" onClick={onFocus}>⌖ {ru ? 'Показать' : 'Көрсету'}</button>
    <div className="sources">{ru ? 'Источники и референсы:' : 'Дереккөздер:'}
      {landmark.sources.map((s) => <div className="src" key={s.source_id}><a href={s.url} target="_blank" rel="noreferrer">{s.title}</a></div>)}</div>
  </div>;
}
