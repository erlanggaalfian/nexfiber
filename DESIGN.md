# DESIGN.md: Nexfiber

Dokumen arah desain dan tata letak layar. Pasangan `PRD-FINAL.md` (v4): PRD menentukan **apa** isi tiap halaman (§3.3–§3.7), dokumen ini menentukan **bagaimana tampilannya**. Bila bertentangan soal tampilan, dokumen ini yang menang; soal fitur/hak akses, PRD yang menang. `antislop.md` dipakai sebagai filter di atas keduanya.

Selera pemilik produk (wajib diikuti):
- **Simpel, padat, modern.** Satu layar menjawab satu pekerjaan.
- **Tanpa teks penjelas panjang.** Label pendek; keterangan hanya bila mencegah salah aksi, maksimal satu baris.
- **Tanpa popup bantuan / tooltip "?"** di samping label.
- **Tanpa garis pemisah berlebih.** Pemisahan memakai jarak dan latar; garis hanya di tabel dan tepi panel.
- **Tanpa penomoran berulang** (tidak ada "1. … 2. …" di judul section, langkah, atau kartu).
- Tata letak dikerjakan **persis** seperti wireframe §11–§12; elemen yang sejajar di wireframe harus sejajar di build.

## 1. Identitas

- **Produk**: konsol operasional manajemen OLT/ONU untuk tim NOC ISP fiber (GPON).
- **Pengguna**: Superadmin, Admin (pemilik OLT), User (operator & teknisi lapangan). Internal, bukan publik.
- **Pekerjaan layar**: menemukan ONU/OLT yang bermasalah, membaca angka sinyal, dan mengambil satu tindakan (otorisasi, reboot, ubah speed/VLAN).
- **Karakter**: panel instrumen, bukan brosur. Padat, tenang, terbaca saat mata lelah jam 3 pagi.
- **Motif identitas**: *signal bar*: balok horizontal 3 segmen setinggi 4px yang memetakan Rx power ke bucket (Good / Fair / Weak / Critical / LOS, sama dengan PRD §3.4.2). Dipakai konsisten di tabel, kartu detail, dan ringkasan OLT. Kartu Level Sinyal Rx di Detail ONU memakai segmen yang sama di bawah angka, bukan hanya badge kata. Alasan: satu bahasa visual untuk satu-satunya angka yang paling sering dibaca operator, dan ia membawa informasi (bukan dekorasi garis warna).
- **Bahasa antarmuka**: Indonesia; nama teknis (ONU, VLAN, PON, SSID, OLT) tetap seperti di CLI. Tombol tutup form = Batal, dialog baca-saja = Tutup.

## 2. Dial

`Dial: ENERGY 1 / RHYTHM 1 / MOTION 2`

- **ENERGY 1**: alasan: aplikasi kerja harian; sapaan visual mengambil perhatian yang seharusnya milik data alarm.
- **RHYTHM 1**: alasan: operator memindai layar yang sama ratusan kali per shift; posisi elemen yang stabil mempercepat muscle memory. Variasi komposisi diizinkan hanya antar jenis layar (dashboard vs tabel vs detail), bukan antar section di dalam satu layar.
- **MOTION 2**: hover/focus/transisi state (seperti sebelumnya) **plus** entrance animation bertujuan (fade+rise saat halaman/kartu/baris pertama muncul, stagger antar kartu) dan depth 3D ringan di kartu/panel saat hover (lift halus, bukan skeuomorphism). Tidak ada gerak abadi/looping (tanpa pulse, tanpa parallax scroll, tanpa particle) — motion selalu berakhir, maksimal sekali per kemunculan elemen. Alasan upgrade dari MOTION 1: entrance/stagger yang pendek (≤500ms, sekali saja) membantu mata menangkap struktur baru tanpa menyerupai alarm; depth hover memberi afforadance "ini bisa diklik" tanpa menambah elemen dekoratif. Lihat §2.1 untuk token presisi. Spesifikasi lengkap di `animation-principles`/`web-design` skill, diterapkan dengan filter antislop (tidak ada animasi tanpa tujuan).

Karakter datang dari tipografi, densitas, motif signal bar, **dan sekarang juga dari depth/motion terkontrol** — bukan dari energi warna atau gerak dekoratif.

### 2.1 Token motion

| Token | Durasi | Easing | Pakai |
|---|---|---|---|
| `motion-micro` | 100ms | `ease-out` | Toggle, checkbox, badge status berubah |
| `motion-hover` | 150ms | `ease-out` | Hover tombol/baris/kartu, depth lift |
| `motion-fade` | 200ms | `ease-out` masuk / `ease-in` keluar | Toast, dropdown, tooltip |
| `motion-panel` | 250ms | `ease-out` masuk / `ease-in` keluar | Drawer, modal, popover |
| `motion-entrance` | 300ms | `ease-out` | Fade+rise 8px saat kartu/section pertama tampil |
| `motion-stagger` | 40–60ms delay/item, maks 5 item | `ease-out` | Urutan kartu ringkasan Dashboard, baris tabel pertama kali termuat |

**Identitas gerak (2026-11-29): arketipe Corporate.** Diambil dari motion-design
skill (LottieFiles): tenang, tegas, tanpa lompatan. Definisi kanonik arketipe:
durasi 200–400ms, easing cubic-bezier(0.2, 0, 0, 1), overshoot 0–3%. Token di
atas adalah perwujudan arketipe ini di Nexfiber — nilainya dipertahankan apa adanya,
hanya diberi nama dan dikunci:
- **Easing tanda tangan: `ease-out`.** Satu kurva untuk semua token.
  Penyimpangan tercatat: kurva kanonik Corporate adalah cubic-bezier(0.2, 0, 0, 1),
  sedangkan `ease-out` Tailwind adalah cubic-bezier(0, 0, 0.2, 1). Keduanya satu
  keluarga (deselerasi: masuk cepat, berhenti halus) dan seluruh kode sudah memakai
  `ease-out`; tidak ada kurva kedua yang diperkenalkan. DESIGN.md menang atas skill.
- **Palet durasi: 3 langkah — 100 / 200 / 300ms** (micro / fade / entrance).
  Nilai 150ms (`motion-hover`) dan 250ms (`motion-panel`) adalah titik tengah yang
  sudah ada di tabel, bukan langkah keempat. Durasi 100/150ms untuk umpan balik
  mikro tetap di dalam tabel durasi skill yang sama (micro-feedback 80–180ms);
  rentang 200–400ms arketipe berlaku untuk perpindahan panel/dialog.
- **Pola entrance: fade + rise 8px** (`motion-entrance` 300ms, stagger 40–60ms
  maks 5 item, total sekuens ≤500ms).
- **Overshoot 0%.** Tidak ada bounce/overshoot di mana pun; umpan tekan hanya
  mengecil (scale 0.98–0.99), tidak pernah membesar melewati 1.
- **Penyimpangan dari skill yang dicatat (DESIGN.md menang):** tabel durasi
  motion-design menyarankan dialog/modal 300–400ms — Nexfiber memakai 200–250ms
  untuk dialog tengah (konsol kerja harus terasa lebih cepat); skill
  micro-interaction menyarankan toast 350ms dan bottom-sheet 350ms — Nexfiber
  memakai 200ms (toast, `motion-fade`) dan 250ms (sheet, `motion-panel`).

Aturan: total durasi satu sekuens stagger tidak boleh lebih dari 500ms. Semua token di atas wajib respect `prefers-reduced-motion: reduce` (durasi jadi ~0, tanpa translate). Properti yang dianimasikan dibatasi `opacity`, `transform` (translate/scale) — tidak pernah `width`/`height`/`top`/`left` (hindari layout thrash). Pengecualian yang disengaja: umpan tekan tombol/kartu yang bisa diklik memakai scale 0.98–0.99 selama 150ms, dan bar data (signal/usage) menganimasikan perubahan warna/lebar selama 300ms supaya perubahan data tidak melompat — keduanya tetap berakhir, tanpa animasi looping. Tahap 2 (2026-10-28): transisi warna latar 150ms juga diizinkan untuk baris tabel dan kartu yang berubah warna saat hover, diatur satu kali secara global di CSS (bukan per halaman) supaya semua tabel terasa sama; permukaan bersama (`Panel`, kartu auth, grup Lainnya) memakai entrance yang sama dengan `TableCard` dan halaman lain. Dialog tengah: fade + naik 8px dari titik tengahnya, 200–250ms; overlay ikut fade saat tutup. Stagger tidak boleh bersarang (Dashboard: stagger hanya di dalam strip/baris sinyal, bukan di parent + di dalamnya).

## 3. Palet

Dua warna inti + satu aksen + netral. Netral tidak dihitung sebagai warna inti (R-29).

### Netral (light, default)

Tiga lapis (Tahap 1, arah framed-sheet): primitive (nilai mentah di `:root`,
mis. `--ground`) → semantic (peran, mis. `--bg-app: var(--ground)`) →
component (utility Tailwind, mis. `bg-app`). Nama semantic lama
dipertahankan supaya komponen tidak berubah; yang berubah nilainya.

| Token | Hex | Pakai |
|---|---|---|
| `--bg-app` (ground) | `#F8FAFC` | Latar aplikasi. Slate 50, netral dingin (Precision Utility 2026-12-01, §15.8; dulu tinted fiber `#f6f8f7`). |
| `--bg-surface` | `#ffffff` | Tabel, panel, kartu, lembar. Alasan: kontras terhadap ground memberi kedalaman tanpa shadow. |
| `--bg-sunken` (raised) | `#F1F5F9` | Badan modal, baris zebra opsional, kode blok. Satu langkah di bawah putih, Slate 100. |
| `--border` | `#E2E8F0` | Garis tabel dan panel. Hairline Slate 200. |
| `--rule` | `#E2E8F0` | Pemisah yang lebih tipis dari border kartu (mis. pemisah antar-baris daftar). Sama dengan `--border-subtle` sejak audit 2026-11-30. |
| `--border-strong` | `#75867c` | Pemisah struktural, batas input. Kontras 3.85:1 di putih, 3.61:1 di canvas — lolos 3:1 WCAG 1.4.11 (diperbaiki Tahap 3F 2026-11-30 dari `#c8d3cd` 1.54:1, lihat §15.5; dark 3.37:1). |
| `--text` | `#0F172A` | Teks utama. Kontras 17.85:1 di `--bg-surface` (Slate 900). |
| `--text-muted` | `#64748B` | Label, satuan, metadata. Kontras 4.76:1 di `--bg-surface`, 4.55:1 di `--bg-app` — lolos AA 4.5:1 (Precision Utility 2026-12-01, §15.8; dulu `#5f7168` 5.19:1/4.86:1). |
| `--text-faint` | `#7A8288` | Placeholder saja, tidak pernah untuk data. Kontras 3.91:1 di `--bg-surface` (dulu `#6e7275`; dibuat lebih terang dari muted baru supaya hierarki muted > faint benar lagi). |

### Seri grafik

| Token | Hex | Pakai |
|---|---|---|
| seri 1 | `--fiber` `#2563EB` | Download, seri utama. |
| seri 2 | `--chart-blue` `#2f70bb` | Seri kedua (5.1:1 di putih). |
| seri 3 | `--text` `#131416` | Seri ketiga. Chart-3 amber arah (`#a86f0c`) DITOLAK: amber adalah warning semantik, bukan data. |

### Inti

| Token | Hex | Pakai |
|---|---|---|
| `--ink` | `#0F172A` | Warna inti 1: teks, ikon, garis. Slate 900, kontras tinggi di atas putih (17.85:1). |
| `--fiber` | `#2563EB` | Warna inti 2 (alias `--brand-primary`, cobalt — membalik hijau `#0F5C4A`, §15.8): nav aktif, link, state terpilih, tombol utama. Lolos AA sebagai teks (5.17:1 di putih). Judul section TIDAK lagi memakai fiber sejak Tahap 1 (pakai `--text`, lihat §4). |

### Aksen (brand untuk aksi utama, amber warning, rose destruktif)

