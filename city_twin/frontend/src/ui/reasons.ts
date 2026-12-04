// Human-readable (KK/RU) explanations of resolveHeight / resolveType results.
import type { SceneBuilding } from '../data/repository';
import type { Lang } from '../i18n';
import { FALLBACK_APARTMENTS_M, FALLBACK_DETACHED_M, PROXY_UNKNOWN_M, STOREY_M_PUBLIC, STOREY_M_RESIDENTIAL } from '../domain/height';
import heightHints from '../data/heightHints.json';

export function heightReason(b: SceneBuilding, lang: Lang): string {
  const h = b.height;
  const d = b.record.dimensions;
  const ru = lang === 'ru';
  const H = h.render_height_m.toFixed(1);
  switch (h.rule) {
    case 'height_m':
      return ru ? `Высота из записи: ${H} m` : `Жазбадағы биіктік: ${H} m`;
    case 'levels_residential':
    case 'levels_public': {
      const st = h.rule === 'levels_residential' ? STOREY_M_RESIDENTIAL : STOREY_M_PUBLIC;
      const roof = d.roof_height_m !== null ? ` + ${d.roof_height_m} m` : '';
      return ru
        ? `${d.levels} эт. × ${st} m${roof} = ${H} m (учебный коэффициент, не норматив${d.roof_height_m === null ? '; крыша неизвестна — не добавлена' : ''})`
        : `${d.levels} қабат × ${st} m${roof} = ${H} m (оқу коэффициенті, норматив емес${d.roof_height_m === null ? '; шатыр белгісіз — қосылмаған' : ''})`;
    }
    case 'fallback_detached':
      return ru ? `Этажность неизвестна → типовая высота частного дома ${FALLBACK_DETACHED_M} m` : `Қабат саны белгісіз → жеке үйдің типтік биіктігі ${FALLBACK_DETACHED_M} m`;
    case 'fallback_apartments':
      return ru ? `Этажность неизвестна → типовая ${FALLBACK_APARTMENTS_M} m (не доказанные 5 этажей)` : `Қабат саны белгісіз → типтік ${FALLBACK_APARTMENTS_M} m`;
    case 'documented_floor_visual_estimate': {
      const hint = (heightHints as { building_id: string; min_floor_documented: number }[]).find((x) => x.building_id === b.record.building_id);
      const n = hint?.min_floor_documented ?? '?';
      return ru
        ? `Документ упоминает ${n}-й этаж → оценка для визуализации ${n} × условные ${STOREY_M_PUBLIC} m = ${H} m. Полная этажность и реальный шаг этажей неизвестны; в расчёт объёма не входит.`
        : `Құжатта ${n}-қабат аталады → көрнекілік үшін бағалау: ${n} × шартты ${STOREY_M_PUBLIC} m = ${H} m. Толық қабат саны мен нақты қабат биіктігі белгісіз; көлем есебіне кірмейді.`;
    }
    case 'fallback_public':
    case 'proxy_unknown':
      return ru
        ? `Высота неизвестна → условный объём ${PROXY_UNKNOWN_M} m; исключён из расчётов объёма/площади`
        : `Биіктігі белгісіз → шартты көлем ${PROXY_UNKNOWN_M} m; көлем/аудан есебіне кірмейді`;
  }
}

export function typeReason(b: SceneBuilding, lang: Lang): string | null {
  if (b.type.quality !== 'estimated') return null;
  const a = b.footprintAreaM2 === null ? '?' : Math.round(b.footprintAreaM2);
  const lv = b.record.dimensions.levels;
  return lang === 'ru'
    ? `В источнике тип не указан (building=yes). Контур ${a} m² (правило 40–350 m²), этажность ${lv ?? 'неизвестна'} → вероятно частный дом. Это оценка, не факт.`
    : `Дереккөзде түрі көрсетілмеген (building=yes). Контур ${a} m² (40–350 m² ережесі), қабат ${lv ?? 'белгісіз'} → жеке үй болуы мүмкін. Бұл бағалау.`;
}
