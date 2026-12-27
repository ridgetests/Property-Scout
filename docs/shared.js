// Used by every Scout page: storage, passcode, the ink map and small helpers.
// Each page supplies its own load(), called once the passcode is right.
// Storage can be blocked or full (private mode). Never let that stop the app.
const LS = { getItem(k){try{return localStorage.getItem(k)}catch(e){return null}},
  setItem(k,v){try{localStorage.setItem(k,v)}catch(e){toast('Could not save on this phone')}},
  removeItem(k){try{localStorage.removeItem(k)}catch(e){}} };
const esc = t => String(t==null?'':t).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

// ---- The plan: Scout's own map, drawn like an architect's drawing from the building and
// plot outlines it already holds (docs/plan.dat, made by build_plan.py). No map service.
const HOME_LL=[51.1918,-0.8054], SCHOOL_LL=[51.2020,-0.8144], SCHOOL_REACH_M=4350, INK='#151515', RED='#E8412C', PAPER='#FBFBF8';
let PLAN=null;
const merc=(lat,lng)=>{ const f=lat*Math.PI/180; return [(lng+180)/360, (1-Math.log(Math.tan(f)+1/Math.cos(f))/Math.PI)/2]; };
async function loadPlan(){
  if(!('DecompressionStream' in window)) throw new Error('no gzip');
  const res=await fetch('plan.dat?v=1'); if(!res.ok) throw new Error('no plan');
  const buf=await new Response(res.body.pipeThrough(new DecompressionStream('gzip'))).arrayBuffer();
  const dv=new DataView(buf); if(dv.getUint32(0,true)!==0x314E4C50) throw new Error('bad plan');
  const nB=dv.getInt32(4,true), nQ=dv.getInt32(8,true), lat0=dv.getInt32(12,true), lng0=dv.getInt32(16,true);
  const [X0,Y0]=merc(lat0/1e5,lng0/1e5); let o=20;
  const CELL=1/32768, cells=new Map();          // index by map square, so a tile only looks at what is in it
  const layer=(n,tag)=>{
    const cnt=new Uint16Array(buf.slice(o,o+2*n)); o+=2*n;
    const st=new Uint16Array(buf.slice(o,o+4*n)); o+=4*n;
    let tot=0; for(let i=0;i<n;i++) tot+=cnt[i];
    const sp=new Int16Array(buf.slice(o,o+4*(tot-n))); o+=4*(tot-n);
    const off=new Uint32Array(n+1), xy=new Float32Array(2*tot), bb=new Float32Array(4*n);
    let v=0, k=0;
    for(let i=0;i<n;i++){
      off[i]=v; let la=st[2*i], lo=st[2*i+1], x0=9,y0=9,x1=-9,y1=-9;
      for(let j=0;j<cnt[i];j++){
        if(j){ la+=sp[k++]; lo+=sp[k++]; }
        const m=merc((lat0+la)/1e5,(lng0+lo)/1e5), x=m[0]-X0, y=m[1]-Y0;
        xy[2*v]=x; xy[2*v+1]=y; v++;
        if(x<x0)x0=x; if(x>x1)x1=x; if(y<y0)y0=y; if(y>y1)y1=y;
      }
      bb.set([x0,y0,x1,y1],4*i);
      for(let cx=Math.floor(x0/CELL);cx<=Math.floor(x1/CELL);cx++) for(let cy=Math.floor(y0/CELL);cy<=Math.floor(y1/CELL);cy++){
        const key=tag+cx+','+cy; let a=cells.get(key); if(!a) cells.set(key,a=[]); a.push(i); }
    }
    off[n]=v; return {n,off,xy,bb,seen:new Uint32Array(n)};
  };
  const b=layer(nB,'b'), q=layer(nQ,'q'), cls=new Uint8Array(buf.slice(o,o+nQ));
  PLAN={b,q,cls,X0,Y0,CELL,cells,stamp:0};
}
function planTile(ctx,c,size){
  const P=PLAN, n=2**c.z, s=size*n, tx=c.x/n-P.X0, ty=c.y/n-P.Y0, w=1/n, stamp=++P.stamp, dpr=size/256;
  const each=(L,tag,fn)=>{
    for(let cx=Math.floor(tx/P.CELL);cx<=Math.floor((tx+w)/P.CELL);cx++) for(let cy=Math.floor(ty/P.CELL);cy<=Math.floor((ty+w)/P.CELL);cy++){
      const a=P.cells.get(tag+cx+','+cy); if(!a) continue;
      for(let t=0;t<a.length;t++){ const i=a[t]; if(L.seen[i]===stamp) continue; L.seen[i]=stamp;
        const bx=L.bb[4*i], by=L.bb[4*i+1], ex=L.bb[4*i+2], ey=L.bb[4*i+3];
        if(ex<tx||bx>tx+w||ey<ty||by>ty+w) continue;
        if(c.z>12&&(ex-bx)*s<.7&&(ey-by)*s<.7) continue;   // too small to see at this zoom
        fn(i); } } };
  const trace=(L,i)=>{ let j=L.off[i], e=L.off[i+1]; ctx.moveTo((L.xy[2*j]-tx)*s,(L.xy[2*j+1]-ty)*s);
    for(j++;j<e;j++) ctx.lineTo((L.xy[2*j]-tx)*s,(L.xy[2*j+1]-ty)*s); ctx.closePath(); };
  ctx.fillStyle=PAPER; ctx.fillRect(0,0,size,size);
  const lines=[]; ctx.beginPath();
  // plot lines only once you are close enough to read them; small plots closer still
  each(P.q,'q',i=>{ if(P.cls[i]===3) trace(P.q,i); if(c.z>=15||(c.z>=12&&P.cls[i]>(c.z>=14?0:1))) lines.push(i); });
  ctx.fillStyle='#F3F3EE'; ctx.fill();                 // fields
  if(lines.length){ ctx.beginPath(); for(const i of lines) trace(P.q,i);
    ctx.strokeStyle=`rgba(21,21,21,${c.z>=15?.3:c.z>=13?.22:.16})`; ctx.lineWidth=(c.z>=16?.8:.5)*dpr; ctx.stroke(); }
  ctx.beginPath();                                      // buildings: far out, a dot each is enough
  if(c.z<=12){ const m=c.z===12?1.1*dpr:.8*dpr; each(P.b,'b',i=>ctx.rect((P.b.bb[4*i]-tx)*s,(P.b.bb[4*i+1]-ty)*s,Math.max(m,(P.b.bb[4*i+2]-P.b.bb[4*i])*s),Math.max(m,(P.b.bb[4*i+3]-P.b.bb[4*i+1])*s))); }
  else each(P.b,'b',i=>trace(P.b,i));
  ctx.fillStyle=INK; ctx.fill();
}
function baseMap(){
  const map = L.map('map',{zoomControl:false,attributionControl:false,minZoom:11,maxZoom:18,zoomSnap:.5,maxBounds:[[51.05,-1.02],[51.35,-.5]]}).setView(HOME_LL,13);
  loadPlan().then(()=>{
    // each square is drawn in its own turn, so the map stays responsive while you drag it
    const Plan=L.GridLayer.extend({createTile(c,done){ const t=document.createElement('canvas'), d=Math.min(2,window.devicePixelRatio||1), z=this.getTileSize().x;
      t.width=t.height=z*d; setTimeout(()=>{ planTile(t.getContext('2d'),c,z*d); done(null,t); },0); return t; }});
    new Plan({minZoom:11,maxZoom:18,updateWhenIdle:true,keepBuffer:1}).addTo(map); document.getElementById('map').dataset.plan='1';
  }).catch(()=>{ // old phones, or the plan didn't load: fall back to a stock map
    L.tileLayer('https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png',{maxZoom:18}).addTo(map); document.getElementById('map').dataset.plan='0'; });
  const lab=(ll,cls,txt,w,h,ay)=>L.marker(ll,{interactive:false,keyboard:false,icon:L.divIcon({className:'',html:`<div class="plab ${cls}" style="width:${w}px">${txt}</div>`,iconSize:[w,h],iconAnchor:[w/2,ay==null?h/2:ay]})});
  [1,2,3].forEach(k=>{ const m=1609.344*k;           // how far from your door
    L.circle(HOME_LL,{radius:m,color:RED,weight:1,dashArray:'5 5',fill:false,interactive:false}).addTo(map);
    lab([HOME_LL[0]+m*.866/111320, HOME_LL[1]+m*.5/(111320*Math.cos(HOME_LL[0]*Math.PI/180))],'ring',k+' MI',40,18).addTo(map); });
  L.marker(HOME_LL,{interactive:false,keyboard:false,zIndexOffset:5e5,icon:L.divIcon({className:'',html:'<div class="you"></div><div class="youlab" style="margin:-22px 0 0 -4px;width:22px">YOU</div>',iconSize:[14,14],iconAnchor:[7,7]})}).addTo(map);
  // Weydon School and how far last year's offers reached
  L.circle(SCHOOL_LL,{radius:SCHOOL_REACH_M,color:INK,weight:1.5,dashArray:'2 6',fill:false,interactive:false}).addTo(map);
  lab([SCHOOL_LL[0]+SCHOOL_REACH_M/111320, SCHOOL_LL[1]],'ring reach','WEYDON REACH',104,18).addTo(map);
  L.marker(SCHOOL_LL,{interactive:false,keyboard:false,zIndexOffset:0,icon:L.divIcon({className:'',html:'<div class="school"></div><div class="youlab" style="margin:-22px 0 0 -18px;width:50px">WEYDON</div>',iconSize:[12,12],iconAnchor:[6,6]})}).addTo(map);
  L.control.scale({metric:false,imperial:true,position:'bottomleft',maxWidth:110}).addTo(map);
  const N=L.control({position:'topright'}); N.onAdd=()=>{ const d=L.DomUtil.create('div','north'); d.textContent='N'; d.setAttribute('aria-hidden','true'); return d; }; N.addTo(map);
  return map;
}

