// Reproducible preparation of starter records; never guesses real dimensions.
import { readFile, writeFile, mkdir } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const root = fileURLToPath(new URL('../', import.meta.url));
const readJson = async relative => JSON.parse(await readFile(path.join(root, relative), 'utf8'));
const save = async (relative, value) => {
  await mkdir(path.dirname(path.join(root, relative)), { recursive: true });
  await writeFile(path.join(root, relative), JSON.stringify(value, null, 2) + '\n', 'utf8');
};
const dimensionKeys = ['length_m', 'width_m', 'height_m', 'roof_height_m', 'levels', 'floor_area_m2'];
const emptyDimensions = () => Object.fromEntries(dimensionKeys.map(k => [k, null]));

const demos = [
  { id: 'demo-house', name: 'Учебный частный дом', type: 'detached', asset: 'house', dims: { length_m: 6, width_m: 8, height_m: 5, roof_height_m: 2, levels: 1 } },
  { id: 'demo-apartment-5f', name: 'Учебный пятиэтажный объём', type: 'apartments', asset: 'apartment-5f', dims: { length_m: 12, width_m: 30, height_m: 17, levels: 5 } },
  { id: 'demo-house-hip', name: 'Дом с шатровой крышей · шаблон', type: 'detached', asset: 'house-hip', dims: { length_m: 10, width_m: 10, height_m: 6.2, roof_height_m: 3, levels: 1 } },
  { id: 'demo-apartment-9f-l', name: 'Г-образная девятиэтажка · шаблон', type: 'apartments', asset: 'apartment-9f-l', dims: { length_m: 20, width_m: 36, height_m: 29.5, levels: 9 } },
  { id: 'demo-commercial-hall', name: 'Торговый зал · шаблон', type: 'commercial', asset: 'commercial-hall', dims: { length_m: 18, width_m: 32, height_m: 7, levels: 1 } }
].map(demo => ({
  schema_version: '1.0', building_id: demo.id, name: demo.name, building_type: demo.type,
  record_status: 'synthetic', footprint: null, anchor: null, heading_deg: 0,
  dimensions: { ...emptyDimensions(), ...demo.dims },
  dimension_evidence: Object.fromEntries(Object.keys(demo.dims).map(key => [key, {
    quality: 'synthetic', source_ids: [], method: 'Synthetic template; not an observation of Kyzylorda. See models/examples/' + demo.asset + '.manifest.json'
  }])),
  geometry_source_ids: [], sources: [],
  model: { asset_path: '/models/' + demo.asset + '.glb', manifest_path: '/models/' + demo.asset + '.manifest.json', lod: 'proxy' }
}));
await save('data/examples/buildings.json', demos);

const research = await readJson('data/research/landmark-candidates.json');
const akimat = research.candidates.find(c => c.research_id === 'regional-akimat');
if (!akimat?.footprint || !akimat.coordinates_wgs84) throw new Error('No sourced akimat footprint; do not invent one.');

// Signed area after translating origin avoids unnecessary cancellation.
const area = ring => {
  const [ox, oy] = ring[0];
  return ring.slice(0, -1).reduce((sum, p, i) => {
    const q = ring[i + 1];
    return sum + (p[0] - ox) * (q[1] - oy) - (q[0] - ox) * (p[1] - oy);
  }, 0) / 2;
};
const rings = akimat.footprint.coordinates.map((ring, index) => {
  if (ring.length < 4 || ring[0].some((value, i) => value !== ring.at(-1)[i])) throw new Error('Open or short ring');
  if (!area(ring)) throw new Error('Degenerate ring');
  const shouldReverse = index === 0 ? area(ring) < 0 : area(ring) > 0;
  return shouldReverse ? [...ring].reverse() : ring;
});

// Keep the accepted optional model when regenerating starter records. Its mesh
// does not turn the illustrative extrusion height into a measured dimension.
const modelStem = 'osm-relation-6745419';
const acceptedManifest = await readJson(`models/buildings/${modelStem}.manifest.json`).catch(error => {
  if (error.code === 'ENOENT') return null;
  throw error;
});
let acceptedModel = null;
if (acceptedManifest) {
  if (acceptedManifest.building_id !== modelStem || acceptedManifest.units !== 'm' || acceptedManifest.basis !== 'east-up-south') {
    throw new Error('Accepted akimat model has an incompatible manifest');
  }
  await readFile(path.join(root, `models/buildings/${modelStem}.glb`));
  acceptedModel = {
    asset_path: `/models/${modelStem}.glb`,
    manifest_path: `/models/${modelStem}.manifest.json`,
    lod: 'simplified'
  };
}

await save('data/verified/buildings.json', [{
  schema_version: '1.0', building_id: 'osm-relation-6745419', name: akimat.name_ru,
  building_type: 'public', record_status: 'verified',
  footprint: { type: 'Polygon', coordinates: rings },
  anchor: { lng: akimat.coordinates_wgs84.longitude, lat: akimat.coordinates_wgs84.latitude, altitude_m: 0 },
  heading_deg: 0, dimensions: emptyDimensions(), dimension_evidence: {},
  geometry_source_ids: ['osm-relation-6745419'],
  sources: [
    { source_id: 'osm-relation-6745419', url: 'https://www.openstreetmap.org/relation/6745419', title: 'OpenStreetMap relation 6745419; version 5; object date 2023-04-12; research snapshot 2026-12-04; bbox-center anchor; survey accuracy unverified', license: 'ODbL-1.0', accessed_at: '2026-12-04' },
    { source_id: 'kase-identity', url: 'https://kase.kz/ru/listing/issuers/KO', title: 'Regional akimat identity and address; no geometry copied', license: 'unknown', accessed_at: '2026-12-04' }
  ], model: acceptedModel
}]);

console.log('Prepared 5 synthetic records and 1 sourced footprint; real height and levels remain null.');
