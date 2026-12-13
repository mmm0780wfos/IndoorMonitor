'use strict';
const $ = id => document.getElementById(id);
const unknown = {state:'unknown', title:'Conditions unknown', summary:'Waiting for fresh, valid readings.', actions:['Check the USB connection and make sure the local service is running.'], metrics:[{key:'co2',label:'Carbon dioxide',unit:'ppm'},{key:'temperature',label:'Temperature',unit:'°C'},{key:'humidity',label:'Relative humidity',unit:'%'}].map(m=>({...m,value:null,state:'unknown'}))};
const ranges = {co2:'Target ≤ 1,000 ppm',temperature:'Target 20–26 °C',humidity:'Target 30–60 %'};
const labels = {good:'In range',low:'Too low',high:'Too high',unknown:'No reading'};
let token = '', snapshot = null, receivedAt = 0, metric = 'co2', busy = false, noticeTimer, connectionError = '';
const number = new Intl.NumberFormat(undefined,{maximumFractionDigits:0});
function el(tag, cls, text) { const e=document.createElement(tag); if(cls)e.className=cls; if(text!==undefined)e.textContent=text; return e; }
function notify(message){$('notice').textContent=message;$('notice').hidden=false;clearTimeout(noticeTimer);noticeTimer=setTimeout(()=>$('notice').hidden=true,6000);}
async function api(path, body){
  const headers={}; if(token)headers.Authorization='Bearer '+token;
  const options={headers,cache:'no-store',signal:AbortSignal.timeout(5000)};
  if(body!==undefined){headers['Content-Type']='application/json';options.method='POST';options.body=JSON.stringify(body);}
  const response=await fetch('/api/'+path,options);
  if(!response.ok){if(response.status===401 && token && token===IndoorPairing.token()){IndoorPairing.clear();token='';}let message='The local service is unavailable.';try{message=(await response.json()).error||message;}catch{}throw new Error(message);}
  return response;
}
function render(){
  const age = snapshot?.age_seconds == null ? Infinity : snapshot.age_seconds+(Date.now()-receivedAt)/1000;
  const fresh = snapshot?.fresh && age<=7 && Date.now()-receivedAt<7000;
  const a = fresh ? snapshot.assessment : unknown;
  $('hero').className='condition-hero '+a.state;
  $('overall-state').textContent={good:'Good',bad:'Needs attention',unknown:'Unknown'}[a.state];
  $('overall-symbol').textContent={good:'✓',bad:'!',unknown:'—'}[a.state];
  // Only replace live-region text when the assessment changes.
  if($('overall-title').textContent!==a.title)$('overall-title').textContent=a.title;
  if($('overall-summary').textContent!==a.summary)$('overall-summary').textContent=a.summary;
  $('updated').textContent=fresh?'Updated '+Math.floor(age)+'s ago':snapshot?.timestamp?'Waiting for a fresh reading':'No reading yet';
  $('connection').textContent=!snapshot?'Service offline':fresh?'● Live sensor':snapshot.connected?'Waiting for sensor':'Sensor disconnected';
  $('connection-detail').textContent=snapshot?.message||connectionError||'Cannot reach the service. Start bridge.py on your laptop, or enter your access token below.';
  $('metrics').replaceChildren(...a.metrics.map(m=>{
    const card=el('article','metric-card'),top=el('div','metric-top',m.label);top.append(el('span','metric-icon',m.key==='co2'?'↗':m.key==='temperature'?'°':'◌'));
    const value=el('div','metric-value',m.value==null?'—':m.key==='co2'?number.format(m.value):m.value.toFixed(1));value.append(el('span','metric-unit',m.unit));
    card.append(top,value,miniGraph(m.key),el('div','metric-status '+m.state,(m.state==='good'?'✓ ':m.state==='unknown'?'— ':'! ')+labels[m.state]),el('p','metric-range',ranges[m.key]));return card;
  }));
  $('actions').replaceChildren(...a.actions.map(action=>el('li','',action)));
  const session=snapshot?.session;
  $('record-form').hidden=!!session;$('stop-recording').hidden=!session;
  $('recording-description').textContent=session?'Recording '+session.room+' · '+session.kind+' · started '+new Date(session.started_at).toLocaleTimeString([], {hour:'2-digit',minute:'2-digit'}):'Save a session to compare your room over time.';
  $('record-button').disabled=!snapshot||busy;$('stop-recording').disabled=!snapshot||busy;
  drawChart();
}
function svg(tag,attrs,text){const e=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const[k,v]of Object.entries(attrs))e.setAttribute(k,v);if(text!==undefined)e.textContent=text;return e;}
function miniGraph(key) {
  const graph = svg('svg', {viewBox:'0 0 240 58', class:'mini-graph', role:'img'});
  const history = (snapshot?.history || []).slice(-48);
  const readings = history.map(row => row[key]).filter(Number.isFinite);
  graph.setAttribute('aria-label', readings.length ? 'Recent readings, from '+Math.min(...readings)+' to '+Math.max(...readings) : 'Waiting for readings');
  if (!readings.length) return graph;
  const low = Math.min(...readings), high = Math.max(...readings);
  const spread = Math.max(high-low, key === 'co2' ? 30 : 0.5);
  const y = value => 31 - (value-(high+low)/2)*43/spread;
  let segment = [], previousTime = 0;
  function finishSegment() {
    if (!segment.length) return;
    const coords = segment.map(point => point.join(',')).join(' ');
    graph.append(svg('polygon',{points:segment[0][0]+',56 '+coords+' '+segment.at(-1)[0]+',56',class:'area'}));
    graph.append(svg('polyline',{points:coords,class:'trace'}));
    const [cx,cy] = segment.at(-1);
    graph.append(svg('circle',{cx,cy,r:2.6,class:'sample'}));
    segment=[];
  }
  history.forEach((row,index) => {
    const time = Date.parse(row.timestamp);
    if (!Number.isFinite(row[key]) || time-previousTime>7500) finishSegment();
    previousTime=time;
    if (!Number.isFinite(row[key])) return;
    const x=4+(48-history.length+index)*4.9;
    if(key==='co2') graph.append(svg('rect',{x,y:y(row[key]),width:3,height:56-y(row[key]),rx:1,class:'sample'}));
    else segment.push([x,y(row[key])]);
  });
  finishSegment();
  return graph;
}
function drawChart(){
  const chart=$('chart');chart.replaceChildren();
  const name=unknown.metrics.find(m=>m.key===metric).label, unit=unknown.metrics.find(m=>m.key===metric).unit;
  chart.append(svg('title',{id:'chart-title'},'Recent '+name.toLowerCase()+' readings'));
  const end=Date.now(),start=end-Number($('time-range').value)*60000;
  const rows=(snapshot?.history||[]).map(r=>({...r,time:Date.parse(r.timestamp)})).filter(r=>r.time>=start&&r.time<=end);
  const valid=rows.filter(r=>Number.isFinite(r[metric]));
  $('chart-empty').hidden=valid.length>0;
  const desc=valid.length?`${valid.length} measurements. Lowest ${Math.min(...valid.map(r=>r[metric])).toFixed(1)} ${unit}, highest ${Math.max(...valid.map(r=>r[metric])).toFixed(1)} ${unit}. Latest ${valid.at(-1)[metric].toFixed(1)} ${unit}.`:'No measurements in this period.';
  chart.append(svg('desc',{id:'chart-desc'},desc));if(!valid.length)return;
  let lo=Math.min(...valid.map(r=>r[metric])),hi=Math.max(...valid.map(r=>r[metric]));const pad=Math.max((hi-lo)*.2,metric==='co2'?50:1);lo=metric==='temperature'?lo-pad:Math.max(0,lo-pad);hi+=pad;
  const x=t=>48+(t-start)/(end-start)*535, y=v=>160-(v-lo)/(hi-lo)*140;
  for(let i=0;i<3;i++){const v=lo+(hi-lo)*i/2,yy=y(v);chart.append(svg('line',{x1:48,x2:585,y1:yy,y2:yy,class:'grid'}),svg('text',{x:40,y:yy+4,'text-anchor':'end'},Math.round(v)));}
  chart.append(svg('text',{x:48,y:188},new Date(start).toLocaleTimeString([],{hour:'2-digit',minute:'2-digit'})),svg('text',{x:585,y:188,'text-anchor':'end'},'Now'));
  let d='',previous=null;for(const r of rows){if(!Number.isFinite(r[metric])){previous=null;continue;}const connected=previous&&r.time-previous.time<=7500;d+=(connected?' L':' M')+x(r.time).toFixed(2)+','+y(r[metric]).toFixed(2);previous=r;}
  chart.append(svg('path',{d,class:'trend'}));const last=valid.at(-1);chart.append(svg('circle',{cx:x(last.time),cy:y(last[metric]),r:3,class:'point'}));
}
async function poll(){try{snapshot=await(await api('status')).json();if(snapshot.source!=='sensor')throw new Error('Start the USB sensor service.');receivedAt=Date.now();connectionError='';}catch(error){snapshot=null;connectionError=error.message;}render();}
async function loadRecordings(){
  const list=$('session-list');list.replaceChildren(el('p','muted','Loading recordings…'));
  try{const sessions=await(await api('sessions')).json();if(!sessions.length){list.replaceChildren(el('div','empty-state','No recordings yet. Start one from Overview.'));return;}
    list.replaceChildren(...sessions.map(s=>{const row=el('article','session-row'),info=el('div');info.append(el('h2','',s.room),el('p','',`${s.kind==='demo'?'DEMO · ':''}${new Date(s.started_at).toLocaleString()} · ${s.kind} · ${s.completed?Math.round(s.duration_s/60)+' min':'In progress / incomplete'}`));const button=el('button','secondary','Download CSV');button.setAttribute('aria-label','Download '+s.room+' recording as CSV');button.onclick=async()=>{button.disabled=true;try{const response=await api('sessions/'+encodeURIComponent(s.id)+'/csv'),url=URL.createObjectURL(await response.blob()),a=el('a');a.href=url;a.download=s.id+'.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}catch(e){notify(e.message);}finally{button.disabled=false;}};row.append(info,button);return row;}));
  }catch(e){list.replaceChildren(el('p','muted',e.message));}
}
document.querySelectorAll('[data-page]').forEach(button=>button.onclick=()=>{document.querySelectorAll('.page').forEach(page=>page.hidden=page.id!==button.dataset.page);document.querySelectorAll('[data-page]').forEach(b=>{b.classList.toggle('selected',b===button);if(b===button)b.setAttribute('aria-current','page');else b.removeAttribute('aria-current');});if(button.dataset.page==='history')loadRecordings();window.scrollTo({top:0});});
document.querySelectorAll('[data-metric]').forEach(button=>button.onclick=()=>{metric=button.dataset.metric;document.querySelectorAll('[data-metric]').forEach(b=>b.setAttribute('aria-pressed',String(b===button)));drawChart();});
$('time-range').onchange=drawChart;$('refresh-history').onclick=loadRecordings;
$('token-form').onsubmit=async e=>{e.preventDefault();IndoorPairing.clear();token=$('token').value.trim();await poll();notify(snapshot?'Connected to the bridge.':'Connection failed. Check the token and local service.');};
async function recording(path,body){busy=true;render();try{await api(path,body);await poll();notify(path.endsWith('start')?'Recording started.':'Recording saved. Find it in Recordings.');}catch(e){notify(e.message);}finally{busy=false;render();}}
$('record-form').onsubmit=e=>{e.preventDefault();recording('sessions/start',{room:$('room').value,kind:$('kind').value});};$('stop-recording').onclick=()=>recording('sessions/finish',{});
$('today').textContent=new Date().toLocaleDateString(undefined,{weekday:'long',month:'short',day:'numeric'});
render();
IndoorPairing.mount();
(async function start(){
  try { token=await IndoorPairing.initialize(); }
  catch(error){notify(error.message);}
  (async function loop(){await poll();setTimeout(loop,2000);})();
  setInterval(render,1000);
})();