function compass(p){ const dy=p.lat-HOME_LL[0], dx=(p.lng-HOME_LL[1])*Math.cos(HOME_LL[0]*Math.PI/180);
  return ['east','north-east','north','north-west','west','south-west','south','south-east'][Math.round(((Math.atan2(dy,dx)*180/Math.PI)+360)%360/45)%8]; }

function tileXY(lat,lng,z){const n=2**z,xf=(lng+180)/360*n,yr=lat*Math.PI/180,yf=(1-Math.asinh(Math.tan(yr))/Math.PI)/2*n;return {x:Math.floor(xf),y:Math.floor(yf),fx:xf-Math.floor(xf),fy:yf-Math.floor(yf)};}
function tileImg(z,x,y){return `https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/${z}/${y}/${x}`;}
function tileGW(lat,z){return 256*156543.03392*Math.cos(lat*Math.PI/180)/(2**z);}

function _h(s){let h=5381;for(let i=0;i<s.length;i++)h=((h*33)^s.charCodeAt(i))>>>0;return h;}
const PASS_H=4157867882;
function unlock(){
  const v=document.getElementById('pc').value;
  if(_h(v)===PASS_H){ LS.setItem('ps_auth', String(PASS_H));
    document.getElementById('lock').style.display='none';
    if(!window._booted){window._booted=true; load();} }
  else { document.getElementById('lockerr').style.display='block'; }
}
function _gate(){
  if(LS.getItem('ps_auth')===String(PASS_H)){
    document.getElementById('lock').style.display='none'; window._booted=true; load();
  } else {
    document.getElementById('lock').style.display='flex';
    setTimeout(()=>{const e=document.getElementById('pc'); if(e) e.focus();},100);
  }
}

