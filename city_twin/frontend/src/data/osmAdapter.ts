// Adapter: raw Overpass JSON (out meta geom) → contract v1 BuildingRecord candidates + road segments.
// Pure function, no network. Keeps holes (inner rings) and MultiPolygons, normalizes winding
// (outer CCW, holes CW as in RFC 7946), drops candidates without a usable footprint/anchor.

import type { BuildingRecord, BuildingType, Dimensions, DimensionEvidence, DimensionKey, Position, Ring } from '../domain/types';
import { footprintBBoxCenter } from '../domain/geo';

interface OsmLatLon {
  lat: number;
  lon: number;
}
interface OsmWay {
  type: 'way';
  id: number;
  version?: number;
  timestamp?: string;
  nodes?: number[];
  geometry?: (OsmLatLon | null)[];
  tags?: Record<string, string>;
}
interface OsmRelMember {
  type: string;
  ref: number;
  role: string;
  geometry?: (OsmLatLon | null)[];
}
interface OsmRelation {
  type: 'relation';
  id: number;
  version?: number;
  timestamp?: string;
  members?: OsmRelMember[];
  tags?: Record<string, string>;
}
type OsmElement = OsmWay | OsmRelation | { type: 'node'; id: number };

export interface OverpassResponse {
  osm3s?: { timestamp_osm_base?: string };
  elements: OsmElement[];
}

export interface OsmAdapterOptions {
  accessedAt: string; // YYYY-MM-DD
  snapshot: string; // ISO timestamp of osm base
}

export interface RoadSegment {
  road_id: string;
  highway: string;
  name: string | null;
  lanes: number | null;
  coordinates: Position[];
  source_id: string;
}

export interface AdapterIssue {
  osm_id: string;
  reason: string;
}

export interface OsmAdapterResult {
  buildings: BuildingRecord[];
  roads: RoadSegment[];
  dropped: AdapterIssue[];
}

const near = (a: Position, b: Position) => Math.abs(a[0] - b[0]) < 1e-9 && Math.abs(a[1] - b[1]) < 1e-9;

function toPositions(geom: (OsmLatLon | null)[] | undefined): Position[] | null {
  if (!geom || geom.length === 0) return null;
  const out: Position[] = [];
  for (const g of geom) {
    if (!g || !Number.isFinite(g.lat) || !Number.isFinite(g.lon)) return null;
    out.push([g.lon, g.lat]);
  }
  return out;
}

function ringSignedArea(r: Ring): number {
  // planar shoelace in degrees — sign only
  let a = 0;
  for (let i = 0; i < r.length - 1; i++) a += r[i][0] * r[i + 1][1] - r[i + 1][0] * r[i][1];
  return a / 2;
}

export function orientRing(r: Ring, ccw: boolean): Ring {
  const isCcw = ringSignedArea(r) > 0;
  return isCcw === ccw ? r : [...r].reverse();
}

function closeRing(r: Position[]): Ring | null {
  if (r.length < 3) return null;
  const ring = near(r[0], r[r.length - 1]) ? r : [...r, r[0]];
  return ring.length >= 4 ? ring : null;
}

/** Join open way fragments that share endpoints into closed rings. */
export function stitchRings(parts: Position[][]): { rings: Ring[]; leftovers: number } {
  const pool = parts.map((p) => [...p]);
  const rings: Ring[] = [];
  let leftovers = 0;
  while (pool.length) {
    let cur = pool.shift()!;
    let guard = 0;
    while (!near(cur[0], cur[cur.length - 1]) && guard++ < 1000) {
      const end = cur[cur.length - 1];
      const idx = pool.findIndex((p) => near(p[0], end) || near(p[p.length - 1], end));
      if (idx < 0) break;
      const nxt = pool.splice(idx, 1)[0];
      cur = near(nxt[0], end) ? cur.concat(nxt.slice(1)) : cur.concat([...nxt].reverse().slice(1));
    }
    if (near(cur[0], cur[cur.length - 1]) && cur.length >= 4) rings.push(cur as Ring);
    else leftovers++;
  }
  return { rings, leftovers };
}

