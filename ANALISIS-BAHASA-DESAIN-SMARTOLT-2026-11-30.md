# Analisis Bahasa Desain SmartOLT untuk Nexfiber — 2026-11-30

Sumber: `~/workspace/user/files/dashboard_smartolt.html` (873 baris, dashboard monitoring SmartOLT, statis + JS interaktif).
Perintah pemilik 2026-11-30 18:38 WIB: "bahasa desain kurang lebih buat seperti ini, tapi kamu kembangkan
dengan desain antislop dan skill skill yang kamu punya, kalau memang butuh skill tambahkan cari di github".

Patokan yang tetap berlaku dari redesign 2026-11-29: isi yang disajikan tidak tambah atau berkurang, hanya
desainnya; urusan performa boleh. Aturan repo (AGENTS.md/DESIGN.md) tetap mengikat: tanpa CDN, tanpa Lucide
(Phosphor), tanpa gradient/glass/pulse, tanpa emoji, tanpa dependency baru tanpa izin.

Dokumen ini tahap analisis. Implementasi menunggu keputusan §6 dan kata "lanjut".

## §1 Inventaris bahasa desain SmartOLT

### §1.1 Token

| Unsur | SmartOLT | Keterangan |
|---|---|---|
| Font judul | Poppins 500/600/700 | Google Fonts CDN |
| Font isi | Montserrat 400/500/600/700 | Google Fonts CDN |
| Brand | indigo 500 `#6366f1`, 600 `#4f46e5`, 700 `#4338ca` | logo, link, tombol utama, focus ring, tile ikon section |
| Netral | slate 50–950 | latar slate-50 / slate-950, permukaan putih / slate-900, border slate-200/80 |
| Semantik | emerald (online/baik), blue (info/persen), rose/red (offline/kritis), amber (peringatan/DG), slate (LOS/netral) | konsisten di kartu, pill, bar, ikon |
| Radius | kartu 16px, tombol/input 12px, pill penuh, tile ikon 12px, bar sinyal penuh | `rounded-2xl` kartu, `rounded-xl` kontrol |
| Bayang | `shadow-sm` kartu, `hover:shadow-md`, modal `shadow-2xl` | tipis, bukan glow |
| Latar | slate-50 terang / slate-950 gelap; permukaan putih / slate-900 | dark mode penuh (class), toggle + localStorage + `prefers-color-scheme` |

### §1.2 Struktur halaman

- Nav atas 64px, sticky, `bg-white/80` + `backdrop-blur` (kaca), border bawah. Isi: logo (kotak indigo 36px +
  "SmartOLT" + badge pill "NMS GPON"), kanan: pill status sistem ("Sistem Normal", dot berdenyut) + tombol toggle tema.
- Konten `max-w-7xl` terpusat, padding 16/24/32px, jarak antar section 24/32px.
- Header halaman: judul 24/30px bold `tracking-tight` + subteks kecil ("Diperbarui 18:30 · Poll OLT terakhir 18:30",
  ikon jam) + tombol Refresh (putih, border, ikon berputar 650ms saat diklik).
- Grid KPI: 1 / 2 / 4 kolom, gap 16/20px.
- Grid bawah: 7/5 kolom di `lg` (tabel OLT + aktivitas terbaru).

### §1.3 Kartu KPI (4 kartu)

Pola tiap kartu: label uppercase 11–12px `tracking-wider` semibold abu → angka besar 30px bold → tile ikon
44px `rounded-xl` berlatar tint (emerald/blue/rose/slate) → baris bawah konteks 12px (dot + "1 terhubung",
"dari 264" + "86,4%", "LOS 1 · DG 28 (Lainnya 7)", "Semua terkonfigurasi" + ikon centang).
Kartu: putih, `rounded-2xl`, border, `shadow-sm`, hover `shadow-md`.

### §1.4 Kualitas sinyal

- Header section: tile ikon 32px tint indigo + judul 18px semibold + pill kanan ("dari 264 ONU").
- Stacked bar horizontal 5 segmen (tinggi 16/20px, `rounded-full`, gap 2px): Critical merah 4,17%,
  Weak oranye 1,89%, Fair amber 12,12%, Good emerald 68,18%, LOS slate 13,64%. Tiap segmen `title`
  (tooltip) + hover `brightness-110`.
