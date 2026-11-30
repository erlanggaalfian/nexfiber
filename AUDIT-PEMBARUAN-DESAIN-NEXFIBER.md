# Audit Pembaruan Desain & Kualitas UI/UX NexFiber

**Basis Repositori:** `erlanggaalfian/nexfiber` (HEAD `e73f0a101134fc1a5b47d3e0ba902009d2605d56`)

**Acuan Utama:** `DESIGN.md`, `ANALISIS-SIMPLE-MODERN-2026-11-29.md`, `AUDIT-KONSISTENSI-DESAIN-2026-10-31.md`, `AUDIT-REVISI-DESAIN-2026-11-30.md`, serta implementasi komponen pada `frontend/src/`.

**Fokus Audit:** Evaluasi kesesuaian pembaruan desain (parity dengan standar *Simple Modern* & *SmartOLT* workflow), konsistensi visual, modularitas komponen, dan ergonomi penggunaan NOC/ISP.

## 1. Ringkasan Eksekutif

Secara keseluruhan, arah pembaruan desain NexFiber menuju gaya **Simple Modern** dengan alur kerja operasional yang terinspirasi dari SmartOLT sudah sangat tepat. Pemisahan komponen modal aksi ONU (`frontend/src/components/onu/modals/`), penambahan visualisasi fisik seperti `OnuRearPanel.tsx`, serta pengelompokan halaman pengaturan (`frontend/src/pages/settings/`) menunjukkan peningkatan struktur yang signifikan dibanding versi awal.

Namun, hasil peninjauan mendalam menemukan **ketidaksesuaian antara dokumen desain dengan kode aktual** serta **beberapa area UI/UX yang belum optimal** untuk operasional NOC skala produksi:

1. **P1 — Monolitik Komponen pada `OnuDetail.tsx` (115 KB) dan `OltDetail.tsx` (38.8 KB).** Sulit dipelihara, rentan *re-render* berlebih saat polling/SSE aktif, dan menyulitkan audit konsistensi UI.

2. **P1 — Ketidakseragaman Sistem Modal, Backdrop, & Shell (`ModalShell.tsx` 22.9 KB vs `crud.tsx` 16.4 KB).** Terdapat dua pola dialog/modal dan lapisan latar (*backdrop*) berbeda yang memicu inkonsistensi visual, padding, perilaku tombol tutup, fokus keyboard, dan tampilan mobile.

3. **P1 — Gap antara Dokumen Desain (`DESIGN.md` / `ANALISIS-SIMPLE-MODERN`) dengan Implementasi CSS (`index.css`).** Masih terdapat campuran token desain lama dan baru, serta potensi pergeseran tata letak (*layout shift*) pada tabel padat data.

4. **P2 — Desain Top Bar & Konteks Navigasi (`Layout.tsx`) Masih Kaku.** Mengikuti aturan lama yang membuat area atas terasa berat atau terfragmentasi antara judul halaman, pencarian global, status sinkronisasi, dan aksi cepat.

5. **P2 — Ergonomi Halaman Daftar ONU (`Configured.tsx` & `Unconfigured.tsx`) pada Kepadatan Tinggi.** Belum optimal untuk pemindaian cepat (*scannability*) sinyal optik, status ONU, dan aksi massal (*bulk action*) di layar desktop maupun mobile.

6. **P2 — Kualitas Visualisasi Grafik & Diagnostik (`GraphData.tsx` & `onu_traffic`).** Hirarki informasi, legenda, dan status *empty/loading/stale* pada grafik trafik dan optik belum memberikan kejelasan instan bagi operator.

## 2. Apa yang Belum Sesuai (Design-to-Code Mismatch)

Bagian ini merinci poin-poin di mana implementasi frontend saat ini menyimpang atau belum sepenuhnya memenuhi standar yang ditetapkan dalam dokumen desain repositori (`DESIGN.md`, `ANALISIS-SIMPLE-MODERN-2026-11-29.md`, dan `AUDIT-REVISI-DESAIN-2026-11-30.md`).

### MISMATCH-01: Arsitektur Komponen `OnuDetail.tsx` Melanggar Prinsip Modularitas Desain

* **Lokasi:** `frontend/src/pages/OnuDetail.tsx` (\~115 KB)

* **Ketidaksesuaian:** Meskipun modal-modal ONU sudah dipisah ke `frontend/src/components/onu/modals/`, file halaman induk `OnuDetail.tsx` masih membengkak hingga lebih dari 115 KB. Seluruh bagian—mulai dari *header status*, *optical card*, *rear panel*, *service/VLAN summary*, *diagnostik*, hingga *riwayat trafik*—bertumpuk dalam satu file.

