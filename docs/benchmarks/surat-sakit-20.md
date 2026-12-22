# Uji 20 skenario surat sakit: Weighted Scoring dan Nemotron Decision

**Rekomendasi: gunakan Weighted Scoring untuk keputusan otomatis.** Kriterianya
adalah menghasilkan keputusan lolos/gagal tanpa meloloskan kasus yang gagal
syarat wajib. Weighted Scoring memberi 20 keputusan langsung, Nemotron memberi
14 dan meminta tinjauan pada 6 kasus. Keduanya menolak semua 13 kasus yang
gagal syarat wajib. Ini perbandingan operasional, bukan bukti keunggulan akurasi.

| Indikator | Weighted Scoring | Nemotron Decision |
|---|---:|---:|
| Hasil tersedia setelah uji ulang | 20/20 | 20/20 |
| Lolos | 7 (35%) | 1 (5%) |
| Gagal | 13 (65%) | 13 (65%) |
| Perlu tinjauan | 0 | 6 (30%) |
| Keputusan langsung | 20 (100%) | 14 (70%) |
| Panggilan layanan tambahan setelah pemeriksaan | 0 | 20 |

**Kesepakatan: 14/20 (70%)** — 13 gagal dan 1 lolos. Dari 7 kasus yang lolos
menurut pembobotan, 6 diminta ditinjau oleh Nemotron. Tinjauan bukan penolakan.
Jika prioritasnya kehati-hatian, enam kasus ini perlu dinilai manusia untuk
menentukan apakah tinjauan mencegah salah lolos atau hanya menambah pekerjaan.

## Hasil per skenario

| No. | Skenario sintetis | Skor /100 | Weighted Scoring | Nemotron Decision |
|---:|---|---:|---|---|
| 1 | Kontrol | 92 | Lolos | Tinjau |
| 2 | Tanpa stempel | 83 | Lolos | Tinjau |
| 3 | Tanpa tanda tangan | 75 | Gagal | Gagal |
| 4 | Tanpa otorisasi | 57 | Gagal | Gagal |
| 5 | Buram | 92 | Gagal | Gagal |
| 6 | Terpotong | 92 | Gagal | Gagal |
| 7 | Nama kosong | 92 | Gagal | Gagal |
| 8 | Jenis lain | 92 | Gagal | Gagal |
| 9 | Tanpa tanggal mulai | 82 | Gagal | Gagal |
| 10 | Durasi berbeda | 87 | Gagal | Gagal |
| 11 | Tanggal terbalik | 92 | Gagal | Gagal |
| 12 | Tanpa nomor surat | 92 | Lolos | Tinjau |
| 13 | Tanpa nomor izin | 92 | Lolos | Tinjau |
| 14 | Tanpa alamat | 92 | Lolos | Tinjau |
| 15 | Tanpa penerbit | 79 | Gagal | Gagal |
| 16 | Tanpa pernyataan | 92 | Gagal | Gagal |
| 17 | Kontrol · direktori cocok | 100 | Lolos | Lolos |
| 18 | Tanpa stempel · direktori cocok | 91 | Lolos | Tinjau |
| 19 | Tanpa tanda tangan · direktori cocok | 83 | Gagal | Gagal |
| 20 | Buram · direktori cocok | 100 | Gagal | Gagal |

Kasus 20 gagal meskipun skornya 100 karena gambar buram menggagalkan syarat
keterbacaan. Membandingkan kasus 1 dan 17, bukti direktori yang cocok mengubah
hasil Nemotron dari tinjau menjadi lolos. Pada kasus 18, tanpa stempel,
kecocokan direktori belum cukup untuk menghasilkan keputusan langsung.

## Metode dan batasan

- Satu contoh sintetis divariasikan menjadi 16 skenario dasar dan 4 dengan
  simulasi direktori cocok. Ini bukan 20 surat pasien berbeda atau uji OCR.
- Weighted Scoring mensyaratkan skor minimal 80 dan seluruh syarat wajib lulus.
  Nemotron menerima kode dan status pemeriksaan yang sama, tanpa skor total,
  putusan resmi, identitas atau dokumen. Kedua penilaian tidak independen.
- Percobaan awal menghasilkan 20 galat layanan (502), bukan surat gagal.
  Tabel hanya menggunakan uji ulang lengkap. Waktu tambahan Nemotron rata-rata
  228 ms per permintaan (211–248 ms), bukan waktu total pemeriksaan.
- Tanpa label independen dari penilai manusia, akurasi, salah lolos dan salah
  tolak belum dapat dihitung. Pemeriksaan administratif tidak membuktikan
  keaslian penerbit atau kondisi pasien.

[Data uji ulang](shadow-latest.json) · [Skrip](../../scripts/benchmark_shadow.py).
Untuk mengulang dari akar proyek dengan layanan server tersedia:
`PYTHONPATH=".:$(python3 scripts/bootstrap_runtime.py)" python3 scripts/benchmark_shadow.py`.
Uji lengkap berikutnya mengganti data uji ulang, bukan tabel laporan ini.
