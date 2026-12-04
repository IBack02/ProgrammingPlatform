// GoogleMapAdapter: vector map + WebGLOverlayView sharing the map's GL context and camera.
// One basis change (Y-up scene → ENU Z-up of the coordinate transformer) is applied on the root
// group: rotation.x = +90° maps (E, U, -N) → (E, N, U). No second camera, no re-rotation of GLB.

import * as THREE from 'three';
import { importLibrary, setOptions } from '@googlemaps/js-api-loader';
import { BuildingLayer, buildRoadMesh } from './buildingLayer';
import type { Dataset } from '../data/repository';
import { pointInFootprint } from '../domain/geo';
import { rayFromMvp } from './pickRay';
import type { Theme } from '../state/theme';

export interface GoogleConfig {
  apiKey: string;
  mapId: string;
  theme?: Theme;
}

export type GoogleFailure =
  | { code: 'no_key' }
  | { code: 'no_map_id' }
  | { code: 'load_failed'; detail: string }
  | { code: 'auth_failed' }
  | { code: 'not_vector'; detail: string }
  | { code: 'no_webgl' };

let optionsSet = false;
let authFailed = false;
const authListeners = new Set<() => void>();

declare global {
  interface Window {
    gm_authFailure?: () => void;
  }
}

/** Basis change used by this adapter, exported for tests. */
export const Y_UP_TO_ENU_Z_UP = new THREE.Euler(Math.PI / 2, 0, 0);

export class GoogleMapScene {
  private map: google.maps.Map | null = null;
  private overlay: google.maps.WebGLOverlayView | null = null;
  private renderer: THREE.WebGLRenderer | null = null;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera();
  private root = new THREE.Group();
  private layer: BuildingLayer | null = null;
  private ds: Dataset | null = null;
  private roads: THREE.Group | null = null;
  private listeners: google.maps.MapsEventListener[] = [];
  private disposed = false;
  /** model-view-projection of the anchor from the last onDraw: used to cast pick rays */
  private mvp = new THREE.Matrix4();
  private mvpValid = false;
  private ray = new THREE.Raycaster();
  private hoverRaf = 0;
  private hoverId: string | null = null;
  private onAuth: (() => void) | null = null;

  constructor(
    private container: HTMLElement,
    private cfg: GoogleConfig,
    private cb: {
      onPick(id: string | null): void;
      onFailure(f: GoogleFailure): void;
      onReady(info: { renderingType: string }): void;
      onHover?(h: { id: string; x: number; y: number } | null): void;
      /** map heading in degrees clockwise from north (for the compass button) */
      onHeading?(deg: number): void;
    },
  ) {
    this.root.rotation.copy(Y_UP_TO_ENU_Z_UP);
    this.scene.add(this.root);
    const hemi = new THREE.HemisphereLight('#ffffff', '#a89f8c', 1.7);
    hemi.position.set(0, 0, 1); // scene (not root) is ENU Z-up: sky is +Z
    this.scene.add(hemi);
    const sun = new THREE.DirectionalLight('#ffffff', 1.9);
    sun.position.set(-0.4, -0.6, 1); // ENU: from south-west, high
    this.scene.add(sun);
  }

  private mounting: Promise<void> | null = null;

  async mount(ds: Dataset, layer: BuildingLayer, view: { tilt: number; heading: number; zoom: number }) {
    if (this.mounting) {
      await this.mounting; // dataset switched while the API was loading: reuse the same map
    }
    if (this.disposed) return;
    if (this.map) {
      this.setContent(ds, layer);
      return;
    }
    this.mounting = this.mountOnce(ds, layer, view);
    await this.mounting;
  }

