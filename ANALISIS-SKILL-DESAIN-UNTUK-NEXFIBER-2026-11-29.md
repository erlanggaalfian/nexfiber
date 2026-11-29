# Analisis Skill Desain / Web UI-UX untuk Nexfiber

Tanggal: 2026-11-29
Sumber yang dibaca: `SKILL.md` tiap skill di bawah (bukan dari nama saja) + kode frontend Nexfiber + `DESIGN.md` saat ini.
Prinsip: warna 100% Nexfiber (§3), `DESIGN.md` menang atas skill bila konflik, tanpa dependensi baru, tanpa sticky header (keputusan terkunci 2026-10-29).

## 1. Inventaris: apa yang dimiliki

| Skill | Lokasi | Status di Nexfiber |
|---|---|---|
| anti-slop-design | `~/workspace/custom-skills/` | Sudah dipakai sebagai penegak |
| design-taste-frontend (tasteskill v2) | custom-skills | Sudah dipakai (arah + app-screens) |
| web-design-guidelines (Vercel WIG) | custom-skills | Sudah dipakai sebagai audit |
| vercel-react-best-practices | custom-skills | Dipakai sebagian (aturan React saja) |
| frontend-design (anthropics) | custom-skills | Belum diterapkan sistematis |
| base-design-system (vibekoding) | custom-skills | Sudah diadopsi 2026-10-31 |
| motion-design (LottieFiles) | custom-skills | Belum diterapkan |
| motion (Motion library) | custom-skills | Tidak cocok (lihat §4) |
| micro-interaction (vibekoding) | `~/workspace/vibekoding/skills/` | Belum diterapkan (baru) |
| selera-visual / desain-bersih / standar-web / arah-desain (vibekoding) | vibekoding/skills | Duplikat persis dari 4 skill di atas |
| form-design (sistem) | `/opt/muse/skills/` | Tidak cocok untuk form aplikasi |
| particle-*, anatomy-*, hairline-*, remotion-* | custom-skills | Tidak cocok (website pribadi / video) |
| find-skills | custom-skills | Meta-skill, bukan untuk diterapkan ke UI |

Temuan penting: 4 skill vibekoding adalah salinan verbatim dari skill custom yang sudah ada
(selera-visual = design-taste-frontend, desain-bersih = anti-slop-design,
standar-web = web-design-guidelines, arah-desain = frontend-design). Satu-satunya skill
vibekoding yang benar-benar baru isinya adalah **micro-interaction** dan **base-design-system**
(yang terakhir sudah diadopsi).

## 2. Yang sudah diterapkan (jangan diulang)

- **anti-slop-design**: jadi filter setiap perubahan UI. Bukti: tidak ada gradient/glass/pulse,
  token sekali di `index.css`, larangan pill badge (§6), kartu lunak satu bahasa (§8).
- **design-taste-frontend**: arah panel-instrumen, dial ENERGY 1 / RHYTHM 1 / MOTION 2,
  motif signal bar sebagai identitas, run app-screens untuk layar kerja.
- **web-design-guidelines**: audit konsistensi 2026-10-31 (0 BERAT, 5 SEDANG, 19 RINGAN) —
  semua SEDANG + 12 RINGAN sudah diperbaiki dan ter-commit `507b7ad`.
- **vercel-react-best-practices**: aturan React yang relevan sudah jadi kebiasaan
  (derived state saat render, tanpa komponen di dalam komponen). Aturan Next.js/RSC
  tidak berlaku (Nexfiber Vite + SPA, bukan Next.js).
- **base-design-system (vibekoding)**: Toast, Switch, MobileFilterHead, judul diketuk,
  input 16px mobile, kontrak lipat keyboard — sudah live di `507b7ad`.

## 3. Yang bisa diterapkan (diurutkan dampak / risiko)

### P1 — motion-design + micro-interaction: identitas gerak resmi

