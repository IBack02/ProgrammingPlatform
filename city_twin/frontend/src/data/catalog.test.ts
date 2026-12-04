import { describe, expect, it } from 'vitest';
import raw from './osm/akimat-area.overpass.json';
import { adaptOverpass, stitchRings, type OverpassResponse } from './osmAdapter';
import { loadAkimatArea, loadTemplates, AKIMAT_ID } from './repository';
import { resolveHeight, resolveType } from '../domain/height';
import { validateBuilding } from '../domain/validateBuildings';
import type { BuildingRecord } from '../domain/types';

const opt = { accessedAt: '2026-12-04', snapshot: '2026-12-04T19:10:50Z' };

describe('OSM adapter', () => {
  const res = adaptOverpass(raw as unknown as OverpassResponse, opt);
  it('normalizes all 33 buildings and 28 roads of the snapshot', () => {
    expect(res.buildings).toHaveLength(33);
    expect(res.roads).toHaveLength(28);
    expect(res.dropped).toEqual([]);
    expect(res.buildings.every((b) => validateBuilding(b).length === 0)).toBe(true);
  });
  it('keeps the akimat courtyard hole with RFC 7946 winding', () => {
    const ak = res.buildings.find((b) => b.building_id === AKIMAT_ID)!;
    expect(ak.footprint!.type).toBe('Polygon');
    const rings = ak.footprint!.coordinates as [number, number][][];
    expect(rings).toHaveLength(2);
    const signed = (r: [number, number][]) => r.slice(0, -1).reduce((a, p, i) => a + p[0] * r[i + 1][1] - r[i + 1][0] * p[1], 0);
    expect(signed(rings[0])).toBeGreaterThan(0); // outer CCW
    expect(signed(rings[1])).toBeLessThan(0); // hole CW
    expect(ak.building_type).toBe('public'); // amenity=townhall
    expect(ak.record_status).toBe('candidate');
  });
  it('stitches split multipolygon outers', () => {
    const { rings, leftovers } = stitchRings([
      [
        [0, 0],
        [1, 0],
        [1, 1],
      ],
      [
        [0, 0],
        [0, 1],
        [1, 1],
      ],
    ]);
    expect(leftovers).toBe(0);
    expect(rings[0]).toHaveLength(5);
  });
});

describe('repository', () => {
  const ds = loadAkimatArea();
  it('verified akimat wins over the OSM candidate; ids are unique', () => {
    const ak = ds.buildings.filter((b) => b.record.building_id === AKIMAT_ID);
    expect(ak).toHaveLength(1);
    expect(ak[0].record.record_status).toBe('verified');
    expect(new Set(ds.buildings.map((b) => b.record.building_id)).size).toBe(ds.buildings.length);
    expect(ds.buildings).toHaveLength(33);
    expect(ds.rejected).toEqual([]);
  });
  it('heights are never random: same rule → same height; dimensions untouched', () => {
    for (const b of ds.buildings) {
      expect(b.record.dimensions.height_m).toBeNull();
      if (b.height.rule === 'fallback_detached') expect(b.height.render_height_m).toBe(5);
      if (b.height.rule === 'proxy_unknown') {
        expect(b.height.render_height_m).toBe(8);
        expect(b.height.usable_for_volume).toBe(false);
      }
    }
    const ak = ds.buildings.find((b) => b.record.building_id === AKIMAT_ID)!;
    expect(ak.record.dimensions.levels).toBeNull();
    expect(ak.height.rule).toBe('documented_floor_visual_estimate');
    expect(ak.height.render_height_m).toBeCloseTo(21.6, 6);
  });
  it('templates: house 5 m, apartment 17 m, synthetic quality', () => {
    const t = loadTemplates(0);
    const h = t.buildings.find((b) => b.record.building_id === 'demo-house')!;
    const a = t.buildings.find((b) => b.record.building_id === 'demo-apartment-5f')!;
    expect(h.height.render_height_m).toBe(5);
    expect(a.height.render_height_m).toBe(17);
    expect(a.height.quality).toBe('synthetic');
  });
});

describe('height rules (contract)', () => {
  const mk = (patch: Partial<BuildingRecord>, dims: Partial<BuildingRecord['dimensions']> = {}): BuildingRecord => ({
    schema_version: '1.0',
    building_id: 'x',
    name: 'x',
    building_type: 'unknown',
    record_status: 'candidate',
    footprint: null,
    anchor: null,
    heading_deg: 0,
    dimensions: { length_m: null, width_m: null, height_m: null, roof_height_m: null, levels: null, floor_area_m2: null, ...dims },
    dimension_evidence: {},
    geometry_source_ids: [],
    sources: [],
    model: null,
    ...patch,
  });
  const h = (b: BuildingRecord, area: number | null = null) => resolveHeight(b, resolveType(b, { footprintAreaM2: area }));
  it('levels × storey, roof only when known', () => {
    expect(h(mk({ building_type: 'apartments' }, { levels: 5 })).render_height_m).toBe(15);
    expect(h(mk({ building_type: 'apartments' }, { levels: 5, roof_height_m: 2 })).render_height_m).toBe(17);
    expect(h(mk({ building_type: 'public' }, { levels: 3 })).render_height_m).toBeCloseTo(10.8, 9);
  });
  it('fallbacks: detached 5, apartments 15, unknown proxy 8 excluded from volume', () => {
    expect(h(mk({ building_type: 'detached' })).render_height_m).toBe(5);
    const ap = h(mk({ building_type: 'apartments' }));
    expect(ap.render_height_m).toBe(15);
    expect(ap.quality).toBe('estimated');
    const un = h(mk({}), 2000);
    expect(un.render_height_m).toBe(8);
    expect(un.usable_for_volume).toBe(false);
  });
  it('type estimate never overwrites the record', () => {
    const b = mk({}, { levels: 1 });
    const t = resolveType(b, { footprintAreaM2: 150 });
    expect(t).toMatchObject({ type: 'detached', quality: 'estimated' });
    expect(b.building_type).toBe('unknown');
  });
});