const k = n => n>=1e6 ? '£'+(n/1e6).toFixed(1)+'m' : '£'+Math.round(n/1000)+'k';

let toastT;
function toast(m,undo){ const t=document.getElementById('toast'); t.textContent=m;
  if(undo){ const b=document.createElement('button'); b.textContent='Undo'; b.onclick=()=>{undo();t.classList.remove('show');}; t.appendChild(b); }
  t.classList.add('show'); clearTimeout(toastT); toastT=setTimeout(()=>t.classList.remove('show'),undo?6000:2200); }


// ---- The bar at the bottom of every page
const ICON={homes:'<path d="M3 11 12 3l9 8M5 9.5V21h14V9.5M10 21v-6h4v6"/>',sleepers:'<path d="M3 3h18v18H3zM8 13h7v5H8z" /><path d="M8 13l3.5-3L15 13"/>',
  barns:'<path d="M3 21V9l9-6 9 6v12zM8 21v-8h8v8M8 13l8 8M16 13l-8 8"/>',saved:'<path d="m12 3 2.7 6 6.3.7-4.7 4.3 1.3 6.4L12 17.2l-5.6 3.2 1.3-6.4L3 9.7 9.3 9z"/>'};
const listOf=key=>{ try{ return JSON.parse(LS.getItem(key)||'[]')||[]; }catch(e){ return []; } };
function tabBar(on){
  let n=document.querySelector('.tabs'); if(!n){ n=document.createElement('nav'); n.className='tabs'; n.setAttribute('aria-label','Main'); document.body.appendChild(n); }
  const news=typeof T!=='undefined'?T.fresh().length:0, saved=['ps_shortlist','ps_sleep_short','ps_barn_short'].reduce((t,key)=>t+listOf(key).length,0);
  n.innerHTML=[['homes','Homes','index.html'],['sleepers','Sleepers','sleepers.html'],['barns','Barns','barns.html'],['saved','Saved','index.html#saved']].map(([id,name,href])=>
    `<a href="${href}" ${id===on?'aria-current="page"':''} ${id==='saved'&&(saved||news)?`aria-label="Saved, ${saved}${news?', '+news+' new from '+esc(T.theirName()):''}"`:''}><svg viewBox="0 0 24 24" aria-hidden="true">${ICON[id]}</svg>${name}${id==='saved'&&(news||saved)?`<span class="ct${news?'':' q'}">${news||saved}</span>`:''}</a>`).join('');
  n.onclick=e=>{ const a=e.target.closest('a'); if(a&&window.onTab&&window.onTab(a.getAttribute('href'))) e.preventDefault(); };
}

