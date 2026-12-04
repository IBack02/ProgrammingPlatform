import { afterEach, describe, expect, it, vi } from 'vitest';
import { readEnv } from './env';

afterEach(() => { vi.unstubAllGlobals(); vi.unstubAllEnvs(); });
describe('public runtime configuration', () => {
  it('uses Django browser settings without a build-time key', () => {
    vi.stubEnv('VITE_GOOGLE_MAPS_API_KEY', '');
    vi.stubGlobal('document', { getElementById: () => ({ textContent: JSON.stringify({ apiKey: 'test-public-browser-key', mapId: 'own-test-map', provider: 'google' }) }) });
    expect(readEnv()).toMatchObject({ apiKey: 'test-public-browser-key', mapId: 'own-test-map', provider: 'google', mapIdSource: 'env' });
  });
  it('ignores malformed runtime values and allows an explicitly key-free local mode', () => {
    vi.stubEnv('VITE_GOOGLE_MAPS_API_KEY', '');
    vi.stubEnv('VITE_GOOGLE_MAPS_MAP_ID', '');
    vi.stubGlobal('document', { getElementById: () => ({ textContent: '{broken' }) });
    expect(readEnv().apiKey).toBe('');
    vi.stubGlobal('document', { getElementById: () => ({ textContent: JSON.stringify({ apiKey: '', mapId: '', provider: 'local' }) }) });
    expect(readEnv()).toMatchObject({ apiKey: '', mapId: '', provider: 'local' });
  });
});
