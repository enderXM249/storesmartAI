/**
 * Apex Retail – Store Intelligence Dashboard
 * Polls the API every 2 s and renders all panels live.
 * The MJPEG stream feeds detection boxes AND ingests events,
 * so every KPI, chart and ticker is genuinely driven by the CCTV feed.
 */
'use strict';

const POLL_MS  = 2000;
const NS       = 'http://www.w3.org/2000/svg';
let store      = null;
let viewMode   = 'single';
let camerasByStore = {};
let prevMetrics = null;

/* ── helpers ───────────────────────────────────────────────── */
const $  = id => document.getElementById(id);
const mk = (tag, attrs={}, parent=null) => {
  const el = document.createElementNS ? document.createElement(tag) : document.createElement(tag);
  Object.entries(attrs).forEach(([k,v]) => el.setAttribute(k,v));
  if (parent) parent.appendChild(el);
  return el;
};
const mkSVG = (tag, attrs={}, parent=null) => {
  const el = document.createElementNS(NS, tag);
  Object.entries(attrs).forEach(([k,v]) => el.setAttribute(k,v));
  if (parent) parent.appendChild(el);
  return el;
};
async function api(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url} → ${r.status}`);
  return r.json();
}
function heatColor(score) {
  return `hsl(${Math.round((1-score/100)*140)},70%,48%)`;
}
function ago(isoStr) {
  const s = Math.max(0,(Date.now()-new Date(isoStr+(isoStr.endsWith('Z')?'':'Z')).getTime())/1000);
  return s < 60 ? `${s|0}s ago` : `${(s/60)|0}m ago`;
}

/* ── animated count-up ─────────────────────────────────────── */
const animTargets = {};
function countUp(id, target, isFrac=false, suffix='') {
  const el = $(id); if (!el) return;
  const key = id;
  if (animTargets[key] === target) return;
  animTargets[key] = target;
  const start = parseFloat(el.dataset.val ?? '0');
  const duration = 600;
  const t0 = performance.now();
  const fmt = v => isFrac ? (v*100).toFixed(1)+'%'+suffix : Math.round(v)+suffix;
  (function step(now) {
    const p = Math.min((now-t0)/duration,1);
    const ease = 1-Math.pow(1-p,3);
    el.textContent = fmt(start + (target-start)*ease);
    el.dataset.val = start + (target-start)*ease;
    if (p<1) requestAnimationFrame(step);
    else { el.textContent = fmt(target); el.dataset.val = target; }
  })(t0);
}

/* ── topology load ─────────────────────────────────────────── */
async function loadTopology() {
  const data = await api('/live/cameras');
  camerasByStore = {};
  data.cameras.forEach(c => (camerasByStore[c.store_id] ??= []).push(c));
  const stores = Object.keys(camerasByStore).sort();

  const ss = $('storeSelect');
  if (ss.options.length !== stores.length) {
    ss.innerHTML = '';
    stores.forEach(s => { const o=mk('option'); o.value=s; o.textContent=s; ss.appendChild(o); });
  }
  if (!store) store = stores[0] ?? null;
  ss.value = store;

  const cs = $('camSelect');
  if (cs.dataset.store !== store) {
    cs.innerHTML = ''; cs.dataset.store = store;
    (camerasByStore[store]??[]).forEach(c => {
      const o = mk('option'); o.value=`${c.store_id}|${c.camera_id}`;
      o.textContent=`${c.camera_id} (${c.role})`; cs.appendChild(o);
    });
  }
}

/* ── single camera stream ──────────────────────────────────── */
let liveActive = false;
function startLive() {
  const val = $('camSelect').value; if (!val) return;
  const [sid,cam] = val.split('|');
  store = sid; $('storeSelect').value = sid;
  liveActive = true;
  const img = $('liveImg'), ph = $('livePlaceholder');
  const statsBar = $('liveStats');
  ph.style.display = 'block';
  ph.innerHTML = `Connecting to <b>${cam}</b> — loading models & decoding video.<br>
                  First frame appears within ~10 s on CPU.`;
  img.onload = () => { ph.style.display='none'; statsBar.style.display='flex'; };
  img.onerror = () => { ph.innerHTML='⚠ Stream failed. Try again in a moment.'; statsBar.style.display='none'; liveActive=false; $('stopBtn').style.display='none'; };
  img.src = `/live/${sid}/${cam}?t=${Date.now()}`;
  $('stopBtn').style.display = '';
  refresh();
}
function stopLive() {
  const img = $('liveImg');
  img.src = ''; img.onload = img.onerror = null;
  $('livePlaceholder').style.display = '';
  $('livePlaceholder').innerHTML = 'Select a camera and press <b>▶ Start feed</b> to begin.';
  $('liveStats').style.display = 'none';
  $('stopBtn').style.display = 'none';
  liveActive = false;
}
function parseHeaderStats(img) {
  /* "STORE_BLR_003 | CAM_ENTRY_02 (entry) | 12:10:11 | customers:2 staff:0" */
  const alt = img.src;
  return {};  // stats are painted on-frame; we read them from the API instead
}

/* ── grid (all cams) ───────────────────────────────────────── */
function startGrid() {
  const cams = camerasByStore[store] ?? [];
  const g = $('grid'); g.innerHTML = '';
  cams.forEach((c, i) => {
    const tile = mk('div',{class:'tile'}); g.appendChild(tile);
    const img = mk('img',{alt:`${c.camera_id} live`}); tile.appendChild(img);
    const cap = mk('div',{class:'cap'}); cap.textContent=`${c.camera_id} · ${c.role}`; tile.appendChild(cap);
    setTimeout(()=>{ img.src=`/live/${c.store_id}/${c.camera_id}?t=${Date.now()}`; }, i*1400);
  });
  refresh();
}
function stopGrid() { $('grid').querySelectorAll('img').forEach(i=>i.src=''); }

/* ── view toggle ───────────────────────────────────────────── */
function setView(mode) {
  viewMode = mode;
  $('tabSingle').classList.toggle('active', mode==='single');
  $('tabGrid').classList.toggle('active', mode==='grid');
  $('singleView').style.display = mode==='single' ? '' : 'none';
  $('gridView').style.display   = mode==='grid'   ? '' : 'none';
}

/* ── fullscreen ────────────────────────────────────────────── */
function toggleFullscreen() {
  const stage = $('stage');
  if (!document.fullscreenElement) stage.requestFullscreen().catch(()=>{});
  else document.exitFullscreen();
}

/* ── donut ─────────────────────────────────────────────────── */
function renderDonut(m) {
  const svg = $('convDonut'); svg.innerHTML='';
  const pct = m.zero_traffic ? 0 : m.conversion_rate*100;
  const r=48, cx=60, cy=60, circ=2*Math.PI*r;
  /* track */
  mkSVG('circle',{cx,cy,r,fill:'none',stroke:'#ffffff10',
    'stroke-width':'14','stroke-linecap':'round'},svg);
  /* fill */
  const arc = mkSVG('circle',{cx,cy,r,fill:'none',
    stroke: pct>60?'#00d2a8': pct>30?'#ffb02e':'#6c5ce7',
    'stroke-width':'14','stroke-linecap':'round',
    'stroke-dasharray':`0 ${circ}`,
    'stroke-dashoffset':'0',
    transform:`rotate(-90 ${cx} ${cy})`},svg);
  /* animate */
  let start=0; const target=(pct/100)*circ; const t0=performance.now();
  (function step(now) {
    const p=Math.min((now-t0)/700,1);
    const v=start+(target-start)*(1-Math.pow(1-p,3));
    arc.setAttribute('stroke-dasharray',`${v} ${circ}`);
    if(p<1) requestAnimationFrame(step);
  })(t0);
  /* label */
  const t=mkSVG('text',{x:cx,y:cy+5,'text-anchor':'middle',
    'font-size':'22','fill':'#e8e8f5','font-weight':'700'},svg);
  t.textContent = m.zero_traffic ? '—' : pct.toFixed(1)+'%';
  /* sub */
  $('kConvSub').textContent = `${m.converted_visitors} converted · ${m.purchases} txns`;
  /* tooltip */
  $('donutTip').textContent = `${m.converted_visitors} of ${m.unique_visitors} visitors purchased`;
}

/* ── KPI cards ─────────────────────────────────────────────── */
function renderKpis(m) {
  countUp('kVisitors', m.unique_visitors);
  countUp('kQueue',    m.queue_depth);
  countUp('kAbandon',  m.abandonment_rate, true);
  /* flash if changed */
  if (prevMetrics && prevMetrics.unique_visitors !== m.unique_visitors) {
    const el=$('kVisitors'); el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
  }
  if (prevMetrics && prevMetrics.queue_depth !== m.queue_depth) {
    const el=$('kQueue'); el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
  }
  $('dateLabel').textContent = m.date ? `data date ${m.date}` : 'awaiting events';
  /* live stat overlay */
  if (liveActive) {
    $('statCust').textContent = `customers: ${m.unique_visitors}`;
    $('statStaff').textContent = `purchases: ${m.converted_visitors}`;
    $('statTime').textContent  = m.date ?? '';
  }
}

/* ── sparkline with hover crosshair ───────────────────────── */
let sparkData = [];
function renderSparkline(tl) {
  sparkData = tl.buckets ?? [];
  drawSpark();
}
function drawSpark() {
  const svg = $('sparkline'); svg.innerHTML='';
  const b = sparkData;
  if (b.length < 2) {
    const t=mkSVG('text',{x:'20',y:'70',fill:'#7b7c9a','font-size':'14'},svg);
    t.textContent='Collecting activity…'; return;
  }
  const W=1000,H=140,pad=12;
  const maxV=Math.max(1,...b.map(x=>Math.max(x.entries,x.zone_visits)));
  const xs=i=> pad+(i*(W-2*pad))/(b.length-1);
  const ys=v=> H-pad-(v/maxV)*(H-2*pad);
  const area=(key,col)=>{
    const pts=b.map((x,i)=>`${xs(i)},${ys(x[key])}`).join(' ');
    mkSVG('polygon',{points:`${pad},${H-pad} ${pts} ${xs(b.length-1)},${H-pad}`,
      fill:col+'22'},svg);
    mkSVG('polyline',{points:pts,fill:'none',stroke:col,'stroke-width':'2.5','stroke-linejoin':'round'},svg);
  };
  area('zone_visits','#00d2a8');
  area('entries','#6c5ce7');
  /* dots for last point */
  ['entries','zone_visits'].forEach((k,i)=>{
    const last=b[b.length-1];
    mkSVG('circle',{cx:xs(b.length-1),cy:ys(last[k]),r:5,
      fill:['#6c5ce7','#00d2a8'][i]},svg);
  });
  /* hover overlay */
  const hit=mkSVG('rect',{x:0,y:0,width:W,height:H,fill:'transparent'},svg);
  const tip=$('sparkTip');
  hit.addEventListener('mousemove',ev=>{
    const rect=svg.getBoundingClientRect();
    const px=(ev.clientX-rect.left)/rect.width*W;
    const idx=Math.min(b.length-1,Math.max(0,Math.round((px-pad)/(W-2*pad)*(b.length-1))));
    const bk=b[idx];
    tip.style.display='block';
    tip.style.left=(ev.clientX-rect.left)+'px';
    tip.innerHTML=`<b>${bk.t}</b> &nbsp; entries: ${bk.entries} &nbsp; zone: ${bk.zone_visits}`;
  });
  hit.addEventListener('mouseleave',()=>{ tip.style.display='none'; });
}

/* ── funnel ────────────────────────────────────────────────── */
function renderFunnel(f) {
  const box=$('funnel');
  if (!f.stages.length) { box.innerHTML='<div class="empty">No sessions yet.</div>'; return; }
  const max=f.stages[0].count||1;
  box.innerHTML=f.stages.map(s=>{
    const w=Math.max((s.count/max)*100,3);
    const drop=s.dropoff_pct_from_prev>0?`<span class="drop">▼ ${s.dropoff_pct_from_prev}%</span>`:'';
    return `<div class="fstage">
      <div class="frow">
        <span class="fname">${s.stage} ${drop}</span>
        <span style="color:var(--muted);font-size:12px">${s.count} · ${s.pct_of_entry}%</span>
      </div>
      <div class="fbar-bg" data-tip="${s.count} visitors reached this stage">
        <div class="fbar" style="width:0%" data-w="${w}">${s.count}</div>
      </div>
    </div>`;
  }).join('');
  /* animate bars after paint */
  requestAnimationFrame(()=>{
    box.querySelectorAll('.fbar').forEach(el=>{
      el.style.width=el.dataset.w+'%';
    });
  });
}

/* ── heatmap ────────────────────────────────────────────────── */
function renderHeatmap(h) {
  const box=$('heatmap');
  $('heatConf').textContent=h.zones?.length
    ?(h.data_confidence?'':'· low confidence'):'';
  if (!h.zones?.length) { box.innerHTML='<div class="empty">No zone visits yet.</div>'; return; }
  box.innerHTML=h.zones.map(z=>`
    <div class="hzone" style="border-color:${heatColor(z.visit_score)}60"
         data-tip="${z.visits} visits · ${(z.avg_dwell_ms/1000).toFixed(1)}s avg dwell">
      <div class="hname" style="color:${heatColor(z.visit_score)}">${z.zone_id}</div>
      <div class="hbar"><div style="width:0%;background:${heatColor(z.visit_score)}" data-w="${z.visit_score}"></div></div>
      <div class="hval">${z.visits} visits · ${(z.avg_dwell_ms/1000).toFixed(1)}s avg</div>
    </div>`).join('');
  requestAnimationFrame(()=>{
    box.querySelectorAll('.hbar div').forEach(el=>{ el.style.width=el.dataset.w+'%'; });
  });
}

/* ── anomalies ──────────────────────────────────────────────── */
function renderAnomalies(a) {
  const box=$('anomalies');
  if (!a.anomalies.length) { box.innerHTML='<div class="empty">✓ No active anomalies.</div>'; return; }
  box.innerHTML=a.anomalies.map(x=>`
    <div class="anom ${x.severity}">
      <div class="atitle">${x.type}<span class="sev ${x.severity}">${x.severity}</span></div>
      <div class="amsg">${x.message}</div>
      <div class="aact">→ ${x.suggested_action}</div>
    </div>`).join('');
}

/* ── event ticker ───────────────────────────────────────────── */
const EV_COL = {
  ENTRY:'#6c5ce7',REENTRY:'#a29bfe',EXIT:'#636e88',
  ZONE_ENTER:'#00d2a8',ZONE_EXIT:'#0d8a73',ZONE_DWELL:'#4aa8ff',
  BILLING_QUEUE_JOIN:'#ffb02e',BILLING_QUEUE_ABANDON:'#ff4d6d',
};
let prevTickerIds = new Set();
function renderTicker(rt) {
  const box=$('ticker');
  if (!rt.events.length) { box.innerHTML='<div class="empty">No events yet.</div>'; return; }
  const ids=new Set(rt.events.map(e=>e.ts+'_'+e.visitor_id));
  const changed = [...ids].some(id=>!prevTickerIds.has(id));
  prevTickerIds=ids;
  if (!changed && box.children.length>1) return; /* skip if no new data */
  box.innerHTML=rt.events.map(e=>`
    <div class="tk">
      <span class="tkdot" style="background:${EV_COL[e.event_type]||'#888'}"></span>
      <span class="tktype" style="color:${EV_COL[e.event_type]||'#888'}">${e.event_type}</span>
      <span class="tkmeta">${e.zone_id||e.camera_id||'—'}</span>
      ${e.is_staff?'<span class="staff-chip">staff</span>':''}
      <span class="tktime">${ago(e.ts)}</span>
    </div>`).join('');
}

/* ── dwell bars ─────────────────────────────────────────────── */
function renderDwell(m) {
  const box=$('dwell');
  const entries=Object.entries(m.avg_dwell_per_zone_ms??{});
  if (!entries.length) { box.innerHTML='<div class="empty">No dwell data yet.</div>'; return; }
  const max=Math.max(...entries.map(([,v])=>v),1);
  box.innerHTML=entries.sort((a,b)=>b[1]-a[1]).map(([z,v])=>`
    <div class="drow">
      <span class="dzone" title="${z}">${z}</span>
      <div class="dbar-bg" data-tip="${(v/1000).toFixed(1)}s avg dwell in ${z}">
        <div class="dbar" style="width:0%" data-w="${(v/max)*100}"></div>
      </div>
      <span class="dval">${(v/1000).toFixed(1)}s</span>
    </div>`).join('');
  requestAnimationFrame(()=>{
    box.querySelectorAll('.dbar').forEach(el=>{ el.style.width=el.dataset.w+'%'; });
  });
}

/* ── health badge ───────────────────────────────────────────── */
function renderHealth(hd) {
  const badge=$('feedStatus');
  const s=(hd.stores??[]).find(x=>x.store_id===store);
  if (!s) { badge.textContent='● no feed'; badge.className='badge stale'; return; }
  badge.textContent = s.status==='OK' ? '● feed live' : '● STALE FEED';
  badge.className = 'badge'+(s.status==='OK' ? '' : ' stale');
}

/* ── main refresh ───────────────────────────────────────────── */
async function refresh() {
  if (!store) return;
  try {
    const [m,f,h,a,hd,rt,tl] = await Promise.all([
      api(`/stores/${store}/metrics`),
      api(`/stores/${store}/funnel`),
      api(`/stores/${store}/heatmap`),
      api(`/stores/${store}/anomalies`),
      api('/health'),
      api(`/stores/${store}/events/recent?limit=25`),
      api(`/stores/${store}/timeline`),
    ]);
    renderDonut(m); renderKpis(m); renderSparkline(tl);
    renderFunnel(f); renderHeatmap(h); renderAnomalies(a);
    renderTicker(rt); renderDwell(m); renderHealth(hd);
    $('updated').textContent = 'updated '+new Date().toLocaleTimeString();
    prevMetrics = m;
  } catch(e) {
    $('updated').textContent = 'error: '+e.message;
  }
}

/* ── boot ───────────────────────────────────────────────────── */
(async function init() {
  await loadTopology();

  $('startBtn').onclick    = startLive;
  $('stopBtn').onclick     = stopLive;
  $('fsBtn').onclick       = toggleFullscreen;
  $('startGridBtn').onclick= startGrid;
  $('stopGridBtn').onclick = stopGrid;
  $('tabSingle').onclick   = ()=>setView('single');
  $('tabGrid').onclick     = ()=>setView('grid');
  $('storeSelect').onchange= ()=>{ store=$('storeSelect').value; loadTopology(); refresh(); };

  document.addEventListener('fullscreenchange',()=>{
    $('fsBtn').textContent = document.fullscreenElement ? '✕ Exit' : '⛶ Fullscreen';
  });

  await refresh();
  setInterval(()=>{ loadTopology().catch(()=>{}); refresh(); }, POLL_MS);
})();
