// BuildingRepository: loads accepted catalogs, normalizes the OSM snapshot through the adapter,
// validates, resolves type/height and converts geometry to local metres around the dataset origin.

import verifiedCatalog from '../../data/verified/buildings.json';
import exampleCatalog from '../../data/examples/buildings.json';
import localScene from '../../data/examples/local-scene.json';
import osmRaw from './osm/akimat-area.overpass.json';
import osmMeta from './osm/akimat-area.meta.json';
import heightHintsJson from './heightHints.json';

import type { BuildingRecord, SourceRef } from '../domain/types';
import { footprintAreaM2, makeLocalProjection, makeMapProjection, polygonsOf, type EN, type LngLat, type LocalProjection } from '../domain/geo';
import { resolveHeight, resolveType, type HeightHint, type ResolvedHeight, type ResolvedType } from '../domain/height';
import { validateCatalog, type BuildingIssue } from '../domain/validateBuildings';
import { adaptOverpass, type AdapterIssue, type OverpassResponse } from './osmAdapter';
import type { SyntheticFeatures } from '../domain/synthetic';
import { LANDMARKS, LANDMARK_BUILDING_IDS } from './landmarks';
import { readCityCatalog } from './cityCatalog';

export type DatasetId = 'akimat-area' | 'templates' | 'city' | 'regional';

export interface SceneBuilding {
  record: BuildingRecord;
  type: ResolvedType;
  height: ResolvedHeight;
  footprintAreaM2: number | null;
  /** polygons → rings → points, local metres relative to the dataset origin (null = no footprint) */
  rings: EN[][][] | null;
  /** anchor / placement in local metres */
  position: EN;
  heading_deg: number;
}

export interface RoadLocal {
  road_id: string;
  highway: string;
  name: string | null;
  points: EN[];
}

export interface Dataset {
  id: DatasetId;
  synthetic: boolean;
  origin: LngLat;
  projection: LocalProjection;
  buildings: SceneBuilding[];
  roads: RoadLocal[];
  rejected: BuildingIssue[];
  adapterDropped: AdapterIssue[];
  sources: SourceRef[];
  snapshot: string | null;
  notes: string[];
}

/** Regional akimat bbox-centre anchor (OSM relation 6745419), used as the local origin. */
export const AKIMAT_ORIGIN: LngLat = { lng: 65.5152583, lat: 44.7869951 };
export const AKIMAT_ID = 'osm-relation-6745419';

const HINTS = heightHintsJson as HeightHint[];

function toScene(input: BuildingRecord, proj: LocalProjection, placement?: EN): SceneBuilding {
  const b = input.building_id === 'osm-relation-6679386' && !input.model
    ? { ...input, model: { asset_path: '/models/osm-relation-6679386.glb', manifest_path: '/models/osm-relation-6679386.manifest.json', lod: 'simplified' as const } }
    : input;
  // Physical area is measured near each building, independent of map distortion.
  const area = b.footprint ? footprintAreaM2(b.footprint, b.anchor ? makeLocalProjection(b.anchor) : proj) : null;
  const type = resolveType(b, { footprintAreaM2: area });
  const hint = HINTS.find((h) => h.building_id === b.building_id) ?? null;
  const height = resolveHeight(b, type, hint);
  const rings = b.footprint ? polygonsOf(b.footprint).map((poly) => poly.map((ring) => ring.map((p) => proj.toLocal(p)))) : null;
  const position = placement ?? (b.anchor ? proj.toLocal({ lng: b.anchor.lng, lat: b.anchor.lat }) : { east: 0, north: 0 });
  return { record: b, type, height, footprintAreaM2: area, rings, position, heading_deg: b.heading_deg };
}

function uniqueSources(list: BuildingRecord[]): SourceRef[] {
  const m = new Map<string, SourceRef>();
  for (const b of list) for (const s of b.sources) if (!m.has(s.source_id)) m.set(s.source_id, s);
  return [...m.values()];
}

let akimatCache: Dataset | null = null;
let cityCache: Dataset | null = null;
let cityLoading: Promise<Dataset> | null = null;

export function cachedCityDataset(): Dataset | null { return cityCache; }

/** Large city data is fetched only when needed, never embedded into the JS bundle. */
export function loadCityDataset(): Promise<Dataset> {
  if (cityCache) return Promise.resolve(cityCache);
  if (cityLoading) return cityLoading;
  cityLoading = (async () => {
    const raw = await readCityCatalog();
    const proj = makeMapProjection({ lat: 44.8426778, lng: 65.5036151 });
    const overrides = new Map((verifiedCatalog as unknown as BuildingRecord[]).map((b) => [b.building_id, b]));
    const records = raw.buildings.filter((b) => !LANDMARK_BUILDING_IDS.has(b.building_id)).map((b) => overrides.get(b.building_id) ?? b);
    const v = validateCatalog(records, { requirePlacement: true });
    cityCache = {
      id: 'city', synthetic: false, origin: proj.origin, projection: proj,
      buildings: v.accepted.map((b) => toScene(b, proj)),
      roads: raw.roads.map((r) => ({ road_id: r.road_id, highway: r.highway, name: r.name, points: r.coordinates.map((p) => proj.toLocal(p)) })),
      rejected: v.rejected, adapterDropped: [], sources: uniqueSources(v.accepted),
      snapshot: raw.snapshot, notes: raw.notes ?? [],
    };
    return cityCache;
  })().catch((error) => { cityLoading = null; throw error; });
  return cityLoading;
}