* **Dampak:**

  * Perubahan kecil pada satu kartu informasi berisiko merusak tata letak bagian lain.

  * Sulit memverifikasi kesesuaian dengan prototipe `design/onu-detail-stitch.html`.

  * Pembaruan state akibat SSE atau polling job memicu evaluasi ulang komponen yang terlalu besar.

### MISMATCH-02: Dua Pola Modal & Backdrop yang Berbeda (`ModalShell.tsx` vs `crud.tsx`)

* **Lokasi:** `frontend/src/components/onu/modals/ModalShell.tsx` (22.9 KB) dan `frontend/src/components/crud.tsx` (16.4 KB)

* **Ketidaksesuaian:** Dokumen desain menuntut bahasa visual yang seragam di seluruh aplikasi (*Simple Modern*). Namun, modal operasional pada halaman ONU menggunakan `ModalShell.tsx` (dengan spesifikasi tersendiri), sementara modal manajemen master data (`SpeedProfile.tsx`, `Splitters.tsx`, `OnuTypes.tsx`, `OltManagement.tsx`) menggunakan abstraksi di dalam `crud.tsx`.

* **Dampak:** Lapisan latar belakang (*backdrop*), efek blur, ukuran border-radius, ketinggian header/footer modal, gaya tombol konfirmasi destruktif, dan perilaku *scroll* di layar kecil tidak identik antara menu Operasional dan menu Pengaturan.

### MISMATCH-03: Fragmentasi Primitif UI (`frontend/src/components/ui/`)

* **Lokasi:** `frontend/src/components/ui/` hanya berisi 6 komponen (`KpiCard.tsx`, `MobileFilterHead.tsx`, `Pagination.tsx`, `Switch.tsx`, `Toast.tsx`, `button.tsx`).

* **Ketidaksesuaian:** Elemen dasar yang sangat krusial bagi aplikasi NMS seperti **Badge/Status Pill** (Online, LOS, Dying Gasp, Admin Down, Signal Warning/Critical), **Card Container**, **Input/Select**, dan **Empty State** belum diekstrak menjadi primitif UI tunggal. Sebaliknya, styling ditulis berulang menggunakan kelas utilitas panjang di `Dashboard.tsx`, `Configured.tsx`, `OltDetail.tsx`, dan `Logs.tsx`.

* **Dampak:** Warna indikator sinyal optik (misalnya batas `-25 dBm` vs `-27 dBm`) dan gaya *badge* status berpotensi berbeda antarhalaman.

### MISMATCH-04: Visualisasi Fisik & Port (`OnuRearPanel.tsx`) vs Data Perangkat Dinamis

* **Lokasi:** `frontend/src/components/onu/OnuRearPanel.tsx` dan `frontend/src/components/onu/icons.tsx`

* **Ketidaksesuaian:** Berdasarkan `ONU-DETAIL-PARITY.md` dan `design/onu-detail-stitch.html`, panel belakang ONU dirancang untuk memberikan representasi visual port LAN/WiFi/PON yang intuitif. Namun, perlu dipastikan bahwa jumlah port dan status aktif/nonaktif pada `OnuRearPanel.tsx` benar-benar beradaptasi secara dinamis dengan profil `OnuType` dan data `onu_port_configs`, bukan sekadar tata letak statis yang membingungkan operator ketika tipe ONU berbeda (misal: 1GE vs 4GE+WiFi).

### MISMATCH-05: Cakupan Pengujian Visual/Layout Belum Menyeluruh

* **Lokasi:** `frontend/tests/*.layout.mjs` (hanya mencakup `graph-data`, `onu-detail`, dan `onu-modals`).

* **Ketidaksesuaian:** Halaman dengan kepadatan interaksi tertinggi—seperti `Dashboard.tsx`, `Configured.tsx`, `AuthorizeOnu.tsx`, dan `OltDetail.tsx`—belum memiliki skrip verifikasi tata letak (`.layout.mjs`) untuk mencegah regresi visual pada desktop maupun mobile.

## 3. Mana yang Belum Bagus (Evaluasi Kualitas UI/UX & Ergonomi NOC)

Selain kesesuaian dengan spesifikasi dokumen, berikut adalah aspek desain dan pengalaman pengguna (*User Experience*) yang saat ini masih kurang optimal untuk operasional harian tim NOC/ISP:

### UX-01: Kepadatan Informasi & Pemindaian Cepat pada Tabel ONU (`Configured.tsx`)