| Token | Hex | Pakai |
|---|---|---|
| `--amber` | `#F59E0B` | Semantik WARNING saja (membalik resolusi #1 §15.2, lihat §15.8): redaman tinggi (bucket Fair/Weak), ikon peringatan, penanda "perlu tindakan" (badge Unconfigured, counter). BUKAN lagi warna aksi berbahaya — aksi berbahaya memakai `--destructive`. Dilarang untuk ikon, link, grafik, legend, marker dekoratif, teks peringatan UI (memakai `--st-warn`), atau badge informatif. Teks putih di atasnya hanya 2.15:1 — amber TIDAK BOLEH jadi fill tombol (tidak ada lagi tombol amber). |
| `--destructive` | `#E11D48` | Aksi berbahaya/destruktif (Reboot, Resync config, Disable/Nonaktifkan, Pindah, Restore factory, Hapus): tombol solid `destructive` + teks `--on-destructive` `#FFFFFF` (4.70:1, kedua tema). Menggantikan amber resolusi #1. "Simpan", "Otorisasi", dan "Terapkan" memakai brand (cobalt). |

### Status (bahasa data, bukan palet dekorasi)

Dipakai hanya untuk state perangkat, selalu berpasangan dengan teks/ikon (tidak pernah warna saja).

| Token | Hex | Arti | Kontras |
|---|---|---|---|
| `--st-up` | `#1F6B3A` | Online, Rx normal | 6.5:1 |
| `--st-warn` | `#8A5B00` | Perangkat mendekati ambang (Rx mendekati ambang, high CRC) + peringatan UI | 5.9:1 |
| `--st-down` | `#A02020` | LOS, Dying Gasp, offline | 7.7:1 |
| `--st-idle` | `#64748B` | Belum diotorisasi, disabled | 4.8:1 |

Kontras diukur terhadap `--bg-surface` `#FFFFFF`; semua tetap di atas 4.5:1 terhadap `--bg-app` `#f4f7f5`. Konsolidasi peringatan UI (2026-10-29): semua teks peringatan UI (banner koneksi terputus, catatan "Belum didukung", pesan diagnostik, peringatan batas export) masuk ke `--st-warn` lewat util `text-warn`/`bg-warn`/`border-warn`, maknanya diperluas jadi "peringatan UI + perangkat mendekati ambang"; amber tidak pernah dipakai untuk peringatan.

Ambang Rx ONU (GPON, dBm) yang memetakan status, sebagai nilai default yang dapat dikonfigurasi per OLT:

| Rentang | Status |
|---|---|
| -8 s/d -25 | **Good** (`--signal-good`, 3 segmen) |
| di bawah -25 s/d -27 | **Fair** (`--signal-fair`, 2 segmen) |
| di bawah -27 s/d -28 | **Weak** (`--signal-weak`, 1 segmen) |
| -28 ke bawah, atau di atas -8 (terlalu kuat) | **Critical** (`--signal-critical`, 1 segmen) |
| LOS / tanpa nilai | **LOS** (`--signal-los`) + teks `LOS` |
| tanpa sinyal / LOS / Dying Gasp | down (`--st-down`, label berbeda) |

Alasan: ambang teknis ditulis di DESIGN.md supaya warna tidak pernah ditentukan ad hoc di dalam komponen, dan supaya operator tahu angka yang dipakai UI sama dengan angka di tiket. Fair dan Weak kini SATU warna amber; Critical dan LOS kini SATU warna rose; Offline memakai zinc `--st-offline` (lihat §15.8 butir 6).

### Dark theme

Dark bukan default, tapi wajib ada dan wajib berfungsi penuh (R-21, R-34). Alasan: shift malam di ruang NOC gelap adalah kebutuhan nyata, bukan tren.

| Token | Hex |
|---|---|
| `--bg-app` | `#09090B` |
| `--bg-surface` | `#111114` |
| `--bg-sunken` | `#18181B` |
| `--border` | `#27272A` |
| `--rule` | `#27272A` |
| `--border-strong` | `#557363` | Kontras 3.37:1 di surface, 3.63:1 di canvas — lolos 3:1 WCAG 1.4.11 (diperbaiki Tahap 3F 2026-11-30 dari `#2e453e` 1.71:1, lihat §15.5). |
| `--text` | `#FAFAFA` (18.06:1) |
| `--text-muted` | `#A1A1AA` (7.35:1) |
| `--text-faint` | `#8e8b82` |
| `--fiber` | `#3B82F6` |
| `--amber` | `#FBBF24` |
| `--destructive` | `#E11D48` |
| `--chart-blue` | `#6ea8dd` (6.8:1 di `--bg-surface` gelap) |
| `--st-up` | `#56B870` |
| `--st-warn` | `#D9A33A` |
| `--st-down` | `#E4707A` |
| `--st-idle` | `#8E8B82` |

Toggle: `Sistem / Terang / Gelap`, tersimpan per browser (localStorage), bukan per pengguna (kolom per pengguna belum ada; itu pekerjaan backend). Tema diterapkan saat load dari nilai tersimpan, default awal Sistem, termasuk di halaman Login/Setup. Token teks-di-atas-aksen `--on-fiber` (terang `#ffffff`, gelap `#131412` — putih di atas brand gelap `#3B82F6` hanya 3.68:1, jadi gelap tetap `#131412` 5.02:1), `--on-destructive` (`#FFFFFF` kedua tema, 4.70:1), dan `--on-down` (terang `#ffffff`, gelap `#131412`, ditambah Tahap 1 untuk `dangerSolid`): tombol isi di dark mode memakai teks token ini, bukan putih. Ketiganya diuji kontras sebelum rilis. `--on-amber` tidak lagi dipakai (amber bukan lagi fill tombol).

### Hierarki tombol solid

- `primary` / `fiber` solid (`--brand`, cobalt) = CTA utama standar (Tambah / Simpan / Otorisasi / Terapkan, termasuk aksi komit ubah jaringan).
- `destructive` solid (`--destructive`, rose) = aksi berbahaya/destruktif (Reboot, Resync config, Disable, Pindah, Restore factory, Hapus).
- `dangerSolid` = alias lama `destructive` (dipertahankan).
- `secondary` / `quiet` / `ghost` = aksi sekunder dan pendukung.
- Satu baris aksi = satu tombol solid dominan. Bila satu baris/layar memuat dua tombol solid yang bersaing, yang bukan aksi komit diturunkan ke `secondary`. Definisi varian di `button.tsx` tidak berubah — aturan ini soal pemakaian per halaman.

### Larangan palet

Tanpa gradien sebagai warna primer, tanpa latar radial, tanpa background grid/blueprint, tanpa glow menyebar (box-shadow blur besar berwarna). Alasan: tidak ada hierarki yang dilayani; di layar penuh angka, efek itu hanya menambah noise. Penanda nilai yang baru berubah di Dashboard memakai satu langkah nada latar (`bg-sunken`, sekali, hilang 2s), bukan warna atau garis baru (diputuskan Tahap 3; token `--teal-glow` dihapus).

## 4. Tipografi

| Peran | Font | Alasan satu baris |
|---|---|---|
| UI / teks | **Inter Variable** | Sans bersih untuk antarmuka teknis (Precision Utility 2026-12-01, §15.8; dulu IBM Plex Sans). `letter-spacing: -0.015em` (`tracking-display`) di judul halaman + angka KPI besar. |
| Angka & identifier | **JetBrains Mono Variable** | Serial ONU, MAC, PON port, dBm, VLAN butuh lebar karakter tetap supaya kolom sejajar dan salah baca `0/O` turun (dulu IBM Plex Mono). |

Fallback: `ui-sans-serif, system-ui` dan `ui-monospace, SFMono-Regular`.

Skala (rem, root 16px):

| Token | Size / line-height | Weight | Pakai |
|---|---|---|---|
| `text-xs` | 12px / 16px | 500 | Label kolom tabel (uppercase, D2 §15.3), satuan, meta |
| `text-sm` | 13px / 18px | 400 | Teks kontrol, isi form padat |
| `text-base` | 14px / 20px | 400 | Body default aplikasi, teks form, body panel |
| `text-lg` | 16px / 22px | 600 | Judul panel / judul section (warna `text-ink`, bukan `text-fiber`) |
| `text-xl` | 22px / 28px | 700 | Judul halaman |
| `text-metric` | 28px / 32px | 400, mono, tabular | Angka tunggal yang dibaca dari jauh |

Aturan:

- Default aplikasi 14px, bukan 16px. Alasan: layar kerja yang menampilkan 40+ baris sekaligus; 16px memaksa scrolling yang menambah waktu pencarian. Bobot 400 untuk `text-metric` diterapkan di komponen (Tahap 3); token ukuran tidak membawa bobot.
- Header tabel UPPERCASE (`uppercase tracking-wider`, 11px semibold muted), fill 50% `--bg-subtle` di atas `--bg-surface` (Precision Utility 2026-12-01, §15.8; dulu fill penuh audit 2026-11-30 §3.2, menggantikan tanpa-fill Tahap 1). Dibalik 2026-11-30
  (keputusan D2, §15.3) dari sentence-case yang dikunci 29 Nov (§15.2 #4); pemilik memutuskan sendiri.
  Alasan: mengikuti bahasa SmartOLT; label pendek tetap terbaca sebagai teks.
- Semua angka memakai `font-variant-numeric: tabular-nums`.
- Tanpa heading mono berukuran besar. Alasan: mono di sini adalah fungsi (penjajaran data), bukan estetika terminal.

## 5. Spacing

Basis 4px. Skala: `4, 8, 12, 16, 24, 32, 48`.

| Konteks | Nilai |
|---|---|
| Padding sel tabel | `10px 14px` (basis `.tbl`; varian lapang `--roomy` vertikal `20px`, horizontal `14px`) |
| Tinggi baris tabel (default) | `40px` (teks 20px + padding vertikal 20px) |
| Tinggi baris tabel (lapang, `--roomy`) | `60px` (teks 20px + padding vertikal 40px) |
| Padding panel/kartu | `24px` (Tahap 2: `Panel` `p-4` jadi `p-6`) |
| Jarak antar panel | `12px` |
| Padding halaman | `24px` (di dalam lembar; mobile sama, lembar jadi layar) |
| Jarak antar grup form | `24px` |
| Gap label ke input | `4px` |

Alasan: ritme spasi ketat (12/16) menjaga kepadatan informasi; jarak besar (24/32) disimpan hanya untuk memisahkan grup form dan batas section di layar detail, sehingga spasi tetap membawa arti struktur.

Catatan Tahap 1: baris tabel 40px sudah sentral lewat `.tbl` (satu aturan
menutup semua tabel). Padding konten 24px (halaman/panel) diterapkan Tahap 2
(`Layout.tsx` main `p-6`, `Panel` `p-6`); `Section` di OnuDetail ikut
Tahap 5.

## 6. Border radius

Tiga tingkat, bukan satu.

| Token | Nilai | Pakai | Alasan |
|---|---|---|---|
| `radius-0` | `0` | Sel tabel, header tabel | Grid data dibaca sebagai matriks; sudut membulat memecah garis baca. |
| `radius-sm` | `3px` | Chip, elemen kecil | Cukup untuk menandai elemen kecil, tidak menghapus bentuk persegi. |
| `radius-md` | `6px` | Input, select, tombol, popover, dropdown | Cukup untuk menandai elemen interaktif, tidak menghapus bentuk persegi. |
| `radius-lg` | `8px` | Panel, kartu, modal, bottom sheet (sudut atas) | Lapisan permukaan utama. Jangan menulis angka radius lain per komponen, pakai token ini. |
| `radius-sheet` | `16px` | Lembar halaman (framed-sheet) | Satu-satunya permukaan tingkat halaman; diterapkan Tahap 2 bersama lembarnya. |
| `radius-nav` | `16px` | Indikator navigasi bawah | Satu-satunya bentuk membulat penuh di app (lihat §11.1). |

Tidak ada pill, KECUALI badge status. Alasan lama: bentuk kapsul menghapus perbedaan antara badge, tombol, dan input di layar yang penuh kontrol kecil. DIBALIK 2026-12-01 (§15.8 butir 12): badge status kini kapsul `rounded-full` (`text-xs font-medium px-2 py-0.5` + dot 6px + tint 10%/border 20%) atas perintah spesifikasi Precision Utility; larangan pill tetap berlaku untuk tombol, input, dan kontrol lain. Pita status history memakai `radius-sm`, bukan pill.

**De-boxing (2026-10-28, keluhan user "masih terkesan kotak-kotak"):** kartu/panel memakai `rounded-lg` + hairline `border-line/60` (bukan border penuh `--border`), sehingga tepi lebih lembut di terang dan tetap terbaca di gelap. Header Panel tanpa garis `border-b` (judul + jarak sudah cukup sebagai pemisah). Larangan bersarang: tabel/kartu/daftar di dalam kartu tidak menggambar border penuh sendiri — pembungkus tabel desktop di dalam Section, daftar inset `bg-sunken`, dan kartu port mobile di dalam Section kehilangan bordernya sendiri (atau hanya memakai hairline bila memang daftar mandiri).

**Audit menyeluruh 2026-10-28 (keluhan kedua user, sama):** hierarki radius ditegaskan: kartu/modal `lg` (8px) > kontrol (tombol, input, select, popover, kontainer `VlanMulti`) `md` (6px) > chip/badge/elemen kecil `sm` (3px) > lembar halaman `sheet` (16px) dan pill navigasi bawah `nav` (16px); kontrol `rounded-sm` (3px) di atas kartu `rounded-lg` adalah sumber kesan kotak yang tersisa dan sudah disamakan ke `md`. Di dalam kartu berborder, elemen anak tidak memakai border penuh sendiri: pakai latar `sunken/20` tanpa border; area grafik di dalam kartu inset memakai `bg-surface` tanpa border. Pengecualian §7 yang lama (`Panel` memakai `shadow-xs` permanen) dicabut Tahap 1: tidak ada lagi shadow permanen di kartu/panel, kedalaman dari satu langkah nada (§3); §7 disinkronkan Tahap 2. `TableCard` dan `MobileCard` TIDAK memakai `shadow-xs` sejak bahasa tabel berbasis pembatas 2026-10-29 (lihat §8).

## 7. Shadow & depth

Dua level shadow untuk elevasi nyata (dropdown, modal), **plus** satu level depth-hover baru untuk motif 3D ringan di kartu interaktif (§2.1 MOTION 2).

| Token | Nilai | Pakai |
|---|---|---|
| `shadow-overlay` | `0 4px 12px rgba(28,27,24,0.14)` | Dropdown, popover, context menu |
| `shadow-modal` | `0 12px 32px rgba(28,27,24,0.22)` | Dialog, drawer |
| `shadow-hover-lift` | `0 6px 16px rgba(28,27,24,0.12)` + `translateY(-2px)` | Kartu metric Dashboard, kartu Settings saat `:hover`/`:focus-visible`, transisi `motion-hover` (150ms) |
| `shadow-xs` | Token dihapus dari `@theme` Tahap 1; class yang masih tertulis jadi no-op | **DIHAPUS Tahap 2.** Tidak ada lagi shadow permanen di kartu/panel: `Panel`, `TableCard`, dan knob `Switch` sudah dibersihkan dari `shadow-xs` (komponen bersama); sisa class di `pages/*` dibersihkan Tahap 3–7 per halaman (0 kemunculan di src, Tahap 8). Kedalaman dari satu langkah nada (§3). `TableCard`/`MobileCard` sudah dikeluarkan dari pengecualian lama sejak bahasa tabel berbasis pembatas 2026-10-29 (§8) |

Panel, kartu statis, tabel, dan header tetap **tidak** memakai shadow saat diam; tabel dan daftar mobile tidak memakai shadow sama sekali sejak bahasa pembatas 2026-10-29 (§8); pemisahan selain itu tetap memakai `--border` dan perbedaan latar (layer `--bg-surface`/`--bg-sunken`, lihat §3 untuk depth lewat warna). `shadow-hover-lift` HANYA aktif saat interaksi (hover/focus), bukan status diam — alasan: elevasi harus berarti "ini responsif", bukan hiasan permanen. Nilai shadow di tema gelap lebih pekat (overlay 0,35, modal 0,5); shadow tetap hitam netral, bukan glow berwarna. Popover/dropdown memakai `shadow-overlay`, bukan `shadow-modal` (yang hanya untuk dialog). Bar aksi massal (Configured) memakai `shadow-overlay`, bukan `shadow-modal`, diputuskan Tahap 2 dan diterapkan Tahap 4 karena bar itu ada di `pages/*`.

Fokus: `outline: 2px solid var(--fiber); outline-offset: 1px` di light, `--amber` di dark. Tidak pernah `outline: none` tanpa pengganti. Item dropdown yang difokuskan/disorot keyboard memakai outline 2px token fokus di samping latar sunken, bukan hanya perubahan warna latar.

## 8. Komponen dasar

### Tombol

| Varian | Tampilan | Pakai |
|---|---|---|
| Primer | isi `--brand`, teks `--on-fiber`, radius-md, hover `opacity-90` | Satu per layar, untuk aksi utama termasuk yang mengubah jaringan (Simpan, Otorisasi, Terapkan) |
| Sekunder | border `--border-strong`, teks `--ink`, hover `bg-sunken` | Aksi aman (Export, Refresh, Filter) |
| Tenang | teks `--brand`, tanpa border, hover underline | Aksi dalam baris tabel |
| Destruktif | isi `--destructive` untuk aksi utama destruktif (Delete, Restore factory, dan aksi yang menghapus setelan pelanggan), border `--destructive` untuk varian garis, konfirmasi wajib | Reboot, Resync config, Deauthorize, Factory reset, Hapus user |

Tinggi: 28px (dalam tabel), 32px (default), 40px (form submit). Tap target mobile minimum 44px. Satu aturan hover per keluarga (isi: opacity-90; garis: bg-sunken; tenang: underline) — primer brand tidak boleh tanpa hover.
Tanpa panah dekoratif di tombol. Alasan: tidak ada tombol di aplikasi ini yang arah visualnya membantu.

### Badge status

Kapsul ramping `rounded-full` (`text-xs font-medium px-2 py-0.5`) + dot 6px + tint lembut (latar 10% / border 20% warna status), tanpa glow, tanpa uppercase lebar, tanpa animasi pulse (Precision Utility 2026-12-01, §15.8 — membalik larangan pill §6 untuk badge status; `ui/StatusBadge` + `ui/OpticalBadge` membungkus `data.tsx`, threshold tidak diduplikasi). Titik menandai state perangkat nyata (R-31). Satu-satunya elemen yang boleh "berkedip" adalah banner alarm kritis baru, sekali selama 2 detik lalu berhenti. Alasan: perhatian ditarik saat kejadian, bukan terus-menerus. Default di tabel adalah berlabel (teks di samping ikon); ikon-saja hanya bila ruang terbukti tidak cukup. Pengecualian atas permintaan user (2026-10-28): kolom Status tabel Configured ikon-saja, keterangan lengkap muncul saat hover (atribut title StatusBadge) dan tetap tersedia untuk pembaca layar (sr-only); kartu mobile Configured tetap berlabel karena sentuhan tidak punya hover. Pasangan status yang mudah tertukar wajib berikon berbeda (offline ≠ unreachable, dying-gasp ≠ power-off).

### Signal bar (motif)

Balok lebar 48px tinggi 4px, radius 0, terbagi jadi segmen terisi sesuai bucket Rx, warna mengikuti token sinyal (`--signal-*`, Fair/Weak amber, Critical/LOS rose, §15.8 butir 6), dengan nilai dBm mono di sebelahnya (teks angka memakai token status, bukan warna fill — preseden §15.4). Selalu berdampingan dengan angka, tidak pernah menggantikan angka. Alasan: operator butuh nilai eksak untuk tiket; bar hanya mempercepat pemindaian. dBm ditampilkan 1 desimal di semua permukaan UI (data mentah tetap utuh). Satu komponen `Bar` bersama untuk semua bar persentase (UsageBar, sync, metric OLT) dengan transisi lebar 300ms yang sama.

### Panel

`Panel` = header sub-panel (uppercase text-xs muted); `Block`/`Section` = header section halaman (text-lg semibold ink, Tahap 5). Keduanya sengaja berbeda level, jangan disatukan. `Panel` default padding `p-6` (24px, Tahap 2). Pola SmartOLT (Tahap 4, 2026-11-30): `SectionHead` (`components/ui/KpiCard`) = header section dengan tile ikon 24px + judul text-lg semibold + konten kanan opsional; dipakai Block, Section kartu OnuDetail, seksi Dashboard, dan kepala tab OltDetail. `KpiCard` = kartu KPI radius 16px: label uppercase 11px, angka 30px `font-mono-num` + `tracking-display`, baris konteks 12px, rata kiri, TANPA ikon besar (props `icon`/`tint` dipertahankan demi API tapi tidak lagi dirender, Precision Utility 2026-12-01); seluruh kartu jadi link bila punya tujuan (`to`). `IconTile` = tile kecil 32px (md) / 24px (sm) dengan tint lembut, ikon 16px. `PageTitle` boleh membawa `icon` (tile 32px, tersembunyi di mobile seperti h1).

### Tabel

Sumber kebenaran ada di `frontend/src/styles/index.css`, bagian TABEL TERPUSAT — jangan menulis ulang padding/border/hover tabel per halaman. Halaman hanya memakai class di bawah (aturan basis ditulis dengan `:where()` supaya utility per-sel seperti `text-center`, `font-mono`, `hidden lg:table-cell`, `w-[...]` tetap bisa meng-override):

Prinsip (arahan user 2026-10-29, menggantikan bahasa frameless dari putaran sebelumnya atas persetujuan contoh kartu Gemini 2026-10-29): tabel disajikan dalam SATU kartu lembut. Bahasa frameless sebelumnya (tabel tanpa bingkai) diganti karena contoh yang disetujui user memakai kartu lembut — dan kartu itulah yang dibaca sebagai modern. Kontainer kartu: `rounded-xl` (12px, audit 2026-11-30 §3.1; `rounded-xl` kini ada di tema), `border-subtle`, `bg-surface`, `shadow-sm`, `overflow-hidden`, di atas latar halaman app. Di dalam kartu: header ber-fill 50% `--bg-subtle` di atas `--bg-surface` dengan label UPPERCASE 11px semibold muted tracking-wider (D2 §15.3) dan satu garis bawah `line-strong`; baris hanya hairline antar-baris; sel `0.625rem 0.875rem` (10px 14px, baris ~40px, Precision Utility 2026-12-01 §15.8). Modern dicapai lewat struktur, ruang, dan tipografi — tanpa gradient, tanpa glass, tanpa glow, tanpa pulse/animasi loop. Token contoh (gray/blue) TIDAK dipakai: seluruh bahasa ini memakai token Nexfiber (app/surface/sunken/line/line-strong/ink/muted/fiber).

- `.tbl` — basis semua tabel: `border-separate` + `border-spacing: 0`, lebar penuh, isi token aplikasi 14px/20px; header token aplikasi 11px/16px, warna `--text-muted`, semibold, UPPERCASE `tracking-wider` (D2 §15.3), fill 50% `--bg-subtle` di atas `--bg-surface` (§15.8); sel padding `0.625rem` vertikal dan `0.875rem` horizontal (baris ~40px), rata kiri, `vertical-align: middle`. Header dipisah oleh SATU garis yang jelas (`border-bottom` 1px `--border-strong`); garis antar-baris hanya hairline lewat sel (`border-bottom` 1px `--border`, baris terakhir tanpa garis). Kombinator anak (`>`) supaya tidak bocor ke tabel bersarang di dalam sel. Dipakai semua tabel, termasuk `TableCard`. `TableCard` (`frontend/src/components/crud.tsx`, satu-satunya pembungkus tabel daftar) memakai class `tbl`; section-nya adalah kartu lembut (`entrance w-full overflow-hidden rounded-xl border border-subtle bg-surface shadow-sm`) yang juga menampung cabang daftar mobile. Checkbox header/baris `size-5` (20px, kompromi kerapatan vs keterjangkauan, lihat §9). Aksi dalam baris memakai teks tautan tenang warna fiber (`variant="quiet"`), bukan tombol dan bukan biru contoh — termasuk aksi destruktif (Hapus/Nonaktifkan di Settings), yang isyarat merahnya hilang dari baris tetapi dialog konfirmasinya tetap ada (keputusan koordinator 2026-10-29, bisa dibalik bila user ingin isyarat destruktif dipertahankan sebagai tautan merah). Token `cell` di `crud.tsx` dipertahankan untuk halaman yang masih memakainya; `TableCard` sendiri tidak lagi memakainya karena padding sel sudah diatur `.tbl`.
- `.tbl--fixed` — `table-layout: fixed`; dipakai bila lebar kolom harus patuh pada lebar yang ditentukan, bukan melebar mengikuti isi. Contoh: tabel Eth/WiFi dan tabel Speed Profile di OnuDetail.
- `.tbl--roomy` — padding vertikal `1.25rem`, horizontal `0.875rem`; dipakai tabel yang butuh napas lebih, contohnya Eth/WiFi OnuDetail.
- Kartu pembungkus per tabel (satu kartu lembut yang sama, bukan gaya baru per halaman): `TableCard` (agen komponen, kartu section); section OLT Dashboard (judul kartu pola header: `bg-sunken` uppercase tracked muted + `border-line-strong`, padding px-6 py-4 sejajar kolom tabel); pembungkus tabel UserManagement; OltDetail tab Monitoring "Port PON" dan tab Konfigurasi "Kartu" (Panel pembungkusnya dihapus menjadi section + kepala polos, agar tidak bingkai ganda dengan kartu TableCard); Section/Block OnuDetail (bingkai diseragamkan ke kartu baru — `border-line` — header ink semibold sejak Tahap 5, karena komponennya lokal halaman itu dan dipakai bersama section non-tabel); tabel ONU di dalam SplitterDrawer sengaja TANPA kartu sendiri karena sudah berada di dalam modal berbingkai.
- Sel utama dua baris (pola berpasangan, Precision Utility 2026-12-01, §15.8): nama/label semibold 13px di atas + identifier mono muted di bawah — Configured (nama pelanggan + SN · tipe), Unconfigured (SN + tipe deteksi), Logs (waktu absolut + relatif), Daftar ONU OltDetail (pelanggan + SN), Kartu OLT (slot + tipe), PON (sinkron terakhir absolut + relatif), Uplink (port + media, speed + duplex), VLAN (nama + VLAN id). Jangan mengarang subjudul, jangan menambah kolom.
- Adaptasi dari contoh yang diputuskan parent 2026-10-29 (dicatat agar bisa dibatalkan user): (1) model separate dipertahankan, bukan collapse contoh (dilarang DECISIONS.md); (2) header tidak pernah sticky; (3) StatusBadge kini kapsul pill (membalik butir ini, §15.8 butir 12); titik + label + ikon pembeda tetap, Configured tetap ikon-saja; (4) mobile tetap daftar ber-pembatas, bukan horizontal scroll contoh; (5) Configured tetap wrap; (6) token Nexfiber, bukan gray/blue contoh; (7) `rounded-xl` kini ada di tema dan `shadow-sm` dipakai (audit 2026-11-30 §3.1).
- Modifier yang DIHAPUS TOTAL (2026-10-29, jangan dihidupkan lagi): `.tbl--sticky` dan `.tbl--inset`. Header tabel TIDAK PERNAH sticky — dilarang `position: sticky` di `th`/`thead` atau mekanisme apa pun yang menutupi baris data (putusan terkunci DECISIONS.md 2026-10-29; bila header "harus menempel" diminta lagi, diskusikan dulu dengan user). `.tbl--inset` tidak lagi membedakan apa pun: semua tabel kini berada di dalam kartu, jadi tidak ada lagi varian tanpa-bingkai yang perlu ditandai. (Bahasa frameless putaran sebelumnya sudah diganti total oleh bahasa kartu; jangan menghidupkan kembali aturan frameless.) Variabel `--tbl-sticky-top` ikut dihapus (tidak ada pemakai lain; header aplikasi di `Layout.tsx` memakai calc literal sendiri).
- Jangan kembali ke `border-collapse`: di model collapse, garis dan perilaku header ditangani Chrome secara tidak andal (baris menumpuk/ghost di atas header, laporan 2026-10-28). Di model separate, border di `<tr>` diabaikan browser, jadi garis header dan garis antar-baris digambar lewat sel.
- Pengecualian yang dipertahankan, jangan diseragamkan: (1) Configured memakai WRAP (`break-words`) untuk nama pelanggan, OLT, splitter/ODP, zone, dan kolom panjang lain di tabel DAN daftar mobile — BUKAN `truncate`; aturan `truncate` umum di bawah tetap berlaku untuk tabel lain. (2) Kolom Status tabel Configured tetap ikon-saja (keterangan lengkap di `title` + `sr-only`, lihat aturan badge status); kartu mobile Configured tetap berlabel karena sentuhan tidak punya hover. (3) Daftar mobile ber-pembatas sebagai ganti tabel di bawah 768px (cabang `card` `TableCard` + `MobileCard`): container memakai `divide-y divide-line/60` (pembatas antar baris, bukan kotak per baris), tiap `MobileCard` tanpa bingkai/latar/shadow sendiri dan tanpa tinggi minimum, padding vertikal `py-3`, dan kini berada di dalam kartu tabel (bukan kartu per baris); perilaku klik + keyboard dan press scale 0.99 untuk varian yang bisa diklik dipertahankan. (4) Kolom yang disembunyikan di breakpoint tertentu (mis. kolom sekunder di 1024–1279px, lihat §9; utility `hidden …:table-cell` yang sama wajib dipakai di `<th>` dan `<td>` halaman itu). (5) Hover baris kini dari `.tbl` (lihat di bawah), bukan class per baris/per halaman.
- Sel tabel yang nilainya bisa panjang (nama pelanggan, nama OLT/splitter/zone, keterangan log) wajib dibungkus `span` block `truncate` dengan `max-w` eksplisit dan atribut `title` berisi nilai penuh. Truncate langsung di `<td>` tidak boleh dipakai: pada layout tabel auto ia tidak menahan kolom melebar.
- Virtualisasi wajib di atas 200 baris (ambang dihitung dari baris yang benar-benar ter-mount: `TableCard` me-mount dua cabang — kartu mobile + baris tabel — sehingga 100 baris data = 200 baris ter-render; di atas ambang itu hanya 50 baris pertama yang dirender, lalu sentinel menambah 50 baris tiap kali pengguna mendekati ujung).
- Zebra mati secara default; pemisah baris memakai garis 1px `--border` (header memakai `--border-strong`, lihat di atas). Alasan: zebra menambah getaran visual saat scroll cepat.
- Hover baris: `color-mix` `--brand-soft` 40% di atas `--bg-surface`, dari `.tbl` sendiri (audit §3.3; sebelumnya 55% `--bg-sunken`). Baris terpilih: latar `--bg-sunken` + garis kiri 2px `--brand` (penanda state nyata, bukan dekorasi).
- Pengurutan: indikator panah kecil pada kolom aktif saja.
- Select-all ada di header kolom pertama, bukan di bawah tabel.
- Pemicu filter setinggi 32px, sama dengan input filter Settings.

### State data (wajib di setiap tampilan data)

| State | Isi |
|---|---|
| Kosong (belum ada data) | Sebab + satu aksi: "Belum ada OLT terdaftar. Tambahkan OLT untuk mulai menarik data ONU." |
| Kosong (filter) | "Tidak ada ONU yang cocok dengan filter ini." + tombol Hapus filter |
| Loading | Skeleton baris setinggi baris asli, maksimal 8 baris, plus teks "Menarik data dari OLT ...". Skeleton Dashboard meniru bentuk strip + baris sinyal + tabel, bukan bar generik; kartu grafik memakai varian skeleton grafik (blok + baris sumbu), tanpa shimmer/pulse |
| Error | Penyebab + tindakan: "Gagal terhubung ke [nama OLT] (timeout 10s). Coba lagi atau periksa jalur manajemen." + tombol Coba lagi |
| Sebagian gagal | Banner di atas tabel: "3 dari 12 OLT gagal dipolling. Data di bawah mungkin kedaluwarsa." + daftar OLT |

### Data placeholder

Selama belum terhubung ke perangkat nyata, sel kosong dibiarkan kosong atau diberi `[DATA NYATA]`. Dilarang mengisi tabel dengan serial/pelanggan/angka Rx karangan yang terlihat realistis.

## 9. Breakpoint

| Lebar | Perilaku |
|---|---|
| >= 1280px | Header penuh (semua menu tampil), konten max-width 1440px di tengah |
| 1024 s/d 1279px | Header penuh, label "● Sistem aktif" menyusut jadi titik saja, kolom tabel sekunder disembunyikan. Urutan sembunyikan: Configured — Splitter, lalu Zone, lalu Rx OLT; Interfaces — Media, lalu Duplex; Kartu — HW, lalu SW. Status, identitas, PON, dan Rx ONU selalu terlihat |
| 768 s/d 1023px | Menu header hilang, diganti **navigasi bawah** (§11.1); header jadi top bar ringkas |
| < 768px | Sama dengan di atas + tabel jadi daftar ber-pembatas (§12.10), aksi lewat bottom sheet, target sentuh 48px |

Tanpa overflow horizontal di level halaman; scroll horizontal hanya di dalam container tabel.

**Target sentuh mengikuti navigasi, bukan breakpoint kartu (audit 2026-10-28):** selama navigasi bawah tampil (< 1024px, `lg`), semua kontrol interaktif minimal 44–48px. Jangan memakai `md:` (768px) untuk mengecilkan target sentuh — 768–1023px masih wilayah sentuh. **Safe-area:** tinggi top bar mobile memakai `calc(4rem + env(safe-area-inset-top))` (calc literal di `Layout.tsx`; header tabel TIDAK PERNAH sticky sejak 2026-10-29, jadi tidak ada lagi offset sticky `<th>` maupun variabel `--tbl-sticky-top` — keduanya dihapus, lihat §8); padding bawah konten halaman tab memakai `calc(6rem + env(safe-area-inset-bottom))` agar tidak tertutup bottom nav di HP ber-notch; bar aksi sticky mobile (bulk bar, Reboot/Resync) memakai padding bawah `calc(… + env(safe-area-inset-bottom))`, bukan angka mentah. Bar aksi bawah ini bukan header tabel dan dipertahankan. **Pengecualian yang tetap berlaku:** tombol hapus `FilterChip` dikecualikan dari target 44px penuh (tombol ✕ ~18px) agar chip tidak membengkak; checkbox pilih tabel/kartu memakai 20px sebagai kompromi kerapatan vs keterjangkauan. **Urutan footer pop up di mobile (kolom):** aksi utama, batal, destruktif terakhir — diwujudkan lewat order mobile di footer shell (DOM-nya batal dulu, visualnya utama dulu).

## 10. Aksesibilitas

- Header punya `skip link` "Langsung ke konten" untuk keyboard; menu header adalah `nav` dengan `aria-current="page"` di menu aktif; dropdown Settings bisa dibuka dengan `Enter`/`↓` dan ditutup `Esc`.
- Kontras teks minimum 4.5:1, teks besar 3:1, sudah diverifikasi pada tabel token di atas untuk kedua tema.
- Status tidak pernah disampaikan oleh warna saja: selalu ada teks dan/atau bentuk.
- Seluruh alur dapat dioperasikan dengan keyboard: `Tab` berurutan sesuai visual, `Enter` membuka baris, `Esc` menutup drawer/modal, `/` fokus ke pencarian, `j/k` pindah baris di tabel.
- Fokus terlihat di setiap elemen interaktif.

## 11. Kerangka aplikasi & header

Tidak ada sidebar. Semua navigasi ada di **header atas**.

```
┌───────────────────────────────────────────────────────────────────────────────────────────────┐
│ ◆ Nexfiber │ Dashboard  Unconfigured 3  Configured  Settings ▾  Logs │ [⌕ Cari… ⌘K]  ● Sistem aktif  (EA)▾ │
└───────────────────────────────────────────────────────────────────────────────────────────────┘
  ↑ logo       ↑ menu kiri, rata kiri setelah logo                        ↑ grup kanan, rata kanan
┌───────────────────────────────────────────────────────────────────────────────────────────────┐
│ Judul halaman                                                   [aksi sekunder] [aksi primer] │  ← baris judul
│ (konten halaman)                                                                              │
└───────────────────────────────────────────────────────────────────────────────────────────────┘
```

| Elemen | Spesifikasi |
|---|---|
| Header | Tinggi 56px (`h-14`), sticky `top-0 z-30`, latar solid `bg-surface` tanpa glass (prototipe §16.11 menggantikan glass audit 2026-11-30 §4.1; blur hanya di belakang popup dan drawer), garis bawah 1px `border-subtle`, tanpa shadow |
| Lembar | Satu-satunya wadah tingkat halaman: putih (`--bg-surface`), inset 8px dari tepi, radius 16px (`radius-sheet`), tanpa shadow; padding dalam 24px; max-width 1440px. Mobile <1024px frame hilang, lembar jadi layar (tanpa inset/radius) |
| Logo | Ikon 20px + "Nexfiber" 15px/600 `--ink`; klik = Dashboard |
| Menu | 13px/500, padding horizontal 12px, jarak antar menu 4px. Normal `--text-muted`; hover `--text` + latar `--bg-sunken` radius-sm; **aktif** latar `--brand-soft` + teks `--brand-text` tebal + aksen kiri 3px `--brand-primary` (audit §2) |
| Badge Unconfigured | Angka mono 11px di kapsul `rounded-full` latar amber 10% + teks `warn` + ring amber 20%, hanya tampil bila > 0. Satu-satunya badge di header |
| Settings ▾ | Klik (bukan hover) membuka dropdown 240px, `shadow-overlay`, radius-md. Item: ikon Phosphor 16px + label 13px, tinggi 36px. Item Phase 2: teks `--text-faint` + label "Segera" 11px di kanan, tidak bisa diklik. Menu Settings ikut aktif saat berada di `/settings/*`; item dropdown yang sedang aktif memakai latar `--brand-soft` + teks `--brand-text` tebal |
| Cari | Kolom cari tidak dirender sampai command palette siap; dilarang mengirim input disabled yang terlihat bisa dipakai. Bila palette sudah ada: input 240px tinggi 32px, placeholder "Cari SN, nama, PPPoE, IP OLT", hint `⌘K` mono di kanan dalam input. Hasil = command palette di tengah layar (lebar 560px), dikelompokkan: ONU · OLT |
| Sistem aktif | Titik 6px + teks 12px. Hijau = worker & poller sehat; amber = tertunda (worker hidup dan ada job antre); merah = mati. Tanpa pulse. Klik = popover status (worker, job antre, poll terakhir) |
| Avatar | Lingkaran 28px berisi inisial (satu-satunya bentuk bulat di app). Dropdown: nama + peran (teks, bukan badge), Ganti password, Tema (Sistem/Terang/Gelap), Logout |
| Baris judul | Judul `text-xl` tebal di kiri (audit §5A), aksi halaman di kanan, satu baris, tinggi 48px, margin bawah 12px. Tanpa breadcrumb di desktop, kecuali halaman detail: tautan kecil "← Configured" / "← OLT Management" di atas judul; mobile: label konteks mikro 11px uppercase di atas judul untuk halaman turunan (audit §2) |

Urutan menu dan isi dropdown **tetap**, hanya disembunyikan sesuai peran (PRD §3.7):

```
Settings ▾
  ⚙ OLT Management        (ikon HardDrives)
  ⚙ User Management       (ikon Users)
  ⚙ ONU Types             (ikon Cpu)
  ⚙ Splitters & Zone      (ikon TreeStructure)
  ⚙ Speed Profile         (ikon Gauge)
  ─────────────            ← satu-satunya pemisah: memisahkan fitur Phase 2
  ⚙ VPN Tunnels   Segera  (ikon ShieldCheck)
  ⚙ TR-069        Segera  (ikon Broadcast)
```

Desktop (≥ 1024px) memakai header di atas. Tablet & HP (< 1024px) memakai **navigasi bawah**, lihat §11.1.

Ikon: Phosphor `regular` 16px di menu/dropdown/tombol, 20px di header.

### 11.1 Navigasi bawah (Android / HP / tablet, < 1024px)

Gaya aplikasi Android modern (pola Material 3 navigation bar), tapi tetap memakai token Nexfiber.

```
┌─────────────────────────────────────┐
│ Configured                    ⌕ (EA)│  ← top bar 56px: judul halaman · cari · avatar
├─────────────────────────────────────┤
│                                     │
│  (konten, kartu §12.10)             │
│                                     │
├─────────────────────────────────────┤
│  ⌂        ⊕³        ☰       ≡      ⋯ │
│ Dashboard Unconfig Configured Logs Lainnya │  ← 64px + safe-area bawah
└─────────────────────────────────────┘
```

| Posisi | Tab | Ikon Phosphor | Isi |
|---|---|---|---|
| 1 | Dashboard | `House` | `/` |
| 2 | Unconfigured | `PlusCircle` + badge angka | `/unconfigured` |
| 3 | Configured | `ListBullets` | `/configured` |
| 4 | Logs | `ClockCounterClockwise` | `/logs` |
| 5 | Lainnya | `DotsThreeCircle` | Halaman daftar: grup **Pengaturan** (semua sub-menu sesuai peran) · grup **Akun** (Ganti password, Tema, Logout) |

Spesifikasi:
- Bar: tinggi 64px + `env(safe-area-inset-bottom)`, latar `--bg-surface`, garis atas 1px `--border`, tanpa shadow, tanpa blur.
- Item: ikon 24px di atas label 12px/500, label **selalu tampil** (tidak hanya di tab aktif). Area sentuh penuh 1/5 lebar × 64px.
- **Aktif**: ikon berganti weight `fill`, warna `--fiber`; di belakang ikon ada indikator 56×32px latar `--fiber` 12% radius 16px (satu-satunya bentuk membulat penuh, dipakai sebagai penanda posisi, bukan tombol). Label aktif `--text` 600; tidak aktif `--text-muted`.
- Ganti tab: indikator membesar dari tengah 150ms ease-out; tanpa animasi lain. Hormati `prefers-reduced-motion` (tanpa animasi).
- Badge Unconfigured: angka mono 11px di kapsul tint amber (latar 10% + teks warn), menempel di pojok kanan atas ikon; `99+` bila lebih. Tidak tampil bila 0.
- Ketuk tab yang sedang aktif = scroll ke atas + refresh data.
- Bar **tetap terlihat** saat scroll (posisi stabil lebih penting dari ruang ekstra). Disembunyikan saat keyboard terbuka.
- Bar hanya tampil di 5 halaman utama. Halaman turunan (Detail ONU, Detail OLT, form Otorisasi, sub-menu Settings) memakai top bar dengan tombol **←** dan tanpa navigasi bawah, sehingga tombol aksi bawah (mis. **Otorisasi**) punya tempat sendiri. Tombol back Android mengikuti riwayat yang sama.
- Top bar: judul `text-lg`, avatar (tombol cari dihapus sampai palette siap, seperti §11). Tanpa logo di HP agar judul halaman yang terbaca. Tombol ikon top bar memakai `hover:bg-sunken` seperti permukaan interaktif lain.
- Baris navigasi di Lainnya memakai chevron kanan `--text-faint`; baris Tema dan tombol Logout tidak.
- Pull-to-refresh di Dashboard, Unconfigured, Configured, Logs.
- Aksi primer halaman (mis. **Scan ulang**, **Tambah OLT**) di HP menjadi tombol bulat-sudut 56px di kanan bawah, 16px di atas navigasi bawah. Maksimal satu per halaman.
- Tema: `theme-color` meta mengikuti `--bg-surface` terang/gelap agar status bar Android menyatu.

**Bisa dipasang seperti aplikasi (PWA)**: `manifest.webmanifest` dengan `display: standalone`, ikon 192/512px (maskable), `start_url: "/"`, warna mengikuti token. Pengguna Android memilih "Tambahkan ke layar utama" lalu Nexfiber terbuka penuh layar tanpa bilah browser. Tanpa cache offline: data jaringan harus selalu live. Tidak ada ikon di depan menu header utama (Dashboard…Logs), karena teks sudah pendek dan jelas.

## 12. Tata letak per halaman

Lebar konten maks 1440px, di dalam lembar putih inset 8px radius 16px (desktop; mobile frame hilang, lembar jadi layar), padding 24px. Wireframe di bawah adalah desktop ≥ 1280px; perilaku mobile ditulis di bawah tiap wireframe.

### 12.1 Login `/login` & Setup `/setup`

Desktop dua kolom: panel merek di kiri (token `--auth-panel`, biru tua pekat di tema terang dan abu tua netral di tema gelap) berisi logo gelombang cobalt, satu kalimat penjelas, dan tiga kemampuan nyata aplikasi (Monitoring langsung, Konfigurasi terpusat, Akses terkendali) dengan garis gelombang statis di bawahnya; kartu formulir 420px di kanan di atas `--bg-canvas`. Mobile satu kolom: kepala merek ringkas (logo, nama, "Manajemen OLT dan ONU") di atas kartu yang sama. Isian memakai ikon kiri (User untuk nama pengguna, LockKey untuk kata sandi) dan tombol mata PasswordField; tombol utama `--brand` penuh lebar dengan panah ArrowRight (bukan destructive: tidak mengubah jaringan). Tanpa "lupa password" (backend tidak punya alurnya). Galat tampil sebagai banner tinted berikon WarningCircle di atas tombol, satu bentuk untuk Login dan Setup (`AuthError`). Setup memakai kerangka yang sama: Nama pengguna, Nama, Kata sandi, Ulangi kata sandi, tombol **Buat Superadmin**. Judul h1 memakai `text-xl` seperti PageTitle. `autoFocus` hanya di desktop lewat `lib/desktopFocus.ts` (`shouldAutoFocus()`). Setup saat query pending menampilkan skeleton kartu yang sama bentuknya (judul + 4 baris field abu-abu + tombol), bukan layar kosong; panel merek tampil langsung karena statis. Pesan error login umum dipetakan ke kalimat Indonesia ("Nama pengguna atau kata sandi salah.", "Akun dinonaktifkan. Hubungi admin."); pesan spesifik backend (mis. lockout dengan durasi) tampil apa adanya.

### 12.2 Dashboard `/`

```
Dashboard                                                         Diperbarui 14:02  [↻ Refresh]
┌──────────────┬──────────────┬──────────────┬──────────────────────┐
│ ▣ OLT Aktif  │ ▣ ONU Online │ ▣ ONU Tidak  │ ▣ Unconfigured       │  ← 4 kartu KPI terpisah, radius 16px
│ 12           │ 4.812        │ Online 37    │ 3   [Scan baru]      │     angka 30px bold tabular
│ 11 terhubung │ dari 4.849   │ LOS 21 · DG 9│                      │
└──────────────┴──────────────┴──────────────┴──────────────────────┘
┌ Kualitas sinyal ───────────────────────────── dari 4.849 ONU ─┐
│ [████████████ stacked bar 12px: Critical/Weak/Fair/Good/LOS]  │
│ Critical 14 · Weak 52 · Fair 310 · Good 4.436 · LOS …          │  ← kartu + stacked bar 12px + 5 kartu kecil klikabel (audit §5A)
└────────────────────────────────────────────────────────────────┘
┌ ▣ OLT ─────────────────────────────────────────────────────────────────────────────┐
│ Nama OLT   IP          SNMP        ONU on/total   CPU   RAM   Suhu   Aksi            │
│ …          …           ● Up 14:01  412/420        12%   41%   44°C   Monitor         │
└──────────────────────────────────────────────────────────────────────────────────────┘
┌ ▣ Aktivitas terakhir ───────────────────────────────────────────── Lihat semua ┐
│ 14:01  ▣ Otorisasi  [SN]  [OLT] · 1/2/3:7   Sukses                     │
└──────────────────────────────────────────────────────────────────────────────────────┘
```
- Angka di kartu KPI & baris sinyal bisa diklik = buka Configured/Unconfigured terfilter (seluruh kartu KPI yang punya tujuan menjadi link; kartu Unconfigured tanpa tautan, tombol Scan baru di baris konteksnya membuka Unconfigured).
- Sparkline ONU online 24 jam per OLT ditunda (PRD §3.4.2).
- Contoh angka di wireframe hanya ilustrasi ukuran; build memakai data nyata atau sel kosong.
- Mobile: kartu KPI grid 1 kolom (2 kolom ≥sm, 4 kolom ≥lg), baris sinyal jadi 2×2, tabel OLT jadi kartu (Nama, SNMP, ONU on/total), aktivitas 5 baris.
- **Motion (§2.1)**: keempat kartu KPI muncul dengan `motion-entrance` + `motion-stagger` (urutan kiri→kanan, total ≤250ms) hanya saat halaman pertama dimuat, bukan tiap auto-refresh. Setiap kartu `shadow-hover-lift` saat `:hover`/`:focus-visible`. Saat auto-refresh (60s) mengubah angka, kartu yang berubah mendapat tint latar (`bg-sunken`) sekali, hilang 2s, bukan animasi angka berganti (hindari layout thrash).
- **Triase**: sel urgent di kartu KPI/sinyal memakai garis atas 2px token status; sel netral tidak memakai aksen. Tint latar dan dot pada sel urgent dihapus Tahap 3 (satu penanda saja). Kartu "Kualitas sinyal" (audit §5A, menggantikan satu baris readout): kartu `rounded-2xl p-5`, stacked bar 12px, grid 5 kartu kecil klikabel berisi label, angka mono besar, dan dot bucket; hover/fokus memberi ring-2 brand pada bucket itu dan meredupkan yang lain (opacity-45, 200ms); segmen yang berubah di auto-refresh ditandai tint latar (`bg-sunken`) 2 detik. Pill header memakai subline "dari {total}".
- **Tabel OLT**: baris bisa diklik penuh ke Detail OLT; kolom ONU memakai bar 48×4 seperti UsageBar; urutan: OLT tidak online dulu, lalu rasio ONU online terendah. Kartu mobile OLT memakai pola `MobileCard` (press) dan jadi link penuh, tetap 3 baris. Judul seksi memakai `SectionHead` (tile Broadcast); kolom Suhu memakai pill netral tanpa warna (tidak ada ambang suhu di kode/backend/DESIGN/PRD).
- **Header**: Aktivitas memakai "Lihat semua" ke Logs; baris judul menampilkan waktu poll OLT terakhir (`last_poll_at`), bukan hanya waktu refresh halaman. Tiap baris aktivitas memakai tile ikon 32px per kategori (otorisasi, reboot, layanan, hapus, OLT, user, login); judul seksi memakai `SectionHead` (tile Clock).

### 12.3 Unconfigured `/unconfigured`

```
Unconfigured                                    OLT [Semua ▾]   Scan terakhir 14:02   [↻ Scan ulang]
┌───────────────────────────────────────────────────────────────────────────────────────┐
│ OLT     Shelf  Slot  Port  Nomor seri / MAC   Tipe deteksi   Rx      Terlihat   Aksi  │
│ …       1      2     3     [SN]               [model]        ▮ -21.4  2 mnt     [Otorisasi] │
└───────────────────────────────────────────────────────────────────────────────────────┘
```
Tombol **Otorisasi** adalah aksi tunggal halaman ini, jadi memakai tombol isi brand (cobalt). Kosong = teks + tombol Scan ulang di dalam blok kosong. Mobile: kartu berisi SN (mono, baris pertama), OLT · port, Rx, tombol Otorisasi penuh lebar.
- Tombol **Scan ulang** selalu aktif: bila filter "Semua OLT", satu job scan dibuat per OLT yang terlihat (endpoint rescan menerima satu OLT per panggilan).
- Saat empty state tampil, tombol Scan ulang di baris judul disembunyikan; tombol yang sama tetap ada di dalam blok kosong.
- Nota job ("Job scan ulang #… dibuat.") tampil sebagai baris status sendiri: kotak `rounded-md` + teks semibold, netral bila sukses dan bernada warn bila gagal, `role="status"`.
- Kolom Slot dan Port PON rata kiri seperti kolom lain.

### 12.4 Form Otorisasi `/unconfigured/authorize/:oltId/:serial`

```
← Unconfigured
Otorisasi ONU   [SN] · [OLT] · 1/2/3                          Preset [Tidak ada ▾] [Simpan sebagai preset]
┌ Layanan ─────────────────────────────┐  ┌ Pelanggan ───────────────────────────┐
│ Tipe ONU        [            ▾]      │  │ Nama pelanggan *  [                ] │
│ Download        [            ▾]      │  │ Kontak            [                ] │
│ Upload          [            ▾]      │  │ Alamat            [                ] │
│ VLAN            [            ▾]      │  │ External ID       [                ] │
│ Mode ONU        (•) Routing ( ) Bridging│ │ Zone              [            ▾]  │
│ Mode WAN        [ PPPoE      ▾]      │  │ Splitter [      ▾]  Port [  ▾]       │
│ PPPoE user      [            ]       │  │ Lokasi  [lat] [long] [Gunakan GPS]   │
│ PPPoE password  [            ]       │  └──────────────────────────────────────┘
└──────────────────────────────────────┘
                                                                  [Batal]  [Otorisasi]   ← brand, kanan bawah
```
- Dua kolom sejajar atas (Layanan kiri, Pelanggan kanan); label di kiri input, lebar label 112px.
- Field PPPoE hanya muncul bila Mode WAN = PPPoE; field Mode WAN hanya bila Routing.
- Validasi inline di bawah field, satu baris. Wajib ditandai `*` saja, tanpa teks "wajib diisi" di awal form.
- Setelah klik Otorisasi: tombol jadi status job ("Mengirim ke OLT…"), lalu pindah ke Detail ONU.
- Mobile: satu kolom (Layanan dulu), label di atas input, tombol Otorisasi penuh lebar sticky di bawah layar (navigasi bawah tidak tampil di halaman ini).
- Tahap 6 (2026-11-29, redesign simple-modern): baris preset adalah baris utilitas yang tenang (latar sunken, jarak 24px ke identitas), bukan panel ketiga; identitas ONU memakai serial semibold ink, sisanya muted mono; pasangan Splitter/Port dan Latitude/Longitude masing-masing punya label grup kecil ("Splitter", "Koordinat") dengan jarak antar grup 24px; footer mobile memakai latar halaman (`bg-app`) dengan garis atas sebagai pemisah; "PPPoE password" tanpa `*` karena opsional (schema hanya mewajibkan username saat Routing + PPPoE); Mode ONU tetap dropdown (radio dilewati, menunggu keputusan user).

### 12.5 Configured `/configured`

```
Configured                                                       [Sync pelanggan] [Export CSV]
[⌕ Nama, SN, alamat, PPPoE…      ]  [OLT ▾][Board ▾][Port ▾][Status ▾][Sinyal ▾][Tipe ▾][Profile ▾][VLAN ▾][Zone ▾][Splitter ▾]  Reset
Status: Offline ✕   Zone: [nama] ✕                                                     ← chip filter aktif
┌───────────────────────────────────────────────────────────────────────────────────────────────┐
│ ☐  Status       Nama pelanggan   SN        OLT · PON        VLAN  Splitter  Zone   Rx ONU    Rx OLT  │
│ ☐  ● Online     …                [SN]      [OLT] · 1/2/3:7   100   …         …      ▮ -22.1   -24.0  │
└───────────────────────────────────────────────────────────────────────────────────────────────┘
3 dipilih   [Reboot] [Ubah speed] [Pindah zone]                     ← bar aksi massal muncul di bawah, sticky
1–50 dari 4.849                                   « ‹ 1 2 3 4 5 › »    Tampilkan [50 ▾]
```
- Filter multi-pilih berbentuk tombol dropdown kecil sebaris; dropdown berisi checkbox + kotak cari. Tombol berubah jadi `Status · 2` saat aktif. Filter langsung diterapkan (tanpa tombol Terapkan) dan tersimpan di URL.
- Select-all ada di header kolom pertama, bukan di bawah tabel; di desktop, filter di luar OLT/Status disembunyikan di balik satu disclosure "Filter lainnya"; chips + Reset tetap menjadi catatan filter aktif. Saat dibuka, ketujuh filter lanjutan berkumpul dalam satu panel berbingkai tipis berjudul kecil "Filter lainnya".
- Baris diklik = buka Detail ONU (tidak perlu tombol Detail per baris).
- Kartu mobile baris 3 = OpticalBadge (dot + angka dBm, tanpa bar segmen) + "Terlihat {waktu}" (Zone pindah ke halaman detail).
- Mobile: cari penuh lebar + tombol **Filter** (bottom sheet berisi semua filter); daftar kartu §12.9.
- Bar aksi massal memakai `shadow-overlay` (bukan `shadow-modal`, yang hanya untuk dialog). Tombol **Hapus** dipisah visual ke ujung kanan bar, terpisah dari Reboot, Resync config, Nonaktifkan, dan Batal pilih.
- Pagination memakai komponen bersama `Pagination` (`components/ui/Pagination`): jendela geser 5 nomor — `« ‹ 1 2 3 4 5 › »`, halaman aktif solid brand, nomor lain quiet, panah secondary; di bawah 768px dua baris (panah di atas, nomor di bawah). Berlaku sama di Logs dan tab ONU OltDetail; jangan tulis pager inline lagi.
- Nota hasil job bulk tampil sebagai baris status sendiri: kotak `rounded-md` + teks semibold, `role="status"`, bernada warn bila ada job yang gagal.

### 12.6 Detail ONU `/onu/:id`

```
← Configured
[Nama pelanggan]   ● Online   [SN] · [OLT] · 1/2/3:7                  [↻ Cek ulang]  [Aksi ▾]
┌ Sinyal ───────────────────────────────────────────┐ ┌ Pelanggan ─────────────── Edit ┐
│ Rx ONU ▮ -22.1   Rx OLT -24.0   Tx 2.3   Jarak 1.8 km│ │ Kontak, Alamat, Zone,          │
│ [ 24 jam | 7 hari | 30 hari ]                       │ │ Splitter · port, External ID,  │
│ ▁▂▂▃▃▂▂▁▁▂▃▃▂  (grafik Rx, ambang sebagai garis putus)│ │ Lokasi (link peta)             │
│ Uptime 12h 4m · Offline terakhir: LOS, 2 hari lalu  │ ├ Perangkat ─────────── Edit ┤
└─────────────────────────────────────────────────────┘ │ Tipe ONU, Preset, Diotorisasi  │
                                                        └────────────────────────────────┘
Status | Running config | Info software | Speed | Mode | Ethernet | WiFi · Segera | TR-069 · Segera
┌──────────────────────────────────────────────────────────────────────────────────────┐
│ (isi tab)                                                                            │
└──────────────────────────────────────────────────────────────────────────────────────┘
```
- Kolom kiri 2/3, kanan 1/3. Panel kanan bertumpuk dalam satu kartu dengan pemisah jarak, bukan garis.
- **Aksi ▾** (kanan atas) berisi kelompok: Reboot, Resync config · Ubah speed, Ubah VLAN, Replace ONU, Nonaktifkan · Restore factory, Hapus (merah, konfirmasi ketik SN). Item yang tidak boleh untuk peran User disembunyikan.
- Tab = teks + garis bawah 2px `--brand` di tab aktif; tab terpilih tersimpan di URL (`?tab=ethernet`).
- Running config: blok mono `--bg-sunken`, tombol **Salin** di pojok kanan atas.
- Strip identitas satu baris di atas blok Status: nama pelanggan, status, chip SN, link OLT · PON (ini yang dimaksud wireframe di atas; judul halaman yang disembunyikan sebelumnya diganti strip ini).
- Kartu Rx memakai `text-metric` (bukan ukuran di luar token) dan segmen signal bar di bawah angka; grafik Rx memberi label garis ambang di gutter/keterangan dan menampilkan nilai terakhir + waktunya; grafik LIVE memakai sumbu waktu nyata, frame seperti grafik histori, dan memutus garis bila gap > 2× interval poll; pita status memakai `radius-sm`, merah dipecah (LOS/dying-gasp = down, offline/lainnya = warn) dan menampilkan downtime terpanjang + waktunya; field yang belum terbaca ditulis sekali per section ("—" per baris), bukan per baris.
- Mobile: header jadi dua baris (nama + status; SN · port), kolom bertumpuk (Sinyal → Pelanggan → Perangkat), tab jadi scroll horizontal, Aksi jadi tombol penuh lebar sticky di bawah yang membuka bottom sheet. Bar sticky mobile hanya berisi aksi rutin Reboot dan Resync config + anchor "Semua aksi"; aksi destruktif tidak pernah di bar sticky.
- Tahap 5 (2026-11-29, redesign simple-modern): navigasi jangkar 11 section di atas halaman (Status, Identitas, Jaringan, Diagnostik, Trafik, Sinyal, Profil, Port, WiFi, Layanan, Aksi), link ke `#id` section yang sama, bukan sticky, tiap section `scroll-mt-16` supaya judul tidak tertutup header 64px. Judul section `text-lg font-semibold text-ink`; padding section/kartu 20px (`p-5`, Precision Utility 2026-12-01); judul kartu kecil (Panel) tetap uppercase mikro. Label Indonesia: tombol "Get Status" (dikembalikan 2026-11-30 atas perintah pemilik; sempat "Status" sejak Tahap 5), toggle "LIVE", baris "Kecepatan upload". Sumbu Y RxChart dilonggarkan (padding 2,5 dBm) supaya nilai min/maks legenda tidak terpotong; label sumbu grafik 11px. Tombol Reboot dan Resync config memakai varian `destructive` (rose; membalik resolusi #1 §15.2, lihat §15.8). Pensil edit selalu terlihat redup (opacity 60%). Baris Sektor disembunyikan (nilainya selalu None, keputusan #8). Class `shadow-xs` no-op dibersihkan dari halaman ini.
- Tahap 4 SmartOLT (2026-11-30): header Block dan Section kartu memakai `SectionHead` (tile ikon 32px); header Trafik memakai `SectionHead` dengan rentang di kanan; Diagnostik tetap h2 literal (subjudul di kolom 140px kiri, lihat §13); header modal aksi ONU memakai tile ikon 32px + subjudul identitas bila modal sudah menampilkan identitas itu.

### 12.7 Detail OLT `/olt/:id`

```
← OLT Management
[Nama OLT]   ● Terhubung   [IP] · [vendor model]                              [↻ Refresh status]
Monitoring | VLANs | Konfigurasi | Daftar ONU
```
- **Monitoring**: strip 5 sel (Uptime · CPU · RAM · Suhu · ONU on/total); di bawahnya dua tabel berdampingan: Kartu/board (kiri) dan PON port (kanan: port, status, ONU, Tx). Bar metric menganimasikan lebar seperti UsageBar; Suhu tidak punya bar persentase (hanya angka), Uptime tidak merender track kosong.
- **VLANs**: tabel VLAN + tombol **Tambah VLAN** di baris judul tab; panel Port uplink di bawahnya berupa matriks port × (Tagged/Untagged/None) dengan satu tombol brand **Simpan ke OLT**. Port uplink menampilkan kata penuh Tagged/Untagged di desktop; mobile hanya hitungan port, detail di drawer Ports.
- **Konfigurasi**: form dua kolom (Koneksi CLI kiri · SNMP kanan), Pemilik di atas form (hanya Superadmin), tombol brand **Simpan & verifikasi** kanan bawah. Password tampil kosong dengan placeholder "Tidak diubah". Nilai CLI menampilkan `ssh://user@host:port` dengan password dihilangkan seluruhnya, bukan `user@:`.
- **Daftar ONU**: tabel ringkas + tombol **Buka di Configured** (juga sebagai aksi di empty state). Tab aktif tersimpan di URL, tab bar sticky `top-16` di bawah header 64px dengan latar `bg-surface` penuh supaya konten yang lewat di bawah tidak tembus, dan label Daftar ONU menampilkan hitungannya.
- Tab VLANs & Konfigurasi tidak dirender untuk User.
- Tahap 5 (2026-11-29, redesign simple-modern): kelima tab memakai kepala seragam `TabHead` (judul kecil uppercase muted di kiri + aksi di kanan): Monitoring + Refresh, VLAN + Tambah VLAN, Interfaces + Baca ulang, Konfigurasi (tanpa aksi), Daftar ONU + Buka di Configured. Pesan error VLAN memakai pola "penyebab + tindakan" ("Gagal memuat VLAN: {pesan}. Periksa koneksi ke OLT lalu coba lagi.") dengan tombol Coba lagi. Catatan drawer VLAN masing-masing satu kalimat (edit dan tambah). "Tambah VLAN" tetap brand: aksi submit/drawer, bukan aksi berbahaya. Kartu mobile Interfaces memakai 3 baris berlabel kecil (Media · PVID / Speed · Duplex / Admin · Auto nego). Dilewati (selisih spek, patokan kode keputusan #2): sel kelima "ONU" di Monitoring, tab Konfigurasi read-only, dan VLAN drawer vs matriks.

### 12.8 Settings (pola sama untuk semua sub-menu)

```
OLT Management                                                            [+ Tambah OLT]
[⌕ Cari…]  [filter relevan ▾]
┌──────────────────────────────────────────────────────────────────────────────────────┐
│ tabel                                                                                │
└──────────────────────────────────────────────────────────────────────────────────────┘
```
- Satu pola untuk OLT Management, User Management, ONU Types, Splitters & Zone, Speed Profile, VPN, TR-069: **judul + satu tombol tambah di kanan, cari/filter, tabel**.
- Tambah/edit membuka **drawer kanan 480px** (bukan modal tengah, bukan halaman baru), tombol Simpan sticky di bawah drawer. Pengecualian: edit Splitter memakai halaman sendiri karena memuat tabel ONU terpasang.
- Kolom per tabel mengikuti PRD §3.4.8–§3.4.14. Kolom "Pemilik" di OLT Management hanya dirender untuk Superadmin.
- Splitters & Zone: dua tab di bawah judul (Splitter | Zone). Speed Profile: pemilih OLT di kiri baris filter + tab Download | Upload.
- Kolom "Penggunaan" splitter: teks mono `5/8` + bar 48×4px (pola sama dengan signal bar).
- Hapus = item di menu baris, konfirmasi dialog kecil; bila diblok (masih dipakai), tombol tetap ada dan dialog menjelaskan sebabnya dalam satu kalimat. Tombol Hapus baris memakai varian `danger` (border merah), bukan `dangerSolid`.
- Empty state tabel berisi tombol tambah yang sama dengan tombol di baris judul (`emptyAction` TableCard). Input cari memakai `aria-label` yang sama dengan placeholder.
- Tab Splitters (Splitter | Zone | Preset) dan Speed Profile (Download | Upload) ditulis ke URL (`?tab=`, default dihapus dari URL) dengan semantik tab (`role="tab"`/`aria-selected`); tab Zone dan Preset punya input cari seperti tab Splitter. Filter PON type di ONU Types ditulis ke URL (`?pon=`).
- OLT Management: "OLT Detail" memakai teks tenang (`quiet`) seperti aksi baris lain; label kredensial "Community SNMP (baca)" / "Community SNMP (tulis)"; "Pemilik utama" tampil sebagai teks statis, bukan field. User Management memakai `TableCard` seperti halaman settings lain (windowing ikut); modal "Password sementara" memakai badan `bg-sunken`. ONU Types: checkbox (CATV, "Izinkan custom profile", Aktif) dibungkus `Field`; CATV memakai dot + "Ya"/"Tidak" seperti Status. Splitters: label tab Preset "Tipe ONU"; drawer edit Splitter memakai `wide` (760px) supaya tabel ONU terpasang muat; catatan validasi preset satu kalimat. Speed Profile: nota error memakai `text-down` + `role="alert"`; tombol "Simpan ke OLT" yang disabled membawa `title` "Pilih OLT dulu"; kolom speed menampilkan kbps mentah di `title` hover. Graph Data: judul kartu `text-base font-semibold`; seksi Retensi dan Hapus manual berjarak 24px; retensi yang dipersingkat meminta konfirmasi ("Ubah retensi ke {n} hari? Data lebih lama dari itu akan dihapus."); tanpa ikon dekoratif di judul kartu; peran Superadmin pada field ID OLT terhapus dipisah ke catatan kecil; teks kosong "Belum ada data histori." tampil di bawah statistik bila 0 baris.
- `autoFocus` di semua drawer settings hanya di desktop lewat `lib/desktopFocus.ts` (`shouldAutoFocus()`).
- Mobile: tabel jadi kartu, drawer jadi bottom sheet penuh layar.

### 12.9 Log `/logs`

```
Log
[⌕ Cari…]  [Kategori ▾] [OLT ▾] [User ▾] [Tanggal ▾]
┌──────────────────────────────────────────────────────────────────────────────────────┐
│ Waktu           User    OLT      ONU     Kategori     Keterangan             Hasil    │
│ 23 Okt 14:01    …       …        [SN]    Otorisasi    …                      Sukses  │
└──────────────────────────────────────────────────────────────────────────────────────┘
```
Baris diklik = drawer kanan: command yang dikirim + respons perangkat (blok mono, password `[REDACTED]`). Tanpa tombol hapus log. Log memakai `TableCard` seperti halaman daftar lain; kolom Waktu menampilkan waktu absolut WIB (relatif hanya baris sekunder di kartu mobile); blok kode detail memakai `bg-sunken` + mono seperti permukaan CLI lain.
- Judul halaman "Log" (bahasa Indonesia). Label menu "Logs" di header belum diubah, menunggu keputusan.
- Judul dialog detail memetakan `action` mentah backend ke label Indonesia yang sama dengan judul modal asalnya ("Perbarui VLAN terpasang", dst.); aksi tanpa modal asal memakai string mentahnya apa adanya.
- Empty state filter berisi tombol **Hapus filter**; empty state kosong data tidak berisi tombol itu.
- Ketujuh kontrol filter berkumpul dalam satu panel berjudul kecil "Filter": panel berbingkai tipis di desktop, kepala lipat `MobileFilterHead` di mobile.

### 12.10 Kartu mobile (pola semua tabel di < 768px)

```
┌─────────────────────────────────────┐
│ [Nama pelanggan]            ● Online │  ← baris 1: identitas + status
│ [SN] · [OLT] 1/2/3:7                 │  ← baris 2: mono, --text-muted
│ ▮ -22.1 dBm    VLAN 100    [Zone]    │  ← baris 3: angka penentu keputusan
└─────────────────────────────────────┘
```
Sejak bahasa tabel berbasis pembatas 2026-10-29 (§8): bukan lagi kartu berkotak — baris daftar tanpa bingkai/latar/shadow sendiri dan tanpa tinggi minimum, padding vertikal `py-3`, dipisah pembatas `divide-y`; seluruh baris bisa diketuk. Maksimal 3 baris; data lain ada di halaman detail. Nilai penentu yang wajib bertahan di kartu: Configured = Rx + Terlihat; Unconfigured = Terlihat (plus Pertama bila muat); Kartu OLT = Port · CPU · RAM (HW/SW sengaja dihilangkan, itu data halaman detail).

## 13. Pola interaksi

| Pola | Aturan |
|---|---|
| Aksi ke OLT | Tombol berubah jadi status job inline: `Menunggu…` → `Mengirim ke OLT…` → `Selesai` (hijau, 3 detik) / `Gagal: [pesan OLT]` + **Coba lagi**. Tidak ada optimistic update. Status job tampil di tempat aksi ditekan (baris yang diklik), bukan hanya di atas halaman |
| Toast | Hanya untuk hasil job yang selesai saat user sudah pindah halaman. Kanan bawah, maks 3, hilang 5 detik, kecuali gagal (tetap sampai ditutup). Timer auto-dismiss dijeda saat hover/fokus di kartu toast, dilanjutkan saat keluar; tombol tutup × yang sama di semua jenis toast; animasi keluar fade 200ms (`motion-fade`) + tunda-unmount 200ms |
| Konfirmasi | Dialog kecil 400px: judul = aksi + target ("Reboot [SN]?"), satu kalimat dampak, tombol aksi di kanan. Aksi berbahaya: ketik SN/nama |
| Drawer | Dialog TENGAH seperti modal (dulu kanan 480px — diubah atas permintaan user 2026-10-28 supaya semua pop up seragam di tengah), `shadow-modal`, `Esc` menutup, perubahan belum disimpan = konfirmasi. Form konfigurasi perangkat selalu dibuka dengan nilai saat ini; bila nilai saat ini tidak tersedia, tampilkan ringkasan nilai saat ini di atas form, bukan form default kosong — dan jangan pernah mengarang nilai yang belum dibaca. Pengecualian jujur untuk port Eth/WiFi: perangkat tidak terbukti mengirimkan mode/VLAN port lewat running-config yang tersedia, jadi "nilai saat ini" di modal dan di seksi Port Detail ONU adalah **terakhir ditulis Nexfiber** (`onus.port_configs`, dihapus saat restore-factory) dan selalu dilabeli begitu; bila belum pernah ditulis, modal tetap membuka default dengan ringkasan "belum dibaca" |
| Bottom sheet | Di bottom sheet, aksi destruktif tidak pernah menjadi tombol pertama; urutan dari atas: aksi utama, batal, lalu aksi destruktif |
| Setelan instan | Setelan yang langsung berlaku menampilkan status Tersimpan; perubahan yang memperpendek retensi meminta konfirmasi |
| Loading | Skeleton baris di tabel; tombol yang ditekan menampilkan spinner 14px di dalam tombol, label tetap (prop `busy` di `Button`, satu tempat: spinner `CircleNotch` 14px di kiri label, dipakai tombol aksi `ModalShell`/`DrawerShell`/`ConfirmShell`) |
| Auto-refresh | Dashboard & Configured 60 detik, berhenti saat tab tidak aktif. Teks "Diperbarui 14:02" di baris judul, tanpa animasi |
| Shortcut | `⌘K/Ctrl+K` cari global · `/` cari halaman · `j/k` pindah baris · `Enter` buka · `Esc` tutup |

**Tahap 6 (2026-11-29, redesign simple-modern), pola modal ONU:** `autoFocus` hanya di desktop, lewat satu helper `lib/desktopFocus.ts` (`matchMedia` lebar ≥1024px + pointer presisi), dipakai `Select`/`Radios`/`VlanMulti` di `ModalShell` serta `ConfirmActionModal` dan `AuthorizeOnu`; judul aksi Indonesia satu sumber di `lib/actionTitles.ts` (dipakai dialog detail Log dan dialog status job "Job {label} #{id}", kind tak dikenal tetap mentah); dialog "Segera" memakai "Mode ONU (Segera)" / "IPTV (Segera)" tanpa em dash; judul resync "Sinkron ulang konfigurasi"; "Nonaktifkan VoIP" memakai `destructive` (rose) seperti Disable; "Hapus setelan WiFi" memakai varian `danger` (border) supaya hanya "Simpan" yang solid di footer; body konfirmasi memakai `text-ink`, isyarat bahaya dibawa tombol saja; "SN saat ini" tampil sebagai teks mono statis; dialog lebar (`wide`) 760px; teks detail job 13px `text-ink`; error MoveModal berisi tombol "Coba lagi" (refetch daftar PON); teks kegagalan `OltSyncProgress` yang di-truncate memakai atribut `title` berisi pesan penuh, dan baris progres memakai padding horizontal `px-3.5` seperti sel tabel; waktu relatif ditulis "5 mnt" / "2 jam" / "3 h".

**Tahap 4 SmartOLT (2026-11-30), pola header modal & section:** `ModalFrame`/`ModalShell`/`DrawerShell` menerima prop opsional `icon` + `subtitle`; bila salah satu diisi, header memakai tile ikon 32px + judul text-lg + subjudul 12px muted; bila keduanya kosong, header lama dipertahankan. `ConfirmShell` tidak memakai pola ini. Ikon Phosphor 16px di tile tint fiber. Subtitle hanya identitas yang memang sudah ditampilkan modal itu (SN mono di replace-sn, PON slot/port di move); jangan mengarang identitas baru. `SectionHead` = tile ikon 32px + judul text-lg + konten kanan opsional; dipakai semua kepala section utama. Pengecualian: header Diagnostik OnuDetail tetap h2 literal karena subjudulnya berada di kolom 140px kiri, bukan di bawah judul.

## 14. Checklist sebelum halaman dianggap selesai

- Sesuai wireframe §11–§12 (posisi, kesejajaran, isi).
- Desktop ≥ 1280px (header), tablet 768–1023px dan HP 390px (navigasi bawah) sudah dicek, termasuk Chrome Android, tanpa scroll horizontal di level halaman.
- Terang dan gelap sudah dicek.
- State kosong, loading, error, sebagian gagal ada.
- Menu & aksi yang tidak boleh untuk peran aktif tidak dirender.
- Tanpa teks penjelas panjang, popup bantuan, garis pemisah berlebih, penomoran berulang, emoji.
- Bisa dipakai penuh dengan keyboard, fokus terlihat.
- Motion sesuai token §2.1 (durasi/easing tepat, sekali per kemunculan, tidak ada loop), properti animasi hanya `opacity`/`transform`, `prefers-reduced-motion: reduce` sudah diuji (motion hilang, layout tetap sama).

## 15. Adopsi Base Design System vibekoding (2026-10-31)

Diadopsi **pola, kontrak interaksi, dan skala peran** — bukan nilai hex warna. Warna tetap 100%
palet Nexfiber §3 (instruksi user). Pemetaan peran: primary → `--brand`, aksi komit → `--brand`, aksi berbahaya → `--destructive`, status → `--st-*`, latar/teks/border → token netral. (Aksen ekspresif `--teal-glow` dari pemetaan lama dihapus Tahap 3; penanda nilai berubah kini memakai tint latar.)
Skala primer 50–900 vibekoding tidak diwajibkan; token peran tunggal yang sudah teruji kontras cukup.

Pola yang diadopsi (komponen di `frontend/src/components/ui/`, pola di halaman):
- **Toast** (`ui/Toast.tsx`, `ToastProvider` di `Layout`): DESIGN §13 — maks 3, sukses/info hilang 5 detik,
  error menetap sampai ditutup; desktop kanan bawah, mobile di atas bottom nav
  (`calc(64px + env(safe-area-inset-bottom) + 12px)`).
- **Switch** (`ui/Switch.tsx`): 48×28px, knob 22px, geser 20px, 200ms; track off `--border-strong`,
  on `--brand`; `role="switch"`. Track membulat penuh adalah kebutuhan fungsi, bukan pill.
- **Filter collapsible mobile** (`ui/MobileFilterHead.tsx`, vibekoding §3.3): kepala "Filter · N aktif"
  + chevron, `aria-expanded`; panel berisi kontrol filter halaman yang sama persis (DRY).
  Desktop tidak berubah. Dipakai di Configured.
- **Judul diketuk di mobile** (vibekoding §3.5): info "Diperbarui …" / "Poll OLT terakhir …"
  pindah ke panel lipat di bawah judul pada <768px (collapsed-first); desktop tidak berubah.
  Dipakai di Dashboard.
- **Input mobile 16px**: aturan global di `styles/index.css` (<768px) — cegah auto-zoom iOS.
- **Tangga bobot**: 800 hanya angka besar/H1 → 700 judul → 600 tombol/label/nama item → 400 body.
  Deviasi terkunci DESIGN §4 dipertahankan (text-metric 600, judul text-xl/text-lg 600).
- **Kontrak lipat**: ketuk judul → buka/tutup; ketuk link/tombol/input/checkbox di dalam item
  tidak memicu aksi baris (klik maupun keyboard); `aria-expanded` di-toggle.

Sengaja TIDAK diadopsi (Nexfiber menang): glassmorphism/blur (§7, §11.1) — kecuali top bar + backdrop modal yang diizinkan §15.5/§15.8, breakpoint lipat 768px (tetap <1024px wilayah sentuh, §9), top bar 60px vibekoding, skala 50–900. Badge pill dan font Inter DIBALIK 2026-12-01 (§15.8 butir 12 dan 3): badge status kini kapsul, font UI kini Inter Variable (body tetap 14px, bukan 16px). Signal bar 4px adalah motif identitas — tidak diubah.

### 15.1 Pengecualian tercatat (audit konsistensi 2026-10-31)

- **Label mikro diagram/grafik** (§4): `text-[9px]`/`text-[10px]` pada label diagram hardware
  (`OnuRearPanel`) dan label sumbu/keterangan grafik (`OnuDetail`) adalah pengecualian skala
  yang disengaja — di bawah skala pun tetap terbaca sebagai anotasi, bukan teks baca.
- **Amber di grafik — TIDAK ADA LAGI (aturan tegas 2026-10-29, commit 3fc5a55).**
  Amber dibersihkan total dari grafik/legend/marker: upload = `ink`, download = `brand`,
  OLT Rx = `ink`, legend konsisten dengan garis. Amber HANYA untuk semantik warning (redaman tinggi, penanda "perlu tindakan" seperti badge Unconfigured dan counter) — DIBALIK 2026-12-01 (§15.8 butir 2): amber bukan lagi warna aksi berbahaya; aksi berbahaya memakai `destructive` (rose); "Simpan", "Otorisasi", "Terapkan" memakai brand. Dilarang untuk ikon, link, grafik, legend, marker dekoratif, teks peringatan UI
  (memakai `--st-warn`), atau badge informatif.
- **`Bar` usage ≥100%** (§3): memakai `bg-down` sebagai enkoding peringatan data di sel yang sama
  dengan angkanya — bukan state perangkat.
- **Meta `theme-color`** (`lib/theme.ts`): hex literal dapat diterima — atribut meta butuh nilai
  literal; nilainya sama dengan `--bg-surface` kedua tema.
- **LED diagram hardware** (`OnuRearPanel`): `rounded-full` adalah pengecualian — diagram
  hardware tidak dicakup sistem radius §6.
- **Dua bobot border kartu**: `Panel` memakai hairline `border-line/60` (§6 de-boxing),
  `TableCard`/`Section` memakai `border-line` penuh (§8) — keduanya keputusan tercatat.
- **`dangerSolid` memakai token `text-on-down`** (Tahap 2; dulu `dark:text-on-fiber`
  sebagai pengganti sementara saat token `on-down` belum ada. Pengecualian itu
  kini ditutup karena token `on-down` sudah ada sejak Tahap 1).
- **Follow-up (bukan temuan)**: `useToast()`/`Switch` sudah tersedia (Toast terpasang di Layout)
  tetapi belum dipakai di alur nyata. Pemakaian toast §13 butuh pelacakan origin job
  (hanya toast bila user sudah pindah halaman) — itu fitur baru, di luar cakupan audit ini.

### 15.2 Resolusi redesign simple-modern (2026-11-29)

Keputusan §6 laporan `ANALISIS-SIMPLE-MODERN-2026-11-29.md`, diputuskan tanpa
menunggu user atas perintah user 2026-11-29 16:26 WIB. Arah: "framed-sheet"
(ground `#f4f7f5`, fiber `#0F5C4A` tetap, amber `#B4540A` hanya aksi berbahaya,
IBM Plex tetap, body 14px, radius kartu 8px / kontrol 6px / lembar 16px, top
bar 48px + lembar putih inset 8px tanpa shadow, tanpa sidebar, TableCard
dipertahankan, SignalBar + StatusBadge dipertahankan, `shadow-xs` kartu
dihapus, motion Corporate dipertahankan).

1. **#1 Amber, pilihan B.** "Simpan" tetap fiber; amber hanya aksi berbahaya
   yang langsung terlihat (Reboot, Resync, Disable, Pindah, Restore factory,
   Hapus) + penanda "perlu tindakan". "Otorisasi" dan "Terapkan" memakai
   fiber. Lihat §3 (diperbarui) dan §15.1 butir amber (diperbarui).
2. **#2 Patokan 1:1 = kode yang ada.** Selisih spek adalah pekerjaan fitur
   terpisah, bukan redesign.
3. **#3 Sidebar ditolak.** Tetap top bar + lembar (AGENTS.md mengunci
   header atas).
4. **#4 Header tabel sentence-case**, 12-13px, tanpa fill.
5. **#5 Densitas medium arah**: body 14px, baris 48px, padding 24px.
6. **#6 TableCard lembut §8 dipertahankan.**
7. **#7 OnuDetail memakai navigasi jangkar** di atas halaman scroll.
8. **#8 Baris Sektor (selalu None) disembunyikan** di identitas OnuDetail.
9. **#9 Cari ditambah di tab Zone/Preset** Splitters (pola table-filter-bar).
10. **#10 Kaki identitas duplikat di Lainnya dihapus.**
11. **#11 Judul "Log"** (bahasa Indonesia).
12. **#12 Entrance motion dipertahankan** (Corporate, halus).

Tahap -1 (install 3 skill GitHub §4.1 laporan) DILEWATI: hasil fetch browser
atas SKILL.md ketiganya gagal pemeriksaan keamanan runtime, sehingga konten
hasil fetch tidak boleh diproses, disalin, atau diinstal. Tahap 1-7 berjalan
dengan skill yang sudah terinstal.

### 15.3 Bahasa desain SmartOLT (2026-11-30)

Keputusan pemilik 2026-11-30 18:46 WIB atas analisis
`ANALISIS-BAHASA-DESAIN-SMARTOLT-2026-11-30.md` (jawaban tertulis atas 8
pertanyaan). Arah: "SmartOLT diterjemahkan ke Nexfiber" — pola dan ritme
SmartOLT (kartu KPI, tile ikon, sinyal interaktif, aktivitas berikon, modal
berheader) diterjemahkan ke token Nexfiber, disaring anti-slop.

1. **D1 Dark mode penuh, pilihan B.** Tema gelap diterapkan penuh (token gelap
   §3 yang sudah didefinisikan sejak lama akhirnya diaktifkan), tombol toggle
   di top bar (siklus Sistem → Terang → Gelap, sesuai §3 dan §11), tersimpan
   per browser (localStorage), diterapkan saat load sebelum paint (tanpa
   kedip), default awal Sistem. Berlaku di semua halaman termasuk Login/Setup.
2. **D2 Header tabel UPPERCASE, pilihan B. MEMBALIKKAN keputusan terkunci #4
   (§15.2, sentence-case, 29 Nov).** Pemilik memutuskan sendiri pembalikan
   ini. Semua header tabel memakai huruf besar `uppercase tracking-wider`
   11px semibold muted. Label kartu KPI juga uppercase (bukan header tabel,
   jadi tidak pernah melanggar aturan ini). Keputusan ini final: jangan ada
   agen yang mengembalikan header tabel ke sentence-case tanpa perintah
   pemilik. §4 dan §8 diperbarui mengikuti keputusan ini.
3. **D3 Radius kartu konten 16px, pilihan B.** Kartu KPI dan Panel memakai
   radius 16px (`radius-card`, sama dengan `radius-sheet`). TableCard tetap
   8px (`radius-lg`).
4. **D4 Densitas lapang hanya baris kartu KPI, pilihan B.** Baris kartu KPI
   memakai padding 20px dan angka 30px bold; tabel tetap padat (baris 48px).
5. **D5 Top bar 64px, pilihan B (REVISI 2026-11-30 18:54 WIB, menggantikan pilihan A "tetap 48px" yang diputuskan 18:46 WIB).** Hanya tingginya yang berubah: header desktop dan mobile header di `Layout.tsx` 64px (menu dan tombol toggle tema tetap terpusat vertikal, tanpa elemen baru). Tanpa pill status sistem. **DIBALIK §15.5 (2026-11-30): top bar 56px sticky z-30 dengan glass, pill status Live Worker/OLT diizinkan.**
6. **D6 Seluruh aplikasi sekaligus, pilihan B.** Dashboard, daftar, detail,
   modal, settings, login — satu pengerjaan.
7. **D7 Brand tetap fiber `#0F5C4A`, pilihan A.** Bukan indigo SmartOLT.
8. **D8 Install skill `dashboard-design`, pilihan A.** Diinstal 2026-11-30
   lewat git clone ke `~/workspace/custom-skills/dashboard-design`
   (abdiraimov-otabek/dashboard-design-skill, MIT, 1.187 bintang) beserta
   `dark-mode-token-migration` (ever-just/agentskills, MIT) karena D1 = B.
   Skill `design-tokens` (plugin87) sengaja DILEWATI: token terang+gelap
   sudah didefinisikan di §3 dan `styles/index.css`; tidak ada sistem token
   baru yang dibutuhkan, dan plugin87 pernah dilewati dengan alasan tak
   tercatat.

Yang tetap terkunci dan tidak berubah oleh pengerjaan ini: tanpa CDN, tanpa
Lucide (Phosphor), tanpa gradient/glass/pulse, tanpa emoji, font tetap IBM
Plex Sans + Mono (self-host), amber tetap commit-only (resolusi #1), isi
tidak tambah/berkurang (kartu KPI hanya menyajikan ulang data yang sudah
ada).

### 15.4 Audit revisi desain (2026-11-30)

Spesifikasi pemilik `AUDIT-REVISI-DESAIN-2026-11-30.md` (§1–§6), dikerjakan
2026-11-30 oleh koordinator + 10 agen (tahap §1, §2, §3, §4, §5A–§5E,
susulan bentuk sinyal). Audit ini MENANG atas bagian DESIGN.md yang
bertentangan di bawah; tiap penimpaan dicatat eksplisit di sini supaya agen
berikutnya tidak "mengembalikan" nilai lama.

**Terjemahan wajib (spec bertentangan dengan aturan terkunci, diterapkan
terjemahan, bukan harfiahnya):**
1. Google Fonts (Poppins/Montserrat/JetBrains Mono) TIDAK dimuat (tanpa CDN).
   Peran font: Poppins → IBM Plex Sans (judul), Montserrat → IBM Plex Sans
   (isi), JetBrains Mono → IBM Plex Mono (angka teknis). `.font-mono-num` =
   Plex Mono + tabular-nums, dipakai di semua angka teknis.
2. Modal backdrop `backdrop-blur-xs` → HAPUS blur (tanpa glass); dipakai
   `bg-black/60`. **DIBALIK §15.5 (2026-11-30): backdrop frosted
   `bg-slate-950/55 dark:bg-slate-950/75 backdrop-blur-sm` menggantikan
   `bg-black/60` tanpa blur; glass hanya diizinkan di backdrop modal dan
   top bar.**
3. "Dot live pulse" kartu KPI → dot STATIS (tanpa pulse).
4. "Sidebar & Mobile Drawer" → Nexfiber TIDAK punya sidebar (keputusan
   terkunci #3). Pembaruan token diterapkan ke nav atas + nav bawah mobile
   yang sudah ada; sidebar tidak dibuat. **DIBALIK SEBAGIAN §15.5
   (2026-11-30): mobile drawer DIIZINKAN; sidebar desktop tetap tidak ada.**

**Token (§1, nilai spec apa adanya, token lama jadi alias):** `--bg-canvas`
`#f6f8f7`/`#0b1210`, `--bg-surface` `#ffffff`/`#111b18`, `--bg-subtle`
`#eff3f1`/`#182622`, `--border-subtle` `#dfe6e2`/`#22332e`, `--border-strong`
`#c8d3cd`/`#2e453e`, `--text-primary` `#10211b`/`#edf4f1`, `--text-secondary`
`#485b54`/`#a7bab3`, `--text-muted` `#70837c`/`#728880`, `--brand-primary`
`#0F5C4A`/`#10b981`, `--brand-hover` `#0b4739`/`#34d399`, `--brand-soft`
`#e6f2ef`/`rgba(16,185,129,0.14)`, `--brand-text` `#0F5C4A`/`#34d399`.
Perubahan nilai lama yang mencolok: ground terang `#f4f7f5` → `#f6f8f7`,
ground gelap `#131412` → `#0b1210`, fiber gelap `#4fb79b` → `#10b981`
(brand gelap kini emerald; teks di atasnya wajib token `--on-fiber`
`#131412`, BUKAN putih — putih di atas `#10b981` hanya 2.54:1).
`--radius-xl: 12px` ditambahkan ke tema. `bg-subtle` (utility `@utility`)
TIDAK mendukung modifier opasitas; untuk 60% pakai
`bg-[var(--bg-subtle)]/60`.

**Hue sinyal BERUBAH (mencolok, §1.3):** Good `#10b981`, Fair cyan
`#06b6d4` terang / `#22d3ee` gelap, Weak `#f59e0b` / `#fbbf24`, Critical
`#f97316` / `#fb923c`, LOS `#ef4444` / `#f87171` (token `--signal-*`,
`RX_BUCKETS` di `data.tsx`). Fair dan Weak yang sebelumnya satu warna
(`--st-warn`) kini berbeda. Token status `--st-*` TIDAK berubah — dipakai
badge status, bukan bucket sinyal. Warna sinyal hanya untuk fill/dot/bar;
sebagai TEKS di tema terang semuanya gagal AA (good 2.54:1, fair 2.43:1,
weak 2.15:1, critical 2.80:1, LOS 3.76:1 di atas putih) — teks angka sinyal
tetap memakai token status (`text-up`/`text-warn`/`text-down`).

**Penimpaan atas keputusan lama (audit menang):**
- TableCard kini `rounded-xl` (12px) + `shadow-sm` (§3.1) — menimpa D3
  §15.3 (8px tanpa shadow).
- Header tabel ber-fill `--bg-subtle` (§3.2) — menimpa tanpa-fill Tahap 1.
- Hover baris `color-mix` `--brand-soft` 40% (§3.3) — menimpa 55%
  `--bg-sunken`.
- Header aplikasi latar `--bg-surface` + garis bawah 1px `--border-subtle`
  (§2) — menimpa §11 lama (`--bg-app` tanpa garis).
- Menu aktif: latar `--brand-soft` + teks `--brand-text` + aksen kiri 3px
  `--brand-primary` (§2) — menimpa garis bawah 2px fiber §11.
- Kartu "Kualitas sinyal" (kartu `rounded-2xl p-5`, stacked bar 12px, grid
  5 kartu kecil klikabel, §5A) — menimpa satu baris readout §12.2.
- `PageTitle` kini `font-bold` (§5A); `crud.input`/`filterInput` kini
  `bg-subtle`/`border-subtle`/`text-primary` (§4.2); theme-color meta
  gelap `#111b18` (`index.html` + `lib/theme.ts`).

**Peringatan kontras (nilai spec diterapkan apa adanya, di bawah AA —
dilaporkan, bukan diubah):** `--text-muted` terang 4.02:1 di putih, 3.77:1
di canvas (di bawah AA 4.5:1; hierarki terbalik: `--text-faint` 4.85:1
lebih gelap); `--border-strong` terang 1.54:1, gelap 1.71:1 (jauh di bawah
3:1 WCAG 1.4.11 — border input dan garis struktural sangat samar);
`--text-muted` gelap aman (4.65:1 surface, 5.01:1 canvas). **DIPERBAIKI
Tahap 3F 2026-11-30 (lihat §15.5):** `--text-muted` terang kini `#5f7168`
(5.19:1 putih, 4.86:1 canvas); `--border-strong` terang kini `#75867c`
(3.85:1 putih, 3.61:1 canvas) dan gelap kini `#557363` (3.37:1 surface,
3.63:1 canvas). `--text-muted` gelap tidak diubah (sudah AA).

**Audit §5C yang TIDAK diterapkan (keputusan pemilik terkunci, dijaga
`tests/onu-detail.check.mjs`):** TX ONU, Suhu, dan Voltase TIDAK tampil di
grid optik Detail ONU — check melarang `d.tx_power_dbm`,
`d.temperature_c`, `d.voltage_v`, `d.mac_address` dirender dan label
"Suhu"/"Tegangan" ada. Grid optik hanya berisi RX ONU, OLT RX, Jarak kabel.
Bila pemilik memang mau ketiganya tampil, keputusan itu harus diubah dulu
di `tests/onu-detail.check.mjs` dan komentar header OnuDetail. Firmware
OLT tetap di tab Konfigurasi (tidak diduplikasi ke grid Monitoring);
panel fisik tidak menggambar jack Wi-Fi (status Wi-Fi tetap di tabel WiFi).

**Lainnya:** `rounded-2xl`/`shadow-lg` harfiah tidak ada di tema yang
dibatasi token — dipakai padanan resmi `rounded-card` (16px) dan
`shadow-modal` (kartu auth). Deskripsi header settings ditulis sebagai
`<p>` per halaman (`PageTitle` tidak punya prop deskripsi). GraphData
tidak punya tombol tambah (bukan daftar) — tidak ditambahkan. `Setup.tsx`
tidak diubah (memakai `AuthCard` yang sama dengan Login).

### 15.5 Pembaruan desain (2026-11-30)

Spesifikasi `AUDIT-PEMBARUAN-DESAIN-NEXFIBER.md` (§4–§5, Tahap 3),
dikerjakan 2026-11-30. Bagian ini MENANG atas bagian DESIGN.md yang
bertentangan di bawah; tiap pembalikan dicatat eksplisit supaya agen
berikutnya tidak "mengembalikan" aturan lama. Yang tidak dibalik di sini
tetap berlaku: tanpa dependency baru, tanpa CDN/Lucide, tanpa emoji, tanpa
gradient, motion arketipe Corporate (§2.1), header tabel TIDAK PERNAH
sticky (DECISIONS.md 2026-10-29).

1. **Top bar 64px → 56px, sticky z-30 (membalik §15.3 D5).** Header
   desktop dan mobile di `Layout.tsx` kini `h-14` / 56px, `sticky top-0
   z-30`. Alasan: 64px (pilihan B D5, revisi 18:54 WIB) terasa berat dan
   memakan ruang vertikal konsol kerja; 56px adalah tinggi standar top
   bar audit §4.1. Menu dan tombol toggle tema tetap terpusat vertikal,
   tanpa elemen baru. Catatan untuk agen Layout: calc safe-area top bar
   mobile di `Layout.tsx` (`calc(4rem + env(safe-area-inset-top))`, §9)
   harus mengikuti 56px (`3.5rem`), bukan 64px.
2. **Glass DIIZINKAN di top bar (membalik larangan glass §15.3 penutup
   dan §15.4 butir 2).** Top bar memakai latar semi-transparan
   `bg-surface/80` + `backdrop-blur-md` serta garis bawah tipis
   `border-b border-border/60`, selaras terang dan gelap. Alasan:
   glass halus di top bar memberi kedalaman tanpa menambah elemen,
   mengikuti audit §4.1; larangan glass lama berasal dari era
   "tanpa glass" yang menolak efek dekoratif, bukan glass fungsional
   setipis ini. Glass TETAP DILARANG di tempat lain: kartu, panel,
   tabel, tombol, dan latar halaman tidak memakai blur/transparansi.
3. **Backdrop modal frosted (membalik §15.4 butir 2).** Satu backdrop
   terpadu untuk SEMUA modal: `bg-slate-950/55 dark:bg-slate-950/75
   backdrop-blur-sm` dengan fade 150ms `ease-out`, menggantikan
   `bg-black/60` tanpa blur. Alasan: blur halus memisahkan modal dari
   tabel padat data di belakangnya tanpa membuat layar terasa pekat;
   aturan "tanpa glass" §15.4 sudah ditimpa audit §4.2. Diterapkan di
   `ModalShell.tsx` (dan `crud.tsx` oleh agen Tahap 1); token generik
   dokumen diterjemahkan ke token Nexfiber yang sudah ada.
4. **Status pill Live Worker/OLT DIIZINKAN di top bar (membalik "Tanpa
   pill status sistem" §15.3 D5).** Indikator status koneksi/SSE yang
   tenang (titik kecil + tooltip, audit §4.1) boleh tampil sebagai pill
   di zona kanan top bar: hijau = worker & poller sehat, amber =
   tertunda (worker hidup dan ada job antre), merah = mati. Tanpa
   pulse. Klik = popover status (worker, job antre, poll terakhir).
   Alasan: operator NOC butuh melihat kesehatan worker/OLT tanpa
   membuka halaman lain; pill ini adalah status sistem nyata, bukan
   dekorasi.
5. **Mobile drawer DIIZINKAN (membalik sebagian §15.4 butir 4).**
   Navigasi mobile boleh memakai drawer; sidebar desktop TETAP TIDAK
   ADA (keputusan terkunci: navigasi desktop di header atas, §11).
   Alasan: drawer adalah pola navigasi mobile standar dan tidak
   melanggar "tanpa sidebar" yang dimaksudkan untuk desktop; penolakan
   lama menyatukan keduanya.
6. **Quick Search Cmd/Ctrl+K (audit §4.1).** Pemicu Quick Search ringan
   di zona tengah/kanan-tengah top bar (mencari SN / Nama Pelanggan
   cepat, shortcut `Ctrl+K` / `/`), tampil ringkas tanpa mendominasi
   lebar header. Hasil = command palette di tengah layar (lebar
   560px), dikelompokkan: ONU · OLT. Ini mengaktifkan rencana §11
   ("Bila palette sudah ada") yang sebelumnya menahan kolom cari
   sampai palette siap; kolom cari disabled yang terlihat bisa dipakai
   tetap dilarang.
7. **Perbaikan kontras (UX-06, Tahap 3F).** Dua token yang dilaporkan
   di bawah AA di §15.4 diperbaiki dengan palet tetap sama (hue
   dipertahankan, hanya nilai digelapkan/diterangkan):
   - `--text-muted` terang `#70837c` → `#5f7168`: 4.02:1 → **5.19:1**
     di putih, 3.77:1 → **4.86:1** di canvas — LOLOS AA 4.5:1 di
     kedua latar. Varian gelap `#728880` tidak diubah (sudah AA:
     4.65:1 di surface, 5.01:1 di canvas).
   - `--border-strong` terang `#c8d3cd` → `#75867c`: 1.54:1 →
     **3.85:1** di putih, 1.44:1 → **3.61:1** di canvas — LOLOS 3:1
     WCAG 1.4.11. Varian gelap `#2e453e` → `#557363`: 1.71:1 →
     **3.37:1** di surface, 1.84:1 → **3.63:1** di canvas, 3.00:1 di
     sunken — LOLOS 3:1 di ketiga latar gelap.
   Efek samping yang disengaja: hierarki yang dulu terbalik kini
   benar — `--text-muted` terang kini lebih gelap dari `--text-faint`
   `#6e7275` (4.85:1), jadi teks sekunder lebih terbaca daripada
   placeholder, sesuai perannya. Token lain tidak diubah. Nilai baru
   tercatat di §3 dan di `frontend/src/styles/index.css`.
8. **Keyframe modal dipindah ke CSS terpusat (Tahap 3F).** Keyframe
   `dialog-zoom-in`/`dialog-zoom-out` dipindah dari `<style>` inline
   di `ModalShell.tsx` ke `frontend/src/styles/index.css`,
   berdampingan dengan `dialog-fade-out`; isinya sama persis, perilaku
   modal tidak berubah. `dialog-center-in` DIHAPUS: grep membuktikan
   tidak ada pemakai di mana pun (hanya definisi).
9. **OnuRearPanel ternyata sudah dinamis dari API (koreksi atas
   dugaan awal audit, MISMATCH-04).** Verifikasi kode 2026-11-30:
   `frontend/src/components/onu/OnuRearPanel.tsx` menerima
   `ethPorts`/`voipPorts` dari katalog ONU Types (`/api/onu-types`,
   bukan angka tetap) dan `ethEnabled` dari `port_configs.eth`
   (konfigurasi Port Ethernet perangkat); tiap jack LAN digambar
   sesuai state `up`/`down`/`unknown` per port. Jadi jumlah port dan
   status aktif/nonaktif sudah beradaptasi dengan tipe ONU
   (1GE vs 4GE+WiFi) — tidak ada perbaikan yang dibutuhkan di sini,
   dan dugaan "tata letak statis" dinyatakan tidak benar.

### 15.6 Detail ONU: strip identitas + navigasi jangkar dihapus (2026-11-30)

1. **Strip identitas + navigasi jangkar 11 section dihapus (membalik keputusan #7, §15.2).** Atas perintah pemilik 2026-11-30 23:26 WIB, `OnuHeaderCard.tsx` tidak lagi merender strip identitas (nama + chip SN + OLT + `gpon-onu_1/x/y:z`) dan `<nav>` jangkar (Status, Identitas, Jaringan, Diagnostik, Trafik, Sinyal, Profil, Port, WiFi, Layanan, Aksi). Badge status (Online/LOS/Admin Down) TIDAK ikut hilang: ia pindah ke header blok Status Perangkat (admin_state disabled tetap menang atas status perangkat, dijaga `tests/onu-detail.check.mjs`). Informasi yang sama tetap ada di blok Identitas (OLT, ONU, SN) dan Status Perangkat; `id` section dan `scroll-mt-14` dibiarkan (tidak berbahaya, tidak ada yang menaut ke sana). Prop `onuIf`/`statusKey` yang hanya dipakai strip ikut dihapus dari pemanggil `OnuHeaderCard` (statusKey dihitung ulang di dalam komponen untuk badge).
2. **"Nama pelanggan" fallback ke `name` (ONU 702).** Baris Identitas memakai `orNone(d.customer_name || d.name)` — sebelumnya hanya `customer_name`, sehingga ONU lama yang namanya tersimpan di kolom `name` (impor/sinkronisasi dari OLT, `customer_name` kosong) tampil "None". Strip kepala yang sudah dihapus memakai fallback yang sama sejak awal.

### 15.7 Get Status: perintah CATV + VoIP dihapus, status antrean tampil (2026-11-30)

1. **Perintah `show gpon remote-onu catv` dan `show gpon remote-onu voip` DIHAPUS dari Get Status** (atas perintah pemilik 2026-11-30 23:52 WIB). Get Status kini menjalankan 6 perintah berurutan (`show pon power attenuation`, `show gpon onu detail-info`, `show gpon remote-onu ip-host`, `show gpon remote-onu interface eth`, `show gpon remote-onu vlan`, `show mac gpon onu`) dan menghasilkan 7 blok (`STATUS_BLOCKS` tanpa "ONU CATV port" dan "VoIP status"). `status_report` tidak lagi menerima argumen `catv`/`voip`; fixture dan test di `tests/test_onu_diagnostics.py` diperbarui mengikuti (fixture `ERROR_OUT` kini memakai perintah vlan dengan %Error 20202). Perintah `vlan` tetap dipertahankan walau ditolak perangkat ini, karena penolakannya ditampilkan apa adanya dan perintahnya mungkin valid di OLT lain.
2. **Status antrean tampil di UI.** Saat job diagnostik masih `pending` dan backend mencatat alasan tunggu di `error_message` (mis. "Menunggu sesi CLI OLT yang sedang dipakai" dari `requeue_unpenalized`), pesan itu tampil di bawah tombol Diagnostik (`role="status"`, `text-warn`). Syarat `pending` disengaja: setelah sukses, `error_message` lama tetap menempel di baris job, jadi pesan hanya boleh tampil selama menunggu, bukan saat job sedang berjalan. Penyebab lambatnya Get Status (2026-11-30 23:40 WIB): antre sesi CLI satu OLT (job #112799 menunggu 15,7 detik karena `sync_unconfigured` tiap 1 menit memegang sesi rata-rata 14,6 detik) + eksekusi 8 perintah berurutan ~9,5 detik; 24 jam terakhir rata-rata total ~14 detik.

### 15.8 Redesign Precision Utility (2026-12-01)

Spesifikasi `ANALISIS-UI-UX-PANDUAN-DESAIN-ANTI-SLOP-2026-12-01.md`
(prinsip "Precision Utility": tenang secara visual, warna sebagai sinyal
bukan dekorasi, kepadatan terkontrol, evolusi layout bukan revolusi).
Tahap 0 (kerangka token + font + §15.8 ini), Tahap 1–5 (komponen +
halaman), Tahap 6 (verifikasi + penyelesaian dokumen ini). Tanpa gradien
(kecuali isi area grafik max 12%). Tanpa menghilangkan data/fitur.
Backend tidak diubah.

1. **Brand membalik D7 §15.3.** Fiber hijau `#0F5C4A`/`#10b981` DIGANTI
   cobalt: `--brand-primary` `#2563EB` terang / `#3B82F6` gelap,
   `--brand-hover` `#1D4ED8` / `#60A5FA`,
   `--brand-soft` `rgba(37,99,235,0.10)` / `rgba(59,130,246,0.14)`,
   `--brand-text` `#2563EB` / `#60A5FA`. `--fiber` tetap alias
   `--brand-primary`, jadi semua `bg-fiber`/`text-fiber` otomatis jadi
   cobalt tanpa menyentuh komponen.
2. **Amber membalik keputusan #1 §15.2.** Amber BUKAN lagi warna aksi
   berbahaya. `--amber` kini semantik warning: `#F59E0B` terang /
   `#FBBF24` gelap. Pemakai amber di komponen dikonversi Tahap 1/4/5
   (lihat butir 13); komentar "amber untuk Reboot" di ConfirmActionModal
   ternyata merujuk ikon peringatan (amber warning, sudah benar), bukan
   tombol, jadi file itu tidak disentuh.
3. **Font baru (self-host, tanpa CDN).** IBM Plex Sans + Mono DIGANTI
   Inter Variable + JetBrains Mono Variable
   (`@fontsource-variable/inter`, `@fontsource-variable/jetbrains-mono`,
   import standar; paket variable tidak menyediakan file latin-only,
   browser hanya mengunduh subset yang dibutuhkan lewat unicode-range).
   `--font-sans` = `"Inter Variable"`, `--font-mono` =
   `"JetBrains Mono Variable"`; `.font-mono-num` ikut otomatis karena
   memakai `var(--font-mono)`. Paket Plex lama masih terinstal
   (tidak dihapus Tahap 0).
4. **Palet netral Slate/Zinc (dokumen §3.A).** Terang: canvas `#F8FAFC`,
   surface `#FFFFFF`, subtle `#F1F5F9`, border `#E2E8F0`, teks `#0F172A`,
   muted `#64748B`. Gelap: canvas `#09090B`, surface `#111114`, subtle
   `#18181B`, border `#27272A`, teks `#FAFAFA`, muted `#A1A1AA`.
   Diterapkan ke `--bg-canvas`, `--bg-surface`, `--bg-subtle`,
   `--border-subtle`, `--text-primary`, `--text-secondary`,
   `--text-muted`; alias lama mengikutinya. `--border-strong` BELUM
   dipetakan ke Slate/Zinc (bukan di spec §3): dipertahankan `#75867c` /
   `#557363` (3.85:1 / 3.37:1, lolos 3:1 WCAG 1.4.11).
5. **Token baru.** `--destructive` `#E11D48` (kedua tema, lihat butir 8),
   `--on-destructive` `#FFFFFF`, `--st-offline` `#71717A` terang /
   `#A1A1AA` gelap. Di `@theme`: `--color-destructive`,
   `--color-on-destructive`, `--color-offline`,
   `--tracking-display: -0.015em` (judul halaman dan angka KPI besar,
   dokumen §4). Nama-nama ini disepakati dengan agen tahap lain.
6. **Pemetaan bucket sinyal AKHIR (warna saja; threshold TIDAK berubah).**
   Batas dari `backend/app/core/signal.py` (`rx_bucket`, WAJIB sama
   dengan `rxBucket()` di `frontend/src/components/data.tsx`): Good
   `-25` s/d `-8` dBm (inklusif), Fair `-27` s/d `< -25`, Weak `-28`
   s/d `< -27`, Critical `<= -28` ATAU `> -8`, LOS = tanpa nilai
   (null). Warna: Good emerald `#10B981` (kedua tema); Fair amber
   `#F59E0B` / `#FBBF24`; Weak amber `#F59E0B` / `#FBBF24` (Fair dan
   Weak kini SATU warna, membalik cyan Fair §15.4); Critical rose
   `#F43F5E` / `#FB7185`; LOS rose `#F43F5E` / `#FB7185` (Critical dan
   LOS kini SATU warna, membalik oranye/merah §15.4); Offline zinc
   `--st-offline`. Seperti §15.4, warna sinyal sebagai TEKS tetap gagal
   AA di tema terang, teks angka sinyal tetap memakai token status
   (`text-up`/`text-warn`/`text-down`).
7. **Backdrop modal (dokumen §5.5).**
   `bg-black/40 backdrop-blur-[2px]` menggantikan backdrop frosted
   `bg-slate-950/55 dark:bg-slate-950/75 backdrop-blur-sm` (§15.5
   butir 3). Diterapkan Tahap 5 di `ModalShell.tsx` (commit `b699e25`):
   ESC + klik backdrop + focus trap + rounded-xl + px-5 py-4 + X 36px
   + max-h 85dvh dipertahankan; Batal jadi `ghost`; panel
   `shadow-modal` (menggantikan `shadow-2xl` yang no-op karena
   `--shadow-*: initial`). Selector backdrop di
   `configured.layout.mjs` dan `olt-detail.layout.mjs` diperbarui
   mengikuti (tetap menuntut backdrop menutup viewport dan punya blur).
8. **Angka kontras (dihitung Tahap 0, skrip Python, rasio WCAG).**
   - `--text-muted` terang `#64748B`: **4.76:1** di surface, **4.55:1**
     di canvas, lolos AA 4.5:1 di keduanya, turun tipis dari 5.19:1
     token lama `#5f7168` (trade-off palet Slate, masih di atas ambang).
   - `--text-muted` gelap `#A1A1AA`: **7.35:1** di surface, **7.76:1**
     di canvas.
   - `--text-primary`: **17.85:1** terang, **18.06:1** gelap.
   - `--brand-text`: **5.17:1** terang di surface, **7.41:1** gelap.
   - Putih di atas `--brand-primary`: **5.17:1** terang; gelap putih di
     atas `#3B82F6` hanya **3.68:1** (GAGAL AA), jadi `--on-fiber`
     gelap TETAP `#131412` (**5.02:1**). Putih di atas
     `--brand-hover` terang `#1D4ED8`: **6.70:1**.
   - Putih di atas `--destructive`: **4.70:1** terang. Gelap putih di
     atas `#F43F5E` (nilai dokumen) hanya **3.67:1** (GAGAL AA), jadi
     `--destructive` gelap DISESUAIKAN ke `#E11D48` (hue rose
     dipertahankan, **4.70:1**), sementara `--on-destructive` tetap
     `#FFFFFF` di kedua tema.
   - `--text-faint`: terang DISESUAIKAN `#6e7275` (4.85:1, lebih gelap
     dari muted baru, hierarki terbalik) menjadi `#7A8288`
     (**3.91:1** di surface), hierarki muted > faint benar lagi.
     Gelap `#8e8b82` tidak diubah (**5.53:1**, tetap lebih gelap dari
     muted gelap 7.35:1).
   - `--on-amber` terang putih di atas `#F59E0B` hanya **2.15:1**:
     diketahui, tidak diperbaiki Tahap 0 karena amber tidak lagi
     dipakai sebagai fill tombol (lihat butir 2).
11. **Menu aktif netral (Tahap 2, membalik §15.4).** Menu aktif
    (desktop, dropdown Settings, drawer mobile, BottomNav) kini
    `bg-subtle` + `text-ink` semibold + aksen kiri 2px `bg-brand` —
    membalik latar `bg-brand-soft` + teks `brand-text` + aksen 3px
    audit-revisi. Alasan: aksen brand tetap menandai posisi, tapi latar
    netral membuat hierarki lebih tenang. Top bar 56px glass +
    Quick Search + StatusPill + drawer DIPERTAHANKAN, hanya dirapikan
    (pemicu Quick Search `w-44`/`xl:w-60`, hint `⌘K` sembunyi di bawah
    `xl`, breadcrumb mobile `truncate`). Badge Unconfigured di header
    ikut kapsul tint amber (latar 10% + teks `warn` + ring 20%) —
    putih di atas amber solid hanya 2.15:1, jadi fill amber solid
    dihapus (Tahap 6).
12. **Badge status kini kapsul pill (membalik larangan pill §6).**
    `ui/StatusBadge` + `ui/OpticalBadge`: `text-xs font-medium px-2
    py-0.5 rounded-full` + dot 6px + tint lembut (latar 10% / border
    20%). Membalik "Tidak ada pill" §6 dan "StatusBadge bukan pill
    badge contoh" §8 — keduanya khusus untuk badge status; larangan
    pill tetap berlaku untuk tombol, input, dan kontrol lain.
    `ui/StatusBadge` membungkus `data.tsx` (sumber kanonik
    `statusTone()`), threshold tidak diduplikasi. KpiCard: props
    `icon`/`tint` dipertahankan demi API tapi tidak lagi dirender;
    `IconTile` mengecil (md 32px, sm 24px, ikon 16px); angka KPI
    `font-mono-num` + `tracking-display` (Tahap 1 memakai nilai
    eksplisit `tracking-[-0.015em]` karena utilitas belum ada saat
    itu; Tahap 2 memakai `tracking-display`).
13. **Aksi berbahaya → destructive (Tahap 1/4/5).** Varian
    `destructive` baru (`bg-destructive text-on-destructive`, rose)
    + `danger`/`dangerSolid` dipertahankan sebagai alias. Dikonversi:
    Reboot + Resync config (OnuDiagnosticsPanel + bar aksi mobile
    OnuDetail), `warn` di ModalShell (Reboot, Nonaktifkan ONU, Resync,
    Pindah PON, Nonaktifkan VoIP), konfirmasi Nonaktifkan user
    (UserManagement), Hapus retensi tetap destructive sementara Simpan
    retensi (GraphData) diperbaiki jadi non-destructive
    (`danger={false}`). Simpan/Otorisasi/Terapkan tetap `primary`
    (cobalt). Sisa amber: hanya semantik warning (ikon peringatan,
    bucket Fair/Weak, penanda perlu tindakan). Pindah PON dibiarkan
    `secondary` (bukan aksi destruktif); Reset password UserManagement
    sengaja tidak diubah.
14. **Tabel: info berpasangan ditumpuk (Tahap 3, membalik larangan
    §8).** §8 dulu melarang nama pelanggan Configured ditumpuk dengan
    serial ("serial adalah kolomnya sendiri"); kini pola berpasangan
    adalah pola resmi: nama semibold 13px di atas + SN/MAC/tipe mono
    muted di bawah (Configured, Unconfigured, Logs waktu
    absolut+relatif, Daftar ONU, Kartu OLT, PON, Uplink, VLAN). Kolom
    "Serial number" Configured dilebur ke "Nama pelanggan"; tidak ada
    titik data yang hilang (sortir server tetap `sort=serial`;
    `containIntrinsicSize` kartu mobile 42px → 56px karena baris kini
    dua baris). OltHealthStrip: wadah netral + dot status kecil (ikon
    besar dihapus); ambang tidak berubah. TabHead disamakan dengan tab
    underline OltDetail. Asersi header "Serial number" di
    `configured.layout.mjs` diganti asersi SN baris pertama tetap
    terlihat di kolom Nama pelanggan.
15. **Detail + modal (Tahap 4/5).** OnuHeaderCard: identitas/status
    kiri, aksi kanan (badge lewat prop `badge` baru di `Block`);
    angka optik besar `font-mono-num text-metric` +
    `tracking-display` di `RxBox`/`OpticMetric` (angka RX/OLT
    RX/Jarak tinggal di OnuHeaderCard, bukan OnuOpticalCard yang
    berisi grafik histori). OnuOpticalCard: grafik + legenda + rentang
    tidak berubah. Section/Block OnuDetail seragam `p-5` +
    `rounded-xl` lewat `shared.tsx` (OnuHardwareCard/OnuServiceCard
    ikut otomatis). Tab OltDetail: underline 2px `border-brand` +
    `text-brand` semibold; urutan tab dipertahankan. Delegasi
    crud→ModalShell utuh (grep 10 file modal: tidak ada backdrop
    ganda). TX/Suhu/Voltase TIDAK ditambahkan ke grid optik
    (keputusan pemilik, dijaga `onu-detail.check.mjs`; grep nol di
    file Tahap 4).
16. **Verifikasi Tahap 6 (2026-12-01).** `npm run check` 76 ok
    0 gagal; `npm run build` 11,26 dtk, chunk `index-BdUvyluO.js`
    (623 kB, gzip ~184 kB; peringatan chunk >500 kB sudah ada
    sebelumnya). Layout tests `.layout.mjs` hanya `node --check`
    (Playwright tidak jalan di lingkungan ini); TIDAK ADA cek visual
    browser nyata untuk perubahan ini (token, kapsul badge, nav aktif,
    backdrop, tabel bertumpuk, tab underline, destructive rose, dark
    mode) — perlu dicek pemilik di browser. Commit tahap: `f8e224a`
    (token), `944d979` (Layout+Dashboard), `098b366` (primitives),
    `f708658` (detail), `b699e25` (modal+settings), `19d50df`
    (tabel), + Tahap 6 (index.html + dokumen ini). Push/deploy BUKAN
    bagian tugas ini (tugas parent).
9. **Densitas `.tbl` (membalik baris 48px §15.2 #5).** Padding sel
   `0.625rem 0.875rem` (py-2.5 px-3.5, dokumen §5.3), baris ~40px.
   Fill header `color-mix(in srgb, var(--bg-subtle) 50%,
   var(--bg-surface))` (terjemahan "bg-muted/50" dokumen), membalik
   fill penuh `--bg-subtle` revisi §1. `.tbl--roomy`: vertikal tetap
   `1.25rem`, horizontal ikut `0.875rem`. Tetap dipertahankan:
   uppercase 11px tracking-wider, border-bottom strong, tanpa sticky,
   tanpa garis vertikal. Catatan: §8 dan §15.2 #5 masih menulis
   48px/24px, keduanya ditimpa bagian ini untuk nilai `.tbl`.
10. **Meta theme-color.** `lib/theme.ts`: terang `#F8FAFC`, gelap
    `#09090B` (mengikuti canvas baru). Skrip inline + meta di
    `index.html` diperbaiki Tahap 6 ke nilai yang sama (dulu
    `#ffffff`/`#111b18`).

### 15.9 Bar segmen sinyal dihapus dari badge RX (2026-12-01)

1. **Bar strip 3 segmen dihapus dari semua badge RX ONU** (atas perintah pemilik 2026-12-01 01:50 WIB, dari screenshot kolom RX ONU). Badge kini hanya titik 6px warna bucket + angka dBm 1 desimal dalam kapsul tint lembut; LOS tetap kapsul rose bertuliskan "LOS". Yang berubah: `OpticalBadge` kehilangan prop `withBar` (dipakai Configured tabel + kartu mobile), `OltDaftarOnuTab` (tab ONU OltDetail, tabel + kartu mobile) beralih dari `SignalBar` langsung ke `OpticalBadge`, dan `RxBox` di `OnuHeaderCard` (kartu metrik optik Detail ONU) kehilangan strip segmen di bawah angka besar.
2. **Komponen `SignalBar` dihapus dari `data.tsx`** (tidak ada pemakai tersisa) beserta field `segments` di `RX_BUCKETS` (hanya dipakai SignalBar + RxBox). Ambang bucket (`rxBucket`) dan warna bucket tidak berubah; `Bar` (progress bar UsageBar/OltSyncProgress) dan grafik distribusi sinyal Dashboard bukan strip badge, jadi dipertahankan.

### 15.10 Quick-filter Configured: LOS dibedakan jadi Down / PowerDown / Unknown (2026-12-01)

1. **Pill cepat bertambah dari 4 jadi 7** (atas perintah pemilik 2026-12-01 01:56 WIB): Semua, Online, LOS, Down, PowerDown, Unknown, Redaman Tinggi. "LOS" tidak berubah (tetap filter sinyal Rx tanpa bacaan, sama seperti kartu LOS Dashboard). Yang baru berbasis status: "Down" = status offline (7 baris di DB); "PowerDown" = status dying_gasp + power_off (keduanya kondisi listrik pelanggan mati; di DB 30 dying_gasp, 0 power_off); "Unknown" = status unknown (0 baris saat ini, tetap disediakan). Tiap pill tetap mengisi satu dimensi dan mengosongkan dimensi lain (saling eksklusif); deteksi pill aktif (`quickFilter`) diperluas dengan perbandingan set yang sama. Filter Status multi-pilih di dropdown sudah menawarkan keenam status sejak lama, pill hanya jalan pintas 1 klik.
2. **LOS = status los saja (FO cut), sejak 2026-12-01** (atas perintah pemilik 02:03 WIB, setelah screenshot daftar LOS berisi ikon stopkontak dan globe abu-abu): pill LOS di Configured dan tautan LOS di Dashboard diubah dari filter sinyal `signal=los` (Rx tanpa bacaan) menjadi filter status `status=los`. Filter sinyal lama ikut menangkap ONU offline dan dying_gasp, jadi daftar LOS berisi ONU yang sebenarnya Down / PowerDown — terbukti di DB: dari 8 baris di screenshot, 3 berstatus offline (Sdr Reza, Bapak Khusnul, Ibu Danis) dan 3 dying_gasp (Bapak Ertanto, Ibu Tri, Ibu Sri). Setelah perubahan, pill LOS hanya menampilkan ONU berstatus los (saat ini 1: ZTEGCF02AD72, Sdr Yomas Panji). Cabang deteksi pill aktif untuk `signal=los` dihapus supaya pill LOS hanya menyala saat filter benar-benar sama dengan isi pill; tautan lama `?signal=los` (segmen LOS kartu distribusi sinyal Dashboard, yang menghitung ONU tanpa bacaan Rx) tetap jalan sebagai filter sinyal, tapi pill-nya tidak menyala. Ikon di kolom Status: stopkontak = Dying Gasp (Plug, bagian dari PowerDown), globe abu-abu = Offline/Down (GlobeX), Unknown = ikon "?" (Question), bukan globe.

### 15.11 Navigasi mobile: drawer dihapus, bottom bar selalu tampil (2026-12-01)

1. **Drawer navigasi mobile dihapus** (atas perintah pemilik 2026-12-01 20:42 WIB, dari dua screenshot: drawer terbuka + bottom bar, "double"): `NavDrawer` dan tombol hamburger di `MobileTopBar` dihapus dari `Layout.tsx`. Drawer menduplikasi dua hal sekaligus: 4 tab utama yang sudah ada di bottom bar, dan daftar Pengaturan + Akun yang sudah ada di halaman Lainnya (tab ke-5). Ini membalik poin drawer di §15.5 (audit pembaruan desain 2026-11-30); top bar 56px glass, Quick Search, dan StatusPill dari audit yang sama tetap dipertahankan.
2. **Bottom bar kini selalu tampil di mobile** (sebelumnya hanya di 5 halaman tab): terkesan seperti aplikasi, pengguna selalu bisa pindah section dari halaman mana pun. Tab aktif mengikuti section halaman turunan (`activeTabTo`): Detail ONU menyorot Configured, Otorisasi ONU menyorot Unconfigured, halaman pengaturan/detail OLT/akun menyorot Lainnya. Ketuk tab yang sedang persis aktif tetap scroll ke atas + refresh query; ketuk tab induk dari halaman turunan menavigasi ke halaman tab-nya. Padding bawah konten diseragamkan (`pb-[calc(6rem+safe-area)]` di mobile) supaya tidak ada konten tertutup bar; Toast mobile sudah duduk di atas bar (offset 64px + safe-area) sejak sebelumnya. Desktop (≥1024px) tidak berubah: header atas tetap satu-satunya navigasi.

### 15.12 Desain mobile dirapikan menyeluruh (2026-12-01)

1. **Dashboard mobile jadi tile ringkas** (atas perintah pemilik 2026-12-01 20:48 WIB, dari screenshot Dashboard HP "masih sangat jelek"): KPI 2 kolom di HP (sebelumnya 1 kolom penuh, kartu terasa kosong dan scroll panjang) dengan KpiCard padat di mobile (padding p-4, angka 24px, konteks boleh wrap); header Dashboard satu baris (meta "Diperbarui · Poll OLT terakhir" di kiri sejajar tombol Refresh, lewat prop `meta` baru di PageTitle — di desktop meta tetap di bawah h1); kartu Kualitas Sinyal: tile LOS melebar 2 kolom di HP (sebelumnya yatim setengah lebar), angka tile 20px; baris pill filter cepat bisa digeser horizontal di HP (sebelumnya wrap 4+3 tidak rata) — berlaku juga di Configured; baris OLT mobile diberi napas antar baris meta + umpan sentuh active. Skeleton Dashboard diselaraskan dengan grid baru.
2. **Primitif bersama dipadatkan di mobile** supaya semua halaman ikut rapi tanpa edit per halaman: padding konten utama 16px di HP (sebelumnya 24px), Panel/Card/Block Detail ONU/kartu header OltDetail p-4 di HP (p-5/p-6 di sm ke atas), MobileCard px-4 py-3.5 + umpan sentuh, baris kartu mobile Configured/Logs/Unconfigured diberi jarak antar baris, label tab bawah 11px + umpan sentuh. Desktop (≥1024px) tidak berubah; isi/data yang disajikan tidak bertambah atau berkurang, hanya penyajian mobile.
3. **Penyempurnaan putaran kedua (2026-12-01 20:57 WIB, dari screenshot hasil putaran pertama)**: meta Dashboard dua baris di HP ("Diperbarui …" / "Poll OLT terakhir …", tidak lagi terpotong di tengah frasa); konteks KpiCard menempel di dasar kartu (`mt-auto`) supaya baris konteks sejajar antar tile; tile sinyal di HP jadi satu baris (label kiri, angka kanan) sehingga lebih pendek dan rapi; baris Aktivitas terbaru di HP dua baris (pelaku + kategori, lalu serial @ OLT) supaya tidak ada teks terpotong "Ubah laya…"; tombol Scan baru selebar tile di HP; wadah root Layout `overflow-x-clip` supaya tidak ada overflow horizontal yang menggeser tata letak dan membuat bottom bar tampak tidak pas. Bottom bar tetap `fixed bottom-0` permanen di semua halaman mobile (sejak §15.11), 5 tab selalu tampil.

### 15.13 Sapu kerapian mobile semua halaman (2026-12-01 21:05 WIB)

Dari screenshot Configured pemilik (nama "Sdr Reza" runtuh vertikal per huruf, tombol Export CSV terpotong di tepi layar) + perintah "analisa dan perbaiki semua bagian":

1. **Kartu Configured**: badge status berlabel panjang ("Offline (position_reused_by_new_serial)") tidak lagi menjepit nama. Nama selebar kartu (checkbox saja di kanan, area sentuh diperbesar -m-2 p-2), status + Rx sebaris di bawah nama, lalu baris SN dan VLAN/Terlihat. Pola sama diterapkan di kartu Daftar ONU pada OltDetail.
2. **PageTitle**: blok aksi kanan kini `min-w-0 flex-wrap justify-end` (sebelumnya `shrink-0`): aksi header membungkus rapi di HP alih-alih meluber keluar layar (Export CSV terpotong). Select Sync pelanggan dibatasi `max-w-56`.
3. **StatusBadge**: label kini `truncate` + kapsul `max-w-full` di kedua varian (data.tsx dan ui/StatusBadge), ikon `shrink-0`: kapsul tidak pernah meluber dari wadahnya, teks penuh tetap di tooltip.
4. **Bar aksi OnuDetail**: `fixed bottom-0` bertabrakan dengan bottom bar yang kini selalu tampil; dipindah menumpuk di atasnya (`bottom-[calc(4rem+safe-area)]`) + spacer `h-16` supaya konten terakhir tidak tertutup dua bar.
5. **Footer sticky AuthorizeOnu**: sama, menempel di atas bottom bar; `-mx-4` mengikuti padding konten mobile 16px (sebelumnya -mx-3 dari padding lama).
6. **Grid optik OnuDetail**: Jarak kabel `col-span-2 lg:col-span-1` supaya tidak yatim setengah lebar di HP (pola tile LOS Dashboard).
7. **Tab bar OltDetail**: scrollbar disembunyikan (tetap bisa digeser).
8. **Log**: input cari `w-full sm:w-64` (sebaris penuh di HP).
9. **Kartu Settings + VLAN + Splitters**: jarak antar baris meta diseragamkan (mt-1/mt-0.5, tombol mt-2) mengikuti kartu Configured.

### 15.14 Desain ulang kartu daftar mobile (2026-12-01 21:13 WIB)

Pemilik menilai daftar kartu mobile masih sangat berantakan (badge terpotong di tengah kata "(d…", badge LOS yatim di baris sendiri, baris serial membungkus dengan PON menggantung, hierarki datar) dan meminta desain ulang. Yang berubah:

1. **Tray + kartu mandiri**: daftar mobile TableCard bukan lagi baris `divide-y` dalam satu lembar. Section menjadi tray `bg-subtle` di HP (`max-md:bg-subtle`), tiap baris adalah kartu putih mandiri (`rounded-xl border bg-surface`, gap 10px, padding tray 10px). Berlaku semua daftar mobile (Configured, Unconfigured, Log, Daftar ONU, VLAN, Settings, Splitters) lewat MobileCard + TableCard bersama. Desktop tidak berubah.
2. **Aksen status**: kartu ONU mendapat garis tepi kiri 3px berwarna nada status (`statusAccent` di data.tsx: up/down/warn/offline/idle) supaya status terbaca sekilas saat memindai daftar.
3. **Hierarki kartu ONU** (Configured + Daftar ONU): nama 15px semibold maks 2 baris + checkbox; baris status kiri / Rx kanan (rata konsisten antar kartu, tidak lagi membungkus acak); meta satu baris terpotong rapi dengan urutan SN · PON · tipe · OLT (PON tidak lagi menggantung di baris kedua); baris VLAN · Terlihat.
4. **Sebab terakhir**: tidak lagi menempel di badge sebagai "(…)" (sumber potongan di tengah kata dan kebingungan "Online (dying_gasp)"). Ditampilkan sebagai baris "Sebab: …" hanya bila ONU tidak online dan sebabnya bukan nama statusnya sendiri; sebab tetap ada di tabel desktop dan halaman detail.

### 15.15 Bar aksi melayang Detail ONU dihapus (2026-12-01 21:20 WIB)

Bar aksi melayang mobile di Detail ONU (Reboot / Resync config / Semua aksi, menumpuk di atas bottom bar sejak §15.13) DIHAPUS atas perintah pemilik: aksi yang sama sudah ada di seksi Aksi ONU pada halaman yang sama, bar melayang hanya menduplikasinya. Spacer scroll-nya ikut dihapus; padding bawah konten utama (6rem + safe-area) tetap cukup untuk bottom bar.

### 15.16 Kartu ONU simpel: logo status + dropdown detail (2026-12-01 21:24 WIB)

Perintah pemilik: kartu mobile lebih simpel, status cukup logonya saja (tanpa teks Online/Offline dan tanpa "offline karena apa" di muka kartu), yang kurang penting masuk dropdown, hasil bersih.

1. **Status = logo saja**: `ui/StatusBadge` tanpa label kini lingkaran bertint 32px berisi ikon status (label penuh tetap di tooltip + pembaca layar). Berlaku di kartu mobile dan kolom Status tabel Configured (satu-satunya pemakai tanpa label). Badge berlabel (halaman detail, tabel Daftar ONU) tidak berubah.
2. **Muka kartu ONU** (Configured + Daftar ONU): nama 15px + checkbox/tautan; baris logo status + Rx + PON (mono) + tombol chevron. Tidak ada lagi teks status, baris Sebab, baris serial, maupun baris VLAN/Terlihat di muka kartu.
3. **Dropdown detail** (chevron, `aria-expanded`, animasi rise 150ms): grid 2 kolom Serial, Tipe ONU, OLT (Configured), VLAN, Terlihat (Configured), dan Sebab bila ONU tidak online dan sebabnya bukan nama statusnya sendiri. Ketuk kartu tetap membuka detail; chevron tidak memicu navigasi.
4. Aksen tepi kiri berwarna status (§15.14) dipertahankan.

### 15.17 Sapuan kerapian mobile seluruh halaman (2026-12-01, perintah pemilik "analisa bagian bagian lain dan perbaiki yang belum rapi di mobile")

Audit kode menyeluruh atas semua permukaan mobile (15 TableCard semua punya renderer kartu; tidak ada grid multi-kolom mobile selain bottom nav; viewport meta benar). Temuan yang diperbaiki, tanpa mengubah data/fitur:

1. **Header Unconfigured** mengikuti pola Configured: `actionsClassName="max-md:basis-full"` + pembungkus — jumlah ONU kiri, "Scan terakhir …" kanan (nowrap), tombol Scan selebar baris di bawahnya. Sebelumnya ketiganya berdesakan dan membungkus tidak rapi.
2. **Input cari Settings** (User Management, OLT Management, ONU Types): `w-60` → `w-full sm:w-60`, selebar baris di mobile.
3. **GraphData**: grid tanggal "Hapus manual" menumpuk 1 kolom di mobile (`grid-cols-1 sm:grid-cols-2`); input tanggal native terlalu sempit di 2 kolom 343px.
4. **OnuDetail**: padding bawah ekstra era bar aksi melayang (`pb-[calc(5rem+…)]`) dihapus; `main` Layout sudah memberi ruang untuk bottom bar, sisanya hanya ruang kosong berlebih.
5. **Panel Diagnostik**: `p-5` → `p-4 sm:p-5`, sejajar Block lain.
6. **Header Block (detail ONU)**: badge status dibungkus `min-w-0` supaya kapsul beralasan panjang menyusut + truncate di mobile, bukan mendesak judul/aksi.
7. **Ritme spasi kartu**: baris meta kartu PON + kartu Slot OLT diberi `mt-1`; tombol Edit kartu Uplink dan baris tombol kartu ONU Types `mt-1` → `mt-2`, sejajar kartu lain.

Area yang diaudit dan dinyatakan sudah rapi tanpa perubahan: Dashboard, kartu Configured/Daftar ONU, panel Hardware/Service/Optik/Identitas detail ONU, grafik SVG (lebar penuh), tab OLT (Konfigurasi, Monitoring, Interfaces, VLAN), Health Strip, banner progres sinkron, semua modal (Field menumpuk, footer bertumpuk), MultiFilter (Radix collision), Pagination dua baris, Login/Setup, Lainnya, AuthorizeOnu, bar aksi bulk Configured (sticky di atas bottom bar, membungkus rapi).

### 15.18 Kolom Terlihat dihapus + Rx ONU mati tampil "-" (2026-12-02, perintah pemilik)

1. **Kolom Terlihat Configured dihapus** dari tabel desktop dan dropdown kartu mobile. Halaman Unconfigured dan detail ONU tetap menampilkan terlihat (konteks discovery/diagnostik).
2. **Rx tanpa bacaan**: strip "—" polos untuk semua status termasuk `los` (keputusan pemilik 2026-12-04, menggantikan kapsul LOS 2026-12-02). Tulisan LOS tidak ditampilkan di kolom/kartu Rx; status LOS tetap terbaca dari ikon status, tooltip, dan filter status. Berlaku di OpticalBadge (prop `status` hanya membedakan tooltip) dan RxBox detail (badge "Tanpa bacaan"). Segmen LOS grafik distribusi sinyal Dashboard tidak berubah (itu hitungan ONU tanpa bacaan Rx).
3. **Pill filter cepat dihapus** (Semua/Online/LOS/Down/PowerDown/Unknown/Redaman Tinggi) di Configured dan baris tautan kembarannya di Dashboard: filter status hanya lewat dropdown Status, redaman tinggi lewat filter Sinyal (Fair+Weak+Critical) di Filter lainnya. Parameter URL ?status=... tetap jalan dan tercermin di dropdown Status + chip filter aktif. Splitter kosong tampil "None" (kolom Splitter Configured + baris Splitter detail ONU).

## 16. Arah desain prototipe diterapkan (keputusan pemilik, 2026-12-02)

Pemilik mengembangkan prototipe desain UI terpisah (port 8089, data dummy) sepanjang 2026-12-02 dengan patokan "simpel, elegan, modern, bagus" dan negative space yang lega di semua menu, lalu memerintahkan "deploy nexfiber dengan ui itu": desain prototipe diterapkan ke aplikasi asli. Bagian ini menggantikan arahan tampilan yang bertentangan di bagian sebelumnya; keputusan terkunci lain (header tabel tidak pernah sticky, tanpa border-collapse: collapse) tetap berlaku.

1. **Palet terang**: paper #F5F8FC, surface #FFFFFF, surface-2 #EDF2F9, ink #0F1D33, ink-2 #33475F, muted #5B6B80, hair #DFE8F3, hair-2 #C9D7EA, aksen cobalt #1D4ED8 (hover #1E40AF, soft #E3EDFD), ok #047857, warn #B45309, crit #DC2626. Satu aksen cobalt, warna status hanya untuk status.
2. **Mode gelap hitam dan abu tua netral, tanpa ungu**: paper #0A0A0A, surface #141414, surface-2 #1E1E1E, ink #F2F2F2, ink-2 #C9C9C9, muted #9A9A9A, hair #262626, hair-2 #383838, signal #5B8DEF, ok #34D399, warn #FBBF24, crit #F87171, down #8A8A8A. Tidak ada biru keunguan pada latar, permukaan, garis, dan panel gelap; panel terminal CLI hitam netral #101010.
3. **Font**: IBM Plex Sans untuk antarmuka dan IBM Plex Mono untuk angka dan nilai teknis, self-host lewat @fontsource (tanpa CDN). Angka selalu tabular.
4. **Negative space lega di semua menu**: bantalan halaman besar, kartu 24px desktop dan 20px mobile, jarak antar bagian 20px, jarak antar kartu KPI 16px, sel tabel 13px kali 14px, label form di atas isian dengan jarak antar isian 14px, isian tinggi 42px radius 10px dengan cincin fokus cobalt lembut (0 0 0 3px soft). Kartu mobile bantalan 20px dan jarak antar kartu 16px, metadata kartu dua kolom berlabel kecil, target sentuh minimal 44px.
5. **Popup**: latar belakang semua popup diberi blur tipis (backdrop-filter: blur(3px)) di atas gelap 40 persen; satu tombol utama per popup (tutup lewat silang, Esc, atau klik latar; guard perubahan belum disimpan tetap berlaku); label form di atas isian; popup dinamis mengikuti pilihan yang mengubah field.
6. **Pagination**: desktop sebaris « ‹ nomor › » dengan jendela geser 5 nomor dan halaman aktif di tengah bila memungkinkan; mobile dua baris, baris pertama tombol panah « ‹ › », baris kedua nomor halaman, tombol minimal 44px.
7. **Navigasi mobile 4 tab** (menggantikan 5 tab §11.1): Dashboard, Unconfigured dengan badge jumlah, Configured, Pengaturan. Tab Pengaturan membuka sheet berisi OLT Management, User Management, ONU Types, Splitters dan Zone, Speed Profile, Graph Data, Logs, dan Ubah Password; Logs tidak lagi tab tersendiri di mobile. Desktop tetap menu header atas termasuk Logs.
8. **Dashboard agregat**: selalu gabungan semua OLT tanpa pemilih OLT; 4 kartu KPI (Total ONU, Online, LOS, Tidak online) dengan chip ikon berwarna lembut dan count-up angka; banner LOS ramping; Perlu perhatian; Distribusi sinyal Rx; Daftar OLT yang barisnya membuka Detail OLT; Ringkasan jaringan. Detail per OLT ada di Manajemen OLT.
9. **Detail ONU**: baris Perangkat bisa dilipat; kartu Informasi ONU dan Status dan Layanan berdampingan; bar tombol status (Get Status, Show running-config, SW info) dengan popup output CLI berbingkai seragam (bar perintah mono, tombol Salin, terminal hitam netral); tombol LIVE! hijau untuk pantau realtime; grafik Traffic dan Signal dengan sumbu satuan dan label waktu; Aksi perangkat satu baris tombol ringkas; satu tombol Muat ulang dari OLT di kanan atas; nilai biru membuka popup pengaturan.
10. **Detail OLT**: tab berbentuk pill (aktif cobalt terisi, bisa digeser di mobile) dan tab aktif tersimpan di URL sehingga refresh tidak kembali ke tab pertama. Tab mengikuti fitur yang ada di backend; tab prototipe yang fiturnya belum ada (ONU IP Pools, Remote ACLs, Profiles, VoIP profiles, Advanced tersendiri) tidak dibuat palsu.
11. **Animasi**: fadeUp masuk halaman dengan stagger ringan, popIn popup, count-up KPI, transisi hover dan tekan tombol; semuanya menghormati prefers-reduced-motion. Tanpa gradien dekoratif, tanpa glass selain blur latar popup.
12. **Bahasa antarmuka**: Bahasa Indonesia untuk judul menu, tombol, dan label form; tanpa em dash.
