import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { makeCityBatch, updateCityBatch, batchBuildingId } from './cityBatch';
import { extrudeFootprint } from './buildingLayer';
import { loadAkimatArea } from '../data/repository';

describe('batched city geometry', () => {
  const buildings = loadAkimatArea().buildings.filter((b) => !b.record.model).slice(0, 3);
  it('maps a picked triangle to its own stable building ID', () => {
    const batch = makeCityBatch(buildings, extrudeFootprint)!;
    for (const band of batch.userData.cityBands) {
      const hit: THREE.Intersection = { object: batch, faceIndex: band.start / 3, distance: 1, point: new THREE.Vector3() };
      expect(batchBuildingId(hit)).toBe(band.id);
    }
    expect(batch.userData.cityBands).toHaveLength(3);
    batch.geometry.dispose(); batch.material.dispose();
  });
  it('removes filtered geometry from both picking and the rendered depth', () => {
    const batch = makeCityBatch(buildings, extrudeFootprint)!;
    const id = buildings[0].record.building_id;
    updateCityBatch(batch, { colors: new Map([[id, '#ff0000']]), visible: new Set([id]) });
    const alpha = batch.geometry.getAttribute('color');
    for (const band of batch.userData.cityBands) {
      expect(band.visible).toBe(band.id === id);
      expect(alpha.getW(band.start)).toBe(band.id === id ? 1 : 0);
    }
    const hidden = batch.userData.cityBands.find((b) => b.id !== id)!;
    const center = hidden.bounds.getCenter(new THREE.Vector3());
    const ray = new THREE.Raycaster(new THREE.Vector3(center.x, 1000, center.z), new THREE.Vector3(0, -1, 0));
    expect(ray.intersectObject(batch).some((hit) => batchBuildingId(hit) === hidden.id)).toBe(false);
    expect(batch.material.alphaTest).toBeGreaterThan(0);
    batch.geometry.dispose(); batch.material.dispose();
  });
});
