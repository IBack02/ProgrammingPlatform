// Scene content shared by the local scene and the Google WebGL overlay.
// Basis: three.js Y-up with x = east, y = up, z = -north (identical to the Forma GLB export),
// so GLB assets are added with scale 1 and NO extra rotation. The Google adapter applies the
// single basis change Y-up → Z-up (ENU) on its root group.

import * as THREE from 'three';
import { publicAssetUrl } from '../config/assets';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import type { Dataset, RoadLocal, SceneBuilding } from '../data/repository';
import { headingToThreeYRotation, rotateByHeading, type EN } from '../domain/geo';
import type { ModelManifest } from '../domain/types';
import { makeCityBatch, updateCityBatch, batchBuildingId, type BatchMesh } from './cityBatch';
import { LANDMARKS } from '../data/landmarks';
import { LandmarkLayer } from './landmarkLayer';

export const enToThree = (p: EN, up = 0) => new THREE.Vector3(p.east, up, -p.north);

export type ModelStatus =
  | { state: 'none' }
  | { state: 'loading' }
  | { state: 'ok'; size: { east: number; north: number; up: number }; minUp: number; triangles: number }
  | { state: 'failed'; reason: string };

interface Item {
  id: string;
  group: THREE.Group;
  body: THREE.Object3D;
  material: THREE.MeshStandardMaterial;
  edges: THREE.LineSegments | null;
  kind: 'extrusion' | 'rect-proxy' | 'glb';
}

const GHOST_COLOR = new THREE.Color('#d9dde2');
const SELECT_EMISSIVE = new THREE.Color('#ffffff');

function shapeFromRings(rings: EN[][]): THREE.Shape {
  const shape = new THREE.Shape(rings[0].slice(0, -1).map((p) => new THREE.Vector2(p.east, p.north)));
  for (const hole of rings.slice(1)) shape.holes.push(new THREE.Path(hole.slice(0, -1).map((p) => new THREE.Vector2(p.east, p.north))));
  return shape;
}

/** Extrude footprint (ENU) and convert to Y-up three basis (E, U, -N). Holes are preserved. */
export function extrudeFootprint(polys: EN[][][], height: number): THREE.BufferGeometry {
  const shapes = polys.map(shapeFromRings);
  const g = new THREE.ExtrudeGeometry(shapes, { depth: height, bevelEnabled: false, curveSegments: 1 });
  g.rotateX(-Math.PI / 2); // (E, N, U) → (E, U, -N)
  g.computeVertexNormals();
  return g;
}

/** Rectangle proxy from length (local north) × width (local east), rotated by heading, at position. */
export function rectProxyRing(b: SceneBuilding): EN[] {
  const L = b.record.dimensions.length_m ?? 10;
  const W = b.record.dimensions.width_m ?? 10;
  const corners: EN[] = [
    { east: -W / 2, north: -L / 2 },
    { east: W / 2, north: -L / 2 },
    { east: W / 2, north: L / 2 },
    { east: -W / 2, north: L / 2 },
  ];
  const ring = corners.map((c) => {
    const r = rotateByHeading(c, b.heading_deg);
    return { east: r.east + b.position.east, north: r.north + b.position.north };
  });
  return [...ring, ring[0]];
}

function countTriangles(obj: THREE.Object3D): number {
  let n = 0;
  obj.traverse((o) => {
    const m = o as THREE.Mesh;
    if (m.isMesh && m.geometry) {
      const g = m.geometry;
      n += (g.index ? g.index.count : g.attributes.position.count) / 3;
    }
  });
  return n;
}

export class BuildingLayer {
  readonly root = new THREE.Group();
  private items = new Map<string, Item>();
  private disposed = false;
  readonly modelStatus = new Map<string, ModelStatus>();
  private loader = new GLTFLoader();
  private cityBatches: BatchMesh[] = [];
  progress: { built: number; total: number } | null = null;
  private visibleIds: ReadonlySet<string> = new Set();
  private landmarks: LandmarkLayer;


