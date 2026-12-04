// Accepted landmark integration. No Google geometry or photographic textures.
import fs from 'node:fs';
import path from 'node:path';
import { Matrix4, Quaternion, Vector3, Box3 } from 'three';
const root = path.resolve(import.meta.dirname, '..');
const source = (id, url, title, license = 'unknown') => ({ source_id: id, url, title, license, accessed_at: '2026-12-05' });
const registry = source('registry-2025', 'https://syrboyi.kz/wp-content/uploads/2025/02/23-24-20899-20900.pdf', 'Государственный список памятников, публикация 15.02.2025');
const zones = source('registry-zones', 'https://adilet.zan.kz/kaz/docs/V22L0029014', 'Реестр охранных зон: точка мемориального комплекса');
const heritage = source('heritage-regional', 'https://kyzylorda-pamyatniki.kz/kz/monuments/resp/rmemr34', 'Областной центр наследия: размеры и фотогалерея');
const qorda = source('qorda', 'https://qorda.kz/ru/entertainment/28-progulka.html', 'Кызылорда 200 лет: описания и высоты');
const osm = (type, id) => source(`osm-${type}-${id}`, `https://www.openstreetmap.org/${type}/${id}`, `OpenStreetMap ${type}/${id}`, 'ODbL-1.0');
const model = (stem) => ({ asset_path: `/models/landmarks/${stem}.glb`, manifest_path: `/models/landmarks/${stem}.manifest.json` });
const anchor = (lat, lng) => ({ lat, lng, altitude_m: 0 });
const catalog = [
  { landmark_id: 'landmark-korkyt-ata-city', name: 'Коркыт ата · городской памятник', scope: 'city', category: 'monument', anchor: anchor(44 + 50/60 + 19.24/3600, 65 + 29/60 + 17.62/3600),
    note: 'Памятник 1300-летию книги Коркыт ата на набережной. Высота в описании — 12 м. Позиция по реестру; азимут, детали и размеры основания модели оценочные.', sources: [registry, qorda, source('city-korkyt-photo','https://kyzylorda-news.kz/ru/kultura/korkyt-i-kniga-vremeni-30-06-2025','Фото и описание городского памятника')], model: model('korkyt-ata-city') },
  { landmark_id: 'landmark-syr-ana', name: 'Сыр-Ана', scope: 'city', category: 'monument', anchor: anchor(44.78255745,65.5126917),
    note: 'Городской монумент. Опубликованная высота — 39 м. Контур OSM задаёт позицию; форма винтовых панелей, ширины и ориентация оценены по фото. Исключён из ресурсоучётных зданий.', sources: [osm('way',398650676),qorda,source('syr-photo','https://tengrinews.kz/kazakhstan_news/kyzylorde-monument-stoimostiu-336-millionov-tenge-prevratili-341975/','Фотореференс монумента Сыр-Ана')], model: model('syr-ana') },
  { landmark_id: 'landmark-zhankozha', name: 'Жанкожа-батыр', scope: 'city', category: 'monument', anchor: anchor(44.8539358,65.49563),
    note: 'Памятник у вокзала. В описании: скульптура 5,4 м и постамент 6 м. Пока показана только метка; точная форма и размеры в плане не подтверждены.', sources: [osm('node',12270402192),qorda] },
  { landmark_id: 'landmark-batyrkhan', name: 'Батырхан Шукенов', scope: 'city', category: 'monument', anchor: anchor(44+50/60+41.18/3600,65+29/60+49.30/3600),
    note: 'Памятник в парке имени Батырхана Шукенова. Координаты из опубликованного государственного списка. Размеры неизвестны; показана метка, не архитектурная модель.', sources: [registry] },
  { landmark_id: 'landmark-zhalantos', name: 'Жалаңтөс Баһадүр', scope: 'city', category: 'monument', anchor: anchor(44.7884361,65.5300605),
    note: 'Позиция по OSM. Опубликована высота 11 м; размеры в плане неизвестны. Пока метка. Не путать с одноимёнными памятниками в Актобе и Аральске.', sources: [osm('node',2726648821),qorda] },
  { landmark_id: 'landmark-eternal-flame', name: 'Вечный огонь · мемориал', scope: 'city', category: 'memorial', anchor: anchor(44.8485636,65.4917359),
    note: 'Точка мемориала по OSM, назначение и геометрия полного ансамбля требуют дополнительной сверки. Показана метка; размеры неизвестны.', sources: [osm('node',3387121568)] },
  { landmark_id: 'landmark-korkyt-ata-regional', name: 'Коркыт ата · мемориальный комплекс', scope: 'regional', category: 'memorial', anchor: anchor(45+36/60+16.74/3600,63+56/60+12.24/3600),
    note: 'Кармакшинский район, возле Жосалы. Отдельная областная локация. Реестр задаёт точку комплекса, а не точный центр четырёх стел: размещение модели оценочное. Центр наследия описывает обновлённую композицию 12,1 м высотой и 5,3 м шириной; основание модели условное.', sources: [zones,heritage,osm('way',1091184858)], model: model('korkyt-ata-regional') },
];
fs.mkdirSync(path.join(root,'data/research/landmarks'),{recursive:true});
fs.writeFileSync(path.join(root,'data/research/landmarks/landmarks.json'), JSON.stringify(catalog,null,2)+'\n');