  private async mountOnce(ds: Dataset, layer: BuildingLayer, view: { tilt: number; heading: number; zoom: number; center?: { lat: number; lng: number } }) {
    if (!this.cfg.apiKey) return this.cb.onFailure({ code: 'no_key' });
    if (!this.cfg.mapId) return this.cb.onFailure({ code: 'no_map_id' });
    window.gm_authFailure = () => {
      authFailed = true;
      authListeners.forEach((f) => f());
    };
    const onAuth = () => this.cb.onFailure({ code: 'auth_failed' });
    this.onAuth = onAuth;
    authListeners.add(onAuth);
    if (authFailed) return onAuth();
    try {
      if (!optionsSet) {
        setOptions({ key: this.cfg.apiKey, v: 'weekly', language: 'ru', region: 'KZ', mapIds: [this.cfg.mapId] });
        optionsSet = true;
      }
      const { Map } = await importLibrary('maps');
      if (this.disposed) return;
      this.map = new Map(this.container, {
        center: view.center ?? { lat: ds.origin.lat, lng: ds.origin.lng },
        colorScheme: this.cfg.theme === 'dark' ? 'DARK' : 'LIGHT',
        zoom: view.zoom,
        isFractionalZoomEnabled: true, // otherwise the start zoom is rounded (16.95 → 17)
        tilt: view.tilt,
        heading: view.heading,
        mapId: this.cfg.mapId,
        disableDefaultUI: false,
        clickableIcons: false,
        gestureHandling: 'greedy',
        mapTypeControl: false,
        streetViewControl: false,
        fullscreenControl: false,
        renderingType: google.maps.RenderingType.VECTOR,
      });
      this.listeners.push(
        this.map.addListener('renderingtype_changed', () => {
          const rt = this.map?.getRenderingType();
          if (rt === google.maps.RenderingType.RASTER) {
            this.cb.onFailure({ code: 'not_vector', detail: 'Map ID renders as RASTER; WebGL overlay needs a vector Map ID' });
          } else if (rt === google.maps.RenderingType.VECTOR) {
            this.cb.onReady({ renderingType: 'VECTOR' });
          }
        }),
      );
      this.listeners.push(this.map.addListener('click', (e: google.maps.MapMouseEvent) => this.pick(e)));
      this.listeners.push(this.map.addListener('mousemove', (e: google.maps.MapMouseEvent) => this.hover(e)));
      this.listeners.push(this.map.addListener('mouseout', () => this.setHover(null, 0, 0)));
      this.listeners.push(this.map.addListener('heading_changed', () => this.cb.onHeading?.(this.map?.getHeading() ?? 0)));
      this.cb.onHeading?.(view.heading);
      this.setContent(ds, layer);
      this.installOverlay();
    } catch (e) {
      this.cb.onFailure({ code: 'load_failed', detail: (e as Error).message });
    }
  }

  private installOverlay() {
    const overlay = new google.maps.WebGLOverlayView();
    overlay.onAdd = () => {};
    overlay.onContextRestored = ({ gl }) => {
      this.renderer = new THREE.WebGLRenderer({ canvas: gl.canvas, context: gl, ...gl.getContextAttributes() });
      this.renderer.autoClear = false;
    };
    overlay.onContextLost = () => {
      this.renderer?.dispose();
      this.renderer = null;
    };
    overlay.onDraw = ({ transformer }) => {
      if (!this.renderer || !this.ds) return;
      const o = this.ds.origin;
      const m = transformer.fromLatLngAltitude({ lat: o.lat, lng: o.lng, altitude: 0 });
      this.mvp.fromArray(m);
      this.mvpValid = true;
      this.camera.projectionMatrix.copy(this.mvp);
      this.renderer.render(this.scene, this.camera);
      this.renderer.resetState(); // give the GL state back to the map
    };
    overlay.onRemove = () => {
      this.renderer?.dispose();
      this.renderer = null;
    };
    overlay.setMap(this.map);
    this.overlay = overlay;
  }

  setContent(ds: Dataset, layer: BuildingLayer) {
    if (this.layer) this.root.remove(this.layer.root);
    this.ds = ds;
    this.layer = layer;
    this.root.add(layer.root);
    this.requestRender();
  }

  requestRender() {
    this.overlay?.requestRedraw();
  }

  /** Transport layer only (Google draws its own basemap roads otherwise). */
  setRoads(ds: Dataset, colorFor: ((r: Dataset['roads'][number]) => string | null) | null) {
    if (this.roads) {
      this.root.remove(this.roads);
      this.roads.traverse((o) => {
        const m = o as THREE.Mesh;
        m.geometry?.dispose();
        (m.material as THREE.Material | undefined)?.dispose?.();
      });
      this.roads = null;
    }
    if (colorFor) {
      this.roads = buildRoadMesh(ds.roads, colorFor);
      this.roads.position.y = 0.3; // slightly above the basemap
      this.root.add(this.roads);
    }
    this.requestRender();
  }