export function loadAkimatArea(): Dataset {
  if (akimatCache) return akimatCache;
  const proj = makeLocalProjection(AKIMAT_ORIGIN);
  const verified = verifiedCatalog as unknown as BuildingRecord[];
  const adapted = adaptOverpass(osmRaw as unknown as OverpassResponse, {
    accessedAt: osmMeta.fetched_at_utc.slice(0, 10),
    snapshot: osmMeta.osm_base_timestamp,
  });
  // Verified (coordinator-accepted) records win over OSM candidates with the same id.
  const verifiedIds = new Set(verified.map((b) => b.building_id));
  const notes: string[] = [];
  const candidates = adapted.buildings.filter((b) => {
    if (verifiedIds.has(b.building_id)) {
      notes.push(`${b.building_id}: OSM candidate replaced by verified record`);
      return false;
    }
    return true;
  });
  const v = validateCatalog([...verified, ...candidates], { requirePlacement: true });
  const buildings = v.accepted.map((b) => toScene(b, proj));
  const roads: RoadLocal[] = adapted.roads.map((r) => ({
    road_id: r.road_id,
    highway: r.highway,
    name: r.name,
    points: r.coordinates.map((p) => proj.toLocal(p)),
  }));
  akimatCache = {
    id: 'akimat-area',
    synthetic: false,
    origin: AKIMAT_ORIGIN,
    projection: proj,
    buildings,
    roads,
    rejected: v.rejected,
    adapterDropped: adapted.dropped,
    sources: uniqueSources(v.accepted),
    snapshot: osmMeta.osm_base_timestamp,
    notes,
  };
  return akimatCache;
}

/**
 * Synthetic integration scene: the two Forma templates at local placements from
 * data/examples/local-scene.json. Positions are NOT a map of Kyzylorda; on Google the
 * scene is drawn at the akimat origin only as an axis/scale test.
 */
export function loadTemplates(headingOverride: number): Dataset {
  const proj = makeLocalProjection(AKIMAT_ORIGIN);
  const records = (exampleCatalog as unknown as BuildingRecord[]).map((b) => ({ ...b, heading_deg: headingOverride }));
  const v = validateCatalog(records, { requirePlacement: false });
  const placements = new Map(localScene.placements.map((p) => [p.building_id, { east: p.east_m, north: p.north_m }]));
  const buildings = v.accepted.map((b) => toScene(b, proj, placements.get(b.building_id) ?? { east: 0, north: 0 }));
  return {
    id: 'templates',
    synthetic: true,
    origin: AKIMAT_ORIGIN,
    projection: proj,
    buildings,
    roads: [],
    rejected: v.rejected,
    adapterDropped: [],
    sources: [],
    snapshot: null,
    notes: [localScene.purpose],
  };
}

export function loadDataset(id: DatasetId, templateHeading = 0): Dataset {
  if (id === 'regional') {
    const monument = LANDMARKS.find((m) => m.scope === 'regional');
    const origin = monument?.anchor ?? AKIMAT_ORIGIN;
    return { id, synthetic: false, origin, projection: makeMapProjection(origin), buildings: [], roads: [], rejected: [], adapterDropped: [],
      sources: monument?.sources ?? [], snapshot: null, notes: ['Regional monument, separate from Kyzylorda city. No resource measurements.'] };
  }
  if (id === 'city') {
    if (!cityCache) throw new Error('Call loadCityDataset before selecting the city');
    return cityCache;
  }
  return id === 'akimat-area' ? loadAkimatArea() : loadTemplates(templateHeading);
}

export function syntheticFeatures(ds: Dataset): SyntheticFeatures[] {
  return ds.buildings.map((b) => {
    const lv = b.record.dimensions.levels;
    const storeys = lv ?? Math.max(1, Math.round(b.height.render_height_m / (b.type.type === 'public' ? 3.6 : 3.0)));
    const fp = b.footprintAreaM2 ?? ((b.record.dimensions.length_m ?? 10) * (b.record.dimensions.width_m ?? 10));
    return { building_id: b.record.building_id, type: b.type.type, footprint_m2: fp, storeys_for_synthetic: storeys };
  });
}

/** Local-metre bounds of all footprints / placements (camera framing). */
export function datasetBounds(ds: Dataset): { minE: number; maxE: number; minN: number; maxN: number } {
  let minE = Infinity,
    maxE = -Infinity,
    minN = Infinity,
    maxN = -Infinity;
  const add = (p: EN) => {
    minE = Math.min(minE, p.east);
    maxE = Math.max(maxE, p.east);
    minN = Math.min(minN, p.north);
    maxN = Math.max(maxN, p.north);
  };
  for (const b of ds.buildings) {
    if (b.rings) b.rings.forEach((poly) => poly[0].forEach(add));
    else {
      const r = Math.max(b.record.dimensions.length_m ?? 10, b.record.dimensions.width_m ?? 10) / 2;
      add({ east: b.position.east - r, north: b.position.north - r });
      add({ east: b.position.east + r, north: b.position.north + r });
    }
  }
  if (!Number.isFinite(minE)) return { minE: -50, maxE: 50, minN: -50, maxN: 50 };
  return { minE, maxE, minN, maxN };
}
