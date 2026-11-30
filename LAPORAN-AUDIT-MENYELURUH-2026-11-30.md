# Laporan Audit Menyeluruh Nexfiber

**Repository:** `erlanggaalfian/nexfiber`\
**Basis audit:** GitHub HEAD `e73f0a101134fc1a5b47d3e0ba902009d2605d56`\
**Tanggal commit HEAD:** 30 November 2026, 13:44:52 UTC\
**Jenis audit:** Static source-code review, read-only\
**Cakupan:** Backend, database, migrasi Alembic, worker/job queue,
driver ZTE C300/C320, SNMP/SSH, frontend, autentikasi/RBAC, deployment,
backup, retensi, dokumentasi, dan pengujian.

------------------------------------------------------------------------

## 1. Ringkasan eksekutif

Nexfiber memiliki fondasi arsitektur yang cukup baik untuk aplikasi NMS
ISP skala kecil sampai menengah. Pemisahan FastAPI, PostgreSQL, worker,
driver perangkat, dan React sudah jelas. Antrean job berbasis
PostgreSQL, penguncian satu sesi CLI per OLT, scope akses OLT, enkripsi
kredensial, serta pembaruan UI berbasis job merupakan keputusan yang
masuk akal.

Namun, hasil audit menemukan beberapa risiko yang perlu diselesaikan
sebelum aplikasi dinyatakan aman untuk produksi tanpa pengawasan:

1.  **P1 --- Injeksi perintah CLI OLT melalui input `name`,
    `description`, dan `onu_type`.** Nilai bebas dapat masuk ke string
    command tanpa validasi karakter kontrol.
2.  **P1 --- Beberapa command ZTE yang bersifat tulis/destruktif masih
    diberi label belum diverifikasi pada perangkat nyata.** Termasuk
    `delete`, `set_state`, `reboot`, `restore factory`, dan perintah
    persist `write`.
3.  **P1 --- Migrasi speed profile menghapus seluruh data lama secara
    eksplisit.** Ini keputusan migrasi yang tercatat, tetapi tetap
    merupakan kehilangan data yang harus dipersiapkan sebelum upgrade
    produksi.
4.  **P1 --- Mekanisme update mengembalikan source code tetapi tidak
    otomatis mengembalikan database, virtualenv, atau hasil build
    frontend.** Kode lama dapat berjalan terhadap schema baru atau
    dependency campuran.
5.  **P1 bersyarat --- Instalasi default menggunakan HTTP tanpa TLS.**
    Aman hanya bila benar-benar berada di LAN tepercaya dan port 8088
    tidak dapat dijangkau dari jaringan publik/tidak tepercaya.
6.  **P2 --- Event SSE membatasi pembacaan pada 500 job per polling
    tanpa pagination.** Pada volume perubahan tinggi, sebagian event
    dapat tertinggal atau tidak pernah dikirim melalui stream.
7.  **P2 --- Status OLT dapat terlihat sehat berdasarkan SNMP meskipun
    jalur CLI bermasalah.** Status tunggal belum membedakan kesehatan
    tiap jalur.
8.  **P2 --- Retensi job 180 hari dan backup 90 hari sudah aktif
    meskipun dokumentasi menyebutnya masih provisional.**
9.  **P2 --- Pemeriksaan `/healthz` hanya memastikan proses API hidup,
    bukan database atau worker siap melayani.**
10. **P2 --- Lockout login masih disimpan di memori proses.** Restart
    menghapus catatan kegagalan dan multi-worker akan memiliki state
    lockout berbeda.

**Kesimpulan:** arsitektur tidak perlu dirombak. Prioritasnya adalah
menutup validasi input CLI, membatasi command yang belum teruji,
menyiapkan migrasi data, dan memperkuat deployment serta observabilitas.
Sampai P1 diselesaikan, saya tidak menyarankan Nexfiber dipakai untuk
operasi tulis yang tidak diawasi pada OLT produksi.

### Arti tingkat prioritas

  -----------------------------------------------------------------------
  Prioritas                           Makna
  ----------------------------------- -----------------------------------
  P1                                  Harus diselesaikan atau dimitigasi
                                      sebelum penggunaan produksi yang
                                      mengandalkan operasi tulis.

  P2                                  Risiko operasional, keamanan, atau
                                      skalabilitas yang perlu masuk
                                      sprint perbaikan berikutnya.

  P3                                  Penyempurnaan arsitektur,
                                      dokumentasi, atau batasan produk
                                      yang perlu dibuat eksplisit.
  -----------------------------------------------------------------------

------------------------------------------------------------------------

## 2. Metode dan batas audit

Audit dilakukan dengan membaca source dan dokumentasi repository melalui
koneksi GitHub. Fokus utama diberikan pada jalur yang dapat memengaruhi
keamanan, integritas konfigurasi OLT, data pelanggan, antrean job,
migrasi database, dan pemulihan ketika proses gagal.

Area/file penting yang ditinjau antara lain:

-   `backend/app/core/`: konfigurasi, database, dependency, RBAC,
    security.
-   `backend/app/routers/`: autentikasi, OLT, ONU, job, user, action.
-   `backend/app/services/`: auth, job, OLT, ONU, sync, onboarding,
    master data, backup, housekeeping, traffic.
-   `backend/app/repositories/` dan `backend/app/models/`.
-   `backend/app/drivers/zte_c320.py`, `zte_onu_actions.py`, serta
    transport SNMP/SSH/Telnet.
-   `backend/alembic/versions/`: rantai migrasi yang tersedia.
-   `frontend/src/lib/`, `frontend/src/pages/`,
    `frontend/src/components/`, `package.json`, dan konfigurasi
    Vite/TypeScript.
-   `install.sh`, `update.sh`, `uninstall.sh`, serta dokumentasi
    deployment dan database maintenance.
-   Dokumen audit dan test yang tersedia di repository.

**Batasan penting:**

-   Audit ini adalah static review, bukan penetration test terhadap
    server yang sedang berjalan.
-   Saya tidak menjalankan `pytest`, `npm run build`, migrasi, atau
    perintah ke OLT pada sesi audit ini.
