// 2D plan (SVG) for browsers without WebGL. Same catalog, same colours, holes via even-odd fill.
import type { Dataset } from '../data/repository';
import { rectProxyRing } from '../scene/buildingLayer';

export function PlanFallback(p: {
  dataset: Dataset;
  colors: Map<string, string>;
  visible: ReadonlySet<string>;
  selected: string | null;
  onPick(id: string | null): void;
}) {
  const shapes = p.dataset.buildings.map((b) => ({ id: b.record.building_id, polys: b.rings ?? [[rectProxyRing(b)]] }));
  let minX = Infinity,
    minY = Infinity,
    maxX = -Infinity,
    maxY = -Infinity;
  for (const s of shapes)
    for (const poly of s.polys)
      for (const pt of poly[0]) {
        minX = Math.min(minX, pt.east);
        maxX = Math.max(maxX, pt.east);
        minY = Math.min(minY, pt.north);
        maxY = Math.max(maxY, pt.north);
      }
  const pad = 20;
  const vb = `${minX - pad} ${-maxY - pad} ${maxX - minX + 2 * pad} ${maxY - minY + 2 * pad}`;
  return (
    <svg className="plan-fallback" viewBox={vb} onClick={() => p.onPick(null)}>
      {p.dataset.roads.map((r) => (
        <polyline key={r.road_id} points={r.points.map((q) => `${q.east},${-q.north}`).join(' ')} fill="none" stroke="#c9cdd3" strokeWidth={r.highway === 'primary' ? 12 : 5} />
      ))}
      {shapes.map((s) => (
        <path
          key={s.id}
          d={s.polys.map((poly) => poly.map((ring) => 'M' + ring.map((q) => `${q.east},${-q.north}`).join('L') + 'Z').join('')).join('')}
          fillRule="evenodd"
          fill={p.visible.has(s.id) ? (p.colors.get(s.id) ?? '#9aa3ad') : '#eceef1'}
          stroke={p.selected === s.id ? '#0b3d91' : '#56606b'}
          strokeWidth={p.selected === s.id ? 2.5 : 0.6}
          onClick={(e) => {
            e.stopPropagation();
            if (p.visible.has(s.id)) p.onPick(s.id);
          }}
        />
      ))}
    </svg>
  );
}
