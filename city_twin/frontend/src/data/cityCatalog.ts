import type { BuildingRecord } from '../domain/types';
import { publicAssetUrl } from '../config/assets';

export interface CityRoad {
  road_id: string; highway: string; name: string | null; coordinates: [number, number][];
}
export interface CityCatalog {
  buildings: BuildingRecord[]; roads: CityRoad[]; snapshot: string; notes: string[];
}
interface CityManifest {
  format: 'city-chunks-v1'; snapshot: string; notes: string[];
  building_count: number; road_count: number;
  chunks: { url: string; building_count: number; road_count: number }[];
}

async function json(url: string): Promise<unknown> {
  const response = await fetch(publicAssetUrl(url));
  if (!response.ok || !response.headers.get('content-type')?.includes('json')) {
    throw new Error('Городской каталог пока недоступен');
  }
  return response.json();
}

/** Development keeps the original snapshot; deployment can use lossless smaller parts. */
export async function readCityCatalog(): Promise<CityCatalog> {
  const raw = await json('/data/city.catalog.json') as CityCatalog & Partial<CityManifest>;
  if (raw.format !== 'city-chunks-v1') {
    if (!Array.isArray(raw.buildings) || !Array.isArray(raw.roads)) throw new Error('Неверный формат городского каталога');
    return raw;
  }
  if (!Array.isArray(raw.chunks) || !raw.chunks.length) throw new Error('Неверный список частей городского каталога');
  const parts = await Promise.all(raw.chunks.map(async (part) => {
    if (!/^\/data\/city-parts\/part-\d+\.json$/.test(part.url)) throw new Error('Неверный путь части городского каталога');
    const payload = await json(part.url) as CityCatalog;
    if (!Array.isArray(payload.buildings) || !Array.isArray(payload.roads) ||
        payload.buildings.length !== part.building_count || payload.roads.length !== part.road_count) {
      throw new Error('Неполная часть городского каталога');
    }
    return payload;
  }));
  const buildings = parts.flatMap((part) => part.buildings);
  const roads = parts.flatMap((part) => part.roads);
  if (buildings.length !== raw.building_count || roads.length !== raw.road_count) throw new Error('Неполный городской каталог');
  return { buildings, roads, snapshot: raw.snapshot, notes: raw.notes };
}
