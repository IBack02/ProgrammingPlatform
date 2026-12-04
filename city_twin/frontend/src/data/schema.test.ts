import { describe, expect, it } from 'vitest';
import Ajv2020 from 'ajv/dist/2020';
import addFormats from 'ajv-formats';
import buildingSchema from '../../schemas/building.schema.json';
import resourceSchema from '../../schemas/resource.schema.json';
import { loadAkimatArea, loadTemplates } from './repository';
import { syntheticBaseline } from '../state/useResources';

// Contract test: what the app publishes conforms to the coordinator's JSON Schemas (one record each).
const ajv = new Ajv2020({ allErrors: true, strict: false });
addFormats(ajv);
const vBuilding = ajv.compile(buildingSchema);
const vResource = ajv.compile(resourceSchema);

describe('JSON Schema conformance', () => {
  it('every normalized building record (OSM candidates + verified + templates)', () => {
    const all = [...loadAkimatArea().buildings, ...loadTemplates(0).buildings].map((b) => b.record);
    const bad = all.filter((r) => !vBuilding(r)).map((r) => ({ id: r.building_id, errors: vBuilding.errors }));
    expect(bad).toEqual([]);
    expect(all.length).toBe(38);
  });
  it('every synthetic resource record', () => {
    const recs = syntheticBaseline();
    expect(recs.length).toBeGreaterThan(400);
    const bad = recs.filter((r) => !vResource(r));
    expect(bad).toEqual([]);
  });
});
