// Two people, one list. Likes, hides, comments and added places are kept in a small private
// database that only the two logins can read. Everything also lives on the phone, so Scout works
// with no signal: changes wait in an outbox and go up when they can.
const T=(()=>{
  const J=(key,d)=>{ try{ return JSON.parse(LS.getItem(key)||'null')||d; }catch(e){ return d; } }, W=(key,v)=>LS.setItem(key,JSON.stringify(v));
  const LISTS={home:['ps_shortlist','ps_dismissed'],sleeper:['ps_sleep_short','ps_sleep_hidden'],barn:['ps_barn_short','ps_barn_dismissed']};
  const ready=typeof SYNC!=='undefined'&&!!SYNC.key&&!!SYNC.url;
  let who=J('ps_who',null), tree=J('ps_tree',{}), out=J('ps_outbox',{}), tok=null, tokTo=0, busy=false, again=false, edits=0, state='';
  const keyOf=(k,id)=>k+'~'+String(id).replace(/[.#$\[\]\/%]/g,'_').replace(/,/g,'~');
  const kindOf=o=>o.k, part=n=>tree[n]||{}, put=(o,path,v)=>{ const p=path.split('/'), last=p.pop(); let x=o; for(const s of p) x=x[s]=x[s]||{}; if(v===null) delete x[last]; else x[last]=v; };
  const on=()=>ready&&!!who&&!!who.rt&&!!(tree.members||{})[who.uid], me=()=>who&&who.uid;
  const members=()=>tree.members||{}, them=()=>Object.keys(members()).find(u=>u!==me())||null;
  const nameOf=u=>String(members()[u]||'Someone'), theirName=()=>them()?nameOf(them()):'';
  // ---- talking to the database
  async function login(email,pass){
    const r=await fetch('https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key='+SYNC.key,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({email,password:pass,returnSecureToken:true})});
    const j=await r.json().catch(()=>({})); if(!r.ok) throw Error((j.error&&j.error.message)||'failed');
    who={uid:j.localId,rt:j.refreshToken}; tok=j.idToken; tokTo=Date.now()+(+j.expiresIn-120)*1e3; W('ps_who',who); }
  async function token(){ if(tok&&Date.now()<tokTo) return tok;
    const r=await fetch('https://securetoken.googleapis.com/v1/token?key='+SYNC.key,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'grant_type=refresh_token&refresh_token='+encodeURIComponent(who.rt)});
    const j=await r.json().catch(()=>({}));
    if(!r.ok){ if(r.status===400){ who.rt=null; W('ps_who',who); state='expired'; } throw Error('token'); }
    tok=j.id_token; tokTo=Date.now()+(+j.expires_in-120)*1e3; if(j.refresh_token!==who.rt){ who.rt=j.refresh_token; W('ps_who',who); } return tok; }
  const at=async p=>SYNC.url.replace(/\/$/,'')+'/scout'+(p?'/'+p.split('/').map(encodeURIComponent).join('/'):'')+'.json?auth='+encodeURIComponent(await token());
  // Send what's waiting, then fetch everything. If something changed meanwhile, go round again.
  async function sync(){
    if(!ready||!who||!who.rt) return; if(busy){ again=true; return; } busy=true;
    try{ do{ again=false; const e0=edits;
        for(const p of Object.keys(out)){ const v=out[p], r=await fetch(await at(p),v===null?{method:'DELETE'}:{method:'PUT',body:JSON.stringify(v)});
          if(r.status===401&&!(tree.members||{})[who.uid]) break;          // not let in yet: keep it for later
          if(!r.ok&&r.status!==400&&r.status!==401) throw Error('send');
          if(JSON.stringify(out[p])===JSON.stringify(v)) delete out[p]; W('ps_outbox',out); }
        const r=await fetch(await at(''),{cache:'no-store'});
        if(r.status===401||r.status===403){ state='stranger'; tree={}; W('ps_tree',tree); paint(true); return; }
        if(!r.ok) throw Error('read'); const t=await r.json()||{};
        if(e0!==edits){ again=true; continue; }
        const was=JSON.stringify(tree); tree=t; for(const p in out) put(tree,p,out[p]); state='ok';
        if(LS.getItem('ps_joined')!==who.uid) join();
        W('ps_tree',tree); if(JSON.stringify(tree)!==was||state!==shown){ mirror(); paint(true); } }while(again);
    }catch(e){ if(state==='ok') state='offline'; if(state!==shown) paint(false); } finally{ busy=false; } }
  let shown='';
  function paint(all){ shown=state; if(all&&window.onSync) window.onSync(); drawTalk(); if(window.refreshSaved) window.refreshSaved(); }
  function set(path,v){ edits++; out[path]=v; put(tree,path,v); W('ps_outbox',out); W('ps_tree',tree); sync(); }
  // ---- my own lists, both ways
  const idOf=x=>typeof x==='object'&&x?x.id:x, mine=(n,k)=>Object.values(part(n)).map(o=>o[me()]).filter(o=>o&&o.k===k);
  function mirror(){ // what the database holds for me becomes what this phone shows
    for(const k in LISTS){ const [a,b]=LISTS[k], old=J(a,[]);
      const likes=mine('likes',k).sort((x,y)=>x.t-y.t);
      W(a,k==='home'?likes.map(o=>old.find(x=>x.id==o.i)||{id:o.i,addr:o.n||o.i,price:o.p==null?null:o.p,score:o.s==null?null:o.s,ts:o.t}):likes.map(o=>o.i)); W(b,mine('hides',k).map(o=>o.i)); }
    W('ps_manual',Object.values(part('added')).sort((x,y)=>y.t-x.t).map(({u,t,...m})=>({...m,by:u}))); }
  const rec=(k,id,x)=>{ const f=(window.itemInfo&&window.itemInfo(k,id))||{}, o={i:id,k,t:(x&&x.ts)||Date.now(),n:f.n||(x&&x.addr)||'',s:f.s==null?(x&&x.score):f.s,p:f.p==null?(x&&x.price):f.p}; for(const q in o) if(o[q]==null||o[q]==='') delete o[q]; return o; };
  function compare(addOnly){ for(const k in LISTS) LISTS[k].forEach((key,h)=>{ const n=h?'hides':'likes', now=J(key,[]), ids=new Set(now.map(x=>String(idOf(x)))), have=new Map(mine(n,k).map(o=>[String(o.i),o]));
      now.forEach(x=>{ if(!have.has(String(idOf(x)))) set(n+'/'+keyOf(k,idOf(x))+'/'+me(),rec(k,idOf(x),typeof x==='object'?x:null)); });
      if(!addOnly) have.forEach((o,id)=>{ if(!ids.has(id)) set(n+'/'+keyOf(k,o.i)+'/'+me(),null); }); });
    const man=J('ps_manual',[]), had=part('added');
    man.forEach(m=>{ if(!had[m.id]){ const {by,...r}=m, c={}; for(const q in r) if(r[q]!=null) c[q]=r[q]; set('added/'+m.id,{...c,u:me(),t:m.ts||Date.now()}); } });
    if(!addOnly) Object.keys(had).forEach(id=>{ if(!man.some(m=>m.id==id)) set('added/'+id,null); }); }
  // First time on this phone: nothing already saved here is lost. Old notes become comments.
  function join(){ LS.setItem('ps_joined',who.uid); compare(true);
    const old=J('ps_notes',{}); for(const id in old) if(old[id]) say('home',id,old[id]); LS.setItem('ps_notes','{}'); }
  const changed=()=>{ if(on()) compare(false); };
  // ---- comments
  const notesOn=(k,id)=>Object.entries(part('notes')[keyOf(k,id)]||{}).map(([n,o])=>({...o,nid:n})).sort((a,b)=>a.t-b.t);
  function say(k,id,x){ x=String(x||'').trim().slice(0,1000); if(!x) return; const f=rec(k,id); delete f.s; delete f.p; set('notes/'+keyOf(k,id)+'/'+Date.now().toString(36)+Math.random().toString(36).slice(2,7),{...f,u:me(),x,t:Date.now()}); }
  const likes=(k,id,u)=>!!((part('likes')[keyOf(k,id)]||{})[u]), hides=(k,id,u)=>!!((part('hides')[keyOf(k,id)]||{})[u]);
  const theirs=(k,id)=>on()&&!!them()&&likes(k,id,them());
  function labels(k,id){ if(!on()||!them()) return []; const a=likes(k,id,me()), b=likes(k,id,them());
    return [a&&b?'Both like':b?theirName()+' likes':hides(k,id,them())?'Not for '+theirName():''].filter(Boolean).map(esc); }
  const when=t=>{ const d=(Date.now()-t)/6e4; return d<2?'just now':d<60?Math.round(d)+' min ago':d<1440?Math.round(d/60)+(Math.round(d/60)===1?' hour ago':' hours ago'):new Date(t).toLocaleDateString('en-GB',{day:'numeric',month:'short'}); };
  function lastWord(k,id){ if(!on()) return ''; const n=notesOn(k,id), l=n[n.length-1]; if(!l) return '';
    return `<span class="unsure talkline"><b>${esc(l.u===me()?'You':nameOf(l.u))}:</b> ${esc(l.x.length>90?l.x.slice(0,88).trim()+'…':l.x)}${n.length>1?` (${n.length} comments)`:''}</span>`; }
  function section(k,id){ const box=document.getElementById('talkbox'), was=box&&box.closest('#talk').dataset.i==id?box.value:'';
    return `<section class="sec" id="talk" data-k="${k}" data-i="${esc(id)}"><h3>${them()?'You and '+esc(theirName()):'Your comments'}</h3><div id="talklist">${talk(k,id)}</div>
      <textarea class="notes-ta" id="talkbox" rows="2" maxlength="1000" aria-label="Add a comment" placeholder="Add a comment…">${esc(was)}</textarea><button type="button" class="ovbtn" id="talkgo">Post</button></section>`; }
  function talk(k,id){ const o=them(), a=likes(k,id,me()), b=o&&likes(k,id,o), h=o&&hides(k,id,o), N=esc(theirName());
    const stand=a&&b?'You both like this one.':b?N+' likes this one.':h?N+' has hidden this one.':a?'You like this one.':'';
    return (stand?`<p class="stand">${stand}</p>`:'')+notesOn(k,id).map(n=>`<div class="say"><p><b>${esc(n.u===me()?'You':nameOf(n.u))}</b> <span class="cmp">${when(n.t)}</span></p><p>${esc(n.x)}</p>${n.u===me()?`<button type="button" class="hid" data-del="${n.nid}">Delete</button>`:''}</div>`).join(''); }
  function drawTalk(){ const s=document.getElementById('talk'); if(s&&on()) document.getElementById('talklist').innerHTML=talk(s.dataset.k,s.dataset.i); }
  document.addEventListener('click',e=>{ const s=e.target.closest&&e.target.closest('#talk'); if(!s) return; const {k,i}=s.dataset, d=e.target.dataset.del;
    if(e.target.id==='talkgo'){ const b=document.getElementById('talkbox'); if(!b.value.trim()){ b.focus(); return; } say(k,i,b.value); b.value=''; }
    else if(d){ const path='notes/'+keyOf(k,i)+'/'+d, was=(part('notes')[keyOf(k,i)]||{})[d]; set(path,null); toast('Comment deleted',()=>{ set(path,was); drawTalk(); }); } else return;
    drawTalk(); if(window.onSync) window.onSync(); });
  // ---- what the other one has done since you last looked
  const seen=()=>+(LS.getItem('ps_seen')||0);
  function fresh(){ if(!on()||!them()) return []; const u=them(), ev=[];
    Object.values(part('likes')).forEach(o=>{ if(o[u]) ev.push({...o[u],what:'likes'}); });
    Object.values(part('notes')).forEach(o=>Object.values(o).forEach(n=>{ if(n.u===u) ev.push({...n,what:'says'}); }));
    const by=new Map(); ev.filter(e=>e.t>seen()).sort((a,b)=>b.t-a.t).forEach(e=>{ const key=keyOf(e.k,e.i), o=by.get(key)||{i:e.i,k:e.k,n:e.n,s:e.s,t:e.t};   // one row a home, newest first
      if(e.what==='likes'){ o.liked=true; o.s=e.s; } else if(!o.x) o.x=e.x; by.set(key,o); }); return [...by.values()]; }
  const look=()=>{ const f=fresh(); if(f.length) LS.setItem('ps_seen',String(f[0].t)); };
  function everything(){ const m=new Map(), add=(key,o)=>{ if(!m.has(key)) m.set(key,{key,i:o.i,k:o.k,n:o.n,s:o.s,p:o.p,likes:[],talk:0,t:0}); const x=m.get(key); x.t=Math.max(x.t,o.t); if(!x.n) x.n=o.n; return x; };
    for(const [key,o] of Object.entries(part('likes'))) for(const u in o) add(key,o[u]).likes.push(u);
    for(const [key,o] of Object.entries(part('notes'))) for(const n in o) add(key,o[n]).talk++;
    return [...m.values()].sort((a,b)=>b.t-a.t); }
  // ---- signing in
  function doorway(){ if(!ready||on()) return '';
    if(state==='stranger'&&who) return `<div class="door"><h3>One step left</h3><p>You’re signed in, but this login isn’t on the shared list yet. Add this ID under <b>members</b> in Firebase, with your name next to it.</p><pre class="letter">${esc(who.uid)}</pre><button type="button" class="ovbtn" data-t="copy">Copy the ID</button><button type="button" class="ovbtn" data-t="retry">I’ve added it</button><button type="button" class="hid" data-t="out">Use a different login</button></div>`;
    if(who&&who.rt&&!state) return '<div class="door"><p>Signing in…</p></div>';
    return `<form class="door" id="doorform"><h3>${state==='expired'?'Please sign in again':'Share Scout'}</h3><p>Sign in to see each other’s likes and comments. What you’ve already saved on this phone comes with you.</p>
      <input type="email" name="email" autocomplete="username" autocapitalize="none" placeholder="Email" aria-label="Email" required><input type="password" name="pass" autocomplete="current-password" placeholder="Password" aria-label="Password" required>
      <button type="submit" class="ovbtn dark">Sign in</button><p class="watch" id="doorerr" role="alert"></p></form>`; }
  const WRONG=/INVALID_LOGIN_CREDENTIALS|INVALID_PASSWORD|EMAIL_NOT_FOUND|INVALID_EMAIL/;
  document.addEventListener('submit',async e=>{ if(e.target.id!=='doorform') return; e.preventDefault(); const f=e.target, b=f.querySelector('button'), err=document.getElementById('doorerr'); b.disabled=true; b.textContent='Signing in…'; err.textContent='';
    try{ await login(f.email.value.trim(),f.pass.value); f.pass.value=''; state=''; await sync(); if(!on()&&state!=='stranger'){ throw Error('net'); } }
    catch(x){ const m=String(x.message); b.disabled=false; b.textContent='Sign in'; err.textContent=WRONG.test(m)?'That email or password isn’t right.':/TOO_MANY/.test(m)?'Too many tries. Wait a few minutes and try again.':'Couldn’t reach the shared list. Check your signal and try again.'; } });
  async function leave(){ await sync(); if(Object.keys(out).length&&on()){ toast('Some changes haven’t gone up yet. Try again with signal.'); return; }
    if(on()) [...Object.values(LISTS).flat(),'ps_manual'].forEach(k=>LS.setItem(k,'[]'));
    ['ps_who','ps_tree','ps_outbox','ps_joined','ps_seen'].forEach(k=>LS.removeItem?LS.removeItem(k):LS.setItem(k,'')); who=null; tree={}; out={}; tok=null; state=''; paint(true); }
  document.addEventListener('click',e=>{ const t=e.target.dataset&&e.target.dataset.t; if(!t) return;
    if(t==='out') leave(); if(t==='retry'){ e.target.textContent='Checking…'; sync().then(()=>{ if(!on()) toast('Not on the list yet'); }); }
    if(t==='copy') (navigator.clipboard?navigator.clipboard.writeText(who.uid):Promise.reject()).then(()=>toast('ID copied'),()=>toast('Press and hold the ID to copy it')); });
  const foot=()=>on()?`<p class="sub" style="padding:18px 16px 0">Signed in as ${esc(nameOf(me()))}.${them()?'':' Nobody else has joined yet.'}${state==='offline'?' No signal, so showing the last copy. Your changes will go up later.':''}</p><button type="button" class="hid" style="padding:0 16px 24px" data-t="out">Sign out</button>`:'';
  if(ready){ setInterval(()=>{ if(!document.hidden) sync(); },20000); document.addEventListener('visibilitychange',()=>{ if(!document.hidden) sync(); }); addEventListener('online',sync); setTimeout(sync,300); }
  return {on,ready,changed,theirs,labels,lastWord,section,fresh,look,everything,doorway,foot,sync,me,them,nameOf,theirName,when,likes};
})();