* **Kondisi Saat Ini:** Halaman `Configured.tsx` (26 KB) memuat banyak kolom teknis (Serial Number, Nama Pelanggan, OLT/PON/ID, Status, Rx/Tx Power, VLAN, Speed Profile, Zone/Splitter).

* **Mengapa Belum Bagus:**

  * Dalam situasi gangguan massal (misal: kabel distribusi putus / *LOS* satu PON), operator NOC membutuhkan **pemindaian visual instan** tanpa harus membaca teks satu per satu.

  * Angka redaman optik (`dBm`) yang tidak menggunakan *tabular numbers* (`font-variant-numeric: tabular-nums`) membuat kolom angka tampak tidak sejajar secara vertikal.

  * Identitas teknis (SN / `gpon-onu_1/2/3:4`) dan identitas bisnis (Nama Pelanggan / PPPoE) belum memiliki hirarki tipografi yang cukup kontras untuk dibedakan dalam sekejap.

### UX-02: Alur Otorisasi ONU (`AuthorizeOnu.tsx`) Masih Terasa Berat

* **Kondisi Saat Ini:** `AuthorizeOnu.tsx` (22.2 KB) menangani pemilihan OLT, PON, ONU ID, ONU Type, Preset, VLAN, Speed Profile, hingga Splitter/Zone.

* **Mengapa Belum Bagus:**

  * Terlalu banyak input yang tampil sejajar tanpa pengelompokan progresif (*progressive disclosure*) antara **Parameter Wajib Teknis** (OLT, PON, ONU Type, VLAN, Speed) dan **Metadata Administratif/Topologi** (Nama, Deskripsi, Zone, Splitter, Port Splitter).

  * Ketika operator memilih `ONU Preset`, umpan balik visual mengenai field mana saja yang terisi otomatis dan mana yang masih kosong kurang menonjol.

### UX-03: Umpan Balik Status Sinkronisasi & Job Perangkat (`OltSyncProgress.tsx` & `Toast.tsx`)

* **Kondisi Saat Ini:** Operasi OLT/ONU berjalan secara asinkron melalui worker queue dan dipantau via SSE.

* **Mengapa Belum Bagus:**

  * Ketika terjadi kegagalan perintah CLI atau status *degraded* (SNMP hidup tetapi CLI gagal), pesan error dari backend sering kali bersifat teknis mentah. UI perlu menyajikan **ringkasan status yang dapat ditindaklanjuti** (*actionable error state*) dengan pemisahan jelas antara *error validasi input*, *timeout koneksi OLT*, dan *error sintaks perangkat*.

  * Indikator progres sinkronisasi (`OltSyncProgress.tsx`) perlu menampilkan tahap aktif dan estimasi/waktu berjalan secara lebih tenang tanpa memicu kedipan (*flicker*) pada layout di bawahnya.

### UX-04: Hirarki Visual pada Halaman Detail OLT (`OltDetail.tsx`)

* **Kondisi Saat Ini:** `OltDetail.tsx` (38.8 KB) menggabungkan informasi sistem OLT, kesehatan board/suhu, daftar port PON, uplink ports, dan VLAN.

* **Mengapa Belum Bagus:**

  * Informasi kesehatan kritis (suhu tinggi, port uplink down, atau jalur CLI terputus) berisiko tenggelam di antara tabel daftar interface yang panjang.

  * Diperlukan ringkasan kesehatan di bagian atas (*Health Strip / Summary Bar*) yang langsung menyoroti anomali sebelum operator menggulir ke tabel detail.

### UX-05: Konsistensi Filter & Kontrol Mobile (`MobileFilterHead.tsx` & `Splitters.tsx`)

* **Kondisi Saat Ini:** `Splitters.tsx` memiliki ukuran sangat besar (30.5 KB), menandakan kompleksitas pengelolaan data topologi dan port splitter di satu layar.

* **Mengapa Belum Bagus:**

  * Pada perangkat mobile (teknisi lapangan yang mengecek ODP/Splitter), tabel lebar dan form modal yang panjang membutuhkan terlalu banyak geseran horizontal (*horizontal scroll*) dan vertikal.

  * Tombol aksi primer dan filter pencarian di header halaman belum selalu menempel (*sticky*) secara ergonomis saat daftar data panjang digulir.

### UX-06: Kontras, Keterbacaan Mode Gelap/Terang (`theme.ts` & `index.css`)

* **Kondisi Saat Ini:** Aplikasi mendukung pengaturan tema (`frontend/src/lib/theme.ts`) dan styling terpusat di `frontend/src/styles/index.css` (21.3 KB).