-   Saya tidak memiliki koneksi ke PostgreSQL produksi maupun OLT nyata.
-   Angka test pada dokumen audit lama adalah hasil yang tertulis di
    dokumen tersebut, bukan hasil eksekusi ulang pada audit ini.
-   Temuan yang menyebut command belum terverifikasi mengikuti catatan
    source/test repository; jangan menganggapnya sudah tervalidasi hanya
    karena unit test builder lulus.

------------------------------------------------------------------------

## 3. Temuan prioritas P1

### P1-01 --- Injeksi perintah CLI melalui field ONU

**Lokasi utama:**

-   `backend/app/schemas/onu.py:160-190` --- `AuthorizeBody`.
-   `backend/app/schemas/onu.py:196-207` --- `OnuInfoBody`.
-   `backend/app/routers/onus.py` --- endpoint
    `POST /api/onus/authorize` dan `PATCH /api/onus/{serial}/info`.
-   `backend/app/services/onu_service.py:245-280` --- `update_info()`.
-   `backend/app/services/onu_service.py:649-708` --- `authorize_onu()`.
-   `backend/app/drivers/zte_c320.py:288-375` --- `_send_config()`.
-   `backend/app/drivers/zte_c320.py:1176-1189` ---
    `build_authorize_commands()`.

**Bukti dari source:**

`AuthorizeBody` membatasi panjang `name` dan `description`, tetapi tidak
membatasi karakter baris baru atau karakter kontrol. Field `onu_type`
juga menerima string bebas dengan batas panjang.

Di `build_authorize_commands()`, nilai tersebut dimasukkan langsung:

``` python
commands.append(f"name {req.name}")
commands.append(f"description {req.description}")
```

`onu_type` juga dipakai langsung dalam command:

``` python
f"onu {req.onu_id} type {req.onu_type} sn {req.serial_number}"
```

Kemudian `_send_config()` mengirim setiap elemen `commands` melalui
transport CLI. Tidak terlihat validasi terpusat yang menolak `\r`, `\n`,
NUL, atau karakter kontrol sebelum command dibangun.

Endpoint authorize hanya membutuhkan user terautentikasi dan scope OLT;
tidak terlihat pembatasan manager pada endpoint tersebut. Artinya, user
yang memang memiliki akses ke OLT dapat mengirim input tersebut melalui
API.

**Dampak:**

Input yang mengandung line break berpotensi membuat satu nilai data
berubah menjadi lebih dari satu baris perintah CLI. Dampaknya bukan
sekadar data nama pelanggan rusak, tetapi dapat mengubah konfigurasi
perangkat dengan hak akses CLI yang disimpan Nexfiber.

Ini merupakan risiko paling serius dari audit ini.

**Langkah perbaikan:**

1.  Buat satu fungsi validasi untuk semua nilai yang akan masuk ke CLI,
    misalnya `validate_cli_argument()`.
2.  Tolak minimal:
    -   `\r`, `\n`, NUL, tab, dan seluruh control characters.
    -   Karakter pemisah command yang tidak dibuktikan aman untuk ZXROS.
    -   String kosong jika field diwajibkan.
3.  Terapkan validasi pada:
    -   `name`
    -   `description`
    -   `onu_type`
    -   serial number
    -   nama profil yang berasal dari input/API
    -   seluruh field lain yang diinterpolasi ke command.
4.  Validasi harus dilakukan di backend/driver builder, bukan hanya di
    frontend.
5.  Jangan mengandalkan `max_length` sebagai perlindungan command
    injection.
6.  Tambahkan test unit yang memastikan input dengan CR/LF ditolak dan
    tidak pernah masuk ke daftar command.
7.  Tambahkan test endpoint untuk memastikan user biasa tidak dapat
    melewati validasi melalui request API langsung.

**Verifikasi setelah perbaikan:**

-   Unit test untuk setiap field CLI.
-   Test builder: tidak ada elemen command yang mengandung `\r`, `\n`,
    atau karakter kontrol.
-   Test API dengan payload invalid harus menghasilkan 422.
-   Uji di OLT lab untuk memastikan nama/description normal tetap
    diterima.

**Status:** Belum diperbaiki dalam audit ini.

------------------------------------------------------------------------

### P1-02 --- Command tulis dan destruktif ZTE belum seluruhnya diverifikasi pada perangkat nyata

**Lokasi:**

-   `backend/app/drivers/zte_c320.py:288-375` --- `_send_config()`.
-   `backend/app/drivers/zte_c320.py:625-651` --- `delete()`,
    `set_state()`, `reboot()`.
-   `backend/app/drivers/zte_c320.py` --- `restore_factory()`.
-   `backend/app/services/onu_service.py` --- `restore_factory()` dan
    `replace_onu()`.
-   `backend/tests/test_zte_driver.py` --- komentar status verifikasi
    command.

**Bukti dari source:**

Test driver secara eksplisit menyebut sintaks `delete`, `set_state`, dan
`reboot` masih belum diverifikasi. Implementasi `restore_factory` juga
diberi komentar `UNVERIFIED`, dan source menyatakan perintah tersebut
tidak memiliki transkrip asli dari ONU test.

Selain itu, `_send_config()` menambahkan perintah `write` setelah
operasi konfigurasi ketika `persist=True`. Source menyatakan perintah
`write` belum pernah dijalankan lewat driver ini dan baru didasarkan
pada referensi command.

Sebagian besar operasi konfigurasi memakai `persist=True`. Jika perintah
konfigurasi sudah diterapkan tetapi `write` gagal atau prompt-nya
berbeda, hasil job akan tercatat gagal walaupun running-config perangkat
mungkin sudah berubah.

**Dampak:**

-   Job dapat terlihat gagal padahal perubahan sudah diterapkan.
-   Retry dapat mengirim ulang operasi yang sebagian sudah berhasil.
-   Perintah yang belum tepat dapat membuat ONU tidak dapat diakses,
    terhapus, atau berubah status.
-   Perubahan running-config dapat hilang setelah OLT reboot jika proses
    persist tidak berjalan.
