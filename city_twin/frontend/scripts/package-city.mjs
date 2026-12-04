// Lossless deployment packaging only. The source snapshot in public/ stays unchanged.
import fs from 'node:fs/promises';
import path from 'node:path';
import { createHash } from 'node:crypto';
import assert from 'node:assert/strict';
const root=path.resolve(import.meta.dirname,'..');
const dist=path.resolve(root,'dist');
const catalog=path.resolve(dist,'data/city.catalog.json');
assert(catalog.startsWith(dist+path.sep));
const rawBytes=await fs.readFile(catalog);
const raw=JSON.parse(rawBytes);
if(raw.format==='city-chunks-v1') throw new Error('Rebuild before packaging again');
const dir=path.join(dist,'data/city-parts');
await fs.mkdir(dir,{recursive:true});
const chunks=[];
let part={buildings:[],roads:[]};
let size=40;
async function flush(){
 if(!part.buildings.length&&!part.roads.length)return;
 const filename=`part-${String(chunks.length+1).padStart(2,'0')}.json`;
 const data=JSON.stringify(part);
 assert(Buffer.byteLength(data)<8*1024*1024,'Part exceeds hosting size budget');
 await fs.writeFile(path.join(dir,filename),data);
 chunks.push({url:'/data/city-parts/'+filename,building_count:part.buildings.length,road_count:part.roads.length,sha256:createHash('sha256').update(data).digest('hex')});
 part={buildings:[],roads:[]};size=40;
}
for(const kind of ['buildings','roads'])for(const record of raw[kind]){
 const bytes=Buffer.byteLength(JSON.stringify(record))+1;
 if(size+bytes>4*1024*1024)await flush();
 part[kind].push(record);size+=bytes;
}
await flush();
// Re-read written files and compare the complete data, IDs and order before replacing dist's index.
const back={buildings:[],roads:[]};
for(const chunk of chunks){const bytes=await fs.readFile(path.join(dist,chunk.url.slice(1)));assert.equal(createHash('sha256').update(bytes).digest('hex'),chunk.sha256);const p=JSON.parse(bytes);back.buildings.push(...p.buildings);back.roads.push(...p.roads);}
assert.deepEqual(back.buildings,raw.buildings);assert.deepEqual(back.roads,raw.roads);
const {buildings,roads,...meta}=raw;
const manifest={...meta,format:'city-chunks-v1',building_count:buildings.length,road_count:roads.length,source_sha256:createHash('sha256').update(rawBytes).digest('hex'),chunks};
await fs.writeFile(catalog,JSON.stringify(manifest));
console.log(`City packaged losslessly: ${chunks.length} parts, ${buildings.length} buildings, ${roads.length} road segments; source unchanged.`);
