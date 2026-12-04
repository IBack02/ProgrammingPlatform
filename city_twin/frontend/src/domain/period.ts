// Time windows: half-open [start, end), ISO 8601 with explicit offset. Local days use +05:00 (Asia/Qyzylorda).

export const LOCAL_OFFSET = '+05:00';
const ISO_TZ_RE = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(?:\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

export function hasExplicitOffset(s: string): boolean {
  return ISO_TZ_RE.test(s);
}

/** Epoch ms or null when the string is not an ISO timestamp with an explicit offset. */
export function parseIsoWithOffset(s: unknown): number | null {
  if (typeof s !== 'string') return null;
  const m = ISO_TZ_RE.exec(s.trim());
  if (!m) return null;
  const [, year, mo, d, h, mi, se, offset] = m;
  const leap = +year % 4 === 0 && (+year % 100 !== 0 || +year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (+mo < 1 || +mo > 12 || +d < 1 || +d > days[+mo - 1] || +h > 23 || +mi > 59 || (se !== undefined && +se > 59)) return null;
  if (offset !== 'Z' && (+offset.slice(1, 3) > 23 || +offset.slice(4, 6) > 59)) return null;
  const t = Date.parse(s.trim());
  return Number.isFinite(t) ? t : null;
}

export interface PeriodWindow {
  id: string;
  start: string;
  end: string;
  startMs: number;
  endMs: number;
  days: number;
}

function pad(n: number) {
  return String(n).padStart(2, '0');
}

/** Local calendar day YYYY-MM-DD → [D 00:00+05:00, D+1 00:00+05:00). */
export function localDay(date: string): PeriodWindow {
  const [y, m, d] = date.split('-').map(Number);
  const next = new Date(Date.UTC(y, m - 1, d + 1));
  const start = `${date}T00:00:00${LOCAL_OFFSET}`;
  const end = `${next.getUTCFullYear()}-${pad(next.getUTCMonth() + 1)}-${pad(next.getUTCDate())}T00:00:00${LOCAL_OFFSET}`;
  return { id: date, start, end, startMs: Date.parse(start), endMs: Date.parse(end), days: 1 };
}

export function localDays(firstDate: string, count: number): PeriodWindow[] {
  const [y, m, d] = firstDate.split('-').map(Number);
  const out: PeriodWindow[] = [];
  for (let i = 0; i < count; i++) {
    const dt = new Date(Date.UTC(y, m - 1, d + i));
    out.push(localDay(`${dt.getUTCFullYear()}-${pad(dt.getUTCMonth() + 1)}-${pad(dt.getUTCDate())}`));
  }
  return out;
}

export function spanWindow(id: string, days: PeriodWindow[]): PeriodWindow {
  const first = days[0];
  const last = days[days.length - 1];
  return { id, start: first.start, end: last.end, startMs: first.startMs, endMs: last.endMs, days: days.length };
}

/** Only intervals fully inside the window are selected (no silent pro-rating). */
export function fullyInside(startMs: number, endMs: number, w: { startMs: number; endMs: number }): boolean {
  return startMs >= w.startMs && endMs <= w.endMs;
}

export function overlaps(aStart: number, aEnd: number, bStart: number, bEnd: number): boolean {
  return aStart < bEnd && bStart < aEnd;
}