Nexfiber sudah punya token motion presisi di `DESIGN.md` §2.1 (micro 100ms, hover 150ms,
fade 200ms, panel 250ms, entrance 300ms, stagger 40–60ms maks 5 item, total ≤500ms,
hanya `transform`/`opacity`, `prefers-reduced-motion` dihormati). Yang belum ada adalah
**kepribadian gerak yang dinamai** dan audit konsistensi pola terhadap katalog.

Yang bisa diterapkan:
- Tetapkan arketipe **Corporate** (motion-design): durasi 200–400ms,
  easing `cubic-bezier(0.2, 0, 0, 1)`, overshoot 0–3%. Ini cocok dengan dial MOTION 2
  yang sudah ada — bukan arah baru, melainkan nama + kunci untuk token yang sudah ada.
- Tiga konstanta identitas gerak di `DESIGN.md` §2.1: satu easing tanda tangan
  (sudah `ease-out` di semua token — kunci itu), palet durasi 3 langkah
  (100 / 200 / 300ms — sudah ada — kunci itu), satu pola entrance
  (fade + rise 8px — sudah ada — kunci itu).
- Audit pola micro-interaction (vibekoding) terhadap komponen yang sudah ada:
  Toast (slide+fade 350ms — cek terhadap token `motion-fade` 200ms, kemungkinan
  Toast memakai 350ms dari skill vibekoding, bukan 200ms dari §2.1 — selaraskan),
  Switch (knob 100ms — sudah cocok), chevron accordion/MobileFilterHead
  (putar 200ms — cek), bottom-sheet (350ms — cek terhadap `motion-panel` 250ms),
  press tombol/kartu (scale 0.98–0.99, 150ms — sudah ada di §2.1).
- R17 yang masih terbuka: wiring Toast ke alur job nyata (butuh pelacakan origin job —
  fitur baru, bukan sekadar ganti komponen). Motion-design memberi pola feedback-nya
  (success pop, error shake 300–400ms tanpa overshoot); pelacakan origin tetap
  pekerjaan backend/frontend terpisah.
- Larangan yang ditegaskan ulang: tanpa pulse/denyut, tanpa bounce, tanpa animasi
  berulang — sudah di §2.1, tapi belum ada pemeriksaan otomatisnya.

Risiko: rendah. Semua perubahan berupa penyelarasan durasi/easing yang sudah ada.
Tidak ada dependensi baru (CSS murni).

### P1 — web-design-guidelines: audit ulang komponen baru

Audit 2026-10-31 dilakukan sebelum Toast/Switch/MobileFilterHead/judul diketuk/
baris sinyal satu baris ada. Komponen-komponen itu belum pernah diaudit WIG.
Yang bisa diterapkan:
- Toast: `role="status"`/`aria-live`, tidak menggeser layout (`position: fixed` —
  sudah), kontras teks di atas token, tombol tutup terjangkau keyboard.
- Switch: `role="switch"` + `aria-checked` (sudah), fokus terlihat, label terikat.
- MobileFilterHead: `aria-expanded` (sudah), hit-area ≥44px di HP.
- Judul Dashboard diketuk: harus berupa `<button>` asli, bukan span dengan onClick.
- Baris sinyal satu baris: segmen yang bisa diklik harus berupa link/button asli
  dengan nama aksesibel ("Sinyal kritis: 3 ONU"), bukan div klik.

Risiko: rendah, audit read-only dulu, perbaikan setelah laporan.

### P1 — vercel-react-best-practices (subset React/Vite): performa daftar panjang

Fakta kode saat ini: tidak ada `React.lazy` di `src/`, tidak ada `content-visibility`,
hanya 1 file halaman memakai `useMemo`, `dist/` 1,1 MB, `@tanstack/react-virtual`
sudah jadi dependensi tapi tidak ditemukan pemakaian di `*.tsx`.
Yang bisa diterapkan (tanpa dependensi baru):
- `bundle-dynamic-imports`: muat malas (React.lazy + Suspense) komponen berat yang
  tidak dibutuhkan saat pertama buka — grafik OnuDetail (SVG/uPlot), drawer/modal
  besar (AuthorizeOnu, LocationModal), halaman Settings. Vite mendukung ini tanpa
  `next/dynamic`.