* **Mengapa Belum Bagus:**

  * Pada aplikasi pemantauan jaringan (NOC) yang sering dibuka dalam waktu lama, warna latar belakang kartu (*surface*), garis pembatas (*border*), dan teks sekunder pada mode gelap maupun terang harus memiliki rasio kontras yang konsisten.

  * Warna semantik (Hijau untuk Online/Optik Baik, Kuning/Oranye untuk Warning Redaman, Merah untuk LOS/Offline) perlu distandardisasi pada satu daftar CSS variables agar tidak terlihat terlalu menyilaukan (*neon*) di mode gelap atau terlalu pucat di mode terang.

## 4. Pembaruan Desain Khusus: Top Bar & Backdrop Modal (Override Aturan Lama)

Bagian ini secara eksplisit **mengabaikan aturan lama** pada dokumen desain sebelumnya dan menetapkan standar baru yang modern, simpel, bersih, serta seragam di seluruh aplikasi.

### 4.1. Desain Top Bar Baru (Modern, Simpel, & Selaras)

**Lokasi Target:** `frontend/src/components/Layout.tsx` dan `frontend/src/styles/index.css`

* **Filosofi & Struktur Visual:**

  * **Sticky Glassmorphism Halus:** Tinggi tetap (`h-14` / `56px` di desktop dan mobile), menempel di bagian atas (`sticky top-0 z-30`) dengan latar belakang semi-transparan (`bg-background/80 backdrop-blur-md`) serta garis batas bawah tipis (`border-b border-border/60`) yang selaras antara *Light Mode* dan *Dark Mode*.

  * **Tata Letak 3 Zona yang Bersih:**

    1. **Zona Kiri (Konteks Halaman):** Tombol *hamburger/sidebar toggle* (mobile/tablet), diikuti oleh *Breadcrumb* ringkas atau Judul Halaman aktif dengan tipografi tegas (`text-base font-semibold tracking-tight`). Hindari penumpukan sub-judul panjang di Top Bar.

    2. **Zona Tengah / Kanan-Tengah (Akses Cepat):** Pemicu *Quick Search* ringan (misal mencari SN / Nama Pelanggan secara cepat dengan shortcut `Ctrl+K` / `/`) yang tampil ringkas tanpa mendominasi lebar header.

    3. **Zona Kanan (Utilitas Global Terpadu):** Indikator status koneksi/SSE yang tenang (titik indikator kecil dengan tooltip), tombol *Theme Switcher* (Light/Dark) berbentuk ikon minimalis, dan menu profil/role pengguna yang ringkas.

* **Aturan Konsistensi:**

  * Tidak ada tombol aksi berat (*primary CTA* halaman) yang berjejal di dalam Top Bar global; aksi spesifik halaman diletakkan di area *Page Header* di bawah Top Bar agar hirarki visual tetap bersih dan tidak sesak di layar mobile.

### 4.2. Desain Backdrop Modal Baru (Modern & Seragam di Semua Tempat)

**Lokasi Target:** `frontend/src/components/onu/modals/ModalShell.tsx`, `frontend/src/components/crud.tsx`, dan `frontend/src/styles/index.css`

* **Filosofi & Struktur Visual:**

  * **Single Unified Backdrop:** Mengganti seluruh variasi overlay lama dengan satu kelas/token backdrop standar yang digunakan oleh **semua** modal (modal aksi ONU, modal konfirmasi destruktif, maupun modal CRUD master data).

  * **Efek Kedalaman Modern (*Elevated Frosted Overlay*):**

    * Menggunakan lapisan gelap lembut berpadu *backdrop blur* halus: `bg-slate-950/55 dark:bg-slate-950/75 backdrop-blur-sm` dengan transisi *fade* cepat (`duration-150 ease-out`).

    * Memberikan kontras yang cukup untuk memisahkan modal dari tabel padat data di belakangnya tanpa membuat layar terasa terlalu gelap atau pekat.

  * **Kontainer Modal yang Selaras:**

    * Sudut membulat modern (`rounded-xl`), garis tepi halus (`border border-border/80`), dan bayangan lembut bertingkat (`shadow-2xl`).

    * Header dan footer modal memiliki ketinggian dan padding baku (`px-5 py-4`), judul yang jelas, tombol tutup (`X`) dengan area klik nyaman (`36x36px`), serta tombol aksi primer di kanan bawah.

    * **Perilaku Responsif:** Pada viewport mobile (`< 640px`), modal otomatis beradaptasi secara rapi (*centered card* dengan margin aman `mx-4` atau *bottom-sheet* modern yang mulus) dengan area konten internal yang dapat di-scroll (`max-h-[85dvh] overflow-y-auto`) tanpa menggeser backdrop di belakangnya.