-   Operator dapat salah mengambil keputusan karena status job tidak
    identik dengan kondisi aktual perangkat.

**Langkah perbaikan:**

1.  Buat matriks verifikasi per command dan firmware:
    -   command;
    -   model/firmware OLT;
    -   tipe ONU;
    -   transkrip input;
    -   transkrip output;
    -   hasil post-condition;
    -   status persist setelah reboot.
2.  Jangan aktifkan command yang belum terverifikasi pada lingkungan
    produksi.
3.  Beri feature flag terpisah untuk operasi destruktif seperti
    `restore_factory`, `delete`, dan `replace_onu`.
4.  Untuk command `write`, uji output sukses, output gagal, prompt
    konfirmasi, timeout, dan perilaku setelah OLT reboot.
5.  Tambahkan post-condition check setelah operasi:
    -   cek ONU masih ada/tidak ada;
    -   cek state enabled/disabled;
    -   cek konfigurasi berjalan;
    -   cek startup-config tersimpan.
6.  Bila respons hilang setelah command dikirim, tandai hasil sebagai
    `outcome_unknown`, bukan langsung menganggap command gagal dan
    mengulangnya.
7.  Gunakan retry otomatis hanya untuk operasi yang telah dibuktikan
    idempoten.

**Verifikasi setelah perbaikan:**

Setiap command harus lulus uji pada perangkat lab yang sesuai sebelum
feature flag produksi diaktifkan.

**Status:** Belum diverifikasi seluruhnya; perlu pengujian perangkat
nyata.

------------------------------------------------------------------------

### P1-03 --- `restore_factory` berisiko diulang setelah timeout

**Lokasi:**

-   `backend/app/services/onu_service.py` --- fungsi
    `restore_factory()`.
-   `backend/app/drivers/zte_c320.py` --- `restore_factory()`.
-   `backend/app/worker/main.py:41-48` dan alur `_fail()` ---
    klasifikasi retry.
-   `backend/app/routers/onus.py` --- endpoint restore factory.

**Bukti dari source:**

Source `restore_factory()` menyatakan operasi ini belum idempoten. Tidak
ada penanda yang dapat membedakan apakah restore sudah berhasil pada
perangkat tetapi respons hilang, atau restore belum dijalankan.

Job normal menggunakan retry default. Error timeout/koneksi bukan selalu
termasuk `PERMANENT_ERRORS`, sehingga worker dapat mencoba ulang.

**Dampak:**

Jika restore berhasil di perangkat tetapi koneksi terputus sebelum
respons diterima, worker dapat mengulang restore. Bila operator sudah
melakukan konfigurasi ulang secara manual di antara percobaan, retry
berikutnya berpotensi menghapus konfigurasi yang baru dibuat.

**Langkah perbaikan:**

1.  Set `max_attempts=1` untuk restore factory.
2.  Jangan retry otomatis pada operasi yang dapat menghapus konfigurasi.
3.  Setelah timeout, tampilkan status `outcome_unknown` dan minta
    operator melakukan verifikasi perangkat.
4.  Sebelum mengizinkan retry manual, baca kondisi perangkat terlebih
    dahulu.
5.  Uji seluruh alur pada ONU lab, termasuk skenario koneksi putus
    setelah command diterapkan.

**Status:** Risiko sudah diakui di komentar source, tetapi pengamanan
retry masih perlu diperiksa dan diperkuat.

------------------------------------------------------------------------

### P1-04 --- Migrasi speed profile menghapus seluruh data lama

**Lokasi:**
`backend/alembic/versions/b7c8d9e0f1a2_speed_profile_direction_split.py:23-45`.

**Bukti:**

Migrasi menjalankan:

``` sql
DELETE FROM speed_profiles
```

Setelah itu migrasi menambah kolom `direction`, `speed_kbps`, dan
`device_profile_id`, lalu menghapus kolom profil lama. Pada tabel
`onus`, relasi `speed_profile_id` lama juga dihapus dan diganti menjadi
dua FK download/upload.

Dokumen migrasi menyatakan penghapusan ini memang mengikuti keputusan
desain, bukan upaya migrasi otomatis.

**Dampak:**

-   Semua speed profile lama hilang.
-   Hubungan ONU ke profil lama hilang.
-   Operator harus membuat ulang profil download dan upload.
-   Jika migrasi dijalankan pada database produksi tanpa persiapan,
    layanan yang bergantung pada profil tersebut dapat tidak sesuai
    dengan data yang tersimpan.

**Langkah perbaikan sebelum upgrade produksi:**

1.  Ambil backup PostgreSQL yang sudah diuji restore.
2.  Export tabel `speed_profiles` dan relasi profil ONU sebelum migrasi.
3.  Buat daftar profil yang harus dibuat ulang berdasarkan konfigurasi
    aktual OLT.
4.  Catat ONU mana yang menggunakan profil lama.
5.  Lakukan migrasi pada salinan database produksi.
6.  Validasi jumlah profil baru, relasi ONU, dan kesesuaian konfigurasi
    perangkat.
7.  Baru jalankan migrasi pada database produksi dalam maintenance
    window.

**Rekomendasi jangka panjang:**

Jika masih ada kebutuhan mempertahankan data historis, buat tabel arsip
atau skrip export/import sebelum migrasi. Jangan mengandalkan downgrade
karena downgrade tidak dapat mengembalikan data yang telah dihapus.

**Status:** Perilaku destruktif tercatat sebagai keputusan desain.
Risiko operasional tetap tinggi saat upgrade.

------------------------------------------------------------------------

### P1-05 --- Rollback update tidak mengembalikan database, virtualenv, dan frontend build

**Lokasi:**

-   `update.sh`.
-   `docs/db-maintenance.md` bagian 3 dan 4.

**Bukti dari source:**

Skrip update membuat backup source, config, dan dump database. Namun
backup source mengecualikan `venv/`, `node_modules/`, dan `dist/`. Jika
migrasi sudah berjalan lalu build frontend atau health check gagal,
skrip mengembalikan source code lama tetapi tidak otomatis mengembalikan
database. Virtualenv dan hasil build juga tidak ikut dipulihkan.

