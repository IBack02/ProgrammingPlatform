// Geographic <-> local metric conversion.
// Local frame: ENU (east, north, up) in metres around an origin on the WGS84 ellipsoid.
// For a few-hundred-metre area the local tangent plane with ellipsoidal radii of curvature
// at the origin is accurate to millimetres, which is far below OSM footprint accuracy.

import type { FootprintGeometry, Position, Ring } from './types';

const WGS84_A = 6378137.0;
const WGS84_F = 1 / 298.257223563;
const WGS84_E2 = WGS84_F * (2 - WGS84_F);
const DEG = Math.PI / 180;

export interface LngLat {
  lng: number;
  lat: number;
}

export interface EN {
  east: number;
  north: number;
}

export interface LocalProjection {
  origin: LngLat;
  /** metres per degree of longitude / latitude at the origin */
  metersPerDegLng: number;
  metersPerDegLat: number;
  toLocal(p: Position | LngLat): EN;
  toLngLat(en: EN): LngLat;
}

export function makeLocalProjection(origin: LngLat): LocalProjection {
  if (!Number.isFinite(origin.lng) || !Number.isFinite(origin.lat) || Math.abs(origin.lat) >= 89) {
    throw new Error(`Invalid projection origin ${JSON.stringify(origin)}`);
  }
  const phi = origin.lat * DEG;
  const s = Math.sin(phi);
  const w = 1 - WGS84_E2 * s * s;
  const N = WGS84_A / Math.sqrt(w); // prime vertical radius
  const M = (WGS84_A * (1 - WGS84_E2)) / (w * Math.sqrt(w)); // meridional radius
  const metersPerDegLng = N * Math.cos(phi) * DEG;
  const metersPerDegLat = M * DEG;
  return {
    origin,
    metersPerDegLng,
    metersPerDegLat,
    toLocal(p) {
      const lng = Array.isArray(p) ? p[0] : p.lng;
      const lat = Array.isArray(p) ? p[1] : p.lat;
      return { east: (lng - origin.lng) * metersPerDegLng, north: (lat - origin.lat) * metersPerDegLat };
    },
    toLngLat(en) {
      return { lng: origin.lng + en.east / metersPerDegLng, lat: origin.lat + en.north / metersPerDegLat };
    },
  };
}

/** Google overlay coordinates: Mercator offsets scaled to metres at the anchor.
 * The linear tangent approximation drifts over kilometres; keep it for ground
 * measurements, and use this projection for city rendering and inverse picking.
 * Reference: https://github.com/googlemaps/js-three/blob/main/src/util.ts
 */
export function makeMapProjection(origin: LngLat): LocalProjection {
  const radius = 6371010;
  const scale = Math.cos(origin.lat * DEG);
  const unit = radius * scale;
  const y0 = Math.log(Math.tan(Math.PI / 4 + origin.lat * DEG / 2));
  return {
    origin,
    metersPerDegLng: unit * DEG,
    metersPerDegLat: radius * DEG,
    toLocal(p) {
      const lng = Array.isArray(p) ? p[0] : p.lng;
      const lat = Array.isArray(p) ? p[1] : p.lat;
      return { east: unit * (lng - origin.lng) * DEG,
        north: unit * (Math.log(Math.tan(Math.PI / 4 + lat * DEG / 2)) - y0) };
    },
    toLngLat(p) {
      return { lng: origin.lng + p.east / unit / DEG,
        lat: (2 * Math.atan(Math.exp(y0 + p.north / unit)) - Math.PI / 2) / DEG };
    },
  };
}

/** Signed area (shoelace) of a closed ring in local metres; >0 means counter-clockwise. */
export function signedAreaEN(ring: EN[]): number {
  let a = 0;
  for (let i = 0; i < ring.length - 1; i++) {
    a += ring[i].east * ring[i + 1].north - ring[i + 1].east * ring[i].north;
  }
  return a / 2;
}

export function polygonsOf(g: FootprintGeometry): Ring[][] {
  return g.type === 'Polygon' ? [g.coordinates] : g.coordinates;
}

/** Footprint area in m² (outer rings minus holes). */
export function footprintAreaM2(g: FootprintGeometry, proj: LocalProjection): number {
  let total = 0;
  for (const poly of polygonsOf(g)) {
    poly.forEach((ring, i) => {
      const a = Math.abs(signedAreaEN(ring.map((p) => proj.toLocal(p))));
      total += i === 0 ? a : -a;
    });
  }
  return total;
}

export function pointInRingEN(pt: EN, ring: EN[]): boolean {
  let inside = false;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const a = ring[i];
    const b = ring[j];
    const intersect =
      a.north > pt.north !== b.north > pt.north &&
      pt.east < ((b.east - a.east) * (pt.north - a.north)) / (b.north - a.north) + a.east;
    if (intersect) inside = !inside;
  }
  return inside;
}

/** Point-in-footprint test honouring holes (a point in a courtyard is outside). */
export function pointInFootprint(pt: EN, g: FootprintGeometry, proj: LocalProjection): boolean {
  for (const poly of polygonsOf(g)) {
    const rings = poly.map((r) => r.map((p) => proj.toLocal(p)));
    if (!pointInRingEN(pt, rings[0])) continue;
    if (rings.slice(1).some((h) => pointInRingEN(pt, h))) continue;
    return true;
  }
  return false;
}

/** Centroid of the bounding box of a footprint (used only as a label/camera hint). */
export function footprintBBoxCenter(g: FootprintGeometry): LngLat {
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity;
  for (const poly of polygonsOf(g)) {
    for (const [x, y] of poly[0]) {
      minX = Math.min(minX, x);
      minY = Math.min(minY, y);
      maxX = Math.max(maxX, x);
      maxY = Math.max(maxY, y);
    }
  }
  return { lng: (minX + maxX) / 2, lat: (minY + maxY) / 2 };
}

/**
 * Rotate a local model vector (east, north) by heading_deg: clockwise from north,
 * i.e. heading_deg says where the model's local +north axis points.
 * 0° keeps east/north; 90° sends local +north to world east and local +east to world south.
 */
export function rotateByHeading(v: EN, headingDeg: number): EN {
  const t = headingDeg * DEG;
  const c = Math.cos(t);
  const s = Math.sin(t);
  return { east: v.east * c + v.north * s, north: -v.east * s + v.north * c };
}

/**
 * Three.js scene here is Y-up with basis (x=east, y=up, z=-north) — the same as Forma GLB export.
 * rotation.y is counter-clockwise seen from above, so a clockwise heading is a negative angle.
 */
export function headingToThreeYRotation(headingDeg: number): number {
  return -headingDeg * DEG;
}

export function haversineMeters(a: LngLat, b: LngLat): number {
  const R = 6371008.8;
  const dLat = (b.lat - a.lat) * DEG;
  const dLng = (b.lng - a.lng) * DEG;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(a.lat * DEG) * Math.cos(b.lat * DEG) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.asin(Math.sqrt(h));
}
