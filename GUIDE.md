# NALAR · Panduan teknis

[Ringkasan proyek](README.md) · [Instalasi](#menjalankan-proyek) · [Helpdesk](#helpdesk) · [Evaluasi](#evaluasi-dan-pembanding-administratif)

Rehat membantu memeriksa keterbacaan, kelengkapan, konsistensi, dan Integritas AI pada surat sakit. Setiap parameter menjelaskan bukti yang dibaca, aturan yang digunakan, serta pengaruhnya terhadap hasil akhir. Nama folder proyek dan API tetap **Medika**.

> Tangkapan layar menunjukkan modul Rehat sebelum perubahan identitas menjadi NALAR. Nama paket Python, konfigurasi dan identitas API tetap Medika untuk kompatibilitas.

![Halaman awal dashboard Rehat](docs/images/dashboard-desktop.jpg)

*Seluruh tangkapan layar memakai dokumen dan respons API rekaan untuk demonstrasi antarmuka. Tidak ada data pasien, dokumen HR, kredensial, atau hasil pemeriksaan pasien sebenarnya.*

## Tampilan dashboard

### Hasil pemeriksaan

Dokumen berada di sebelah kiri, sedangkan keputusan, skor, bukti, dan parameter pemeriksaan berada di sebelah kanan. Tab **Extracted text** menyediakan bacaan dokumen untuk dibandingkan.

![Pratinjau hasil pemeriksaan dengan dokumen rekaan](docs/images/dashboard-result.jpg)

<details>
<summary><strong>Rincian parameter dan bukti pemeriksaan</strong></summary>

Parameter yang lolos maupun gagal menampilkan alasan, aturan, dampak, dan bukti yang dapat dibuka.

![Rincian parameter dan bukti pemeriksaan](docs/images/dashboard-criteria.jpg)

</details>

<details>
<summary><strong>Tampilan ponsel</strong></summary>

Tab **Document**, **Check result**, dan **Extracted text** memisahkan panel pada layar kecil.

<img src="docs/images/dashboard-mobile.jpg" width="320" alt="Tampilan hasil Rehat pada ponsel dengan data rekaan">

</details>

## Fitur utama

| Bagian | Perilaku |
| --- | --- |
| Unggah dokumen | Gambar atau PDF; batas default 10 MB dan 10 halaman PDF/TIFF pada versi pengembangan. |
| Model pemeriksaan | Baseline `qwen-38` (DeepSeek V4.1 Flash), sesuai konfigurasi dan allowlist server. |
| Bukti bacaan | Kutipan, nomor halaman, serta pembanding OCR lokal untuk nama dan tanggal penting. |
| Tanggal dan durasi | Memeriksa kalender, hitungan hari inklusif, dan kesesuaian kutipan. Tanggal selesai dapat dihitung dari tanggal mulai dan durasi. |
| Konteks penerbit | Membedakan alamat fasilitas, tempat penandatanganan, singkatan, dan tingkat wilayah. |
| Referensi fasilitas | Versi pengembangan memakai pencarian live Google Places API (New) — Text Search Pro (free tier 5.000/bulan). |
| Integritas AI | Detektor lokal Community Forensics dengan pemeriksaan area yang mencakup seluruh halaman. |
| Penjelasan parameter | Alasan, aturan, bukti, dampak terhadap keputusan, dan tindakan perbaikan jika diperlukan. |
| Antarmuka responsif | Pratinjau dokumen, hasil, teks bacaan, dan konfirmasi penghapusan pada desktop maupun ponsel. |

Contoh konteks lokasi: kop **Jakarta Selatan** dan penandatanganan **Jakarta** diterima sebagai penyebutan wilayah khusus–umum. Perbedaan tempat penandatanganan dengan alamat fasilitas diperiksa menurut konteksnya; kedekatan wilayah tidak membuktikan bahwa dua fasilitas merupakan cabang yang sama.

## Arti hasil

| Hasil | Arti |
| --- | --- |
| `passed: true` / `status: pass` | Syarat wajib terpenuhi, skor memenuhi ambang server, dan pemeriksaan AI aktif memenuhi ambangnya. |
| `passed: false` / `status: fail` | Ada syarat wajib yang tidak terpenuhi atau skor belum memenuhi ambang. Penjelasan menunjukkan penyebabnya. |
| `state: failed`, `result: null` | Kegagalan proses, seperti jaringan, timeout, skema respons, atau komponen lokal yang belum siap. Ini bukan keputusan terhadap surat. |

Kebijakan `medika-decision-v17` memakai skor administratif **100 poin** dan ambang **80**. Syarat wajib yang gagal tidak dapat ditutupi poin pendukung. Skor tersebut bukan persentase keaslian surat.

Pembacaan QR memakai ZXing dan OpenCV secara lokal, memeriksa piksel asli serta area yang saling tumpang tindih di seluruh halaman. QR yang terlihat tetapi belum terdekode dijelaskan sebagai kendala keterbacaan; alamat dalam QR tidak dibuka otomatis. Pencarian fasilitas kesehatan memakai Google Places API (New) dengan `X-Goog-FieldMask` terkunci ke tier Pro. Penyebutan seperti “South Tangerang” dinormalisasi tanpa menyamakan Kota Tangerang dengan Tangerang Selatan. Tampilan hasil memuat keputusan, penjelasan parameter, dan saran perbaikan. Kutipan per field, pratinjau area AI, gambar pembacaan pasien, serta rincian aturan tetap tersedia untuk pemeriksaan teknis melalui API, tanpa memenuhi tampilan utama.

Tanggal singkat seperti `3/9` atau `3 September` dapat menggunakan tahun pada tanggal terkait dalam surat yang sama. Format tahun dua digit mengikuti abad 2000 dan rentang lintas Desember–Januari diperiksa sebagai kalender yang utuh. Hasil menyimpan kutipan asli serta konteks tahun yang dipakai.

Catatan tulisan tangan dinilai per field. Diagnosis atau nama dokter yang kurang jelas tidak otomatis memblokir surat ketika informasi utama dan penerbit lainnya terbaca. Bagian wajib yang benar-benar ambigu dibaca ulang satu kali per halaman melalui koreksi field, menggunakan ikhtisar kecil dan satu potongan berkontras lebih jelas. Informasi yang memang tidak tercantum tidak memicu permintaan kedua. Model tetap mengikuti pilihan server. Keraguan yang tersisa dijelaskan pada parameter terkait, bukan diputuskan berdasarkan jumlah catatan.

Ekstraksi OCR lokal dan detektor AI dimulai bersamaan dengan pembacaan model. Pencarian fasilitas dapat dimulai ketika identitas fasilitas sudah tersedia, termasuk saat model memperjelas field lain. Metrik membedakan waktu antrean, bacaan pertama, koreksi, OCR, AI, dan pencarian fasilitas. Ringkasan hasil ditulis server agar model tidak menghasilkan narasi berulang.

Konsistensi penerbit di dalam surat dan pencarian fasilitas dinilai terpisah, masing-masing maksimal **4 poin** (total kelompok tetap 8). Hasil Google yang tidak ditemukan tidak memperoleh poin pencarian; kecocokan kop atau stempel tidak dapat menggantikannya. Pencarian tetap bersifat pendukung. Gangguan layanan, batas kuota, pencarian belum dijalankan, dan hasil tidak ditemukan mempunyai keterangan berbeda. Hasil pencarian tampil pada daftar parameter, tanpa kartu tambahan di atas hasil.

Cuplikan struktur hasil:

```json
{
  "passed": true,
  "status": "pass",
  "score": 100,
  "threshold": 80,
  "authenticity": "not_verified"
}
```

Pemeriksaan berbasis teks dan visual belum membuktikan siapa penerbit sebenarnya atau kondisi medis pasien. Fasilitas yang ditemukan pada peta belum membuktikan bahwa fasilitas tersebut menerbitkan surat. QR yang terbaca juga belum sama dengan tanda tangan elektronik terverifikasi. Rehat tidak menjalankan pengajuan izin atau transaksi HR.

## Model dan alur pemeriksaan

| Profil server | Peran |
| --- | --- |
| `qwen-38` | Layanan utama, ditampilkan sebagai **DeepSeek V4.1 Flash (qwen-38)**. |

Profil divalidasi oleh server. Browser dan isi dokumen tidak dapat memasukkan URL layanan, kredensial, atau nama model bebas. Fine-tuning belum digunakan.

```mermaid
flowchart LR
    A[Unggah gambar atau PDF] --> B[Kualitas dan render halaman]
    B --> C[Pembacaan oleh profil model]
    C --> D[Validasi kutipan dan tanggal]
    D --> E[OCR lokal dan referensi fasilitas]
    E --> F[Integritas AI lokal]
    F --> G[Aturan dan skor server]
    G --> H[Boolean, alasan, dan bukti]
```

Pada dokumen beberapa halaman, informasi surat utama digabungkan hanya jika konsisten. Lampiran tidak boleh melengkapi pengesahan surat utama. Tanggal terbit tidak otomatis dianggap sebagai tanggal mulai istirahat.

## Referensi fasilitas kesehatan

Pencarian menggunakan **Web Search Lisa → Google Places API (New), Text Search Pro**. Alur CSV/snapshot pada versi terdahulu bukan alur aktif implementasi tersebut. Cakupan default adalah Indonesia; server dapat membatasinya ke Jabodetabek.

Pencocokan memperhatikan nama, jenis fasilitas, alamat, dan wilayah. Header `X-Goog-FieldMask` dikunci ketat pada field tier Pro, sedangkan kuota harian (`MEDIKA_GOOGLE_PLACES_DAILY_LIMIT`) dan bulanan (`MEDIKA_GOOGLE_PLACES_MONTHLY_LIMIT`) dijaga oleh server mengikuti zona waktu billing Google agar tetap di dalam free tier. Hasil kosong, batas kuota, serta gangguan layanan perlu dibedakan dari klaim bahwa fasilitas tidak ada. Nama pasien, diagnosis, dan gambar surat tidak dipakai sebagai kueri pencarian tempat. Data tempat tidak disimpan permanen ke disk.

Upload dashboard mengikuti urutan utama **Lisa → Google Places**. Google dicoba bila nama dan lokasi belum cocok, atau Lisa terganggu. Pemilihan `search_provider` secara eksplisit membatasi pencarian ke satu provider untuk perbandingan; `MEDIKA_DIRECTORY_FALLBACK=none` menonaktifkan cadangan. Jejak percobaan ditampilkan terpisah dari hasil pencocokan.

## Integritas AI

Detektor memakai [Community Forensics](https://github.com/JeongsooP/Community-Forensics), checkpoint `OwensLab/commfor-model-384`, dan berjalan lokal melalui ONNX Runtime.

- Metode `document-full-coverage-v1` memeriksa tinjauan halaman dan potongan yang bertumpang tindih hingga tepi halaman.
- Skor area cakupan digabungkan sebelum menentukan skor halaman. Skor tertinggi satu area saja tidak otomatis menggagalkan surat.
- Skor dokumen memakai skor halaman tertinggi.
- Dashboard menyediakan halaman, skor, cakupan, dan pratinjau area yang diperiksa.
- Area pemeriksaan belum merupakan bukti lokasi edit atau generasi AI.

**Ambang awal 0,95 masih sementara dan belum dikalibrasi khusus surat sakit Indonesia.** Skor detektor bukan probabilitas pemalsuan. Edit kecil, kompresi, foto ulang, dan generator baru dapat menyebabkan kesalahan.

Gambar hasil render Python dari kode buatan AI dibedakan dari gambar yang pikselnya langsung dihasilkan generator gambar AI. Asal hasil scraping juga perlu diverifikasi sebelum dipakai sebagai label pembanding.

Bobot, manifest integritas, dan cache model disimpan privat di luar Git. Pemasangan detektor pada versi pengembangan memakai `requirements-detector-build.txt` dan `scripts/install_detector.py`; runtime tidak mengunduh bobot atau mengeksekusi kode model jarak jauh.

## Menjalankan proyek

Python **3.10+** diperlukan. Jalankan sesuai versi source yang di-checkout; fitur pratinjau membutuhkan perubahan implementasi terkait.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
```

Isi konfigurasi privat server melalui environment atau `.env`, kemudian jalankan:

```sh
sh scripts/start.sh
```

Backend memakai loopback secara default. Gunakan koneksi server atau reverse proxy yang sesuai untuk akses perangkat lain.

| Pengaturan | Kegunaan |
| --- | --- |
| `MEDIKA_MODEL_URL`, `MEDIKA_MODEL_API_KEY`, `MEDIKA_MODEL_NAME` | Layanan pembaca baseline. |
| `MEDIKA_ACCESS_TOKEN` | Autentikasi transport antara proxy dan backend. |
| `MEDIKA_MAX_WORKERS`, `MEDIKA_MAX_QUEUE` | Jumlah worker pemrosesan dokumen dan kapasitas antrean unggahan. |
| `MEDIKA_LIVE_DIRECTORY`, `MEDIKA_DIRECTORY_SCOPE` | Aktivasi dan cakupan pencarian fasilitas. |
| `MEDIKA_GOOGLE_PLACES_API_KEY`, `MEDIKA_GOOGLE_PLACES_MONTHLY_LIMIT`, `MEDIKA_GOOGLE_PLACES_DAILY_LIMIT` | Kredensial privat dan batas permintaan harian/bulanan free tier. |
| `MEDIKA_AI_DETECTION`, `MEDIKA_AI_THRESHOLD` | Aktivasi dan ambang Integritas AI. |
| `MEDIKA_RUNTIME_DIR` | Lokasi penyimpanan privat. |

Nama pengaturan tambahan tersedia pada `.env.example` di versi implementasi terkait. Jangan menyimpan nilai rahasia dalam source atau mengirimkannya ke browser.

Pencarian otomatis memakai **Web Search internal (Lisa) → Google Places**, tanpa API direktori tambahan.
Default server: `MEDIKA_DIRECTORY_PROVIDER=web_search`, `MEDIKA_DIRECTORY_FALLBACK=google_places`.
Pemilihan provider eksplisit tetap tersedia untuk perbandingan. `MEDIKA_DIRECTORY_FALLBACK=none` mematikan cadangan.
`scripts/probe_facility_fallback.py --output-json /tmp/medika-facility-proof.json` menguji satu RS publik dan satu nama sintetis.

### Bukti pencarian dokter

Pencarian awal dokter dan faskes berjalan paralel. Untuk setiap instans pencarian, Medika mengirim satu permintaan Lisa pada satu waktu. Pembacaan situs resmi dan Google Places tetap bisa berjalan bersamaan. Waktu antrean mengurangi sisa waktu pemeriksaan. Jejak dokter memisahkan waktu antrean (`queue_ms`), batas baca HTTP (`read_budget_ms`), dan waktu total permintaan termasuk antrean (`elapsed_ms`). Jika permintaan tidak sempat dikirim, statusnya `queue_timeout` atau `budget_exhausted`. Jika permintaan sudah dikirim tetapi Lisa terlambat menjawab, statusnya `read_timeout`.

Jika bukti dokter belum resmi dan pencarian pertama selesai tanpa gangguan, Medika dapat mencoba satu kueri tambahan dengan anggaran hingga enam detik. Nama faskes dari hasil pencarian harus berbeda, memiliki skor minimal 0,90, mempertahankan nama cabang, cocok dengan kota eksplisit, dan tidak bersaing dengan kandidat lain di lokasi tersebut. Nama ini hanya membantu pencarian. Pemeriksaan bukti tetap memakai nama dan lokasi awal serta aturan sumber resmi server.

Indeks privat SQLite `public-directory.sqlite3` di direktori runtime menyimpan hingga 500 salinan teks dan struktur halaman publik yang memberikan kecocokan resmi. Kunci pencarian berupa hash nama faskes yang dinormalisasi dan kota. Medika memeriksa kembali izin domain, nama dokter, spesialisasi, lokasi, dan usia bukti setiap kali salinan digunakan. Waktu pemeriksaan asli tetap terlihat. Salinan berlaku 24 jam dan entri kedaluwarsa dibersihkan saat penulisan berikutnya. Situs yang hanya dikenal melalui rujukan sementara dan URL dengan parameter kueri tidak disimpan. Jika indeks tidak tersedia atau bukti tidak lagi cocok, pencarian langsung tetap berjalan. Pencarian faskes tetap dilakukan secara langsung.

Medika membuka jadwal resmi yang sudah terdaftar, seperti jadwal dokter RS Bhayangkara Brimob, sebelum memanggil Lisa. Lisa memprioritaskan pencarian nama dokter pada situs resmi yang dikenal server. Untuk klinik yang domainnya belum dikenal, Lisa juga mencari jadwal dengan nama klinik dan kota tanpa nama dokter, sehingga halaman daftar dokter bisa ditemukan meski cuplikan pencarian tidak menampilkan nama. Setelah situsnya diakui server, Medika dapat mengikuti tautan jadwal di situs yang sama. Kueri nama dokter dan faskes mempertahankan nama cabang dan awalan `drg`, dengan pencarian nama dokter dan kota sebagai perluasan. Pencocokan menoleransi satu perubahan huruf kecil pada nama yang cukup panjang dengan konteks nama yang cocok. Kegagalan Lisa dicatat terpisah. Kueri tidak membawa nama pasien, diagnosis atau gambar surat. Pencarian dokter dapat berjalan bersamaan dengan pencarian fasilitas.

Hasil menyimpan URL sumber asli (pengalihan Google diurai secara terbatas), kutipan, tanggal pemeriksaan, tanggal sumber jika tersedia, kecocokan lokasi, serta jejak layanan. Server mengelola domain RSCM, Siloam, dan RS Bhayangkara Brimob, serta empat halaman khusus cabang di Puskesmas Koja, Puskesmas Rawang Pasar IV, Klinik Pratama Medic Centre, dan Klinik Pratama Bidakara Medical Center Bandung. Halaman khusus ini memerlukan nama faskes dan kota yang sesuai dengan registri. Jika satu artikel memuat beberapa dokter, Medika dapat mengambil judul nama yang cocok persis dalam bagian daftar dokter pada halaman cabang terdaftar.

Untuk menambah sumber, atur `MEDIKA_DOCTOR_OFFICIAL_SOURCES` sebagai pemetaan domain publik ke daftar alias faskes. Gunakan `MEDIKA_DOCTOR_OFFICIAL_ROSTERS` untuk satu atau dua jalur jadwal tetap pada domain yang terdaftar, seperti contoh di `.env.example`. Konfigurasi menolak URL lengkap, parameter kueri, dan perpindahan direktori. Tautan dari surat atau browser tidak menambah kepercayaan sumber. Halaman jadwal terdaftar mendapat waktu baca hingga enam detik dalam batas waktu keseluruhan.

#### Skala bukti dokter (kebijakan v17)

Server mengirim `confidence` pada kriteria `doctor_lookup` dan `doctor_confidence` pada sinyal direktori. Persentase ini adalah tingkatan bukti publik. Angka tersebut tidak mengukur peluang surat asli, keaktifan STR/SIP, atau kehadiran dokter pada tanggal surat.

| Tingkat | Bukti yang ditemukan | Poin |
|---|---|---|
| 100% | Halaman resmi yang dibaca mengaitkan dokter dengan faskes sesuai aturan identitas, lokasi dan usia sumber | 4 |
| 75% | Profil dokter atau indikasi praktik dari web, tempat praktik belum terkonfirmasi. Status tetap parsial | 3 |
| 50% | Jejak pendidikan kedokteran atau kedokteran gigi, termasuk koas atau dokter muda, tanpa konfirmasi profesi | 2 |
| 25% | Nama lengkap ditemukan, identitas orang dan profesi masih belum pasti | 1 |
| 0% | Pencarian selesai tanpa jejak yang relevan | 0 |
| N/A | Pencarian gagal tanpa bukti, kuota habis, atau identitas hasil ambigu | Dikecualikan |

Di dashboard Rehat, **Bukti dokter dan tempat praktik** menampilkan persentase dan satu kalimat ringkas. Buka **Detail pencarian** untuk melihat sumber dan riwayat, lalu **Arti skor** untuk membandingkan lima tingkat. Hasil saat ini ditandai pada daftar.

Rehat memilih bukti terkuat dari tiap hasil tanpa menggabungkan nama di satu hasil dengan profesi di hasil lain. Nama lengkap di judul atau cuplikan tetap bisa dihitung walaupun tautan pengalihan Lisa tidak bisa dibuka. Cuplikan saja tidak pernah mencapai 100%. Untuk jejak pendidikan, asal sumber harus dapat dikenali.

Jika hasil pencarian tidak cukup untuk mengenali profesi, Lisa mencoba hingga dua kueri tambahan dalam waktu hingga 16 detik. Kueri pertama mencari cuplikan publik PDDikti, LinkedIn dan kampus Indonesia. Kueri kedua menggunakan nama tanpa gelar. Sistem tidak masuk ke akun atau mengakses API privat. Riwayat kuliah tidak membuktikan kelulusan atau izin praktik. Penyebutan rumah sakit saja tidak memastikan profesi. Kecocokan nama dapat merujuk ke orang lain.

Jika gangguan terjadi setelah bukti diperoleh, Medika mempertahankan bukti dan memberi catatan pencarian tidak lengkap. Untuk gangguan tanpa bukti atau hasil ambigu, skor administratif dihitung dari poin yang diperoleh dibagi 96 lalu dikalikan 100. Syarat wajib tetap berlaku. Jika fitur dinonaktifkan atau data masukan tidak memadai untuk memulai pencarian, tidak ada persentase dan tidak ada tambahan poin sesuai aturan kelengkapan awal. Hasil tersimpan dari versi lama tetap ditampilkan tanpa menghitung ulang persentase.

Untuk mengulang 30 sampel, jalankan `scripts/benchmark_doctor_confidence.py` dengan PYTHONPATH yang sama seperti benchmark di bawah. Parameter `--additional` menerima berkas JSON privat berisi 20 objek dengan atribut `doctor`, `facility`, dan `city` sesuai urutan nomor 11–30. Parameter `--output` harus menunjuk berkas baru. Skrip memeriksa hash nama, kota dan faskes terhadap laporan awal sebelum pencarian.

Pembacaan halaman hanya HTTPS pada domain resmi server, dengan DNS publik yang dipin, TLS tervalidasi, validasi ulang setiap redirect, batas ukuran dan waktu. Tautan navigasi membantu menemukan jadwal. Teks navigasi dan footer bukan bukti dokter, dan footer hanya dipakai untuk identitas faskes. Medika membaca hingga tiga halaman bukti dan mencoba hingga delapan resolusi tautan dalam anggaran pencarian dokter (default 20 detik). Pencarian Lisa untuk jadwal puskesmas Jakarta dibatasi delapan detik agar masih ada waktu membaca indeks Dinas Kesehatan. Informasi bertanggal lebih dari dua tahun diturunkan menjadi indikasi berdasarkan aturan kehati-hatian.

#### Jadwal dalam PDF dan gambar

Pembaca situs resmi mendukung PDF, JPEG, PNG, dan WebP hingga 2 MB. Medika mengikuti tautan jadwal dan gambar jadwal yang terlihat pada situs HTTPS yang sama. PDF dibaca hingga 40 halaman atau 200.000 karakter. Pada tiga halaman pertama yang tidak memiliki lapisan teks, Medika mencoba RapidOCR lokal. Gambar tunggal dibatasi 8 juta piksel. Proses pembacaan berkas memakai batas waktu, CPU, dan memori tersendiri.

Nama dokter harus terbaca pada satu baris. Identitas faskes dari judul hanya digunakan jika ada satu keterangan faskes yang jelas pada bagian awal halaman yang sama. Hasil berkas paling tinggi menjadi indikasi keterkaitan karena posisi kolom dan baris dapat hilang. Dashboard menampilkan cara pembacaan serta nomor halaman. Kesalahan membuka atau mendekode berkas dicatat pada jejak layanan.

#### Benchmark publik dokter dan faskes

Jalankan dari akar proyek dengan Lisa aktif. Perintah ini memakai indeks sementara dan tidak memanggil Google Places. Kasus hanya mengirim nama dokter, nama fasilitas, dan kota ke jalur pencarian. Skrip tidak mengirim tautan acuan ke mesin pencari. Empat halaman cabang bawaan dipilih setelah meninjau kasus DF06, DF07, DF08, dan DF10. Laporkan hasil keempat kasus ini terpisah saat menilai kemampuan menemukan sumber baru. Pengujian ulang sampel yang sama mengukur regresi dan cakupan direktori. Untuk mengukur akurasi di luar sampel, gunakan daftar baru yang belum dipakai dalam pengembangan.

```sh
PYTHONPATH=".:$(python3 scripts/bootstrap_runtime.py)" python3 scripts/benchmark_doctor_directory.py --output /tmp/medika-doctor-directory.json
```

Bandingkan status resmi pada kasus positif, konfirmasi keliru pada kontrol, dan jumlah pencarian tidak lengkap. Gangguan layanan pada kontrol tidak membuktikan keberhasilan menolak kecocokan yang salah.

Uji publik khusus kasus Margareth dan variasi nama RS, berikut kontrol salah kota/nama dokter:

```sh
PYTHONPATH="$(python3 scripts/bootstrap_runtime.py)" python3 scripts/probe_doctor_lookup.py --case public_brimob --case brimob_short_name --case brimob_wrong_city --case brimob_missing_doctor --output-json /tmp/medika-brimob-live.json
```

Jejak web tidak memastikan dokter sedang bertugas pada tanggal surat, STR/SIP aktif, atau bahwa dokter menerbitkan surat. Bila perlu kepastian tersebut, diperlukan konfirmasi langsung ke faskes.

## Pengujian dan evaluasi

Benchmark dokter langsung memerlukan berkas kerja lokal yang tidak disertakan dalam repositori: `data/benchmarks/dokter-faskes-20-v1.json` untuk uji direktori dan `docs/benchmarks/dokter-30-publik-2026-12-15.json` untuk perbandingan skor. Tes regresi menggunakan simulasi dan tidak membutuhkan kedua berkas ini.

Untuk resolusi dependensi server dan pengujian terarah:

```sh
PYTHONPATH="$(python3 scripts/bootstrap_runtime.py)" python3 -m pytest tests -q
```

Benchmark default memakai 40 faskes Jabodetabek dari `data/benchmarks/jabodetabek-40-v1.json`:
20 RS (10 pemerintah/10 swasta), 10 puskesmas, dan 10 klinik; empat faskes pada tiap 10 kelompok wilayah.
Daftar dan sumber publik ditetapkan sebelum tes, beserta SHA256-nya. Ini sampel berstrata berdasarkan ketersediaan
referensi, bukan sampel acak atau proporsi populasi. Semua kasus positif; hasil mengukur cakupan temu kembali
nama+kota, dan belum mengukur false positive. Rata-rata kecocokan per jenis ikut dilaporkan agar RS tidak mendominasi.
Benchmark membandingkan Lisa saja dengan Lisa → Google Places. Respons yang sama digunakan kembali pada kedua alur; waktu replay memperhitungkan waktu jaringan yang direkam.
Benchmark berbagi counter kuota server dan tidak mengirim data pasien:

```sh
PYTHONPATH="$(python3 scripts/bootstrap_runtime.py)" python3 scripts/benchmark_facility_fallback.py --mode compare --output-json /tmp/medika-fallback-benchmark.json --output-csv /tmp/medika-fallback-benchmark.csv
```

Hasil benchmark baru tidak dapat dianggap perbandingan langsung dengan angka 29/30 terdahulu.

Uji diagnostik tambahan memakai `data/benchmarks/jabodetabek-challenge-24-v1.json`: delapan variasi nama,
delapan kontrol salah lokasi/cabang, dan delapan nama sintetis. Jalankan dengan `--dataset` tersebut dan
`--allow-controls`. Hasil dipisahkan menurut ekspektasi; jumlah `matched_live` pada seluruh kasus bukan
ukuran akurasi karena dapat mencakup kontrol yang salah diterima. Error layanan dilaporkan tersendiri.
Nama sintetis yang mirip nama asli sengaja menguji toleransi pencocokan; ini bukan estimasi tingkat
surat palsu di produksi. Daftar kasus dan aturan tidak diubah sesudah melihat hasil tes.

Contoh rekaan tersedia melalui `scripts/generate_samples.py`. Pengujian browser mencakup perilaku hasil server, keamanan teks, navigasi panel, dan tampilan responsif.

Pada versi pengembangan:

- `scripts/evaluate_integrity.py` menyiapkan manifest privat dan mengevaluasi detektor secara lokal.
- `scripts/calibrate_detector.py` memilih ambang dari kelompok kalibrasi dan melaporkan kelompok uji terpisah.
- `scripts/evaluate_dataset.py` mengevaluasi pipeline pembaca. Proses ini dapat mengirim halaman ke layanan model sesuai konfigurasi; opsi direktori offline tidak mematikan koneksi model.

Label administratif valid/invalid dipisahkan dari asal AI. Dokumen asal, template, dan versi yang mirip dikelompokkan untuk mengurangi kebocoran evaluasi. Kalibrasi memerlukan contoh generasi gambar AI dan pembanding non-AI dengan asal terverifikasi. Kelulusan tes program maupun contoh tampilan bukan ukuran akurasi produksi.

## Penyimpanan dan batas penggunaan

Unggahan, hasil, dataset evaluasi, kredensial, dan cache dependensi disimpan privat serta diabaikan Git. Mode satu operator merupakan default; penggunaan bersama membutuhkan konfigurasi identitas server dan pemisahan akses yang sesuai. Retensi default nonaktif dan tidak menghapus dokumen otomatis.

README dan gambar demonstrasi ini dapat dipublikasikan. Dokumen pasien, data pegawai, konfigurasi privat, serta direktori `runtime/` dan `.runtime/` tidak termasuk aset publik proyek.

## Helpdesk

Pilih **Rehat · Surat sakit** (`/`), **Desk · Helpdesk** (`/helpdesk`) atau **Evaluation** (`/evaluation`) di bagian atas dashboard.

Atur
`MEDIKA_DECISION_URL` di lingkungan server atau di berkas lokal `.env` yang
diabaikan Git, lalu mulai ulang Medika. Gunakan alamat dasar tanpa path API.
Gunakan hanya tiket sintetis atau anonim selama uji coba. Layanan mengirim
judul dan deskripsi ke Nemotron tanpa menyimpan riwayat di Medika.

Backend memanggil `POST /v1/systemone` untuk memilih satu dari tujuh tim,
satu dari sepuluh jenis permintaan, dan memeriksa kecukupan informasi.
Definisi sementara di `medika/helpdesk.py` perlu divalidasi dengan pemilik
proses dan CSV deskripsi kategori. Persetujuan dan tinjauan kepala bagian
dihitung di server. Tidak ada penerusan tiket atau transaksi otomatis.

Ambang uji memakai nilai terendah dari kedua confidence klasifikasi.
Di bawah 70% perlu tinjauan manual, 70% hingga di bawah 95% perlu
konfirmasi, dan mulai 95% dianggap tinggi. Tiket yang kurang jelas,
confidence kejelasan di bawah 70%, serta tim PRODUCT atau SOLUTION_DELIVERY
selalu perlu tinjauan manual. Ambang ini belum dikalibrasi.

Maksimal dua permintaan aktif per proses Medika. Gunakan satu proses untuk
batas dua slot. HTTP 503 berarti konfigurasi belum tersedia atau slot penuh,
504 berarti timeout, dan 502 berarti layanan atau format respons bermasalah.
Uji konfigurasi batch fisik dengan pilihan lengkap dan tiket panjang karena
pemeriksaan kesehatan saja tidak menguji kapasitas input.

## Evaluasi dan pembanding administratif

Dari Helpdesk pilih **Evaluasi** atau buka `/evaluation`. Pilih kelompok uji
atau penyetelan, lalu klik angka matriks untuk memeriksa tiket yang membentuknya.
Tombol **Mulai batch** mengirim satu tiket sintetis per permintaan ke konfigurasi
Helpdesk aktif. Menghentikan batch menunggu tiket yang sedang diproses. Setelah
tiga kegagalan berturut-turut batch berhenti. Unduh hasil sesi sebelum meninggalkan
halaman. Benchmark tersimpan tidak berubah karena batch browser.

Untuk surat sakit, hanya **Weighted Scoring** yang menentukan hasil. Semua
syarat wajib harus terpenuhi dan skor minimal 80/100. Nemotron tidak dipanggil
dari alur surat. [Perbandingan 20 skenario sintetis](docs/benchmarks/surat-sakit-20.md)
tersedia sebagai laporan eksperimen, bukan ukuran akurasi produksi.

Lihat [hasil dan cara menjalankan ulang benchmark](docs/benchmarks/helpdesk-v2/README.md).