Dokumentasi maintenance mengakui keterbatasan ini.

**Dampak:**

-   Source lama dapat dijalankan terhadap schema database baru.
-   Dependency Python dapat berisi campuran versi.
-   Frontend `dist` dapat tidak cocok dengan source backend.
-   API dapat gagal setelah rollback walaupun service berhasil di-start.
-   Restore database manual berisiko salah target atau kehilangan
    transaksi setelah backup.

**Langkah perbaikan:**

1.  Build release di direktori staging, bukan langsung di direktori
    aktif.
2.  Simpan release per versi, misalnya
    `/opt/nexfiber/releases/<version>`.
3.  Simpan `venv` atau gunakan dependency lock yang dapat direproduksi.
4.  Jalankan migrasi dengan strategi backward-compatible:
    -   tambah kolom;
    -   deploy kode yang mendukung schema lama dan baru;
    -   backfill;
    -   pindahkan pembacaan/penulisan;
    -   hapus kolom lama pada release terpisah.
5.  Jangan otomatis downgrade database tanpa memastikan downgrade aman.
6.  Tambahkan prosedur rollback tertulis yang memuat:
    -   release sebelumnya;
    -   database dump;
    -   config;
    -   versi dependency;
    -   frontend dist.
7.  Uji skenario gagal pada setiap tahap update.

**Status:** Backup dan rollback source sudah ada, tetapi rollback
database/dependency belum otomatis.

------------------------------------------------------------------------

### P1-06 --- HTTP tanpa TLS pada deployment default

**Lokasi:**

-   `docs/deploy.md`.
-   `install.sh`.
-   `backend/app/main.py`.
-   `update.sh`.

**Bukti dari source/dokumentasi:**

Deployment sengaja dibuat LAN-only dan FastAPI mendengarkan HTTP port
8088 tanpa TLS. Dokumentasi sudah memperingatkan agar port tersebut
tidak dibuka ke internet.

Frontend menyimpan JWT dan mengirimkannya melalui header
`Authorization`. Tanpa TLS, trafik HTTP dapat dibaca oleh pihak yang
memiliki akses ke jalur jaringan.

**Dampak:**

Pada jaringan yang tidak tepercaya, kredensial login dan token sesi
berisiko disadap. Token yang bocor dapat digunakan untuk mengakses API
sampai token kedaluwarsa atau dicabut.

**Langkah perbaikan:**

1.  Pertahankan FastAPI di `127.0.0.1:8088`.
2.  Gunakan Apache atau reverse proxy lain dengan HTTPS.
3.  Pastikan firewall menutup akses langsung ke port 8088 dari jaringan
    yang tidak tepercaya.
4.  Jangan melakukan port-forward 8088 ke internet.
5.  Bila tetap LAN-only, batasi akses hanya dari VLAN management/NOC
    yang memang dipercaya.

**Status:** Ini keputusan deployment yang disengaja, bukan bug
implementasi. Risiko menjadi P1 bila jaringan akses tidak benar-benar
tepercaya.

------------------------------------------------------------------------

## 4. Temuan prioritas P2

### P2-01 --- Status OLT belum membedakan kesehatan SNMP dan CLI

**Lokasi:** `backend/app/services/sync_service.py`, khususnya
`sync_onu_optical()` dan `sync_olt_metrics()`.

**Bukti:**

Komentar source menyebut bahwa keberhasilan SNMP dapat menandai OLT
online walaupun CLI sedang mati. Status online pada jalur ini pada
dasarnya berarti perangkat terjangkau melalui SNMP, bukan seluruh jalur
manajemen sehat.

**Dampak:**

NOC dapat melihat OLT berstatus online padahal operasi CLI seperti
authorize, reboot, atau perubahan konfigurasi gagal.

**Langkah perbaikan:**

-   Pisahkan `snmp_status` dan `cli_status`.
-   Simpan `last_snmp_success_at` dan `last_cli_success_at`.
-   Tambahkan status agregat `degraded` bila hanya salah satu jalur yang
    sehat.
-   Dashboard harus menampilkan status tiap jalur secara eksplisit.
-   Jangan menghapus `last_error` CLI hanya karena SNMP berhasil.

------------------------------------------------------------------------

### P2-02 --- Health check `/healthz` hanya memeriksa proses API

**Lokasi:**

-   `backend/app/main.py` --- endpoint `/healthz`.
-   `update.sh` --- health check setelah service dimulai.

**Bukti:**

`/healthz` hanya mengembalikan `{"status": "ok"}`. Skrip update
menggunakan endpoint ini sebagai indikator API berhasil hidup. Endpoint
tersebut tidak memeriksa koneksi database atau worker.

**Dampak:**

Update dapat dinyatakan berhasil meskipun database tidak bisa diakses
atau worker mati. API process hidup tidak sama dengan aplikasi siap
melayani.

**Langkah perbaikan:**

Buat endpoint terpisah:

-   `/healthz`: liveness proses.
-   `/readyz`: koneksi database dan schema/migration siap.
-   `/api/system/status`: heartbeat worker, jumlah job, dan status
    operasional.

Ubah health check `update.sh` agar memeriksa readiness, bukan hanya
liveness. Pemeriksaan worker dapat menjadi status terpisah bila worker
tidak wajib aktif untuk melayani halaman baca.

------------------------------------------------------------------------

### P2-03 --- SSE membatasi 500 job tanpa pagination

**Lokasi:** `backend/app/services/job_service.py:159-164` dan
`stream_job_events()`.

**Bukti:**

Query perubahan job menggunakan `ORDER BY updated_at` dan `LIMIT 500`.
Stream mengulang query pada jendela overlap 15 menit dan melakukan
deduplikasi di memori.

**Dampak:**

Jika lebih dari 500 job berubah dalam jendela yang sama, query dapat
terus mengambil 500 baris awal yang sama. Baris setelah batas tersebut
dapat tertahan dan akhirnya keluar dari jendela overlap sebelum sempat
dikirim. Polling individual `useJob()` mengurangi dampak untuk job yang
sedang dibuka, tetapi invalidasi cache global tetap dapat tertinggal.

