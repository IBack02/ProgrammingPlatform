'use strict';
// Land atlas: terrain and templates from the geometry bundle, owners and buildings from the season.
(async function(){
const $=id=>document.getElementById(id);
const page=document.body.dataset, guide=JSON.parse($('atlas-guide').textContent);
const bounds=(n,lo,hi)=>Math.max(lo,Math.min(n,hi)), pad=n=>String(n).padStart(2,'0');
const coords=p=>[p.x,p.y,p.z].join('  ');
const normalize=s=>String(s).toLowerCase().replace(/ё/g,'е').replace(/[^\da-zа-я]/g,'');
const plural=(n,one,few,many)=>{const a=n%10,b=n%100;return n+' '+(a===1&&b!==11?one:a>=2&&a<=4&&(b<10||b>=20)?few:many)};
const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e};

// ------------------------------------------------------------------ pages
let ready=false;
function showPage(){
  const onGuide=location.hash==='#guide';
  $('mapPage').hidden=onGuide;$('guidePage').hidden=!onGuide;
  $(onGuide?'pageGuide':'pageMap').setAttribute('aria-current','page');
  $(onGuide?'pageMap':'pageGuide').removeAttribute('aria-current');
  if(!onGuide&&ready)requestAnimationFrame(resize);
}
window.addEventListener('hashchange',showPage);showPage();
renderGuide();

let data;
try{
  const r=await fetch(page.data,{credentials:'same-origin'});
  if(!r.ok)throw Error(r.status);
  data=await r.json();
}catch{
  $('loading').textContent='Карта не загрузилась. Обновите страницу.';
  return;
}
$('loading').hidden=true;

// ------------------------------------------------------------------ geometry
const G=data.grid,lots=data.lots,models=data.models,size=G.territorySize;
const border=G.border, survey=data.survey;
const S=survey?{x:survey.x,z:survey.z,size:survey.size}
  :border?{x:border.centerX-border.size/2,z:border.centerZ-border.size/2,size:border.size}
  :{x:G.originX,z:G.originZ,size:Math.max(G.columns,G.rows)*size};
const N=S.size,map=$('map'),ctx=map.getContext('2d');
const lobbyPoint=G.lobby?(Array.isArray(G.lobby)?{x:G.lobby[0],y:G.lobby[1],z:G.lobby[2]}:G.lobby):null;
const woolHex=id=>'#'+(data.wool[String(id).replace('minecraft:','').replace(/_wool$/,'')]||'999e9a');
const flags=new Map(data.flags.map(f=>[f.id,{base:woolHex(f.baseWool),accent:woolHex(f.accentWool)}]));
const NEUTRAL={base:woolHex(data.neutral.base),accent:woolHex(data.neutral.accent)};
const colours={hq:'#77f2c9',res:'#bde2ff',special:'#ffd078',plot:'#eaf2e1',own:'#ff9ab8',lobby:'#f1b6ff'};
$('seed').textContent=(survey?'Сид '+data.seed+' · ':'Плоский мир · ')+N+' × '+N+' блоков';

const ink=document.createElement('canvas'),ramp=document.createElement('canvas'),dim=document.createElement('canvas');
ink.width=ink.height=ramp.width=ramp.height=dim.width=dim.height=N;
const h=new Int16Array(N*N),material=new Uint8Array(N*N),depth=new Uint8Array(N*N);
let low=Infinity,high=-Infinity;
function terrain(){
  const photo=new ImageData(N,N),colour=new ImageData(N,N),grey=new ImageData(N,N);
  if(survey){
    const bytes=atob(survey.rle);let cursor=0;
    for(let i=0;i<bytes.length;i+=5){
      const last=cursor+bytes.charCodeAt(i),y=(bytes.charCodeAt(i+1)<<24>>16)+bytes.charCodeAt(i+2);
      h.fill(y,cursor,last);material.fill(bytes.charCodeAt(i+3),cursor,last);depth.fill(bytes.charCodeAt(i+4),cursor,last);
      low=Math.min(low,y);high=Math.max(high,y);cursor=last;
    }
    if(cursor!==N*N)throw Error('Неверная длина данных рельефа');
  }else{h.fill(G.floorY||64);low=high=G.floorY||64}
  const band=[[24,59,98],[51,122,136],[116,178,128],[208,191,114],[193,135,85],[243,241,229]];
  const palette=[[128,162,97],[62,154,183],[244,106,41],[224,201,142],[145,145,141],[229,237,232],[61,117,82],[157,143,103]];
  for(let i=0;i<h.length;i++){
    const x=i%N,z=Math.floor(i/N),y=h[i],k=material[i];
    const u=x>0?h[i-1]:y,d=z>0?h[i-N]:y,v=x+1<N?h[i+1]:y,w=z+1<N?h[i+N]:y;
    const farX=x>=3&&x<N-3?h[i+3]-h[i-3]:0,farZ=z>=3&&z<N-3?h[i+3*N]-h[i-3*N]:0;
    const light=bounds(.98+.082*(v+w-u-d)+.024*(farX+farZ),.54,1.34);
    const grain=((Math.imul(i+3947,152363513)>>>20)%107-53)/53;
    const slope=light+grain*(k===6?.082:.024);
    const shade=k===1||k===2?1-Math.min(.55,depth[i]*.027)+grain*.02:slope;
    const level=5*(y-low)/Math.max(1,high-low),a=bounds(Math.floor(level),0,4);
    const contour=y%8===0&&(u<y||d<y||v<y||w<y)?.82:1;
    let lum=0;
    for(let j=0;j<3;j++){
      const p=palette[k][j]*shade;photo.data[i*4+j]=p;lum+=p*[.3,.59,.11][j];
      colour.data[i*4+j]=(band[a][j]+(level-a)*(band[a+1][j]-band[a][j]))*(light*.7+.3)*contour;
    }
    // The owners layer: the relief in muted blue-grey, so the flag colours carry the picture.
    const water=k===1||k===2;
    grey.data[i*4]=lum*.34+14;grey.data[i*4+1]=lum*.38+20;grey.data[i*4+2]=lum*.42+(water?42:24);
    photo.data[i*4+3]=colour.data[i*4+3]=grey.data[i*4+3]=255;
  }
  ink.getContext('2d').putImageData(photo,0,0);ramp.getContext('2d').putImageData(colour,0,0);dim.getContext('2d').putImageData(grey,0,0);
}
terrain();
if(!survey){$('elevation').disabled=true;$('elevation').title='Для плоского мира высот нет'}

// The exact block templates: overhead tiles on the map and the oblique preview in the panel.
for(const model of Object.values(models)){
  const packed=atob(model.blocks),tiles=[],top=new Map();
  for(let i=0;i<packed.length;i+=4){
    const b={x:packed.charCodeAt(i)-64,y:packed.charCodeAt(i+1),z:packed.charCodeAt(i+2)-64,c:packed.charCodeAt(i+3)};
    tiles.push(b);
    if((top.get(128*b.x+b.z)?.y??-1)<b.y)top.set(128*b.x+b.z,b);
  }
  model.tiles=tiles;model.top=[...top.values()];
}
const rgb=hex=>{const n=parseInt(hex.slice(1),16);return [n>>16,n>>8&255,n&255]};
function tint(model,flag){
  const key=(flag===NEUTRAL?'-':flag.base+flag.accent);
  model.tints??={};
  return model.tints[key]??=model.palette.map(p=>rgb(p==='base'?flag.base:p==='accent'?flag.accent:'#'+p));
}
const paint=(c,f)=>'rgb('+c.map(n=>Math.round(n*f)).join(',')+')';

// ------------------------------------------------------------------ plots and the live season
const byId=new Map(),byCell=new Map(),byLabel=new Map();
for(const t of lots){
  const item={id:t.id,label:t.label,lot:t,a:t.hqAnchor||t.plotAnchor};
  byId.set(t.id,item);byCell.set(t.row*G.columns+t.col,item);byLabel.set(t.label.toLowerCase(),item);
}
const items=[...byId.values()];
const lobby=lobbyPoint?{a:lobbyPoint,id:'lobby',label:'',group:'lobby',number:'◎',tag:'Стартовая точка',title:'Лобби',
  note:'Место входа в мир. Здесь можно привязать Minecraft к журналу dBug.',search:normalize('лобби вход')}:null;
const landmarkInfo=new Map(guide.landmarks.map(l=>[l.id,l]));
const heroNames=new Map(guide.heroes.map(x=>[x.id,x.name]));
let live={revision:0,territories:{},players:[],npcs:{},mine:[],viewer:null,season:false};
let players=new Map(),highlight=null;

function describe(o){
  const L=o.lot,t=live.territories[o.id]||null,owner=t?.owner?players.get(t.owner):null;
  const kind=t?t.kind:L.reserveNumber?'reserved':'neutral';
  const landmark=t?t.landmark:L.landmarkId,b=t?.building||null;
  const mine=!!owner&&owner.id===live.viewer;
  Object.assign(o,{owner,building:b,kind,landmark,mine,workers:live.npcs[o.id]||[],
    flag:owner?flags.get(owner.flag)||NEUTRAL:NEUTRAL});
  o.number=L.reserveNumber?pad(L.reserveNumber):'·';
  if(landmark){
    const info=landmarkInfo.get(landmark);
    Object.assign(o,{group:'special',tag:'Особая постройка',title:info?.name||landmark,note:info?.note||''});
  }else if(kind==='hq'){
    Object.assign(o,{group:'hq',tag:'Штаб №'+L.reserveNumber,title:owner?owner.name:'Штаб',
      note:b?'Штаб и рабочий корпус «'+b.name+'».':'Штаб участника. Рядом есть место для рабочего корпуса.'});
  }else if(kind==='reserved'){
    Object.assign(o,{group:'res',tag:'Место для штаба',title:'Резерв №'+L.reserveNumber,
      note:'Место для будущего участника. Штаб появится после зачисления.'});
  }else if(b){
    Object.assign(o,{group:mine?'own':'plot',tag:owner?'Владение':'Земля',title:b.name+' · '+b.level+' уровень',
      note:'Производственное здание. Доход дают назначенные сюда персонажи.'});
  }else{
    Object.assign(o,{group:mine?'own':'plot',tag:owner?'Владение':'Земля',title:'Участок '+o.label,
      note:owner?'Пустой участок владельца. Здесь можно построить здание.':
        'Площадка под строительство. Общая сторона с участком открывает возможность покупки.'});
  }
  if(landmark&&L.reserveNumber)o.number=pad(L.reserveNumber);
  o.search=normalize([o.label,o.id,o.title,o.tag,owner?.name||'',b?.name||'',
    o.group==='res'||o.group==='hq'?'штаб '+o.number:'',landmark||''].join(' '));
}
function placements(o){
  const L=o.lot;
  if(o.kind==='hq'&&L.hqAnchor){
    const p=[{m:'hq',a:L.hqAnchor}];
    if(o.building)p.push({m:o.building.type+':'+o.building.level,a:L.hqWorkstationAnchor});
    return p;
  }
  if(o.landmark)return [{m:o.landmark,a:L.plotAnchor}];
  if(o.building)return [{m:o.building.type+':'+o.building.level,a:L.plotAnchor}];
  return [{m:'empty',a:L.plotAnchor}];
}
let sites=[],starts=[],all=[];
function apply(){
  players=new Map(live.players.map(p=>[p.id,p]));
  for(const o of items)describe(o);
  sites=items.filter(o=>o.group==='special').sort((a,b)=>a.title.localeCompare(b.title,'ru'));
  sites.forEach((o,i)=>{if(!o.lot.reserveNumber)o.number=pad(i+1)});
  starts=items.filter(o=>o.lot.reserveNumber).sort((a,b)=>a.lot.reserveNumber-b.lot.reserveNumber);
  all=lobby?[...items,lobby]:items;
  $('special').textContent='Особые · '+sites.length;$('starts').textContent='Штабы · '+starts.length;
  $('holders').textContent='Владельцы · '+live.players.length;$('all').textContent='Все · '+items.length;
  legend();list();if(selected)selection(selected,false);draw();
}

// ------------------------------------------------------------------ view
let selected=null,mode='surface',drawGrid=true,filter='special';
const C={x:S.x+N/2,z:S.z+N/2};
let width=1,height=1,zoom=1,base=1,scale=1,cx=C.x,cz=C.z;
const sx=x=>width/2+(x-cx)*scale,sz=z=>height/2+(z-cz)*scale;
const ux=x=>cx+(x-width/2)/scale,uz=z=>cz+(z-height/2)/scale;
const gridRight=G.originX+G.columns*size,gridBottom=G.originZ+G.rows*size;
function mark(o){
  const b=o.lot?.bounds,half=b?Math.min(13/scale,size*.42):0;
  const x=b?bounds(o.a.x+.5,b.minX+half,b.maxX+1-half):o.a.x;
  const z=b?bounds(o.a.z+.5,b.minZ+half,b.maxZ+1-half):o.a.z;
  return [sx(x),sz(z)];
}
function dot(x,y,r,colour,stroke){
  ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fillStyle=colour;ctx.fill();
  if(stroke){ctx.lineWidth=1.3;ctx.strokeStyle=stroke;ctx.stroke()}
}
function box(x,y,w,h,bg,stroke,corner){
  ctx.beginPath();ctx.roundRect(x,y,w,h,corner);ctx.fillStyle=bg;ctx.fill();
  if(stroke){ctx.lineWidth=1;ctx.strokeStyle=stroke;ctx.stroke()}
}
function label(x,y,text,fill,ink,edge){
  ctx.font='bold 12px Consolas,monospace';
  const w=ctx.measureText(text).width+14,xx=bounds(x,w/2+2,width-w/2-2);
  box(xx-w/2,y-10,w,20,fill,edge,4);ctx.fillStyle=ink;ctx.fillText(text,xx,y+.7);
}
function rectangle(lot){
  const b=lot.bounds;
  return [sx(b.minX),sz(b.minZ),(b.maxX+1-b.minX)*scale,(b.maxZ+1-b.minZ)*scale];
}
function mapSymbols(){
  const cell=size*scale,roomy=cell>33,marks=[...starts.filter(o=>o.group!=='special'),...sites];
  if(lobby)marks.push(lobby);
  for(const o of marks){
    const [x,y]=mark(o),colour=colours[o.group];
    if(x<-50||x>width+50||y<-30||y>height+30)continue;
    const isHq=o.group==='hq',special=o.group==='special';
    if(o===lobby){
      dot(x,y,roomy?8:5,'#371e48',colour);dot(x,y,roomy?3.5:2,colour);
      if(cell>90)label(x+40,y,'Лобби','#16262d',colour,colour);
      continue;
    }
    const r=special?(roomy?11:7):isHq?(roomy?10:7):roomy?7.5:4;
    if(scale>2.4){
      dot(sx(o.a.x+.5),sz(o.a.z+.5),3,colour,'#0e1f24');
      label(x,y-17*scale+1,(special?o.number+'  ':'')+o.title,'#0d2027f5',colour,colour);
      continue;
    }
    ctx.save();ctx.translate(x,y);
    ctx.shadowColor='#001615c9';ctx.shadowBlur=6;ctx.shadowOffsetY=2;
    if(special){ctx.rotate(Math.PI/4);box(-r,-r,2*r,2*r,colour,'#432e13',3);ctx.rotate(-Math.PI/4)}
    else if(isHq){
      const fill=mode==='owners'?o.flag.base:colour;
      dot(0,0,r,fill,mode==='owners'?'#0b161a':'#122b25');ctx.shadowBlur=ctx.shadowOffsetY=0;
      ctx.fillStyle=mode==='owners'?o.flag.accent:'#113731';ctx.fillRect(-r*.45,-r*.55,2,r*1.1);ctx.fillRect(-r*.36,-r*.55,r*.86,r*.66);
    }else box(-r,-r,2*r,2*r,'#142e44ed',colour,2);
    ctx.shadowBlur=ctx.shadowOffsetY=0;
    if(!isHq&&roomy){ctx.fillStyle=special?'#352607':colour;ctx.font='bold '+(special?12:10)+'px Consolas,monospace';ctx.fillText(o.number,0,.8)}
    ctx.restore();
  }
  if(roomy&&scale<=2.4){
    for(const o of starts){
      if(o.group!=='hq')continue;
      const [x,y]=mark(o);
      if(x>=-5&&x<=width+5&&y>=-5&&y<=height+5)
        label(x,y+((o.lot.row===0||y<40)?23:-23),o.title,'#0d2926f5',colours.hq,mode==='owners'?o.flag.base:colours.hq);
    }
  }
}
// Chess-board coordinates along the grid, pinned to the view edges when the grid runs past them.
function rulers(){
  const cell=size*scale;
  if(cell<13)return;
  ctx.font='bold '+(cell>30?12:10)+'px Consolas,monospace';
  const top=bounds(sz(G.originZ)-11,11,height-11),bottom=bounds(sz(gridBottom)+11,11,height-11);
  const left=bounds(sx(G.originX)-12,12,width-12),right=bounds(sx(gridRight)+12,12,width-12);
  const chip=(x,y,text)=>{
    const w=Math.max(17,ctx.measureText(text).width+8);
    box(x-w/2,y-8,w,16,'#0a1a1fe6',null,4);ctx.fillStyle='#d7f3e8';ctx.fillText(text,x,y+.6);
  };
  for(let c=0;c<G.columns;c++){
    const x=sx(G.originX+(c+.5)*size);
    if(x<10||x>width-10)continue;
    const letter=String.fromCharCode(65+c);chip(x,top,letter);chip(x,bottom,letter);
  }
  for(let r=0;r<G.rows;r++){
    const y=sz(G.originZ+(r+.5)*size);
    if(y<22||y>height-22)continue;
    const n=String(G.rows-r);chip(left,y,n);chip(right,y,n);
  }
}
function overhead(o){
  if(o.kind==='neutral'&&!o.building&&!o.landmark)return;
  for(const p of placements(o)){
    const model=models[p.m];if(!model)continue;
    const colours=tint(model,o.flag);
    for(const b of model.top){
      ctx.fillStyle=paint(colours[b.c],b.y===0?.8:1);
      ctx.fillRect(sx(p.a.x+b.x),sz(p.a.z+b.z),scale+.5,scale+.5);
    }
  }
}
function draw(){
  scale=base*zoom;
  const offsetX=Math.max(0,N/2-width/(2*scale)+24/scale),offsetZ=Math.max(0,N/2-height/(2*scale)+24/scale);
  cx=bounds(cx,C.x-offsetX,C.x+offsetX);cz=bounds(cz,C.z-offsetZ,C.z+offsetZ);
  ctx.clearRect(0,0,width,height);
  const worldSize=N*scale,left=sx(S.x),top=sz(S.z);
  ctx.imageSmoothingEnabled=scale<1;
  ctx.drawImage(mode==='surface'?ink:mode==='owners'?dim:ramp,left,top,worldSize,worldSize);
  ctx.textAlign='center';ctx.textBaseline='middle';
  ctx.strokeStyle='#d7ebe4';ctx.lineWidth=1.5;ctx.strokeRect(left,top,worldSize,worldSize);
  const detail=scale>2.4&&mode!=='elevation';
  for(const o of items){
    const [x,y,w,d]=rectangle(o.lot);
    if(x>width||y>height||x+w<0||y+d<0)continue;
    if(mode==='owners'){
      if(o.owner){
        ctx.globalAlpha=detail?.42:.86;ctx.fillStyle=o.flag.base;ctx.fillRect(x,y,w,d);ctx.globalAlpha=1;
        if(o.group==='hq'&&!detail){ctx.fillStyle=o.flag.accent;ctx.fillRect(x+w*.3,y+d*.3,w*.4,d*.4)}
      }else if(o.group==='res'){
        ctx.strokeStyle='#bde2ffaa';ctx.lineWidth=1.5;ctx.setLineDash([4,3]);ctx.strokeRect(x+3,y+3,w-6,d-6);ctx.setLineDash([]);
      }
    }
    if(drawGrid){
      ctx.strokeStyle=mode==='owners'?'#0b161acc':'#17373099';ctx.lineWidth=.84;ctx.strokeRect(x,y,w,d);
      if(w>59&&mode!=='owners'){ctx.strokeStyle='#d5ecd447';ctx.lineWidth=.85;ctx.strokeRect(x+.85,y+.85,w-1.7,d-1.7)}
      if(w>86){ctx.font='bold 11px Consolas,monospace';
        box(x+w/2-20,y+d-16,40,14,'#0a2124bf',null,3);ctx.fillStyle='#e8f2ed';ctx.fillText(o.label,x+w/2,y+d-8)}
    }
    if(o.group==='plot'&&!o.owner&&drawGrid&&mode!=='owners'){
      dot(sx(o.a.x+.5),sz(o.a.z+.5),w>43?2.2:1.4,'#eef8debd','#24453473');
    }
    if(detail)overhead(o);
    if(o.mine){
      ctx.lineWidth=2;ctx.setLineDash([5,4]);ctx.strokeStyle='#ffffff';ctx.strokeRect(x+2,y+2,w-4,d-4);
      ctx.lineDashOffset=4.5;ctx.strokeStyle='#0b161a';ctx.strokeRect(x+2,y+2,w-4,d-4);ctx.setLineDash([]);ctx.lineDashOffset=0;
    }
    if(highlight&&o.owner?.id===highlight&&!o.mine){ctx.strokeStyle='#fff6';ctx.lineWidth=3;ctx.strokeRect(x+1.5,y+1.5,w-3,d-3)}
    if(o===selected){
      ctx.fillStyle='#ffeaa027';ctx.fillRect(x,y,w,d);
      ctx.strokeStyle='#15251fe0';ctx.lineWidth=4;ctx.strokeRect(x+1,y+1,w-2,d-2);
      ctx.strokeStyle='#ffffef';ctx.lineWidth=2;ctx.strokeRect(x+1,y+1,w-2,d-2);
    }
  }
  mapSymbols();rulers();
  if(selected===lobby&&lobby){const [x,y]=mark(lobby);ctx.beginPath();ctx.arc(x,y,13,0,Math.PI*2);ctx.lineWidth=2;ctx.strokeStyle='#fff';ctx.stroke()}
  const units=[8,16,32,48,96,192].filter(n=>n*scale<=107).pop()||4;
  $('rulerText').textContent=units+' бл.';$('ruler').style.width=units*scale+'px';
  $('zoom').textContent=Math.round(zoom*100)+'%';
  $('scaleKey').innerHTML=mode==='elevation'?'Y '+low+'<span id="gradient"></span>'+high:'Участок '+size+' × '+size+' · A1 на юго-западе';
}
function legend(){
  const keys=$('keys');keys.replaceChildren();
  const key=(cls,text,colour)=>{const s=el('span');const i=el('i',cls);if(colour)i.style.background=colour;s.append(i,text);keys.append(s)};
  if(mode!=='owners'){
    key('hq','Штабы');key('res','Резерв');key('special','Особые');key('plot','Земли');if(lobby)key('lobby','Лобби');
    if(live.viewer)key('mine','Ваши земли');
    return;
  }
  const shown=live.players.slice(0,7);
  for(const p of shown){const f=flags.get(p.flag)||NEUTRAL;key('swatch',p.name+' · '+p.count,f.base)}
  if(live.players.length>shown.length)keys.append(el('span',null,'ещё '+(live.players.length-shown.length)));
  if(!live.players.length)keys.append(el('span',null,live.season?'Пока никто не владеет землёй':'Сезон ещё не запущен'));
  if(live.viewer)key('mine','Ваши земли');
}
function resize(){
  width=map.clientWidth;height=map.clientHeight;
  if(!width||!height)return;
  const ratio=Math.min(2,window.devicePixelRatio||1);
  map.width=Math.round(width*ratio);map.height=Math.round(height*ratio);
  ctx.setTransform(ratio,0,0,ratio,0,0);
  base=(Math.min(width,height)-(width>520?66:48))/N;draw();
}
function zoomAt(factor,x=width/2,y=height/2){
  const next=bounds(zoom*factor,1,12),s=base*next;
  cx=ux(x)-(x-width/2)/s;cz=uz(y)-(y-height/2)/s;zoom=next;draw();
}
function fit(){zoom=1;cx=C.x;cz=C.z;draw()}
function focus(){cx=selected.a.x;cz=selected.a.z;zoom=bounds(3.6/base,2.5,12);draw()}

// ------------------------------------------------------------------ panel
function miniature(o){
  const canvas=$('mini'),c=canvas.getContext('2d');
  c.clearRect(0,0,canvas.width,canvas.height);
  const parts=o===lobby?[{m:'empty',a:o.a}]:placements(o),origin=parts[0].a,blocks=[];
  for(const p of parts){
    const model=models[p.m];if(!model)continue;
    const colours=tint(model,o===lobby?NEUTRAL:o.flag),dx=p.a.x-origin.x,dy=p.a.y-origin.y,dz=p.a.z-origin.z;
    for(const b of model.tiles)blocks.push({x:b.x+dx,y:b.y+dy,z:b.z+dz,col:colours[b.c]});
  }
  if(!blocks.length)return;
  blocks.sort((a,b)=>a.y-b.y||b.z-a.z||b.x-a.x);
  const px=b=>b.z*.52-b.x*.85,py=b=>-(b.z*.85+b.x*.52)*.48-b.y*.88;
  let left=Infinity,right=-Infinity,top=Infinity,bot=-Infinity;
  for(const b of blocks){const X=px(b),Y=py(b);left=Math.min(left,X);right=Math.max(right,X);top=Math.min(top,Y);bot=Math.max(bot,Y)}
  const s=Math.min(282/(right-left+1.37),207/(bot-top+1.54));
  c.save();c.translate(150-(right+left)*s/2,110-(bot+top+.88)*s/2);c.scale(s,s);
  const diamond=(x,y,p,q,col)=>{
    c.beginPath();c.moveTo(x,y);c.lineTo(x+p[0],y+p[1]);c.lineTo(x+p[0]+q[0],y+p[1]+q[1]);c.lineTo(x+q[0],y+q[1]);c.closePath();
    c.fillStyle=c.strokeStyle=col;c.lineWidth=.045;c.fill();c.stroke();
  };
  for(const b of blocks){
    const x=px(b)-.165,y=py(b)+.329;
    diamond(x,y,[-.52,-.408],[0,.88],paint(b.col,.62));
    diamond(x,y,[.85,-.25],[0,.88],paint(b.col,.84));
    diamond(x,y,[-.52,-.408],[.85,-.25],paint(b.col,1.09));
  }
  c.restore();
}
function fact(name,value,swatch){
  const li=el('li');li.append(el('b',null,name));
  const v=el('span','chip');
  if(swatch){const i=el('i','swatch');i.style.background=swatch;v.append(i)}
  v.append(value);li.append(v);$('facts').append(li);
}
function selection(o,redraw=true){
  selected=o;
  $('title').textContent=o.title;$('kind').textContent=o.tag;$('kind').style.color=colours[o.group];
  $('description').textContent=o.note;$('facts').replaceChildren();
  $('xyz').textContent=coords(o.a);
  $('xyzLabel').textContent=(o===lobby?'Точка входа':o.lot?.reserveNumber?'Основание штаба':'Основание')+' · X Y Z';
  $('selectedId').textContent=o===lobby?'Вход в мир':'Участок '+o.label+(o.group==='plot'&&!o.building&&!o.owner?' · площадка под застройку':'');
  $('copyText').textContent='Копировать';
  if(o!==lobby){
    if(o.owner)fact('Владелец',o.owner.name+(o.mine?' · вы':''),o.flag.base);
    else if(o.group!=='res')fact('Владелец','нет');
    if(o.kind==='hq')fact('Корпус',o.building?o.building.name+', '+o.building.level+' уровень':'не построен');
    else if(o.building)fact('Здание',o.building.name+', '+o.building.level+' уровень');
    if(o.building){
      const places=guide.levels[o.building.level-1]?.places;
      const busy=o.workers.filter(w=>w.working);
      fact('Рабочие места',busy.length+' из '+places);
    }
    if(o.workers.length){
      const names=o.workers.map(w=>w.name+(w.working?'':' (отдыхает)'));
      fact(o.kind==='hq'?'В штабе':'Работают',names.join(', '));
    }
  }
  const second=$('second');
  if(o===lobby)second.textContent='Внутри границы мира';
  else if(o.kind==='hq'&&o.lot.hqWorkstationAnchor)second.innerHTML='Корпус <code>'+coords(o.lot.hqWorkstationAnchor)+'</code>';
  else if(o.group==='special'&&models[o.landmark]){
    const e=models[o.landmark].entry;second.innerHTML='Вход <code>'+coords({x:o.a.x+e[0],y:o.a.y+e[1],z:o.a.z+e[2]})+'</code>';
  }else second.textContent='Соседей по стороне — '+o.lot.neighbors;
  miniature(o);
  for(const row of $('list').children)row.classList.toggle('current',row.dataset.id===o.id);
  if(redraw)draw();
}
function choose(o,scroll=false){
  highlight=null;selection(o,false);$('tip').hidden=true;
  if(zoom>1){cx=o.a.x;cz=o.a.z}
  draw();
  if(scroll&&window.matchMedia('(max-width:845px)').matches)document.querySelector('.tools').scrollIntoView({block:'start'});
}
function row(t,badgeText,badgeClass,title,line,right,onclick,id){
  const button=el('button','result'+(t&&t===selected?' current':''));button.dataset.id=id||t?.id||'';
  const badge=el('span','sym '+badgeClass,badgeText);
  const text=el('div');text.append(el('b',null,title),el('code',null,line));
  button.append(badge,text,el('em',null,right));button.onclick=onclick;
  return [button,badge];
}
function list(){
  const query=normalize($('search').value),box=$('list');
  for(const key of ['special','starts','holders','all']){
    const on=!query&&filter===key;$(key).classList.toggle('active',on);$(key).setAttribute('aria-pressed',on);
  }
  box.replaceChildren();
  if(!query&&filter==='holders'){
    if(!live.players.length)box.append(el('p',null,live.season?'Пока никто не владеет землёй.':'Сезон ещё не запущен.'));
    for(const p of live.players){
      const f=flags.get(p.flag)||NEUTRAL,hq=items.find(o=>o.kind==='hq'&&o.owner?.id===p.id);
      const [button,badge]=row(null,p.rank?'#'+p.rank:'',' owner',p.name+(p.id===live.viewer?' · вы':''),
        plural(p.count,'участок','участка','участков')+' · '+plural(p.buildings,'здание','здания','зданий'),
        hq?hq.label:'',()=>{if(hq)choose(hq,true);highlight=p.id;if(mode!=='owners')setMode('owners');else draw()},'owner-'+p.id);
      badge.style.background=f.base;badge.style.color=f.accent;
      box.append(button);
    }
    box.scrollTop=0;return;
  }
  const group=filter==='special'?sites:filter==='starts'?starts:items;
  const exact=query?byLabel.get(query):null;
  const rows=query?[...(exact?[exact]:[]),...all.filter(t=>t!==exact&&t.search.includes(query))]:group;
  if(!rows.length)box.append(el('p',null,'Участок не найден. Попробуйте M12, имя или название.'));
  for(const t of rows){
    const line=t.owner?t.owner.name+(t.building&&t.group!=='plot'&&t.group!=='own'?' · '+t.building.name:''):coords(t.a);
    const [button,badge]=row(t,t.group==='plot'||t.group==='own'?t.label:t.number,t.group,t.title,line,
      t===lobby||t.group==='plot'||t.group==='own'?'':t.label,()=>choose(t,true));
    if(t.owner&&(t.group==='plot'||t.group==='own')){badge.style.borderColor=t.flag.base}
    box.append(button);
  }
  box.scrollTop=0;
}
function locate(x,z){
  const col=Math.floor((x-G.originX)/size),row=Math.floor((z-G.originZ)/size);
  if(col<0||col>=G.columns||row<0||row>=G.rows)return null;
  return byCell.get(row*G.columns+col);
}
function hit(x,y){
  if(lobby){const [u,v]=mark(lobby);if(Math.hypot(u-x,v-y)<10)return lobby}
  return locate(ux(x),uz(y));
}
function tip(x,y){
  const o=hit(x,y),t=$('tip'),X=Math.floor(ux(x)),Z=Math.floor(uz(y)),ii=(Z-S.z)*N+X-S.x;
  if(X<S.x||X>=S.x+N||Z<S.z||Z>=S.z+N){t.hidden=true;return}
  let head='Внутри границы мира';
  if(o===lobby)head='Лобби';
  else if(o){
    head=o.label+' · '+(o.group==='plot'||o.group==='own'?(o.building?o.title:'участок'):o.title);
    if(o.owner&&o.group!=='hq')head+=' · '+o.owner.name;
  }
  t.textContent=head+'\nX '+X+'   Y '+h[ii]+'   Z '+Z+(survey?' · рельеф'+(depth[ii]?' + '+depth[ii]+' бл. '+(material[ii]===1?'воды':'лавы'):''):'');
  t.hidden=false;
  t.style.left=Math.max(4,x+14+t.offsetWidth>width?x-t.offsetWidth-10:x+14)+'px';
  t.style.top=Math.max(4,y+20+t.offsetHeight>height?y-t.offsetHeight-12:y+20)+'px';
}

// ------------------------------------------------------------------ input
const pointers=new Map();
let dragged=false,anchor,lastGap;
const position=e=>[e.clientX-map.getBoundingClientRect().left,e.clientY-map.getBoundingClientRect().top];
const gap=()=>{const [[a,b],[c,d]]=[...pointers.values()];return [Math.hypot(a-c,b-d),(a+c)/2,(b+d)/2]};
map.onpointerdown=e=>{
  if(e.button!==0)return;
  map.setPointerCapture(e.pointerId);pointers.set(e.pointerId,position(e));$('tip').hidden=true;
  if(pointers.size===1){anchor=position(e);dragged=false}
  if(pointers.size===2){lastGap=gap()[0];dragged=true}
};
map.onpointermove=e=>{
  const [x,y]=position(e);
  if(!pointers.has(e.pointerId)){if(e.pointerType!=='touch')tip(x,y);return}
  const [u,v]=pointers.get(e.pointerId);pointers.set(e.pointerId,[x,y]);
  if(pointers.size===2){const [g,a,b]=gap();if(lastGap>0)zoomAt(g/lastGap,a,b);lastGap=g;return}
  if(Math.hypot(x-anchor[0],y-anchor[1])>4)dragged=true;
  if(dragged){cx-=(x-u)/scale;cz-=(y-v)/scale;draw()}
};
map.onpointerleave=()=>{$('tip').hidden=true};
map.onpointerup=e=>{
  if(!pointers.delete(e.pointerId)||dragged)return;
  const o=hit(...position(e));if(o)choose(o);
};
map.onlostpointercapture=map.onpointercancel=e=>pointers.delete(e.pointerId);
map.onwheel=e=>{e.preventDefault();$('tip').hidden=true;zoomAt(Math.exp(-bounds(e.deltaY*(e.deltaMode?22:1),-180,180)*.0028),...position(e))};
map.ondblclick=e=>zoomAt(1.8,...position(e));
map.onkeydown=e=>{
  const arrows={ArrowLeft:[-1,0],ArrowRight:[1,0],ArrowUp:[0,-1],ArrowDown:[0,1]};
  if(e.key in arrows){
    const [dx,dz]=arrows[e.key],p=selected?.lot||lots[0];
    choose(byCell.get(bounds(p.row+dz,0,G.rows-1)*G.columns+bounds(p.col+dx,0,G.columns-1)));
  }else if(e.key==='Home')fit();
  else if(e.key==='+'||e.key==='=')zoomAt(1.4);
  else if(e.key==='-')zoomAt(1/1.4);
  else if(e.key==='Enter')focus();
  else return;
  e.preventDefault();
};
$('plus').onclick=()=>zoomAt(1.5);$('minus').onclick=()=>zoomAt(1/1.5);
$('fit').onclick=fit;$('focus').onclick=()=>{focus();map.scrollIntoView({block:'nearest'})};
function setMode(key){
  mode=key;
  for(const k of ['surface','elevation','owners'])$(k).setAttribute('aria-pressed',String(k===key));
  legend();draw();
}
for(const key of ['surface','elevation','owners'])$(key).onclick=()=>setMode(key);
$('grid').onclick=()=>{drawGrid=!drawGrid;$('grid').setAttribute('aria-pressed',String(drawGrid));draw()};
for(const key of ['special','starts','holders','all'])$(key).onclick=()=>{filter=key;$('search').value='';list()};
$('search').oninput=list;
$('search').onkeydown=e=>{if(e.key==='Enter')$('list').querySelector('button')?.click()};
let copied;
$('copy').onclick=async()=>{
  try{await navigator.clipboard.writeText([selected.a.x,selected.a.y,selected.a.z].join(' '));$('copyText').textContent='Скопировано'}
  catch{const range=document.createRange();range.selectNodeContents($('xyz'));const s=getSelection();s.removeAllRanges();s.addRange(range);$('copyText').textContent='Выделено'}
  clearTimeout(copied);copied=setTimeout(()=>{$('copyText').textContent='Копировать'},1800);
};

// ------------------------------------------------------------------ live season
async function poll(){
  try{
    const r=await fetch(page.state+'?since='+(live.revision||''),{credentials:'same-origin',cache:'no-store'});
    if(!r.ok)throw Error(r.status);
    const s=await r.json();
    $('phase').textContent=s.season?s.phase.name+(s.revision?' · ревизия '+s.revision:''):'Сезон не запущен';
    if(!s.unchanged){
      live=s;apply();
      window.dispatchEvent(new CustomEvent('atlas:mine',{detail:live.mine||[]}));
      if(!selected){
        selected=items.find(o=>o.mine&&o.kind==='hq')||starts.find(o=>o.group==='hq')||sites[0]||items[0];
        selection(selected);
      }
    }
    const now=new Date();
    $('live').className='';$('live').textContent='Данные сезона на '+now.toLocaleTimeString('ru-RU')+'. Обновляются сами каждые 15 секунд.';
  }catch{
    $('live').className='stale';$('live').textContent='Нет связи с сезоном. Показаны последние полученные данные.';
  }
  setTimeout(poll,document.hidden?60000:15000);
}
for(const o of items)describe(o);
apply();
ready=true;
resize();
new ResizeObserver(resize).observe(map);
await poll();
})();

