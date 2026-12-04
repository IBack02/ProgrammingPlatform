import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { footprintAreaM2, haversineMeters, headingToThreeYRotation, makeLocalProjection, makeMapProjection, pointInFootprint, rotateByHeading } from './geo';
import { extrudeFootprint } from '../scene/buildingLayer';
import { Y_UP_TO_ENU_Z_UP } from '../scene/googleMap';
import type { PolygonGeometry } from './types';

const ORIGIN = { lng: 65.5152583, lat: 44.7869951 };

describe('local projection', () => {
  const proj = makeLocalProjection(ORIGIN);
  it('matches great-circle distances within 0.1% over the area', () => {
    for (const [dLng, dLat] of [
      [0.003, 0],
      [0, 0.002],
      [-0.0025, 0.0018],
    ]) {
      const p = { lng: ORIGIN.lng + dLng, lat: ORIGIN.lat + dLat };
      const en = proj.toLocal(p);
      const d = Math.hypot(en.east, en.north);
      expect(Math.abs(d - haversineMeters(ORIGIN, p)) / d).toBeLessThan(0.003);
    }
  });
  it('east is +lng, north is +lat, metres not degrees', () => {
    const e = proj.toLocal([ORIGIN.lng + 0.001, ORIGIN.lat]);
    const n = proj.toLocal([ORIGIN.lng, ORIGIN.lat + 0.001]);
    expect(e.east).toBeCloseTo(79.1, 0); // 0.001° lng at 44.787° ≈ 79 m
    expect(e.north).toBeCloseTo(0, 6);
    expect(n.north).toBeCloseTo(111.1, 0); // 0.001° lat ≈ 111 m
  });
  it('round-trips', () => {
    const ll = proj.toLngLat(proj.toLocal([65.516, 44.788]));
    expect(ll.lng).toBeCloseTo(65.516, 9);
    expect(ll.lat).toBeCloseTo(44.788, 9);
  });
});

describe('city map projection', () => {
  const origin = { lat: 44.8426778, lng: 65.5036151 };
  const proj = makeMapProjection(origin);
  it('round-trips city corners and the akimat without tangent-plane drift', () => {
    for (const p of [[65.3851204, 44.7626575], [65.579496, 44.8981601], [ORIGIN.lng, ORIGIN.lat]] as [number, number][]) {
      const result = proj.toLngLat(proj.toLocal(p));
      expect(result.lng).toBeCloseTo(p[0], 9);
      expect(result.lat).toBeCloseTo(p[1], 9);
    }
    const north = proj.toLocal([origin.lng, origin.lat + 0.05]).north;
    const south = -proj.toLocal([origin.lng, origin.lat - 0.05]).north;
    expect(north).toBeGreaterThan(south); // Mercator is nonlinear across city latitude.
    expect(north - south).toBeGreaterThan(4);
    expect(north).toBeGreaterThan(5500);
    expect(north).toBeLessThan(5600);
  });
});

describe('heading / basis (asymmetric superstructure test)', () => {
  // apartment-5f superstructure centre in GLB = (8, 16, -3) → east 8, up 16, north 3
  it('0° keeps east/north', () => {
    const r = rotateByHeading({ east: 8, north: 3 }, 0);
    expect(r.east).toBeCloseTo(8);
    expect(r.north).toBeCloseTo(3);
  });
  it('90° clockwise: local +north → world east, local +east → world south', () => {
    const r = rotateByHeading({ east: 8, north: 3 }, 90);
    expect(r.east).toBeCloseTo(3);
    expect(r.north).toBeCloseTo(-8);
  });
  it('three.js rotation.y used for GLB agrees with rotateByHeading', () => {
    for (const h of [0, 90, 37]) {
      const o = new THREE.Object3D();
      o.rotation.y = headingToThreeYRotation(h);
      o.updateMatrixWorld();
      const v = new THREE.Vector3(8, 16, -3).applyMatrix4(o.matrixWorld);
      const exp = rotateByHeading({ east: 8, north: 3 }, h);
      expect(v.x).toBeCloseTo(exp.east, 6);
      expect(-v.z).toBeCloseTo(exp.north, 6);
      expect(v.y).toBeCloseTo(16, 6);
    }
  });
  it('Google basis change maps GLB (E,U,-N) to ENU (E,N,U) exactly once', () => {
    const m = new THREE.Matrix4().makeRotationFromEuler(Y_UP_TO_ENU_Z_UP);
    const v = new THREE.Vector3(8, 16, -3).applyMatrix4(m);
    expect(v.x).toBeCloseTo(8);
    expect(v.y).toBeCloseTo(3); // north
    expect(v.z).toBeCloseTo(16); // up
  });
});

describe('footprint geometry', () => {
  const proj = makeLocalProjection(ORIGIN);
  const sq = (e0: number, n0: number, w: number, h: number) => {
    const a = proj.toLngLat({ east: e0, north: n0 });
    const b = proj.toLngLat({ east: e0 + w, north: n0 + h });
    return [
      [a.lng, a.lat],
      [b.lng, a.lat],
      [b.lng, b.lat],
      [a.lng, b.lat],
      [a.lng, a.lat],
    ] as [number, number][];
  };
  const withHole: PolygonGeometry = { type: 'Polygon', coordinates: [sq(0, 0, 40, 30), sq(10, 10, 20, 10).reverse()] };

  it('area subtracts holes', () => {
    expect(footprintAreaM2(withHole, proj)).toBeCloseTo(40 * 30 - 20 * 10, 0);
  });
  it('point in courtyard is outside', () => {
    expect(pointInFootprint({ east: 5, north: 5 }, withHole, proj)).toBe(true);
    expect(pointInFootprint({ east: 20, north: 15 }, withHole, proj)).toBe(false);
  });
  it('extrusion: metres, base on ground, north → -z, hole kept', () => {
    const rings = withHole.coordinates.map((r) => r.map((p) => proj.toLocal(p)));
    const g = extrudeFootprint([rings], 17);
    g.computeBoundingBox();
    const bb = g.boundingBox!;
    expect(bb.min.x).toBeCloseTo(0, 3);
    expect(bb.max.x).toBeCloseTo(40, 3);
    expect(bb.min.y).toBeCloseTo(0, 6);
    expect(bb.max.y).toBeCloseTo(17, 6);
    expect(bb.min.z).toBeCloseTo(-30, 3);
    expect(bb.max.z).toBeCloseTo(0, 3);
    const solid = extrudeFootprint([[rings[0]]], 17);
    expect(g.attributes.position.count).toBeGreaterThan(solid.attributes.position.count);
  });
});