**Langkah perbaikan:**

1.  Gunakan pagination berbasis cursor `(updated_at, id)`.
2.  Simpan cursor terakhir yang sudah diproses.
3.  Ambil batch berikutnya sampai habis sebelum tidur.
4.  Pertimbangkan PostgreSQL `LISTEN/NOTIFY` sebagai sinyal perubahan,
    dengan query database tetap menjadi sumber kebenaran.
5.  Tambahkan test dengan lebih dari 500 job yang berubah dalam satu
    interval.

------------------------------------------------------------------------

### P2-04 --- Lockout login disimpan di memori

**Lokasi:** `backend/app/services/auth_service.py:57-79`.

**Bukti:**

Kegagalan login disimpan dalam dictionary proses. Source juga menyebut
lockout hilang saat restart dan tidak cocok untuk beberapa proses API.

**Dampak:**

-   Restart API menghapus riwayat kegagalan.
-   Bila API dijalankan dengan beberapa worker, tiap worker memiliki
    lockout sendiri.
-   Pengguna di belakang NAT/proxy dapat berbagi IP dan saling memicu
    lockout.
-   Ini belum setara rate limit yang konsisten lintas proses.

**Langkah perbaikan:**

Pindahkan rate limit ke PostgreSQL atau Redis dengan kunci yang sesuai,
misalnya kombinasi username ternormalisasi dan IP tepercaya. Jika berada
di belakang reverse proxy, hanya percayai forwarded IP dari proxy yang
dikonfigurasi secara eksplisit.

------------------------------------------------------------------------

### P2-05 --- Retensi 180 hari dan 90 hari aktif meskipun masih provisional

**Lokasi:**

-   `backend/app/services/housekeeping_service.py:50-52`.
-   `backend/app/services/housekeeping_service.py:77-105`.
-   `docs/db-maintenance.md` bagian retensi.

**Bukti:**

Kode menetapkan:

-   `activity_logs`: 365 hari.
-   `jobs`: 180 hari.
-   `olt_config_backups`: 90 hari.

Komentar source menyebut retensi jobs dan backup masih provisional dan
menunggu konfirmasi pemilik. Namun scheduler sudah menjalankan purge
otomatis.

**Dampak:**

Data job dan backup lama dapat dihapus otomatis sebelum periode
retensinya benar-benar disepakati.

**Langkah perbaikan:**

1.  Tetapkan kebijakan retensi secara eksplisit.
2.  Jadikan angka retensi configurable melalui setting aplikasi.
3.  Tambahkan preview/dry-run yang menampilkan jumlah record yang akan
    dihapus.
4.  Catat hasil purge dan kirim peringatan bila jumlah penghapusan tidak
    biasa.
5.  Untuk backup konfigurasi OLT, pertimbangkan retensi lebih panjang
    atau ekspor arsip ke storage terpisah.

------------------------------------------------------------------------

### P2-06 --- Data partisi `activity_logs_default` tidak dipindahkan otomatis

**Lokasi:**

-   `backend/app/worker/schedules.py` ---
    `create_next_activity_log_partition()`.
-   `docs/db-maintenance.md` bagian 1.

**Bukti:**

Scheduler membuat partisi bulan berikutnya. Baris yang sebelumnya masuk
ke partisi DEFAULT tidak dipindahkan otomatis ke partisi bulanan.
Dokumentasi menyebut pemindahan harus dilakukan manual dan prosedurnya
belum pernah diuji pada database produksi.

**Dampak:**

Partisi DEFAULT dapat terus menampung data lama/di luar rentang.
Pengelolaan dan performa tabel audit jangka panjang menjadi kurang
optimal. Prosedur pemindahan yang belum diuji juga berisiko jika
dijalankan langsung pada tabel aktif.

**Langkah perbaikan:**

1.  Pantau ukuran dan jumlah baris `activity_logs_default`.
2.  Buat skrip migrasi batch yang dapat dilanjutkan bila terhenti.
3.  Uji pada salinan database produksi.
4.  Backup sebelum pemindahan.
5.  Gunakan maintenance window dan verifikasi jumlah baris
    sebelum/sesudah.
6.  Jangan menjalankan prosedur DELETE+INSERT massal tanpa
    transaksi/batch dan validasi.

------------------------------------------------------------------------

### P2-07 --- Dokumentasi backup konfigurasi tidak konsisten dan belum ada jalur restore operasional

**Lokasi:**

-   `backend/app/services/sync_service.py:491-528`.
-   `docs/db-maintenance.md` bagian 2.
-   `README.md` bagian backup konfigurasi.

**Bukti:**

Implementasi saat ini menyimpan backup baru dengan prefix `enc:` dan
`encrypt_secret()`. Fungsi `decrypt_backup_config()` disediakan untuk
dekripsi. Source menyatakan belum ada endpoint restore yang membaca
backup; backup saat ini hanya ditulis oleh worker/scheduler.

Dokumen `docs/db-maintenance.md` masih menyebut enkripsi backup belum
diubah, sedangkan implementasi dan README menyebut backup terenkripsi.

**Dampak:**

-   Operator dapat salah memahami perlindungan data backup.
-   Backup lama yang tersimpan plaintext mungkin masih ada dan tetap
    sensitif.
-   Backup yang terenkripsi belum tentu dapat dipulihkan dengan prosedur
    operasional yang tersedia.

**Langkah perbaikan:**

1.  Sinkronkan dokumentasi dengan implementasi terbaru.
2.  Audit record backup lama yang tidak memiliki prefix `enc:`.
3.  Buat prosedur re-encrypt untuk backup lama jika masih diperlukan.
4.  Tambahkan fitur/command restore yang:
    -   hanya dapat dijalankan manager;
    -   mendekripsi dengan fungsi yang sama;
    -   memverifikasi SHA-256 plaintext;
    -   meminta konfirmasi eksplisit;
    -   mencatat audit log;
    -   memiliki preview/dry-run bila memungkinkan.
5.  Uji restore backup pada OLT lab, bukan hanya uji dekripsi string.

------------------------------------------------------------------------