// ------------------------------------------------------------------ heroes and buildings
function renderGuide(){
  const g=JSON.parse(document.getElementById('atlas-guide').textContent);
  const $=id=>document.getElementById(id);
  const el=(tag,cls,text)=>{const e=document.createElement(tag);if(cls)e.className=cls;if(text!=null)e.textContent=text;return e};
  const statColour=['#6fb7ff','#ffb35c','#ff8fc0','#8be07a'];
  const num=v=>v.toLocaleString('ru-RU',{maximumFractionDigits:3});
  const byType=new Map(g.buildings.map(b=>[b.type,b]));
  let level=1,rarity='all',mine=new Set();
  function figure(hero){
    const canvas=el('canvas');canvas.width=16;canvas.height=32;
    canvas.setAttribute('role','img');canvas.setAttribute('aria-label','Скин: '+hero.name);
    if(!hero.skin)return canvas;
    const img=new Image();
    img.onload=()=>{
      const c=canvas.getContext('2d'),aw=hero.slim?3:4,d=(sx,sy,w,h2,dx,dy)=>c.drawImage(img,sx,sy,w,h2,dx,dy,w,h2);
      d(8,8,8,8,4,0);d(20,20,8,12,4,8);d(44,20,aw,12,4-aw,8);d(36,52,aw,12,12,8);d(4,20,4,12,4,20);d(20,52,4,12,8,20);
      d(40,8,8,8,4,0);d(20,36,8,12,4,8);d(44,36,aw,12,4-aw,8);d(52,52,aw,12,12,8);d(4,36,4,12,4,20);d(4,52,4,12,8,20);
    };
    img.src=hero.skin;
    return canvas;
  }
  function heroes(){
    const box=$('heroes');box.replaceChildren();
    for(const hero of g.heroes){
      if(rarity!=='all'&&hero.rarity!==rarity)continue;
      const card=el('article','hero'),info=el('div');
      const h=el('h4',null,hero.name);h.append(el('span','rarity r-'+hero.rarity,hero.rarityName));
      const sub=el('p','sub',hero.subject||'Персонаж журнала');
      if(mine.has(hero.id))sub.append(el('span','badge','у вас в игре'));
      info.append(h,sub);
      g.stats.forEach((s,i)=>{
        const line=el('div','stat'),bar=el('div','bar'),fill=el('span');
        fill.style.width=(100*hero.stats[i]/10)+'%';fill.style.background=statColour[i];bar.append(fill);
        line.append(el('span',null,s.name),bar,el('b',null,hero.stats[i]));info.append(line);
      });
      const best=el('p','best');best.append('Лучше всего: ',el('b',null,byType.get(hero.best).name),' · '+num(hero.income[hero.best][0])+' К/сутки на 1 уровне');
      info.append(best);
      card.append(figure(hero),info);
      box.append(card);
    }
  }
  function weights(){
    const t=$('buildings');t.replaceChildren();
    const head=el('tr');head.append(el('th',null,'Здание'));
    g.stats.forEach(s=>head.append(el('th',null,s.name)));
    head.append(el('th',null,'Лучшие герои (1 уровень)'));t.append(head);
    for(const b of g.buildings){
      const tr=el('tr');tr.append(el('td',null,b.name));
      b.weights.forEach((w,i)=>{
        const td=el('td','w'),bar=el('div','wbar'),fill=el('span');
        fill.style.width=Math.max(2,w*.9)+'px';fill.style.background=statColour[i];fill.style.opacity=w?1:.25;
        bar.append(fill,w+'%');td.append(bar);tr.append(td);
      });
      const top=[...g.heroes].sort((a,c)=>c.income[b.type][0]-a.income[b.type][0]).slice(0,3);
      tr.append(el('td',null,top.map(x=>x.name+' '+num(x.income[b.type][0])).join(' · ')));
      t.append(tr);
    }
  }
  function matrix(){
    const t=$('matrix');t.replaceChildren();
    const head=el('tr');head.append(el('th',null,'Герой'));
    g.buildings.forEach(b=>head.append(el('th','num',b.name)));t.append(head);
    const values=g.heroes.flatMap(x=>g.buildings.map(b=>x.income[b.type][level-1])),max=Math.max(...values);
    const lead=new Map(g.buildings.map(b=>[b.type,Math.max(...g.heroes.map(x=>x.income[b.type][level-1]))]));
    for(const hero of g.heroes){
      if(rarity!=='all'&&hero.rarity!==rarity)continue;
      const tr=el('tr',mine.has(hero.id)?'mine':null),who=el('td','who');
      who.append(hero.name+' ',el('span','rarity r-'+hero.rarity,hero.rarityName));tr.append(who);
      const best=Math.max(...g.buildings.map(b=>hero.income[b.type][level-1]));
      for(const b of g.buildings){
        const v=hero.income[b.type][level-1],td=el('td',null,num(v));
        td.style.background='hsla(160,65%,'+(14+30*v/max)+'%,'+(0.25+0.6*v/max)+')';
        if(v===best)td.classList.add('top');
        if(v===lead.get(b.type))td.classList.add('lead');
        td.title=hero.name+' в здании «'+b.name+'», '+level+' уровень: '+num(v)+' К/сутки';
        tr.append(td);
      }
      t.append(tr);
    }
  }
  function tables(){
    const fill=(id,head,rows)=>{
      const t=$(id);t.replaceChildren();const tr=el('tr');
      head.forEach(([h,cls])=>tr.append(el('th',cls,h)));t.append(tr);
      for(const r of rows){const row=el('tr');r.forEach((v,i)=>row.append(el('td',head[i][1],v)));t.append(row)}
    };
    fill('levels',[['Уровень'],['Цена','num'],['Мест','num'],['Доход','num'],['Наценка','num']],
      g.levels.map(l=>[l.level,l.cost+' К',l.places,'×'+(l.productivity/100).toLocaleString('ru-RU'),'+'+l.value+' К']));
    fill('rarities',[['Редкость'],['Сумма очков','num'],['Максимум навыка','num']],
      g.rarities.map(r=>[r.name,r.budget,r.cap]));
    const lm=$('landmarks');lm.replaceChildren();
    for(const l of g.landmarks){const d=el('div');d.append(el('b',null,l.name),el('span',null,l.note));lm.append(d)}
  }
  const switches=(id,options,current,onpick)=>{
    const box=$(id);box.replaceChildren();
    for(const [value,text] of options){
      const b=el('button',null,text);b.setAttribute('aria-pressed',String(value===current()));
      b.onclick=()=>{onpick(value);for(const x of box.children)x.setAttribute('aria-pressed',String(x===b))};box.append(b);
    }
  };
  switches('rarityFilter',[['all','Все'],...g.rarities.map(r=>[r.id,r.name])],()=>rarity,v=>{rarity=v;heroes();matrix()});
  switches('levelSwitch',g.levels.map(l=>[l.level,l.level+' уровень']),()=>level,v=>{level=v;matrix()});
  heroes();weights();matrix();tables();
  // Heroes the viewer has in the season are marked once the live state arrives.
  window.addEventListener('atlas:mine',e=>{mine=new Set(e.detail);heroes();matrix()});
}
