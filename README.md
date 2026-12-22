# NALAR

**Intelligent Workflow & Decision Platform**

NALAR membantu tim operasional menjawab dua pertanyaan: **apakah dokumen memenuhi persyaratan administratif?** dan **tim mana yang perlu menangani tiket ini?** Model membaca teks, sedangkan server menerapkan aturan kelulusan, persetujuan, dan tinjauan manusia.

**Python · FastAPI · JavaScript · OCR · ONNX Runtime · Nemotron**

[Modul](#modul) · [Arsitektur](#arsitektur) · [Hasil evaluasi](#hasil-evaluasi) · [Instalasi](#instalasi) · [Panduan teknis](GUIDE.md)

## Modul

| Dashboard | Masukan | Keluaran |
| --- | --- | --- |
| **NALAR Rehat** · `/` | Surat dalam bentuk PDF atau gambar | Lolos atau gagal secara administratif, skor, alasan, dan bukti per parameter |
| **NALAR Desk** · `/helpdesk` | Judul dan deskripsi tiket | Rekomendasi tim, jenis permintaan, keyakinan, serta kebutuhan tinjauan |
| **NALAR Evaluation** · `/evaluation` | Skenario sintetis berlabel | Perbandingan model, kesalahan klasifikasi, dan rincian per kasus |

![Tampilan Rehat dengan pratinjau surat sintetis dan rincian hasil pemeriksaan](docs/images/dashboard-result.jpg)

*Pratinjau modul Rehat sebelum perubahan nama menjadi NALAR. Dokumen dan respons API pada gambar merupakan simulasi.*

### Coba satu tiket

Di **Desk**, masukkan judul **VPN sering putus** dan deskripsi **Koneksi VPN terputus setiap lima menit saat bekerja dari rumah.** Hasil yang diharapkan adalah tim `NETSEC_INFRA` dengan jenis permintaan `troubleshoot`. Aplikasi hanya memberikan rekomendasi, bukan mengirimkan tiket.

Tanpa akses ke layanan model, Anda tetap dapat membandingkan [20 tiket contoh](docs/benchmarks/helpdesk-20/acuan.csv) dengan [hasil klasifikasinya](docs/benchmarks/helpdesk-20/hasil.csv).

## Arsitektur

```mermaid
flowchart TD
    UI[Dashboard HTML, CSS, JavaScript] --> API[FastAPI]
    API -->|Rehat| Read[Ekstraksi dokumen dan OCR lokal]
    Read --> Check[Validasi bukti dan konsistensi]
    Check --> Score[Syarat wajib dan Weighted Scoring]
    Score --> Result[Hasil administratif dan alasan]
    API -->|Desk| Model[Nemotron 3.5 Decision 8B]
    Model --> Rules[Validasi respons dan aturan bisnis]
    Rules --> Ticket[Rekomendasi klasifikasi tiket]
    UI -->|Evaluation| Bench[Hasil uji sintetis]
```

**Mengapa dua pendekatan?** Pada Rehat, surat buram dapat memperoleh skor 100 tetapi tetap gagal karena syarat keterbacaan tidak terpenuhi. Server mensyaratkan skor minimal 80/100 **dan** semua syarat wajib lulus. Profil `qwen-38` membantu membaca dokumen, bukan menentukan kelulusan.

Pada Desk, model memetakan teks bebas ke tujuh tim dan sepuluh jenis permintaan. Server menentukan kapan petugas perlu meninjau hasil. Prediksi yang benar pun dapat memerlukan tinjauan jika tim tujuan belum mendukung penerusan otomatis.

## Hasil evaluasi

Ketepatan gabungan mensyaratkan **tim dan jenis permintaan keduanya benar**. Dari 200 tiket sintetis, 40 digunakan untuk penyetelan dan 160 untuk pengujian. Dua variasi teks dari skenario yang sama selalu berada dalam kelompok yang sama.

| Konfigurasi Helpdesk | Tim benar | Jenis benar | Keduanya benar |
| --- | ---: | ---: | ---: |
| `qwen-38` | 144/160 | 147/160 | 131/160 (81,88%) |
| Nemotron · instruksi awal | 139/160 | 152/160 | 132/160 (82,50%) |
| Nemotron · instruksi revisi | **156/160** | 149/160 | **145/160 (90,63%)** |

Revisi instruksi menaikkan ketepatan gabungan **8,13 poin persentase** dibanding versi awal (13 tiket tambahan). Namun, prediksi jenis permintaan yang benar turun tiga kasus. [Metode dan hasil lengkap](docs/benchmarks/helpdesk-v2/README.md).

Pada [20 skenario Rehat](docs/benchmarks/surat-sakit-20.md), Weighted Scoring menghasilkan 20 keputusan langsung. Nemotron meminta enam tinjauan. Ini ukuran otomatisasi, **bukan** bukti akurasi medis atau keaslian surat. Seluruh hasil di sini berasal dari simulasi, bukan pengukuran produksi.

## Instalasi

Gunakan Python 3.10+ dan Git. Jalankan dari terminal Linux atau macOS:

```sh
git clone https://github.com/daffaarigoh/nalar.git
cd nalar
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
cp .env.example .env
```

Isi konfigurasi server mengikuti [panduan teknis](GUIDE.md#menjalankan-proyek). Inferensi memerlukan layanan model yang sesuai; bobot dan kredensial tidak disertakan. Evaluasi tersimpan dapat dibaca langsung di [laporan benchmark](docs/benchmarks/helpdesk-v2/README.md).

```sh
sh scripts/start.sh
```

Buka [dashboard lokal](http://127.0.0.1:8096/). Untuk menjalankan tes di terminal lain:

```sh
.venv/bin/python -m pytest tests -q
```

## Struktur kode

| Lokasi | Tanggung jawab |
| --- | --- |
| [medika/app.py](medika/app.py) | Rute API, akses, antrean, dan penyajian dashboard |
| [medika/analysis.py](medika/analysis.py) | Syarat wajib, bobot, dan penjelasan keputusan |
| [medika/helpdesk.py](medika/helpdesk.py) | Klasifikasi, validasi respons, dan aturan tinjauan |
| [static/](static/) | Antarmuka ketiga modul |
| [scripts/](scripts/) · [tests/](tests/) | Eksperimen yang dapat diulang dan tes regresi |

Nama paket `medika` dan variabel `MEDIKA_*` dipertahankan untuk kompatibilitas.

## Privasi dan batas penggunaan

Gunakan data sintetis untuk demonstrasi. Jangan memasukkan berkas HR, identitas pegawai, kredensial, atau konfigurasi privat ke Git. Identitas dan pilihan model dikendalikan server. Gangguan layanan dan respons yang tidak valid dilaporkan terpisah dari keputusan administratif. NALAR tidak mendiagnosis pasien, memverifikasi keaslian penerbit, meneruskan tiket, atau menjalankan transaksi HR.