### P2-08 --- Semantik transaksi `job_service.enqueue()` dapat membatalkan transaksi pemanggil

**Lokasi:** `backend/app/services/job_service.py:59-108`.

**Bukti:**

Fungsi didokumentasikan tidak melakukan commit dan menyerahkan transaksi
kepada caller. Namun, ketika `flush()` mengalami `IntegrityError`,
fungsi memanggil `await db.rollback()` sebelum melempar `ConflictError`.

Rollback tersebut membatalkan seluruh transaksi aktif pada session,
bukan hanya insert job yang gagal.

**Dampak:**

Pemanggil yang sudah melakukan perubahan lain tetapi menangkap
`ConflictError` dan tetap melanjutkan dapat kehilangan perubahan yang
belum di-commit. Ini juga membuat kontrak fungsi lebih berbahaya untuk
dipakai ulang pada service baru.

**Langkah perbaikan:**

Gunakan nested transaction/savepoint untuk operasi insert job, atau
biarkan exception naik dan rollback dilakukan di batas transaksi caller.
Tambahkan test bahwa perubahan ORM sebelum pemanggilan `enqueue()` tetap
bertahan bila insert job gagal dan caller memang memutuskan melanjutkan
transaksi.

**Catatan:** pada pemanggil yang saat ini langsung membatalkan request
atau melakukan rollback sendiri, dampak praktis dapat lebih kecil.
Temuan ini adalah masalah kontrak transaksi dan risiko regresi lintas
service.

------------------------------------------------------------------------

### P2-09 --- JWT disimpan di `localStorage`

**Lokasi:** `frontend/src/lib/api.ts:1-5`.

**Bukti:**

Token akses disimpan dengan `localStorage.getItem()` dan
`localStorage.setItem()` lalu dikirim sebagai Bearer token.

**Dampak:**

Jika suatu saat terdapat XSS pada origin aplikasi, script berbahaya
dapat membaca token. Dalam audit ini tidak ditemukan bukti XSS langsung
yang cukup untuk menyatakan aplikasi sudah rentan XSS, tetapi
penyimpanan token di localStorage memperbesar dampak bila XSS terjadi.

**Langkah perbaikan:**

-   Tambahkan Content Security Policy yang sesuai dengan asset
    self-hosted.
-   Terapkan security headers di reverse proxy.
-   Hindari `dangerouslySetInnerHTML` untuk data perangkat/log.
-   Pertimbangkan sesi cookie `HttpOnly`, `Secure`, `SameSite` dengan
    perlindungan CSRF jika arsitektur autentikasi ingin ditingkatkan.
-   Pertahankan token SSE sekali pakai dan berumur pendek; jangan
    mengirim access token utama melalui query string.

------------------------------------------------------------------------

### P2-10 --- Kebijakan role untuk operasi ONU perlu dibuat eksplisit

**Lokasi:**

-   `backend/app/routers/onus.py`.
-   `backend/app/services/onu_service.py`.
-   `backend/app/services/onu_action_service.py`.

**Bukti:**

Beberapa operasi memiliki pembatasan manager secara eksplisit, seperti
delete, replace ONU, restore factory, dan running-config. Endpoint lain
seperti authorize, reboot, state, VLAN, speed profile, serta edit
informasi ONU hanya memerlukan autentikasi dan scope OLT.

Ini bisa saja sesuai keputusan produk, tetapi matriks izin per role
belum terlihat sebagai satu kontrak terpusat yang mudah diaudit.

**Dampak:**

Perubahan kebutuhan operasional dapat membuat hak user biasa lebih luas
dari yang dimaksudkan, terutama untuk operasi yang dapat memutus layanan
pelanggan.

**Langkah perbaikan:**

Buat matriks RBAC yang disetujui pemilik:

  Operasi                                                   User   Admin   Superadmin
  ---------------------------------- --------------------------- ------- ------------
  Baca status ONU                                       Tentukan      Ya           Ya
  Edit metadata pelanggan                               Tentukan      Ya           Ya
  Authorize ONU                                         Tentukan      Ya           Ya
  Reboot / enable / disable                             Tentukan      Ya           Ya
  Ubah VLAN / speed profile                             Tentukan      Ya           Ya
  Delete ONU                           Tidak/Ya sesuai kebijakan      Ya           Ya
  Restore factory / replace ONU                            Tidak      Ya           Ya
  Running-config berisi kredensial                         Tidak      Ya           Ya
  Kelola kepemilikan/akses OLT                             Tidak   Tidak           Ya

Pindahkan aturan ke dependency/service guard bersama agar endpoint
satuan dan bulk tidak berbeda.

------------------------------------------------------------------------

### P2-11 --- Timeout request frontend belum distandardisasi

**Lokasi:** `frontend/src/lib/api.ts`.

**Bukti:**

Wrapper API menggunakan `fetch()` tanpa timeout default. Beberapa query
memiliki retry dan polling sendiri, tetapi tidak ada batas waktu global
untuk request yang menggantung.

**Dampak:**

Jika koneksi terputus setengah jalan atau reverse proxy menahan request,
sebagian halaman dapat tetap menunggu terlalu lama.

**Langkah perbaikan:**

-   Tambahkan timeout default menggunakan `AbortController`.
-   Izinkan timeout berbeda untuk download, request biasa, dan operasi
    yang memang menunggu proses server.
-   Jangan menganggap timeout HTTP sebagai bukti job perangkat gagal;
    job tetap dilacak melalui job ID/SSE.

------------------------------------------------------------------------

### P2-12 --- Uji integrasi database dan perangkat belum cukup untuk menyatakan siap skala besar

**Lokasi:**

-   `backend/tests/`.
-   `frontend/tests/`.
-   `AUDIT-DAN-PERBAIKAN-2026-10-28.md`.

**Bukti dari dokumen audit lama:**

Dokumen audit 28 Oktober mencatat:

-   331 backend tests passed.
-   27 tests skipped.
-   Frontend build berhasil.
-   `npm run check` berhasil.
-   Playwright layout test tidak dijalankan karena Playwright tidak
    tersedia.
