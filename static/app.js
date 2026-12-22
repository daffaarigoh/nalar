'use strict';

const $ = id => document.getElementById(id);
const TYPES = {sick_letter:'Sick leave letter',health_letter:'Health certificate',visit_letter:'Visit confirmation',prescription:'Prescription',referral:'Referral',receipt:'Receipt',blank_form:'Blank form',other:'Other document',unknown:'Unidentified'};
const CRITERIA = {image_readable:'Image readability',document_type:'Document type',patient_name:'Patient identity',issuer_present:'Issuing doctor or facility',sick_statement:'Illness or rest statement',dates_valid:'Supported dates and duration',date_consistency:'Rest period consistency',authorization:'Signature, QR and facility stamp',issuer_completeness:'Doctor and facility details',issuer_consistency:'Issuer consistency',facility_lookup:'Facility & location search',doctor_lookup:'Bukti dokter dan tempat praktik',issuer_supporting_details:'Administrative details',duration_reasonable:'Rest duration policy',issue_date_reasonable:'Issue date policy',no_uncertainties:'Reading clarity',ai_detection:'AI integrity',document_consistency:'Document and patient consistency',independent_ocr:'Independent reading evidence'};
const ACTIVE_MODEL = {id:'qwen-38',label:'DeepSeek V4.1 Flash (qwen-38)'};
const state = {file:null,url:null,run:null,busy:false,timer:null,retry:null,pollErrors:0,view:'upload',pane:'result',previewToken:0,pdfTask:null,pdfRenders:[]};
const mobileLayout = window.matchMedia('(max-width: 680px)');
let toastTimer;
let deleteTarget=null;
let deletePending=false;