  constructor(
    private ds: Dataset,
    private onChange: () => void,
  ) {
    this.root.name = `buildings:${ds.id}`;
    this.landmarks = new LandmarkLayer(ds.synthetic ? [] : LANDMARKS.filter((m) => (ds.id === 'regional') === (m.scope === 'regional')),
      ds.projection, this.modelStatus, onChange);
    this.root.add(this.landmarks.root);
    if (ds.buildings.length > 500) {
      const modeled = ds.buildings.filter((b) => b.record.model);
      for (const b of modeled) this.addProxy(b);
      this.progress = { built: modeled.length, total: ds.buildings.length };
      // Yield between spatial cells, so the city does not freeze the UI while
      // thousands of polygons are triangulated. Each cell is frustum-culled.
      void Promise.resolve().then(() => this.buildCity());
    } else {
      for (const b of ds.buildings) this.addProxy(b);
    }
    for (const b of ds.buildings) if (b.record.model) void this.loadModel(b);
    if (ds.synthetic) this.addHeadingTestMarker();
  }

  private async buildCity() {
    const cells = new Map<string, SceneBuilding[]>();
    for (const building of this.ds.buildings) {
      if (building.record.model) continue;
      const key = `${Math.floor(building.position.east / 750)},${Math.floor(building.position.north / 750)}`;
      const cell = cells.get(key) ?? [];
      cell.push(building);
      cells.set(key, cell);
    }
    // Show the central cells first; preserve all other data, not an arbitrary cap.
    const ordered = [...cells.values()].sort((a, b) =>
      Math.hypot(a[0].position.east, a[0].position.north) - Math.hypot(b[0].position.east, b[0].position.north));
    for (const cell of ordered) {
      if (this.disposed) return;
      const batch = makeCityBatch(cell, extrudeFootprint);
      if (batch) {
        this.cityBatches.push(batch);
        this.root.add(batch);
      }
      if (this.progress) this.progress = { ...this.progress, built: this.progress.built + cell.length };
      this.onChange();
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    }
  }

  private makeMaterial(): THREE.MeshStandardMaterial {
    return new THREE.MeshStandardMaterial({ color: '#cfd6de', roughness: 0.85, metalness: 0.0, flatShading: true });
  }

  private addProxy(b: SceneBuilding) {
    let polys = b.rings;
    let kind: Item['kind'] = 'extrusion';
    if (!polys) {
      if (b.record.dimensions.length_m === null || b.record.dimensions.width_m === null) return;
      polys = [[rectProxyRing(b)]];
      kind = 'rect-proxy';
    }
    const geom = extrudeFootprint(polys, b.height.render_height_m);
    const material = this.makeMaterial();
    const mesh = new THREE.Mesh(geom, material);
    mesh.castShadow = true;
    mesh.receiveShadow = true;
    const edges = new THREE.LineSegments(
      new THREE.EdgesGeometry(geom, 20),
      new THREE.LineBasicMaterial({ color: '#2b3440', transparent: true, opacity: 0.35 }),
    );
    const group = new THREE.Group();
    group.add(mesh, edges);
    group.userData.building_id = b.record.building_id;
    mesh.userData.building_id = b.record.building_id;
    this.root.add(group);
    this.items.set(b.record.building_id, { id: b.record.building_id, group, body: mesh, material, edges, kind });
  }