-   Tes yang membutuhkan PostgreSQL/OLT nyata dilewati.
-   Migrasi belum dijalankan end-to-end pada database produksi.
-   Command tertentu belum diverifikasi di OLT nyata.

Angka tersebut adalah catatan historis di repository, bukan hasil test
yang saya jalankan pada audit ini.

**Dampak:**

Unit test yang lulus tidak otomatis membuktikan transaksi, migrasi,
timeout, retry, dan command perangkat aman pada kondisi produksi.

**Langkah perbaikan:**

1.  Sediakan PostgreSQL CI untuk test integrasi.
2.  Jalankan seluruh migrasi dari database kosong dan dari versi
    produksi sebelumnya.
3.  Tambahkan OLT lab atau simulator transkrip yang representatif.
4.  Jalankan test command ZTE berdasarkan firmware.
5.  Tambahkan browser E2E untuk login, authorize, job, SSE reconnect,
    filter, dan error state.
6.  Tambahkan load test untuk:
    -   ratusan/ribuan ONU;
    -   banyak OLT;
    -   antrean job tinggi;
    -   SSE lebih dari 500 perubahan;
    -   SNMP lambat;
    -   worker restart ketika job sedang berjalan.

------------------------------------------------------------------------

## 5. Temuan prioritas P3 dan batas produk

### P3-01 --- Dukungan driver masih berfokus pada ZTE C300/C320

README dan registry driver menunjukkan fokus implementasi pada ZTE C320.
Vendor/model lain tidak boleh dianggap otomatis didukung hanya karena
field vendor/model tersedia di database atau form.

**Dampak:** OLT dengan vendor/model yang belum memiliki driver dapat
tersimpan tetapi gagal saat job dijalankan.

**Perbaikan:**

-   Validasi kombinasi vendor/model di schema dan service.
-   Tampilkan daftar perangkat yang benar-benar didukung.
-   Kembalikan error 501 yang jelas untuk driver belum tersedia.
-   Tambahkan test registry untuk setiap vendor/model yang diklaim
    didukung.

### P3-02 --- Dokumentasi deployment belum sepenuhnya sinkron

`docs/deploy.md` menyatakan keputusan LAN-only tanpa Caddy, tetapi
`AGENTS.md`/dokumen perencanaan lama masih memiliki referensi Caddy.
`docs/db-maintenance.md` juga memiliki keterangan enkripsi backup yang
tidak lagi sesuai dengan implementasi saat ini.

**Perbaikan:** Jadikan `docs/deploy.md` dan dokumentasi maintenance
sebagai sumber kebenaran, lalu perbarui dokumen lama agar tidak
menyesatkan operator.

------------------------------------------------------------------------

## 6. Hal yang sudah baik dan sebaiknya dipertahankan

Audit tidak menemukan alasan untuk mengganti stack atau melakukan
rewrite besar. Beberapa kontrol berikut sudah tepat:

### Keamanan dan autentikasi

-   Password menggunakan Argon2.
-   JWT memiliki masa berlaku.
-   Ada pencabutan token melalui `jti`.
-   Ada klaim password version (`ph`) untuk menolak token lama setelah
    password berubah.
-   Kredensial OLT disimpan terenkripsi.
-   Password PPPoE disimpan terenkripsi.
-   Password PPPoE hanya dikembalikan untuk role manager.
-   Running-config yang memuat kredensial dibatasi ke manager.
-   Scope akses OLT diperiksa di backend, bukan hanya menyembunyikan
    menu frontend.

### Worker dan antrean

-   PostgreSQL `FOR UPDATE SKIP LOCKED` digunakan untuk claim job.
-   Ada partial unique index untuk mencegah job aktif ganda pada target
    tertentu.
-   Satu sesi CLI per OLT dijaga dengan PostgreSQL advisory lock.
-   Job SNMP-only memiliki pengendalian concurrency.
-   Worker memiliki heartbeat dan stale job recovery.
-   Error validasi deterministik tidak terus-menerus di-retry.
-   Job perangkat tidak menggunakan optimistic update di frontend.

### Driver dan SNMP

-   SNMP walk melempar error bila walk gagal, bukan mengubah kegagalan
    menjadi daftar kosong.
-   `SnmpEngine` dibuat per walk dan dispatcher ditutup dalam `finally`,
    mengatasi kebocoran socket yang pernah dicatat.
-   Timeout dan retry SNMP telah disesuaikan dengan karakteristik OLT
    C320 yang lambat.
-   Parser optical memiliki perlakuan untuk sentinel dan nilai tidak
    valid.
-   Scan unconfigured membedakan respons kosong yang sah dari output
    error.

### Database dan operasional

-   Ada index untuk query log dan job.
-   Ada retensi data grafik.
-   Backup database dibuat sebelum update/uninstall.
-   Backup konfigurasi OLT baru dienkripsi.
-   `install.sh` memiliki bind address yang dapat dipilih dan
    memperingatkan risiko `0.0.0.0`.
-   Update script memiliki upaya rollback source ketika health check
    gagal.

------------------------------------------------------------------------

## 7. Rencana perbaikan yang disarankan

Urutan ini dibuat agar risiko tertinggi ditutup terlebih dahulu tanpa
mengubah arsitektur besar.

### Tahap 1 --- Tutup risiko keamanan dan command perangkat

1.  Tambahkan validasi karakter CLI untuk semua field yang
    diinterpolasi.
2.  Tambahkan regression test untuk CR/LF/control character.
3.  Nonaktifkan sementara command ZTE yang belum terverifikasi.
4.  Atur `restore_factory` agar tidak auto-retry.
5.  Uji `write`, `delete`, `set_state`, `reboot`, dan `restore_factory`
    pada OLT/ONU lab.
6.  Tambahkan post-condition dan status `outcome_unknown` untuk timeout
    setelah command terkirim.

**Kriteria selesai:** tidak ada input API yang dapat menyisipkan baris
command; command tulis yang aktif memiliki bukti transkrip dan uji
perangkat.

### Tahap 2 --- Amankan upgrade dan database

