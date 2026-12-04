// LocalSceneAdapter: own three.js renderer + map-like controls. Uses the same BuildingLayer,
// units and catalog as the Google adapter. No imitation of a basemap: neutral ground, metric grid,
// OSM roads (if the dataset has them), north arrow.

import * as THREE from 'three';
import { MapControls } from 'three/examples/jsm/controls/MapControls.js';
import { CSS2DObject, CSS2DRenderer } from 'three/examples/jsm/renderers/CSS2DRenderer.js';
import { BuildingLayer, buildRoadMesh, enToThree } from './buildingLayer';
import type { Dataset } from '../data/repository';
import type { Theme } from '../state/theme';

export interface LocalSceneCallbacks {
  onPick(id: string | null): void;
  onContextLost?(lost: boolean): void;
  onHover?(h: { id: string; x: number; y: number } | null): void;
  onCamera?(info: { headingDeg: number; distance: number }): void;
}

export function webglAvailable(): boolean {
  try {
    const c = document.createElement('canvas');
    return !!(c.getContext('webgl2') || c.getContext('webgl'));
  } catch {
    return false;
  }
}

export class LocalScene {
  private renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera: THREE.PerspectiveCamera;
  private controls: MapControls;
  private layer: BuildingLayer | null = null;
  private roads: THREE.Group | null = null;
  private helpers = new THREE.Group();
  private raf = 0;
  private needsRender = true;
  private ro: ResizeObserver;
  private down: { x: number; y: number } | null = null;
  private ray = new THREE.Raycaster();
  private labelRenderer = new CSS2DRenderer();
  private labels = new THREE.Group();
  frameTimes: number[] = [];

  constructor(
    private container: HTMLElement,
    private cb: LocalSceneCallbacks,
  ) {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.shadowMap.enabled = true;
    this.renderer.shadowMap.type = THREE.PCFShadowMap;
    this.renderer.domElement.className = 'scene-canvas';
    container.appendChild(this.renderer.domElement);
    this.labelRenderer.domElement.className = 'label-layer';
    container.appendChild(this.labelRenderer.domElement);
    this.scene.add(this.labels);

    this.scene.background = new THREE.Color('#eef1f4');
    this.camera = new THREE.PerspectiveCamera(45, 1, 1, 100000);
    this.camera.position.set(-180, 260, 320);

    this.controls = new MapControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true;
    this.controls.dampingFactor = 0.12;
    this.controls.maxPolarAngle = Math.PI * 0.47;
    this.controls.minDistance = 15;
    this.controls.maxDistance = 50000;
    this.controls.zoomToCursor = true;
    this.controls.addEventListener('change', () => {
      this.needsRender = true;
      this.emitCamera();
    });

    const hemi = new THREE.HemisphereLight('#ffffff', '#b7aa92', 1.6);
    const sun = new THREE.DirectionalLight('#ffffff', 2.2);
    // low winter sun from the south-south-west
    sun.position.set(-160, 220, 260);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    const s = 420;
    Object.assign(sun.shadow.camera, { left: -s, right: s, top: s, bottom: -s, near: 10, far: 1200 });
    sun.shadow.bias = -0.0005;
    this.scene.add(hemi, sun);

    const ground = new THREE.Mesh(new THREE.PlaneGeometry(3000, 3000), new THREE.MeshStandardMaterial({ color: '#e6e2d8', roughness: 1 }));
    ground.rotation.x = -Math.PI / 2;
    ground.receiveShadow = true;
    ground.name = 'ground';
    this.helpers.add(ground);
    const grid = new THREE.GridHelper(1000, 20, '#b9b3a6', '#d3cec3'); // 50 m cells
    grid.position.y = 0.01;
    this.helpers.add(grid);
    this.helpers.add(this.makeNorthArrow());
    this.scene.add(this.helpers);

    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(container);
    this.resize();

    const el = this.renderer.domElement;
    el.addEventListener('pointerdown', this.onDown);
    el.addEventListener('pointerup', this.onUp);
    el.addEventListener('pointermove', this.onMove);
    el.addEventListener('pointerleave', this.onLeave);
    el.addEventListener('webglcontextlost', this.onLost);
    el.addEventListener('webglcontextrestored', this.onRestored);
    this.loop();
  }

