import type { Metric } from '../domain/types';

const nf0 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 0 });
const nf1 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 1 });
const nf2 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 2 });
const nf3 = new Intl.NumberFormat('ru-RU', { maximumFractionDigits: 3 });

export function fmtValue(v: number | null, metric: Metric): string {
  if (v === null) return '—';
  const a = Math.abs(v);
  if (metric === 'electricity') return a >= 1000 ? nf0.format(v) : nf1.format(v);
  return a >= 100 ? nf1.format(v) : a >= 1 ? nf2.format(v) : nf3.format(v);
}

export function unitLabel(metric: Metric): string {
  return metric === 'electricity' ? 'kWh' : 'm³';
}

export function fmtPct(v: number | null): string {
  if (v === null) return '—';
  return `${v > 0 ? '+' : ''}${nf1.format(v)}%`;
}

export function fmtArea(v: number | null): string {
  return v === null ? '—' : `${nf0.format(v)} m²`;
}

const MONTHS = {
  ru: ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'],
  kk: ['қаң', 'ақп', 'нау', 'сәу', 'мам', 'мау', 'шіл', 'там', 'қыр', 'қаз', 'қар', 'жел'],
};
const WEEKDAYS = {
  ru: ['вс', 'пн', 'вт', 'ср', 'чт', 'пт', 'сб'],
  kk: ['жс', 'дс', 'сс', 'ср', 'бс', 'жм', 'сб'],
};

/** Own day formatting: browsers often lack kk-KZ month names. */
export function fmtDay(id: string, lang: 'kk' | 'ru'): string {
  const [y, m, d] = id.split('-').map(Number);
  const wd = new Date(Date.UTC(y, m - 1, d)).getUTCDay();
  return `${WEEKDAYS[lang][wd]}, ${d} ${MONTHS[lang][m - 1]}`;
}