1.  Backup database dan uji restore.
2.  Simulasikan migrasi `b7c8d9e0f1a2` pada salinan database produksi.
3.  Export daftar speed profile dan relasi ONU sebelum migrasi.
4.  Buat release staging untuk backend, frontend, dan dependency.
5.  Tambahkan readiness check DB.
6.  Uji rollback source dan database pada lingkungan staging.

**Kriteria selesai:** upgrade dapat gagal di setiap tahap tanpa
meninggalkan aplikasi dalam kondisi kode/schema/dependency campuran yang
tidak diketahui.

### Tahap 3 --- Perkuat observabilitas NOC

1.  Pisahkan status SNMP dan CLI.
2.  Tambahkan `/readyz`.
3.  Perbaiki SSE menjadi cursor pagination.
4.  Tambahkan metrik queue age, job retry, stale job, SNMP latency, CLI
    latency, dan worker heartbeat.
5.  Buat alarm bila job pending tertua melewati ambang waktu.

**Kriteria selesai:** dashboard dapat membedakan OLT benar-benar sehat,
hanya SNMP sehat, CLI gagal, worker mati, dan antrean macet.

### Tahap 4 --- Perkuat retensi dan backup

1.  Konfirmasi retensi job dan backup.
2.  Buat setting retensi yang dapat dikonfigurasi.
3.  Pantau `activity_logs_default`.
4.  Uji prosedur pemindahan partisi.
5.  Tambahkan prosedur restore backup konfigurasi OLT.
6.  Audit backup legacy yang mungkin masih plaintext.

**Kriteria selesai:** backup dapat dipulihkan, retensi diketahui
operator, dan penghapusan data dapat dipreview serta diaudit.

### Tahap 5 --- Uji kesiapan skala ISP

1.  Uji 1 OLT dengan 1.000 ONU.
2.  Uji beberapa OLT secara bersamaan.
3.  Uji worker concurrency 4, 8, dan 12.
4.  Uji SNMP latency tinggi dan packet loss.
5.  Uji reconnect SSE dan lebih dari 500 event.
6.  Uji operasi bulk 200 ONU.
7.  Uji restart worker/API ketika job sedang berjalan.
8.  Ukur CPU, RAM, DB pool, file descriptor, queue delay, dan durasi
    polling.

**Kriteria selesai:** ada hasil benchmark yang dapat dipakai menentukan
kapasitas server dan batas operasional, bukan sekadar asumsi.

------------------------------------------------------------------------

## 8. Checklist verifikasi setelah perbaikan

### Security

-   [ ] Input `name`, `description`, `onu_type`, dan semua argumen CLI
    menolak CR/LF.
-   [ ] Tidak ada string bebas yang langsung diinterpolasi ke command.
-   [ ] Semua operasi destruktif memiliki role guard dan konfirmasi.
-   [ ] `restore_factory` tidak di-retry otomatis.
-   [ ] TLS aktif pada jalur akses yang tidak sepenuhnya tepercaya.
-   [ ] Security headers dan CSP ditambahkan.
-   [ ] Lockout login konsisten lintas proses.

### Driver OLT

-   [ ] `write` diuji dan terbukti menyimpan startup-config.
-   [ ] `delete` diuji pada ONU lab.
-   [ ] `set_state` diuji enable/disable.
-   [ ] `reboot` diuji.
-   [ ] `restore_factory` diuji pada ONU lab.
-   [ ] `replace_onu` diuji pada skenario sukses, gagal, dan timeout.
-   [ ] Hasil timeout setelah command terkirim tidak langsung dianggap
    gagal biasa.
-   [ ] Post-condition check tersedia untuk operasi penting.

### Backend dan database

-   [ ] `job_service.enqueue()` menggunakan savepoint atau kontrak
    rollback yang jelas.
-   [ ] Migrasi speed profile diuji pada salinan DB produksi.
-   [ ] Semua migrasi dapat dijalankan dari database kosong.
-   [ ] Semua migrasi dapat dijalankan dari versi sebelumnya.
-   [ ] Retensi job dan backup disetujui dan configurable.
-   [ ] `activity_logs_default` dipantau dan memiliki prosedur
    maintenance teruji.
-   [ ] Backup database sudah diuji restore.

### Frontend dan API

-   [ ] SSE menggunakan pagination/cursor.
-   [ ] Request API memiliki timeout yang sesuai.
-   [ ] Browser E2E tersedia untuk alur kritis.
-   [ ] Token dan security headers ditinjau kembali.
-   [ ] UI membedakan SNMP sehat dan CLI sehat.
-   [ ] Error job `outcome_unknown` memiliki instruksi verifikasi
    operator.

### Production readiness

-   [ ] `/healthz` hanya liveness dan `/readyz` memeriksa DB.
-   [ ] Update staging dan rollback telah diuji.
-   [ ] TLS/firewall telah diperiksa.
-   [ ] Load test multi-OLT selesai.
-   [ ] Runbook recovery worker dan OLT tersedia.

------------------------------------------------------------------------

## 9. Keputusan akhir audit

**Arsitektur saat ini layak dipertahankan.** Tidak ada kebutuhan
mendesak untuk mengganti FastAPI, PostgreSQL, React, atau pola
worker/job queue.

Namun, ada dua hal yang harus menjadi gerbang sebelum operasi tulis
produksi:

1.  Menutup injeksi command dari input ONU.
2.  Memverifikasi seluruh command ZTE yang aktif, khususnya command
    destruktif dan persist.

Setelah itu, prioritas berikutnya adalah migrasi speed profile, strategi
rollback database, readiness check, dan observabilitas status SNMP/CLI.

**Penilaian akhir:** fondasi aplikasi baik, tetapi status
*production-ready* belum dapat diberikan secara menyeluruh sebelum P1
ditutup dan integrasi database/perangkat diuji pada lingkungan staging
yang menyerupai produksi.

------------------------------------------------------------------------

## 10. Catatan perubahan audit

Audit ini hanya membaca repository. Tidak ada source code, konfigurasi,
database, migrasi, atau perangkat OLT yang diubah.

Laporan ini merupakan daftar temuan dan rekomendasi, bukan klaim bahwa
perbaikan telah dilakukan.