function pointInRingDeg(p: Position, r: Ring): boolean {
  let inside = false;
  for (let i = 0, j = r.length - 1; i < r.length; j = i++) {
    const [xi, yi] = r[i];
    const [xj, yj] = r[j];
    if (yi > p[1] !== yj > p[1] && p[0] < ((xj - xi) * (p[1] - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}

export function classifyOsmTags(tags: Record<string, string>): BuildingType {
  const b = (tags.building ?? '').toLowerCase();
  const amenity = (tags.amenity ?? '').toLowerCase();
  if (['house', 'detached', 'semidetached_house', 'bungalow', 'farm'].includes(b)) return 'detached';
  if (['apartments', 'residential', 'terrace'].includes(b)) return 'apartments';
  if (
    ['school', 'university', 'college', 'kindergarten', 'hospital', 'public', 'civic', 'government', 'townhall', 'mosque', 'church'].includes(b) ||
    ['townhall', 'school', 'kindergarten', 'hospital', 'clinic', 'library', 'college', 'university', 'police', 'courthouse'].includes(amenity)
  )
    return 'public';
  if (['commercial', 'retail', 'office', 'supermarket', 'kiosk', 'hotel'].includes(b)) return 'commercial';
  if (['industrial', 'warehouse', 'garages', 'service'].includes(b)) return 'industrial';
  return 'unknown';
}

function parsePositiveNumber(v: string | undefined): number | null {
  if (v === undefined) return null;
  const n = Number(String(v).replace(',', '.').replace(/\s*m$/, ''));
  return Number.isFinite(n) && n > 0 ? n : null;
}

function buildName(tags: Record<string, string>, osmLabel: string): string {
  const name = tags.name ?? tags['name:kk'] ?? tags['name:ru'];
  if (name) return name;
  const street = tags['addr:street'];
  const house = tags['addr:housenumber'];
  if (street && house) return `${street}, ${house}`;
  return `OSM ${osmLabel}`;
}

function toRecord(
  kind: 'way' | 'relation',
  el: { id: number; version?: number; timestamp?: string; tags?: Record<string, string> },
  polygons: Ring[][],
  opt: OsmAdapterOptions,
): BuildingRecord {
  const tags = el.tags ?? {};
  const id = `osm-${kind}-${el.id}`;
  const footprint =
    polygons.length === 1
      ? { type: 'Polygon' as const, coordinates: polygons[0] }
      : { type: 'MultiPolygon' as const, coordinates: polygons };
  const center = footprintBBoxCenter(footprint);
  const dims: Dimensions = { length_m: null, width_m: null, height_m: null, roof_height_m: null, levels: null, floor_area_m2: null };
  const evidence: Partial<Record<DimensionKey, DimensionEvidence>> = {};
  const lv = parsePositiveNumber(tags['building:levels']);
  if (lv !== null && Number.isInteger(lv)) {
    dims.levels = lv;
    evidence.levels = { quality: 'documented', source_ids: [id], method: 'OSM tag building:levels; crowd-sourced, accuracy unverified' };
  }
  const h = parsePositiveNumber(tags.height);
  if (h !== null) {
    dims.height_m = h;
    evidence.height_m = { quality: 'documented', source_ids: [id], method: 'OSM tag height; crowd-sourced, accuracy unverified' };
  }
  const rh = parsePositiveNumber(tags['roof:height']);
  if (rh !== null) {
    dims.roof_height_m = rh;
    evidence.roof_height_m = { quality: 'documented', source_ids: [id], method: 'OSM tag roof:height' };
  }
  return {
    schema_version: '1.0',
    building_id: id,
    name: buildName(tags, `${kind} ${el.id}`),
    building_type: classifyOsmTags(tags),
    record_status: 'candidate',
    footprint,
    anchor: { lng: center.lng, lat: center.lat, altitude_m: 0 },
    heading_deg: 0,
    dimensions: dims,
    dimension_evidence: evidence,
    geometry_source_ids: [id],
    sources: [
      {
        source_id: id,
        url: `https://www.openstreetmap.org/${kind}/${el.id}`,
        title: `OpenStreetMap ${kind} ${el.id}; version ${el.version ?? '?'}; object date ${el.timestamp?.slice(0, 10) ?? '?'}; snapshot ${opt.snapshot}; bbox-center anchor; survey accuracy unverified`,
        license: 'ODbL-1.0',
        accessed_at: opt.accessedAt,
      },
    ],
    model: null,
  };
}

export function adaptOverpass(raw: OverpassResponse, opt: OsmAdapterOptions): OsmAdapterResult {
  const buildings: BuildingRecord[] = [];
  const roads: RoadSegment[] = [];
  const dropped: AdapterIssue[] = [];
  const usedAsMember = new Set<number>();
  for (const el of raw.elements) {
    if (el.type === 'relation') for (const m of el.members ?? []) if (m.type === 'way') usedAsMember.add(m.ref);
  }

  for (const el of raw.elements) {
    if (el.type === 'way') {
      const tags = el.tags ?? {};
      const pos = toPositions(el.geometry);
      if (tags.highway) {
        if (pos && pos.length >= 2)
          roads.push({
            road_id: `osm-way-${el.id}`,
            highway: tags.highway,
            name: tags.name ?? tags['name:kk'] ?? tags['name:ru'] ?? null,
            lanes: parsePositiveNumber(tags.lanes),
            coordinates: pos,
            source_id: `osm-way-${el.id}`,
          });
        continue;
      }
      if (!tags.building) continue;
      if (!pos) {
        dropped.push({ osm_id: `way/${el.id}`, reason: 'no geometry' });
        continue;
      }
      const closed = el.nodes && el.nodes.length > 1 ? el.nodes[0] === el.nodes[el.nodes.length - 1] : near(pos[0], pos[pos.length - 1]);
      if (!closed) {
        dropped.push({ osm_id: `way/${el.id}`, reason: 'building way is not closed' });
        continue;
      }
      const ring = closeRing(pos);
      if (!ring) {
        dropped.push({ osm_id: `way/${el.id}`, reason: 'ring has fewer than 4 points' });
        continue;
      }
      buildings.push(toRecord('way', el, [[orientRing(ring, true)]], opt));
    } else if (el.type === 'relation') {
      const tags = el.tags ?? {};
      if (!tags.building) continue;
      if (tags.type !== 'multipolygon') {
        dropped.push({ osm_id: `relation/${el.id}`, reason: `unsupported relation type ${tags.type ?? 'null'}` });
        continue;
      }
      const outerParts: Position[][] = [];
      const innerParts: Position[][] = [];
      let bad = false;
      for (const m of el.members ?? []) {
        if (m.type !== 'way') continue;
        const pos = toPositions(m.geometry);
        if (!pos) {
          bad = true;
          break;
        }
        (m.role === 'inner' ? innerParts : outerParts).push(pos);
      }
      if (bad) {
        dropped.push({ osm_id: `relation/${el.id}`, reason: 'member without geometry (incomplete download)' });
        continue;
      }
      const outer = stitchRings(outerParts);
      const inner = stitchRings(innerParts);
      if (outer.rings.length === 0 || outer.leftovers > 0 || inner.leftovers > 0) {
        dropped.push({ osm_id: `relation/${el.id}`, reason: 'multipolygon rings could not be closed' });
        continue;
      }
      const polys: Ring[][] = outer.rings.map((r) => [orientRing(r, true)]);
      for (const h of inner.rings) {
        const host = polys.find((p) => pointInRingDeg(h[0], p[0]));
        if (!host) {
          dropped.push({ osm_id: `relation/${el.id}`, reason: 'inner ring outside all outer rings' });
          bad = true;
          break;
        }
        host.push(orientRing(h, false));
      }
      if (bad) continue;
      buildings.push(toRecord('relation', el, polys, opt));
    }
  }
  // Ways that are only multipolygon members (without own building tag) were never emitted;
  // ways that are members AND carry a building tag would double the volume — drop them.
  const result = buildings.filter((b) => {
    const m = /^osm-way-(\d+)$/.exec(b.building_id);
    if (m && usedAsMember.has(Number(m[1]))) {
      dropped.push({ osm_id: `way/${m[1]}`, reason: 'way is also a multipolygon member; relation wins' });
      return false;
    }
    return true;
  });
  return { buildings: result, roads, dropped };
}
