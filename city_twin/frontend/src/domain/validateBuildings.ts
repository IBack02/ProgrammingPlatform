// Cross-record catalog checks that JSON Schema cannot express (contract v1):
// unique ids, closed rings with ≥4 points, coordinate ranges, simple self-intersection,
// status consistency, source references, web model paths.

import type { BuildingRecord, Ring } from './types';
import { polygonsOf } from './geo';

export interface BuildingIssue {
  building_id: string;
  errors: string[];
}

export interface CatalogValidation {
  accepted: BuildingRecord[];
  rejected: BuildingIssue[];
}

const ID_RE = /^[a-z0-9][a-z0-9_-]*$/;

function segIntersect(a: number[], b: number[], c: number[], d: number[]): boolean {
  const o = (p: number[], q: number[], r: number[]) => (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0]);
  const d1 = o(c, d, a);
  const d2 = o(c, d, b);
  const d3 = o(a, b, c);
  const d4 = o(a, b, d);
  return d1 * d2 < 0 && d3 * d4 < 0;
}

export function ringSelfIntersects(r: Ring): boolean {
  const n = r.length - 1;
  for (let i = 0; i < n; i++) {
    for (let j = i + 2; j < n; j++) {
      if (i === 0 && j === n - 1) continue; // adjacent through closure
      if (segIntersect(r[i], r[i + 1], r[j], r[j + 1])) return true;
    }
  }
  return false;
}

export function validateBuilding(b: BuildingRecord): string[] {
  const e: string[] = [];
  if (b.schema_version !== '1.0') e.push('schema_version must be "1.0"');
  if (!ID_RE.test(b.building_id ?? '')) e.push('building_id pattern');
  if (!b.name) e.push('name is empty');
  if (!(b.heading_deg >= 0 && b.heading_deg < 360)) e.push('heading_deg outside [0,360)');
  if (b.footprint) {
    polygonsOf(b.footprint).forEach((poly, pi) =>
      poly.forEach((ring, ri) => {
        const tag = `polygon ${pi} ring ${ri}`;
        if (ring.length < 4) e.push(`${tag}: fewer than 4 positions`);
        const f = ring[0];
        const l = ring[ring.length - 1];
        if (!f || !l || f[0] !== l[0] || f[1] !== l[1]) e.push(`${tag}: not closed`);
        if (ring.some(([x, y]) => !(x >= -180 && x <= 180 && y >= -90 && y <= 90))) e.push(`${tag}: coordinate out of range (expect [lng,lat])`);
        if (ring.length >= 4 && ringSelfIntersects(ring)) e.push(`${tag}: self-intersection`);
      }),
    );
  }
  if (b.record_status === 'verified') {
    if (!b.footprint) e.push('verified record without footprint');
    if (!b.anchor) e.push('verified record without anchor');
    if (b.geometry_source_ids.length === 0) e.push('verified record without geometry sources');
  }
  const srcIds = new Set(b.sources.map((s) => s.source_id));
  for (const gid of b.geometry_source_ids) if (!srcIds.has(gid)) e.push(`geometry_source_id ${gid} not in sources`);
  for (const [k, ev] of Object.entries(b.dimension_evidence)) {
    if ((b.dimensions as unknown as Record<string, unknown>)[k] === null) e.push(`evidence for null dimension ${k}`);
    for (const sid of ev?.source_ids ?? []) if (!srcIds.has(sid)) e.push(`evidence ${k} references unknown source ${sid}`);
  }
  if (b.model) {
    if (!/^\/models\/[^.].*\.glb$/.test(b.model.asset_path)) e.push('model.asset_path must be a web path /models/*.glb');
    if (!/^\/models\/[^.].*\.manifest\.json$/.test(b.model.manifest_path)) e.push('model.manifest_path must be /models/*.manifest.json');
  }
  return e;
}

/** Validate a catalog; records without footprint AND without anchor cannot be placed and are rejected for real scenes. */
export function validateCatalog(records: BuildingRecord[], opts: { requirePlacement: boolean }): CatalogValidation {
  const accepted: BuildingRecord[] = [];
  const rejected: BuildingIssue[] = [];
  const seen = new Set<string>();
  for (const b of records) {
    const errors = validateBuilding(b);
    if (seen.has(b.building_id)) errors.push('duplicate building_id');
    if (opts.requirePlacement && (!b.footprint || !b.anchor)) errors.push('no footprint/anchor — cannot be placed');
    if (errors.length) rejected.push({ building_id: b.building_id, errors });
    else {
      seen.add(b.building_id);
      accepted.push(b);
    }
  }
  return { accepted, rejected };
}
