import { describe, it, expect, vi } from 'vitest';
import { readCityCatalog } from './cityCatalog';

describe('deployment city catalog', () => {
  it('reassembles parts in manifest order and keeps source metadata', async () => {
    const a={building_id:'a'}, b={building_id:'b'};
    const pages: Record<string, unknown>={
      '/data/city.catalog.json':{format:'city-chunks-v1',snapshot:'2026-12-04T20:50:05Z',notes:['partial coverage'],building_count:2,road_count:0,chunks:[{url:'/data/city-parts/part-01.json',building_count:1,road_count:0},{url:'/data/city-parts/part-02.json',building_count:1,road_count:0}]},
      '/data/city-parts/part-01.json':{buildings:[a],roads:[]},
      '/data/city-parts/part-02.json':{buildings:[b],roads:[]},
    };
    vi.stubGlobal('fetch', async (url: string) => new Response(JSON.stringify(pages[url]),{headers:{'content-type':'application/json'}}));
    try {
      expect(await readCityCatalog()).toEqual({buildings:[a,b],roads:[],snapshot:'2026-12-04T20:50:05Z',notes:['partial coverage']});
      pages['/data/city-parts/part-02.json']={buildings:[],roads:[]};
      await expect(readCityCatalog()).rejects.toThrow('Неполная часть');
      pages['/data/city-parts/part-02.json']='<html>Not found</html>';
      await expect(readCityCatalog()).rejects.toThrow();
    } finally { vi.unstubAllGlobals(); }
  });
});
