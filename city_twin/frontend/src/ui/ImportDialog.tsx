import { useEffect, useMemo, useRef, useState } from 'react';
import { publicAssetUrl } from '../config/assets';
import type { Dict, Lang } from '../i18n';
import { ISSUE_LABELS } from '../i18n';
import type { DataKind, Metric, ResourceRecord, Unit } from '../domain/types';
import {
  CANONICAL_FIELDS,
  buildPreview,
  commitImport,
  parseCsv,
  parseJson,
  suggestMapping,
  type ColumnMapping,
  type CommitStrategy,
  type Delimiter,
  type ParseResult,
  type RowIssue,
} from '../domain/importPipeline';

const SAMPLES = [
  { file: 'akimat-area-2026-12-04.csv', note: { ru: 'корректный канонический CSV для участка', kk: 'учаскеге арналған дұрыс канондық CSV' } },
  { file: 'errors-demo.csv', note: { ru: 'ошибки: неизвестный ID, отриц., единица, дубль, пересечение', kk: 'қателер: белгісіз ID, теріс, бірлік, дубль, қиылысу' } },
  { file: 'external-semicolon.csv', note: { ru: 'внешние колонки, «;», литры → нужен mapping', kk: 'сыртқы бағандар, «;», литр → mapping керек' } },
  { file: 'akimat-area-2026-12-04.json', note: { ru: 'тот же набор в JSON', kk: 'сол жиын JSON түрінде' } },
  { file: 'demo-templates.csv', note: { ru: 'учебные ID шаблонов (data/examples)', kk: 'үлгілердің оқу ID-лері' } },
];

