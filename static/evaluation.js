'use strict';
const $ = id => document.getElementById(id);
const labels = {candidate:'Nemotron revisi',original:'Nemotron awal','qwen':'qwen-38'};
const pct = x => x == null ? '—' : (100*x).toLocaleString('id-ID',{maximumFractionDigits:2})+'%';
const ratio = (n,d) => d ? pct(n/d) : '—';
const match = r => r.team===r.team_pred && r.request_kind===r.request_kind_pred;
const approval = k => ['access','new_feature','change_request','provisioning'].includes(k);
let data, active, visible, live=[], stopped=false;
function table(id,head,rows) {
  const t=document.createElement('table');
  const h=t.createTHead().insertRow();
  for (const text of head) {
    const cell=document.createElement('th');
    cell.textContent=text;
    h.append(cell);
  }
  const body=t.createTBody();
  for (const row of rows) {
    const tr=body.insertRow();
    for (const value of row) {
      const cell=tr.insertCell();
      if (value instanceof Node) {cell.append(value);cell.className=value.className;}
      else cell.textContent=value??'—';
    }
  }
  $(id).replaceChildren(t);
}
const columns=['ID','Deskripsi','Tim acuan','Prediksi tim','Jenis acuan','Prediksi jenis','Status'];
const details=r=>[r.id,r.description,r.team,r.team_pred,r.request_kind,r.request_kind_pred,r.error?'Error '+r.error:r.status||'—'];
function download(rows) {
  const csv=[columns,...rows.map(details)].map(row=>row.map(v=>'"'+String(v??'').replaceAll('"','""')+'"').join(',')).join('\r\n');
  const a=document.createElement('a');
  a.href=URL.createObjectURL(new Blob([csv],{type:'text/csv;charset=utf-8'}));
  a.download='medika-evaluasi.csv';
  a.click();
  setTimeout(()=>URL.revokeObjectURL(a.href),1000);
}
function show(rows) {
  visible=rows;
  $('count').textContent='Detail tiket · '+rows.length;
  table('rows',columns,rows.map(details));
}
function filter() {
  const f=$('filter').value;
  show(active.filter(r=>f==='all'||(f==='error'?r.error:!r.error&&(f==='wrong'?!match(r):approval(r.request_kind)&&!approval(r.request_kind_pred)))));
}
function render(){
  const split=$('split').value, mode=$('model').value, key=$('axis').value;
  const run=data.models[mode], stats=run[split];
  active=run.results.map((r,i)=>({...data.tickets[i],...r})).filter(r=>r.split===split);
  table('summary',['Model','Tim','Jenis','Keduanya','Macro F1 tim','Macro F1 jenis','Persetujuan − / +','Error'],
    Object.entries(labels).map(([model,label])=>{
      const s=data.models[model][split];
      return [label,pct(s.team.accuracy),pct(s.request_kind.accuracy),ratio(s.joint,s.total-s.errors)+' · '+s.joint,
        pct(s.team.macro_f1),pct(s.request_kind.macro_f1),s.missed+' / '+s.extra,s.errors];
    }));
  $('confidence').textContent=mode==='qwen'?'qwen-38 diuji per 10 tiket tanpa nilai keyakinan.':
    labels[mode]+' · '+stats.high_correct+'/'+stats.high+' benar pada keyakinan tinggi · '+(stats.statuses.review||0)+' tinjauan manual · '+(stats.statuses.confirm||0)+' konfirmasi';
  const matrix=stats[key].matrix, codes=Object.keys(matrix);
  table('matrix',['Acuan ↓',...codes],codes.map(a=>[a,...codes.map(b=>{
    if (!matrix[a][b]) return '·';
    const button=document.createElement('button');
    button.className=a===b?'hit':'miss';
    button.textContent=matrix[a][b];
    button.setAttribute('aria-label',a+' → '+b+' ('+matrix[a][b]+')');
    button.onclick=()=>{
      $('filter').selectedIndex=-1;
      show(active.filter(r=>r[key]===a&&r[key+'_pred']===b));
      $('count').scrollIntoView({block:'center'});
    };
    return button;
  })]));
  if (!$('filter').value) $('filter').value='wrong';
  filter();
}
async function batch(){
  stopped=false;
  live=[];
  const queue=data.tickets.filter(t=>t.split===$('split').value);
  $('start').disabled=$('split').disabled=$('download').disabled=true;
  $('stop').disabled=false;
  $('live').replaceChildren();
  $('progress').textContent='Memulai…';
  try {
    for (const t of queue) {
      if (stopped) break;
      const r={...t};
      try {
        const response=await fetch('/api/helpdesk/classify',{method:'POST',headers:{'Content-Type':'application/json','X-Medika-Request':'dashboard'},
          body:JSON.stringify({title:t.title,description:t.description})});
        if (!response.ok) r.error=response.status;
        else {
          const j=await response.json();
          Object.assign(r,{team_pred:j.team.code,request_kind_pred:j.request_kind.code,status:j.status});
        }
      } catch {r.error='koneksi';}
      live.push(r);
      const ok=live.filter(x=>!x.error);
      $('progress').textContent=live.length+'/'+queue.length+' · tim '+ratio(ok.filter(x=>x.team===x.team_pred).length,ok.length)+
        ' · jenis '+ratio(ok.filter(x=>x.request_kind===x.request_kind_pred).length,ok.length)+
        ' · kedua label '+ratio(ok.filter(match).length,ok.length)+' · error '+(live.length-ok.length);
      if (live.length>=3&&live.slice(-3).every(x=>x.error)) stopped=true;
    }
  } finally {
    $('progress').textContent+=(stopped?' · dihentikan':' · selesai');
    table('live',columns,live.map(details));
    $('start').disabled=$('split').disabled=$('download').disabled=false;
    $('stop').disabled=true;
  }
}
async function init(){
  data=await (await fetch('/static/evaluation.json')).json();
  for (const id of ['model','axis','split']) $(id).onchange=render;
  $('filter').onchange=filter;
  $('export').onclick=()=>download(visible);
  $('start').onclick=batch;
  $('stop').onclick=()=>{stopped=true;};
  $('download').onclick=()=>download(live);
  render();
  const ok=data.shadow.filter(r=>!r.error);
  $('agreement').textContent=ok.filter(r=>r.agreement).length+'/'+ok.length+' sepakat · '+ok.filter(r=>r.decision==='review').length+' tinjauan · '+ok.filter(r=>r.conflict).length+' konflik syarat wajib · '+(data.shadow.length-ok.length)+' error';
  table('shadow',['Kasus','Skor','Resmi','Nemotron','Keyakinan','Syarat gagal'],data.shadow.map(r=>[r.title,r.score,r.official,r.decision||'Error',pct(r.confidence),r.failed.join(', ')||'—']));
  $('dashboard').hidden=false;
  $('loading').hidden=true;
}
init().catch(()=>{$('loading').textContent='Data evaluasi tidak dapat dimuat.';});