  /** Detailed GLB replaces the proxy of the same id (never both). */
  private async loadModel(b: SceneBuilding) {
    const id = b.record.building_id;
    const model = b.record.model!;
    this.modelStatus.set(id, { state: 'loading' });
    try {
      const manifestRes = await fetch(publicAssetUrl(model.manifest_path));
      if (!manifestRes.ok) throw new Error(`manifest HTTP ${manifestRes.status}`);
      const manifest = (await manifestRes.json()) as ModelManifest;
      if (manifest.units !== 'm') throw new Error(`manifest units ${manifest.units}`);
      if (manifest.basis !== 'east-up-south') throw new Error(`manifest basis ${manifest.basis}`);
      if (manifest.building_id !== id && !(b.record.record_status === 'synthetic' && manifest.building_id === null)) {
        throw new Error('manifest building_id does not match the building');
      }
      const gltf = await this.loader.loadAsync(publicAssetUrl(model.asset_path));
      if (this.disposed) return;
      const scene = gltf.scene;
      const box = new THREE.Box3().setFromObject(scene);
      const size = { east: box.max.x - box.min.x, north: box.max.z - box.min.z, up: box.max.y - box.min.y };
      const tol = 0.05;
      if (Math.abs(box.min.y) > 0.01) throw new Error(`pivot not on ground: min up = ${box.min.y.toFixed(3)} m`);
      if (
        Math.abs(size.east - manifest.size_m.east) > tol ||
        Math.abs(size.north - manifest.size_m.north) > tol ||
        Math.abs(size.up - manifest.size_m.up) > tol
      )
        throw new Error(`bbox ${size.east.toFixed(2)}×${size.north.toFixed(2)}×${size.up.toFixed(2)} ≠ manifest`);
      const prev = this.items.get(id);
      const material = prev?.material ?? this.makeMaterial();
      scene.traverse((o) => {
        const m = o as THREE.Mesh;
        if (m.isMesh) {
          (Array.isArray(m.material) ? m.material : [m.material]).forEach((mm) => mm.dispose());
          m.material = material;
          m.castShadow = true;
          m.receiveShadow = true;
          m.userData.building_id = id;
        }
      });
      const group = new THREE.Group();
      group.userData.building_id = id;
      // GLB is already (east, up, -north) in metres: position + heading only, scale 1.
      scene.position.copy(enToThree(b.position));
      scene.rotation.y = headingToThreeYRotation(b.heading_deg);
      group.add(scene);
      if (prev) {
        this.root.remove(prev.group);
        prev.body instanceof THREE.Mesh && prev.body.geometry.dispose();
        prev.edges?.geometry.dispose();
        (prev.edges?.material as THREE.Material | undefined)?.dispose();
      }
      this.root.add(group);
      this.items.set(id, { id, group, body: scene, material, edges: null, kind: 'glb' });
      this.modelStatus.set(id, { state: 'ok', size, minUp: box.min.y, triangles: countTriangles(scene) });
    } catch (e) {
      this.modelStatus.set(id, { state: 'failed', reason: (e as Error).message });
    }
    this.onChange();
  }

  /** Red pin at the EXPECTED superstructure centre of the apartment template, computed independently via rotateByHeading. */
  private addHeadingTestMarker() {
    const apt = this.ds.buildings.find((b) => b.record.building_id === 'demo-apartment-5f');
    if (!apt) return;
    // superstructure centre in GLB (8, 16, -3) → local east 8, north 3, up 16
    const local = rotateByHeading({ east: 8, north: 3 }, apt.heading_deg);
    const pos = enToThree({ east: apt.position.east + local.east, north: apt.position.north + local.north }, 17.6);
    const m = new THREE.Mesh(new THREE.SphereGeometry(0.6, 16, 12), new THREE.MeshBasicMaterial({ color: '#e0245e' }));
    m.position.copy(pos);
    m.name = 'heading-test-marker';

    this.root.add(m);
  }

  private pin: THREE.Group | null = null;

  /** Blue pin above the selected building: selection stays visible without hiding the metric colour. */
  private placePin(id: string | null) {
    if (!this.pin) {
      const g = new THREE.Group();
      const mat = new THREE.MeshBasicMaterial({ color: '#0a49d1' });
      const cone = new THREE.Mesh(new THREE.ConeGeometry(2.2, 6, 20), mat);
      cone.rotation.x = Math.PI; // tip down
      cone.position.y = 3;
      const stem = new THREE.Mesh(new THREE.CylinderGeometry(0.35, 0.35, 6, 8), mat);
      stem.position.y = 9;
      g.add(cone, stem);
      g.name = 'selection-pin';
      this.pin = g;
      this.root.add(g);
    }
    const b = id ? this.ds.buildings.find((x) => x.record.building_id === id) : null;
    this.pin.visible = !!b;
    if (b) {
      const top = b.height.render_height_m + 1.5;
      this.pin.position.copy(enToThree(b.position, top));
      const s = Math.max(1, Math.min(3, b.height.render_height_m / 8));
      this.pin.scale.setScalar(s);
    }
  }

  kindOf(id: string): Item['kind'] | null {
    return this.items.get(id)?.kind ?? (this.cityBatches.some((m) => m.userData.cityBands.some((b) => b.id === id)) ? 'extrusion' : null);
  }