export function ImportDialog(p: {
  t: Dict;
  lang: Lang;
  knownIds: ReadonlySet<string>;
  current: readonly ResourceRecord[];
  onClose(): void;
  onCommit(records: ResourceRecord[], label: string, strategy: CommitStrategy): void;
}) {
  const { t } = p;
  const [fileName, setFileName] = useState<string | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [delimiter, setDelimiter] = useState<Delimiter>(',');
  const [mapping, setMapping] = useState<ColumnMapping | null>(null);
  const [strategy, setStrategy] = useState<CommitStrategy>('replace');
  const [result, setResult] = useState<{ ok: boolean; msg: string; rejected: RowIssue[] } | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const request = useRef(0);
  const isJson = !!fileName && /\.json$/i.test(fileName);

  const parsed: ParseResult | null = useMemo(() => {
    if (text === null) return null;
    return isJson ? parseJson(text) : parseCsv(text, delimiter);
  }, [text, isJson, delimiter]);

  const load = (name: string, content: string) => {
    setLoadError(null);
    setFileName(name);
    setText(content);
    setResult(null);
    const d: Delimiter = /\.json$/i.test(name) ? ',' : guessDelimiterHint(content);
    setDelimiter(d);
    const pr = /\.json$/i.test(name) ? parseJson(content) : parseCsv(content, d);
    setMapping(suggestMapping(pr.headers));
  };

  const onFile = async (f: File | undefined) => {
    if (!f) return;
    const token = ++request.current;
    try {
      const content = await f.text();
      if (token === request.current) load(f.name, content);
    } catch { if (token === request.current) setLoadError(p.lang === 'ru' ? 'Не удалось прочитать файл. Выберите его повторно.' : 'Файл оқылмады. Қайта таңдаңыз.'); }
  };

  const onSample = async (name: string) => {
    const token = ++request.current;
    try {
      const res = await fetch(publicAssetUrl(`/samples/${name}`));
      if (!res.ok) throw new Error('sample unavailable');
      const content = await res.text();
      if (/^\s*<!doctype html/i.test(content)) throw new Error('sample unavailable');
      if (token === request.current) load(name, content);
    } catch { if (token === request.current) setLoadError(p.lang === 'ru' ? 'Пример не загрузился. Проверьте сеть или выберите локальный CSV/JSON.' : 'Мысал жүктелмеді. Желіні тексеріңіз немесе CSV/JSON файлын таңдаңыз.'); }
  };

  useEffect(() => { setResult(null); }, [mapping, delimiter, strategy]);

  const preview = useMemo(() => (parsed && mapping ? buildPreview(parsed, mapping, p.knownIds) : null), [parsed, mapping, p.knownIds]);

  const commit = () => {
    if (!preview || !fileName) return;
    if (preview.accepted.length === 0) {
      setResult({ ok: false, msg: t.nothingToCommit, rejected: [] });
      return;
    }
    const r = commitImport(p.current, preview.accepted, strategy);
    if (r.added === 0) {
      // nothing new: keep the current dataset and its label untouched
      setResult({ ok: false, msg: `${t.nothingToCommit} (${t.rejected}: ${r.rejected.length})`, rejected: r.rejected });
      return;
    }
    p.onCommit(r.next, fileName, strategy);
    setResult({ ok: true, msg: `${t.committed}: +${r.added}` + (r.rejected.length ? `, ${t.rejected}: ${r.rejected.length}` : ''), rejected: r.rejected });
  };

  const issueLabel = (c: RowIssue['code']) => ISSUE_LABELS[p.lang][c];

  return (
    <div className="modal-back" onClick={p.onClose}>
      <div className="modal wide" role="dialog" aria-modal="true" aria-label={t.importTitle} onClick={(e) => e.stopPropagation()}>
        <div className="modal-head">
          <h2>{t.importTitle}</h2>
          <button className="x" onClick={p.onClose} aria-label={t.close}>
            ×
          </button>
        </div>

        <section className="import-top">
          <label className="file-btn">
            {t.file}: <input type="file" accept=".csv,.json,text/csv,application/json" onChange={(e) => onFile(e.target.files?.[0])} />
          </label>
          <div className="samples">
            <span className="muted">{t.samples}:</span>
            {SAMPLES.map((s) => (
              <button key={s.file} className="chip" onClick={() => onSample(s.file)} title={s.note[p.lang]}>
                {s.file}
              </button>
            ))}
          </div>
          <div className="muted tiny">
            CSV: building_id,metric,period_start,period_end,value,unit,data_kind,source_id · ISO 8601 +05:00 · kWh / m3 · {p.lang === 'ru' ? 'пусто = null' : 'бос = null'}
          </div>
        </section>
        {loadError && <div role="alert" className="file-error">{loadError}</div>}

        {parsed && mapping && preview && (
          <>
            <section className="import-grid">
              <div>
                <h3>
                  {fileName}{' '}
                  {!isJson && (
                    <select value={delimiter} onChange={(e) => {
                      const value = e.target.value as Delimiter;
                      setDelimiter(value);
                      setMapping(suggestMapping(parseCsv(text ?? '', value).headers));
                    }} aria-label={t.delimiter}>
                      <option value=",">, ({t.delimiter})</option>
                      <option value=";">; ({t.delimiter})</option>
                      <option value={'\t'}>TAB ({t.delimiter})</option>
                    </select>
                  )}
                </h3>
                <h4>{t.mapping}</h4>
                <table className="mapping">
                  <tbody>
                    {CANONICAL_FIELDS.map((f) => (
                      <tr key={f}>
                        <th>
                          <code>{f}</code>
                        </th>
                        <td>
                          <select
                            value={mapping.columns[f] ?? ''}
                            onChange={(e) => setMapping({ ...mapping, columns: { ...mapping.columns, [f]: e.target.value || undefined } })}
                          >
                            <option value="">{t.notMapped}</option>
                            {parsed.headers.map((h) => (
                              <option key={h} value={h}>
                                {h}
                              </option>
                            ))}
                          </select>
                        </td>
                        <td>{defaultInput(f, mapping, setMapping)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
                <label className="check">
                  <input type="checkbox" checked={mapping.convertLitersToM3} onChange={(e) => setMapping({ ...mapping, convertLitersToM3: e.target.checked })} /> {t.convertL}
                </label>
              </div>

              <div>
                <h4>{t.preview}</h4>
                <div className="stats">
                  <span>
                    {preview.totalRows} {t.rowsTotal}
                  </span>
                  <span className="ok">
                    ✓ {preview.accepted.length} {t.accepted}
                  </span>
                  <span className={preview.issues.length ? 'bad' : ''}>
                    ✗ {preview.issues.length} {t.rejected}
                  </span>
                </div>
                {preview.unknownIds.length > 0 && (
                  <div className="warn-text">
                    {t.unknownIds}: {preview.unknownIds.slice(0, 12).join(', ')}
                    {preview.unknownIds.length > 12 ? '…' : ''}
                  </div>
                )}
                {preview.issues.length > 0 && (
                  <div className="issues">
                    <table>
                      <tbody>
                        {preview.issues.slice(0, 200).map((i, k) => (
                          <tr key={k}>
                            <td className="muted">
                              {i.row ? `${t.row} ${i.row}` : 'file'}
                            </td>
                            <td>{issueLabel(i.code)}</td>
                            <td>
                              <code>{i.field ?? ''}</code> {i.detail ?? ''}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
                {preview.accepted.length > 0 && (
                  <div className="accepted">
                    <table>
                      <tbody>
                        {preview.accepted.slice(0, 6).map((r) => (
                          <tr key={r.row}>
                            <td className="muted">{r.row}</td>
                            <td>
                              <code>{r.record.building_id}</code>
                            </td>
                            <td>{r.record.metric}</td>
                            <td>{r.record.period_start.slice(0, 10)}</td>
                            <td>
                              {r.record.value === null ? 'null' : r.record.value} {r.record.unit}
                            </td>
                            <td className="muted">{r.record.data_kind}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </section>

            <section className="commit-row">
              <span>{t.strategy}:</span>
              <label className="check">
                <input type="radio" checked={strategy === 'replace'} onChange={() => setStrategy('replace')} /> {t.replace}
              </label>
              <label className="check">
                <input type="radio" checked={strategy === 'merge_reject_conflicts'} onChange={() => setStrategy('merge_reject_conflicts')} /> {t.merge}
              </label>
              <button className="btn primary" onClick={commit} disabled={!!result?.ok || preview.accepted.length === 0}>
                {t.commit} ({preview.accepted.length})
              </button>
              <button className="btn" onClick={p.onClose}>
                {result?.ok ? t.close : t.cancel}
              </button>
            </section>
            {result && (
              <div className={result.ok ? 'result ok' : 'result bad'}>
                {result.msg}
                {result.rejected.slice(0, 10).map((r, k) => (
                  <div key={k} className="tiny">
                    {t.row} {r.row}: {issueLabel(r.code)} {r.detail}
                  </div>
                ))}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function guessDelimiterHint(content: string): Delimiter {
  // Only a default for the selector; the user sees and can change it before anything is applied.
  const first = content.split(/\r?\n/, 1)[0] ?? '';
  if (first.split(';').length > first.split(',').length) return ';';
  if (first.includes('\t')) return '\t';
  return ',';
}

function defaultInput(f: string, mapping: ColumnMapping, set: (m: ColumnMapping) => void) {
  const d = mapping.defaults;
  const upd = (patch: Partial<ColumnMapping['defaults']>) => set({ ...mapping, defaults: { ...d, ...patch } });
  if (mapping.columns[f as keyof ColumnMapping['columns']]) return null;
  if (f === 'metric')
    return (
      <select value={d.metric ?? ''} onChange={(e) => upd({ metric: (e.target.value || undefined) as Metric | undefined })}>
        <option value="">default…</option>
        <option value="electricity">electricity</option>
        <option value="water">water</option>
      </select>
    );
  if (f === 'unit')
    return (
      <select value={d.unit ?? ''} onChange={(e) => upd({ unit: (e.target.value || undefined) as Unit | undefined })}>
        <option value="">default…</option>
        <option value="kWh">kWh</option>
        <option value="m3">m3</option>
      </select>
    );
  if (f === 'data_kind')
    return (
      <select value={d.data_kind ?? ''} onChange={(e) => upd({ data_kind: (e.target.value || undefined) as DataKind | undefined })}>
        <option value="">default…</option>
        <option value="synthetic">synthetic</option>
        <option value="observed">observed</option>
        <option value="estimated">estimated</option>
      </select>
    );
  if (f === 'source_id') return <input placeholder="default source_id" value={d.source_id ?? ''} onChange={(e) => upd({ source_id: e.target.value || undefined })} />;
  return null;
}
