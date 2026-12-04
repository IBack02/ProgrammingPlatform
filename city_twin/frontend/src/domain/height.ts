// resolveHeight / resolveType — rules from docs/DATA_CONTRACT.md "Правила высоты".
// They never write into record.dimensions: they return a render value plus quality/reason,
// so the UI can show how every number was obtained.

import type { BuildingRecord, BuildingType, DimensionQuality } from './types';

export type HeightQuality = DimensionQuality | 'unknown';

export interface ResolvedHeight {
  render_height_m: number;
  quality: HeightQuality;
  /** machine-readable rule id, translated in UI */
  rule:
    | 'height_m'
    | 'levels_residential'
    | 'levels_public'
    | 'fallback_detached'
    | 'fallback_apartments'
    | 'fallback_public'
    | 'documented_floor_visual_estimate'
    | 'proxy_unknown';
  reason: string;
  /** false → exclude from volume/area calculations (contract: unknown proxy) */
  usable_for_volume: boolean;
}

/** Teaching coefficients from the contract — NOT Kyzylorda norms. */
export const STOREY_M_RESIDENTIAL = 3.0;
export const STOREY_M_PUBLIC = 3.6;
export const PITCHED_ROOF_ASSUMPTION_M = 2.0;
export const FALLBACK_DETACHED_M = 5.0;
export const FALLBACK_APARTMENTS_M = 15.0;
export const PROXY_UNKNOWN_M = 8.0;
/** Not in the contract list: public/commercial without levels gets the unknown proxy height. */

const RESIDENTIAL: BuildingType[] = ['detached', 'apartments'];

export interface ResolvedType {
  type: BuildingType;
  quality: 'tagged' | 'estimated' | 'synthetic';
  reason: string;
}

/**
 * Optional, transparent type estimate for records whose source type is "unknown".
 * Used for the type filter and height fallback; record.building_type itself is untouched.
 */
export function resolveType(b: BuildingRecord, ctx: { footprintAreaM2: number | null }): ResolvedType {
  if (b.record_status === 'synthetic') {
    return { type: b.building_type, quality: 'synthetic', reason: 'synthetic template' };
  }
  if (b.building_type !== 'unknown') {
    return { type: b.building_type, quality: 'tagged', reason: 'source tag' };
  }
  const area = ctx.footprintAreaM2;
  const levels = b.dimensions.levels;
  // Small single-storey-ish footprint in a low-rise block → probably a private house.
  // The rule is shown to the user as an estimate; it is never written back into the record.
  if (area !== null && area >= 40 && area <= 350 && (levels === null || levels <= 2)) {
    return {
      type: 'detached',
      quality: 'estimated',
      reason: `footprint ${Math.round(area)} m² in 40–350 m², levels ${levels ?? 'null'} → probable detached house`,
    };
  }
  return { type: 'unknown', quality: 'tagged', reason: 'no type in source' };
}

/**
 * A documented floor reference, used only for a visual estimate with an assumed
 * storey height. It does not establish a metric lower bound or total floor count.
 */
export interface HeightHint {
  building_id: string;
  min_floor_documented: number;
  source_url: string;
  note: string;
}

export function resolveHeight(b: BuildingRecord, type: ResolvedType, hint?: HeightHint | null): ResolvedHeight {
  const d = b.dimensions;
  const ev = b.dimension_evidence;
  if (d.height_m !== null && d.height_m > 0) {
    const q = ev.height_m?.quality ?? 'estimated';
    return {
      render_height_m: d.height_m,
      quality: q,
      rule: 'height_m',
      reason: `height_m = ${d.height_m} m (${q})`,
      usable_for_volume: true,
    };
  }
  const t = type.type;
  if (d.levels !== null && d.levels > 0) {
    const residential = RESIDENTIAL.includes(t);
    const storey = residential ? STOREY_M_RESIDENTIAL : STOREY_M_PUBLIC;
    const body = d.levels * storey;
    const roofKnown = d.roof_height_m !== null;
    const roof = roofKnown ? d.roof_height_m! : 0;
    // Roof type is unknown without a source → no roof added (flat assumption) unless roof_height_m given.
    return {
      render_height_m: body + roof,
      quality: 'estimated',
      rule: residential ? 'levels_residential' : 'levels_public',
      reason:
        `${d.levels} levels × ${storey} m` +
        (roofKnown ? ` + roof ${roof} m` : ', roof unknown (not added)') +
        ` = ${(body + roof).toFixed(1)} m; levels quality: ${ev.levels?.quality ?? 'unspecified'}`,
      usable_for_volume: true,
    };
  }
  if (hint && hint.building_id === b.building_id && hint.min_floor_documented > 0) {
    const storey = RESIDENTIAL.includes(t) ? STOREY_M_RESIDENTIAL : STOREY_M_PUBLIC;
    const h = hint.min_floor_documented * storey;
    return {
      render_height_m: h,
      quality: 'estimated',
      rule: 'documented_floor_visual_estimate',
      reason: `floor ${hint.min_floor_documented} is documented (${hint.source_url}); total levels and storey height unknown → visual estimate ${hint.min_floor_documented} × assumed ${storey} m = ${h.toFixed(1)} m`,
      usable_for_volume: false,
    };
  }
  if (t === 'detached') {
    return {
      render_height_m: FALLBACK_DETACHED_M,
      quality: 'estimated',
      rule: 'fallback_detached',
      reason: `detached without levels → typical ${FALLBACK_DETACHED_M} m`,
      usable_for_volume: true,
    };
  }
  if (t === 'apartments') {
    return {
      render_height_m: FALLBACK_APARTMENTS_M,
      quality: 'estimated',
      rule: 'fallback_apartments',
      reason: `apartments without levels → typical ${FALLBACK_APARTMENTS_M} m (not proven 5 floors)`,
      usable_for_volume: true,
    };
  }
  return {
    render_height_m: PROXY_UNKNOWN_M,
    quality: 'unknown',
    rule: t === 'unknown' ? 'proxy_unknown' : 'fallback_public',
    reason: `height unknown → conditional proxy ${PROXY_UNKNOWN_M} m`,
    usable_for_volume: false,
  };
}
