// Transport layer: SYNTHETIC vehicles/hour per OSM road segment for a chosen local hour.
// Separate from electricity/water: never summed with them, not derived from building floors.
// Illustration only — no observed traffic counts exist in this project.

import { rand01 } from './synthetic';

export const TRAFFIC_SOURCE_ID = 'demo-traffic-v1';

/** Illustrative peak-hour capacity-like base per highway class, veh/h (not measured). */
const BASE: Record<string, number> = {
  primary: 1100,
  secondary: 750,
  tertiary: 450,
  residential: 90,
  living_street: 30,
  service: 25,
  unclassified: 60,
};

/** Hourly profile 0..23 (morning and evening peaks), relative to peak = 1. */
export const HOURLY_PROFILE = [
  0.08, 0.05, 0.04, 0.04, 0.06, 0.15, 0.4, 0.8, 1.0, 0.85, 0.7, 0.68, 0.72, 0.75, 0.7, 0.72, 0.8, 0.92, 1.0, 0.88, 0.62, 0.42, 0.25, 0.14,
];

export interface RoadFlow {
  road_id: string;
  veh_per_h: number | null;
}

export function syntheticTraffic(roads: { road_id: string; highway: string }[], hour: number): Map<string, number | null> {
  const h = ((Math.round(hour) % 24) + 24) % 24;
  const m = new Map<string, number | null>();
  for (const r of roads) {
    const base = BASE[r.highway];
    if (base === undefined) {
      m.set(r.road_id, null); // footways etc.: no vehicle flow modelled
      continue;
    }
    const bias = 0.8 + 0.4 * rand01(`${r.road_id}|traffic`);
    const noise = 0.92 + 0.16 * rand01(`${r.road_id}|${h}`);
    m.set(r.road_id, Math.round(base * HOURLY_PROFILE[h] * bias * noise));
  }
  return m;
}

const TRAFFIC_RAMP: [number, string][] = [
  [0, '#4caf50'],
  [100, '#9ccc65'],
  [300, '#fdd835'],
  [600, '#fb8c00'],
  [900, '#e53935'],
];

export function trafficColor(v: number | null): string {
  if (v === null) return '#c9cdd3';
  let c = TRAFFIC_RAMP[0][1];
  for (const [t, col] of TRAFFIC_RAMP) if (v >= t) c = col;
  return c;
}

export const TRAFFIC_CLASSES = TRAFFIC_RAMP.map(([t, c], i) => ({ from: t, to: TRAFFIC_RAMP[i + 1]?.[0] ?? null, color: c }));