- 5 kartu breakdown (grid 2/3/5): dot warna + nama + persen kanan atas; angka 24px bold berwarna + rentang
  dBm kanan bawah ("< -28 dBm", "-27..-28 dBm", "-25..-27 dBm", "-8..-25 dBm", "Offline").
- Interaksi silang (micro-interaction): hover segmen bar → kartu terkait `ring-2 ring-indigo-500 scale-[1.02]`;
  hover kartu → segmen lain redup ke opacity 0,45.

### §1.5 Tabel OLT

- Header tabel: uppercase 11px `tracking-wider` semibold abu, latar slate-50/80, border bawah.
- Baris: hover slate-50/90, `divide-y`, padding vertikal 16px.
- Nama OLT sebagai link indigo semibold + underline + ikon external-link (hover opacity penuh).
- Pill status: dot hijau berdenyut (`pulse-ring` 1,8 dtk + `animate-ping`) + "Online", latar tint emerald, border.
- Sel ONU: "228/264" + mini progress bar (tinggi 6px, emerald 86,36%).
- CPU/RAM: chip abu 12px semibold ("17%", "19%"). Suhu: pill tint emerald + ikon termometer ("39°C").
- Footer tabel: latar slate-50/60, "Menampilkan 1 dari 1 perangkat OLT" + "Uptime: 42 hari 11 jam".

### §1.6 Aktivitas terbaru

- Header section: tile ikon 32px tint amber + judul 18px + tombol teks "Lihat semua" + chevron.
- Tiap item: kartu latar slate-50/80, border, `rounded-xl`, padding 12px; tile ikon 32px tint per kategori
  (indigo sistem, emerald online, amber DG, rose LOS, red kritis); judul 12px semibold + jam 11px kanan;
  deskripsi 12px abu ("WNG · GPON 0/1:14 · Pelanggan #1042 (-19.4 dBm)").
- Modal "Semua Aktivitas": `max-w-2xl`, `max-h-[85vh]`, filter pill (Semua (8) / Online / Dying Gasp (DG) /
  LOS & Sinyal; aktif = solid indigo, nonaktif = putih berborder), daftar log lengkap, footer tombol Tutup.

### §1.7 Modal detail OLT

`max-w-lg`, `rounded-2xl`, `shadow-2xl`, backdrop gelap + blur. Header: tile ikon 36px tint emerald + judul
16px bold + subjudul 12px ("ZTE C320 · GPON Chassis") + tombol tutup. Isi: grid info 2 kolom (label abu 12px +
nilai semibold; tiap sel kartu slate-50), blok "Utilisasi Perangkat Keras" (3 kotak: CPU/RAM/Suhu, angka 18px
bold), blok "Ringkasan Board GPON" (baris `divide-y` dalam kartu berborder). Footer: latar slate-50, tombol
"Tutup Detail" solid indigo.

### §1.8 Toast & motion

- Toast: kanan bawah, slate-900, ikon centang emerald, teks 12px, muncul 2,8 dtk (geser + fade 300ms).
- Motion: `pulse-ring` (denyut dot status), `animate-ping`, spin refresh, hover `shadow-md`, tekan
  `scale-[0.98]`, transisi 150–300ms. Semua animasi dekoratif kecuali spin refresh (umpan balik aksi).

## §2 Pemetaan ke Nexfiber

### §2.1 Cocok langsung (tanpa mengubah aturan)

