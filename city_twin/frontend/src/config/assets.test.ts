import { describe, expect, it } from 'vitest';
import { publicAssetUrl } from './assets';

describe('mounted assets', () => {
  it('keeps models, manifests, imports and city parts inside the selected mount', () => {
    for (const path of ['/models/akimat.glb', '/models/akimat.manifest.json', '/samples/resources.csv', '/data/city.catalog.json', '/data/city-parts/part-01.json']) {
      expect(publicAssetUrl(path, '/static/kyzylorda/')).toBe('/static/kyzylorda'+path);
      expect(publicAssetUrl(path, '/')).toBe(path);
      expect(publicAssetUrl(path, '/demo/')).toBe('/demo'+path);
    }
  });
});
