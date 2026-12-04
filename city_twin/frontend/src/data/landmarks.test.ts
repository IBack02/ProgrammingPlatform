import { describe, expect, it, vi } from 'vitest';
import fs from 'node:fs';
import { LANDMARKS, LANDMARK_BUILDING_IDS } from './landmarks';
import { AKIMAT_ORIGIN, loadCityDataset, loadDataset, syntheticFeatures } from './repository';
import { haversineMeters } from '../domain/geo';

describe('independent landmarks', () => {
  it('keeps city and regional monuments distinct, with independent position sources', () => {
    expect(new Set(LANDMARKS.map((m) => m.landmark_id)).size).toBe(LANDMARKS.length);
    const regional = LANDMARKS.find((m) => m.scope === 'regional')!;
    expect(haversineMeters(regional.anchor, AKIMAT_ORIGIN)).toBeGreaterThan(100000);
    for (const m of LANDMARKS) {
      expect(m.sources.length).toBeGreaterThan(0);
      expect(Number.isFinite(m.anchor.lat) && Number.isFinite(m.anchor.lng)).toBe(true);
      if (m.scope === 'city') expect(haversineMeters(m.anchor, AKIMAT_ORIGIN)).toBeLessThan(15000);
    }
    expect(loadDataset('regional').buildings).toEqual([]);
    expect(syntheticFeatures(loadDataset('regional'))).toEqual([]);
  });
  it('binds GLBs to landmark IDs, metric basis, and checked ground pivots', () => {
    const modeled = LANDMARKS.filter((m) => m.model);
    expect(modeled.length).toBe(3);
    for (const m of modeled) {
      const manifest = JSON.parse(fs.readFileSync(new URL('../../public'+m.model!.manifest_path, import.meta.url), 'utf8'));
      expect(manifest.asset_id).toBe(m.landmark_id);
      expect(manifest.building_id).toBeNull();
      expect(manifest.basis).toBe('east-up-south');
      expect(manifest.units).toBe('m');
      expect(Math.abs(manifest.verification.min_glb_y_m)).toBeLessThan(0.01);
      expect(manifest.verification.lint_clean).toBe(true);
    }
  });
  it('excludes Syr-Ana from city building resources and duplicate geometry', async () => {
    const text = fs.readFileSync(new URL('../../public/data/city.catalog.json', import.meta.url), 'utf8');
    vi.stubGlobal('fetch', async () => new Response(text, { headers: { 'content-type': 'application/json' } }));
    try {
      const city = await loadCityDataset();
      expect(LANDMARK_BUILDING_IDS.has('osm-way-398650676')).toBe(true);
      expect(city.buildings.some((b) => b.record.building_id === 'osm-way-398650676')).toBe(false);
      expect(syntheticFeatures(city).some((b) => b.building_id === 'osm-way-398650676')).toBe(false);
      expect(city.rejected).toEqual([]);
      expect(city.buildings.length).toBe(35925);
    } finally { vi.unstubAllGlobals(); }
  });
});