| Pola SmartOLT | Padanan Nexfiber | Catatan |
|---|---|---|
| Kartu KPI (§1.3) | Dashboard belum punya baris kartu KPI; angka sudah ada di data (OLT, ONU online/offline, unconfigured) | Kartu KPI menyajikan ulang data yang sudah ada, bukan data baru. Isi tidak bertambah. |
| Tile ikon tint per section (§1.4, §1.6, §1.7) | Header Panel/TableCard saat ini teks saja | Tile 32px tint (fiber/semantik) memberi jangkar visual tiap section. |
| Sinyal interaktif silang (§1.4) | Dashboard sudah punya segmen sinyal (`RX_BUCKETS`, sama dengan SignalBar Configured) | Tinggal tambah interaksi hover bar ↔ kartu (skill micro-interaction). Tanpa ubah data. |
| Aktivitas berikon (§1.6) | Dashboard sudah punya `ActivityFeed` (10 log terakhir, PRD 3.4.2 c5, tiap baris link ke Logs) | Tinggal ubah tampilan item jadi kartu + tile ikon tint per kategori. |
| Modal header tile + subjudul (§1.7) | `ModalShell` (tengah 600px, radius sheet 16px — sudah sama dengan `rounded-2xl` SmartOLT) | Tambah pola header tile + subjudul; lebar 600px tetap. |
| Filter pill di modal (§1.6) | Pola chip/filter sudah ada (Configured, MobileFilterHead) | Pakai pola chip yang sama, bukan pill baru. |
| Toast kanan bawah (§1.8) | `Toast` sudah ada (P1) | Tidak ada yang diubah. |
| Semantik warna (§1.1) | Sudah sejalan (emerald/blue/rose/amber/slate) | Tidak ada yang diubah. |

### §2.2 Perlu diterjemahkan (anti-slop filter)

| Unsur SmartOLT | Terjemahan ke Nexfiber | Alasan |
|---|---|---|
| Indigo brand | Tetap fiber `#0F5C4A` | Indigo adalah brand SmartOLT; fiber terkunci sebagai brand Nexfiber. |
| Poppins + Montserrat (Google Fonts CDN) | Tetap IBM Plex Sans + Mono (self-host via `@fontsource`) | CDN dilarang repo. Peran ganda font dipertahankan: Plex Sans judul+isi, Plex Mono angka/SN. |
| Nav kaca (`backdrop-blur`, putih/80) | Top bar solid, tanpa blur | Tanpa glass (aturan). |
| Dot status berdenyut + `animate-ping` | Dot statis (StatusBadge yang sudah ada) | Tanpa pulse (aturan). |
| Ikon Lucide via CDN | Phosphor Icons (yang sudah dipakai) | Lucide dilarang repo. |
| Tailwind CDN | Tidak relevan | Nexfiber sudah Tailwind v4 build. |
| Kartu `rounded-2xl` 16px | Lihat keputusan D3 | Kartu Nexfiber saat ini 8px (framed-sheet); sheet/modal sudah 16px. |
| Densitas lapang (p-5/6, angka 3xl) | Lihat keputusan D4 | Padding 24px Nexfiber sudah sama; angka KPI 30px diusulkan untuk baris KPI saja. |
| Dark mode penuh | Lihat keputusan D1 | Nexfiber saat ini light-only; dark mode butuh token ganda + skill. |
| Header tabel uppercase | Lihat keputusan D2 | Bertentangan dengan keputusan terkunci #4 (sentence-case, 29 Nov). |

### §2.3 Yang TIDAK diadopsi (bertentangan dengan aturan terkunci)

- CDN apa pun (font, Tailwind, ikon) — aturan repo.
- Glass / `backdrop-blur` — aturan.
- Pulse / ping — aturan.
- Lucide — aturan (Phosphor).
- Indigo sebagai warna brand — fiber terkunci.
- Uppercase header tabel — keputusan #4 terkunci (kecuali user mengubahnya lewat D2).

## §3 Arah yang diusulkan: SmartOLT diterjemahkan ke Nexfiber

Nama kerja: **"SmartOLT diterjemahkan ke Nexfiber"**. Ambil pola dan ritme SmartOLT (kartu KPI, tile ikon,
sinyal interaktif, aktivitas berikon, modal berheader), terjemahkan ke token Nexfiber (fiber, ground `#f4f7f5`,
Plex, radius 8/16, tanpa glass/pulse/CDN), saring lewat anti-slop: tiap elemen harus menjawab satu pertanyaan,
menandai satu masalah, atau diam. Tanpa dekorasi tanpa fungsi.

Usulan token awal (final setelah §6):

