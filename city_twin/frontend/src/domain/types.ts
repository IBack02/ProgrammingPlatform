// Contract v1 types (docs/DATA_CONTRACT.md, schemas/*.schema.json).
// UI components depend on these types only, never on an external CSV layout.

export type BuildingType = 'detached' | 'apartments' | 'public' | 'commercial' | 'industrial' | 'unknown';
export const BUILDING_TYPES: BuildingType[] = ['detached', 'apartments', 'public', 'commercial', 'industrial', 'unknown'];

export type RecordStatus = 'synthetic' | 'candidate' | 'verified';
export type DimensionQuality = 'measured' | 'documented' | 'estimated' | 'synthetic';

/** GeoJSON position: [longitude, latitude] (WGS84). */
export type Position = [number, number];
export type Ring = Position[];

export interface PolygonGeometry {
  type: 'Polygon';
  coordinates: Ring[];
}
export interface MultiPolygonGeometry {
  type: 'MultiPolygon';
  coordinates: Ring[][];
}
export type FootprintGeometry = PolygonGeometry | MultiPolygonGeometry;

export interface Anchor {
  lng: number;
  lat: number;
  altitude_m: number;
}

export interface Dimensions {
  length_m: number | null;
  width_m: number | null;
  height_m: number | null;
  roof_height_m: number | null;
  levels: number | null;
  floor_area_m2: number | null;
}
export type DimensionKey = keyof Dimensions;

export interface DimensionEvidence {
  quality: DimensionQuality;
  source_ids: string[];
  method: string;
}

export interface SourceRef {
  source_id: string;
  url: string;
  title: string;
  license: string;
  accessed_at: string;
}

export interface ModelRef {
  asset_path: string;
  manifest_path: string;
  lod: 'proxy' | 'simplified' | 'detailed';
}

export interface BuildingRecord {
  schema_version: '1.0';
  building_id: string;
  name: string;
  building_type: BuildingType;
  record_status: RecordStatus;
  footprint: FootprintGeometry | null;
  anchor: Anchor | null;
  heading_deg: number;
  dimensions: Dimensions;
  dimension_evidence: Partial<Record<DimensionKey, DimensionEvidence>>;
  geometry_source_ids: string[];
  sources: SourceRef[];
  model: ModelRef | null;
}

export type Metric = 'electricity' | 'water';
export type Unit = 'kWh' | 'm3';
export type DataKind = 'synthetic' | 'observed' | 'estimated';

export const UNIT_FOR_METRIC: Record<Metric, Unit> = { electricity: 'kWh', water: 'm3' };

export interface ResourceRecord {
  schema_version: '1.0';
  building_id: string;
  metric: Metric;
  period_start: string;
  period_end: string;
  value: number | null;
  unit: Unit;
  data_kind: DataKind;
  source_id: string;
}

/** Model manifest produced by Forma export (models/examples/*.manifest.json). */
export interface ModelManifest {
  schema_version: string;
  asset_id: string;
  building_id: string | null;
  units: 'm';
  basis: 'east-up-south';
  pivot: 'footprint-center-ground';
  size_m: { east: number; north: number; up: number };
  triangle_count: number;
  geometry_quality: string;
}
