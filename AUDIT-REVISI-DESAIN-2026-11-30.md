================================================================================

AUDIT & INSTRUKSI REVISI DESAIN UI/UX NEXFIBER (READY FOR MUSE AI)

================================================================================

Target Keputusan:

- Dark Mode penuh (Light + Dark token ganda berbasis brand fiber #0F5C4A)

- Top Bar 64px (proporsional desktop & mobile, tanpa pill status berlebihan)

- Header tabel HURUF BESAR (uppercase tracking-wider) & aturan Antislop Table

- Radius kartu KPI/panel 16px (rounded-2xl); TableCard 8px-12px; Modal/Sheet 16px

- Densitas lapang hanya pada baris KPI (padding 20/24px, angka 30px); tabel tetap padat (48px)

- Cakupan: Seluruh aplikasi sekaligus (Dashboard, Daftar, Detail, Modal, Settings)



================================================================================

1. FONDASI GLOBAL, TIPOGRAFI & DARK MODE TOKEN

   File: frontend/index.html & frontend/src/styles/index.css

================================================================================

[Kondisi & Masalah Saat Ini]

- Token CSS di index.css masih berorientasi tema terang dan belum memiliki pemetaan lengkap untuk mode gelap dengan aksen fiber (#0F5C4A).

- Angka metrik (dBm, persentase CPU/RAM, suhu, serial number, IP) belum seragam menggunakan font monospace dengan tabular-nums sehingga kolom angka bisa bergeser saat refresh.



[Revisi Wajib]

1. Muat Google Fonts di frontend/index.html:

   - Poppins (500, 600, 700) untuk heading & judul halaman.

   - Montserrat (400, 500, 600, 700) untuk body text, label, & navigasi.

   - JetBrains Mono (400, 500, 600, 700) untuk seluruh angka teknis.

2. Buat utility class `.font-mono-num` di index.css:

   `font-family: 'JetBrains Mono', monospace; font-variant-numeric: tabular-nums;`

3. Definisikan dual token `:root` (Light Mode) dan `[data-theme="dark"]` (atau `.dark`):

   - Light Mode:

     --bg-canvas: #f6f8f7; --bg-surface: #ffffff; --bg-subtle: #eff3f1;

     --border-subtle: #dfe6e2; --border-strong: #c8d3cd;

     --text-primary: #10211b; --text-secondary: #485b54; --text-muted: #70837c;

     --brand-primary: #0F5C4A; --brand-hover: #0b4739; --brand-soft: #e6f2ef; --brand-text: #0F5C4A;

   - Dark Mode:

     --bg-canvas: #0b1210; --bg-surface: #111b18; --bg-subtle: #182622;

     --border-subtle: #22332e; --border-strong: #2e453e;

     --text-primary: #edf4f1; --text-secondary: #a7bab3; --text-muted: #728880;

     --brand-primary: #10b981; --brand-hover: #34d399; --brand-soft: rgba(16, 185, 129, 0.14); --brand-text: #34d399;

   - Warna Semantik Sinyal (harus terbaca jelas di Light & Dark Mode):

     Good (#10b981), Fair (#06b6d4 / #22d3ee), Weak (#f59e0b / #fbbf24), Critical (#f97316 / #fb923c), LOS (#ef4444 / #f87171).

4. Pastikan elemen `<input>`, `<select>`, `<textarea>`, dan scrollbar mengikuti token surface & border di mode gelap (jangan ada kotak putih mencolok di dalam dark mode).



================================================================================

2. LAYOUT SHELL, TOP BAR 64PX & SIDEBAR

   File: frontend/src/components/Layout.tsx & frontend/src/components/OltSyncProgress.tsx

================================================================================

[Kondisi & Masalah Saat Ini]

- Top bar sebelumnya 48px dan perlu dinaikkan ke 64px sesuai revisi D5.

- Perlu penyeimbangan konten di top bar 64px agar tidak terlihat kosong namun tetap bebas dari pill status berulang.



[Revisi Wajib]

1. Ubah tinggi top bar (desktop header & mobile header) menjadi `h-16` (64px) dengan `border-b border-[var(--border-subtle)] bg-[var(--bg-surface)]`.

2. Manfaatkan ruang 64px secara fungsional:

   - Kiri: Breadcrumb mikro atau konteks section di atas judul halaman (font-heading 15-16px bold).

   - Kanan: Tombol toggle Light/Dark Mode (ikon Sun/Moon dengan transisi halus) + profil user/role. Jangan tambahkan pill status "Sistem Normal" karena status sudah ada di Dashboard.

3. Perbarui Sidebar & Mobile Drawer agar memakai token surface/border baru, dengan active menu state menggunakan `--brand-soft` dan aksen kiri/teks `--brand-text`.

4. Sesuaikan banner `OltSyncProgress.tsx` agar memakai permukaan `--bg-surface` dan progress bar `--brand-primary` yang kontras di dark mode.



================================================================================

3. KOMPONEN DATA TABLE, FILTER & PAGINATION (ANTISLOP STANDARD)

   File: frontend/src/components/data.tsx, crud.tsx, Pagination.tsx, MobileFilterHead.tsx

================================================================================

[Kondisi & Masalah Saat Ini]

- Header tabel masih sentence-case dan sebagian tabel perlu pemisahan wrapper luar-dalam agar sudut melengkung tidak terpotong saat scroll horizontal.



[Revisi Wajib]

1. Terapkan struktur 2-lapis wajib di `data.tsx` dan `crud.tsx`:

   - Wrapper luar: `w-full rounded-xl overflow-hidden border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-sm`

   - Wrapper dalam: `overflow-x-auto`

2. Header tabel (`<thead>`):

   - Wajib HURUF BESAR: `text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)] bg-[var(--bg-subtle)]`.

3. Baris tabel (`<tbody>`):

   - Hapus seluruh garis vertikal dan zebra striping.

   - Gunakan `divide-y divide-[var(--border-subtle)]`, tinggi baris padat `h-[48px]`, dan hover halus `hover:bg-[var(--brand-soft)]/40 transition-colors`.

4. Perataan Kolom:

   - Teks/Nama/Zona: `text-left`

   - Angka/ONU/CPU/RAM/Suhu/IP/dBm/Timestamp: `text-right font-mono-num`

   - Status badge & Tombol aksi: `text-center` atau `text-right` konsisten.

5. Perbarui `Pagination.tsx` dan `MobileFilterHead.tsx` agar tombol aktif memakai `#0F5C4A` (`--brand-primary`) dengan teks putih.



================================================================================

4. POP-UP, MODAL, DRAWER & TOAST

   File: frontend/src/components/onu/modals/ModalShell.tsx & seluruh file di modals/*.tsx, Toast.tsx

================================================================================

[Kondisi & Masalah Saat Ini]

- Modal sudah memakai sudut 16px, namun perlu dipastikan backdrop, header modal, form input, dan tombol destruktif (Reboot/Reset/Delete ONU) selaras dengan Dark Mode.



[Revisi Wajib]

1. `ModalShell.tsx`:

   - Gunakan backdrop `bg-black/60 backdrop-blur-xs`.

   - Kontainer modal: `rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-2xl`.

   - Header modal: padding `px-6 py-4 border-b border-[var(--border-subtle)]`, judul memakai font `Poppins` semibold, tombol tutup `X` di kanan atas.

   - Footer modal: `px-6 py-4 bg-[var(--bg-subtle)]/60 border-t border-[var(--border-subtle)] flex justify-end gap-2.5`.

2. Seluruh sub-modal (`OnuModeModal`, `EthPortModal`, `WifiPortModal`, `LocationModal`, `ServiceModals`, `MoveModal`, `AttachedVlansModal`, `BasicModals`, `OnuActionModals`):

   - Pastikan label form jelas, input/select memakai `bg-[var(--bg-subtle)] border-[var(--border-subtle)] text-[var(--text-primary)]`, dan nilai teknis (VLAN ID, MAC, SN, RX/TX power) memakai `.font-mono-num`.

3. `ConfirmActionModal.tsx`:

   - Beri ikon peringatan dalam container bulat lembut (merah untuk Delete/Factory Reset, amber untuk Reboot) agar operator tidak salah klik.

4. `Toast.tsx`:

   - Gunakan floating card `rounded-xl border border-[var(--border-strong)] bg-[var(--bg-surface)]` dengan indikator aksen status di sisi kiri.



================================================================================

5. REVISI PER HALAMAN (PAGES)

================================================================================



A. DASHBOARD (frontend/src/pages/Dashboard.tsx)

   - Header halaman: Judul "Dashboard" (`Poppins` bold) di kiri; metadata `Diperbarui HH:MM · Poll OLT terakhir HH:MM` (`.font-mono-num`) + tombol `Refresh` (`#0F5C4A`) di kanan.

   - Baris 4 Kartu KPI (`grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-4`):

     * Radius `rounded-2xl` (16px), padding lapang `p-5` (20px), angka utama `text-[30px] leading-none font-bold font-mono-num`.

     * Kartu 1 (OLT Aktif): Angka + subteks hijau `X terhubung` dengan dot live pulse.

     * Kartu 2 (ONU Online): Angka + subteks `dari Y` + persentase + progress bar tipis di bawah.

     * Kartu 3 (ONU Tidak Online): Angka + 2 pill badge sejajar (`LOS` merah lembut & `DG` amber lembut).

     * Kartu 4 (Unconfigured): Angka + status antrean (aksen peringatan hanya jika > 0).

   - Kartu Kualitas Sinyal (`rounded-2xl p-5`):

     * Header `Kualitas sinyal` + pill `dari Y ONU`.

     * Stacked horizontal bar setinggi `12px` (`rounded-full overflow-hidden`) yang membagi proporsi Critical, Weak, Fair, Good, LOS.

     * Grid 5 kartu kecil (`Critical`, `Weak`, `Fair`, `Good`, `LOS`) dengan dot warna semantik & angka `.font-mono-num` besar yang dapat diklik untuk membuka daftar ONU terfilter.

   - Grid Bawah (Tabel OLT & Aktivitas Terbaru):

     * Tabel `OLT`: Kolom `OLT`, `STATUS` (badge online), `ONU`, `CPU %`, `RAM %`, `SUHU °C` (rata kanan `.font-mono-num`).

     * Panel `Aktivitas terbaru`: Header dengan tautan `Lihat semua` + list log ringkas dengan timestamp `.font-mono-num`.



B. DAFTAR ONU TERKONFIGURASI & UNCONFIGURED

   File: frontend/src/pages/Configured.tsx, Unconfigured.tsx, AuthorizeOnu.tsx

   - `Configured.tsx`:

     * Filter bar terstruktur dalam panel `rounded-2xl p-4 border` (search SN/Nama, filter OLT, PON port, status Online/LOS/DG, kualitas sinyal).

     * Tabel Antislop dengan header HURUF BESAR, kolom RX Power (`dBm`) memakai warna semantik sinyal + `.font-mono-num`, dan tombol aksi cepat per baris.

   - `Unconfigured.tsx` & `AuthorizeOnu.tsx`:

     * Tampilkan Serial Number, PON Port, dan Vendor/Model dalam `.font-mono-num` agar mudah dibaca teknisi.

     * Tombol aksi `Authorize` menonjol dengan warna brand `#0F5C4A`.

     * Pada `AuthorizeOnu.tsx`, susun form provisioning menjadi section card `rounded-2xl p-6` yang rapi (Identitas ONU, Lokasi/Zone/Splitter, Profil Kecepatan & VLAN).



C. DETAIL OLT & DETAIL ONU

   File: frontend/src/pages/OltDetail.tsx, OnuDetail.tsx, OnuRearPanel.tsx

   - `OltDetail.tsx`:

     * Header informasi perangkat OLT (IP, Uptime, Firmware, Suhu, CPU/RAM) dalam kartu `rounded-2xl p-5` dengan metrik `.font-mono-num`.

     * Tab & tabel Port GPON / Uplink memakai header HURUF BESAR dan baris padat `48px`.

   - `OnuDetail.tsx` & `OnuRearPanel.tsx`:

     * Ringkasan status optik (RX ONU, TX ONU, OLT RX, Suhu, Voltase, Jarak kabel) dalam grid kartu metrik `rounded-2xl` yang kontras di Dark Mode.

     * Grafik trafik (`onu_traffic`) pastikan gridline, axis label, dan tooltip terbaca jelas pada latar gelap (`--bg-surface`).

     * `OnuRearPanel.tsx`: Visual port fisik LAN/WAN/Wi-Fi harus memiliki indikator warna port aktif/nonaktif yang tajam di kedua tema.



D. ACTIVITY LOGS & AUTH

   File: frontend/src/pages/Logs.tsx, Login.tsx, Setup.tsx, Lainnya.tsx

   - `Logs.tsx`: Filter kategori log + tabel Antislop dengan timestamp `.font-mono-num` rata kanan dan badge tipe aksi yang konsisten.

   - `Login.tsx` & `Setup.tsx`: Kartu tengah `rounded-2xl p-6 sm:p-8 border shadow-lg` di atas canvas `--bg-canvas` dengan identitas brand fiber `#0F5C4A` dan dukungan dark mode.



E. HALAMAN PENGATURAN (SETTINGS)

   File: frontend/src/pages/settings/OltManagement.tsx, OnuTypes.tsx, SpeedProfile.tsx, Splitters.tsx, UserManagement.tsx, GraphData.tsx

   - Seragamkan seluruh halaman settings agar memakai pola layout identik:

     1. Header section dengan judul (`Poppins`), deskripsi singkat, dan tombol utama `+ Tambah ...` berwarna `#0F5C4A`.

     2. Seluruh daftar data menggunakan komponen tabel Antislop (header HURUF BESAR, baris `48px`, angka bandwidth/rasio splitter/VLAN rata kanan `.font-mono-num`).

     3. Seluruh form tambah/edit menggunakan modal `rounded-2xl` yang seragam dengan `ModalShell.tsx`.



================================================================================

6. CHECKLIST VERIFIKASI QA (LIGHT & DARK MODE)

================================================================================

[ ] Tidak ada teks gelap di atas latar gelap atau teks terang di atas latar terang pada kedua mode.

[ ] Tinggi top bar tepat 64px di desktop & mobile tanpa pill status berlebih.

[ ] Semua header tabel di seluruh halaman sudah HURUF BESAR (`uppercase tracking-wider`).

[ ] Kartu KPI & panel utama memakai radius 16px (`rounded-2xl`), padding KPI 20/24px, angka KPI 30px `.font-mono-num`.

[ ] Tabel tetap padat (`48px` per baris), tanpa garis vertikal, tanpa zebra striping, dan tidak terpotong di layar mobile.