## 5. Rekomendasi Perbaikan Desain & Refactoring Frontend

Untuk menyelaraskan implementasi dengan dokumen desain dan meningkatkan kualitas UX tanpa merombak arsitektur React yang sudah ada, disarankan langkah-langkah berikut:

### Tahap 1 — Standardisasi Top Bar, Backdrop Modal, & Design System Primitives (Prioritas Tinggi)

1. **Implementasi Top Bar Baru di `Layout.tsx`:**

   * Terapkan desain Top Bar *sticky* `56px` dengan *backdrop-blur*, hirarki 3 zona yang bersih, dan pemisahan tegas antara navigasi global dengan tombol aksi spesifik halaman.

2. **Satukan Infrastruktur Modal & Backdrop:**

   * Jadikan `ModalShell.tsx` sebagai satu-satunya fondasi modal untuk seluruh aplikasi (termasuk seluruh dialog di `crud.tsx`) dengan standar **Unified Frosted Backdrop** (`backdrop-blur-sm`), animasi transisi mulus, dukungan tombol `Esc`, *focus trap*, dan perilaku responsif mobile yang seragam.

3. **Buat Komponen Primitif Terpusat di `frontend/src/components/ui/`:**

   * `StatusBadge.tsx`: Satu komponen baku untuk status ONU (`Online`, `LOS`, `Dying Gasp`, `Power Off`, `Admin Down`) dan status kesehatan OLT (`Healthy`, `Degraded`, `Offline`).

   * `OpticalBadge.tsx`: Komponen khusus untuk menampilkan nilai Rx/Tx `dBm` dengan ambang batas warna terpusat dan `tabular-nums`.

   * `Card.tsx` & `SectionHeader.tsx`: Menyeragamkan padding, border, dan hirarki judul kartu di seluruh halaman.

   * `EmptyState.tsx` & `ErrorBanner.tsx`: Menampilkan status kosong dan pesan gagal yang informatif serta konsisten.

### Tahap 2 — Dekomposisi Halaman Besar (Maintainability & Performa)

1. **Pecah `OnuDetail.tsx` (115 KB) menjadi sub-komponen terfokus di `frontend/src/components/onu/detail/`:**

   * `OnuHeaderCard.tsx` (identitas, status utama, tombol aksi cepat)

   * `OnuOpticalCard.tsx` (sinyal Rx/Tx, histori singkat, indikator kualitas)

   * `OnuHardwareCard.tsx` (integrasi `OnuRearPanel.tsx`, status port ETH/WiFi)

   * `OnuServiceCard.tsx` (WAN IP, VLAN, Speed Profile)

   * `OnuDiagnosticsPanel.tsx` (hasil diagnostik & running config)

2. **Pecah `OltDetail.tsx` (38.8 KB) dan `Splitters.tsx` (30.5 KB):**

   * Ekstrak tabel port PON, uplink, dan manajemen port splitter menjadi komponen terpisah agar lebih mudah diuji.

### Tahap 3 — Penyempurnaan Ergonomi Alur Kerja NOC

1. **Optimasi `Configured.tsx` & `Dashboard.tsx`:**

   * Terapkan `tabular-nums` pada seluruh kolom angka (dBm, jarak ONU, trafik Mbps, jumlah ONU).

   * Tambahkan *quick-filter pills* di atas tabel (misal: `Semua`, `Online`, `LOS`, `Redaman Tinggi > -25 dBm`) agar operator dapat menyaring gangguan dalam 1 klik.

2. **Penyederhanaan Form `AuthorizeOnu.tsx`:**

   * Bagi form menjadi 2 bagian visual yang jelas: **1. Konfigurasi Jaringan & Layanan** dan **2. Lokasi & Identitas Pelanggan**, disertai ringkasan (*summary preview*) sebelum tombol *Authorize* ditekan.

3. **Perluas Pengujian Tata Letak (`frontend/tests/`):**

   * Tambahkan `.layout.mjs` untuk `Dashboard`, `Configured`, `AuthorizeOnu`, dan `OltDetail` pada viewport desktop (`1440x900`) dan mobile (`390x844`) untuk memastikan Top Bar, Backdrop Modal, serta tabel responsif bebas dari *horizontal overflow* atau elemen terpotong.