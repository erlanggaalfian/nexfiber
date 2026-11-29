# Analisis Simple-Modern Nexfiber — Redesign dengan Isi 1:1

Tanggal: 2026-11-29. Metode: 6 subagent paralel (4 auditor halaman read-only,
1 pencari skill GitHub, 1 deal arah via `draw.mjs --app`), ditambah spot-check
koordinator atas klaim paling berdampak (durasi dialog 225ms, tracking header
tabel 0.05em, `autoFocus` 33 kemunculan, tab bar OltDetail `sticky top-14`,
elipsis ASCII, keberadaan 3 file `direction.json` di `/tmp/nexfiber-taste/`).
Tidak ada kode diubah dalam analisis ini.

## 0. Mandat dan aturan main

Keputusan user yang mengikat analisis ini:

1. **Tujuan: seluruh halaman dan popup terlihat simpel dan modern.**
2. **BOLEH meninggalkan desain yang saat ini** — palet, tipografi, densitas,
   layout, dan bahasa komponen boleh berubah.
3. **ISI YANG DISAJIKAN TIDAK TAMBAH ATAU BERKURANG — hanya desainnya.**
   Data, fitur, field, dan aksi yang tampil saat ini harus tetap tampil sama
   persis sesudah redesign. Setiap usulan di laporan ini menyebut konten apa
   yang dipertahankan.
4. **Keputusan terkunci di DECISIONS.md tetap berlaku** (larangan sticky
   header tabel, peran/cakupan OLT, semua aksi OLT = job, tanpa optimistic
   update, bucket sinyal 4 level + LOS) kecuali ditandai eksplisit sebagai
   "butuh keputusan user".
5. **Setiap penyimpangan dari DESIGN.md / selera di AGENTS.md dicantumkan
   eksplisit dengan alasan** (lihat §3.5 dan §6).
6. **Klarifikasi performa 2026-11-29 15:59 WIB:** optimasi performa
   (lazy-load, virtualisasi, deferred render) BOLEH meski mengubah kapan /
   bagaimana konten dirender, selama semua informasi tetap bisa diakses.

### 0.1 Patokan 1:1 = kode yang ada, bukan spek

Inventaris §1 disusun dari **kode yang ada**, bukan dari PRD/DESIGN. Alasannya:
audit menemukan selisih isi antara kode dan spek di hampir semua halaman.
Redesign tidak boleh "memperbaiki" selisih itu diam-diam — selisih dicatat di
§1 sebagai `[SELISIH SPEK]` dan diputuskan di §6. Mencampur patokan kode dan
patokan spek akan membuat 1:1 tidak bisa dicek.

### 0.2 Yang sudah diperbaiki P1 (2026-11-29, belum commit/push)

Pekerjaan P1 (motion + WIG + performa) SELESAI paralel dengan analisis ini,
build + check lulus, belum commit/push. Temuan auditor yang sudah tertutup P1
ditandai `[SUDAH P1]` di §2 dan tidak masuk rencana §5:

- Motion: identitas Corporate dikunci di DESIGN.md §2.1; overlay ModalShell
  150→200ms; Toast ternyata sudah 200ms sesuai token.
- WIG: label wajib Switch; chevron filter 150→100ms; aria-label segmen sinyal
  + judul Dashboard; parent menambahkan aria-hidden ikon Layout, chevron judul
  100ms, popover MultiFilter 150→200ms, elipsis `…` global, tombol tutup Toast
  hit-area 44px, hapus keyframe drawer mati.
- Performa: 12 route lazy + modal OnuDetail lazy; content-visibility baris
  42px; deferred cari Logs; memo baris + pickedSet O(1); hapus dependensi tak
  terpakai `@tanstack/react-virtual` dan `uplot`; `index.js` 897.862 →
  570.046 byte (-36%), dist total 1.044.301 → 1.049.829 byte. GraphData
  sengaja tetap eager (dipatok test).
- Follow-up P1 yang masih terbuka (masuk rencana §5): `<tr onClick>`
  Dashboard, hit-area segmen sinyal ~30px, animasi keluar Toast (butuh
  tunda-unmount), dan cek browser nyata: transisi route Skeleton, modal
  OnuDetail klik pertama, content-visibility di `<tr>` berisiko geser lebar
  kolom (table-layout auto).

## 1. Inventaris isi — patokan "tidak tambah/berkurang"

### 1.1 Dashboard — `/` (`pages/Dashboard.tsx`, 397 baris)

- Baris judul: judul "Dashboard" (h1 sr-only di <lg via `PageTitle`,
  `data.tsx:119`); teks "Diperbarui HH:MM" (`:335`); teks "Poll OLT terakhir
  HH:MM" (`:336`); tombol **Refresh** (ArrowClockwise, refetch, disabled saat
  fetching, `:337-339`). Auto-refresh 60 detik (`:311`).
- Judul diketuk mobile (`:341-370`): tombol judul + chevron, `aria-expanded`,
  panel lipat berisi dua baris info yang sama, hanya <768px.
- Strip 4 sel (`Strip`, `:63-86`): OLT Aktif (angka + "{n} terhubung", link
  `/settings/olts` hanya manager); ONU Online (angka + "dari {total}", link
  `/configured?status=online`); ONU Tidak Online (angka + "LOS {n} · DG {n}",
  link `/configured` 5 status, aksen atas `bg-down`, dot, tint `bg-down/5`
  bila >0); Unconfigured (angka, link `/unconfigured`, aksen atas `bg-amber`,
  dot, tint `bg-amber/5` bila >0). Angka `text-metric` mono tabular (`:50`).
  `[SELISIH SPEK]`: PRD §3.4.2 / DESIGN §12.2 menulis sel Unconfigured berisi
  tombol **Scan baru**; di kode tidak ada.
- Baris Kualitas sinyal (`SignalRow`, `:92-141`): label "Kualitas sinyal"
  uppercase; 5 segmen klikabel (Critical, Weak, Fair, Good, LOS), tiap segmen
  label + angka mono + mini-bar proporsional `w-10 h-1`, link ke
  `/configured?signal=…` dengan `aria-label`; teks penutup "dari {total} ONU".
- Banner sebagian gagal (`:360-368`): `role="alert"`, "{n} dari {total} OLT
  gagal dipolling. Data di bawah mungkin kedaluwarsa." + daftar nama OLT;
  hanya bila ada OLT non-online.
- Tabel OLT (`OltTable`, `:163-226`): section kartu "OLT"; kolom OLT (nama
  link ke Detail OLT, truncate max-w-60 + title), Status (StatusBadge
  berlabel), ONU (bar rasio 48×4 + "online/total"), CPU %, RAM %, Suhu °C
  (mono, rata kanan, "—" bila null); baris klik penuh ke `/olt/:id`; urutan:
  OLT tidak online dulu, lalu rasio online terendah. Mobile: kartu per OLT
  (nama + StatusBadge, "ONU {bar} online/total", "CPU … · RAM … · Suhu …").
  `[SELISIH SPEK]`: PRD §3.4.2 menulis kolom Alamat IP dan Status SNMP +
  waktu poll terakhir; di kode tidak ada keduanya.
- Aktivitas terbaru (`ActivityFeed`, `:229-258`): 10 baris (titik status,
  username fallback "sistem", label kategori, serial mono, "@ {nama OLT}",
  waktu relatif), tiap baris link ke `/logs?q={serial}`; link "Lihat semua"
  ke `/logs`.
- State: loading `DashboardSkeleton` (teks "Menarik data dari OLT …",
  bentuk strip + baris sinyal + tabel, tanpa shimmer); error `ErrorState`
  "Gagal memuat Dashboard: {pesan}" + Coba lagi; kosong tabel OLT "Belum ada
  OLT terdaftar."; kosong aktivitas "Belum ada aktivitas.".
- Motion: strip stagger + sel hover-lift, entrance section, garis atas
  teal-glow 2 detik saat nilai berubah di auto-refresh, transisi lebar bar
  300ms, `motion-reduce` dihormati.

### 1.2 Unconfigured — `/unconfigured` (`pages/Unconfigured.tsx`, 117 baris)

- Baris judul (`:44-53`): "Unconfigured"; "{n} ONU"; "Scan terakhir
  {waktu}"; tombol **Scan ulang** (job `sync_unconfigured`, label sibuk
  "Meminta scan …").
