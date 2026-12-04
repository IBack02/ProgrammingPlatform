// Environment: only a restricted BROWSER Maps key and a vector Map ID (.env.local, never committed).

/** Google's documented test Map ID (vector, default style). Used only when the key is set but no Map ID is. */
export const DEMO_MAP_ID = 'DEMO_MAP_ID';

export interface AppEnv {
  apiKey: string;
  mapId: string;
  /** where mapId came from: own .env value, Google's test ID, or nothing */
  mapIdSource: 'env' | 'demo' | 'none';
  provider: 'google' | 'local';
}

/** Django supplies only these public browser settings as escaped, inert JSON. */
function runtimeConfig(): { apiKey?: string; mapId?: string; provider?: string } {
  if (typeof document === 'undefined') return {};
  const text = document.getElementById('kyzylorda-config')?.textContent;
  if (!text) return {};
  try {
    const value: unknown = JSON.parse(text);
    if (!value || typeof value !== 'object') return {};
    const config = value as Record<string, unknown>;
    return Object.fromEntries(['apiKey', 'mapId', 'provider'].filter((key) => typeof config[key] === 'string').map((key) => [key, config[key]]));
  } catch { return {}; }
}

export function readEnv(): AppEnv {
  const runtime = runtimeConfig();
  const apiKey = (runtime.apiKey ?? import.meta.env.VITE_GOOGLE_MAPS_API_KEY ?? '').trim();
  const ownMapId = (runtime.mapId ?? import.meta.env.VITE_GOOGLE_MAPS_MAP_ID ?? '').trim();
  const p = (runtime.provider ?? import.meta.env.VITE_MAP_PROVIDER ?? 'google').trim().toLowerCase();
  const mapIdSource = ownMapId ? 'env' : apiKey ? 'demo' : 'none';
  const mapId = ownMapId || (apiKey ? DEMO_MAP_ID : '');
  return { apiKey, mapId, mapIdSource, provider: p === 'local' ? 'local' : 'google' };
}

/** For diagnostics only: never print the whole key. */
export function maskKey(k: string): string {
  if (!k) return '—';
  return k.length <= 8 ? '••••' : `${k.slice(0, 4)}…${k.slice(-2)} (${k.length})`;
}
