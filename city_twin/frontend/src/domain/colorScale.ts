// Sequential colour classes per metric. Class breaks are quantiles of the BASELINE values of the
// visible set and stay fixed while a scenario is shown, so baseline and scenario share one scale.
// Quantile classes are used because the area mixes 5 m houses (~10 kWh/day) with the akimat
// (~4 500 kWh/day): a linear ramp would paint every house the same pale colour.

import type { Metric } from './types';

export const NO_DATA_COLOR = '#9aa3ad';

const RAMPS: Record<Metric, string[]> = {
  electricity: ['#fff0b8', '#fdd27a', '#f9a44a', '#ef6b3a', '#c8362f', '#7f1730'],
  water: ['#ddf1fa', '#a9d6ee', '#6cb5de', '#3a8fca', '#1f66a6', '#0f3a72'],
};

export interface ColorClass {
  from: number;
  to: number;
  color: string;
}

export interface ColorScale {
  metric: Metric;
  min: number;
  max: number;
  classes: ColorClass[];
  color(v: number | null): string;
  stops: string[];
}

export function quantileBreaks(values: number[], n: number): number[] {
  const s = [...values].sort((a, b) => a - b);
  const out: number[] = [];
  for (let k = 1; k < n; k++) {
    const pos = (k / n) * (s.length - 1);
    const lo = Math.floor(pos);
    const hi = Math.ceil(pos);
    out.push(s[lo] + (s[hi] - s[lo]) * (pos - lo));
  }
  return [...new Set(out)];
}

export function makeColorScale(metric: Metric, baselineValues: (number | null)[]): ColorScale {
  const vals = baselineValues.filter((v): v is number => v !== null && Number.isFinite(v));
  const ramp = RAMPS[metric];
  const min = vals.length ? Math.min(...vals) : 0;
  const max = vals.length ? Math.max(...vals) : 1;
  let breaks: number[];
  if (vals.length >= ramp.length * 2) breaks = quantileBreaks(vals, ramp.length);
  else {
    // few values: equal intervals 0..max
    const top = max > 0 ? max : 1;
    breaks = Array.from({ length: ramp.length - 1 }, (_, k) => (top * (k + 1)) / ramp.length);
  }
  // spread colours over the available classes (duplicates in breaks collapse classes)
  const nClasses = breaks.length + 1;
  const colorAt = (i: number) => ramp[nClasses === 1 ? ramp.length - 1 : Math.round((i * (ramp.length - 1)) / (nClasses - 1))];
  const classes: ColorClass[] = [];
  for (let i = 0; i < nClasses; i++) {
    classes.push({ from: i === 0 ? Math.min(0, min) : breaks[i - 1], to: i === nClasses - 1 ? max : breaks[i], color: colorAt(i) });
  }
  return {
    metric,
    min,
    max,
    classes,
    stops: ramp,
    color(v) {
      if (v === null || !Number.isFinite(v)) return NO_DATA_COLOR;
      let i = 0;
      while (i < breaks.length && v > breaks[i]) i++;
      return colorAt(i);
    },
  };
}
