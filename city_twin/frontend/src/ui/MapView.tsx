import { useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { datasetBounds, type Dataset } from '../data/repository';
import { BuildingLayer, type ModelStatus } from '../scene/buildingLayer';
import { LocalScene, webglAvailable } from '../scene/localScene';
import { GoogleMapScene, type GoogleFailure } from '../scene/googleMap';
import type { AppEnv } from '../config/env';
import type { Dict } from '../i18n';
import { PlanFallback } from './PlanFallback';
import type { Theme } from '../state/theme';
import { LANDMARKS } from '../data/landmarks';

export interface MapViewProps {
  theme: Theme;
  dataset: Dataset;
  mode: 'google' | 'local';
  env: AppEnv;
  colors: Map<string, string>;
  visible: ReadonlySet<string>;
  selected: string | null;
  /** transport layer colours by road_id; null = layer off */
  roadColors: Map<string, string> | null;
  focus: { id: string; n: number } | null;
  /** hover text: name + value of the active metric */
  describe(id: string): { title: string; line: string } | null;
  t: Dict;
  onPick(id: string | null): void;
  onGoogleFailure(f: GoogleFailure): void;
  onGoogleReady(): void;
  onModelStatus(s: Map<string, ModelStatus>): void;
}

type Engine = { kind: 'local'; scene: LocalScene } | { kind: 'google'; scene: GoogleMapScene };

const HAS_WEBGL = typeof document !== 'undefined' ? webglAvailable() : false;

/**
 * With Google's test DEMO_MAP_ID the basemap draws its own 3D buildings from zoom 17 on, after our
 * overlay, and they cut into our volumes. Below 17 only flat footprints are drawn, so our default and
 * "focus" views stay just under it. With an own Map ID (3D buildings off in its style) no cap is needed.
 */
const DEMO_MAP_ID_MAX_CLEAN_ZOOM = 16.95;

export function MapView(p: MapViewProps) {
  const host = useRef<HTMLDivElement>(null);
  const engine = useRef<Engine | null>(null);
  const layer = useRef<BuildingLayer | null>(null);
  const savedGoogleView = useRef<{ dataset: string; view: ReturnType<GoogleMapScene['getView']> } | null>(null);
  const latest = useRef(p);
  latest.current = p;
  const [engineVersion, setEngineVersion] = useState(0);
  const [camInfo, setCamInfo] = useState<{ headingDeg: number; distance: number } | null>(null);
  const [contextLost, setContextLost] = useState(false);
  const [hover, setHover] = useState<{ id: string; x: number; y: number } | null>(null);
  const [buildProgress, setBuildProgress] = useState<{ built: number; total: number } | null>(null);

  const applyState = () => {
    const l = layer.current;
    if (!l) return;
    l.update({ colors: latest.current.colors, visible: latest.current.visible, selected: latest.current.selected });
    const e = engine.current;
    e?.scene.requestRender();
  };

  // engine lifecycle
  useEffect(() => {
    if (!HAS_WEBGL || !host.current) return;
    const el = document.createElement('div');
    el.className = 'engine-host';
    host.current.appendChild(el);
    let e: Engine;
    if (p.mode === 'local') {
      e = {
        kind: 'local',
        scene: new LocalScene(el, {
          onPick: (id) => latest.current.onPick(id),
          onCamera: (c) => setCamInfo(c),
          onContextLost: (l) => setContextLost(l),
          onHover: (h) => setHover(h),
        }),
      };
    } else {
      // Google sets inline position/overflow on its container: give it its own full-size child.
      const mapDiv = document.createElement('div');
      mapDiv.className = 'gmap';
      el.appendChild(mapDiv);
      e = {
        kind: 'google',
        scene: new GoogleMapScene(mapDiv, { apiKey: p.env.apiKey, mapId: p.env.mapId, theme: p.theme }, {
          onPick: (id) => latest.current.onPick(id),
          onFailure: (f) => latest.current.onGoogleFailure(f),
          onReady: () => latest.current.onGoogleReady(),
          onHover: (h) => setHover(h),
          onHeading: (deg) => setCamInfo({ headingDeg: deg, distance: 0 }),
        }),
      };
    }
    engine.current = e;
    (window as unknown as { __twinScene?: unknown }).__twinScene = e.scene;
    setEngineVersion((v) => v + 1);
    return () => {
      if (e.kind === 'google') savedGoogleView.current = { dataset: latest.current.dataset.id, view: e.scene.getView() };
      e.scene.dispose();
      engine.current = null;
      el.remove();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [p.mode, p.mode === 'google' ? p.theme : null]);

  useEffect(() => {
    if (engine.current?.kind === 'local') engine.current.scene.setTheme(p.theme);
    setHover(null);
  }, [p.theme, engineVersion]);

  // layer lifecycle (per dataset) attached to the current engine
  useEffect(() => {
    const e = engine.current;
    if (!e) return;
    const l = new BuildingLayer(p.dataset, () => {
      applyState();
      setBuildProgress(l.progress ? { ...l.progress } : null);
      if (!l.progress || l.progress.built >= l.progress.total) latest.current.onModelStatus(new Map(l.modelStatus));
    });
    setBuildProgress(l.progress);
    layer.current = l;
    latest.current.onModelStatus(new Map(l.modelStatus));
    if (e.kind === 'local') {
      e.scene.setContent(l, p.dataset);
      e.scene.setLabels(p.dataset, labelNames(p.dataset));
      resetView();
    } else {
      const saved = savedGoogleView.current?.dataset === p.dataset.id ? savedGoogleView.current.view : null;
      savedGoogleView.current = null;
      void e.scene.mount(p.dataset, l, saved ?? { tilt: 45, heading: 0, zoom: p.dataset.id === 'city' ? 12.8 : googleZoom(17.6) }).then(() => {
        if (engine.current === e && layer.current === l) {
          if (saved) e.scene.setView(saved); else if (!focusFeature()) resetView();
        }
      });
    }
    applyState();
    return () => {
      l.dispose();
      if (layer.current === l) layer.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [p.dataset, engineVersion]);

  useEffect(applyState, [p.colors, p.visible, p.selected]);

  useEffect(() => {
    focusFeature();
  }, [p.focus, p.dataset, engineVersion]);

  function focusFeature(): boolean {
    const e = engine.current;
    const f = latest.current.focus;
    if (!e || !f) return false;
    const monument = LANDMARKS.find((m) => m.landmark_id === f.id);
    if (monument) {
      if ((latest.current.dataset.id === 'regional') !== (monument.scope === 'regional')) return false;
      const position = latest.current.dataset.projection.toLocal(monument.anchor);
      const modelHeight = monument.landmark_id === 'landmark-syr-ana' ? 39 : monument.model ? 12 : 6;
      if (e.kind === 'local') e.scene.setView({ target: new THREE.Vector3(position.east, modelHeight / 2, -position.north), distance: Math.max(70, modelHeight * 4.5), tiltDeg: 60 });
      else e.scene.setView({ center: monument.anchor, zoom: monument.landmark_id === 'landmark-syr-ana' ? 19 : 20, tilt: 55 });
      return true;
    }
    const b = latest.current.dataset.buildings.find((x) => x.record.building_id === f.id);
    if (!b) return false;
    const size = b.rings
      ? Math.max(...b.rings.flatMap((poly) => poly[0].map((q) => Math.hypot(q.east - b.position.east, q.north - b.position.north))))
      : 15;
    if (e.kind === 'local') e.scene.setView({ target: new THREE.Vector3(b.position.east, 0, -b.position.north), distance: Math.max(70, size * 4.5), tiltDeg: 50 });
    else {
      const ll = latest.current.dataset.projection.toLngLat(b.position);
      e.scene.setView({ center: { lat: ll.lat, lng: ll.lng }, zoom: googleZoom(size > 40 ? 18 : 19) });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
    return true;
  }

  useEffect(() => {
    const e = engine.current;
    if (!e) return;
    const rc = p.roadColors;
    if (e.kind === 'local') e.scene.setRoads(p.dataset, rc ? (r) => rc.get(r.road_id) ?? null : undefined);
    else e.scene.setRoads(p.dataset, rc ? (r) => rc.get(r.road_id) ?? null : null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [p.roadColors, p.dataset, engineVersion]);

  function googleZoom(z: number) {
    return latest.current.env.mapIdSource === 'demo' ? Math.min(z, DEMO_MAP_ID_MAX_CLEAN_ZOOM) : z;
  }

  function resetView() {
    const e = engine.current;
    if (!e) return;
    if (e.kind === 'local') {
      const bb = datasetBounds(latest.current.dataset);
      const height = Math.max(1, ...latest.current.dataset.buildings.map((b) => b.height.render_height_m));
      e.scene.fitBounds(bb, height);
    } else {
      const o = latest.current.dataset.origin;
      e.scene.setView({ center: { lat: o.lat, lng: o.lng }, zoom: latest.current.dataset.id === 'city' ? 12.8 : googleZoom(17.6), tilt: 45, heading: 0 });
    }
  }

  function view(op: 'north' | 'top' | 'tilt' | 'in' | 'out') {
    const e = engine.current;
    if (!e) return;
    if (e.kind === 'local') {
      if (op === 'north') e.scene.setView({ headingDeg: 0 });
      if (op === 'top') e.scene.setView({ tiltDeg: 0 });
      if (op === 'tilt') e.scene.setView({ tiltDeg: 55 });
      if (op === 'in') e.scene.zoom(0.75);
      if (op === 'out') e.scene.zoom(1.33);
    } else {
      const v = e.scene.getView();
      if (op === 'north') e.scene.setView({ heading: 0 });
      if (op === 'top') e.scene.setView({ tilt: 0 });
      if (op === 'tilt') e.scene.setView({ tilt: 60 });
      if (op === 'in') e.scene.setView({ zoom: v.zoom + 0.5 });
      if (op === 'out') e.scene.setView({ zoom: v.zoom - 0.5 });
    }
  }

  if (!HAS_WEBGL) {
    return (
      <div className="map-host">
        <div className="map-banner warn">{p.t.noWebgl}</div>
        <PlanFallback dataset={p.dataset} colors={p.colors} visible={p.visible} selected={p.selected} onPick={p.onPick} />
      </div>
    );
  }

  return (
    <div className="map-host" ref={host}>
      <div className="view-tools" role="toolbar" aria-label={p.t.view}>
        <button onClick={() => view('in')} title="+">＋</button>
        <button onClick={() => view('out')} title="−">－</button>
        <button onClick={() => view('north')} title={p.t.north}>
          <span className="compass" style={{ transform: `rotate(${-(camInfo?.headingDeg ?? 0)}deg)` }}>▲</span>
        </button>
        <button onClick={() => view('top')} title={p.t.top}>2D</button>
        <button onClick={() => view('tilt')} title={p.t.tilt}>3D</button>
        <button onClick={resetView} title={p.t.resetView}>⟲</button>
      </div>
      {p.mode === 'local' && <div className="controls-help">{p.t.controlsHelp}</div>}
      {buildProgress && buildProgress.built < buildProgress.total && <div className="map-banner overlay-banner">3D: {buildProgress.built.toLocaleString('ru')} / {buildProgress.total.toLocaleString('ru')}</div>}
      {contextLost && <div className="map-banner warn overlay-banner">{p.t.contextLost}</div>}
      {hover && p.visible.has(hover.id) && <HoverTip {...hover} d={p.describe(hover.id)} />}
      {p.mode === 'local' && camInfo && <ScaleHint distance={camInfo.distance} />}
    </div>
  );
}

/** Label only named public buildings (akimat, school) — addresses would clutter the view. */
function labelNames(ds: Dataset): Map<string, string> {
  const m = new Map<string, string>();
  for (const b of ds.buildings) {
    if (b.type.type === 'public' && b.type.quality === 'tagged') m.set(b.record.building_id, b.record.name);
  }
  return m;
}

function HoverTip({ x, y, d }: { x: number; y: number; d: { title: string; line: string } | null }) {
  if (!d) return null;
  return (
    <div className="hover-tip" style={{ left: x + 14, top: y + 12 }}>
      <b>{d.title}</b>
      <div>{d.line}</div>
    </div>
  );
}

function ScaleHint({ distance }: { distance: number }) {
  return <div className="scale-hint">≈ {distance < 1000 ? `${Math.round(distance)} m` : `${(distance / 1000).toFixed(2)} km`} · grid 50 m</div>;
}