  update(state: { colors: Map<string, string>; visible: ReadonlySet<string>; selected: string | null }) {
    this.visibleIds = state.visible;
    for (const batch of this.cityBatches) updateCityBatch(batch, state);
    for (const it of this.items.values()) {
      const vis = state.visible.has(it.id);
      const m = it.material;
      if (vis) {
        m.color.set(state.colors.get(it.id) ?? '#9aa3ad');
        m.transparent = false;
        m.opacity = 1;
        m.depthWrite = true;
      } else {
        m.color.copy(GHOST_COLOR);
        m.transparent = true;
        m.opacity = 0.22;
        m.depthWrite = false;
      }
      const sel = state.selected === it.id;
      m.emissive.copy(sel ? SELECT_EMISSIVE : new THREE.Color(0, 0, 0));
      m.emissiveIntensity = sel ? 0.1 : 0;
      m.needsUpdate = true;
      if (it.edges) {
        const em = it.edges.material as THREE.LineBasicMaterial;
        em.color.set(sel ? '#0a49d1' : '#2b3440');
        em.opacity = vis ? (sel ? 0.95 : 0.35) : 0.08;
      }
      it.group.userData.pickable = vis;
    }
    this.placePin(state.selected && state.visible.has(state.selected) ? state.selected : null);
  }

  pickables(): THREE.Object3D[] {
    return [...this.items.values()].filter((i) => i.group.userData.pickable !== false).map((i) => i.group as THREE.Object3D).concat(this.cityBatches, [this.landmarks.root]);
  }

  isPickable(id: string): boolean { return this.visibleIds.has(id); }

  static idOfHit(hit: THREE.Intersection): string | null {
    return batchBuildingId(hit) ?? BuildingLayer.idOf(hit.object);
  }

  static idOf(obj: THREE.Object3D | null): string | null {
    let o: THREE.Object3D | null = obj;
    while (o) {
      if (typeof o.userData.building_id === 'string') return o.userData.building_id;
      if (typeof o.userData.landmark_id === 'string') return o.userData.landmark_id;
      o = o.parent;
    }
    return null;
  }

  dispose() {
    this.disposed = true;
    this.landmarks.dispose();
    this.root.traverse((o) => {
      const m = o as THREE.Mesh;
      if (m.geometry) m.geometry.dispose();
      const mat = m.material as THREE.Material | THREE.Material[] | undefined;
      if (Array.isArray(mat)) mat.forEach((x) => x.dispose());
      else mat?.dispose();
    });

    this.root.clear();
    this.items.clear();
  }
}

const ROAD_WIDTH: Record<string, number> = { primary: 14, secondary: 11, tertiary: 9, residential: 6, service: 3.5 };

/** Flat road ribbons (local scene context only; Google has its own basemap roads). */
export function buildRoadMesh(roads: RoadLocal[], colorFor?: (road: RoadLocal) => string | null): THREE.Group {
  const group = new THREE.Group();
  group.name = 'roads';
  for (const r of roads) {
    const w = ROAD_WIDTH[r.highway] ?? 4;
    const pos: number[] = [];
    for (let i = 0; i < r.points.length - 1; i++) {
      const a = r.points[i];
      const b = r.points[i + 1];
      const dx = b.east - a.east;
      const dy = b.north - a.north;
      const len = Math.hypot(dx, dy) || 1;
      const nx = (-dy / len) * (w / 2);
      const ny = (dx / len) * (w / 2);
      const quad = [
        [a.east + nx, a.north + ny],
        [a.east - nx, a.north - ny],
        [b.east - nx, b.north - ny],
        [b.east + nx, b.north + ny],
      ];
      const tri = [0, 1, 2, 0, 2, 3];
      for (const k of tri) pos.push(quad[k][0], 0, -quad[k][1]);
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
    g.computeVertexNormals();
    const col = colorFor?.(r) ?? (r.highway === 'primary' ? '#b9bec6' : '#c9cdd3');
    const mat = new THREE.MeshBasicMaterial({ color: col, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -1 });
    const mesh = new THREE.Mesh(g, mat);
    mesh.position.y = r.highway === 'primary' ? 0.06 : r.highway === 'service' ? 0.02 : 0.04;
    mesh.userData.road_id = r.road_id;
    group.add(mesh);
  }
  return group;
}