- Brand tetap fiber `#0F5C4A`; amber `#B4540A` tetap commit-only (keputusan #1, 29 Nov); semantik tetap.
- Kartu KPI: putih, radius 16px (bila D3 = 16px), padding 20px; label uppercase 11px `tracking-wider`
  semibold abu (label KPI boleh uppercase — ini label kartu, bukan header tabel, jadi tidak melanggar D2);
  angka 30px bold Plex Sans (angka tabular); tile ikon 44px tint; baris bawah konteks 12px.
- Section header: tile ikon 32px tint + judul 18px semibold + konteks kanan (pill/hint). Diterapkan ke
  Dashboard (Kualitas sinyal, OLT, Aktivitas), lalu ke TableCard/Panel di daftar.
- Sinyal: stacked bar + 5 kartu breakdown tetap dari `RX_BUCKETS`; tambah interaksi silang hover
  (bar ↔ kartu) ala §1.4, dengan motion Corporate (200ms, tanpa scale berlebih — `scale-[1.02]` SmartOLT
  diganti ring saja bila terasa berlebihan; diputuskan saat implementasi).
- Tabel: pola SmartOLT §1.5 diterjemahkan — header tetap sentence-case (D2), baris hover tetap, pill status
  dot statis, mini progress bar ONU di OltTable, chip CPU/RAM, pill suhu. Ini sebagian besar sudah ada di
  Nexfiber; yang baru hanya mini progress bar + pill suhu di OltTable Dashboard.
- Aktivitas: item `ActivityFeed` jadi kartu + tile ikon tint per kategori (kategori sudah ada di data log).
- Modal: header tile ikon + subjudul di `ModalShell` (semua modal ONU/OLT ikut, tanpa ubah isi).
- Top bar: tetap 48px solid. Pill status sistem SmartOLT tidak diadopsi kecuali D5 = ya (itu konten baru:
  status agregat di luar Dashboard).
- Dark mode: hanya bila D1 = ya.

Yang sengaja TIDAK diambil dari SmartOLT: nav 64px (Nexfiber 48px), badge "NMS GPON" di logo, tombol toggle
tema (kecuali D1 = ya), `max-w-7xl` (Nexfiber memakai lembar inset, bukan kontainer terpusat), bayang `shadow-md`
saat hover pada kartu KPI (Nexfiber tanpa shadow kecuali sheet/modal — hover cukup perubahan border).

## §4 Skill: yang dimiliki vs yang perlu dari GitHub

### §4.1 Dimiliki (dibaca dan dipakai saat implementasi)

| Skill | Peran di tugas ini |
|---|---|
| `anti-slop-design` (custom) | Saringan utama: tiap elemen harus berfungsi; tolak dekorasi SmartOLT tanpa fungsi (pulse, glass, badge logo) |
| `design-taste-frontend` (custom) | Selera: ritme, tipografi, keputusan "cukup" vs "berlebih" |
| `frontend-design` (custom) | Arah estetika + kritik diri saat merombak UI |
| `web-design-guidelines` (custom, Vercel WIG) | Audit aksesibilitas (label, kontras, target sentuh 44px, `aria`) |
| `vercel-react-best-practices` (custom) | Performa React (memo, lazy, hindari render ulang di interaksi hover sinyal) |
| `motion-design` + `motion` (custom) | Motion Corporate (200–400ms, tanpa overshoot) untuk interaksi silang sinyal |
| `micro-interaction` (vibekoding) | Interaksi hover bar ↔ kartu sinyal (§1.4) |
| `base-design-system` (vibekoding) | Token + pola dasar komponen |

### §4.2 Perlu dari GitHub (ditemukan 2026-11-30)

| Skill | Repo | Lisensi | Bintang | Isi yang dibutuhkan | Install |
|---|---|---|---|---|---|
| `dashboard-design` | `abdiraimov-otabek/dashboard-design-skill` | MIT | 1.187 | KPI tiles, chart, layout dashboard, screenshot QA; dari 127 dashboard nyata + Few/Tufte/NNG | `git clone https://github.com/abdiraimov-otabek/dashboard-design-skill`, salin `skills/dashboard-design` ke `~/workspace/custom-skills/dashboard-design` |
| `dark-mode-token-migration` | `ever-just/agentskills` | MIT | — | Migrasi token terang→gelap | Hanya bila D1 = ya |
| `design-tokens` (hanya folder itu) | `plugin87/ux-ui-agent-skills` | MIT | repo 3.250 | Merapikan token bila radius/dark mode berubah | Bila D3/D1 mengubah token |
| Alternatif `dashboard-design` | `ArnavPuri/designskills` | MIT | 17 | KPI tiles, tabel data, status badge, indikator real-time; se-repo dengan skill `dark-mode` | Cadangan bila abdiraimov-otabek tidak cocok |
| Alternatif `dashboard-design` | `valewnrt/design-skills` | MIT | — | Dashboard + admin panel + dark mode + color system | Cadangan |

Catatan instalasi (jujur): pengambilan `SKILL.md` lewat jalur browser pada 2026-11-29 gagal pemeriksaan
keamanan runtime (prompt-injection dan execution-risk) untuk 3 skill yang direkomendasikan saat itu, dan
kontennya tidak boleh diproses. Jalur lain sudah diverifikasi hari ini: `git clone --depth 1` repo
`abdiraimov-otabek/dashboard-design-skill` berhasil, isinya `skills/dashboard-design/SKILL.md` + `references/`.
Instalasi tetap butuh persetujuan user (keputusan D8) karena skill adalah instruksi pihak ketiga yang masuk
ke workspace.

## §5 Rencana tahap

Mengikuti pola redesign 2026-11-29 (tahap -1 → 8). Aturan deploy baru berlaku: tiap tahap yang lolos
build + check langsung push + deploy tanpa tanya.

- Tahap -1: install skill yang disetujui (D8).
- Tahap 0: keputusan §6 (D1–D8) dikunci dan dicatat di DESIGN.md §15.3.
- Tahap 1: token — radius kartu, angka KPI, tile ikon, semantik (hanya yang berubah lewat keputusan).
- Tahap 2: Dashboard — baris kartu KPI, sinyal interaktif, OltTable (mini progress + pill suhu),
  ActivityFeed berikon.
- Tahap 3: Daftar — header section tile ikon di Configured/Unconfigured/Logs; tabel mengikuti pola §1.5
  yang sudah diterjemahkan (tanpa ubah isi/filter).
- Tahap 4: Detail + modal — header tile + subjudul di ModalShell; OltDetail/OnuDetail mengikuti.
- Tahap 5: Settings/Login + top bar (hanya bila D5 mengubah sesuatu).
- Tahap 6: verifikasi (build + check + screenshot QA ala dashboard-design), docs, deploy.

## §6 Keputusan yang butuh pemilik

| # | Keputusan | Pilihan | Rekomendasi |
|---|---|---|---|
| D1 | Dark mode (SmartOLT punya penuh; Nexfiber light-only) | A: ya, adopsi dark mode penuh. B: tidak, tetap light-only. | B (lebih dulu; dark mode = token ganda + skill + QA ganda. Bisa tahap sendiri nanti bila diminta.) |
| D2 | Header tabel | A: tetap sentence-case (terkunci #4, 29 Nov). B: ikut SmartOLT uppercase `tracking-wider`. | A (keputusan terkunci; uppercase hanya untuk label kartu KPI, bukan header tabel). |
| D3 | Radius kartu konten | A: tetap 8px (framed-sheet). B: naik 16px (SmartOLT). | B untuk kartu KPI/panel, A tetap untuk TableCard — atau satu suara: B semua kartu konten. |
| D4 | Densitas | A: tetap medium (baris 48px, padding 24px). B: ikut SmartOLT lebih lapang (angka KPI 30px, padding 20/24px). | B hanya untuk baris KPI; A untuk tabel (tetap padat). |
| D5 | Top bar | A: tetap 48px solid. B: 64px + pill status sistem (konten baru). | A (pill status = konten baru di luar Dashboard; status sudah ada di Dashboard). |
| D6 | Scope | A: Dashboard dulu, nilai, baru lanjut ke daftar/detail. B: seluruh aplikasi sekaligus. | A (lebih aman; Dashboard adalah layar yang dicontoh file SmartOLT). |
| D7 | Brand | A: tetap fiber `#0F5C4A`. B: ganti indigo SmartOLT. | A (tanpa diskusi panjang; indigo adalah brand mereka). |
| D8 | Install skill | A: ya, install `dashboard-design` (abdiraimov-otabek) via git clone. B: tidak, pakai skill yang sudah ada saja. | A (jalur clone terverifikasi; skill ini yang paling relevan + MIT + terawat, update 5 hari lalu). |

Keputusan yang tidak perlu ditanya (sudah terkunci aturan): font tetap Plex (tanpa CDN), ikon tetap Phosphor
(tanpa Lucide), tanpa glass, tanpa pulse, tanpa gradient.
