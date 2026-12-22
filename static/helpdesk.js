const el = id => document.getElementById(id);
const form = document.querySelector('form');
const percent = value => value.toLocaleString('id-ID', {style:'percent', maximumFractionDigits:1});

function message(text, status = '') {
  el('message').textContent = text;
  el('message').dataset.status = status;
  el('result').hidden = true;
}

function clearResult() {
  message('Isi detail tiket untuk melihat prediksi dan alternatifnya.');
  el('count').textContent = el('description').value.length + ' / 1000';
}
form.oninput = clearResult;
form.onreset = () => queueMicrotask(clearResult);

function prediction(id, label, data) {
  const heading = document.createElement('p');
  heading.textContent = label + ' · ' + data.code;
  const row = document.createElement('article');
  const score = document.createElement('b');
  score.textContent = percent(data.confidence);
  row.append(data.name, score);
  const alt = document.createElement('p');
  alt.className = 'alt';
  alt.textContent = 'Alternatif: ' + data.alternatives.map(a => a.name + ' (' + percent(a.probability) + ')').join(' · ');
  el(id).replaceChildren(heading, row, alt);
}

form.onsubmit = async event => {
  event.preventDefault();
  const title = el('title').value.trim();
  const description = el('description').value.trim();
  if (!title || !description) return message('Lengkapi judul dan deskripsi tiket.', 'error');
  for (const field of form.elements) field.disabled = true;
  message('Nemotron sedang membaca tiket…');
  try {
    const response = await fetch('/api/helpdesk/classify', {
      method:'POST', headers:{'Content-Type':'application/json','X-Medika-Request':'dashboard'},
      body:JSON.stringify({title, description})
    });
    const data = await response.json();
    if (!response.ok) {
      message(typeof data.detail === 'string' ? data.detail : 'Periksa kembali isian tiket.', 'error');
      return;
    }
    message({high:'Keyakinan tinggi',confirm:'Konfirmasi kategori sebelum melanjutkan',review:'Perlu tinjauan manual'}[data.status],data.status);
    prediction('team','Tim tujuan',data.team);
    prediction('kind','Jenis permintaan',data.request_kind);
    el('approval').textContent = data.requires_approval ? 'Ya' : data.status === 'high' ? 'Tidak' : 'Perlu verifikasi';
    el('head').textContent = data.requires_head_review ? 'Ya' : data.status === 'high' ? 'Tidak' : 'Perlu verifikasi';
    el('note').textContent = [
      data.clarity === 'unclear' ? 'Lengkapi informasi tiket.' : '',
      !data.forward_available ? 'Tim ini belum tersedia di Ticket Forward To.' : '',
      'Persentase menunjukkan keyakinan model. Aturan persetujuan mengikuti jenis permintaan yang diprediksi.'
    ].join(' ');
    el('time').textContent = 'Waktu proses ' + data.elapsed_ms + ' ms';
    el('result').hidden = false;
  } catch {
    message('Hasil tidak dapat dimuat. Periksa koneksi lalu coba lagi.', 'error');
  } finally {
    for (const field of form.elements) field.disabled = false;
  }
};