  /**
   * Ray through a screen pixel in scene space (anchor ENU, metres, Z up), from the last drawn camera.
   * Google reports clicks on the ground plane; with tilt a roof click lands h·tan(tilt) behind the
   * building (≈31 m for the akimat at 55°), so picking must hit our meshes, not the ground point.
   */
  private rayAt(clientX: number, clientY: number): boolean {
    if (!this.mvpValid) return false;
    const rect = this.container.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    const x = ((clientX - rect.left) / rect.width) * 2 - 1;
    const y = -((clientY - rect.top) / rect.height) * 2 + 1;
    return rayFromMvp(this.mvp, x, y, this.ray.ray, 'z');
  }

  /** First of our buildings under a screen pixel (3D hit, courtyards are holes), or null. */
  pickAt(clientX: number, clientY: number): string | null | undefined {
    if (!this.layer || !this.rayAt(clientX, clientY)) return undefined;
    this.scene.updateMatrixWorld();
    const hits = this.ray.intersectObjects(this.layer.pickables(), true).filter((h) => (h.object as THREE.Mesh).isMesh);
    return hits.length ? BuildingLayer.idOfHit(hits[0]) : null;
  }

  private hover(e: google.maps.MapMouseEvent) {
    const ev = e.domEvent as MouseEvent | undefined;
    if (!ev || typeof ev.clientX !== 'number' || this.hoverRaf) return;
    const { clientX, clientY } = ev;
    this.hoverRaf = requestAnimationFrame(() => {
      this.hoverRaf = 0;
      const id = this.pickAt(clientX, clientY) ?? null;
      const rect = this.container.getBoundingClientRect();
      this.setHover(id, clientX - rect.left, clientY - rect.top);
    });
  }

  private setHover(id: string | null, x: number, y: number) {
    if (id !== this.hoverId) {
      this.hoverId = id;
      this.map?.setOptions({ draggableCursor: id ? 'pointer' : null });
    }
    this.cb.onHover?.(id ? { id, x, y } : null);
  }

  private pick(e: google.maps.MapMouseEvent) {
    const ev = e.domEvent as MouseEvent | undefined;
    if (ev && typeof ev.clientX === 'number') {
      const id = this.pickAt(ev.clientX, ev.clientY);
      if (id !== undefined) return this.cb.onPick(id);
    }
    // fallback before the first frame: 2D footprint test at the ground point (holes respected)
    if (!e.latLng || !this.ds) return;
    const p = this.ds.projection.toLocal({ lng: e.latLng.lng(), lat: e.latLng.lat() });
    for (const b of this.ds.buildings) {
      if (!this.layer?.isPickable(b.record.building_id)) continue;
      if (b.record.footprint && pointInFootprint(p, b.record.footprint, this.ds.projection)) return this.cb.onPick(b.record.building_id);
      if (!b.record.footprint) {
        const r = Math.max(b.record.dimensions.length_m ?? 0, b.record.dimensions.width_m ?? 0) / 2;
        if (Math.hypot(p.east - b.position.east, p.north - b.position.north) <= r) return this.cb.onPick(b.record.building_id);
      }
    }
    this.cb.onPick(null);
  }

  setView(v: { tilt?: number; heading?: number; zoom?: number; center?: { lat: number; lng: number } }) {
    if (!this.map) return;
    this.map.moveCamera({ ...v });
  }

  getView() {
    return { tilt: this.map?.getTilt() ?? 0, heading: this.map?.getHeading() ?? 0, zoom: this.map?.getZoom() ?? 17,
      center: this.map?.getCenter()?.toJSON() };
  }

  dispose() {
    this.disposed = true;
    if (this.onAuth) authListeners.delete(this.onAuth);
    if (this.hoverRaf) cancelAnimationFrame(this.hoverRaf);
    this.listeners.forEach((l) => l.remove());
    this.listeners = [];
    if (this.layer) this.root.remove(this.layer.root);
    this.overlay?.setMap(null);
    this.overlay = null;
    this.renderer?.dispose();
    this.renderer = null;
    this.map = null;
    this.container.innerHTML = '';
  }
}