- `rendering-content-visibility`: `content-visibility: auto` untuk baris tabel
  Configured/Unconfigured/Logs yang panjang — render hanya yang terlihat.
- `rerender-use-deferred-value`: input filter Configured/Unconfigured dibungkus
  `useDeferredValue` supaya mengetik tetap responsif saat daftar ribuan baris.
- `rerender-memo`: memo-kan komponen baris tabel + sel metrik Dashboard yang
  dihitung dari data polling tiap menit (hindari render ulang seluruh tabel saat
  satu nilai berubah).
- `async-parallel`: cek halaman yang memuat beberapa query berurutan — gabungkan
  dengan `Promise.all` / query paralel TanStack Query bila independen.
- Cek `@tanstack/react-virtual`: bila memang tidak terpakai, hapus dari dependensi;
  bila dipakai di tempat lain, terapkan virtualisasi ke daftar ONU panjang.

Risiko: sedang. Perubahan render harus diuji dengan build + check; virtualisasi
mengubah perilaku scroll dan perlu verifikasi manual.

### P2 — frontend-design: audit kata (copy) dan state kosong/gagal

Skill ini paling kuat di dua hal yang belum pernah diaudit sistematis di Nexfiber:
kata-kata antarmuka dan momen gagal/kosong.
Yang bisa diterapkan:
- Konsistensi nama aksi di seluruh alur: tombol yang sama memakai kata yang sama
  dari awal sampai toast hasilnya ("Authorize" → toast "ONU diotorisasi", bukan
  "Berhasil"). Cek: Authorize, Reboot, Apply, Simpan, Terapkan.
- State kosong sebagai undangan bertindak, bukan suasana: Unconfigured kosong
  ("Belum ada ONU tak dikenal — ONU baru akan muncul di sini setelah terdeteksi"),
  Logs kosong, hasil filter kosong (sudah ada? cek).
