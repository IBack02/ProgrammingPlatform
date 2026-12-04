import * as THREE from 'three';

/**
 * Pick ray through a pixel from a combined model-view-projection matrix (as WebGLOverlayView's
 * transformer gives it), in the matrix's model space. Two NDC depths on the same pixel lie on the
 * same line through the eye; the map camera always looks down, so the higher point is nearer to the
 * eye — this keeps the direction right whatever depth convention the projection uses.
 * Returns false when the matrix is singular or the unprojected points are not finite.
 */
export function rayFromMvp(mvp: THREE.Matrix4, ndcX: number, ndcY: number, out: THREE.Ray, upAxis: 'y' | 'z' = 'z'): boolean {
  const inv = mvp.clone().invert();
  const a = new THREE.Vector3(ndcX, ndcY, -1).applyMatrix4(inv);
  const b = new THREE.Vector3(ndcX, ndcY, 0).applyMatrix4(inv);
  if (![a.x, a.y, a.z, b.x, b.y, b.z].every(Number.isFinite) || a.distanceToSquared(b) === 0) return false;
  const [near, far] = a[upAxis] >= b[upAxis] ? [a, b] : [b, a];
  out.origin.copy(near);
  out.direction.copy(far.sub(near).normalize());
  return true;
}