// ---- The phone's own back button or swipe closes whatever is open, instead of leaving the app.
// Each page lists its layers, top one first: [is it open?, close it].
let LAYERS=[], backOn=false, backSkip=false, backT=0;
function syncBack(){ clearTimeout(backT); backT=setTimeout(()=>{ const any=LAYERS.some(l=>l[0]());
  if(any&&!backOn){ history.pushState({layer:1},''); backOn=true; }
  else if(!any&&backOn){ backOn=false; backSkip=true; history.back(); } },0); }
addEventListener('popstate',()=>{ if(backSkip){ backSkip=false; syncBack(); return; } backOn=false; const l=LAYERS.find(x=>x[0]()); if(l) l[1](); syncBack(); });
const isOpen=id=>()=>{ const e=document.getElementById(id); return !!e&&e.classList.contains('open'); };

// ---- Pins never sit on top of each other. The best score keeps its number and any it covers
// shrink to a dot. Zoom in and they open up.
function declutter(map,ms,size,rank,keep){
  const put=[], home=map.latLngToLayerPoint(L.latLng(HOME_LL));
  [...ms].sort((a,b)=>keep(b)-keep(a)||rank(b)-rank(a)).forEach(m=>{ const q=map.latLngToLayerPoint(m.getLatLng()), r=size(m)/2, hit=(x,y,s,f)=>put.some(o=>Math.hypot(o[0]-x,o[1]-y)<(o[2]+s)*f);
    let dx=0, dy=0; const gap=Math.hypot(q.x-home.x,q.y-home.y);        // step aside for the marker on your own house
    if(gap<r+9){ const a=gap>1?Math.atan2(q.y-home.y,q.x-home.x):-Math.PI*.75; dx=Math.cos(a)*(r+9)-(q.x-home.x); dy=Math.sin(a)*(r+9)-(q.y-home.y); }
    m.dot=!keep(m)&&hit(q.x+dx,q.y+dy,r,.94); if(m.dot) dx=dy=0; put.push([q.x+dx,q.y+dy,m.dot?5:r]);
    m.setZIndexOffset(keep(m)?1e6:m.dot?-1e5+rank(m):rank(m)*4000);
    const e=m.getElement&&m.getElement(), d=e&&e.querySelector('.pin'); if(d){ d.classList.toggle('dot',m.dot); d.style.transform=dx||dy?`translate(${dx.toFixed(1)}px,${dy.toFixed(1)}px)`:''; } }); }
const PIN=30;            // big enough for a thumb, dots included

// ---- Full-screen map
function mapButtons(map,extra){
  const c=L.control({position:'topleft'}); c.onAdd=()=>{ const d=L.DomUtil.create('div','');
    d.innerHTML='<button type="button" class="mapbtn" id="fullbtn" aria-pressed="false">Full map</button>'+(extra||''); L.DomEvent.disableClickPropagation(d); return d; }; c.addTo(map);
  document.getElementById('fullbtn').onclick=()=>fullMap(map); }
function fullMap(map,on){ const b=document.body, was=b.classList.contains('mapfull'); on=on==null?!was:on; if(on===was) return;
  const c=map.getCenter(); b.classList.toggle('mapfull',on); const f=document.getElementById('fullbtn'); f.textContent=on?'Back to list':'Full map'; f.setAttribute('aria-pressed',String(on));
  map.invalidateSize({animate:false}); map.setView(c,map.getZoom()+(on?.5:-.5),{animate:false}); syncBack(); }

