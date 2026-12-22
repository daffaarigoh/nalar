# Uji Helpdesk dan perbandingan administratif · 18 Desember 2026

[Dataset sintetis](../../../data/benchmarks/helpdesk-v2.csv) berisi 100 skenario
dengan 2 versi per skenario. Versi b menambah salah ketik dan informasi pengalih.
Kedua versi selalu satu kelompok. Dua skenario pertama per jenis dipakai untuk
penyetelan (40 tiket), delapan sisanya untuk uji (160 tiket). Jumlah per jenis
sama, jumlah per tim berbeda. Label mengikuti asumsi sementara dari taksonomi
Medika. Dataset tidak mewakili frekuensi produksi. Pasangan teks berkorelasi,
sehingga 160 tiket uji hanya mencakup 80 situasi berbeda.

## Hasil uji

| Konfigurasi | Tim | Jenis | Keduanya | Macro F1 tim / jenis | Persetujuan terlewat / berlebih |
|---|---:|---:|---:|---:|---:|
| Nemotron awal | 139 | 152 | 132 | 88,76% / 95,06% | 4 / 1 |
| Nemotron revisi | 156 | 149 | 145 | 97,58% / 93,20% | 4 / 3 |
| qwen-38 | 144 | 147 | 131 | 90,27% / 91,70% | 1 / 7 |

Semua prediksi pada putaran akhir valid. Percobaan qwen awal tanpa pengaturan
template respons ringkas gagal dan dihentikan. qwen-38 memproses 10 tiket per
permintaan dengan pengaturan penalaran nonaktif. Nemotron memproses satu tiket
per permintaan dengan dua pekerja, termasuk pemeriksaan kejelasan. Durasi batch
tidak dapat digunakan untuk membandingkan latensi satu tiket secara langsung.

Revisi memperjelas peran migrasi, aplikasi internal, ERP, hak akses dan kode
referensi. Ketepatan gabungan pada penyetelan naik dari 33/40 menjadi 37/40.
Pada revisi, ambang tinggi 90% memberi 18/19 benar pada penyetelan, sedangkan
95% memberi 17/17. Ambang 95% dipilih sebelum membaca hasil uji. Ini penyetelan
ambang, bukan kalibrasi probabilitas. Pada uji, 50/50 kelompok tinggi sesuai,
7 perlu konfirmasi dan 103 perlu tinjauan. Angka tinggi hanya mencakup 31,25%
tiket. Sebagian tim memang wajib ditinjau. Versi a dan b masing-masing benar
72/80 dan 73/80 untuk kedua label.

Dua kasus perlu pengawasan khusus. V046a/b meminta akun WiFi tamu namun
dianggap konfigurasi. V075a/b meminta penggantian keyboard namun dianggap
penanganan gangguan. Empat rekomendasi tersebut kehilangan syarat persetujuan.
Jangan otomatis meneruskan tiket atau menghapus persetujuan dari prediksi.
Uji berikutnya perlu label pemilik proses, sampel riil anonim dan kelompok uji
baru yang belum dipakai untuk penyetelan.

## Surat sakit

Dari [20 simulasi](../shadow.json), Nemotron sepakat pada 13 hasil gagal dan
1 hasil lolos. Enam hasil resmi lolos diberi rekomendasi tinjauan. Tidak ada
konflik berupa usulan lolos ketika syarat wajib gagal. Skenario mengubah
parameter fixture sintetis, termasuk empat simulasi dengan bukti direktori
cocok. Tidak ada permintaan direktori langsung. Tidak tersedia label penilai
manusia untuk mengukur salah lolos atau salah tolak. Pertahankan pembobotan
sebagai satu-satunya putusan resmi.

## Reproduksi

Perintah berikut dari akar proyek mengganti keluaran eksperimen. Tiga perintah
trials serta benchmark_shadow memanggil layanan yang diatur server. Perintah
terakhir dapat dijalankan sendiri secara offline setelah mengatur PYTHONPATH.
Hanya gunakan dataset sintetis karena hasil dashboard disajikan sebagai aset
statis. File candidate.json menyimpan keluaran inferensi. report_trials menghitung
ulang status dari confidence dengan ambang final untuk dashboard. Untuk
membandingkan setiap baris lihat [comparison.csv](comparison.csv).
Uji ulang surat menulis `shadow-latest.json` hanya bila seluruh respons lengkap.
Dashboard tetap memakai arsip `shadow.json` melalui report_trials.

```sh
export PYTHONPATH=".:$(python3 scripts/bootstrap_runtime.py)"
python3 scripts/helpdesk_trials.py original
python3 scripts/helpdesk_trials.py candidate
python3 scripts/helpdesk_trials.py qwen
python3 scripts/benchmark_shadow.py
python3 scripts/report_trials.py
```
