import * as THREE from 'three';
import { publicAssetUrl } from '../config/assets';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import type { LocalProjection } from '../domain/geo';
import type { Landmark } from '../data/landmarks';
import type { ModelStatus } from './buildingLayer';

/** Monuments are independent of buildings and never receive resource records. */
export class LandmarkLayer {
  readonly root = new THREE.Group();
  private disposed = false;
  constructor(landmarks: Landmark[], projection: LocalProjection, statuses: Map<string, ModelStatus>, onChange: () => void) {
    this.root.name = 'landmarks';
    const loader = new GLTFLoader();
    for (const landmark of landmarks) {
      const group = new THREE.Group();
      group.userData.landmark_id = landmark.landmark_id;
      const p = projection.toLocal(landmark.anchor);
      group.position.set(p.east, landmark.anchor.altitude_m, -p.north);
      // A location pin denotes missing architecture; it is not a building proxy.
      const pin = new THREE.Mesh(new THREE.ConeGeometry(2, 7, 12), new THREE.MeshBasicMaterial({ color: '#b384ff' }));
      pin.position.y = 4; pin.rotation.z = Math.PI;
      group.add(pin);
      this.root.add(group);
      if (!landmark.model) continue;
      statuses.set(landmark.landmark_id, { state: 'loading' });
      void (async () => {
        try {
          const res = await fetch(publicAssetUrl(landmark.model!.manifest_path));
          if (!res.ok) throw new Error(`manifest HTTP ${res.status}`);
          const manifest = await res.json();
          if (manifest.units !== 'm' || manifest.basis !== 'east-up-south') throw new Error('Invalid model units/basis');
          if (manifest.asset_id !== landmark.landmark_id) throw new Error('Model ID does not match landmark');
          const gltf = await loader.loadAsync(publicAssetUrl(landmark.model!.asset_path));
          if (this.disposed) {
            this.disposeObject(gltf.scene); return;
          }
          const box = new THREE.Box3().setFromObject(gltf.scene);
          const size = { east: box.max.x - box.min.x, north: box.max.z - box.min.z, up: box.max.y - box.min.y };
          if (Math.abs(box.min.y) > 0.01) throw new Error('Model base is not at ground level');
          for (const axis of ['east', 'north', 'up'] as const) {
            if (!Number.isFinite(size[axis]) || !Number.isFinite(manifest.size_m?.[axis]) || Math.abs(size[axis] - manifest.size_m[axis]) > 0.05) throw new Error('Model dimensions do not match manifest');
          }
          group.remove(pin); pin.geometry.dispose(); pin.material.dispose();
          let triangles = 0;
          gltf.scene.traverse((o) => {
            const m = o as THREE.Mesh;
            if (m.isMesh) triangles += (m.geometry.index?.count ?? m.geometry.attributes.position.count) / 3;
          });
          group.add(gltf.scene); // GLB already (E,U,-N), metres; no extra rotation.
          statuses.set(landmark.landmark_id, { state: 'ok', size, minUp: box.min.y, triangles });
        } catch (error) {
          if (this.disposed) return;
          statuses.set(landmark.landmark_id, { state: 'failed', reason: (error as Error).message });
        }
        onChange();
      })();
    }
  }
  private disposeObject(object: THREE.Object3D) {
    object.traverse((o) => {
      const m = o as THREE.Mesh;
      m.geometry?.dispose();
      for (const mat of Array.isArray(m.material) ? m.material : m.material ? [m.material] : []) mat.dispose();
    });
  }
  dispose() { this.disposed = true; } // Parent BuildingLayer disposes attached GPU assets.
}