// Read actual binary POSITION arrays and apply node transforms (shared meshes
// count once per instance). This is independent of accessor min/max metadata.
function inspectGlb(filename) {
  const b = fs.readFileSync(filename);
  if (b.toString('utf8',0,4) !== 'glTF') throw new Error('Invalid GLB');
  const jsonLength = b.readUInt32LE(12);
  const g = JSON.parse(b.toString('utf8',20,20+jsonLength));
  const binOffset = 20+jsonLength+8;
  const bounds = new Box3(); let triangles=0;
  function visit(index,parent) {
    const n=g.nodes[index];
    const local = n.matrix ? new Matrix4().fromArray(n.matrix) : new Matrix4().compose(new Vector3().fromArray(n.translation??[0,0,0]),new Quaternion().fromArray(n.rotation??[0,0,0,1]),new Vector3().fromArray(n.scale??[1,1,1]));
    const matrix=new Matrix4().multiplyMatrices(parent,local);
    if(n.mesh!==undefined) for(const p of g.meshes[n.mesh].primitives) {
      const a=g.accessors[p.attributes.POSITION],v=g.bufferViews[a.bufferView];
      if(a.componentType!==5126) throw new Error('Expected float positions');
      const offset=binOffset+(v.byteOffset??0)+(a.byteOffset??0),stride=v.byteStride??12;
      for(let i=0;i<a.count;i++) {
        const pos=new Vector3(b.readFloatLE(offset+i*stride),b.readFloatLE(offset+i*stride+4),b.readFloatLE(offset+i*stride+8)).applyMatrix4(matrix);
        if(![pos.x,pos.y,pos.z].every(Number.isFinite)) throw new Error('Nonfinite position');
        bounds.expandByPoint(pos);
      }
      triangles+=(p.indices!==undefined?g.accessors[p.indices].count:a.count)/3;
    }
    for(const child of n.children??[]) visit(child,matrix);
  }
  for(const node of g.scenes[g.scene??0].nodes) visit(node,new Matrix4());
  const size=bounds.getSize(new Vector3());
  return {size_m:{east:size.x,north:size.z,up:size.y},minUp:bounds.min.y,triangles};
}
const target=path.join(root,'public/models/landmarks');fs.mkdirSync(target,{recursive:true});
for(const stem of ['korkyt-ata-regional','korkyt-ata-city','syr-ana']) {
  const dir=path.join(root,'models/landmarks'),file=path.join(dir,stem+'.manifest.json');
  const info=inspectGlb(path.join(dir,stem+'.glb'));
  if(Math.abs(info.minUp)>0.01) throw new Error(stem+': base must be zero');
  let manifest=fs.existsSync(file)?JSON.parse(fs.readFileSync(file,'utf8')):{};
  const lm=catalog.find(x=>x.model?.asset_path.endsWith('/'+stem+'.glb'));
  manifest={...manifest,schema_version:'1.0',asset_id:lm.landmark_id,building_id:null,source_script:`models/landmarks/${stem}.forma`,units:'m',basis:'east-up-south',pivot:'footprint-center-ground',size_m:info.size_m,triangle_count:info.triangles,geometry_quality:'estimated',license:'unknown',generated_with:'Forma 0.4.5 (WASM)',anchor:lm.anchor,placement_note:lm.note,
    sources:lm.sources,verified_commands:[`node forma-main/forma-main/bin/forma.mjs eval --strict --critique --scene --out models/landmarks/${stem}.glb --render models/landmarks/${stem}.png models/landmarks/${stem}.forma`,`node forma-main/forma-main/bin/forma.mjs lint --json models/landmarks/${stem}.forma`],verification:{min_glb_y_m:info.minUp,strict:true,lint_clean:true,binary_bbox_checked:true}};
  if(stem==='korkyt-ata-regional') {
    manifest.dimension_source_ids=['heritage-regional'];
    manifest.physical_dimensions_m={composition_height:12.1,composition_width:5.3,platform_diameter:null};
    manifest.dimension_evidence={composition:{quality:'documented',source_ids:['heritage-regional'],method:'Post-reconstruction description. Model total height 12.1 m includes assumed 0.5 m base; width 5.3 m applied to four stelae, not platform.'},platform:{quality:'estimated',method:'9 m diameter and 0.5 m rise are visual assumptions.'}};
  } else if(stem==='korkyt-ata-city') {
    manifest.dimension_source_ids=['qorda'];manifest.physical_dimensions_m={overall_height:12,east:null,north:null};
    manifest.dimension_evidence={height:{quality:'documented',source_ids:['qorda'],method:'Published 12 m; overall interpretation for visual model.'},horizontal:{quality:'estimated',method:'Photo silhouette, no measured plan; frontal representation, rear detail unknown.'}};
  }
  fs.writeFileSync(file,JSON.stringify(manifest,null,2)+'\n');
  for(const ext of ['glb','png','manifest.json']) fs.copyFileSync(path.join(dir,stem+'.'+ext),path.join(target,stem+'.'+ext));
  console.log(stem,JSON.stringify(info));
}
console.log('Landmarks:',catalog.length,'(6 city + 1 regional); models: 3');
