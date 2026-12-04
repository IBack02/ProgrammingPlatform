import * as THREE from 'three';
import type { SceneBuilding } from '../data/repository';

interface Band {
  id: string;
  start: number;
  count: number;
  bounds: THREE.Box3;
  visible: boolean;
  color: string | null;
}

export interface BatchMesh extends THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial> {
  userData: { cityBands: Band[] };
}

/** One draw call per spatial cell, instead of two draw calls for every building. */
export function makeCityBatch(
  buildings: SceneBuilding[],
  extrude: (polys: NonNullable<SceneBuilding['rings']>, height: number) => THREE.BufferGeometry,
): BatchMesh | null {
  const chunks: { positions: Float32Array; normals: Float32Array }[] = [];
  const bands: Band[] = [];
  let total = 0;
  for (const building of buildings) {
    if (!building.rings) continue;
    const geometry = extrude(building.rings, building.height.render_height_m);
    geometry.computeBoundingBox();
    const p = geometry.getAttribute('position');
    const n = geometry.getAttribute('normal');
    // ExtrudeGeometry is non-indexed: each consecutive triple is one triangle.
    chunks.push({ positions: p.array as Float32Array, normals: n.array as Float32Array });
    bands.push({ id: building.record.building_id, start: total, count: p.count, bounds: geometry.boundingBox!.clone(), visible: true, color: null });
    total += p.count;
    geometry.dispose();
  }
  if (!total) return null;
  const positions = new Float32Array(total * 3);
  const normals = new Float32Array(total * 3);
  let offset = 0;
  for (const chunk of chunks) {
    positions.set(chunk.positions, offset);
    normals.set(chunk.normals, offset);
    offset += chunk.positions.length;
  }
  const colors = new Float32Array(total * 4);
  colors.fill(1);
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geometry.setAttribute('normal', new THREE.BufferAttribute(normals, 3));
  geometry.setAttribute('color', new THREE.BufferAttribute(colors, 4).setUsage(THREE.DynamicDrawUsage));
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  // Alpha-test completely removes filtered buildings from both colour and depth.
  const material = new THREE.MeshStandardMaterial({ color: 'white', vertexColors: true, roughness: 0.85, metalness: 0, alphaTest: 0.5 });
  const mesh = new THREE.Mesh(geometry, material) as BatchMesh;
  mesh.userData.cityBands = bands;
  mesh.name = 'city-cell';
  mesh.castShadow = false;
  mesh.receiveShadow = false;

  const inverse = new THREE.Matrix4();
  const ray = new THREE.Ray();
  const a = new THREE.Vector3(), b = new THREE.Vector3(), c = new THREE.Vector3();
  const point = new THREE.Vector3();
  // Test cheap building bounds before triangles. Do not scan a whole city mesh
  // triangle-by-triangle on every hover, and never pick filtered buildings.
  mesh.raycast = function (raycaster, hits) {
    inverse.copy(this.matrixWorld).invert();
    ray.copy(raycaster.ray).applyMatrix4(inverse);
    for (const band of bands) {
      if (!band.visible || !ray.intersectsBox(band.bounds)) continue;
      for (let vertex = band.start; vertex < band.start + band.count; vertex += 3) {
        a.fromArray(positions, vertex * 3);
        b.fromArray(positions, (vertex + 1) * 3);
        c.fromArray(positions, (vertex + 2) * 3);
        if (!ray.intersectTriangle(a, b, c, true, point)) continue;
        const world = point.clone().applyMatrix4(this.matrixWorld);
        const distance = world.distanceTo(raycaster.ray.origin);
        if (distance < raycaster.near || distance > raycaster.far) continue;
        hits.push({ distance, point: world, object: this, faceIndex: vertex / 3 });
      }
    }
  };
  return mesh;
}

const scratchColor = new THREE.Color();

export function updateCityBatch(mesh: BatchMesh, state: { colors: Map<string, string>; visible: ReadonlySet<string> }) {
  const attribute = mesh.geometry.getAttribute('color') as THREE.BufferAttribute;
  const array = attribute.array as Float32Array;
  let changed = false;
  for (const band of mesh.userData.cityBands) {
    const visible = state.visible.has(band.id);
    const color = state.colors.get(band.id) ?? '#9aa3ad';
    if (band.color === color && band.visible === visible) continue;
    scratchColor.set(color);
    for (let vertex = band.start; vertex < band.start + band.count; vertex++) {
      array[vertex * 4] = scratchColor.r;
      array[vertex * 4 + 1] = scratchColor.g;
      array[vertex * 4 + 2] = scratchColor.b;
      array[vertex * 4 + 3] = visible ? 1 : 0;
    }
    band.color = color;
    band.visible = visible;
    changed = true;
  }
  if (changed) attribute.needsUpdate = true;
}

export function batchBuildingId(hit: THREE.Intersection): string | null {
  const bands = (hit.object as BatchMesh).userData.cityBands;
  if (!bands || hit.faceIndex == null) return null;
  const vertex = hit.faceIndex * 3;
  let lo = 0, hi = bands.length - 1;
  while (lo <= hi) {
    const mid = (lo + hi) >>> 1;
    const band = bands[mid];
    if (vertex < band.start) hi = mid - 1;
    else if (vertex >= band.start + band.count) lo = mid + 1;
    else return band.id;
  }
  return null;
}
