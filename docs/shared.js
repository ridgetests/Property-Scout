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
  L.marker(SCHOOL_LL,{interactive:false,keyboard:false,zIndexOffset:4e5,icon:L.divIcon({className:'',html:'<div class="school"></div><div class="youlab" style="margin:-22px 0 0 -18px;width:50px">WEYDON</div>',iconSize:[12,12],iconAnchor:[6,6]})}).addTo(map);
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

