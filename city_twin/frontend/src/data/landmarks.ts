import type { LngLat } from '../domain/geo';
import type { SourceRef } from '../domain/types';
import catalog from '../../data/research/landmarks/landmarks.json';

export interface Landmark {
  landmark_id: string;
  name: string;
  anchor: LngLat & { altitude_m: number };
  scope: 'city' | 'regional';
  category: 'monument' | 'memorial';
  sources: SourceRef[];
  note: string;
  model?: { asset_path: string; manifest_path: string };
}

export const LANDMARKS = catalog as Landmark[];
/** A monument already tagged as an OSM building must not be counted twice. */
export const LANDMARK_BUILDING_IDS = new Set(LANDMARKS.flatMap((m) => m.sources.filter((s) => /^osm-(way|relation)-/.test(s.source_id)).map((s) => s.source_id)));