- Filter OLT (`:55-64`): dropdown "Tampilkan per OLT" (`aria-label`),
  "Semua OLT" + daftar nama OLT; nota `role="status"` (mis. "Job scan ulang
  #{id} dibuat." / pesan error).
- Tabel via `TableCard` (`:66-116`): OLT (truncate max-w-44 + title), Slot
  (mono, rata kanan), Port PON (mono, rata kanan), Nomor seri (mono semibold),
  Tipe deteksi ("—" bila null, truncate max-w-40 + title), Pertama terlihat
  (tanggal-waktu), Terlihat (relatif, mono), Aksi **Otorisasi** (teks tautan
  fiber → `/unconfigured/authorize/{oltId}/{serial}`). Mobile: kartu per ONU
  (serial mono; "OLT · slot/port · tipe"; "Pertama … · Terlihat …"; tombol
  Otorisasi penuh lebar `min-h-11`).
  `[SELISIH SPEK]`: PRD §3.4.3 / DESIGN §12.3 menulis kolom **Shelf** dan
  **Rx saat terdeteksi**; di kode tidak ada keduanya (komentar `:4-7`: Rx
  sengaja tidak ditampilkan karena `unconfigured_onus` tidak menyimpan Rx).
- State via `TableCard`: loading skeleton + "Memuat ONU belum terdaftar …";
  kosong "Tidak ada ONU baru. Scan terakhir {waktu}." + tombol **Scan ulang**
  sebagai emptyAction; error ErrorState + Coba lagi. Auto-refresh 60 detik.

### 1.3 Configured — `/configured` (`pages/Configured.tsx`, 467 baris)

- Baris judul (`:260-277`): "Configured"; "{n} ONU"; dropdown **Sync
  pelanggan …** (manager saja, pilih OLT → job sync); tombol **Export CSV**
  (label sibuk "Menyiapkan …", mengikuti filter).
- Filter desktop (`:212-258`): input cari ("Nama, SN, alamat, PPPoE,
  external ID …", `aria-label="Cari ONU"`, debounce 300ms); MultiFilter OLT,
  Status; tombol **Filter lainnya** / "Sembunyikan filter"
  (`aria-expanded`); di baliknya MultiFilter Sinyal, Tipe, Profile download,
  Profile upload, VLAN, Zone, Splitter; tombol **Reset** (quiet, bila ada
  filter/cari aktif). Semua filter tersimpan di URL.
- Filter mobile (`:285-292`): `MobileFilterHead` ("Filter · N aktif") berisi
  kontrol filter yang sama persis (satu fungsi, DRY).
- Chip filter aktif (`:294-304`): satu chip per nilai ("{Judul}: {label}" +
  tombol hapus ✕); Reset terpisah di baris kontrol.
- Nota/error (`:306-314`): teks `role="status"` hasil job/ekspor; peringatan
  `text-warn` bila total > 50.000 ("Export CSV hanya mengekspor 50.000 dari
  {total} baris (batas backend).").
- Tabel via `TableCard` (`:316-393`): checkbox pilih (header: pilih semua di
  halaman ini, `aria-label`); Status (ikon-saja, `title` + sr-only); Nama
  pelanggan (break-words); Serial number (mono); OLT · PON (mono,
  break-words); VLAN (mono); Splitter (hidden <lg); Zone (hidden <lg); Rx ONU
  (`SignalBar` + dBm); Rx OLT (mono, rata kanan, hidden <lg, "—" bila null);
  Terlihat (relatif, mono). Baris diklik = Detail ONU; checkbox per baris
  (`aria-label="Pilih {serial}"`). Mobile: kartu per ONU (nama + checkbox +
  StatusBadge berlabel; serial · OLT · slot/port:index; SignalBar + "VLAN …"
  + "Terlihat …").
  `[SELISIH SPEK]`: PRD §3.4.5 menulis filter **Board** dan **Port**, tombol
  **Terapkan**, kolom Aksi (**Detail**), aksi massal **Reboot / Ubah speed
  profile / Pindah zone**; di kode tidak ada filter Board/Port, tidak ada
  tombol Terapkan (filter langsung diterapkan), tidak ada kolom Aksi Detail
  (baris diklik), aksi massal adalah Reboot / Resync config / Nonaktifkan /
  Hapus (manager saja) — tanpa Ubah speed dan Pindah zone.
- Pagination (`:395-410`): "{awal}–{akhir} dari {total}"; "‹ Sebelumnya" /
  "Berikutnya ›" + "halaman / total"; per halaman 25/50/100/200.
- Bar aksi massal (`:412-424`, sticky bawah): "{n} dipilih"; **Reboot**,
  **Resync config**, **Nonaktifkan**, **Hapus** (danger, manager saja),
  **Batal pilih**.
- Dialog konfirmasi massal (`:426-439`): "{Aksi} {n} ONU?", "Satu job dibuat
  per ONU…" (+ kalimat hapus untuk Hapus), tombol aksi + batal, tampilkan
  error job.
- State: loading "Memuat ONU terkonfigurasi …"; kosong "Tidak ada ONU yang
  cocok dengan filter ini."; error via TableCard + Coba lagi. Auto-refresh
  60 detik.

### 1.4 AuthorizeOnu — `/unconfigured/authorize/:oltId/:serial` (`pages/AuthorizeOnu.tsx`, 408 baris)

- Link kembali "← Unconfigured" (`:330`); judul "Otorisasi ONU".
- Baris preset (`:335-353`): dropdown "Gunakan preset" ("Tidak ada preset" +
  daftar preset); input "Nama preset baru"; tombol **Simpan sebagai preset**
  (disabled bila nama kosong/sedang menyimpan, penuh lebar di mobile).
- Identitas terkunci (`:355-358`): teks mono "{serial} · {nama OLT} ·
  {slot}/{port} · {tipe}" + nota `role="status"`.
- Panel Layanan (`:366-423`): Tipe ONU \*; Profile download \*; Profile
  upload \*; VLAN \*; Mode ONU \* (dropdown Routing/Bridging); Mode WAN \*
  (hanya bila Routing; Setup via webpage ONU / DHCP / Static IP / PPPoE);
  PPPoE username \* + PPPoE password (hanya Routing + PPPoE). Validasi inline
  satu baris di bawah field (`Field`, `crud.tsx:26-33`).
- Panel Pelanggan (`:425-472`): Nama pelanggan \* (autoFocus); Customer ID
  \*; Kontak (HP/WA); Alamat; ONU External ID; Zone (dropdown, "Tanpa zone");
  Splitter (ODB) + Port splitter (dua kolom; port terpakai tidak muncul,
  dropdown port disabled bila splitter belum dipilih); Latitude + Longitude
  (inputMode decimal) + tombol **Gunakan GPS**.
  `[SELISIH SPEK]`: PRD §3.4.4 tidak mencantumkan field **Customer ID**
  (wajib di schema); PRD/DESIGN §12.4 menulis Mode ONU sebagai radio
  Routing/Bridging, kode memakai dropdown; isi dan pilihan nilainya sama.
- Footer aksi (`:386-405`): **Batal** (kembali); **Otorisasi** amber
  `variant="primary"` (label sibuk "Mengirim ke OLT …", disabled saat job
  berjalan); bila job gagal, tombol berubah jadi **Resync (perbaiki baris
  gagal)** + teks penjelas dua kalimat tentang duplikat serial dan jalur
  resync. Error authorize/job teks merah `role="alert"`. Mobile: footer
  sticky bawah, tombol penuh lebar, safe-area.
- State: loading Skeleton "Memuat ONU …" 4 baris; error query ErrorState +
  Coba lagi; ONU tidak ditemukan ErrorState "{serial} tidak ada di daftar
  unconfigured OLT ini (mungkin sudah diotorisasi)." (tanpa Coba lagi).
  Sukses job → navigasi otomatis ke Detail ONU.

### 1.5 Detail ONU — `/onu/:id` (`pages/OnuDetail.tsx`, 2.111 baris)

`[SELISIH SPEK PENTING]`: DESIGN §12.6 dan PRD §3.4.6 menulis **8 tab**
(Status, Running config, Info software, Speed, Mode, Ethernet, WiFi,
TR-069). Implementasi adalah **satu halaman scroll panjang dengan section**,
tanpa tab navigasi konten (satu-satunya `role="tab"` di file adalah toggle
rentang grafik 24j/7j/30j). Pemetaan isi ke nama tab spek di bawah supaya
patokan 1:1 tetap bisa dipakai.

- Strip identitas (`:1414-1422`): nama pelanggan, StatusBadge + alasan down,
  chip SN mono, link nama OLT, `gpon-onu_1/slot/port:index`. Link kembali
  "← Configured" desktop saja (`:1408`). Judul h1 hanya sr-only "Detail ONU"
  (`:1401`). Nota hasil aksi teks `role="status"` (`:1403-1405`).
- Kartu Status Perangkat (`:1429-1485`): tombol Muat ulang (refetch detail +
  fetch IP), label `auto-refresh 15s` saat LIVE aktif. Dua RxBox: ONU Rx
  1490nm dan OLT Rx 1310nm, nilai mono `text-metric`, badge bucket, signal
  bar 3 segmen di bawah angka, catatan `Normal -8,0 s/d -27,0 dBm`. Telemetri
  6 baris: Jarak kabel, Status match, Status konfigurasi, Bias laser,
  Terakhir online, Terakhir down (dengan alasan).
- Kartu Identitas (`:1487-1560`): OLT, ONU, SN (pensil ganti SN, manager
  saja), Tipe ONU (pensil), Preset konfigurasi, Nama pelanggan, Alamat,
  Kontak, Zona, Splitter + port, Sektor (selalu `None`, tanpa pensil), ID
  eksternal (pensil), Tanggal otorisasi + `oleh {nama}` + link History ke
  `/logs?q={serial}`, Lokasi (link OpenStreetMap, pensil). Kepala kartu
  menampilkan `ID: {id}`.
- Kartu Jaringan dan Layanan (`:1562-1632`): OnuRearPanel (hanya bila
  katalog tahu jumlah port; judul `Panel Port Fisik`, chip `1 PON · N LAN`,
  kotak PON dengan LED hijau saat online tanpa animasi, kotak LAN1..N,
  `role="img"` + `aria-label` lengkap); Mgmt IP (mode + `vlan: N` + chip
  IpLink tab baru); Profil TR069 (`Inactive · Segera rilis`); Otentikasi
  (LOID atau tipe); VLAN terpasang (chip per VLAN + tanda `*` bila belum di
  master + catatan kaki); VLAN primer (pensil, manager saja); Mode ONU
  (pensil); Setup WAN (label mode + chip IpLink IP WAN, tanpa chip bila mode
  webpage); Username PPPoE dan Password PPPoE (mask `**********` + tombol
  mata) hanya bila `wan_mode === pppoe`.
- Section Diagnostik (`:1639-1755`, subjudul `Operasi & status live`):
  tombol Get status (fiber), Show running-config (secondary, manager saja),
  SW info (secondary), TR-069 (disabled, dengan title alasan), Salin (muncul
  bila ada output), LIVE! (toggle, `aria-pressed`). Pesan `diagMsg` (mis.
  409 job masih berjalan / belum provisioning). Panel LIVE hanya saat aktif:
  LiveChart, legenda Upload (ink) / Download (fiber), LiveRow U Speed dan
  D Speed (Speed, Max, Pps `-`, Avg size `-`), catatan Pps/Avg size butuh
  counter paket yang belum ada, error trafik bila ada. Panel output
  diagnostik: label view + `job #id` + status + detik berjalan, blok `pre`
  mono hasil job, teks tunggu/gagal.
- Section Trafik dan Histori Sinyal (`:1757-1826`): dua ChartCard
  berdampingan. Kartu Trafik: RangeToggle 24 jam/7 hari/30 hari (state per
  kartu, ditulis ke URL `?range`/`?srange`), TrafficHistoryChart, legenda
  Download maks/rata-rata, Upload maks/rata-rata, Sampel dengan laju terbaca.
  Kartu Sinyal: RangeToggle sendiri, RxChart, legenda ONU Rx dan OLT Rx
  (min/rata-rata/maks), StatusStrip di bawah RxChart.
- Section Profil Kecepatan (`:1828-1872`): tabel desktop Download/Upload/
  Aksi (nama profil fiber mono + nama perangkat di kurung), kartu mobile
  2 kolom, ConfigureLink `Atur` berikon plus.
- Section Port Ethernet (`:1875-1943`): tabel desktop Port/Status/Mode/Aksi
  (LAN N + `eth_0/N`, status Aktif/Nonaktif/`-`, mode LAN/Access/Hybrid/
  Trunk/Transparent), kartu mobile per port, chip `Terakhir ditulis
  Nexfiber` atau `Belum dibaca dari OLT`. Kosong: `Tidak ada port Ethernet`
  atau `Tipe ONU belum terdaftar di ONU Types`.
- Section WiFi (WLAN) (`:1945-1985`): struktur sama, kolom Radio/Status/
  Aksi (SSID N + `wifi_0/N`, status + SSID bila ada), chip `Terakhir ditulis
  Nexfiber` atau `Perlu TR-069`. Kosong: `Tidak ada SSID WiFi` atau tipe
  belum terdaftar.
- Section Layanan Tambahan (`:1987-2012`): VoIP (N port + pensil, atau
  `Tidak didukung tipe ONU`, atau tipe belum terdaftar), IPTV (lencana
  `Segera`, pensil buka modal), CATV (`Didukung` hijau, atau tidak didukung,
  atau tipe belum terdaftar).
- Section Aksi ONU (`:2014-2071`): kepala berisi tombol popover `Log aksi
  terakhir` (5 entri terakhir, tiap baris tautan deskripsi ke Logs + waktu +
  `gagal` bila gagal, tautan `Buka di Logs`, kosong: `Belum ada log untuk ONU
  ini`). Dua panel: Aksi Operasional (Reboot, Resync config, Pindah PON
  manager saja + teks `Rutin & sinkronisasi` + penjelasan satu baris) dan
  Aksi Destruktif (Nonaktifkan/Aktifkan ONU, Restore default manager saja,
  Hapus manager saja + lencana `Zona Kritis` + penjelasan satu baris).
- Bar aksi sticky mobile saja (`:2074-2091`): Reboot, Resync config, anchor
  `Semua aksi` ke `#aksi-onu`. Tanpa aksi destruktif.
- Modal: semua aksi lewat OnuActionModals lazy (`:65-66, 2094-2103`) kind:
  location, replace-sn, onu-type, external-id, mgmt-ip, attached-vlans,
  onu-mode, speed-profile, eth-port, wifi-port, voip-enable, voip-disable,
  iptv, move, reboot, resync-config, enable/disable, restore-factory,
  delete. Plus PrimaryVlanModal lokal (`:1092-1137`, `Ubah VLAN primer`,
  pilih VLAN + JobTrace).
- State: loading Skeleton 6 baris (`:1290`), error ErrorState + Coba lagi
  (`:1291-1293`). Per grafik: ChartSkeleton dan ErrorState + retry
  (`:1805-1824`). Kosong grafik: Rx `Belum ada sampel Rx. Tunggu poll
  berikutnya.` (`:481-489`), LiveChart `Mengambil sampel counter... Butuh
  dua sampel sebelum laju bisa dihitung.` (`:622-629`). Nilai kosong memakai
  `-` redup atau `None` miring di blok identitas.

### 1.6 Detail OLT — `/olt/:id` (`pages/OltDetail.tsx`, 842 baris)

- Judul: PageTitle nama OLT + tautan kembali "← OLT" ke `/settings/olts`
  (`:773-779`). Strip identitas (`:781-801`): StatusBadge, host mono,
  vendor + model, `X / Y ONU online` (kanan), OltSyncProgress satu baris
  penuh.
- Tab bar (`:815-832`): Monitoring, VLANs, Interfaces, Konfigurasi, Daftar
  ONU. Tab aktif garis bawah fiber, state di URL `?tab=` (Monitoring = tanpa
  param). Bar ini `sticky top-14` (tab bar, bukan header tabel — sesuai
  DESIGN §12.7). Daftar ONU menampilkan hitungannya (`Daftar ONU · N`).
  Role user hanya melihat Monitoring dan Daftar ONU (`:29, 760`).
- Tab Monitoring (`:66-158`): strip 4 Metric (CPU, RAM, Suhu, Uptime) grid
  2 kolom mobile / 4 kolom desktop; bar hanya CPU/RAM (tone fiber <75%,
  warn 75–90, down ≥90). Tabel Port PON: PON (slot/port mono), Status
  (StatusBadge), ONU (UsageBar used/capacity), Sinkron terakhir. Tombol
  Refresh (manager saja, job `refresh-metrics` + JobTrace). Panel `Refresh
  gagal` bila mutasi error, panel `Kesalahan terakhir` bila `d.last_error`
  ada. Kosong: `Belum ada port PON tersinkron. Jalankan Refresh untuk
  memindai OLT.`
- Tab VLANs (`:339-458`): tombol `Tambah VLAN` (fiber, kanan atas). Tabel
  VLAN: Nama, Tipe, Tag, Port uplink, Cakupan, aksi Port/Edit/Hapus (quiet).
  Kartu mobile: nama + `VLAN N`, baris `tipe · tag_action · Global/OLT · N
  port uplink`, tombol Port/Edit/Hapus. Drawer tambah/edit VLAN
  (`VlanDrawer`, `:184-337`): Nomor VLAN 1–4094 (disabled saat edit), Nama,
  Tipe (internet/management/voip/iptv/other), Tag action
  (tag/transparent/translate), GEM port opsional, User VLAN opsional,
  Deskripsi, catatan edit 2 paragraf, catatan tambah 1 paragraf, JobTrace,
  tutup hanya bila job sukses. Drawer Port uplink (`PortsDrawer`,
  `:340-404`): satu select Tagged/Untagged/`Tidak dikonfigurasi` per port
  (port tersimpan yang tidak di daftar sinkron tetap tampil dengan label
  `(tersimpan)`), peringatan merah bila ada port diubah ke tidak
  dikonfigurasi, catatan Untagged otomatis mode hybrid, JobTrace. Dialog
  hapus (Confirm): `Hapus VLAN N?`, isi berbeda global vs OLT, JobTrace.
- Tab Interfaces (`:552-619`): catatan `Dibaca langsung dari OLT saat tab
  dibuka, bukan dari database.` + tombol `Baca ulang`. Tabel Port/Media/
  PVID/Auto nego/Speed/Duplex/Admin/Link/aksi Edit. Kartu mobile: nama port
  + StatusBadge link, baris media/PVID/speed/duplex, baris Admin/Auto nego,
  tombol Edit. Drawer konfigurasi port (`PortConfigDrawer`, `:460-550`):
  Auto negotiation (Tidak diketahui/Enable/Disable), Speed
  (10/100/1000/10000, 10G hanya port xgei) dan Duplex hanya bila Disable,
  catatan perangkat, error bila status live tidak diketahui, JobTrace.
- Tab Konfigurasi (`:621-703`): Panel Identitas read-only 11 baris (Host,
  Vendor/model, Versi software, Nama sistem sysName, Lokasi sysLocation,
  Pemilik, CLI `protokol://user@host:port` tanpa password, SNMP port,
  Kapasitas `N PON x M ONU`, Lokasi, Sinkron terakhir). Tabel Kartu: Slot,
  Tipe, Port, HW, SW, CPU, RAM, Status (HW/SW disembunyikan di bawah `lg`).
  Panel Port uplink: daftar port mono dipisah koma, kosong `Belum
  tersinkron.`
- Tab Daftar ONU (`:705-771`): tabel Serial (link ke Detail ONU), Pelanggan,
  PON, Status, Rx (SignalBar). Kartu mobile: nama pelanggan link +
  StatusBadge, serial + PON mono, SignalBar. Kosong + aksi `Buka di
  Configured` (link dengan filter OLT). Paginasi 50/halaman: `Menampilkan
  X-Y dari Z ONU` + catatan bila total di atas 200, tombol
  Sebelumnya/Selanjutnya + `halaman / total`.
- State: loading Skeleton 4 baris `Memuat Detail OLT …`, error ErrorState +
  Coba lagi (`:768-772`). Tiap tabel punya `loadingText` dan `empty` sendiri.
- `[SELISIH SPEK]`: (1) tab Interfaces tidak ada di PRD §3.4.7 maupun
  DESIGN §12.7 (hanya 4 tab); (2) DESIGN §12.7 menaruh strip 5 sel termasuk
  ONU on/total dan dua tabel Kartu + PON di Monitoring — implementasi strip
  4 sel (hitungan ONU pindah ke strip identitas) dan tabel Kartu pindah ke
  tab Konfigurasi; (3) DESIGN §12.7 menulis panel Port uplink berupa matriks
  + tombol amber `Simpan ke OLT` di bawah tabel VLAN — implementasi drawer
  per VLAN tanpa tombol amber; (4) DESIGN §12.7/PRD §3.4.7 menulis tab
  Konfigurasi sebagai form dua kolom yang bisa diedit + tombol amber `Simpan
  & verifikasi` — implementasi read-only tanpa form edit sama sekali.

### 1.7 Logs — `/logs` (`pages/Logs.tsx`, 208 baris)

- Judul `Logs` + counter `{N} log` di kanan (`:128-130`).
- Filter satu baris wrap (`:132-164`): select Kategori (Semua kategori,
  Otorisasi, Reboot, Ubah layanan, Hapus, OLT, User, Login), select OLT
  (Semua OLT + daftar), input cari `Cari aksi, user, serial ONU`, select
  User (Semua user + daftar), input tanggal Dari, input tanggal Sampai,
  select jumlah per halaman (25/50/100/200). Semua state di URL (`q`,
  `olt_id`, `category`, `user_id`, `since`, `until`, `size`, `page`); ganti
  filter mereset page.
- Tabel 7 kolom (`:166-202`): Waktu (mono, absolut WIB), User (`sistem` bila
  null), Target OLT (truncate + title), Target ONU (mono serial), Kategori
  (label Indonesia), Keterangan (aksi, truncate + title + semibold), Hasil
  (titik 6px + `Sukses`/`Gagal`). Baris diklik membuka detail. Kartu mobile
  3 baris: aksi + hasil, `user · OLT · serial`, waktu absolut + relatif.
- Footer paginasi (`:204-216`): `X-Y dari Z`, tombol `« ‹ › »` + `halaman /
  total`. Page di URL divalidasi (NaN/nol/negatif ke 1, page berlebih kembali
  ke halaman terakhir).
- Dialog detail (`:30-66`, ModalShell): judul = string `action` mentah
  backend, tombol Tutup. Isi dl 2 kolom: Waktu, User, OLT, ONU (mono,
  break-all), Hasil. Blok `Command dikirim` dan `Respons perangkat` (pre
  mono `max-h-48`, latar sunken). Bila keduanya kosong: `Tidak ada command
  perangkat untuk aksi ini.` Tanpa tombol hapus log (PRD §3.4.15).
- State: loading `Memuat log …`, kosong `Belum ada log yang cocok dengan
  filter ini.` (keduanya lewat TableCard).

### 1.8 Lainnya — `/pages/Lainnya.tsx` (71 baris)

- Judul `Lainnya` (`:26`). Grup Settings (`:27-47`): daftar dari
  `settingsFor(me.role)` di `lib/nav.ts`, 8 item: OLT Management, User
  Management, ONU Types, Splitters & Zone, Speed Profile, Graph Data, VPN
  Tunnels (Segera), TR-069 (Segera). Tiap baris: ikon Phosphor 20px + label
  + chevron kanan `text-faint`; item Segera memakai span `aria-disabled` +
  teks `Segera` (bukan link). Peran memfilter daftar.
  `[SELISIH SPEK]`: `Graph Data` ada di daftar (`lib/nav.ts:20`) tapi tidak
  ada di DESIGN §11.1 maupun PRD §3.4.16.
- Grup Akun (`:48-66`): Ganti password (link `/akun/password`, ikon Key +
  chevron), Tema (ikon Palette + select Sistem/Terang/Gelap,
  `aria-label="Tema"`), Logout (tombol full-row, ikon SignOut, teks
  `text-down`).
- Kaki halaman (`:68`): `{full_name} · {username}` kecil muted.
- Baris `min-h-12` (48px), daftar `divide-y` dalam kartu `rounded-lg
  border-line/60 bg-surface`, judul grup `text-xs text-muted` (`:9-18`).

### 1.9 Login & Setup (`pages/Login.tsx` 90 baris, `pages/Setup.tsx` 48 baris)

- Komponen bersama AuthCard (`Login.tsx:15-27`): `main` tengah layar
  `min-h-dvh`, baris merek ikon WaveSine 20px fiber + `Nexfiber` `text-lg
  font-semibold`, form kartu `max-w-[360px] rounded-lg border-line/60
  bg-surface p-4` dengan animasi entrance. Field bersama (`Login.tsx:29-35`):
  label di atas input, `mb-4`, input wajib dari token bersama.
- Login (`:41-90`): judul h1 `Masuk` (`text-base font-semibold`, `:83`).
  Field Username (`autoFocus`, `autocomplete="username"`) dan Password
  (`type="password"`, `autocomplete="current-password"`). Error satu baris
  `text-down` `role="alert"` di atas tombol. Tombol submit fiber penuh lebar
  `Masuk` / `Masuk …` saat sibuk, disabled saat sibuk. Bila `setup.needed`,
  redirect ke `/setup`. Sukses → `?next` yang lolos validasi path internal,
  selain itu ke `/`.
- Setup (`:10-48`): AuthCard dan Field yang sama. Judul h1 `Setup awal`
  (`text-base font-semibold`). Field Username (pattern
  `[A-Za-z0-9_.-]{3,64}`), Nama, Password (`minLength={12}`), Ulangi password
  (`minLength={12}`). Validasi lokal: password tidak sama → `Password tidak
  sama`. Error `role="alert"` di atas tombol. Tombol fiber penuh lebar `Buat
  Superadmin` / `Membuat …`. Saat query setup pending, tampil null (layar
  kosong). Bila setup tidak dibutuhkan, redirect ke `/login`. Sukses membuat
  Superadmin pertama lalu login otomatis ke `/`.

### 1.10 Settings — pola umum + 6 halaman (`pages/settings/*.tsx`)

Pola DESIGN §12.8 terverifikasi di kode: judul `PageTitle` + satu tombol
tambah fiber di kanan + cari/filter + tabel `TableCard` dipakai 5 dari 6
halaman (GraphData pengecualian). **Drawer vs modal:** DESIGN §12.8 menulis
"drawer kanan 480px", tapi §13 (permintaan user 2026-10-28) menang: semua
pop up seragam dialog TENGAH. Terverifikasi: `Drawer` di `crud.tsx:36`
membungkus `DrawerShell` (`ModalShell.tsx:355`), yang memakai `ModalFrame`
tengah `max-w-[600px]` (`ModalShell.tsx:199`); konfirmasi `ConfirmShell`
420px (`ModalShell.tsx:403`). Keenam halaman KONSISTEN memakai modal tengah,
bukan drawer kanan. Redesign harus mempertahankan modal tengah, bukan
mengembalikan drawer kanan.

- **OLT Management** (`OltManagement.tsx`, `/settings/olts`): judul + tombol
  fiber "Tambah OLT" (`:306-307`); cari "Cari nama, IP, tipe" (`:315`).
  Kolom: Nama OLT (link Detail OLT), Alamat IP (mono), Tipe, Pemilik (hanya
  Superadmin), Status koneksi (StatusBadge + `last_error` bila ada), ONU
  (mono, rata kanan), Sinkron terakhir (`fmtDateTime`), Aksi. Baris progres
  sinkron (`OltSyncProgressRow`, `:368`). Aksi per baris: "OLT Detail"
  (tombol `secondary`, satu-satunya aksi baris berbentuk tombol), Edit, "Cek
  koneksi" (job, label "Mengecek …" hanya di baris yang diklik), Hapus.
  Kartu mobile: nama + StatusBadge, host · model mono, "ONU N · sinkron
  terakhir", `last_error` bila ada, Edit / Cek koneksi / Hapus. Drawer
  tambah/edit (`:57-233`): Nama, Lokasi, Status Aktif checkbox (edit saja),
  Alamat IP (mono, validasi IPv4), Tipe OLT, Jumlah port PON, Maks ONU per
  port, Protokol CLI (SSH/Telnet), Port CLI (otomatis 22/23 mengikuti
  protokol bila masih default), peringatan Telnet plaintext, Username CLI,
  Password CLI, Port SNMP, Community RO, Community RW, "Pemilik utama"
  (baca-saja), tombol "Cek koneksi" + hint + hasil cek inline. Kredensial
  kosong saat edit = dipertahankan, tidak pernah ditampilkan ulang. Hapus
  (`:236-276`): ConfirmShell "Hapus {nama}?"; bila ONU > 0 wajib ketik nama
  OLT; isi: "N ONU ikut dinonaktifkan di aplikasi; perangkat tidak
  disentuh." State: loading "Memuat OLT …", kosong "Belum ada OLT.", error
  via TableCard + "Cek koneksi gagal: …" di bawah halaman. Role User
  dialihkan ke `/`; kolom Pemilik hanya Superadmin.
- **User Management** (`UserManagement.tsx`, `/settings/users`): judul +
  "Tambah user". Cari "Cari username atau nama" + filter peran select
  (Semua peran / Superadmin / Admin / User, `aria-label`). Kolom: Username
  (mono), Nama, Peran, Admin induk, OLT (rata kanan, "—" untuk role user),
  Aktif (dot + label), Login terakhir, Dibuat, Aksi. Aksi per baris: Edit,
  Reset password, Nonaktifkan/Aktifkan (tidak untuk diri sendiri), Hapus
  (tidak untuk diri sendiri). `[SELISIH SPEK]`: tidak ada aksi baris "Akses
  OLT" seperti PRD §3.4.9 — akses OLT diatur lewat checklist di dalam
  drawer; "Reset password" tidak ada di PRD tapi ada di kode dan wajib
  dipertahankan. Kartu mobile: nama + dot Aktif/Nonaktif, username · peran ·
  admin induk mono, Edit / Reset password / Nonaktifkan/Aktifkan / Hapus.
  Drawer tambah/edit (`:37-184`, `DrawerShell` langsung): Username (tambah
  saja), Nama, Password baru ("kosong = tidak diubah") / Password, Peran,
  Admin induk (Superadmin + role user saja, wajib), "OLT yang dikelola"
  checklist (daftar OLT + host mono, kotak scroll `max-h-56`, hint "OLT
  milik user ini tetap bisa dikelola walau tidak dicentang."). Konfirmasi:
  Nonaktifkan ("User tidak dihapus, hanya tidak bisa login lagi."), Hapus
  danger (soft-delete demi Logs), Reset password ("Password lama langsung
  tidak berlaku; password sementara ditampilkan sekali…"). Modal "Password
  sementara" (`:396-399`): "Catat sekarang; tidak bisa dilihat lagi." +
  password mono `select-all`, tombol "Selesai". State: Skeleton "Memuat user
  …", ErrorState + Coba lagi, Empty "Belum ada user.". **Satu-satunya halaman
  tanpa `TableCard`** — tabel desktop dibangun manual (`:300-371`) dengan
  pembungkus sendiri, empty dirender di luar kartu.
- **ONU Types** (`OnuTypes.tsx`, `/settings/onu-types`): judul + "Tambah
  tipe" (Superadmin saja). Cari "Cari tipe ONU" + filter PON type select
  (Semua / GPON / EPON / XG-PON / XGS-PON, `aria-label`). Kolom: PON type,
  ONU type, ONU (rata kanan), Ethernet (rata kanan), WiFi (rata kanan), VoIP
  (rata kanan), CATV ("Ya"/"—"), Capability, Status (dot + Aktif/Nonaktif),
  Aksi (Edit, Hapus hanya Superadmin; peran lain "—"). Kartu mobile: nama +
  dot status, "GPON · ONU N · Eth N · WiFi N · VoIP N · CATV" mono, Edit/
  Hapus bila boleh tulis. Drawer (`:35-89`): PON type, "Nama tipe ONU (sama
  dengan nama di OLT)", grid 3 kolom Port Ethernet / SSID WiFi / Port VoIP,
  Capability (Bridging / Bridging + Routing), checkbox CATV, "Izinkan custom
  profile", Aktif. Hapus: "Hapus {nama}?"; bila dipakai ONU: "Tipe ini
  dipakai N ONU, penghapusan akan ditolak."
- **Splitters & Zone** (`Splitters.tsx`, `/settings/splitters`): judul +
  tombol tambah fiber mengikuti tab ("Tambah splitter" / "Tambah zone" /
  "Tambah preset"). Tiga tab: Splitter | Zone | Preset. `[SELISIH SPEK]`:
  DESIGN §12.8 dan PRD §3.4.11 menyebut dua tab (Splitter | Zone); tab
  **Preset** ketiga sudah ada di kode (komentar `:243-246`: belum ada halaman
  preset mandiri) dan wajib dipertahankan. Tab Splitter: cari + filter zone;
  kolom Nama, External ID (mono), Tipe (ODC/ODP), Induk, Koordinat (mono
  "lat, lng" atau "—"), Penggunaan (`UsageBar` 5/8 + bar 48×4; kapasitas null
  → "Kapasitas belum diisi" merah), Zone, Aksi (Edit, Hapus). Tab Zone:
  tanpa cari/filter; kolom Nama, External ID (mono), Splitter (rata kanan),
  ONU (rata kanan), Koordinat (mono), Aksi. Tab Preset: tanpa cari/filter;
  kolom Nama, Tipe (nama ONU type), VLAN (mono), Download, Upload, Mode
  ("routing/dhcp" dst), Aksi. Drawer Splitter (`:54-179`): Nama, External ID,
  Tipe (ODC/ODP) + Ratio (1:2–1:64), Zone (wajib), Induk (ODC), Lokasi,
  Latitude + Longitude, Catatan; saat edit seksi "ONU terpasang": tabel tanpa
  header Port (mono) · SN (mono) · Nama (link Detail ONU).
  `[SELISIH SPEK]`: PRD menulis form "jumlah port (1/2/4/8/16/32), comment,
  note"; kode memakai Ratio + Tipe + Induk + Lokasi, tanpa jumlah port dan
  tanpa "comment" terpisah. DESIGN §12.8 menulis edit Splitter memakai
  halaman sendiri karena tabel ONU; kode memakai drawer berisi tabel.
  Drawer Zone (`:183-224`): Nama, External ID, Latitude + Longitude.
  Drawer Preset (`:247-345`): Nama, Tipe ONU, "VLAN (opsional)", "Profile
  download (opsional)", "Profile upload (opsional)", Mode ONU
  (Routing/Bridging) + Mode WAN + Zone (opsional) + Splitter (opsional)
  grid 2 kolom, catatan "Splitter harus berada di zone yang dipilih; backend
  menolak pasangan zone/splitter yang tidak cocok." Hapus: tiga dialog
  (Splitter/Zone/Preset) dengan kalimat penolakan bila masih dipakai.
- **Speed Profile** (`SpeedProfile.tsx`, `/settings/speed-profiles`):
  judul + "Tambah profile download/upload" mengikuti tab (bukan User). Tab
  Download | Upload (`:190-194`); arah adalah tab, bukan kolom (TODO
  DECISIONS.md pisah down/up sudah terwujud sebagai dua tab). Baris filter:
  select OLT "Semua OLT" (`aria-label="Pilih OLT"`), cari "Cari profile",
  tombol "Baca dari OLT" (hanya bila OLT dipilih; label "Membaca ..." saat
  jalan), teks status `note` (`role="status"`) berisi "Job baca dari OLT #N
  dibuat." / "Job simpan ke OLT #N dibuat." / pesan error. `JobTrace` untuk
  job push terakhir di atas tabel. Kolom: Nama, Speed (mono, "20 Mbps" via
  `mbps()`), OLT ("Semua OLT" bila null), VLAN (mono, "—" bila null), ONU
  (rata kanan), Status (dot + Aktif/Nonaktif), Aksi (Edit, "Simpan ke OLT"
  job push label "Mengirim …" hanya di baris yang diklik, disabled bila tanpa
  OLT, Hapus). `[SELISIH SPEK]`: tidak ada kolom "Tipe" seperti PRD §3.4.12
  (arah sudah diwakili tab). Drawer (`:46-122`): "Nama profile", "Speed
  (kbps)" (number, min 64), OLT, VLAN (difilter OLT yang dipilih; opsi
  fallback "tidak tersedia (id N)"), Keterangan, Status Aktif/Nonaktif (edit
  saja). Hapus: "Hapus {nama}?"; bila dipakai ONU: "Profile ini dipakai N
  ONU, penghapusan akan ditolak."
- **Graph Data** (`GraphData.tsx`, `/settings/graph-data`): **di luar pola
  DESIGN §12.8 dan PRD §3.4.8–12** — judul "Graph Data" tanpa tombol tambah,
  tanpa cari/filter, tanpa tabel. Dua kartu berdampingan (`grid
  lg:grid-cols-2`): "Histori trafik" (ikon Pulse) dan "Histori sinyal"
  (ikon WaveSine). Per kartu: 4 statistik (Baris, Ukuran tabel (semua OLT),
  Tertua, Terbaru; tanggal `id-ID` WIB, byte B/KB/MB/GB/TB, angka
  `Intl.NumberFormat("id-ID")`); boks `bg-sunken` "Retensi auto-delete"
  select 0/7/14/30/60/90/180 hari ("Nonaktif" untuk 0) + "Tersimpan"
  (`aria-live="polite"`) atau pesan error (`role="alert"`); seksi "Hapus
  manual": Dari tanggal + Sampai tanggal (`type="date"`, `max` hari ini WIB),
  OLT (opsional) ("Semua OLT dalam scope"), ID OLT terhapus (opsional,
  Superadmin) (angka saja); baris status + tombol "Pratinjau" (disabled bila
  tanggal kosong) dan "Hapus" (danger, hanya bila pratinjau > 0); rincian
  pratinjau per jenis + "Per OLT:" bila >1 OLT; rincian "Terhapus per OLT:"
  setelah hapus; pesan error pratinjau/hapus (`role="alert"`). Hapus: dialog
  Confirm "Hapus {Histori trafik/sinyal}" + "{N} baris akan dihapus
  permanen." State: Skeleton "Memuat data graph…" 6 baris, ErrorState + Coba
  lagi bila stats/retensi/OLT gagal. Tidak ada empty state khusus (0 baris →
  "0"/"—" apa adanya).

### 1.11 Shell + komponen bersama + semua popup

- **Layout** (`components/Layout.tsx`, 266 baris): skip link "Langsung ke
  konten" ke `#konten` (`:251`); banner putus koneksi job ("Koneksi update
  job terputus — pembaruan job mungkin tertunda sampai koneksi pulih",
  `role="status"`, border kiri 2px warn, hanya saat `disconnected`,
  `:255-259`); header desktop ≥1024px (`sticky top-0 h-14`, `:160`): logo
  WaveSine 20px + "Nexfiber" 15px/600, nav Dashboard / Unconfigured (+ badge
  angka amber) / Configured / Settings ▾ / Logs, kanan popover Sistem aktif
  + avatar; badge Unconfigured angka mono 11px `bg-amber text-on-amber`
  `rounded-sm`, hanya bila > 0, "99+" bila > 99 (`:27-34`); dropdown Settings
  lebar 240px, item ikon 16px + label 13px tinggi 36px, separator tunggal
  sebelum item Phase 2, item "Segera" disabled + teks `text-faint` + label
  "Segera" 11px, item aktif `bg-sunken` + semibold, menu aktif garis bawah
  2px fiber; popover status sistem: trigger titik 6px + teks 12px
  ("Memeriksa" / "Sistem tertunda" / "Sistem aktif" / "Worker mati"), isi
  Worker Aktif/Mati + jam heartbeat, Job antre (mono), Poll terakhir (mono),
  lebar 240px; dropdown avatar: lingkaran 28px inisial, nama (truncate) +
  peran teks, separator, "Ganti password", label "Tema", radio
  Sistem/Terang/Gelap dengan penanda "●" fiber, separator, "Logout"; top bar
  mobile <1024px (tinggi `calc(3.5rem + safe-area-inset-top)`, tombol ←
  hanya di halaman turunan, judul halaman `text-lg` dengan `aria-hidden`,
  avatar; tanpa logo, tanpa tombol cari); navigasi bawah 5 tab (tinggi 64px
  + safe-area, grid 5 kolom, ikon 24px di atas label 12px/500 selalu tampil,
  tab aktif ikon `fill` fiber + indikator 56×32px `bg-fiber/12 rounded-nav`
  transisi scale 150ms, badge Unconfigured di pojok ikon, ketuk tab aktif =
  scroll atas + invalidate query; hanya 5 halaman utama); `main#konten`
  max-width 1440px, padding 16px desktop / 12px mobile, padding bawah
  `calc(6rem + safe-area)` di halaman tab; ToastProvider membungkus layout.
- **button** (`components/ui/button.tsx`, 35 baris): varian `fiber` (isi
  fiber, teks on-fiber), `primary` (isi amber, teks on-amber), `secondary`
  (border line-strong), `quiet` (teks fiber, hover underline), `danger`
  (border down), `dangerSolid` (isi down, teks putih / dark
  `text-on-fiber`); ukuran sm h-7, md h-8, lg h-10; semua naik ke `min-h-12`
  di bawah 768px; `rounded-md`, `text-sm`, `whitespace-nowrap`, transisi
  150ms ease-out, `active:scale-[0.98]`, `disabled:opacity-50`.
- **Toast** (`components/ui/Toast.tsx`, 119 baris): 3 jenis — success
  (CheckCircle, `text-up`, `role="status"`), error (Warning, `text-down`,
  `role="alert"`), info (Info, `text-fiber`, `role="status"`); maks 3, FIFO;
  sukses/info hilang 5 detik; error menetap sampai ditutup; desktop fixed
  kanan bawah (`right-6 bottom-6`, lebar 320px); mobile di atas bottom nav
  `calc(64px + safe-area + 12px)`; animasi `fade-in` 200ms =
  `motion-fade`, mati saat reduced-motion; z-50 di atas overlay modal z-40;
  tombol tutup × hanya pada error (`aria-label="Tutup notifikasi"`,
  `[SUDAH P1]` hit-area 44px); isi ikon 16px + pesan `break-words`.
- **Switch** (`components/ui/Switch.tsx`, 43 baris): 48×28px, knob 22px,
  geser 20px, transisi 100ms = `motion-micro`; track mati `bg-line-strong`,
  menyala `bg-fiber`, knob putih `shadow-xs`; `role="switch"`,
  `aria-checked`, `aria-label` wajib lewat prop `label`; fokus aturan
  global `:focus-visible`.
- **MobileFilterHead** (`components/ui/MobileFilterHead.tsx`, 49 baris):
  hanya <768px; tombol penuh lebar `min-h-12`, border, `text-base
  font-semibold`, label "Filter" + "N aktif" (12px muted) + chevron 16px;
  chevron putar 180° dalam 100ms = `motion-micro`; `aria-expanded`;
  panel berisi kontrol filter halaman yang sama persis (DRY), hanya di-mount
  saat terbuka.
- **crud.tsx** (TableCard, MobileCard, JobTrace, Drawer, Confirm,
  MultiFilter, FilterChip): `input`/`filterInput` h-8 desktop, h-12 mobile,
  `rounded-md`, border line-strong, `text-sm`; `Field` label + children +
  error 12px `text-down`; `Drawer` → `DrawerShell`, `Confirm` →
  `ConfirmShell`; `JobTrace`: tanpa border sendiri, latar sunken,
  `rounded-sm`, teks 12px "Job #N: status — pesan error", `<details>`
  "Jejak CLI" berisi `<pre>` mono max-h 192px border `border-line
  bg-surface`, bila selesai tanpa jejak: "Tidak ada jejak CLI untuk job
  ini."; `MobileCard`: `px-3 py-3`, tanpa bingkai/latar/shadow/tinggi
  minimum, varian klik `role="button"` + tabIndex + keyboard Enter/Space +
  press `active:scale-[0.99]`, klik pada input/select/button di dalam kartu
  tidak memicu aksi baris; `TableCard`: section satu kartu lembut
  `rounded-lg border-line bg-surface shadow-xs overflow-hidden` +
  `entrance`, loading Skeleton 4 baris, error ErrorState + "Coba lagi",
  kosong Empty + aksi, cabang mobile `divide-y divide-line/60 md:hidden` +
  tabel `hidden md:block`, windowing di atas 100 baris (50 baris per chunk,
  sentinel IntersectionObserver, fallback tombol "Muat N baris lagi (M
  tersisa)"); `UsageBar`: bar 48px + "dipakai/kapasitas" mono, ≥100% memakai
  `bg-down`; `MultiFilter`: tombol 32px "Label · N" + caret, popover 224px
  `rounded-md shadow-overlay`, kotak cari bila opsi > 8, daftar checkbox,
  teks kosong "Belum ada pilihan" / "Tidak cocok"; `FilterChip`: "Label ✕",
  `rounded-sm border bg-sunken px-2 py-0.5 text-xs`, tombol ✕
  `aria-label="Hapus filter …"`, ~18px (pengecualian target sentuh §9).
- **data.tsx** (StatusBadge, SignalBar, Bar, Panel, PageTitle, Skeleton,
  ErrorState, Empty): StatusBadge peta tunggal status → label + ikon
  Phosphor 18px + warna (offline GlobeX vs unreachable Warning,
  dying_gasp Plug vs power_off Power dibedakan bentuknya; label tampil
  default, `withLabel=false` memakai `sr-only` + `title`); SignalBar 3
  segmen 48×4px + nilai dBm mono 1 desimal / "LOS", bucket 4 level sesuai
  DECISIONS.md; Bar satu bar bersama (transisi lebar 300ms,
  `aria-hidden`); Panel `rounded-lg border-line/60 bg-surface p-4
  shadow-xs`, header `text-xs uppercase tracking-[0.02em] text-muted` +
  aksi; PageTitle h1 `text-xl` (sr-only di mobile) + aksi kanan; Skeleton
  teks + maks 8 baris 42px `bg-sunken`, tanpa shimmer/pulse, `aria-busy`;
  ChartSkeleton blok + garis sumbu, tanpa pulse; ErrorState pesan
  `text-down` + "Coba lagi" + `cause` 12px muted, `role="alert"`; Empty
  teks muted + aksi; format `fmtTime` en-GB HH:MM, `fmtDateTime` id-ID,
  `fmtAgo` ("5m"/"2j"/"3h"), `nf` Intl id-ID.
- **OltSyncProgress** (`components/OltSyncProgress.tsx`, 72 baris): pita
  progres sinkron satu OLT ("Sinkron a/b: label tahap" / "Sinkron gagal a/b"
  / "Sinkron selesai b/b", jumlah ONU mono, Bar 96px fiber/down bila gagal,
  persen mono, kegagalan pertama `text-down truncate`, tombol "Coba lagi"
  sm hanya manager saat gagal, pesan error retry di bawah); diam saat tidak
  ada sinkron berjalan; bila `unavailable` dan `showIdle`, teks "Progres
  sinkron belum tersedia."; `OltSyncProgressRow` merender `<tr>` tambahan
  hanya bila ada progres (bukan sukses), sel `px-3 pb-2`.
- **ModalShell** (`components/onu/modals/ModalShell.tsx`, 422 baris) —
  kerangka SEMUA popup: `field`/`selectCls` h-8 desktop, h-12 mobile,
  `rounded-md`, border line-strong, `text-sm`; `Help` ikon Info/Warning 13px
  + teks 12px muted/warn; `HelpPanel` latar sunken, `rounded-sm`, tanpa
  border; `Row` grid 12 kolom ≥sm, label col-3 kanan + semibold, kontrol
  col-9, menumpuk di mobile, hint di bawah kontrol; `Radios` sebaris ≥sm
  (gap 16px), label 14px, `min-h-11` mobile, opsi disabled `text-faint`;
  `PasswordInput` input + tombol mata 44×44 di dalam input,
  `aria-pressed`, `autoComplete="new-password"`; `VlanMulti` kotak cari +
  "Pilih semua"/"Kosongkan" + daftar checkbox max-h 176px + ringkasan
  pilihan mono, kontainer `rounded-md border-line-strong`; `Select` tanpa
  panah bawaan + caret 12px; `ModalFrame` (`:199-271`): overlay `fixed
  inset-0 z-40 bg-black/50`, fade 200ms; panel `z-50 border-line/60
  bg-surface shadow-modal`, desktop tengah `max-w-*`, `rounded-lg`, max-h
  `calc(100vh-1.5rem)`; mobile bottom sheet menempel bawah,
  `rounded-t-lg`, max-h 88vh, safe-area bawah, animasi `sheet-in` 250ms;
  header judul `text-lg semibold` + tombol silang 44px; badan `bg-sunken`
  bisa discroll, padding 16px/20px; footer `border-t`, tombol kanan, mobile
  kolom penuh lebar urutan visual aksi utama → batal → destruktif
  (order-1/2/3); `ModalError` teks 12px `text-down`, `role="alert"`;
  `useDiscardGuard` bila `dirty`, tutup memunculkan ConfirmShell "Buang
  perubahan?"; `ModalShell` (`:320-355`): lebar 600px (900px bila `wide`);
  footer `extra` + tombol tutup (`quiet` bila ada aksi, `fiber` bila tanpa
  aksi) + tombol aksi `dangerSolid` / `primary` (warn) / `fiber`; label busy
  default "Mengirim …"; catatan "Belum didukung — …" 12px warn bila
  `supported=false`; `DrawerShell` (`:363-389`): dialog tengah yang sama,
  footer Batal (quiet) + Simpan (fiber), busy "Menyimpan …";
  `ConfirmShell` (`:395-421`): lebar 420px, footer "Tutup" (quiet) + aksi
  (`dangerSolid` default, `fiber` bila `danger=false`), body teks 14px
  muted.
- **Modal-modals ONU** (11 file di `components/onu/modals/`, semua memakai
  `ModalShell` 600px kecuali EthPortModal `wide` 900px, footer Batal + aksi,
  `dirty` guard, `busyLabel` "Mengirim …", error `ModalError`, catatan
  "Belum didukung" bila `supported=false`):
  - `AttachedVlansModal` (51 baris): "Perbarui VLAN terpasang"; 1 field
    multiselect VLAN layanan (`VlanMulti`, autoFocus); `HelpPanel` "Pilih
    semua VLAN yang akan dipakai pada ONU ini." + bila ada VLAN tersembunyi:
    "VLAN {n} tetap terpasang pada ONU dan akan dipertahankan (tidak bisa
    diubah di sini.)"; aksi "Simpan" (fiber).
  - `BasicModals` (132 baris, 4 modal): OnuTypeModal ("Ubah tipe ONU", 1
    select "ONU type", aksi "Ubah"); ExternalIdModal ("Perbarui ID eksternal
    ONU", 1 input maxLength 50, aksi "Simpan"); SpeedProfileModal
    ("Konfigurasi speed profile", 2 select Download + Upload, placeholder
    "Jangan ubah" bila sudah ada nilai, aksi "Simpan"); ReplaceSnModal
    ("Ganti ONU berdasarkan SN", "SN saat ini" readOnly disabled + "SN" baru
    auto-uppercase, aksi "Ganti", pola `^[A-Z0-9]{8,20}$`).
  - `ConfirmActionModal` (82 baris, 6 jenis satu pola): Reboot ("Restart
    ONU" / "ONU mati sekitar satu menit lalu hidup kembali." / "Restart",
    warn); Disable ("Nonaktifkan ONU" / "Semua layanan ONU ini dimatikan di
    OLT." / "Nonaktifkan", warn); Enable ("Aktifkan ONU" / "Layanan ONU ini
    dihidupkan kembali." / "Aktifkan", fiber); Resync-config ("Buat ulang
    konfigurasi OLT untuk ONU ini" / "Konfigurasi ONU di OLT dibuat ulang
    dari database Nexfiber (sekitar 30 detik)." / "Sinkron ulang
    konfigurasi", warn); Restore-factory ("Kembalikan ke setelan pabrik" /
    "Semua setelan pelanggan di perangkat hilang, termasuk SSID dan sandi
    WiFi." / "Kembalikan ke setelan pabrik", danger); Delete ("Hapus ONU" /
    "ONU dihapus dari OLT dan dari daftar Nexfiber. Riwayat sinyal tetap
    tersimpan." / "Hapus", danger). Delete + Restore-factory wajib ketik
    serial number (label "Ketik serial number untuk konfirmasi", tombol mati
    sampai cocok). Body satu paragraf; teks body danger `text-down`,
    lainnya `text-ink`.
  - `EthPortModal` (123 baris): "Konfigurasi port Ethernet eth_0/{port}",
    lebar 900px; ringkasan jujur di atas form ("Terakhir ditulis Nexfiber:
    Aktif/Nonaktif · Mode · VLAN · DHCP…" atau "Konfigurasi saat ini belum
    dibaca dari perangkat…"); field Status (radio Aktif / Port shutdown),
    Mode (radio LAN/Access/Hybrid/Trunk/Transparent), VLAN-ID (select, hanya
    LAN/Access/Hybrid), Allowed VLANs list (VlanMulti, hanya Trunk/Hybrid),
    DHCP (select: No control / From ISP / From ONU / Forbidden); aksi
    "Simpan".
  - `LocationModal` (150 baris): "Perbarui detail lokasi"; 8 field: Zone
    (select, "Tanpa zone"), Splitter (select, disaring ke zone, "Tanpa
    splitter"), Splitter port (select 1..N / input number), Name, Address or
    comment, Contact, Latitude (placeholder "-6.200000"), Longitude
    (placeholder "106.816660"); baris bawah tombol "Ambil lokasi saat ini"
    (secondary) + tautan "Open in Maps" (OpenStreetMap, hanya bila koordinat
    lengkap) + pesan status geolokasi 12px muted; aksi "Simpan" (fiber).
  - `MoveModal` (53 baris): "Pindah PON"; baris "PON saat ini" (teks mono
    muted "slot/port"); field "PON tujuan" (select, opsi "slot/port
    (n/kapasitas ONU)", PON asal tidak ditawarkan, autoFocus); pesan error
    "Daftar PON gagal dimuat." bila query gagal; aksi "Pindah" (warn →
    amber).
  - `OnuModeModal` (199 baris): "Perbarui mode ONU"; ringkasan atas
    ("Konfigurasi saat ini: routing · dhcp · WAN VLAN —…"); field WAN
    VLAN-ID (select + hint peringatan kuning), ONU mode (radio
    Routing/Bridging), WAN mode (radio Setup via ONU webpage/DHCP/Static
    IP/PPPoE, opsi didukung perangkat saja), Config method (radio
    OMCI/TR069, TR069 disabled), WAN IP source (radio From IP pool/Manual
    IP, hanya Static), WAN IP address (input, placeholder "10.0.0.2", hanya
    Manual), Username + Password PPPoE (hanya PPPoE), WAN remote access
    (select: Mati / tidak diatur, Hanya dari IP di Remote ACL, Dari mana
    saja di internet); blok Routing disembunyikan bila Bridging; aksi
    "Simpan" (fiber).
  - `ServiceModals` (111 baris, 3 modal): MgmtIpModal ("Perbarui IP
    Management dan VoIP", radio Auto-assign (pool) / Static IP / Release,
    Management IP address + Netmask hanya Manual, aksi "Simpan");
    VoipEnableModal ("Aktifkan VoIP", baris "Port" mono "pots_0/{port}",
    Help tentang akun SIP yang tidak diprovisi lewat CLI, aksi "Aktifkan"
    fiber); IptvModal ("Perbarui IPTV", 1 radio IPTV status
    Inactive/Active, aksi "Simpan" fiber).
  - `WifiPortModal` (170 baris): "Konfigurasi port WiFi wifi_0/{port}";
    ringkasan jujur seperti Eth; field Status (radio Aktif / Port shutdown),
    Mode (radio LAN/Access/Hybrid/Trunk), VLAN-ID, Allowed VLANs list, SSID
    (input maxLength 32, hint "Kosong = SSID lama dipertahankan, bukan
    dihapus."), peringatan kuning bila SSID berspasi, Auth mode (select
    WPA2/Auto/Open, hint "Kemampuan autentikasi belum dilaporkan oleh ONU."),
    peringatan kuning bila Open ("Auth lama di perangkat tidak bisa dihapus
    (batas firmware)…"), Encryption teks mono "AES", New password
    (PasswordInput, hint "Wajib diisi untuk WPA2/Auto.", hanya bila bukan
    Open); aksi "Simpan"; tombol extra "Hapus setelan WiFi"
    (`dangerSolid`) di kiri footer desktop / urutan ke-3 mobile, dua-klik
    konfirmasi ("Klik lagi untuk menghapus").
  - `OnuActionModals` (269 baris, dispatcher + 2 dialog khusus): merender
    satu modal berdasarkan `state.kind` (15 jenis); semua aksi tulis lewat
    `useOnuAction().run` (POST actions + confirm), kecuali location lewat
    PUT; error 501/4xx ditampilkan apa adanya. Dialog status job
    (`:149-159`): judul "Job {kind} #{id}", teks 12px muted, `JobTrace`,
    tombol "Tutup" (fiber); modal tidak ditutup sampai pengguna menutup
    dialog ini. Dialog "Segera" (onu-mode dan iptv bila `supported=false`):
    judul "Mode ONU — Segera" / "IPTV — Segera", teks 14px muted, tombol
    "Tutup". Dialog "Nonaktifkan VoIP" (`:218-225`): judul "Nonaktifkan
    VoIP", aksi "Ya, matikan" (`danger`), body "Layanan VoIP pada port ini
    dimatikan." (`text-down`).
- **index.css** (350 baris, token/aturan terpusat): `@theme` warna peran
  saja, font IBM Plex Sans Variable + Plex Mono, skala teks
  11/13/14/16/20/28px, radius sm 3 / md 8 / lg 12 / nav 16px, shadow
  xs/overlay/modal/hover-lift, token motion micro 100 / hover 150 / fade
  200 / panel 250 / entrance 300 / stagger 50ms; token light + dark lengkap
  termasuk `--on-amber`, `--on-fiber`, `--focus`, `color-scheme`; TABEL
  TERPUSAT `.tbl` (separate, header sunken uppercase 11px semibold tracking
  0.05em + garis bawah `--border-strong`, sel px-6 py-4, hairline
  antar-baris, hover tint 55% sunken, `.tbl--fixed`, `.tbl--roomy`, tanpa
  sticky, tanpa collapse); fokus global `:focus-visible` outline 2px; `*
  { border-color: var(--border) }`; transisi warna baris tabel 150ms global;
  `.hover-lift`, `.entrance`, `.stagger`; keyframe `entrance-rise`,
  `drawer-in/out` (mati), `fade-in` (naik -4px), `sheet-in` 250ms;
  `prefers-reduced-motion` mematikan semua transisi/animasi; input 16px di
  bawah 768px.

## 2. Temuan per halaman/popup

Konvensi: **SUDAH** = sudah simpel-modern, pertahankan. **BELUM** = usulan
desain saja, isi 1:1 dipertahankan (disebut eksplisit). `[SUDAH P1]` =
sudah diperbaiki paralel P1, jangan diulang.

### 2.1 Dashboard

SUDAH: tanpa gradient/glass/pulse; satu motif signal bar konsisten di strip,
baris sinyal, dan tabel OLT, angka selalu berdampingan bar; judul satu baris
tanpa eyebrow/pill/teks penjelas panjang; state kosong/gagal memberi arah
(ErrorState + Coba lagi; banner sebagian gagal menyebut jumlah + nama OLT);
segmen sinyal adalah `<Link>` asli dengan nama aksesibel; tombol judul mobile
adalah `<button>` asli dengan `aria-expanded`.

BELUM:
1. **Baris judul ganda di mobile** (`Dashboard.tsx:335-336` vs `:341-370`):
   info "Diperbarui/Poll terakhir" disembunyikan di <768px lalu dimunculkan
   lewat judul diketuk. Usulan: satukan jadi satu baris meta kecil yang
   selalu terlihat di bawah judul (dua teks + tombol Refresh yang sama);
   pola lipat judul dihapus, bukan isinya.
2. **Strip 4 sel masih kartu-kotak bergaris** (`:77`): `gap-px` di atas
   `bg-line` + border `border-line/60` plus aksen atas 2px dan tint latar
   membuat tiga bahasa penanda sekaligus (garis atas, dot, tint). Usulan:
   pilih satu penanda urgent saja (garis atas 2px token status, hapus tint
   latar dan dot), pemisah antar sel berupa jarak/latar bukan garis penuh;
   keempat sel, angka, sub-teks, dan link tetap sama.
3. **Baris sinyal dan strip dua skala visual berbeda**: strip angka
   `text-metric` 28px, segmen sinyal angka 13px + mini-bar 40px (`:137-142`).
   Usulan: samakan tinggi baris dan ritme angka (mini-bar diselaraskan ke
   lebar 48px seperti signal bar motif §8); kelima segmen, label, angka,
   link, dan "dari {total} ONU" dipertahankan.
4. **Tabel OLT: kolom CPU/RAM/Suhu tanpa konteks ambang** (`:209-214`):
   angka polos tanpa label satuan di header selain nama kolom. Usulan:
   tambah satuan di header ("CPU %", "RAM %", "Suhu °C") atau pertahankan
   angka + satuan di sel; kolom, data, urutan baris dipertahankan.
5. **[SUDAH P1]** elipsis `...` → `…` di teks loading (`:263`).
6. **Baris tabel memakai `onClick` pada `<tr>` plus `<Link>` bersarang di
   sel nama** (`:208-212`): dua jalur navigasi ke tujuan yang sama; baris
   tidak bisa difokuskan keyboard, hanya sel nama. Usulan: jadikan seluruh
   baris satu `<Link>` / sel pertama link; isi baris dan tujuan link
   dipertahankan. (Juga follow-up P1 yang masih terbuka.)

### 2.2 Unconfigured

SUDAH: paling ringkas — satu pekerjaan, satu aksi (Otorisasi), tanpa kartu
hiasan/teks penjelas panjang; aksi baris teks tenang fiber, bukan tombol isi;
tanpa gradient/glass/pulse; tanpa eyebrow/pill; label kolom uppercase sesuai
token; kosong sebagai undangan bertindak (teks + tombol Scan ulang di blok
kosong); dropdown berlabel aksesibel; nota job `role="status"`.

BELUM:
1. **Tombol Scan ulang mati saat pertama buka** (`Unconfigured.tsx:47`):
   `disabled={!oltId || rescan.isPending}`, sedangkan `oltId` awal `""` =
   "Semua OLT". Dengan filter default tombol tidak bisa diklik, padahal PRD
   §3.4.3 mengizinkan scan ke semua OLT. Ini temuan fungsi yang tampil
   sebagai desain. Usulan desain: buat tombol selalu aktif (scan semua OLT
   bila filter "Semua OLT"), atau bila memang dibatasi, tambah satu baris
   teks penjelas di samping tombol; teks judul, hitungan, "Scan terakhir",
   dan dropdown dipertahankan.
2. **Dua tombol Scan ulang yang identik** (judul `:47` dan emptyAction
   `:73`): saat tabel kosong, tombol yang sama muncul dua kali. Usulan: saat
   empty state tampil, sembunyikan tombol di baris judul; aksi dan teksnya
   dipertahankan.
3. **Nota job sebagai teks polos abu-abu** (`:63`, `text-muted`): "Job scan
   ulang #… dibuat." tidak bisa dibedakan dari metadata. Usulan: beri nota
   ini gaya status yang sama dengan nota di halaman lain (satu baris teks
   yang sama, tanpa ikon tambahan).
4. **[SUDAH P1]** elipsis `...` → `…` (`:48`, `:69`).
5. **Kolom Slot dan Port PON rata kanan** (`:79-80`, `:97-98`): angka pendek
   rata kanan di tengah kolom teks rata kiri memecah garis baca; DESIGN §8
   menetapkan sel rata kiri. Usulan: ratakan kiri seperti kolom lain; kolom,
   data, urutan dipertahankan.

### 2.3 Configured

SUDAH: bahasa tabel satu kartu lembut + mobile ber-pembatas (§8) konsisten;
nama/OLT/splitter/zone break-words (pengecualian tercatat); satu motif signal
bar untuk Rx ONU; filter langsung diterapkan tanpa tombol Terapkan, chip
aktif + Reset terlihat; kontrol filter dipakai dua cabang dari satu fungsi
(DRY); tanpa gradient/glass/pulse/eyebrow/pill/teks penjelas panjang; bar
aksi massal memakai shadow dan sticky bawah yang diizinkan §9; semua
checkbox `aria-label`, input cari `aria-label`, "Filter lainnya"
`aria-expanded`.

BELUM:
1. **Baris filter paling padat dari semua halaman** (`:212-258`,
   `:294-304`): 3 kontrol terlihat + 7 tersembunyi + Reset + chips. Usulan:
   kelompokkan filter lanjutan dalam satu panel berbingkai tipis dengan judul
   kecil "Filter lainnya" saat dibuka; semua 10 filter, urutan, label, dan
   perilaku dipertahankan.
2. **Bar aksi massal memakai `shadow-modal`** (`:413`): DESIGN §7 membatasi
   `shadow-modal` untuk dialog/drawer. Usulan: ganti ke `shadow-overlay`
   atau tanpa shadow + garis atas lebih tegas; semua tombol, hitungan
   "dipilih", dan posisi sticky dipertahankan.
3. **Tombol Hapus merah berdampingan dengan Reboot/Resync/Nonaktifkan**
   (`:412-424`): empat aksi berderet dengan bobot visual hampir sama, satu
   di antaranya destruktif. Usulan: pisahkan Hapus secara visual (jarak
   lebih besar atau pindah ke ujung kanan bar); semua lima tombol dan
   labelnya dipertahankan.
4. **Kolom Status ikon-saja** (`:340-347`): operator harus hover untuk tahu
   arti ikon (pengecualian DESIGN §8 atas permintaan user; kartu mobile
   tetap berlabel). Usulan bila user mengizinkan: kembalikan label teks
   singkat di samping ikon hanya di ≥1280px, ikon-saja tetap di bawah itu;
   data status dan alasan down dipertahankan.
5. **[SUDAH P1]** elipsis `...` → `…` (`:220`, `:274`, `:318`).
6. **Dua pola penulisan pagination**: tombol "‹ Sebelumnya"/"Berikutnya ›"
   memakai ‹ ›, judul kolom memakai "↑" (`:322`). Usulan: samakan gaya
   penanda arah; label dan fungsi dipertahankan.
7. **Nota hasil job sebagai teks abu-abu satu baris** (`:306-308`): hasil
   bulk ("{n} job dibuat, {m} gagal: …") tampil `text-muted`, mudah
   terlewat. Usulan: tampilkan sebagai baris status dengan bobot yang sama
   seperti banner sebagian gagal di Dashboard (satu teks yang sama +
   `role="status"`).

### 2.4 AuthorizeOnu

SUDAH: satu halaman bukan wizard; dua kolom Layanan/Pelanggan sejajar atas
sesuai wireframe §12.4; label pendek; wajib ditandai `*` saja; field
kondisional menyembunyikan yang tidak relevan; satu tombol solid dominan
(Otorisasi amber) per baris aksi; tanpa gradient/glass/pulse/eyebrow/pill;
error inline satu baris; pesan gagal menyebut sebab + jalan keluar (resync).

BELUM:
1. **Baris preset terasa seperti panel ketiga** (`:335-353`): dropdown
   preset + input nama + tombol simpan di antara judul dan identitas ONU,
   sejajar visual dengan dua panel form. Usulan: pisahkan sebagai satu baris
   utilitas yang lebih tenang (latar sunken tipis atau jarak lebih besar dari
   panel form); ketiga kontrol, label, dan urutan dipertahankan.
2. **Identitas ONU sebagai teks mono polos** (`:355-358`): satu-satunya
   penanda "ini ONU yang sedang diotorisasi" tampil seperti metadata biasa.
   Usulan: beri bobot panel yang sama ringannya dengan header section
   (teks semibold untuk serial, sisanya muted), tanpa menambah elemen;
   serial, OLT, slot/port, dan tipe dipertahankan.
3. **Label Mode ONU/Mode WAN memakai dropdown, bukan radio**
   (`:408-413`, `:415-422`): PRD/DESIGN §12.4 menulis radio "(•) Routing (
   ) Bridging" untuk Mode ONU; dropdown menyembunyikan pilihan kedua sampai
   dibuka. Usulan: kembalikan Mode ONU menjadi dua radio sebaris (Mode WAN
   tetap dropdown karena 4 opsi); nilai, label, dan validasi dipertahankan.
4. **Dua kolom Splitter/Port dan Latitude/Longitude memakai grid 2 kolom
   yang sama** (`:445-459`, `:460-470`) sehingga pasangan yang berbeda jenis
   terlihat setara; tombol Gunakan GPS menempati kolom ketiga di desktop
   tapi penuh lebar di mobile. Usulan: beri label grup kecil yang sama untuk
   kedua pasangan (jarak antar grup 24px sesuai §5, bukan hanya gap 8px);
   semua field, label, dan tombol dipertahankan.
5. **Tombol Batal dan Otorisasi di mobile sticky dengan garis atas**
   (`:385`): garis atas `border-t` + latar surface membuat footer terlihat
   seperti panel ketiga yang melayang. Usulan: samakan latar footer dengan
   latar halaman (`bg-app`), pertahankan garis atas sebagai pemisah; kedua
   tombol, label, dan safe-area dipertahankan.
6. **[SUDAH P1]** elipsis `...` → `…` (`:293`, `:398`, `:401`).
7. **WIG `autoFocus`** (`:429`): input Nama pelanggan memakai `autoFocus`;
   WIG mengizinkan hanya satu input utama di desktop dan melarang di mobile.
   Usulan: batasi autofocus ke desktop saja (atau hapus); field dan urutan
   tab dipertahankan. (Catatan: `autoFocus` dipakai 33 kali di `src/` —
   terverifikasi koordinator — pola yang sama di semua modal; lihat §2.11.)
8. **Label "PPPoE password" tanpa `*`** (`:420`) padahal password PPPoE
   praktis wajib bila username diisi; schema hanya mewajibkan username
   (`:73-76`). Usulan: tambah `*` bila memang wajib, atau biarkan tanpa `*`
   bila opsional, supaya tanda konsisten dengan aturan validasi.

### 2.5 Detail ONU

SUDAH: konsisten dalam bahasa kartu (§6) + dua level header (Panel uppercase
mikro vs Section base bold fiber); status tidak pernah warna saja (ikon
berbeda + label); RxBox sebagai motif sinyal, angka selalu berdampingan bar;
skeleton meniru bentuk konten tanpa shimmer/pulse; tanpa gradient/glass/
pulse/eyebrow/pill; label tidak berubah saat nilai diganti; semua aksi tulis
memakai JobTrace.

BELUM:
1. **Satu scroll panjang tanpa navigasi** (`OnuDetail.tsx:1414-2091`):
   section berurutan Status, Identitas, Jaringan, Diagnostik, Trafik, Sinyal,
   Profil, Port, WiFi, Layanan, Aksi — operator harus menggulir 2.111 baris
   untuk sampai ke Aksi ONU. Usulan: tambah navigasi jangkar di bagian atas
   (daftar 11 section, link ke `#id` section yang sama, tanpa menambah
   konten) — atau kembalikan 8 tab spek bila user memilih (§6). Semua
   section, field, tombol, dan urutan dipertahankan.
2. **Hierarki judul datar**: judul kartu memakai `Panel` (`text-xs
   uppercase`) dan `Section` (`text-base font-bold text-fiber`), keduanya
   tipis sehingga section sulit dibedakan sekilas. Usulan: perkuat judul
   section menjadi `text-lg font-semibold text-ink` (sama dengan judul modal)
   dan pertahankan judul kartu; semua judul dan isi dipertahankan.
3. **Label bercampur bahasa Inggris/Indonesia** (`:1473-1476` `Get status`,
   `:1662` `LIVE!`, `:1492` `U Speed`): kata kerja bahasa Inggris di tengah
   antarmuka Indonesia. Usulan: samakan ke "Status", "LIVE", "Kecepatan
   upload"; label, fungsi, dan aksi dipertahankan.
4. **Sumbu Y RxChart terpotong ±1.5 dBm** (`:475-485`): nilai `min`/`max`
   legenda di luar rentang sumbu Y bila dBm ekstrem, grafik terpotong di
   tepi. Usulan: longgarkan padding sumbu; data, legenda, dan rentang
   dipertahankan.
5. **Label sumbu grafik 10px** (`:475`): di bawah skala teks 11px. Usulan:
   naikkan ke 11px; semua label, data, dan legenda dipertahankan.
6. **Reboot/Resync config bukan amber** (`:1667`, `:1670`, `:2024-2025`):
   tombol memakai varian `secondary`/`fiber` padahal aksi komit jaringan
   (§3). Usulan: samakan dengan ConfirmActionModal (amber) — lihat keputusan
   §6.1; label dan fungsi dipertahankan.
7. **Teks penolong "Layanan VoIP pada port ini dimatikan." memakai
   `text-down`** (`OnuActionModals.tsx:218-225`): kalimat dampak berwarna
   merah seperti pesan error. Usulan: kembalikan ke `text-ink`, isyarat
   bahaya dibawa tombol saja (lihat §2.11 butir 12).
8. **Pensil edit hanya muncul saat hover** (`:1511`): pada sentuh/tanpa
   hover, field yang bisa diedit tidak terlihat bisa diedit. Usulan:
   tampilkan ikon pensil redup yang selalu terlihat; semua pensil, field,
   dan aksi dipertahankan.

### 2.6 Detail OLT

SUDAH: tab bar sticky dengan garis bawah aktif (bukan header tabel sticky —
sesuai DECISIONS.md); strip 4 sel satu bahasa visual; tabel kartu konsisten
dengan §8; Drawer Port uplink memakai satu select per port; pesan perangkat
tidak dikarang (catatan "Dibaca langsung dari OLT…"); tanpa gradient/glass/
pulse/eyebrow/pill.

BELUM:
1. **Tab bar memakai `sticky top-14`** (`OltDetail.tsx:818`, terverifikasi):
   tab bar tetap terlihat saat menggulir — ini tab navigasi, bukan header
   tabel, jadi tidak melanggar larangan sticky header. Usulan desain: biarkan
   tetap sticky, tapi beri latar solid penuh (`bg-surface`) supaya konten yang
   lewat di bawah tidak terlihat tembus; semua tab, label, dan hitungan
   dipertahankan.
2. **Monitoring hanya 4 sel** (`:66-158`): DESIGN §12.7 menulis 5 sel
   termasuk ONU on/total; hitungan ONU pindah ke strip identitas. Usulan:
   kembalikan sel kelima "ONU" ke strip Monitoring bila user memilih
   patokan spek (§6); data yang sama sudah tampil di strip identitas.
3. **Tab Konfigurasi read-only** (`:621-703`): DESIGN §12.7/PRD §3.4.7
   menulis form dua kolom yang bisa diedit + tombol amber `Simpan &
   verifikasi`; implementasi read-only tanpa form. Ini `[SELISIH SPEK]`,
   bukan usulan desain — diputuskan di §6.
4. **VLAN memakai drawer per VLAN** (`:184-404`): DESIGN §12.7 menulis
   matriks Port uplink + tombol amber `Simpan ke OLT` di bawah tabel.
   Implementasi drawer per VLAN tanpa tombol amber. Ini `[SELISIH SPEK]`
   — diputuskan di §6.
5. **Judul tab tidak konsisten**: Monitoring memakai strip + tabel tanpa
   judul section, VLANs memakai tombol tambah di kanan judul, Interfaces
   memakai catatan perangkat di atas tabel. Usulan: samakan pola kepala tab
   (judul kecil + aksi kanan) di kelima tab; semua tab, tombol, dan isi
   dipertahankan.
6. **Pesan error tanpa arah** (`:339`): "Gagal memuat VLAN" tanpa
   penyebab/tindakan. Usulan: pola pesan error "penyebab + tindakan" di
   ErrorState (lihat §2.11 butir 13); data dan tombol Coba lagi
   dipertahankan.
7. **Drawer VLAN 3 paragraf** (`:184-337`): catatan edit 2 paragraf +
   catatan tambah 1 paragraf di dalam drawer 600px. Usulan: pendekkan jadi
   satu kalimat per catatan; semua field, peringatan, dan JobTrace
   dipertahankan.
8. **"Tambah VLAN" memakai fiber** (`:339`): apakah menambah VLAN dihitung
   aksi komit jaringan (amber) atau simpan non-jaringan (fiber)? Usulan:
   putuskan bersama §6.1; label dan fungsi dipertahankan.
9. **Kartu mobile Interfaces 6 nilai dalam 2 baris** (`:552-619`): media,
   PVID, speed, duplex, admin, auto nego menumpuk rapat. Usulan: bagi jadi
   3 baris berlabel kecil (Media · PVID / Speed · Duplex / Admin · Auto
   nego); semua nilai dan tombol Edit dipertahankan.

### 2.7 Logs

SUDAH: tabel 7 kolom memakai satu bahasa kartu; filter di URL sehingga bisa
dibagikan; paginasi memakai « ‹ › » konsisten; baris diklik membuka detail;
dialog detail memakai `dl` 2 kolom + blok `pre` mono untuk command/respons;
tanpa gradient/glass/pulse/eyebrow/pill.

BELUM:
1. **Judul dialog detail = string `action` mentah backend**
   (`Logs.tsx:30-66`): mis. "Job attached-vlans #12" — `kind` mentah
   backend sebagai judul. Usulan: petakan `kind` ke label Indonesia yang
   sama dengan judul modal asalnya ("Perbarui VLAN terpasang", dst.); id job,
   detail, dan jejak CLI dipertahankan.
2. **Empty state filter tidak memberi jalan keluar** (`:166-202`): teks
   "Belum ada log yang cocok dengan filter ini." tanpa tombol hapus filter.
   Usulan: tambah tombol "Hapus filter" di empty state filter (bukan di
   empty state kosong data); semua filter, kolom, dan data dipertahankan.
3. **Tujuh kontrol filter tanpa pengelompokan** (`:132-164`): Kategori, OLT,
   cari, User, Dari, Sampai, per halaman dalam satu baris wrap. Usulan:
   kelompokkan dalam panel "Filter" yang sama dengan Configured
   (MobileFilterHead di mobile, panel berbingkai tipis di desktop);
   ketujuh kontrol, label, dan state URL dipertahankan.
4. **Campur bahasa** (`:128-130`): judul "Logs" Inggris di samping counter
   "{N} log" Indonesia. Usulan: samakan judul ke "Log" atau pertahankan
   "Logs" dan samakan counter; data dipertahankan.
5. **[SUDAH P1]** elipsis `...` → `…` di teks loading.

### 2.8 Lainnya

SUDAH: daftar satu kolom dengan pembatas hairline, ikon 20px + label +
chevron kanan — pola paling sederhana di aplikasi; item "Segera" jujur
disabled dengan label, bukan disembunyikan; tema dan logout di grup Akun
yang sama dengan Settings; tanpa gradient/glass/pulse/eyebrow/pill.

BELUM:
1. **Graph Data di daftar tapi tidak di DESIGN §11.1** (`lib/nav.ts:20`):
   `[SELISIH SPEK]` — diputuskan di §6 (pertahankan di daftar atau hapus
   dari nav).
2. **Select Tema berbeda gaya dengan baris lain** (`Lainnya.tsx:48-66`):
   select di dalam baris daftar, sementara baris lain memakai chevron/link.
   Usulan: samakan lebar select dengan lebar baris (penuh) dan beri label
   "Tema" yang sama bobotnya dengan label baris lain; ketiga opsi dan fungsi
   dipertahankan.
3. **Kaki halaman identitas** (`:68`): "{full_name} · {username}" kecil
   muted di bawah grup Akun — duplikat info yang sudah ada di dropdown
   avatar. Usulan: hapus kaki ini bila avatar sudah menampilkan nama yang
   sama (isi yang sama sudah tampil di tempat lain, bukan penghilangan
   informasi); atau pertahankan bila user menganggapnya penanda akun.
4. **Grup Settings tanpa judul grup** (`:27-47`): delapan item langsung di
   bawah judul halaman, sementara grup Akun punya judul. Usulan: tambah
   judul grup "Pengaturan" dengan gaya yang sama seperti "Akun"; semua item
   dan urutan dipertahankan.

### 2.9 Login & Setup

SUDAH: satu kartu 360px di tengah layar, merek + judul + field + tombol —
pola paling sederhana; field wajib dari token bersama; error `role="alert"`
di atas tombol; redirect aman (`?next` divalidasi path internal); tanpa
gradient/glass/pulse/eyebrow/pill.

BELUM:
1. **Judul h1 `text-base` (14px)** (`Login.tsx:83`, `Setup.tsx:14`):
   di bawah token `text-xl` untuk judul halaman (DESIGN §4). Usulan:
   naikkan ke `text-xl` seperti PageTitle; semua field, label, dan tombol
   dipertahankan.
2. **`autoFocus` tanpa syarat** (`Login.tsx:41`, `Setup.tsx:14`): WIG
   mengizinkan hanya satu input utama di desktop, melarang di mobile
   (keyboard tiba-tiba). Usulan: batasi ke desktop saja; field dan urutan
   dipertahankan.
3. **Setup saat query pending merender null** (`Setup.tsx:10-48`): layar
   kosong tanpa skeleton. Usulan: tampilkan AuthCard skeleton yang sama
   dengan Login (judul + 4 baris field abu-abu); semua field dan validasi
   dipertahankan.
4. **Pesan error mentah backend** (`Login.tsx:41-90`): pesan error login
   ditampilkan apa adanya tanpa pemetaan ke bahasa Indonesia. Usulan:
   petakan pesan umum ("kredensial salah", "akun dinonaktifkan") ke kalimat
   Indonesia; pesan spesifik tetap tampil; field dan tombol dipertahankan.
5. **[SUDAH P1]** elipsis `...` → `…` di label sibuk ("Masuk …",
   "Membuat …").

### 2.10 Settings (6 halaman)

SUDAH (lintas 6 halaman): satu pola modal tengah 600px (bukan drawer kanan
480px — §13 menang atas §12.8, terverifikasi di kode); satu pola TableCard;
satu pola field/drawer/confirm; tanpa sticky header tabel; tanpa
gradient/glass/pulse; label wajib `*` konsisten; kredensial tidak pernah
ditampilkan ulang; konfirmasi hapus menyebut dampak + penolakan bila masih
dipakai.

BELUM (lintas halaman):
1. **Empty state tanpa aksi** (semua halaman): prop `emptyAction` di
   TableCard tidak dipakai di halaman settings — kosong hanya teks ("Belum
   ada OLT.", "Belum ada user.", dst.) tanpa tombol tambah. Usulan: isi
   emptyAction dengan tombol tambah yang sama dengan tombol di baris judul;
   teks kosong dan tombol judul dipertahankan.
2. **Input cari tanpa `aria-label`** (OltManagement, UserManagement,
   OnuTypes, Splitters tab Splitter, SpeedProfile): placeholder sebagai
   satu-satunya label. Usulan: tambah `aria-label` yang sama dengan
   placeholder; semua input dan fungsi dipertahankan.
3. **Tab tidak di URL dan tanpa semantik tab** (Splitters 3 tab,
   SpeedProfile 2 tab): refresh kehilangan tab aktif; tab memakai tombol
   biasa tanpa `role="tab"`/`aria-selected`. Usulan: tulis tab ke URL
   (`?tab=`) seperti OltDetail, dan beri semantik tab; semua tab, label, dan
   isi dipertahankan.
4. **Tombol Hapus sebagai `quiet`** (beberapa halaman): DESIGN §12.8
   menulis aksi Hapus sebagai tombol bahaya. Usulan: samakan semua Hapus
   baris ke varian `danger` (border merah) — bukan `dangerSolid` (isi merah)
   supaya tidak bersaing dengan tombol tambah solid; label dan konfirmasi
   dipertahankan.
5. **[SUDAH P1]** elipsis `...` → `…` di teks loading settings.

BELUM (per halaman):
6. **OltManagement**: tombol "OLT Detail" memakai varian `secondary`
   (`OltManagement.tsx:306-307`) — satu-satunya aksi baris berbentuk tombol
   isi, padahal aksi baris lain (Edit, Cek koneksi, Hapus) memakai teks
   tenang. Usulan: turunkan ke teks tenang seperti aksi baris lain; label,
   tujuan, dan fungsi dipertahankan. Label kredensial "Community RO/RW"
   vs "SNMP community" tidak konsisten di drawer; samakan ke "Community
   SNMP (baca)" / "Community SNMP (tulis)"; field dan validasi dipertahankan.
   "Pemilik utama" baca-saja memakai `Field` yang sama dengan field bisa
   diedit — usulan tampilkan sebagai teks statis; nilai dipertahankan.
7. **UserManagement**: satu-satunya halaman tanpa `TableCard` — tabel
   desktop dibangun manual (`UserManagement.tsx:300-371`), tanpa windowing
   di atas 100 baris, empty dirender di luar kartu. Usulan: pindahkan ke
   `TableCard` seperti 5 halaman lain (windowing ikut); semua kolom, aksi,
   dan drawer dipertahankan. Modal "Password sementara" memakai
   `bg-surface` sementara modal lain memakai badan `bg-sunken` — samakan
   ke `bg-sunken`; password dan teks dipertahankan.
8. **OnuTypes**: checkbox (CATV, "Izinkan custom profile", Aktif) tanpa
   pembungkus `Field` sehingga label tidak terikat ke kontrol. Usulan:
   bungkus dengan `Field`; semua checkbox dan label dipertahankan. Status
   memakai dot + teks sementara CATV memakai "Ya"/"—" — samakan CATV ke
   dot + "Ya"/"Tidak"; data dipertahankan. Filter PON type tidak di URL
   (refresh kehilangan filter) — tulis ke URL; opsi dan fungsi dipertahankan.
9. **Splitters**: tab Zone dan Preset tanpa cari (`Splitters.tsx:183-345`)
   — bila daftar panjang, tidak ada cara menyaring. Usulan: tambah input
   cari yang sama seperti tab Splitter (tambah kontrol, bukan tambah
   informasi — perlu keputusan user, §6). Label "Tipe" dipakai dua arti
   (ODC/ODP di tab Splitter, nama ONU type di tab Preset) — samakan label
   tab Preset menjadi "Tipe ONU"; data dipertahankan. Tabel "ONU terpasang"
   di dalam drawer 600px sempit — usulan: lebarkan drawer edit Splitter ke
   900px (`wide`) seperti EthPortModal; semua kolom dan baris dipertahankan.
   Catatan validasi preset 2 baris — pendekkan jadi satu kalimat; isi
   catatan dipertahankan.
10. **SpeedProfile**: nota error memakai gaya yang sama dengan nota info
    (`SpeedProfile.tsx:190-194`, `text-muted`) — "Job baca gagal: …" tidak
    bisa dibedakan dari "Job baca #N dibuat." Usulan: nota error memakai
    `text-down` + `role="alert"`; semua teks nota dipertahankan. Tiga kata
    kerja mirip ("Simpan ke OLT" / "Baca dari OLT" / "Simpan") di satu
    halaman — samakan pola label ("Simpan ke OLT" vs "Baca dari OLT" sudah
    konsisten; tombol drawer "Simpan" tetap "Simpan"); label dipertahankan.
    Tombol "Simpan ke OLT" disabled tanpa penjelasan bila tanpa OLT —
    usulan tambah `title`/catatan "Pilih OLT dulu"; tombol dan fungsi
    dipertahankan. Speed ditampilkan `mbps()` yang membulatkan (20 Mbps
    dari 20480 kbps) — usulan tampilkan kbps mentah di `title` hover;
    nilai dan kolom dipertahankan.
11. **GraphData**: di luar pola §12.8 (bukan tabel, bukan drawer) — dua kartu
    berdampingan dengan hierarki datar (`GraphData.tsx`). Usulan: beri judul
    kartu yang lebih kuat (`text-base font-semibold`) dan pisahkan seksi
    "Retensi" dan "Hapus manual" dengan jarak 24px; semua statistik, select,
    field, dan tombol dipertahankan. **Retensi yang dipersingkat tanpa
    konfirmasi** — melanggar DESIGN §13 (aksi destruktif wajib konfirmasi);
    usulan: tambah ConfirmShell "Ubah retensi ke {n} hari? Data lebih lama
    dari itu akan dihapus." sebelum menyimpan; nilai retensi dan opsi
    dipertahankan. Ikon dekoratif Phosphor di judul kartu (Pulse, WaveSine)
    — hapus ikon, judul saja; statistik dipertahankan. Label "ID OLT
    terhapus (opsional, Superadmin)" mencampur field + peran — pisahkan
    peran ke catatan kecil; field dipertahankan. Tidak ada empty state khusus
    (0 baris → "0"/"—" apa adanya) — usulan: tambah teks kosong "Belum ada
    data histori." di bawah statistik bila 0 baris; semua angka dipertahankan.

### 2.11 Shell + komponen bersama + semua popup

SUDAH (lintas popup): konsistensi antar-popup sudah sangat tinggi — semua 20+
popup memakai satu `ModalFrame` (`ModalShell.tsx:199`), satu pola footer,
satu pola bottom-sheet mobile, satu token field. Ini pencapaian terbesar dan
sesuai anti-slop ref 06 (sistem diturunkan sekali, bukan per komponen).
De-boxing §6/§8 diterapkan baik; sisa bingkai bersarang hanya di dua tempat
kecil. Tanpa gradient/glass/blur, tanpa shadow di header dan bottom nav,
hanya garis 1px. Safe-area dipakai di semua tempat yang benar. Status sistem
tidak pernah warna saja (titik + teks + popover berisi angka). Sticky hanya
pada header aplikasi, bukan header tabel (DECISIONS.md). Satu definisi
varian tombol, satu aturan hover per keluarga, token on-accent dipakai,
target sentuh 48px mobile, press scale 0.98 sesuai §2.1. Skeleton meniru
bentuk konten tanpa shimmer/pulse. Error state berisi penyebab + aksi "Coba
lagi". Token sekali, dipakai di mana-mana; tidak ada hex literal di komponen
(kecuali `bg-black/50` overlay dan `bg-white` knob Switch, keduanya
beralasan). `prefers-reduced-motion` dihormati di semua animasi; properti
animasi hanya opacity/transform. Input 16px mobile global mencegah
auto-zoom iOS di semua form modal sekaligus.

BELUM (lintas popup, diurutkan dampak):

1. **Hierarki tombol solid — TEMUAN UTAMA** (DESIGN §3 + §12.3): aturan
   tertulis: `fiber` = CTA standar (Tambah/Simpan non-jaringan); `primary`
   (amber) = aksi komit yang mengubah jaringan (Authorize, Reboot, Apply,
   dan sejenisnya); `dangerSolid` = destruktif; satu baris aksi = satu solid
   dominan. Kenyataan di kode: SEMUA tombol "Simpan" modal ONU memakai
   `fiber`, padahal isinya mengirim konfigurasi ke OLT:

   | Popup | Tombol | Varian sekarang | Penilaian |
   |---|---|---|---|
   | AttachedVlansModal "Simpan" | kirim VLAN ke OLT | fiber | Belum: seharusnya amber |
   | OnuTypeModal "Ubah" | kirim tipe ke OLT | fiber | Belum: seharusnya amber |
   | SpeedProfileModal "Simpan" | kirim profil ke OLT | fiber | Belum: seharusnya amber |
   | ReplaceSnModal "Ganti" | kirim SN ke OLT | fiber | Belum: seharusnya amber |
   | EthPortModal "Simpan" | kirim konfigurasi port ke OLT | fiber | Belum: seharusnya amber |
   | WifiPortModal "Simpan" | kirim konfigurasi WiFi ke OLT | fiber | Belum: seharusnya amber |
   | OnuModeModal "Simpan" | kirim mode/WAN ke OLT | fiber | Belum: seharusnya amber |
   | MgmtIpModal "Simpan" | kirim IP mgmt ke OLT | fiber | Belum: seharusnya amber |
   | IptvModal "Simpan" | kirim IPTV ke OLT | fiber | Belum: seharusnya amber |
   | VoipEnableModal "Aktifkan" | kirim VoIP ke OLT | fiber | Belum: seharusnya amber |
   | ConfirmActionModal Enable | komit jaringan | fiber | Belum: seharusnya amber |
   | ExternalIdModal "Simpan" | tulis DB (tanpa job OLT) | fiber | Sudah benar |
   | LocationModal "Simpan" | PUT DB saja, tanpa job | fiber | Sudah benar |
   | ConfirmActionModal Reboot/Disable/Resync | komit jaringan | primary (amber) | Sudah benar |
   | ConfirmActionModal Delete/Restore-factory | destruktif | dangerSolid | Sudah benar |
   | MoveModal "Pindah" | pindah PON (komit jaringan) | primary (amber) | Sudah benar |
   | DrawerShell "Simpan" (Settings) | tulis DB, non-jaringan | fiber | Sudah benar |

   Pola "Simpan = fiber" konsisten secara internal dan sudah lama berjalan;
   yang tidak konsisten adalah konvensi itu terhadap §3 + §12.3 yang
   tertulis. Mengubahnya (semua "Simpan" ONU menjadi amber) adalah keputusan
   desain satu baris di `ModalShell` (prop `warn` atau varian default),
   bukan perubahan per modal, dan akan membuat amber jauh lebih sering
   muncul di layar. Bila user memutuskan amber hanya untuk aksi yang
   langsung terlihat berbahaya (Reboot/Disable/dsb.), maka §3 perlu ditulis
   ulang supaya "Simpan" konfigurasi perangkat secara eksplisit memakai
   fiber. Salah satu dari keduanya harus dipilih; saat ini keduanya berjalan
   bersamaan dan bertentangan. **Butuh keputusan user (§6.1).**
2. **"Hapus setelan WiFi" memakai `dangerSolid` sementara "Simpan" memakai
   `fiber`** (`WifiPortModal.tsx:95`): dua tombol solid dalam satu footer
   melanggar DESIGN §3. Usulan: turunkan "Hapus setelan WiFi" ke varian
   `danger` (border merah, bukan isi) supaya hanya "Simpan" yang solid;
   label, urutan, dan konfirmasi dua-klik dipertahankan.
3. **Durasi animasi dialog tengah 225ms bukan token** (`ModalShell.tsx:228`,
   terverifikasi): token §2.1 hanya mengenal 200ms (`motion-fade`) dan
   250ms (`motion-panel`). Usulan: kunci ke 250ms (`motion-panel`, sesuai
   "Dialog tengah 200-250ms" di §2.1); tampilan nyaris identik.
4. **Keyframe `dialog-center-in`/`dialog-fade-out` didefinisikan inline
   lewat `<style>` di tiap `ModalFrame`** (`ModalShell.tsx:225`). Usulan:
   pindahkan keyframe ke `index.css` di samping `fade-in`/`sheet-in`
   supaya satu sumber; isi animasi sama persis.
5. **Token motion didefinisikan (`--motion-*` di `@theme`) tapi hampir
   tidak dipakai sebagai utility** (`index.css:20-71`): komponen memakai
   durasi arbitrary (`duration-150`, `duration-[var(--motion-hover)]`,
   `animate-[fade-in_200ms_ease-out]`, `225ms` di ModalShell). Usulan:
   kunci pemakaian ke token supaya satu angka mengendalikan semua; ini yang
   membuat deviasi 225ms dan 150ms bisa terjadi tanpa terlihat.
6. **Tombol tutup default `ConfirmShell` adalah "Tutup", bukan "Batal"**
   (`ModalShell.tsx:397`): DESIGN §1 — tombol tutup form = Batal, dialog
   baca-saja = Tutup. Dialog konfirmasi bukan baca-saja (pengguna memutuskan
   aksi), jadi labelnya inkonsisten dengan `ModalShell`/`DrawerShell` yang
   memakai "Batal". Usulan: ganti default `closeLabel` ConfirmShell menjadi
   "Batal"; dialog baca-saja ("Segera", status job) tetap "Tutup" lewat prop
   yang sudah ada; isi dan aksi dipertahankan.
7. **Lebar ConfirmShell 420px vs DESIGN §13 "Dialog kecil 400px"**
   (`ModalShell.tsx:403`). Usulan: kunci ke 400px (`max-w-[400px]`);
   perbedaan 20px tidak mengubah isi.
8. **Tombol silang header 44px tapi ikon 16px `text-faint`**
   (`ModalShell.tsx:240-245`): kontras rendah untuk tombol yang selalu
   tampil. Usulan: naikkan ke `text-muted` (tetap hover ke ink); ukuran dan
   fungsi dipertahankan.
9. **`VlanMulti` menggambar border penuh sendiri di dalam modal berborder**
   (`ModalShell.tsx:141`, `rounded-md border border-line-strong`): bingkai
   bersarang (§6: elemen anak di dalam kartu berborder tidak memakai border
   penuh sendiri). Usulan: hapus border kontainer, ganti latar ke
   `bg-sunken/20` atau biarkan `bg-surface` tanpa border; header cari di
   dalamnya memakai `border-b` (sudah ada) sebagai satu-satunya garis; isi
   (cari, pilih semua, daftar, ringkasan) dipertahankan.
10. **`JobTrace` `<pre>` memakai `border-line bg-surface` di dalam kotak
    sunken** (`crud.tsx:84`): border kedua di dalam kotak pertama. Usulan:
    hapus border `<pre>`, biarkan latar surface saja yang memisahkan; isi
    jejak CLI dipertahankan.
11. **Header kolom tabel `letter-spacing: 0.05em`** (`index.css:185`,
    terverifikasi) sementara DESIGN §4 membatasi tracking uppercase
    maksimum 0.02em. Usulan: turunkan ke 0.02em; isi header dipertahankan.
12. **Body danger ConfirmActionModal memakai `text-down` untuk seluruh
    paragraf** (`ConfirmActionModal.tsx:70`): warna merah untuk seluruh
    kalimat dampak terasa seperti pesan error, bukan deskripsi netral; DESIGN
    §3: status/danger dipakai untuk state perangkat, teks peringatan UI
    memakai `--st-warn`. Usulan: body tetap `text-ink`, isyarat bahaya
    dibawa tombol `dangerSolid` saja (sudah ada); isi kalimat dipertahankan.
13. **Judul "Buat ulang konfigurasi OLT untuk ONU ini" sangat panjang**
    untuk dialog 420px (`ConfirmActionModal.tsx`): akan wrap 2 baris.
    Usulan: pendekkan judul menjadi "Sinkron ulang konfigurasi" (sama dengan
    label aksinya) tanpa mengubah body; isi dipertahankan.
14. **Dialog "Segera" memakai judul dengan pemisah " — "**
    (`OnuActionModals.tsx:166-172, 228-234`, "Mode ONU — Segera"): pola
    "WORD — fragment" dengan em dash adalah tell generik (frontend-design);
    DESIGN melarang em dash di balasan, dan di UI pun pemisah ini tidak
    menambah informasi. Usulan: judul "Mode ONU" + badge/teks "Segera" yang
    sudah ada di tempat lain, atau "Mode ONU (Segera)"; isi dipertahankan.
15. **Judul dialog job "Job {kind} #{id}" memakai `kind` mentah backend**
    (`OnuActionModals.tsx:149-159`): mis. "Job attached-vlans #12". Usulan:
    petakan `kind` ke label Indonesia yang sama dengan judul modal asalnya;
    id job, detail, dan jejak CLI dipertahankan.
16. **Teks detail job 12px muted** (`OnuActionModals.tsx:155`): hasil aksi
    terbaca sebagai catatan kaki. Usulan: naikkan ke 13px `text-ink`;
    isi dipertahankan.
17. **Dialog "Nonaktifkan VoIP" memakai aksi `danger` (border)**
    (`OnuActionModals.tsx:218-225`) sementara judulnya destruktif —
    bandingkan ConfirmActionModal Disable yang memakai `primary` (amber) dan
    Delete yang memakai `dangerSolid`. Usulan: samakan dengan pola
    ConfirmActionModal (aksi nonaktifkan layanan = `primary` amber bila
    dianggap komit jaringan, atau `dangerSolid` bila dianggap destruktif;
    pilih satu dan terapkan konsisten di kedua tempat); isi dipertahankan.
18. **Label `Row` bukan `<label>` terikat** (`ModalShell.tsx:45-57`): label
    visual adalah `<span>`, bukan `<label for>`. WIG: label harus bisa
    diklik. Usulan: jadikan label `Row` sebagai `<label>` yang membungkus
    kontrol (atau beri `id` + `htmlFor`) supaya klik label memfokuskan
    kontrol; tampilan dan isi sama. `Field` di crud.tsx sudah memakai
    `<label>` membungkus (sudah benar) — `Row` satu-satunya pola yang belum.
19. **`Drawer`/`Confirm` di crud.tsx tidak meneruskan `dirty`**
    (`ModalShell.tsx:293-296` mencatat guard tutup belum aktif di jalur
    Settings): menutup form Settings yang kotor tidak memunculkan konfirmasi
    "Buang perubahan?" seperti di modal ONU. Usulan: teruskan `dirty` lewat
    `Drawer`/`Confirm` supaya perilaku guard seragam; isi dipertahankan.
20. **Toast: timer auto-dismiss tidak dijeda saat hover/fokus**
    (`Toast.tsx:76-78`); sukses/info tidak punya tombol tutup (hanya error).
    Usulan: jeda timer saat pointer/fokus masuk ke kartu toast, lanjutkan
    saat keluar; tampilkan tombol × yang sama di semua jenis toast (tetap
    auto-dismiss 5 detik); isi pesan, durasi, dan posisi dipertahankan.
    `[SUDAH P1]` tombol tutup error hit-area 44px.
21. **Tidak ada varian tombol dengan spinner internal** (`button.tsx:9-25`):
    DESIGN §13 menuntut tombol yang ditekan menampilkan spinner 14px di
    dalam tombol dengan label tetap. Saat ini `busy` hanya mengganti label
    teks ("Mengirim …", "Menyimpan …") di ModalShell. Usulan: tambah slot
    spinner 14px di kiri label pada state `busy` di `buttonClass` (satu
    tempat, semua pemakai ikut); label tetap tampil; isi dipertahankan.
22. **`dangerSolid` memakai `dark:text-on-fiber` sebagai pengganti token
    `on-down` yang belum ada** (`button.tsx:18`): sudah dicatat sebagai
    pengecualian di DESIGN §15.1, kontras lolos. Usulan: bila token `on-down`
    ditambahkan ke `index.css`, ganti tanpa mengubah tampilan terang.
23. **Popover MultiFilter tidak memakai `overscroll-behavior: contain`**
    (`crud.tsx:346`); tidak ada aturan `overscroll-behavior: contain` untuk
    dialog/modal (`index.css`): daftar opsi bisa scroll dan merantai scroll
    ke halaman di belakang. Usulan: tambah `overscroll-contain` pada
    kontainer daftar dan badan scroll modal; isi dipertahankan.
    `[SUDAH P1]` durasi popover MultiFilter 150ms → 200ms.
24. **Tombol "Muat baris lagi" memakai varian `quiet`** (`crud.tsx:268-271`):
    di dalam kartu tabel, tautan tenang fiber untuk aksi muat-lebih terasa
    seperti link navigasi, bukan aksi. Usulan: naikkan ke `secondary`
    (border); label dipertahankan.
25. **Judul top bar mobile `aria-hidden` tanpa nama aksesibel di header itu
    sendiri** (`Layout.tsx:200`): judul hanya terbaca lewat `h1 sr-only` di
    `PageTitle`. Usulan: hapus `aria-hidden` dari span judul dan biarkan
    judul menjadi teks header yang terbaca screen reader, atau beri
    `aria-label` pada header; teks judul dipertahankan.
26. **Banner putus koneksi memakai aksen border kiri tanpa ikon**
    (`Layout.tsx:256`): anti-slop ref 06.10 mengizinkan left-border hanya
    untuk semantik alert dan dipasangkan ikon + teks. Usulan: tambah ikon
    Warning 14px sejajar teks (ikon sudah dipakai di pola yang sama di
    `ModalShell.tsx:26`); kata dipertahankan.
27. **Trigger popover status sistem hanya mengandalkan `title` + teks yang
    jadi `sr-only` di ≤1280px** (`Layout.tsx:100-102`). Usulan: tambah
    `aria-label` dinamis berisi label status ("Status sistem: Aktif");
    teks dan isi popover dipertahankan.
28. **Radio tema memakai karakter "●" sebagai penanda pilihan**
    (`Layout.tsx:154`). Usulan: ganti dengan ikon centang Phosphor
    (konsisten dengan bahasa ikon 16px di dropdown lain) atau biarkan Radix
    `RadioItem` menggambar indikatornya sendiri; ketiga opsi dipertahankan.
29. **Tombol MobileFilterHead memakai `text-base` (14px)**
    (`MobileFilterHead.tsx:33`): aturan 16px di `index.css` hanya menutup
    input/select/textarea, bukan tombol. Usulan: naikkan label "Filter" ke
    16px semibold di mobile saja (tetap satu baris, isi sama).
30. **Panel MobileFilterHead terbuka tanpa animasi masuk**
    (`MobileFilterHead.tsx:43-45`, mount kondisional langsung). Usulan: beri
    fade + rise 8px 200ms saat panel membuka (sekali, hormati
    reduced-motion); isi dan perilaku lipat dipertahankan.
31. **Kata (penyelarasan bahasa)**: "Name" → "Nama", "Address or comment" →
    "Alamat atau komentar", "Contact" → "Kontak", "Splitter port" → "Port
    splitter", "Open in Maps" → "Buka di Peta" (`LocationModal.tsx:139-147`);
    "Inactive"/"Active" → "Nonaktif"/"Aktif" (`ServiceModals.tsx:106`);
    "Port shutdown" → "Nonaktif" (Eth/Wifi, sama seperti ringkasan yang
    memakai "Nonaktif"); "Setup via ONU webpage" / "From IP pool" /
    "Manual IP" — tiga gaya berbeda, samakan kapitalisasi dan bahasa di
    seluruh modal (`OnuModeModal.tsx`); pesan geolokasi memakai `e.message`
    mentah browser (`LocationModal.tsx:79`) — petakan ke kalimat Indonesia
    ("Lokasi tidak bisa diambil. Periksa izin lokasi peramban."); "5m" →
    "5 mnt" / "2 jam" / "3 h" sesuai pola wireframe Unconfigured ("2 mnt",
    `data.tsx:177-179`); field "SN saat ini" memakai input `disabled`
    (`BasicModals.tsx:124`) — tampilkan sebagai teks mono statis seperti
    "PON saat ini" di MoveModal; isi sama.
32. **`Empty` tidak membedakan "belum ada data" vs "filter tidak cocok"**
    (`data.tsx:169-171`, komponen yang sama dipakai keduanya). Anti-slop ref
    06.19/17: bedakan keduanya; yang kosong-filter harus menyebut filter dan
    menawarkan "Hapus filter". DESIGN §8 sudah menetapkan dua teks berbeda.
    Usulan: dua varian visual yang sama-sama memakai `Empty`, atau teruskan
    prop `kind` agar halaman filter kosong selalu menampilkan tombol hapus
    filter; isi dipertahankan.
33. **Pesan error generik masih mungkin lolos**: `ErrorState` menampilkan
    `message` apa adanya; TableCard memakai fallback `"Gagal memuat"`
    (`crud.tsx:188`). Anti-slop ref 06.20 melarang "Something went wrong"
    generik. Usulan (bukan perubahan kata per halaman): tetapkan pola pesan
    error di `ErrorState` menjadi "penyebab + tindakan" (contoh pola: "Gagal
    memuat [nama]. Coba lagi atau periksa jalur manajemen."), dengan `cause`
    sebagai baris kedua; isi data dipertahankan.
34. **Teks kegagalan OltSyncProgress memakai `truncate` tanpa `title`**
    (`OltSyncProgress.tsx:46-48`): DESIGN §8 mewajibkan nilai panjang
    dibungkus span truncate + `title` berisi nilai penuh. Usulan: tambah
    atribut `title` dengan pesan error penuh; tampilan tidak berubah.
35. **Baris progres sync memakai padding `px-3 pb-2` yang berbeda dari sel
    tabel `.tbl` (px-6 py-4)** (`OltSyncProgress.tsx:67`). Usulan: samakan
    padding horizontal dengan sel tabel (px-6); isi dipertahankan.
36. **Ringkasan "Konfigurasi saat ini" OnuModeModal memakai `Help` (teks
    12px)** (`OnuModeModal.tsx:140-142`): informasi ini adalah data, bukan
    hint; 12px muted membuatnya terbaca sebagai catatan kaki. Usulan:
    naikkan ke teks 13px `text-ink` dengan nilai mono (seperti ringkasan
    Eth/WiFi); isi dipertahankan.
37. **Lebar 900px adalah satu-satunya dialog lebar** (`ModalShell.tsx:316`,
    EthPortModal): di layar 1024px, dialog 900px + margin 24px menyisakan
    sedikit ruang; di mobile tetap bottom sheet. Usulan: pertimbangkan 760px
    (dua kolom form tetap muat karena `Row` 12-kolom) atau pertahankan 900px
    bila isi VlanMulti butuh lebar; bukan keharusan.
38. **Pesan error MoveModal "Daftar PON gagal dimuat." tidak menyebut
    tindakan** (`MoveModal.tsx`): tambah "Coba lagi" yang memicu refetch
    query PON (tanpa menambah field); isi daftar dipertahankan.
39. **`autoFocus` dipakai 33 kali di `src/`** (terverifikasi koordinator):
    setiap modal memakai autoFocus pada field pertama; di mobile autoFocus
    bisa memunculkan keyboard tiba-tiba. Usulan: batasi autoFocus ke desktop
    saja atau hapus di modal yang dibuka dari HP; field dan urutan tab
    dipertahankan.

### 2.12 Yang tidak ditemukan (negatif yang berarti)

- Tidak ada `position: sticky` pada th/thead di seluruh cakupan (hanya header
  aplikasi yang sticky, sesuai DECISIONS.md).
- Tidak ada `border-collapse: collapse`, gradien, glass, glow, pulse,
  bounce, animasi loop, emoji, atau pill badge (kecuali pengecualian tercatat:
  Switch dan LED diagram).
- Tidak ada drawer/samping yang tersisa; semua popup di tengah / bottom sheet
  mobile.
- Tidak ada modal yang menambah atau mengurangi field dari kontrak
  backend-nya; setiap modal menyajikan tepat field yang dikontraknya, tanpa
  field pajangan.
- Tidak ada tombol cari di header — sesuai §11 (dilarang mengirim input
  disabled yang terlihat bisa dipakai).

## 3. Arah desain baru yang diusulkan

### 3.1 Tiga arah yang di-deal (design-taste-frontend `draw.mjs --app`, tanpa `--keep palette,type`)

Deal dijalankan 2026-11-29 dengan `kind: devtools`, layar overview/list/
detail, tanpa `--keep` (user membolehkan tinggalkan desain). File:
`/tmp/nexfiber-taste/<style>/direction.json` (ephemeral — nilai yang dipakai
disalin ke laporan ini).

| Arah | Ringkas | Keputusan |
|---|---|---|
| `achromatic-ledger` | Terang, primer nyaris hitam, Geist, jarang, hue grafik biru | **Ditolak sebagai arah utama**: membuang lebar tabel, mematikan semantik amber, migrasi font |
| `data-terminal` | Gelap saja, rel ikon 50–60px, aksen biru | **Ditolak sebagai arah utama**: gelap saja vs terang default, rel ikon vs nav header |
| `framed-sheet` (seed 1675914152) | Terang, bingkai tinted bentuk L, lembar putih inset, IBM Plex Sans + Mono | **DIPILIH, dengan adaptasi di §3.2** |

Alasan memilih `framed-sheet`: satu-satunya arah yang mempertahankan font
yang sudah dipakai (IBM Plex Sans + Mono — tanpa migrasi font), terang
default, pola overview/list yang langsung memetakan ke pertanyaan NOC, dan
anggaran warna di bawah 3% (merek menyusut ke logo + garis bawah tab 2px,
data yang membawa chroma). Dua arah lain diambil sebagai referensi saja:
`achromatic-ledger` untuk ketegasan tipografi angka, `data-terminal` untuk
pola kepadatan terminal (bukan tema gelapnya).

### 3.2 Arah yang diusulkan: "Framed sheet" yang diadaptasi untuk Nexfiber

Ide inti (dari `direction.json`): chrome aplikasi adalah satu bingkai tinted
bentuk L; pekerjaan duduk di lembar putih dengan tepi hairline dan sudut
lembut, sehingga kedalaman datang dari satu langkah nada, bukan shadow.

#### 3.2.1 Palet — lama → baru

| Token | Lama | Baru | Alasan |
|---|---|---|---|
| Ground (latar aplikasi) | `#F7F6F3` hangat | `#f4f7f5` (fiber low-chroma, satu langkah nada dari fiber) | Identitas arah: bingkai diwarnai dari warna produk, bukan abu netral. Hangat krem ditinggalkan; hijau-abu dingin lebih cocok untuk konsol NOC dan membuat fiber terlihat "milik" palet, bukan tempelan |
| Surface (lembar/kartu) | `#FFFFFF` | `#ffffff` (tetap) | Lembar tetap putih; kontras dengan ground tinted memberi kedalaman tanpa shadow |
| Raised (sunken) | sunken hangat | `#f4f6f8` | Satu langkah di bawah putih, netral dingin |
| Border | `--border` hangat | `#e8eaec` | Hairline dingin; kartu yang border-nya lebih berat dari lembar terbaca berat (arah: hindari `#cdcfcf` pada kartu) |
| Rule (pemisah) | `--border` | `#f0f1f2` | Pemisah lebih tipis dari border kartu |
| Text | ink hangat | `#131416` | Nyaris hitam netral; kontras tinggi di atas putih |
| Muted | muted hangat | `#5d5f60` | Abu netral; lolos AA untuk teks 12px ke atas |
| Aksen / brand | fiber `#0F5C4A` | fiber `#0F5C4A` (**tetap**, menggantikan teal arah `#1b6c80`) | Identitas arah: hue merek sendiri sebagai `--chart-1` dan satu-satunya selected state, minimal 3:1 di atas putih. Fiber 7,9:1 di atas putih — lebih kuat dari teal arah. Teal arah ditolak supaya tidak ada dua hijau yang bersaing |
| Amber aksi komit | `#B4540A` | `#B4540A` (**tetap**, hanya untuk aksi komit) | Aturan amber ketat 2026-10-29 dipertahankan |
| Chart-3 amber arah `#a86f0c` | — | **DITOLAK, diganti ink `#131416`** | Amber adalah aksi, bukan data. Grafik ketiga memakai ink; palet grafik menjadi [fiber, biru `#2f70bb`, ink] |
| Chart-1/2 | upload ink / download fiber, OLT Rx ink | download fiber, upload ink, seri kedua biru `#2f70bb` | Sesuai arah: hue merek sebagai seri utama; biru arah dipertahankan sebagai seri kedua karena tidak bentrok dengan status |
| Status up/down/warn | `--st-*` Nexfiber | **`--st-*` Nexfiber tetap** (bukan token pill arah) | Status Nexfiber adalah ikon + label, bukan pill. Token pill arah (`#dcfae5` dst.) tidak diadopsi — pill adalah elemen baru yang tidak ada di desain lama |
| Positive/negative/warning arah | — | `#1e7b4f` / `#c4242a` / `#92400e` **hanya sebagai referensi** | Dipakai hanya bila token `--st-*` yang ada terbukti gagal kontras di ground baru; bukan pengganti |

#### 3.2.2 Tipografi — tanpa migrasi font

- Keluarga **tetap IBM Plex Sans + IBM Plex Mono** (arah memakai keduanya;
  tidak ada migrasi font, tidak ada dependensi baru). Mono tetap untuk ID,
  kunci, dan angka di tabel (satu tugas: angka dibaca sebagai produk).
- Ukuran: judul halaman 22px (`text-xl` saat ini ~20px → 22px); judul
  section 16px semibold; **body 13px → 14px**; kecil 12px; KPI 28px dengan
  bobot 400 (semibold hanya pada label dan tab aktif — saat ini angka strip
  sudah mono 28px; bobot 400 membuat angka terasa lebih tenang).
- **Header tabel: uppercase 11px semibold tracking → sentence-case 12–13px
  abu, tanpa fill, tanpa garis bawah tebal** (pola list arah). Ini
  penyimpangan eksplisit dari DESIGN §4/§8 (lihat §3.5) dan butuh keputusan
  user (§6.4): bila ditolak, fallback-nya adalah uppercase dengan tracking
  0.02em sesuai §4 (§2.11.11).
- Judul section: `text-fiber` → **`text-ink`** (anggaran warna <3%: merek
  hanya di logo + garis bawah tab 2px + aksi primer; judul section bukan
  tempat merek).

#### 3.2.3 Densitas — medium, bukan padat

| Ukuran | Lama | Baru (arah) | Catatan |
|---|---|---|---|
| Baris tabel | 42px (py-4, sel px-6) | **48px** | Pitch 48–56px pola list arah |
| Padding konten | 16px desktop / 12px mobile | **24px** | `pad: 24`, `gap: 24` — satu gutter untuk baris KPI dan baris grafik (arah melarang gutter berbeda 20 vs 24) |
| Tinggi kontrol | h-8 (32px) | **32px** (tetap) | `controlHeight: 32` — sama dengan sekarang |
| Radius kartu | 12px | **8px** | `radius.card: 8` |
| Radius kontrol | 8px | **6px** | `radius.control: 6` |
| Radius lembar (sheet) | — (baru) | **16px** | `radius.sheet: 16`, inset 8px |
| Max-width konten | 1440px | **1440px (tetap)** | Tidak diubah; lembar inset 8px dari tepi kanan/bawah di dalam max-width |

**Peringatan densitas:** arah ini MEDIUM, sedangkan selera pemilik adalah
"padat". Body 14px + baris 48px + padding 24px menampilkan lebih sedikit
baris per layar daripada 13px/42px/16px sekarang. Bila pemilik ingin
mempertahankan kepadatan, fallback-nya adalah: terapkan palet + shell +
komponen baru dengan densitas lama (13px/42px/16px). Keputusan ada di §6.5.

#### 3.2.4 Layout / shell — top bar + lembar, TANPA sidebar

- **Sidebar 228px dari arah DITOLAK.** AGENTS.md mengunci "desktop ≥1024px
  menu di header atas (tanpa sidebar)" dan DECISIONS.md mengunci hal yang
  sama. Shell yang diadopsi: **top bar 48px di atas ground tinted + lembar
  putih inset 8px (radius 16px, tepi 1px, tanpa shadow)**. Top bar berisi
  logo + nav yang sama (Dashboard / Unconfigured / Configured / Settings ▾ /
  Logs) + popover sistem + avatar; tanpa garis pemisah antara top bar dan
  lembar (satu ground tinted, sesuai arah: tanpa rule antara sidebar dan top
  bar — di sini antara top bar dan lembar).
- **Lembar adalah satu-satunya wadah tingkat halaman.** Di dalam lembar:
  padding 24px, dimulai dengan baris judul. Aturan arah: maksimal 3 tingkat
  bersarang (frame, sheet, card) — tingkat keempat dilarang. Implikasinya:
  kartu di dalam kartu (mis. panel di dalam section di dalam lembar)
  harus diratakan — lihat §3.3.
- **Mobile (<1024px):** frame menghilang, lembar menjadi layar; top bar 48px
  (tombol kembali, judul, satu aksi) di atas ground tinted; bottom nav 5 tab
  dipertahankan (bukan bagian dari arah, tapi keputusan terkunci
  DESIGN §11.1). Indikator tab aktif tetap bentuk membulat penuh
  (`rounded-nav` 16px) — radius nav tidak diubah.
- **Dashboard memakai pola overview arah** (`deploy-health-lead`, dipetakan
  ke pertanyaan NOC, tanpa menambah konten): baris judul (h1 + baris abu
  14px "Diperbarui … · Poll terakhir …" + satu aksi primer Refresh di
  kanan); kartu lead = strip 4 KPI dalam **satu wadah terbagi** (bukan 4
  kartu terpisah); baris dua kolom: tabel OLT 2/3 + Aktivitas terbaru 1/3
  (saat ini keduanya full-width bertumpuk — ini perubahan layout, bukan
  konten). Blok yang dihapus di Dashboard v3 (**Perlu tindakan, histogram
  Rx, 6 PON terpadat, kalimat ringkasan, countdown**) **tidak boleh kembali**
  — pola overview arah tidak dipakai sebagai alasan menghidupkannya.
- **Halaman daftar memakai pola list arah** (`table-filter-bar`): baris
  judul 18–24px kiri, paling banyak satu secondary outline + satu primary
  36px kanan; tab underline (bila ada) di atas rule 1px penuh dengan
  indikator 2px selebar label; toolbar 22–32px di bawah tab (cari 252–316px
  kiri, hitungan + sort kanan); **tabel di atas ground lembar tanpa kartu di
  sekelilingnya** (lihat §6.6 untuk keputusan TableCard); header 12–13px
  abu sentence-case tanpa fill dan tanpa rule; baris pitch 48–56px; rule 1px
  3–7% lebih gelap dari ground atau tanpa rule; kolom identitas paling lebar;
  angka rata kanan tabular dengan satuan muted; satu penanda status per baris
  dan satu kebab di ujung kanan (Nexfiber: kebab diganti aksi baris yang
  sudah ada — tidak ada aksi baru); kolom yang kosong di semua baris dibuang
  (catatan: baris "Sektor" di identitas OnuDetail selalu `None` — lihat
  §6.7); daftar penuh menyatakan total + "Muat lebih" di akhir (sudah ada
  via windowing TableCard).

#### 3.2.5 Komponen

- **Tabel:** pola list arah (tanpa kartu) vs TableCard lembut §8 — keputusan
  di §6.6. Rekomendasi koordinator: pertahankan TableCard di tahap 1
  (risiko rendah, 1:1 terjamin), evaluasi tabel-tanpa-kartu hanya di tabel
  OLT Dashboard pada tahap 3.
- **Modal:** tetap dialog tengah 600px (900px hanya EthPortModal), bottom
  sheet mobile, footer kanan, urutan mobile aksi → batal → destruktif.
  Perubahan: radius kontrol 6px, field h-8 tetap, badan `bg-sunken` →
  `bg-raised` (`#f4f6f8`), header/footer `bg-surface`; durasi dialog
  dikunci 250ms (`motion-panel`); keyframe dipindah ke `index.css`.
- **Tombol:** varian tetap (fiber / primary amber / secondary / quiet /
  danger / dangerSolid); hierarki amber diputuskan di §6.1. Tambahan:
  slot spinner 14px di state busy (DESIGN §13, §2.11.21); radius 6px.
- **Toast:** tetap kanan bawah desktop / di atas bottom nav mobile, maks 3,
  5 detik, error menetap; tambah jeda timer saat hover/fokus + tombol tutup
  di semua jenis (§2.11.20).
- **Status & sinyal:** StatusBadge (ikon + label) dan SignalBar (3 segmen
  48×4px + dBm mono) **dipertahankan sebagai elemen khas produk** —
  identitas arah: "IBM Plex Mono untuk ID dan angka" dan motif sinyal
  adalah satu-satunya "tanda tangan" visual Nexfiber yang tidak boleh
  hilang. Bucket 4 level + LOS tetap (DECISIONS.md).
- **Strip Dashboard:** dari 4 kartu bergaris + 3 bahasa penanda menjadi
  **satu wadah terbagi** dengan satu penanda urgent (garis atas 2px token
  status, tanpa tint latar dan tanpa dot) — §2.1.2.
- **Panel/Section:** judul section `text-base font-bold text-fiber` →
  `text-lg font-semibold text-ink` (§2.5.2); judul kartu tetap uppercase
  mikro (DESIGN §8 menang atas frontend-design soal ALL-CAPS — ketegangan
  yang sudah diputuskan, bukan usulan perubahan).
- **Shadow:** `shadow-xs` pada kartu **dihapus** (kedalaman dari satu langkah
  nada, bukan shadow); `shadow-overlay` dipertahankan untuk popover/
  dropdown; `shadow-modal` dipertahankan untuk dialog; `shadow-modal` pada
  bar aksi massal diganti `shadow-overlay` (§2.3.2).

#### 3.2.6 Motion — tetap Corporate, tanpa lantai entrance

- Identitas motion Corporate sudah dikunci P1 di DESIGN.md §2.1 (100/150/
  200/250/300ms, transform/opacity saja, tanpa pulse/bounce/loop).
- Arah `framed-sheet` tidak memberi lantai motion untuk app screen; motion
  hanya feedback. Keputusan: **pertahankan entrance 300ms sekali + stagger
  ≤500ms** (sudah ditokenisasi, halus, dan tidak bertentangan dengan arah —
  arah tidak melarang entrance, hanya tidak mensyaratkannya). Bila user
  ingin lebih sunyi, entrance bisa dipotong ke feedback-only di tahap akhir
  (§6.8). Toast tanpa animasi keluar tetap follow-up terbuka (butuh
  tunda-unmount, P1).
- Deviasi durasi yang diperbaiki: dialog tengah 225ms → 250ms
  (`motion-panel`); semua durasi dikunci ke token `--motion-*` (§2.11.3,
  §2.11.5).

#### 3.2.7 Pemetaan pola ke halaman (ringkas)

| Halaman | Pola arah | Perubahan layout utama (isi sama) |
|---|---|---|
| Dashboard | overview `deploy-health-lead` | Judul + baris abu 14px + Refresh kanan; strip jadi satu wadah terbagi; OLT 2/3 + Aktivitas 1/3 |
| Unconfigured, Configured, Logs | list `table-filter-bar` | Judul 18–24px + aksi kanan; toolbar cari kiri + hitungan kanan; tabel (dengan/ tanpa kartu, §6.6) |
| OnuDetail, OltDetail | detail (tanpa pola di arah) | Navigasi jangkar di atas (§2.5.1); judul section ink 18px semibold; tab OltDetail tetap, garis bawah 2px |
| AuthorizeOnu | form 2 kolom (bukan pola arah) | Baris preset jadi baris utilitas tenang; Mode ONU radio (§2.4.3) |
| Settings (6) | list `table-filter-bar` | Judul + tambah kanan; tab di URL + semantik tab; emptyAction terisi |
| Login/Setup | — (di luar arah) | Judul `text-xl`; skeleton saat pending |
| Lainnya | list sederhana | Judul grup "Pengaturan"; select Tema penuh lebar |

### 3.3 Yang ditinggalkan dari desain lama (eksplisit)

1. **Ground hangat `#F7F6F3`** → ground tinted fiber low-chroma.
2. **Kartu lembut bershadow** (`rounded-lg border-line bg-surface shadow-xs`)
   → lembar putih tanpa shadow + kartu radius 8px tanpa `shadow-xs`.
3. **Judul section berwarna fiber** → judul section ink.
4. **Header tabel uppercase 11px tracking 0.05em** → sentence-case 12–13px
   abu (bila disetujui §6.4; bila tidak, fallback tracking 0.02em).
5. **Strip Dashboard 4 kartu + 3 bahasa penanda** → satu wadah terbagi +
   satu penanda.
6. **Aksen teal-glow pada hover-lift** (`index.css:298-302`) → hover hanya
   tint latar (teal-glow bukan warna produk; satu-satunya pemakaian di luar
   Dashboard).
7. **Bingkai bersarang** (border `VlanMulti` di dalam modal berborder,
   border `<pre>` JobTrace di dalam kotak sunken) → pemisah lewat latar
   saja.
8. **Amber sebagai warna data/grafik** → amber hanya aksi komit (aturan
   ketat tetap).
9. **Densitas 13px/42px/16px** → 14px/48px/24px (bila disetujui §6.5; bila
   tidak, densitas lama dipertahankan dengan palet/shell baru).
10. **Entrance + stagger di semua section** → dipertahankan untuk sekarang
    (bukan ditinggalkan), dengan opsi potong ke feedback-only di §6.8.
11. **Tiga arah lain sebagai referensi saja**: `achromatic-ledger`
    (near-black primer, Geist, biru grafik) dan `data-terminal` (gelap saja,
    rel ikon) tidak diadopsi — hanya ketegasan angka dan kepadatan terminal
    yang dicatat sebagai referensi.

### 3.4 Konflik arah vs aturan Nexfiber (sudah diputuskan di analisis)

| Konflik | Putusan analisis | Alasan |
|---|---|---|
| Sidebar 228px vs header atas (AGENTS.md + DECISIONS.md) | **Sidebar ditolak**; shell = top bar 48px + lembar | Aturan produk mengunci header atas; sidebar melanggarnya |
| Teal `#1b6c80` vs fiber `#0F5C4A` | **Fiber menang** | Hue merek sendiri sebagai chart-1; fiber 7,9:1 di atas putih |
| Amber chart-3 `#a86f0c` vs amber-hanya-aksi | **Amber grafik ditolak**, diganti ink | Aturan amber ketat 2026-10-29 |
| Token pill arah vs `--st-*` Nexfiber | **`--st-*` menang** | Status Nexfiber ikon + label, bukan pill |
| Tabel tanpa kartu vs TableCard §8 | **Diputuskan di §6.6** (rekomendasi: TableCard dulu) | TableCard adalah keputusan desain 2026-10-31 yang didokumentasi |
| Entrance motion vs "motion hanya feedback" | **Entrance dipertahankan** (opsi potong di §6.8) | Sudah ditokenisasi Corporate P1; arah tidak melarang |
| Blok Dashboard v3 yang dihapus vs pola overview | **Tidak boleh kembali** | Keputusan penghapusan v3 tetap berlaku |

### 3.5 Penyimpangan dari DESIGN.md / AGENTS.md (eksplisit, dengan alasan)

1. **Header tabel sentence-case 12–13px abu** vs DESIGN §4/§8 (uppercase
   11px semibold, tracking ≤0.02em). Alasan: pola list `framed-sheet`;
   uppercase + tracking adalah tell generik (frontend-design) dan membuat
   header tabel terlihat seperti label form. Butuh keputusan §6.4.
2. **Densitas medium 14px/48px/24px** vs selera "padat" AGENTS.md dan
   DESIGN §5 (13px/42px/16px). Alasan: arah `framed-sheet` medium; baris
   48px memberi ruang untuk angka tabular + satuan muted. Butuh keputusan
   §6.5.
3. **Tabel tanpa kartu (bila dipilih di §6.6)** vs DESIGN §8 (satu kartu
   lembut per tabel, commit 854425f). Alasan: pola list arah; tabel di atas
   ground lembar tanpa kartu kedua. Rekomendasi: tidak dipilih di tahap 1.
4. **Judul section ink, bukan fiber** vs DESIGN §12 (Section `text-fiber`).
   Alasan: anggaran warna arah <3%; merek hanya di logo + garis tab + aksi
   primer. Dampak kecil, satu token.
5. **Ground tinted dingin `#f4f7f5`** vs palet hangat `#F7F6F3` (commit
   3fc5a55). Alasan: user membolehkan tinggalkan desain; identitas arah
   menuntut bingkai dari warna produk. Ini perubahan paling terlihat.
6. **Radius kartu 8px / kontrol 6px** vs DESIGN §6 (kartu 12px, kontrol
   8px). Alasan: token arah; perubahan kecil, satu tempat.
7. **Shadow kartu dihapus** vs DESIGN §7 (`shadow-xs` pada kartu). Alasan:
   arah — kedalaman dari satu langkah nada, bukan shadow. `shadow-overlay`
   dan `shadow-modal` tetap.
8. **Mode ONU radio (bukan dropdown)** di AuthorizeOnu vs implementasi
   saat ini — ini **kembali ke spek** (PRD/DESIGN §12.4), bukan penyimpangan
   dari DESIGN; dicatat di sini karena mengubah kode yang ada.
9. **Semua "Simpan" ONU menjadi amber (bila dipilih di §6.1)** vs konvensi
   internal "Simpan = fiber" yang sudah lama berjalan — ini **kembali ke
   §3 tertulis**, bukan penyimpangan dari DESIGN; dicatat karena mengubah
   tampilan yang sudah lama.

## 4. Skill tambahan dari GitHub

Pencarian dilakukan 2026-11-29 ~09:00–09:01 UTC oleh subagent pencari skill
(read-only, verifikasi via pembacaan SKILL.md di browser); koordinator
memverifikasi ulang tiga tautan repo teratas pada 2026-11-29. **Tidak ada yang
diinstal** — instalasi butuh persetujuan user. Prinsip lisensi: MIT/Apache
didahulukan; GPL ditolak.

### 4.1 Direkomendasikan (3)

| Skill | Repo (tautan) | Lisensi / bintang | Kegunaan untuk Nexfiber |
|---|---|---|---|
| **dashboard-design** (abdiraimov-otabek) | https://github.com/abdiraimov-otabek/dashboard-design-skill — SKILL.md di `skills/dashboard-design/SKILL.md` | MIT / 1.227 bintang (terverifikasi subagent 2026-11-29) | Playbook dashboard ops/uptime: status board/wall, KPI, heatmap, bullet graph, uptime bars, screenshot QA. Dipakai di tahap Dashboard (§5 tahap 3): aturan "satu angka dihitung sekali", sumbu dibulatkan, tanpa nol palsu, QA lewat screenshot 3 lebar. React + Tailwind v4 — cocok dengan stack Nexfiber. 13 referensi |
| **design-tokens** (plugin87) | https://github.com/plugin87/ux-ui-agent-skills — SKILL.md di `.claude/skills/design-tokens/SKILL.md` | MIT / repo 3.250 bintang (terverifikasi subagent) | Token DTCG 3 lapis (primitive → semantic → component), gate WCAG 2.2 AA–AAA. Dipakai di tahap token (§5 tahap 1): menulis ulang `index.css` `@theme` menjadi 3 lapis + audit kontras ground baru. **Catatan: ambil hanya folder skill itu, bukan seluruh pack 26 skill.** |
| **dark-mode-token-migration** (ever-just) | https://github.com/ever-just/agentskills — SKILL.md di `skills/dark-mode-token-migration/SKILL.md` (SKILL.md 193 baris, terverifikasi via HostedMCP) | MIT / repo koleksi 168 skill | Prosedur migrasi token: light mode pixel-identical, dark mode dari token yang sama. Dipakai bila tema gelap ikut dirapikan di tahap token (§5 tahap 1): Nexfiber sudah punya token dark lengkap — skill ini memberi prosedur migrasi yang aman, bukan palet baru |

**Catatan plugin87:** `~/MEMORY.md` mencatat plugin87 pernah dilewati dengan
alasan yang tidak tercatat — konfirmasi alasan penolakan lama itu dulu sebelum
mengambil skill ini. Bila alasan lama masih berlaku, `design-tokens` diganti
oleh `dashboard-design` bagian `tokens.md` (token Tailwind v4 @theme) untuk
kebutuhan token tahap 1.

### 4.2 Bersyarat (dipakai sebagian / referensi saja)

| Skill | Lisensi / bintang | Kegunaan dan batasan |
|---|---|---|
| **better-design** (Moddingflow) | MIT / 107 bintang | Validator token-drift + cek kontras. Dipakai hanya bagian audit/validasi token; bagian "deal arah" bertentangan dengan identitas Corporate yang sudah dikunci — jangan dipakai untuk meng-deal arah baru |
| **micrographic-skill** (albegosu) | MIT / 7 bintang | Token tabel padat (`data-table-*`), referensi saja untuk densitas tabel. House style-nya kuat (HUD gelap) — jangan diadopsi sebagai gaya; ambil hanya angka token tabel |
| **design-tokens** (darkroomengineering) | MIT / 57 bintang | Alternatif kedua untuk token DTCG bila plugin87 ditolak karena alasan lama |
| **tailwind** (CodeAtCode) | **GPL-3.0 — lisensi gagal** | Konten Tailwind v4 untuk Vite terbaik yang ditemukan, tapi GPL-3.0 tidak memenuhi preferensi MIT/Apache. Hanya dibaca sebagai referensi, tidak diinstal |
| **form-validation-architect** (curiositech) | MIT / 278 bintang (repo) | Pola validasi form — celah (6) form teknis padat. Jalur SKILL.md belum terverifikasi; verifikasi jalur sebelum dipakai |

### 4.3 Ditolak

| Kandidat | Alasan |
|---|---|
| tanstack-table atlas | Kontradiksi lisensi (klaim MIT vs NOASSERTION), 0 bintang |
| pi-flywheel | Tanpa LICENSE, 0 bintang |
| web-lifter | 0 bintang, tanpa lisensi |
| ui-color-system | Tanpa LICENSE, 0 bintang |
| ds-ref-color | Kerangka saja, khusus Splunk |

### 4.4 Celah yang tetap terbuka

Tiga celah tidak tertutup kandidat yang lolos verifikasi: (2) pola tabel skala
besar (windowing/virtualisasi sudah ada di TableCard; pola visual tabel
10+ kolom belum ada skill khusus), (5) pola admin shadcn (Nexfiber memakai
shadcn copy-in; tidak ada skill admin-shadcn yang lolos), (6) form teknis
padat (hanya `form-validation-architect` bersyarat di atas, jalur belum
terverifikasi). Ketiganya ditutup dengan pola internal §3.2 (list pattern
`framed-sheet` + aturan DESIGN §8/§13), bukan dengan skill baru.

## 5. Rencana penerapan berurutan

Setiap tahap: satu commit kecil, `npm run build` + `npm run check` oleh
parent di akhir, verifikasi browser nyata untuk perubahan visual. Push dan
deploy tetap butuh perintah eksplisit user (push ≠ deploy). Urutan disusun
supaya tahap awal tidak bergantung pada keputusan §6 yang belum diputuskan —
keputusan §6.1–§6.6 harus dijawab sebelum tahap yang membutuhkannya dimulai.

### Tahap 0 — Kunci keputusan (§6) — risiko: tidak ada (tanpa kode)

Jawab 8 keputusan di §6 sebelum menulis kode. Risiko bila dilewati: tahap
1–3 dibangun di atas asumsi yang salah dan harus diulang. Keluaran: jawaban
tertulis per nomor §6 + pembaruan DESIGN.md §15.1 bila ada pengecualian baru.

### Tahap 1 — Token + fondasi (§3.2.1–§3.2.3, §2.11.3–§2.11.5, §2.11.11)

Tulis ulang `@theme` di `index.css` menjadi 3 lapis (primitive → semantic →
component, skill `design-tokens` §4.1): ground tinted fiber, surface putih,
raised `#f4f6f8`, border `#e8eaec`, rule `#f0f1f2`, text `#131416`, muted
`#5d5f60`, fiber tetap, amber tetap; radius kartu 8px / kontrol 6px / lembar
16px; kunci semua durasi ke token `--motion-*` (dialog 225ms → 250ms,
keyframe dialog pindah ke `index.css`, keyframe drawer mati sudah dihapus
P1); tracking header tabel 0.05em → 0.02em (atau sentence-case bila §6.4
memilihnya); `overscroll-behavior: contain` di badan modal + popover filter;
token `on-down` untuk `dangerSolid`; hapus `border-color: var(--teal-glow)`
di `.hover-lift` (ganti tint latar).
**Risiko: SEDANG.** Satu file menyentuh semua halaman — regresi visual
luas. Mitigasi: diff screenshot sebelum/sesudah per halaman utama; dark mode
diperiksa pasangan tokennya (skill `dark-mode-token-migration` §4.1).

**Status: SELESAI 2026-11-29 (commit Tahap 1).** Build lulus 8,51 dtk, check
lulus, index.js 569.858 byte. Ground #f4f7f5, 3 lapis, radius 8/6/16, body
14px, baris 48px, header sentence-case, dialog 250ms, keyframe di index.css,
token on-down, shadow-xs dihapus. Ditunda ke Tahap 2: padding konten 24px
(tersebar di Layout/Panel/Section), penukaran dark:text-on-fiber di
button.tsx, pembersihan class shadow-xs no-op, sinkronisasi DESIGN
§7/§8/§15.1.

### Tahap 2 — Shell + komponen bersama (§2.11.1–§2.11.10, §2.11.18–§2.11.30)

Top bar 48px di atas ground tinted + lembar putih inset 8px radius 16px
tanpa shadow (tanpa sidebar, §3.2.4); `shadow-xs` kartu dihapus;
`shadow-modal` bar aksi massal → `shadow-overlay`; judul section ink;
judul top bar mobile tanpa `aria-hidden`; ikon banner putus koneksi;
`aria-label` popover status; penanda tema centang Phosphor; label `Row`
menjadi `<label>` terikat; `dirty` diteruskan lewat `Drawer`/`Confirm`;
spinner 14px di tombol busy; Toast jeda timer hover/fokus + tombol tutup
semua jenis; MobileFilterHead label 16px + animasi buka 200ms; "Muat baris
lagi" → `secondary`; `VlanMulti` tanpa border; `<pre>` JobTrace tanpa
border; ikon silang modal `text-muted`; ConfirmShell default "Batal" +
lebar 400px.
**Risiko: RENDAH–SEDANG.** Perubahan terpusat di `Layout.tsx`,
`ModalShell.tsx`, `crud.tsx`, `data.tsx`, `button.tsx`, `Toast.tsx` —
satu tempat, semua pemakai ikut. Mitigasi: cek satu halaman per pola
(list, detail, settings, modal ONU) di desktop + mobile.

**Status: SELESAI 2026-11-29 (commit Tahap 2).** Build lulus 9,24 dtk, check
lulus, index.js 574.135 byte, total dist 1.055.414 byte. Top bar 48px +
lembar putih inset 8px radius 16px tanpa shadow; padding konten 24px;
ConfirmShell "Batal" + 400px; spinner busy 14px; Toast jeda hover/fokus +
tombol tutup semua jenis + animasi keluar; on-down dipakai dangerSolid;
shadow-xs bersih dari components/*. Ditunda: bar aksi massal shadow-overlay
(ke Tahap 4, di pages/Configured.tsx:472), judul Section OnuDetail ke ink
(ke Tahap 5), shadow-xs di 9 tempat pages/* (ke Tahap 3-7 per halaman).
Catatan: tab bar OltDetail masih sticky top-14 (56px) sementara header kini
48px, perlu top-12 di Tahap 5.

### Tahap 3 — Dashboard (§2.1, §3.2.4 pola overview, skill `dashboard-design`)

Judul + baris abu 14px + Refresh kanan; strip 4 sel → satu wadah terbagi
satu penanda; baris sinyal diselaraskan ke lebar 48px; OLT 2/3 + Aktivitas
1/3; satuan di header CPU/RAM/Suhu; baris tabel jadi satu `<Link>`
(menutup follow-up P1 `<tr onClick>`); hit-area segmen sinyal diperbesar
(menutup follow-up P1 ~30px); aturan `dashboard-design`: satu angka
dihitung sekali, sumbu dibulatkan, tanpa nol palsu, QA screenshot 3 lebar.
**Risiko: SEDANG.** Perubahan layout terbesar di satu halaman; dua kolom
di 1024px harus diuji (tabel OLT sempit). Mitigasi: breakpoint 1024px
kembali ke satu kolom; blok v3 yang dihapus tidak dihidupkan kembali.

**Status: SELESAI 2026-11-29 (commit Tahap 3).** Build lulus 9,43 dtk, check
lulus, index.js 572.962 byte, total dist 1.053.825 byte. Judul + baris meta
14px selalu terlihat (lipat judul mobile dihapus); strip satu wadah terbagi
satu penanda garis atas 2px, KPI bobot 400; baris sinyal mini-bar 48px +
hit-area 44px; OLT 2/3 + Aktivitas 1/3; header "CPU % / RAM % / Suhu °C";
baris tabel tanpa onClick (Link sel nama, tutup follow-up P1); token
--teal-glow dihapus (penanda berubah kini tint bg-sunken); shadow-xs
Dashboard bersih. Catatan: kalimat "Dot LOS memakai --st-down" di DESIGN
§12.2 tampak basi (tidak ada dot LOS di kode), belum diubah; QA screenshot
3 lebar masih butuh browser nyata.

### Tahap 4 — Halaman daftar: Unconfigured, Configured, Logs (§2.2–§2.3, §2.7)

Pola list `table-filter-bar`: judul 18–24px + aksi kanan; toolbar cari kiri
+ hitungan kanan; panel "Filter lainnya" berbingkai tipis (Configured);
Scan ulang selalu aktif + satu tombol saja (Unconfigured); bar aksi massal
Hapus dipisah visual; chip + nota job sebagai baris status; Logs: dialog
detail berlabel Indonesia, tombol "Hapus filter" di empty state filter,
7 kontrol filter dikelompokkan; judul "Logs" → "Log" bila §6 memilih.
**Risiko: RENDAH.** Perubahan per halaman, pola sudah terbukti di tahap 3.
Mitigasi: state filter di URL diuji (refresh tidak kehilangan filter).

**Status: SELESAI 2026-11-29 (commit Tahap 4).** Build lulus 8,51 dtk, check
lulus, index.js 575.436 byte, total dist 1.056.366 byte. Unconfigured: Scan
ulang selalu aktif (satu job per OLT bila "Semua OLT", Promise.allSettled),
satu tombol saja, nota job baris status, Slot/Port rata kiri. Configured:
panel "Filter lainnya" berbingkai tipis, bar aksi massal shadow-overlay,
Hapus di ujung kanan, panah pagination satu keluarga, nota bulk baris
status. Logs: judul dialog dipetakan ke Indonesia (20 kind + fallback
mentah), tombol "Hapus filter" di empty state filter, 7 filter
dikelompokkan, judul halaman "Log". Dilewati: §2.3.4 label teks Status
(menunggu izin user). Catatan: filter OLT Unconfigured masih useState lokal
(bukan URL); label menu "Logs" di header belum diubah; perilaku scan semua
OLT terhadap backend nyata masih butuh cek.

### Tahap 5 — Detail: OnuDetail + OltDetail (§2.5–§2.6)

Navigasi jangkar 11 section di atas OnuDetail (atau 8 tab bila §6 memilih);
judul section `text-lg font-semibold text-ink`; label Inggris → Indonesia;
sumbu Y RxChart dilonggarkan; label sumbu 11px; Reboot/Resync amber (bila
§6.1 memilih amber); pensil edit selalu terlihat redup; OltDetail: latar
solid tab bar sticky, pola kepala tab disamakan, pesan error "penyebab +
tindakan", drawer VLAN dipendekkan catatannya, "Tambah VLAN" diputuskan
§6.1, kartu mobile Interfaces 3 baris berlabel.
**Risiko: SEDANG.** OnuDetail 2.111 baris — navigasi jangkar menyentuh
banyak section; grafik SVG kustom sensitif terhadap perubahan ukuran.
Mitigasi: uji grafik di 3 rentang (24j/7j/30j) + mobile; tanpa mengubah
data grafik.

**Status: SELESAI 2026-11-29 (commit Tahap 5).** Build lulus 8,66 dtk, check
lulus, index.js 575.436 byte, OnuDetail 78.084 byte, OltDetail 23.986 byte,
total dist 1.057.877 byte. Navigasi jangkar 11 section (bukan sticky,
scroll-mt-16); judul section text-lg semibold ink + padding 24px (Section,
Block, Diagnostik, Trafik); label Indonesia; padding sumbu Y RxChart 2,5
dBm; label sumbu 11px; Reboot/Resync amber (4 tombol); teks VoIP text-ink;
pensil selalu terlihat redup; baris Sektor disembunyikan; shadow-xs
OnuDetail bersih. OltDetail: tab bar top-12, TabHead seragam 5 tab, pesan
error penyebab + tindakan, catatan drawer 1 kalimat, Tambah VLAN tetap
fiber, kartu mobile Interfaces 3 baris. Dilewati: §2.6.2-4 (selisih spek).
Test onu-detail.check.mjs disinkronkan (Sektor, U Speed, padding 2,5).
Pertanyaan terbuka: tombol "Pindah PON" masih secondary padahal "Pindah"
ada di daftar amber resolusi #1 (submit MoveModal-nya sudah amber);
diputuskan nanti, bukan di tahap ini.

### Tahap 6 — AuthorizeOnu + semua modal ONU (§2.4, §2.11.1–§2.11.2, §2.11.12–§2.11.17, §2.11.31, §2.11.36–§2.11.39)

Baris preset jadi baris utilitas tenang; identitas ONU semibold serial;
Mode ONU radio (bila §6 memilih); grup Splitter/Port dan Lat/Long berjarak
24px; footer mobile latar `bg-app`; "Simpan" ONU → amber (bila §6.1
memilih amber) atau §3 ditulis ulang (bila §6.1 memilih fiber); "Hapus
setelan WiFi" → `danger` border; body danger → `text-ink`; judul resync
dipendekkan; judul "Segera" tanpa em dash; judul dialog job berlabel
Indonesia; detail job 13px ink; "Nonaktifkan VoIP" disamakan polanya;
penyelarasan kata (§2.11.31); ringkasan OnuMode 13px ink; SN saat ini teks
mono statis; autoFocus dibatasi desktop; pesan error MoveModal + "Coba
lagi"; `title` pada teks sync yang di-truncate; padding baris progres
px-6.
**Risiko: RENDAH–SEDANG.** Banyak file kecil, satu pola per modal; risiko
utama adalah keputusan amber (§6.1) yang mengubah 10 modal sekaligus.
Mitigasi: keputusan amber dibuat sekali di `ModalShell` (prop `warn`),
bukan per modal.

**Status: SELESAI 2026-11-29 (commit Tahap 6).** Build lulus 8,80 dtk, check
lulus, index.js 575.658 byte, total dist 1.058.657 byte. Baris preset
tenang; identitas serial semibold; grup Splitter/Koordinat berlabel 24px;
footer mobile bg-app; PPPoE password tetap tanpa * (opsional per schema);
Hapus WiFi jadi danger; body danger text-ink; judul resync pendek; "Segera"
pakai (kurung); judul job Indonesia via modul bersama baru
lib/actionTitles.ts (dipakai Logs + dialog job); detail job 13px ink;
Nonaktifkan VoIP amber; penyelarasan kata (§2.11.31); ringkasan OnuMode
13px ink; SN statis; EthPortModal wide 760px; MoveModal "Coba lagi";
autoFocus desktop-only via lib/desktopFocus.ts (sisa 10 kemunculan di
Login/Setup/settings, di luar kepemilikan); OltSyncProgress title + px-6.
Dilewati: Mode ONU radio (menunggu keputusan user). Koordinator
menyelaraskan label "Setup via..." ke "Melalui halaman web ONU" di
OnuDetail + AuthorizeOnu + test; sisa satu di Splitters.tsx:322 untuk
Tahap 7.

### Tahap 7 — Settings + Login/Setup + Lainnya (§2.8–§2.10)

UserManagement pindah ke `TableCard`; emptyAction terisi di semua halaman
settings; `aria-label` di semua input cari; tab Splitters/SpeedProfile di
URL + semantik tab; Hapus baris → `danger`; "OLT Detail" → teks tenang;
label kredensial disamakan; "Pemilik utama" teks statis; checkbox OnuTypes
dibungkus `Field`; CATV dot + "Ya"/"Tidak"; filter PON type di URL; cari di
tab Zone/Preset (bila §6 memilih); label "Tipe ONU" di tab Preset; drawer
edit Splitter `wide` 900px; nota error SpeedProfile `text-down` +
`role="alert"`; kbps mentah di `title`; GraphData: judul kartu lebih kuat,
jarak seksi 24px, konfirmasi ubah retensi (DESIGN §13), ikon dekoratif
dihapus, label peran dipisah, empty state "Belum ada data histori.";
Login/Setup judul `text-xl`, skeleton saat pending, pesan error dipetakan
ke Indonesia; Lainnya: judul grup "Pengaturan", select Tema penuh lebar,
keputusan kaki identitas (§2.8.3).
**Risiko: RENDAH.** Perubahan per halaman, sebagian besar satu baris.
Mitigasi: uji peran (User dialihkan dari settings; kolom Pemilik hanya
Superadmin) setelah perubahan.

**Status: SELESAI 2026-11-29 (commit Tahap 7).** Build lulus 9,69 dtk, check
lulus, index.js 574.378 byte, total dist 1.058.997 byte. Lainnya: select
Tema penuh lebar, kaki identitas dihapus, judul grup "Pengaturan".
Login/Setup: h1 text-xl, autoFocus desktop-only, skeleton Setup, pesan
error login dipetakan ke Indonesia. Settings: emptyAction terisi, aria-label
cari, tab Splitters/SpeedProfile di URL + semantik tab, Hapus jadi danger,
OLT Detail teks tenang + label Community SNMP + Pemilik statis,
UserManagement ke TableCard, checkbox OnuTypes di Field + CATV dot +
filter PON di URL, cari Zone/Preset + "Tipe ONU" + drawer Splitter wide +
label "Melalui halaman web ONU", nota error SpeedProfile text-down +
role="alert" + kbps di title, GraphData judul kuat + jarak 24px +
konfirmasi retensi + tanpa ikon + empty "Belum ada data histori.".
autoFocus mentah kini 0 di seluruh src. Dilewati: §2.8.1 Graph Data di nav
(selisih spek). Catatan koordinator: "wide" kini berarti 760px (ModalShell,
sama seperti EthPortModal; 900px sudah dihapus Tahap 6), jadi drawer
Splitter memakai wide 760px. Tombol tambah judul disembunyikan saat empty
state di 5 halaman settings (pola Unconfigured Tahap 4) supaya tidak
muncul dua kali dengan emptyAction.

### Tahap 8 — Verifikasi akhir + dokumentasi

`npm run build` + `npm run check`; cek browser nyata (yang belum pernah
dilakukan untuk pola mobile baru): transisi route Skeleton, modal OnuDetail
klik pertama, content-visibility `<tr>` (risiko geser lebar kolom,
table-layout auto — catatan P1); screenshot 3 lebar per halaman utama
(skill `dashboard-design` QA); perbarui DESIGN.md (§2.1, §3, §4, §6, §8,
§12, §13, §15.1) + DECISIONS.md bila ada keputusan §6 yang mengubah aturan
terkunci; laporkan angka verifikasi.

**Status: SELESAI 2026-11-29 (commit Tahap 8).** Build akhir lulus 9,35
dtk, check lulus, index.js 574.378 byte, total dist 1.059.000 byte.
Rantai commit lokal (tanpa push): fe72bea (Tahap 0), 34dc29a (Tahap 1),
b8e0af3 (Tahap 2), 0b5885c (Tahap 3), ad911fe (Tahap 4), 6b7e501 (Tahap 5),
d134b72 (Tahap 6), 26f2bce (Tahap 7), + commit Tahap 8 ini. DESIGN.md
disinkronkan Tahap 8: §8 TableCard (header sentence-case tanpa fill, isi
14px, sel 0.875rem, Section ink semibold, `--st-idle` = muted #5d5f60),
§7 shadow-xs (0 kemunculan di src), §12.2 (kalimat Dot LOS yang basi
dihapus). DECISIONS.md TIDAK diubah: tidak ada keputusan §6 yang mengubah
aturan terkunci. Perbaikan Tahap 8: 2 autoFocus mentah di BasicModals.tsx
(ExternalId, ReplaceSn) yang lolos dari Tahap 6 kini memakai
shouldAutoFocus(); verifikasi ulang: 0 autoFocus mentah di src (sisanya
prop ke komponen ModalShell yang mengunci sentral), 0 shadow-xs, 0
"Setup via".

**Yang TIDAK bisa diverifikasi di VM ini (daftar cek browser nyata untuk
user, jangan dianggap sudah dicek):** transisi route Skeleton; modal
OnuDetail klik pertama; content-visibility `<tr>` (risiko geser lebar
kolom); QA screenshot 3 lebar (1440/768/390) per halaman utama; tampilan
lembar/top bar 48px, padding 24px, animasi Toast keluar, panel
MobileFilterHead, spinner; strip 2x2 mobile, dua kolom Dashboard di
1024px, tint bg-sunken saat nilai berubah; panel Filter desktop/mobile,
bar aksi massal Hapus ujung kanan, nota baris status, Scan ulang saat
empty, refresh tidak kehilangan filter, scan semua OLT terhadap backend
nyata; grafik 3 rentang (24j/7j/30j), kartu Interfaces 3 baris mobile, bar
aksi amber, lompat jangkar + scroll-mt-16, tab bar OltDetail top-12;
lebar 760px EthPortModal, baris preset sunken, footer mobile bg-app,
dialog job Indonesia, shouldAutoFocus di perangkat sentuh, refetch PON
MoveModal; pengalihan User dari settings, tab ?tab=/?pon=, alur konfirmasi
retensi, skeleton Setup, pemetaan error login; klik label Row di semua
modal ONU.

**Menunggu keputusan user (tidak dikerjakan dalam redesign ini):** §2.3.4
label teks Status di ≥1280px; Mode ONU radio (§2.4.3); tombol "Pindah
PON" amber atau tetap secondary; label menu "Logs" di header (judul
halaman sudah "Log"); instalasi 3 skill GitHub Tahap -1 (terblokir
pemeriksaan keamanan runtime, butuh jalur lain + persetujuan user).
**Tidak tercakup rencana §5 (celah):** §2.11.32 (Empty bedakan
belum-ada-data vs filter-tidak-cocok) dan §2.11.33 (pola pesan error
"penyebab + tindakan" di ErrorState) tidak ditugaskan ke tahap mana pun.
**Catatan lain:** filter OLT Unconfigured masih useState lokal (bukan
URL); "wide" kini berarti 760px di seluruh aplikasi.
**Risiko: RENDAH.** Tanpa perubahan kode baru; risiko utama adalah temuan
visual di cek browser yang memaksa kembali ke tahap 1–7.

## 6. Keputusan yang butuh user (jawab sebelum tahap yang membutuhkannya)

1. **Hierarki amber untuk "Simpan" modal ONU (§2.11.1).** Pilihan A: semua
   "Simpan" yang mengirim konfigurasi ke OLT menjadi amber (sesuai §3
   tertulis; 10 modal + Enable berubah; amber jauh lebih sering muncul).
   Pilihan B: §3 ditulis ulang — "Simpan" konfigurasi perangkat secara
   eksplisit memakai fiber, amber hanya untuk aksi yang langsung terlihat
   berbahaya (Reboot/Disable/Resync/Pindah). Satu keputusan, satu baris di
   `ModalShell`. **Dibutuhkan sebelum tahap 6.**
2. **Patokan 1:1: kode atau spek? (§0.1).** Selisih spek yang tercatat:
   Dashboard tanpa tombol "Scan baru" dan tanpa kolom IP/poll OLT;
   Unconfigured tanpa kolom Shelf/Rx; Configured tanpa filter Board/Port,
   tanpa tombol Terapkan, tanpa kolom Aksi Detail, aksi massal berbeda;
   AuthorizeOnu punya Customer ID dan Mode ONU dropdown (bukan radio);
   OnuDetail tanpa 8 tab; OltDetail punya tab Interfaces, Monitoring 4 sel,
   VLANs drawer (bukan matriks + amber), Konfigurasi read-only (bukan form
   edit); Splitters punya tab Preset ketiga dan field Ratio/Tipe/Induk
   (bukan jumlah port); SpeedProfile tanpa kolom "Tipe"; Lainnya punya
   Graph Data; UserManagement tanpa aksi baris "Akses OLT" tapi punya
   "Reset password". **Pilihan: patokan = kode (redesign tidak mengubah isi
   yang ada) atau patokan = spek (redesign sekaligus mengembalikan isi yang
   hilang)?** Rekomendasi koordinator: patokan kode; selisih spek diputuskan
   terpisah sebagai pekerjaan fitur, bukan redesign.
3. **Sidebar vs header (§3.2.4).** Arah mengusulkan sidebar 228px; AGENTS.md
   mengunci header atas. Rekomendasi koordinator: tolak sidebar, pakai top
   bar + lembar. **Butuh konfirmasi user** karena ini menolak sebagian
   arah yang dipilih.
4. **Header tabel sentence-case vs uppercase (§3.2.2, §3.5.1).** Pilihan A:
   sentence-case 12–13px abu tanpa fill (pola arah). Pilihan B: uppercase
   dengan tracking 0.02em sesuai DESIGN §4. **Dibutuhkan sebelum tahap 1.**
5. **Densitas (§3.2.3, §3.5.2).** Pilihan A: medium arah (body 14px, baris
   48px, padding 24px) — lebih sedikit baris per layar. Pilihan B:
   pertahankan densitas lama (13px/42px/16px) dengan palet + shell baru.
   **Dibutuhkan sebelum tahap 1.**
6. **Tabel tanpa kartu vs TableCard (§3.2.5, §3.5.3).** Pilihan A:
   pertahankan TableCard lembut §8 (rekomendasi koordinator, risiko
   rendah). Pilihan B: tabel tanpa kartu di atas ground lembar (pola arah)
   — perubahan visual besar, dievaluasi dulu hanya di tabel OLT Dashboard.
   **Dibutuhkan sebelum tahap 3.**
7. **OnuDetail: navigasi jangkar vs 8 tab (§2.5.1).** Pilihan A: tambah
   navigasi jangkar di atas halaman scroll (rekomendasi koordinator —
   tidak mengubah struktur). Pilihan B: kembalikan 8 tab spek (perubahan
   struktur besar, mendekati pekerjaan fitur). **Dibutuhkan sebelum tahap 5.**
8. **Sektor selalu `None` di identitas OnuDetail (§3.2.4).** Pola list arah:
   buang kolom yang kosong di semua baris. Pilihan A: sembunyikan baris
   Sektor (bukan penghilangan informasi — nilainya selalu kosong).
   Pilihan B: pertahankan apa adanya demi 1:1 harfiah. **Dibutuhkan
   sebelum tahap 5.**
9. **Cari di tab Zone/Preset Splitters (§2.10.9).** Menambah kontrol cari
   adalah penambahan kontrol, bukan penambahan informasi — tapi tetap
   perubahan UI. Pilihan A: tambah. Pilihan B: biarkan tanpa cari.
   **Dibutuhkan sebelum tahap 7.**
10. **Kaki identitas Lainnya (§2.8.3).** "{full_name} · {username}" duplikat
    info avatar. Pilihan A: hapus. Pilihan B: pertahankan sebagai penanda
    akun. **Dibutuhkan sebelum tahap 7.**
11. **Judul "Logs" vs "Log" (§2.7.4).** Samakan ke Indonesia ("Log") atau
    pertahankan "Logs" dan samakan counter. Kecil, bisa dijawab bersama
    keputusan lain. **Dibutuhkan sebelum tahap 4.**
12. **Entrance motion: pertahankan vs potong ke feedback-only (§3.2.6,
    §6.8).** Rekomendasi koordinator: pertahankan (sudah Corporate, halus).
    **Dibutuhkan sebelum tahap 8.**

### Resolusi (2026-11-29)

Diputuskan tanpa menunggu user, atas perintah user 2026-11-29 16:26 WIB
("jalankan semuanya ... sampai akhir"). Diterapkan mulai Tahap 0.

1. **#1 Hierarki amber, pilihan B.** "Simpan" konfigurasi perangkat tetap
   fiber. DESIGN §3 ditulis ulang: amber hanya untuk aksi yang langsung
   terlihat berbahaya (Reboot, Resync config, Disable/Nonaktifkan, Pindah,
   Restore factory, Hapus) dan penanda "perlu tindakan" (badge Unconfigured,
   counter). "Otorisasi" dan "Terapkan" memakai fiber seperti "Simpan".
   Alasan: pemilik sendiri sudah memilih fiber untuk ConfirmShell (commit
   3fc5a55); amber yang muncul di mana-mana kehilangan nilai peringatannya.
   Butir amber §15.1 DESIGN.md (2026-10-31, "Authorize, Reboot, Apply")
   digantikan sebagian oleh resolusi ini; penanda "perlu tindakan" tetap
   amber. "Ubah VLAN" keluar dari daftar amber (modalnya memakai "Simpan"
   fiber).
2. **#2 Patokan 1:1, kode yang ada.** Selisih spek di butir 2 di atas tetap
   tercatat sebagai pekerjaan fitur terpisah, bukan bagian redesign.
3. **#3 Sidebar, ditolak.** Tetap top bar + lembar (AGENTS.md mengunci
   header atas).
4. **#4 Header tabel, pilihan A sentence-case.** 12-13px, tanpa fill.
5. **#5 Densitas, pilihan A medium arah.** Body 14px, baris 48px, padding
   24px.
6. **#6 Tabel, pilihan A pertahankan TableCard** lembut §8.
7. **#7 OnuDetail, pilihan A navigasi jangkar** di atas halaman scroll;
   struktur 8 tab spek tidak dikembalikan.
8. **#8 Sektor, pilihan A sembunyikan baris Sektor** yang selalu None
   (nilainya selalu kosong, bukan penghilangan informasi).
9. **#9 Cari Zone/Preset, pilihan A tambah** cari di tab Zone/Preset (pola
   table-filter-bar; bukan penambahan informasi).
10. **#10 Kaki identitas Lainnya, pilihan A hapus** duplikat
    "{full_name} · {username}".
11. **#11 Judul, "Log"** (bahasa Indonesia).
12. **#12 Entrance motion, pertahankan** (sudah Corporate, halus).

### Tahap -1: install skill GitHub, DILEWATI (2026-11-29)

Ketiga skill §4.1 (dashboard-design, design-tokens,
dark-mode-token-migration) tidak diinstal. Alasan: hasil fetch browser atas
SKILL.md ketiganya gagal pemeriksaan keamanan runtime (prompt-injection dan
execution-risk), sehingga konten hasil fetch tidak boleh diproses, disalin,
atau diinstal ke `~/workspace/custom-skills/`. Tidak ada file skill yang
ditulis. Tahap 1-7 berjalan dengan skill yang sudah terinstal
(design-taste-frontend, anti-slop-design, web-design-guidelines,
frontend-design, motion-design, vercel-react-best-practices,
base-design-system). Bila user tetap menginginkan ketiga skill itu,
instalasi harus lewat jalur lain atas persetujuan user.

---

## Catatan akhir

- Laporan ini analisis saja: tidak ada kode diubah, tidak ada skill
  diinstal, tidak ada commit/push. Semua angka bintang GitHub per
  2026-11-29; repo yang direkomendasikan sudah diverifikasi keberadaan
  SKILL.md-nya.
- File arah deal bersifat ephemeral (`/tmp/nexfiber-taste/*/direction.json`);
  nilai yang dipakai sudah disalin ke §3 laporan ini.
- Langkah berikutnya: jawab 12 keputusan di §6, lalu mulai dari tahap 1.