- Pesan gagal sebagai arah, bukan permintaan maaf: pesan job gagal harus menyebut
  apa yang terjadi + apa yang bisa dilakukan ("Gagal: OLT tidak menjawab dalam
  5 detik. Periksa koneksi OLT lalu coba lagi."), bukan "Maaf, terjadi kesalahan".
- Prinsip "satu hal yang diingat": motif signal bar sudah jadi identitas —
  jangan tambah motif kedua. Audit ini memastikan tidak ada elemen baru yang
  bersaing jadi "hal kedua".

Risiko: rendah. Hanya kata-kata dan teks state; tidak mengubah perilaku.

### P2 — anti-slop-design referensi 19 (visualisasi data): audit grafik

Nexfiber punya 3 grafik kustom di OnuDetail (RxChart, LiveChart, TrafficHistoryChart)
+ GraphData di Settings. Referensi 19 memberi aturan yang belum pernah dicek formal:
- Sumbu-y grafik bar dimulai dari nol (bukan dipotong).
- Nilai tidak hanya tersedia di hover tooltip — angka penting (min/rata-rata/maks)
  sudah ada di legend (cek apakah semua grafik memilikinya).
- Konsistensi warna seri sudah diperbaiki oleh commit kamu `3fc5a55`
  (upload=ink, download=fiber, OLT Rx=ink) — audit ini memverifikasi tidak ada
  seri baru yang melanggar.
- Kepadatan: grafik harus tetap terbaca di HP (label sumbu tidak bertumpuk).

Risiko: rendah, audit read-only dulu.

### P2 — design-taste-frontend (app-screens): putaran inspeksi before/after

Skill ini punya run khusus app-screens dengan `inspect.mjs --app` (screenshot
1440/768/390 + pengukuran + kritik 14 langkah). Yang bisa diterapkan:
- Jalankan inspeksi pada build produksi Nexfiber (bukan dev server), simpan
  sebagai "before", kritik, perbaiki 3 masalah terbesar, inspeksi lagi sebagai
  "after", bandingkan angkanya.
- Batasan lingkungan: Playwright `.layout.mjs` tidak bisa jalan di VM ini
  (keterbatasan yang sudah diketahui); `inspect.mjs` butuh Chrome + Node 22 —
  perlu dicek ketersediaannya sebelum menjanjikan putaran ini. Bila tidak bisa,
  gantinya adalah audit kode + checklist manual di browser kamu.

Risiko: sedang, tergantung ketersediaan Chrome/Node 22 di VM.

### P3 — vibekoding modul-dalam / kode-minimal / audit-kode / review-kode

Bukan skill desain visual, tapi menjaga agar sistem desain tidak rusak oleh
pertumbuhan kode:
- `modul-dalam`: satu komponen satu tanggung jawab — cek `crud.tsx`/`data.tsx`
  yang sudah besar dan dipakai lintas halaman.
- `kode-minimal`: hapus kode mati terkait desain (mis. `build_state` yang sudah
  diketahui mati, `build_speed_profile` + testnya yang masih menunggu keputusan).
- `audit-kode` / `review-kode`: review berkala terhadap file komponen UI baru.

Risiko: rendah–sedang; sebagian item sudah ada di daftar tunggu (lihat §5).

## 4. Yang tidak cocok (dengan alasan)

- **motion (Motion library)**: skill ini soal pustaka animasi (dulu Framer Motion).
  Nexfiber dilarang menambah dependensi tanpa izin, dan semua gerak yang dibutuhkan
  sudah tercakup CSS + token §2.1. Yang diambil hanya prinsipnya dari
  **motion-design**, bukan pustakanya.
- **form-design (sistem)**: skill ini untuk formulir survei/pengumpul jawaban
  (Google Forms/Typeform) — bukan form aplikasi. Form Nexfiber (AuthorizeOnu,
  tambah OLT, VLAN, speed profile) diatur oleh anti-slop-design ref 06/12 +
  web-design-guidelines, bukan skill ini.
- **particle-flow-morph, photo-frame-particles, particle-placement-visibility,
  anatomy, anatomy-reveal, hairline-***: dibuat untuk website pribadi dan video.
  Di konsol NOC yang padat, partikel dan morph melanggar dial MOTION 2
  (tanpa gerak dekoratif, tanpa particle) dan akan terasa seperti alarm.
  Jangan diterapkan di Nexfiber.
- **remotion-***: untuk produksi video. Tidak relevan untuk aplikasi web ini.
- **sepoikata_***: otomasi Instagram. Tidak relevan.
- **netravision_production_hardening**: milik proyek lain.

## 5. Daftar tunggu yang bersinggungan (bukan bagian analisis ini)

- R17 toast-wiring (butuh pelacakan origin job).
- Per-row JobTrace di OltManagement test-connection.
- Halaman `/settings/presets` mandiri (saat ini tab di Splitters).
- Hapus `build_speed_profile` + testnya.
- Cek visual browser nyata untuk pola mobile baru (filter lipat, judul diketuk,
  toast di atas bottom nav, baris sinyal satu baris) — belum pernah dilakukan.
- Deploy ke server via `update.sh` (push ≠ deploy).

## 6. Usulan urutan kerja (menunggu perintah)

1. **Motion + micro-interaction (P1)**: kunci arketipe Corporate di §2.1,
   selaraskan durasi Toast/bottom-sheet dengan token, audit pola.
2. **Audit WIG komponen baru (P1)**: laporan temuan, perbaiki.
3. **Performa React (P1)**: lazy-load grafik/modal, content-visibility,
   deferred filter, memo baris — dengan build + check tiap langkah.
4. **Kata + state kosong/gagal (P2)**: audit copy, perbaiki teks.
5. **Audit grafik (P2)**: cek aturan visualisasi data.
6. **Putaran inspeksi app-screens (P2)**: bila Chrome/Node 22 tersedia.