// ---- A place from above, filling a wide frame, with its plot outline or a ring drawn on.
function wideAerial(x,ring,ratio){
  const z=18, n=2**z, fx=l=>(l+180)/360*n*256, fy=l=>{ const r=l*Math.PI/180; return (1-Math.asinh(Math.tan(r))/Math.PI)/2*n*256; };
  let cx=fx(x.lng), cy=fy(x.lat), W=320, pts=''; ratio=ratio||1.5;
  if(ring){ const X=ring.map(p=>fx(p[1])), Y=ring.map(p=>fy(p[0])), x0=Math.min(...X), x1=Math.max(...X), y0=Math.min(...Y), y1=Math.max(...Y);
    cx=(x0+x1)/2; cy=(y0+y1)/2; W=Math.max(300,(x1-x0)*1.35,(y1-y0)*1.35*ratio); }
  const H=W/ratio, l=cx-W/2, t=cy-H/2, pc=v=>v.toFixed(3)+'%'; let h='';
  for(let a=Math.floor(l/256);a*256<l+W;a++) for(let b=Math.floor(t/256);b*256<t+H;b++)
    h+=`<img loading="lazy" alt="" src="${tileImg(z,a,b)}" style="left:${pc((a*256-l)/W*100)};top:${pc((b*256-t)/H*100)};width:${pc(25650/W)};height:${pc(25650/H)}" onerror="this.remove()">`;
  if(ring) pts=`<polygon points="${ring.map(p=>(fx(p[1])-l).toFixed(1)+','+(fy(p[0])-t).toFixed(1)).join(' ')}" fill="none" stroke="${RED}" stroke-width="${(W/110).toFixed(1)}"/>`;
  else if(ring===null) pts=`<circle cx="${W/2}" cy="${H/2}" r="${W*.085}" fill="none" stroke="${RED}" stroke-width="3"/>`;
  return `<span class="aer" style="aspect-ratio:${ratio}">${h}<svg viewBox="0 0 ${W.toFixed(1)} ${H.toFixed(1)}" preserveAspectRatio="none" aria-hidden="true">${pts}</svg></span>`; }

// ---- Photos, full screen
function openViewer(list,at){ let v=document.getElementById('viewer'); if(!v){ v=document.createElement('div'); v.id='viewer'; v.hidden=true; v.setAttribute('role','dialog'); v.setAttribute('aria-label','Photos'); document.body.appendChild(v); }
  v.innerHTML=`<button type="button">Close</button><div class="vs">${list.map((u,i)=>`<div><img src="${esc(u)}" loading="${Math.abs(i-at)<2?'eager':'lazy'}" alt="Photo ${i+1} of ${list.length}"></div>`).join('')}</div><span class="pcount">${at+1} of ${list.length}</span>`;
  v.hidden=false; const s=v.querySelector('.vs'); s.scrollLeft=at*s.clientWidth; s.onscroll=()=>{ v.querySelector('.pcount').textContent=Math.round(s.scrollLeft/s.clientWidth)+1+' of '+list.length; };
  v.querySelector('button').onclick=closeViewer; v.querySelector('button').focus({preventScroll:true}); syncBack(); }
function closeViewer(){ const v=document.getElementById('viewer'); if(v){ v.hidden=true; v.innerHTML=''; } syncBack(); }
const viewerOpen=()=>{ const v=document.getElementById('viewer'); return !!v&&!v.hidden; };
// A tap on a crowd of dots can't mean just one of them, so it moves in instead.
function crowd(map,ms,m){ if(!m.dot||map.getZoom()>=17) return false; const q=map.latLngToLayerPoint(m.getLatLng());
  if(!ms.some(o=>o!==m&&map.latLngToLayerPoint(o.getLatLng()).distanceTo(q)<24)) return false;
  map.setView(m.getLatLng(),Math.min(17,map.getZoom()+2)); return true; }

// ---- Coming back from Google. Phones often shut a web app down while another is open, then start
// it afresh. So Scout notes what you had open on the way out, and reopens it if it was restarted.
addEventListener('click',e=>{ const a=e.target.closest&&e.target.closest('a[target=_blank]'), id=window.openId&&window.openId();
  if(a) LS.setItem('ps_left',JSON.stringify({page:location.pathname.split('/').pop()||'index.html',id:id||null,t:Date.now()})); });
document.addEventListener('visibilitychange',()=>{ if(document.visibilityState==='visible') LS.setItem('ps_left',''); });
const LEFT=LS.getItem('ps_left');
function comeBack(open){ let l=null; try{ l=JSON.parse(LEFT||'null'); }catch(e){} LS.setItem('ps_left','');
  if(!l||Date.now()-l.t>30*6e4) return; const here=location.pathname.split('/').pop()||'index.html';
  if(l.page!==here){ if(/^(index|sleepers|barns)\.html$/.test(l.page)){ LS.setItem('ps_left',JSON.stringify(l)); location.replace(l.page); } }
  else if(l.id) open(l.id); }