  private makeNorthArrow(): THREE.Group {
    const g = new THREE.Group();
    const shape = new THREE.Shape([new THREE.Vector2(0, 16), new THREE.Vector2(6, -6), new THREE.Vector2(0, -1), new THREE.Vector2(-6, -6)]);
    const geo = new THREE.ShapeGeometry(shape);
    geo.rotateX(-Math.PI / 2); // shape +y → world -z = north
    const m = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: '#c0392b', side: THREE.DoubleSide }));
    m.position.set(0, 0.1, 0);
    g.add(m);
    g.position.set(-230, 0, -230);
    g.name = 'north-arrow';
    return g;
  }

  private emitCamera() {
    if (!this.cb.onCamera) return;
    const dir = new THREE.Vector3();
    this.camera.getWorldDirection(dir);
    // heading of view direction, clockwise from north (north = -z)
    const heading = ((Math.atan2(dir.x, -dir.z) * 180) / Math.PI + 360) % 360;
    this.cb.onCamera({ headingDeg: heading, distance: this.camera.position.distanceTo(this.controls.target) });
  }

  private resize() {
    const w = this.container.clientWidth || 1;
    const h = this.container.clientHeight || 1;
    this.renderer.setSize(w, h, false);
    this.labelRenderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.needsRender = true;
  }

  private hoverPending: PointerEvent | null = null;
  private hoverRaf = 0;

  private onMove = (e: PointerEvent) => {
    if (e.buttons !== 0) return; // dragging the camera
    this.hoverPending = e;
    if (this.hoverRaf) return;
    this.hoverRaf = requestAnimationFrame(() => {
      this.hoverRaf = 0;
      const ev = this.hoverPending;
      if (!ev || !this.layer || !this.cb.onHover) return;
      const id = this.pickAt(ev.clientX, ev.clientY);
      const rect = this.renderer.domElement.getBoundingClientRect();
      this.cb.onHover(id ? { id, x: ev.clientX - rect.left, y: ev.clientY - rect.top } : null);
    });
  };

  private onLeave = () => this.cb.onHover?.(null);

  private pickAt(clientX: number, clientY: number): string | null {
    if (!this.layer) return null;
    const rect = this.renderer.domElement.getBoundingClientRect();
    const ndc = new THREE.Vector2(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    this.ray.setFromCamera(ndc, this.camera);
    const hits = this.ray.intersectObjects(this.layer.pickables(), true).filter((h) => (h.object as THREE.Mesh).isMesh);
    return hits.length ? BuildingLayer.idOfHit(hits[0]) : null;
  }

  private onLost = (e: Event) => {
    e.preventDefault(); // allow restoration
    this.cb.onContextLost?.(true);
  };

  private onRestored = () => {
    this.needsRender = true;
    this.cb.onContextLost?.(false);
  };

  private onDown = (e: PointerEvent) => {
    this.down = { x: e.clientX, y: e.clientY };
  };

  private onUp = (e: PointerEvent) => {
    if (!this.down || e.button !== 0) return;
    const moved = Math.hypot(e.clientX - this.down.x, e.clientY - this.down.y);
    this.down = null;
    if (moved > 5 || !this.layer) return;
    this.cb.onPick(this.pickAt(e.clientX, e.clientY));
  };

  private loop = () => {
    this.raf = requestAnimationFrame(this.loop);
    const changed = this.controls.update();
    if (this.needsRender || changed) {
      const t0 = performance.now();
      this.renderer.render(this.scene, this.camera);
      const dt = performance.now() - t0;
      this.labelRenderer.render(this.scene, this.camera);
      this.frameTimes.push(dt);
      if (this.frameTimes.length > 120) this.frameTimes.shift();
      this.needsRender = false;
    }
  };

  setContent(layer: BuildingLayer, ds: Dataset, roadColor?: Parameters<typeof buildRoadMesh>[1]) {
    if (this.layer) this.scene.remove(this.layer.root);
    this.layer = layer;
    this.scene.add(layer.root);
    this.renderer.shadowMap.enabled = ds.buildings.length < 500;
    const ground = this.helpers.getObjectByName('ground') as THREE.Mesh | undefined;
    if (ground) ground.scale.setScalar(ds.id === 'city' ? 20 : 1);
    this.setRoads(ds, roadColor);
    this.needsRender = true;
  }

  /** Few HTML labels: named public buildings and named streets (once per name). */
  setLabels(ds: Dataset, names: Map<string, string>) {
    for (const c of [...this.labels.children]) {
      this.labels.remove(c);
      (c as CSS2DObject).element?.remove();
    }
    let labelCount = 0;
    for (const b of ds.buildings) {
      const text = names.get(b.record.building_id);
      if (!text || labelCount >= 35) continue;
      labelCount++;
      const el = document.createElement('div');
      el.className = 'scene-label building';
      el.textContent = text;
      const o = new CSS2DObject(el);
      o.position.copy(enToThree(b.position, b.height.render_height_m + 4));
      this.labels.add(o);
    }
    const best = new Map<string, { len: number; mid: { east: number; north: number } }>();
    for (const r of ds.roads) {
      if (!r.name) continue;
      let len = 0;
      for (let i = 0; i < r.points.length - 1; i++) len += Math.hypot(r.points[i + 1].east - r.points[i].east, r.points[i + 1].north - r.points[i].north);
      const mid = r.points[Math.floor(r.points.length / 2)];
      const prev = best.get(r.name);
      if (!prev || prev.len < len) best.set(r.name, { len, mid });
    }
    for (const [name, v] of best) {
      if (v.len < 60 || labelCount >= 65) continue;
      labelCount++;
      const el = document.createElement('div');
      el.className = 'scene-label road';
      el.textContent = name;
      const o = new CSS2DObject(el);
      o.position.copy(enToThree(v.mid, 1));
      this.labels.add(o);
    }
    this.needsRender = true;
  }

  setRoads(ds: Dataset, roadColor?: Parameters<typeof buildRoadMesh>[1]) {
    if (this.roads) {
      this.scene.remove(this.roads);
      this.roads.traverse((o) => {
        const m = o as THREE.Mesh;
        m.geometry?.dispose();
        (m.material as THREE.Material | undefined)?.dispose?.();
      });
    }
    this.roads = buildRoadMesh(ds.roads, roadColor);
    this.scene.add(this.roads);
    this.needsRender = true;
  }

  requestRender() {
    this.needsRender = true;
  }

  setTheme(theme: Theme) {
    const dark = theme === 'dark';
    this.scene.background = new THREE.Color(dark ? '#101c2a' : '#eef1f4');
    const ground = this.helpers.getObjectByName('ground') as THREE.Mesh<THREE.PlaneGeometry, THREE.MeshStandardMaterial>;
    ground.material.color.set(dark ? '#17283b' : '#e6e2d8');
    this.helpers.traverse((o) => {
      if (o instanceof THREE.GridHelper) {
        for (const mat of Array.isArray(o.material) ? o.material : [o.material]) {
          mat.color.set(dark ? '#8199b5' : '#ffffff'); mat.opacity = dark ? 0.3 : 1; mat.transparent = dark;
        }
      }
    });
    this.requestRender();
  }

  /** Diagnostics: CPU time of renderer.render() for recent frames + scene stats. */
  perfStats() {
    const f = [...this.frameTimes].sort((a, b) => a - b);
    const q = (p: number) => (f.length ? f[Math.min(f.length - 1, Math.floor(p * f.length))] : null);
    return {
      frames: f.length,
      renderCpuMsMedian: q(0.5),
      renderCpuMsP95: q(0.95),
      drawCalls: this.renderer.info.render.calls,
      triangles: this.renderer.info.render.triangles,
      geometries: this.renderer.info.memory.geometries,
    };
  }

  /** Diagnostics without rAF (works in a hidden tab): N orbit frames rendered synchronously, gl.finish() each. */
  benchmarkSync(frames = 120): { frames: number; msPerFrame: number; fpsUpperBound: number } {
    const gl = this.renderer.getContext();
    const t0 = performance.now();
    for (let i = 0; i < frames; i++) {
      this.setView({ headingDeg: (i * 3) % 360 });
      this.renderer.render(this.scene, this.camera);
      gl.finish();
    }
    const ms = (performance.now() - t0) / frames;
    this.needsRender = true;
    return { frames, msPerFrame: Math.round(ms * 100) / 100, fpsUpperBound: Math.round(1000 / ms) };
  }

  /** Diagnostics: render N frames while orbiting, return wall-clock fps. */
  async benchmark(frames = 120): Promise<{ frames: number; ms: number; fps: number }> {
    const t0 = performance.now();
    for (let i = 0; i < frames; i++) {
      this.setView({ headingDeg: (i * 3) % 360 });
      await new Promise((r) => requestAnimationFrame(() => r(null)));
    }
    const ms = performance.now() - t0;
    return { frames, ms: Math.round(ms), fps: Math.round((frames / ms) * 1000 * 10) / 10 };
  }

  /** View presets. heading: clockwise from north; tilt: 0 = top-down. */
  fitBounds(bounds: { minE: number; maxE: number; minN: number; maxN: number }, height: number) {
    const width = Math.max(40, bounds.maxE - bounds.minE);
    const depth = Math.max(40, bounds.maxN - bounds.minN);
    const radius = Math.hypot(width, depth, height) / 2;
    const halfAngle = Math.atan(Math.tan(this.camera.fov * Math.PI / 360) * Math.min(1, this.camera.aspect));
    this.setView({ target: new THREE.Vector3((bounds.minE + bounds.maxE) / 2, height / 2, -(bounds.minN + bounds.maxN) / 2),
      distance: Math.min(49000, radius / Math.sin(halfAngle) * 1.12), headingDeg: 0, tiltDeg: 48 });
  }

  setView(opts: { target?: THREE.Vector3; distance?: number; headingDeg?: number; tiltDeg?: number }) {
    const target = opts.target ?? this.controls.target.clone();
    const cur = this.camera.position.clone().sub(this.controls.target);
    const distance = opts.distance ?? cur.length();
    const curTilt = (Math.acos(Math.min(1, Math.max(-1, cur.y / cur.length()))) * 180) / Math.PI;
    const curHeading = ((Math.atan2(-cur.x, cur.z) * 180) / Math.PI + 360) % 360;
    const tilt = ((opts.tiltDeg ?? curTilt) * Math.PI) / 180;
    const heading = ((opts.headingDeg ?? curHeading) * Math.PI) / 180;
    // camera sits opposite to the view heading
    const offset = new THREE.Vector3(-Math.sin(heading) * Math.sin(tilt), Math.cos(tilt), Math.cos(heading) * Math.sin(tilt)).multiplyScalar(distance);
    if (tilt < 1e-3) offset.set(0, distance, 0.001);
    this.controls.target.copy(target);
    this.camera.position.copy(target).add(offset);
    this.camera.lookAt(target);
    this.controls.update();
    this.needsRender = true;
    this.emitCamera();
  }

  zoom(factor: number) {
    const off = this.camera.position.clone().sub(this.controls.target).multiplyScalar(factor);
    const len = Math.min(this.controls.maxDistance, Math.max(this.controls.minDistance, off.length()));
    off.setLength(len);
    this.camera.position.copy(this.controls.target).add(off);
    this.controls.update();
    this.needsRender = true;
  }

  dispose() {
    cancelAnimationFrame(this.raf);
    cancelAnimationFrame(this.hoverRaf);
    this.ro.disconnect();
    const el = this.renderer.domElement;
    el.removeEventListener('pointerdown', this.onDown);
    el.removeEventListener('pointerup', this.onUp);
    el.removeEventListener('pointermove', this.onMove);
    el.removeEventListener('pointerleave', this.onLeave);
    el.removeEventListener('webglcontextlost', this.onLost);
    el.removeEventListener('webglcontextrestored', this.onRestored);
    this.controls.dispose();
    if (this.layer) this.scene.remove(this.layer.root);
    this.scene.traverse((o) => {
      const m = o as THREE.Mesh;
      m.geometry?.dispose();
      const mat = m.material as THREE.Material | THREE.Material[] | undefined;
      if (Array.isArray(mat)) mat.forEach((x) => x.dispose());
      else mat?.dispose?.();
    });
    this.renderer.dispose();
    el.remove();
    this.labelRenderer.domElement.remove();
  }
}