function node(tag,text,className) {
  const element=document.createElement(tag);
  if (text!==undefined && text!==null) element.textContent=text;
  if (className) element.className=className;
  return element;
}
function icon(name) {
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  const use=document.createElementNS('http://www.w3.org/2000/svg','use');
  use.setAttribute('href','#i-'+name);svg.setAttribute('aria-hidden','true');svg.append(use);return svg;
}
function toast(message) {
  clearTimeout(toastTimer);$('toast').textContent=message;$('toast').hidden=false;
  toastTimer=setTimeout(()=>{$('toast').hidden=true;},6500);
}
function requestError(data,status) {
  const error=new Error(typeof data?.detail==='string'?data.detail:'Request failed.');
  error.status=status;return error;
}
function errorText(error) {
  const text=error?.message || '';
  if (error?.status===413 || /maksimal 10 MB|maks\. 10 MB|berukuran maksimal|Berkas maksimal/i.test(text)) return 'The file must be no larger than 10 MB.';
  if (/maksimal berisi \d+ halaman|minimal 1 halaman|1[–-]3 halaman|tiga halaman/.test(text)) return 'This PDF page count cannot be processed.';
  if (/PDF rusak|terkunci/.test(text)) return 'This PDF is damaged, locked, or unreadable. Choose another file.';
  if (/Gunakan berkas JPG|tidak valid atau rusak/.test(text)) return 'Please use a valid JPG, PNG, WEBP, BMP, TIFF, GIF, HEIC, or PDF.';
  if (/Gambar terlalu besar|Ukuran halaman/.test(text)) return 'This image cannot be read or is too large. Choose another file.';
  if (/antrean.*penuh/i.test(text) || error?.status===429) return 'The check queue is full. Please try again shortly.';
  if (/melew.*waktu|batas waktu|waktu tunggu/.test(text)) return 'The check timed out. Please try again.';
  if (/koneksi sedang berjalan/.test(text)) return 'A connection check is already in progress.';
  if (/Jawaban model terpotong/.test(text)) return 'The model response exceeded the output limit. No document verdict was produced. Please try again.';
  if (/tidak sesuai|belum sesuai format|Struktur jawaban|Jawaban model/.test(text)) return 'The model response could not be processed. Please try again.';
  if (/belum dapat dihubungi|Konfigurasi layanan|Model baseline/.test(text)) return 'The check service is unavailable. Please try again.';
  if (error?.status===404) return 'This result is no longer available.';
  if (error?.status===401 || error?.status===403) return 'The server could not authorize this request. Refresh the page and try again.';
  if (error?.status===409) return 'This document is still being processed. Please wait.';
  if (error?.status===422) return 'This file could not be read. Please choose a valid JPG, PNG, or PDF.';
  return 'The request could not be completed. Please try again.';
}
async function api(path,options={}) {
  const response=await fetch(path,{...options,headers:{'X-Medika-Request':'dashboard',...options.headers}});
  const data=await response.json().catch(()=>null);
  if (!response.ok || !data) throw requestError(data,response.status);
  return data;
}
function setView(view) {
  state.view=view;$('intake').hidden=view==='result';$('result-view').hidden=view!=='result';
  document.body.dataset.view=view;
  $('file-context').hidden=view!=='result';$('result-actions').hidden=view!=='result';
  $('upload-controls').hidden=view!=='upload';
  $('result-progress').hidden=view!=='processing';
}
function setBusy(busy) {
  state.busy=busy;$('app').setAttribute('aria-busy',String(busy));
  ['change-file','dropzone','add-file','delete-run','replace-file'].forEach(id=>{if($(id))$(id).disabled=busy;});
}
function choosePane(pane) {
  if (pane==='document'&&!mobileLayout.matches) pane='result';
  state.pane=pane;document.body.dataset.pane=pane;
  document.querySelectorAll('[data-pane-choice]').forEach(button=>{
    const selected=button.dataset.paneChoice===pane;
    button.setAttribute('aria-selected',String(selected));button.tabIndex=selected?0:-1;
  });
  $('result-panel').hidden=pane!=='result';$('ocr-panel').hidden=pane!=='ocr';
  $('file-preview').hidden=mobileLayout.matches&&pane!=='document';
  $('file-preview').setAttribute('role',mobileLayout.matches?'tabpanel':'region');
  $('file-preview').setAttribute('aria-labelledby',mobileLayout.matches?'pane-tab-document':'preview-title');
  $('analysis-content').hidden=mobileLayout.matches&&pane==='document';
}
function clearRetry() {
  state.retry=null;$('retry-box').hidden=true;$('result-retry-box').hidden=true;
}
function retry(message,action) {
  state.retry=action;
  const result=state.view==='result';
  $(result?'result-retry-message':'retry-message').textContent=message;
  $(result?'result-retry-box':'retry-box').hidden=false;
}
function progress(stage) {
  clearRetry();setView('processing');
  const uploading=stage==='uploading';document.body.dataset.phase=uploading?'uploading':'checking';
  const messages={uploading:'Uploading document',queued:'Waiting for processing',reading:'Preparing document',analyzing:'Checking document',checking:'Preparing result'};
  $('progress-title').textContent=messages[stage]||messages.queued;
  $('progress-note').textContent=`Using ${ACTIVE_MODEL.label}. Please wait.`;
  $('progress-filename').textContent=state.file?.name||state.run?.filename||'';
  $('file-extension').textContent=(state.file?.name.split('.').pop()||'FILE').toUpperCase();
  $('upload-percentage').hidden=true;
  $('upload-track').removeAttribute('aria-valuenow');$('upload-track').removeAttribute('aria-valuemin');$('upload-track').removeAttribute('aria-valuemax');
  $('upload-track').setAttribute('aria-label',uploading?'Uploading document':'Document check in progress');
}
function uploadProgress(event) {
  if (!event.lengthComputable || state.view!=='processing') return;
  const percentage=Math.min(100,Math.round(event.loaded/event.total*100));
  $('upload-percentage').hidden=false;$('upload-percentage').textContent=percentage+'%';
  $('upload-fill').style.width=percentage+'%';
  $('upload-track').setAttribute('aria-label','Upload progress');$('upload-track').setAttribute('aria-valuemin','0');
  $('upload-track').setAttribute('aria-valuemax','100');$('upload-track').setAttribute('aria-valuenow',String(percentage));
}
function sendFile(body) {
  return new Promise((resolve,reject)=>{
    const request=new XMLHttpRequest();request.open('POST','/api/runs');
    request.setRequestHeader('X-Medika-Request','dashboard');request.upload.addEventListener('progress',uploadProgress);
    request.onload=()=>{
      let data;try {data=JSON.parse(request.responseText);} catch {reject(requestError(null,request.status));return;}
      if (request.status<200||request.status>=300||!data?.id) reject(requestError(data,request.status));else resolve(data);
    };
    request.onerror=()=>reject(new Error('Network error'));
    request.onabort=()=>reject(new Error('Upload interrupted'));
    request.send(body);
  });
}
function disposePreview() {
  state.previewToken+=1;
  state.pdfRenders.forEach(task=>task.cancel());state.pdfRenders=[];
  if (state.pdfTask) state.pdfTask.destroy().catch(()=>{});
  state.pdfTask=null;
  if (state.url) URL.revokeObjectURL(state.url);
  state.url=null;
}
async function renderPdfPreview(file,token) {
  try {
    const pdfjs=await import('/static/pdfjs/pdf.min.mjs');
    if (token!==state.previewToken) return;
    pdfjs.GlobalWorkerOptions.workerSrc='/static/pdfjs/pdf.worker.min.mjs';
    const data=new Uint8Array(await file.arrayBuffer());
    if (token!==state.previewToken) return;
    const loading=pdfjs.getDocument({data,isEvalSupported:false,enableXfa:false,useSystemFonts:true});
    state.pdfTask=loading;
    const document=await loading.promise;
    if (token!==state.previewToken) return;
    const pages=node('div',null,'pdf-pages');
    $('preview-media').replaceChildren(pages);
    for (let index=1;index<=document.numPages;index+=1) {
      const page=await document.getPage(index);
      if (token!==state.previewToken) return;
      const original=page.getViewport({scale:1});
      const viewport=page.getViewport({scale:Math.min(2,1200/original.width)});
      const wrapper=node('div',null,'pdf-page');const canvas=node('canvas');
      canvas.width=Math.ceil(viewport.width);canvas.height=Math.ceil(viewport.height);
      canvas.setAttribute('role','img');canvas.setAttribute('aria-label',`Document page ${index} of ${document.numPages}`);
      wrapper.append(canvas,node('span',`Page ${index} of ${document.numPages}`,'pdf-page-label'));pages.append(wrapper);
      const task=page.render({canvas,canvasContext:canvas.getContext('2d',{alpha:false}),viewport});
      state.pdfRenders.push(task);await task.promise;
      state.pdfRenders=state.pdfRenders.filter(item=>item!==task);page.cleanup();
    }
  } catch (error) {
    if (token!==state.previewToken) return;
    const message=node('div',null,'preview-unavailable');
    message.append(icon('file'),node('p','The PDF preview is unavailable. Your document check will continue.'));
    const link=node('a','Download PDF','text-button');link.href=state.url;link.download=file.name;
    message.append(link);$('preview-media').replaceChildren(message);
  }
}
function showPreview(file) {
  disposePreview();state.url=URL.createObjectURL(file);
  const pdf=file.name.toLowerCase().endsWith('.pdf');
  $('preview-media').classList.toggle('pdf-preview',pdf);$('preview-media').scrollTop=0;
  if (pdf) {
    $('preview-media').replaceChildren(node('p','Preparing PDF preview…','preview-loading'));
    renderPdfPreview(file,state.previewToken);
  } else {
    const preview=node('img');preview.src=state.url;preview.alt='Uploaded document';
    preview.onerror=()=>{
      const message=node('div',null,'preview-unavailable');
      message.append(icon('file'),node('p','Browser preview is unavailable for this image format. Your document check will continue.'));
      $('preview-media').replaceChildren(message);
    };
    $('preview-media').replaceChildren(preview);
  }
}
async function selectFile(file) {
  if (!file||state.busy) return;
  const extension=file.name.split('.').pop().toLowerCase();
  if (!['jpg','jpeg','jfif','png','webp','bmp','tif','tiff','gif','heic','heif','pdf'].includes(extension)) return toast('Please use JPG, PNG, WEBP, BMP, TIFF, GIF, HEIC, or PDF.');
  if (!file.size||file.size>10*1024*1024) return toast('Choose a non-empty file no larger than 10 MB.');
  clearTimeout(state.timer);clearRetry();state.file=file;state.run=null;state.pollErrors=0;$('file-input').value='';
  showPreview(file);$('file-name').textContent=file.name;$('file-size').textContent=formatBytes(file.size);
  $('result-content').replaceChildren();$('ocr-text').textContent='';
  await upload();
}
async function upload() {
  if (!state.file||state.busy) return;
  setBusy(true);progress('uploading');$('upload-fill').style.width='0%';
  const body=new FormData();body.append('file',state.file);body.append('model',ACTIVE_MODEL.id);
  try {state.run=await sendFile(body);await poll(state.run.id);}
  catch (error) {
    setBusy(false);$('progress-title').textContent='Upload could not be completed';
    $('progress-note').textContent='No check result is available.';
    retry(errorText(error),upload);
  }
}
function schedulePoll(id) {clearTimeout(state.timer);state.timer=setTimeout(()=>poll(id),1200);}
async function poll(id) {
  setBusy(true);clearRetry();
  let run;
  try {run=await api('/api/runs/'+encodeURIComponent(id));}
  catch (error) {
    state.pollErrors+=1;
    if (state.pollErrors<3) return schedulePoll(id);
    setBusy(false);$('progress-title').textContent='Connection interrupted';$('progress-note').textContent='Your result has not been loaded yet.';
    retry('Reconnect to retrieve the existing check result.',()=>{state.pollErrors=0;return poll(id);});return;
  }
  state.run=run;state.pollErrors=0;
  if (['queued','running'].includes(run.state)) {progress(run.stage);schedulePoll(id);}
  else {setBusy(false);renderResult(run);}
}
function formatBytes(bytes) {return bytes>=1024*1024?(bytes/(1024*1024)).toFixed(1)+' MB':Math.max(1,Math.round(bytes/1024))+' KB';}
function savedFacilityCheck(dir) {
  if (!dir?.facility_status) return null;
  const rec=dir.matched_record||{};
  const source=rec.source||dir.lookup_provider||(dir.lookup_attempts||[]).at(-1)?.provider;
  const provider={google_places_live:'Google Places',web_search_live:'Web Search Internal',tomtom_live:'TomTom',osm_nominatim_live:'OpenStreetMap'}[source]||'layanan pencarian';
  const place=[rec.official_name,rec.city,rec.province].filter(Boolean).join(', ');
  const outcomes={
    matched_live:['pass','Ditemukan',`Nama dan lokasi cocok dengan ${provider}: ${place}.`],
    matched:['pass','Ditemukan',`Fasilitas cocok dengan referensi tersimpan: ${place}.`],
    matched_region:['partial','Wilayah umum cocok',`Nama ditemukan di ${provider}; kota spesifik belum terkonfirmasi. ${place}`],
    matched_name_only:['partial','Nama cocok',`Nama ditemukan di ${provider}; data lokasi belum lengkap. ${place}`],
    reference_conflict:['fail','Lokasi berbeda',`Lokasi hasil ${provider} belum cocok dengan surat. ${place}`],
    city_mismatch:['fail','Lokasi berbeda',`Lokasi hasil ${provider} belum cocok dengan surat. ${place}`],
    lookup_error:['partial','Layanan terganggu','Layanan pencarian mengalami gangguan; hasil belum tersedia.'],
    quota_exceeded:['partial','Kuota tercapai','Kuota layanan pencarian tercapai.'],
    out_of_scope:['partial','Di luar cakupan','Lokasi berada di luar cakupan pencarian aktif.'],
  };
  const searched=dir.lookup_enabled||(dir.lookup_attempts||[]).some(item=>item.status==='completed');
  const [status,assessment,detail]=outcomes[dir.facility_status]||(searched?['fail','Tidak ditemukan',`Pencarian ${provider} belum menemukan kecocokan fasilitas.`]:['partial','Belum diperiksa','Hasil pencarian fasilitas belum tersedia.']);
  // Saved verdicts retain their original score. This row only presents stored lookup facts.
  return {code:'facility_lookup',kind:'weighted',status,assessment,detail,passed:status==='pass',hard_fail:false};
}
function searchAttemptsTrace(list) {
  const attempts=Array.isArray(list)?list:[];
  const providers={google_places_live:'Google Places',web_search_live:'Web Search'};
  const statuses={quota_exceeded:'kuota tercapai',rate_limited:'batas laju tercapai',auth_error:'akses API bermasalah',budget_error:'pengaman kuota bermasalah',unsupported_type:'jenis faskes di luar cakupan API RS',insufficient_name:'nama terlalu singkat',upstream_error:'layanan terganggu',schema_error:'format respons bermasalah',not_configured:'belum dikonfigurasi'};
  return attempts.filter(item=>item&&providers[item.provider]).map(item=>{
    const label=providers[item.provider]+(item.role==='fallback'?' (cadangan)':'');
    const count=Number.isInteger(item.candidate_count)&&item.candidate_count>=0?item.candidate_count:null;
    const outcome=statuses[item.status]||(item.status==='completed'&&count!==null?`${count} kandidat`:'hasil belum tersedia');
    const http=Number.isInteger(item.http_status)?` · HTTP ${item.http_status}`:(item.http_request_attempted===false?' · tanpa request HTTP':'');
    return `${label}: ${outcome}${http}`;
  }).join(' → ');
}
function facilitySearchTrace(dir) {return searchAttemptsTrace(dir?.lookup_attempts);}
function doctorSearchTrace(dir) {
  const attempts=Array.isArray(dir?.doctor_lookup_attempts)?dir.doctor_lookup_attempts:[];
  const sentences=attempts.filter(item=>item&&['web_search_live','official_page','public_directory'].includes(item.provider)).map((item,index)=>{
    if (item.provider==='public_directory') return 'NALAR mencocokkan ulang dokter dengan salinan halaman resmi yang tersimpan.';
    if (item.phase==='facility_authority_profile') {
      if (item.status!=='completed') return 'Profil faskes dari Kemenkes belum dapat dibuka.';
      return item.candidate_count>0?'Profil faskes dari Kemenkes menautkan situs resmi faskes.':'Profil Kemenkes belum memberikan tautan resmi untuk cabang ini.';
    }
    if (item.phase==='facility_authority_index'||item.phase==='jakarta_facility_index') {
      const index=item.phase==='facility_authority_index'?'Daftar faskes Kemenkes':'Daftar faskes Dinas Kesehatan DKI';
      if (item.status!=='completed') return `${index} belum dapat dibuka.`;
      return item.candidate_count>0?`${index} memberikan tautan yang sesuai.`:`${index} belum memberikan tautan yang sesuai.`;
    }
    if (item.phase==='official_site_search') {
      if (item.status!=='completed') return 'Pencarian di situs resmi faskes belum selesai.';
      return item.candidate_count>0?'Pencarian di situs resmi faskes menemukan profil dokter.':'Pencarian di situs resmi faskes belum menemukan profil dokter.';
    }
    if (item.provider==='official_page') return item.status==='completed'?'Halaman jadwal atau daftar dokter pada situs resmi faskes berhasil diperiksa.':'Halaman jadwal atau daftar dokter pada situs resmi faskes belum dapat diperiksa.';
    const phases={medical_education:'Pencarian pendidikan kedokteran di indeks PDDikti, LinkedIn dan kampus',public_name:'Pencarian nama lengkap di web publik',confirmed_facility:'Pencarian ulang dengan nama faskes dan kota dari hasil pencocokan',official_site:'Pencarian di situs resmi faskes',authority_site:'Pencarian dokter di situs faskes yang dirujuk Kemenkes',doctor_city:'Pencarian lebih luas dengan nama dokter dan kota',doctor_facility:'Pencarian nama dokter dan faskes',facility_roster:'Pencarian jadwal dokter di faskes',facility_authority:'Pencarian profil faskes di situs Kemenkes'};
    const search=phases[item.phase]||(index===0?'Pencarian nama dokter dan faskes':'Pencarian lanjutan');
    if (['quota_exceeded','rate_limited'].includes(item.status)) return `${search} belum selesai karena batas pemakaian layanan tercapai.`;
    if (item.status==='not_configured') return `${search} tidak dijalankan karena layanan belum diaktifkan.`;
    if (item.status==='queue_timeout') return `${search} belum dijalankan karena waktu tunggu antrean Lisa habis.`;
    if (item.status==='budget_exhausted') return `${search} dilewati karena sisa waktu pemeriksaan terlalu singkat.`;
    if (item.status==='read_timeout') return `${search} kehabisan waktu menunggu jawaban Lisa.`;
    if (item.status!=='completed') return `${search} belum selesai karena layanan pencarian bermasalah.`;
    const count=Number.isInteger(item.candidate_count)&&item.candidate_count>=0?item.candidate_count:null;
    if (count===null) return `${search} selesai; jumlah hasil web tidak tersedia.`;
    return count===0?`${search} tidak menemukan hasil web.`:`${search} menemukan ${count} hasil web.`;
  });
  const hasResults=attempts.some(item=>item?.status==='completed'&&Number.isInteger(item.candidate_count)&&item.candidate_count>0);
  if (hasResults&&dir?.doctor_lookup_status==='not_found') sentences.push('Hasil yang ditemukan belum cukup cocok untuk menjadi bukti profil atau tempat praktik dokter ini.');
  return sentences.join(' ');
}
function doctorSearchDetail(dir,fallback) {
  const descriptions={
    not_found:'Belum ditemukan bukti publik yang cukup untuk mengaitkan dokter dengan faskes pada surat ini. Ini tidak berarti dokter tidak bekerja di sana atau suratnya palsu.',
    doctor_found_unlinked:'Profil dokter ditemukan di web, tetapi belum ada bukti yang cukup bahwa dokter ini berpraktik di faskes pada surat.',
    affiliation_indication:'Nama dokter dan faskes muncul bersama dalam hasil web, tetapi sumber yang tersedia belum cukup untuk memastikan tempat praktik dokter.',
    lookup_error:'Pencarian dokter belum dapat diselesaikan karena layanan pencarian bermasalah. Belum ada kesimpulan tentang dokter atau tempat praktiknya.',
    quota_exceeded:'Pencarian dokter belum dapat diselesaikan karena batas pemakaian layanan tercapai. Silakan coba lagi nanti.',
  };
  let detail=descriptions[dir?.doctor_lookup_status];
  const timeLimited=Array.isArray(dir?.doctor_lookup_attempts)&&dir.doctor_lookup_attempts.some(a=>['queue_timeout','budget_exhausted'].includes(a?.status));
  if (timeLimited&&dir.doctor_lookup_status==='lookup_error') detail='Waktu pemeriksaan habis sebelum semua pencarian dapat dijalankan. Belum ada kesimpulan tentang dokter atau tempat praktiknya.';
  if (!detail) return fallback;
  if (dir?.doctor_search_incomplete&&!['lookup_error','quota_exceeded'].includes(dir.doctor_lookup_status)) detail+=timeLimited?' Sebagian pencarian belum selesai dalam waktu yang tersedia.':' Sebagian pencarian belum selesai karena layanan bermasalah.';
  if (dir?.doctor_matched_record&&!dir.doctor_matched_record.source_url) detail+=' Tautan ke sumber asli belum tersedia; informasi ini baru berasal dari ringkasan pencarian.';
  return detail;
}
function doctorSearchAssessment(dir,fallback) {
  return {not_found:'Belum ada bukti yang cukup',doctor_found_unlinked:'Tempat praktik belum terbukti',affiliation_indication:fallback||'Perlu konfirmasi tempat praktik',lookup_error:'Pencarian belum selesai',quota_exceeded:'Batas pencarian tercapai'}[dir?.doctor_lookup_status]||fallback;
}
const DOCTOR_LEVELS = new Map([
  [100,'Sumber resmi mencantumkan dokter di faskes ini.'],
  [75,'Profil dokter ditemukan, tempat praktik belum terkonfirmasi.'],
  [50,'Ada jejak pendidikan kedokteran, profesi belum terkonfirmasi.'],
  [25,'Nama ditemukan tanpa bukti profesi dokter.'],
  [0,'Pencarian selesai tanpa jejak publik yang cocok.'],
]);
function doctorInsight(check,fields,dir) {
  const score=check.confidence;
  const name=typeof fields?.doctor_name==='string'?fields.doctor_name.trim():'';
  const facility=typeof fields?.facility_name==='string'?fields.facility_name.trim():'';
  const record=dir?.doctor_matched_record;
  if (score===100 && name && facility) {
    return record?.evidence_structure==='schedule_row'
      ? `${name} tercantum dalam jadwal resmi ${facility}.`
      : `Situs resmi ${facility} mencantumkan ${name} sebagai dokter.`;
  }
  if (score===75 && record?.location_status==='conflict') return 'Profil dokter ditemukan, tetapi lokasi praktik berbeda.';
  if (score===75 && record?.specialty_status==='conflict') return 'Nama dokter cocok, tetapi spesialisasinya berbeda.';
  if (score===75 && record?.source_stale) return 'Informasi praktik dokter belum terkini.';
  if (DOCTOR_LEVELS.has(score)) return DOCTOR_LEVELS.get(score);
  if (dir?.doctor_lookup_enabled===false) return 'Pencarian dokter tidak diaktifkan.';
  const state=check.lookup_status||dir?.doctor_lookup_status;
  const messages={
    insufficient_name:'Nama dokter terlalu singkat untuk dicocokkan.',
    identity_uncertain:'Identitas dokter belum cukup jelas untuk dinilai.',
    quota_exceeded:'Kuota pencarian habis. Coba lagi nanti.',
    lookup_error:'Pencarian terganggu. Coba lagi nanti.',
    unverified:'Nama dokter atau faskes belum dapat diperiksa.',
  };
  return messages[state]||check.assessment||'Bukti dokter belum dapat dinilai.';
}
function renderDoctorConfidence(detail,header,check,result) {
  const dir=result.verification_signals?.directory_lookup;
  const score=check.confidence;
  const graded=DOCTOR_LEVELS.has(score);
  const badge=node('span',null,'doctor-confidence');
  badge.append(node('span','Kekuatan bukti publik ','sr-only'),node('strong',graded?`${score}%`:'N/A'));
  header.append(badge);
  const insight=node('p',doctorInsight(check,result.fields,dir),'doctor-insight');
  if (graded && dir?.doctor_search_incomplete) insight.append(node('span','Pencarian belum lengkap','doctor-incomplete'));
  detail.append(insight);
  const more=node('details',null,'doctor-details');
  more.append(node('summary','Detail pencarian'));
  detail.append(more);
  return more;
}
function doctorScoreGuide(check) {
  const guide=node('details',null,'doctor-guide');
  guide.append(node('summary','Arti skor'));
  const levels=node('ul');
  for (const [value,meaning] of DOCTOR_LEVELS) {
    const item=node('li');
    if (value===check.confidence) item.setAttribute('aria-current','true');
    item.append(node('b',`${value}%`),node('span',meaning));
    levels.append(item);
  }
  guide.append(levels,node('p','N/A berarti bukti belum dapat dinilai. Skor ini tidak memastikan keaslian surat.','criterion-evidence'));
  return guide;
}
function renderConsiderations(content,result) {
  const checks=Array.isArray(result.checks)?result.checks.filter(check=>check&&typeof check==='object'):[];
  if (!checks.some(check=>check.code==='facility_lookup')) {const saved=savedFacilityCheck(result.verification_signals?.directory_lookup);if(saved)checks.push(saved);}
  if (!checks.length) return;
  const section=node('section',null,'considerations');
  section.setAttribute('aria-label','Assessment considerations');
  section.append(node('h4','What informed this result'));
  for (const [kind,title] of [['hard_gate','Required criteria'],['weighted','Scored criteria']]) {
    const entries=checks.filter(check=>kind==='hard_gate'?check.kind!=='weighted':check.kind==='weighted');
    if (!entries.length) continue;
    const group=node('div',null,'criteria-group');group.append(node('h5',title));
    const list=node('ul',null,'criteria-list');
    for (const check of entries) {
      const gradedDoctor=check.code==='doctor_lookup'&&Object.hasOwn(check,'confidence');
      const legacyDoctor=check.code==='doctor_lookup'&&check.assessment==='Dokter terkonfirmasi di faskes';
      const status=legacyDoctor?'partial':check.hard_fail?'fail':['pass','partial','fail'].includes(check.status)?check.status:check.passed===true?'pass':check.passed===false?'fail':'unknown';
      const row=node('li',null,'criterion '+status);row.dataset.check=check.code||'';
      const mark=node('span',null,'criterion-icon');mark.append(icon(status==='pass'?'check':status==='fail'?'x':'info'));
      const detail=node('div',null,'criterion-body');const header=node('div',null,'criterion-heading');
      const label=node('span',CRITERIA[check.code]||check.label||'Document criterion','criterion-label');
      const meta=node('span',null,'criterion-meta');
      if (check.kind==='weighted'&&check.hard_fail) meta.append(node('span','Blocking','criterion-blocking'));
      header.append(label,meta);detail.append(header);
      let evidenceBox=detail;
      if (gradedDoctor) {
        detail.lang='id';
        evidenceBox=renderDoctorConfidence(detail,meta,check,result);
        if (check.excluded) evidenceBox.append(node('p','Skor akhir dihitung dari 96 poin lainnya.','criterion-evidence'));
      } else {
        const dir=result.verification_signals?.directory_lookup;
        const assessmentText=legacyDoctor?'Indikasi keterkaitan di web (hasil lama)':check.code==='doctor_lookup'?doctorSearchAssessment(dir,check.assessment):check.assessment;
        meta.append(node('span',assessmentText||(status==='pass'?'Met':status==='partial'?'Partially met':status==='fail'?'Not met':'Not available'),'criterion-status'));
        const checkDetail=check.code==='doctor_lookup'?doctorSearchDetail(dir,check.detail):check.detail;
        if (typeof checkDetail==='string' && checkDetail) {const evidence=node('p',checkDetail,'criterion-evidence');evidence.lang=check.code==='doctor_lookup'?'id':'';detail.append(evidence);}
      }
      if (check.code==='facility_lookup') {
        const trace=facilitySearchTrace(result.verification_signals?.directory_lookup);
        if (trace) {const path=node('p',trace,'criterion-evidence');path.lang='id';path.dataset.searchTrace='';detail.append(path);}
      }
      if (check.code==='doctor_lookup') {
        const dir=result.verification_signals?.directory_lookup;
        const snippet=dir?.doctor_matched_record?.matched_snippet;
        if (typeof snippet==='string' && snippet.trim()) {
          const structure=dir?.doctor_matched_record?.evidence_structure;
          const caption=structure==='schedule_row'?'Baris jadwal yang ditemukan':structure==='doctor_card'?'Kartu dokter yang ditemukan':structure==='doctor_heading'?'Nama pada daftar dokter cabang':'Cuplikan';
          const snip=node('p',gradedDoctor?snippet.trim():`${caption}: ${snippet.trim()}`,'criterion-evidence');
          snip.lang='id';
          evidenceBox.append(snip);
        }
        if (!gradedDoctor && dir?.doctor_matched_record?.location_source==='official_page_identity') {
          const message=dir.doctor_matched_record.location_status==='matched'?'Identitas dan lokasi faskes dicocokkan dari keterangan pada halaman sumber yang sama.':'Identitas faskes dicocokkan dari keterangan pada halaman sumber yang sama.';
          const context=node('p',message,'criterion-evidence');context.lang='id';evidenceBox.append(context);
        }
        const evidence=Array.isArray(dir?.doctor_evidence)&&dir.doctor_evidence.length?dir.doctor_evidence:[dir?.doctor_matched_record].filter(Boolean);
        const seenSources=new Set();
        for (const item of evidence.slice(0,5)) {
          let url;
          try {url=new URL(item.source_url);} catch {continue;}
          if (!['https:','http:'].includes(url.protocol)||url.username||url.password||seenSources.has(url.href)) continue;
          seenSources.add(url.href);
          const source=node('p',null,'criterion-evidence');source.lang='id';source.dataset.doctorSource='';
          const link=node('a',item.matched_title||url.hostname);link.href=url.href;link.target='_blank';link.rel='noopener noreferrer';link.referrerPolicy='no-referrer';
          source.append(link);
          const level=item.evidence_level==='official_page'?'halaman sumber resmi':item.evidence_level==='official_page_limited'?'halaman resmi, bukti terbatas':'indikasi dari hasil pencarian';
          const methods={pdf_text:'Teks PDF',pdf_ocr:'OCR PDF',image_ocr:'OCR gambar'};
          if (methods[item.evidence_structure]) source.append(document.createTextNode(` · ${methods[item.evidence_structure]} · halaman ${item.source_page}`));
          const pageNotes={source_decode_error:'berkas tidak dapat dibaca',source_no_text:'teks jadwal tidak terbaca',source_unavailable:'halaman tidak dapat dibaca',source_timeout:'halaman belum selesai dibaca',unsupported_content:'format halaman belum dapat dibaca',source_too_large:'halaman terlalu besar untuk dibaca',source_budget_reached:'belum semua sumber sempat diperiksa',unsafe_source:'halaman sumber belum dapat dibuka dengan aman',no_doctor_text:'isi profil belum dapat dibaca'};
          const limitations=[pageNotes[item.page_status],item.location_status==='conflict'?'lokasi berbeda':item.location_status==='unknown'?'kecocokan kota belum dapat ditentukan':null,item.specialty_status==='conflict'?'spesialisasi berbeda':null].filter(Boolean).join(' · ');
          source.append(document.createTextNode(` · ${level}${item.source_date?` · tanggal sumber: ${item.source_date}`:' · tanggal sumber tidak tersedia'}${item.source_stale?' · informasi lama/perlu pemeriksaan':''}${limitations?` · ${limitations}`:''}`));
          evidenceBox.append(source);
        }
        const attempts=Array.isArray(dir?.doctor_lookup_attempts)?dir.doctor_lookup_attempts:[];
        const referrals=[...evidence.slice(0,5).map(item=>item.source_authority_url),
          ...attempts.filter(item=>item?.phase==='facility_authority_profile'&&item.candidate_count>0).map(item=>item.source_url)];
        for (const value of referrals.filter(Boolean)) {
          let authority;
          try {authority=new URL(value);} catch {continue;}
          if (authority.origin!=='https://keslan.kemkes.go.id'||authority.username||authority.password||seenSources.has(authority.href)) continue;
          seenSources.add(authority.href);
          const referral=node('p',null,'criterion-evidence');referral.lang='id';
          const reference=node('a','Profil faskes di Kemenkes');
          reference.href=authority.href;reference.target='_blank';reference.rel='noopener noreferrer';reference.referrerPolicy='no-referrer';
          referral.append(reference);evidenceBox.append(referral);
        }
        const checkedAt=dir?.doctor_checked_at||dir?.doctor_matched_record?.checked_at;
        if (checkedAt&&!Number.isNaN(Date.parse(checkedAt))) {const time=node('p',`Diperiksa: ${new Date(checkedAt).toLocaleString('id-ID')}`,'criterion-evidence');time.lang='id';evidenceBox.append(time);}
        if (gradedDoctor && dir?.doctor_matched_record && !dir.doctor_matched_record.source_url) {
          evidenceBox.append(node('p','Tautan sumber asli tidak tersedia.','criterion-evidence'));
        }
        const trace=doctorSearchTrace(dir);
        if (trace) {
          const path=node('p',trace,'criterion-evidence');path.lang='id';path.dataset.doctorSearchTrace='';
          if (gradedDoctor) {
            const history=node('details',null,'doctor-history');
            history.append(node('summary','Riwayat pencarian'),path);
            evidenceBox.append(history);
          } else evidenceBox.append(path);
        }
      }
      const explanation=(result.explanation||[]).find(item=>item.code===check.code);
      if (explanation?.action) {const action=node('p',explanation.action,'criterion-action');action.lang='';evidenceBox.append(action);}
      if (gradedDoctor) evidenceBox.append(doctorScoreGuide(check));
      if (typeof check.points==='number' && typeof check.max_points==='number') {
        const points=node('span',`${check.points} / ${check.max_points} ${gradedDoctor?'poin':'points'}`,'criterion-points');
        (gradedDoctor?meta:detail).append(points);
      }
      row.append(mark,detail);list.append(row);
    }
    group.append(list);section.append(group);
  }
  content.append(section);
}
function renderAIInspection(content,ai) {
  if (!ai?.enabled||ai.status!=='completed') return;
  const passed=typeof ai.score==='number'&&typeof ai.threshold==='number'&&ai.score<ai.threshold&&!ai.ai_provenance?.detected;
  content.append(node('p',passed?'Integritas AI: skor pemeriksaan berada di bawah ambang deteksi.':'Integritas AI: ditemukan indikator yang melewati aturan pemeriksaan.','ai-screening'));
}
function renderResult(run) {
  clearRetry();setView('result');choosePane('result');document.body.dataset.phase='result';
  const failed=run.state==='failed';const result=run.result||{};const fields=result.fields||{};
  const status=failed?'failed':typeof result.passed==='boolean'?(result.passed?'pass':'fail'):'unavailable';
  // The server owns the verdict and score; document type is a separate field.
  const passed=typeof result.passed==='boolean'?result.passed:null;
  $('output-title').textContent=failed?'Unable to process document':status==='needs_review'?'Document needs review':'Document checked';
  $('file-name').textContent=run.filename||state.file?.name||'Document';
  $('file-size').textContent=[run.mime==='application/pdf'?'PDF':state.file?.name.split('.').pop().toUpperCase(),run.pages?run.pages+(run.pages===1?' page':' pages'):null,run.size?formatBytes(run.size):null].filter(Boolean).join(' · ');
  $('result-panel').dataset.result=status||'needs_review';
  $('result-badge').className='result-badge '+(status||'needs_review');
  $('result-badge').textContent=failed?'Service issue':status==='needs_review'?'Needs review':passed===true?'Passed':passed===false?'Not passed':'Unavailable';
  const content=$('result-content');content.replaceChildren();content.scrollTop=0;
  const heading=node('div',null,'decision-line');const mark=node('span',null,'decision-icon');
  mark.append(icon(failed?'info':passed===true?'check':passed===false?'x':'info'));
  const title=failed?'Processing failed':status==='needs_review'?'Needs review':passed===true?'Passed checks':passed===false?'Did not pass checks':'Result unavailable';
  heading.append(mark,node('h3',title));content.append(heading);
  if (!failed) {
    const metadata=node('div',null,'result-metadata');
    const vsig=result.verification_signals||{};
    const qr=vsig.qr_decode;
    if (TYPES[fields.document_type]) metadata.append(node('span',TYPES[fields.document_type],'document-type'));
    const modelLabel=run.model_label||run.model;
    if (modelLabel) metadata.append(node('span',modelLabel,'result-model'));
    if (typeof result.score==='number') {
      metadata.append(node('span',`Score ${result.score}/${typeof result.max_score==='number'?result.max_score:100}`));
      if (typeof result.threshold==='number') metadata.append(node('span',`Threshold ${result.threshold}`));
    }
    if (qr&&qr.detected) {
      metadata.append(node('span',qr.domain?`QR decoded (${qr.domain})`:'QR decoded'));
    }
    content.append(metadata);
    const reason=typeof result.decision_summary==='string'?result.decision_summary:(result.reasons||[]).find(value=>typeof value==='string'&&value!==fields.summary);
    if (reason) {const paragraph=node('p',reason,'source-reason');paragraph.lang='';content.append(paragraph);}
    const ai=vsig.ai_detection;
    renderAIInspection(content,ai,run.id);

    renderConsiderations(content,result);
  } else {
    content.append(node('p',errorText(new Error(run.error||''))));
    retry('A processing error is separate from the document verdict.',upload);
  }
  $('ocr-text').textContent=run.ocr_text||fields.transcribed_text||'No extracted text is available.';
  $('ocr-panel').querySelector('.ocr-scroll').scrollTop=0;
  $('delete-run').hidden=!run.id;
}
function reset() {
  clearTimeout(state.timer);disposePreview();
  state.url=null;state.file=null;state.run=null;state.pollErrors=0;clearRetry();setBusy(false);setView('upload');choosePane('result');
  document.body.dataset.phase='upload';$('file-input').value='';$('preview-media').replaceChildren();$('result-content').replaceChildren();$('ocr-text').textContent='';$('delete-run').hidden=true;
}
async function checkConnection() {
  $('check-connection').disabled=true;
  try {
    const provider=await api('/api/provider/check',{method:'POST'});
    $('connection-notice').hidden=!!provider.ready;
    $('connection-message').textContent='The check service is currently unavailable.';
  } catch (error) {
    $('connection-notice').hidden=false;
    $('connection-message').textContent='Unable to connect to the server.';
  } finally {$('check-connection').disabled=false;}
}
['dropzone','add-file','change-file','replace-file'].forEach(id=>$(id)?.addEventListener('click',()=>{if(!state.busy)$('file-input').click();}));
$('file-input').addEventListener('change',event=>selectFile(event.target.files[0]));
['dragenter','dragover'].forEach(name=>$('dropzone').addEventListener(name,event=>{event.preventDefault();if(!state.busy)$('dropzone').classList.add('dragover');}));
['dragleave','drop'].forEach(name=>$('dropzone').addEventListener(name,event=>{event.preventDefault();$('dropzone').classList.remove('dragover');}));
$('dropzone').addEventListener('drop',event=>{if(event.dataTransfer.files.length!==1)return toast('Please add one document at a time.');selectFile(event.dataTransfer.files[0]);});
['retry-button','result-retry-button'].forEach(id=>$(id).addEventListener('click',async()=>{
  const action=state.retry;if(!action||state.busy)return;$(id).disabled=true;
  try {await action();} finally {$(id).disabled=false;}
}));
document.querySelectorAll('[data-pane-choice]').forEach(button=>button.addEventListener('click',()=>choosePane(button.dataset.paneChoice)));
document.querySelector('[role="tablist"]').addEventListener('keydown',event=>{
  if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
  const tabs=[...document.querySelectorAll('[data-pane-choice]')].filter(tab=>tab.offsetParent!==null);
  const current=tabs.indexOf(document.activeElement);if(current<0)return;
  event.preventDefault();
  const next=event.key==='Home'?0:event.key==='End'?tabs.length-1:(current+(event.key==='ArrowRight'?1:-1)+tabs.length)%tabs.length;
  choosePane(tabs[next].dataset.paneChoice);tabs[next].focus();
});
mobileLayout.addEventListener('change',()=>choosePane(state.pane));
$('check-connection').addEventListener('click',checkConnection);
$('delete-run').addEventListener('click',()=>{
  if(!state.run?.id||state.busy||$('delete-dialog').open)return;
  deleteTarget=state.run.id;
  $('delete-filename').textContent=state.run.filename||state.file?.name||'Uploaded file';
  $('delete-error').hidden=true;
  $('delete-dialog').showModal();
  $('delete-cancel').focus({preventScroll:true});
});
function closeDeleteDialog() {
  if(!deletePending)$('delete-dialog').close();
}
['delete-close','delete-cancel'].forEach(id=>$(id).addEventListener('click',closeDeleteDialog));
$('delete-dialog').addEventListener('cancel',event=>{
  if(deletePending)event.preventDefault();
});
$('delete-dialog').addEventListener('keydown',event=>{
  if(event.key!=='Tab')return;
  const buttons=[...$('delete-dialog').querySelectorAll('button:not(:disabled)')];
  const first=buttons[0],last=buttons[buttons.length-1];
  if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
  else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
});
$('delete-dialog').addEventListener('click',event=>{
  if(event.target!==$('delete-dialog'))return;
  const bounds=$('delete-dialog').getBoundingClientRect();
  if(event.clientX<bounds.left||event.clientX>bounds.right||event.clientY<bounds.top||event.clientY>bounds.bottom)closeDeleteDialog();
});
$('delete-dialog').addEventListener('close',()=>{
  deleteTarget=null;
  $('delete-error').hidden=true;
});
$('delete-confirm').addEventListener('click',async()=>{
  if(deletePending||state.busy||!$('delete-dialog').open)return;
  if(!deleteTarget||deleteTarget!==state.run?.id){closeDeleteDialog();return;}
  deletePending=true;setBusy(true);
  $('delete-dialog').setAttribute('aria-busy','true');
  ['delete-confirm','delete-cancel','delete-close'].forEach(id=>{$(id).disabled=true;});
  $('delete-confirm').textContent='Deleting…';$('delete-error').hidden=true;
  try {
    await api('/api/runs/'+encodeURIComponent(deleteTarget),{method:'DELETE'});
    $('delete-dialog').close();reset();$('add-file').focus({preventScroll:true});
  } catch(error) {
    $('delete-error').textContent=errorText(error);$('delete-error').hidden=false;
  } finally {
    deletePending=false;setBusy(false);
    $('delete-dialog').setAttribute('aria-busy','false');
    ['delete-confirm','delete-cancel','delete-close'].forEach(id=>{$(id).disabled=false;});
    $('delete-confirm').textContent='Delete file';
  }
});
window.addEventListener('beforeunload',()=>{if(state.url)URL.revokeObjectURL(state.url);clearTimeout(state.timer);});
checkConnection();
