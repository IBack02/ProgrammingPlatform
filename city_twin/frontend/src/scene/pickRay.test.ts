import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { rayFromMvp } from './pickRay';

/** MVP of a tilted map-like camera in a Z-up ENU frame (as the overlay transformer gives it). */
function mapLikeMvp(tiltDeg: number, dist = 300) {
  const cam = new THREE.PerspectiveCamera(30, 1.6, 1, 5000);
  const t = (tiltDeg * Math.PI) / 180;
  cam.up.set(0, 0, 1);
  cam.position.set(0, -dist * Math.sin(t), dist * Math.cos(t)); // looking north, down
  cam.lookAt(0, 0, 0);
  cam.updateMatrixWorld(true);
  return new THREE.Matrix4().multiplyMatrices(cam.projectionMatrix, cam.matrixWorldInverse);
}

function ndcOf(mvp: THREE.Matrix4, p: THREE.Vector3) {
  const v = p.clone().applyMatrix4(mvp);
  return { x: v.x, y: v.y };
}

function groundHit(r: THREE.Ray) {
  const s = -r.origin.z / r.direction.z;
  return r.origin.clone().addScaledVector(r.direction, s);
}

describe('rayFromMvp (Google overlay picking)', () => {
  it('passes through a roof point and points down', () => {
    const mvp = mapLikeMvp(55);
    const roof = new THREE.Vector3(5, 10, 21.6);
    const n = ndcOf(mvp, roof);
    const ray = new THREE.Ray();
    expect(rayFromMvp(mvp, n.x, n.y, ray)).toBe(true);
    expect(ray.direction.z).toBeLessThan(0);
    expect(ray.distanceToPoint(roof)).toBeLessThan(1e-6 * 300 + 1e-3);
  });

  it('shows why the ground point is wrong for roofs: offset ≈ h·tan(tilt)', () => {
    const mvp = mapLikeMvp(55, 2000); // far camera: rays nearly parallel
    const roof = new THREE.Vector3(0, 0, 21.6);
    const n = ndcOf(mvp, roof);
    const ray = new THREE.Ray();
    rayFromMvp(mvp, n.x, n.y, ray);
    const g = groundHit(ray);
    const expected = 21.6 * Math.tan((55 * Math.PI) / 180); // ≈ 30.8 m behind (north)
    expect(g.y).toBeGreaterThan(expected * 0.95);
    expect(g.y).toBeLessThan(expected * 1.05);
  });

  it('keeps the direction for a flipped depth convention', () => {
    const flip = new THREE.Matrix4().makeScale(1, 1, -1);
    const mvp = flip.multiply(mapLikeMvp(40));
    const ray = new THREE.Ray();
    expect(rayFromMvp(mvp, 0, 0, ray)).toBe(true);
    expect(ray.direction.z).toBeLessThan(0);
    const g = groundHit(ray);
    expect(Math.hypot(g.x, g.y)).toBeLessThan(1e-6 * 300 + 1e-3); // centre pixel hits the look-at point
  });

  it('rejects a singular matrix', () => {
    const ray = new THREE.Ray();
    expect(rayFromMvp(new THREE.Matrix4().makeScale(0, 0, 0), 0, 0, ray)).toBe(false);
  });
});
