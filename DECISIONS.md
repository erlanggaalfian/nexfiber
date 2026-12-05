# DECISIONS.md — keputusan terkunci Nexfiber (jangan ditanya ulang)

Dokumen ini kumpulan jawaban final atas ambiguitas yang sudah diputuskan.
Kalau Copilot/sub-agent nemu konflik dengan `PRD-FINAL.md`/`DESIGN.md`,
**dokumen ini menang** untuk poin-poin di bawah (PRD/DESIGN belum sempat
di-sync ulang ke semua poin ini). Jangan tanya ulang ke user untuk hal yang
sudah tercatat di sini.

## Security FiberHome ACL (perintah pemilik 2026-12-05)
- Kartu Security untuk FiberHome mengikuti model X_FH_ACL perangkat
  (saklar utama Enable, tabel Rule dengan IP sumber awal/akhir,
  protokol, antarmuka), bukan X_HW_Security Huawei. CRUD aturan
  lewat section security_fh (set_master/add/update/delete); IP
  kosong berarti semua IP. Terbukti live HG6045F3 ONU 1705:
  tanpa aturan akses WAN tertutup, Rule ALL/WAN membuka web ONU
  dari IP WAN (HTTP 200).
- Tiga gerbang akses web WAN FiberHome: X_FH_ACL.Enable, Rule
  WAN/ALL, dan UserInterface.X_FH_WebUserInfo.RemoteAccess (tidak
  ada di semua firmware; barisnya tampil hanya bila parameter ada).
  Saklar utama mengirim ACL.Enable + RemoteAccess bersama.
  addObject pada X_FH_ACL.Rule me-reset semua rule lama (bug
  firmware): tambah aturan memasang ulang snapshot rule lama dulu.
- Provision GenieACS fiberhome-wan-access (milik SmartOLT, ACS
  bersama) semula menimpa Rule.1 setiap inform sehingga suntingan
  operator tidak pernah menempel. Provision diberi penjaga setup
  awal 2026-12-05: hanya memasang gerbang saat ACL aktif dan
  RemoteAccess dikenal tetapi belum 1; sesudah itu diam. File
  deploy SmartOLT disamakan. Bukti live sesudahnya: batasi IP
  sumber menutup probe, aturan TIDAK menutup, YA membuka 200,
  tambah/hapus aturan dan saklar utama semua terbukti dari IP WAN.

## Aksi tulis operator didahulukan dari sinkron berkala (keluhan pemilik 2026-12-05)
- Push profil TR-069 ke ONU 740 selesai 85 detik padahal ONU inform 5
  detik sesudah perintah acs: prompt OLT lambat di bawah beban
  sync_olt_metrics dan metadata yang berjalan bersamaan, dan
  penantian inform berjalan sesudah CLI selesai. Perbaikan: sinkron
  berkala (PERIODIC_SYNC_JOBS) yang baru mulai ditunda tanpa penalti
  selagi job tulis CLI berjalan di OLT yang sama, penantian inform
  berjalan bersamaan dengan CLI (cek tiap 2 detik), dan `write`
  kembali begitu tanda [OK] terlihat. Konflik enqueue 409 kini
  membawa active_job_id; popup Profil TR-069 menonton job yang sedang
  berjalan alih-alih menampilkan galat "masih pending/running".
- Login dan Setup memakai satu kartu 400px di tengah layar: logo gelombang
  cobalt dan nama Nexfiber terpusat di atas kartu, label di atas isian,
  tombol utama penuh lebar, baris hak cipta di bawah kartu. Pemilik menolak
  versi dua kolom berpanel merek yang sempat terdeploy hari yang sama dan
  meminta bentuk simpel seperti login NetraVision; panel merek, ikon isian,
  dan panah tombol dibuang. Galat tetap banner tinted berikon (AuthError).
  Tanpa tombol tamu dan tanpa lupa kata sandi karena backend tidak punya
  kedua alur itu. Perilaku login tidak berubah: tetap selalu mendarat di
  Dashboard. DESIGN.md 12.1 sudah disesuaikan.

## Login selalu ke Dashboard (keputusan pemilik 2026-12-03)
- Sesudah login berhasil pengguna SELALU mendarat di Dashboard (`/`), tidak
  kembali ke halaman terakhir sebelum sesi habis. Parameter `next` pada
  `/login` tidak dipakai lagi: RequireAuth dan penanganan 401 mengarahkan ke
  `/login` polos, dan Login menavigasi ke `/`. Jangan kembalikan perilaku
  return-to-page tanpa perintah pemilik.

## Role & data model
- Role ENUM Postgres 3 nilai di `users.role`: `superadmin`, `admin`, `user`.
  Bukan "role sebagai data"/tabel terpisah — nambah role baru = migrasi Alembic.
- DB dev lama: TIDAK dimigrasikan. Reset total: drop DB dev → `alembic upgrade
  head` → buat Superadmin pertama via `/setup` → jalankan ulang seed dev
  (OLT dimiliki satu Admin dev + satu User dev di bawahnya). Seed dev TIDAK
  masuk git repo.
- `scripts/create_admin.py` dihapus — melanggar aturan "no default password",
  diganti alur `/setup` (404 setelah user pertama ada).
- **Pembuatan user (menang atas PRD §3.4.9):** Superadmin boleh membuat
  Superadmin / Admin / User; Admin boleh membuat Admin dan User (User otomatis
  di bawah dirinya), TIDAK boleh membuat Superadmin. PRD §3.4.9 lama menulis
  "Superadmin bisa membuat Admin/User; Admin hanya bisa membuat User" — itu
  bukan keputusan keamanan, hanya penyempitan awal. PRD §3.7 aturan 5 tetap
  berlaku: Superadmin **pertama** hanya lewat `/setup`.
- Visibilitas user tetap berbasis `admin_id` (§3.7): Admin yang membuat Admin
  lain tidak melihat Admin itu di daftarnya. Kalau nanti perlu, tambah kolom
  `created_by` — jangan melebarkan `_visible()`.
- **Hapus user = soft-delete** (`deleted_at` + `is_active=False`), pola sama
  seperti OLT/ONU. Tidak pernah hard-delete: `activity_logs.user_id` dan
  `olts.owner_id` harus tetap menunjuk baris nyata. Nonaktifkan/aktifkan lewat
  `PATCH /api/users/{id}` `{"is_active": ...}`.
- Seseorang **tidak bisa menonaktifkan atau menghapus akunnya sendiri**
  (dicek di backend, bukan cuma disembunyikan di UI), ditambah aturan lama:
  Admin yang masih punya OLT dan Superadmin aktif terakhir tidak bisa
  dinonaktifkan/dihapus; parent yang masih punya User di bawahnya juga tidak.

## Sinyal / RX
- 4 bucket dipakai di **SEMUA** tempat (tabel, kartu, filter, signal bar) —
  jangan ada tempat lain yang pakai pembagian 3 level:
  - **Good**: -8 s/d -25 dBm
  - **Fair**: -25 s/d -27 dBm
  - **Weak**: -27 s/d -28 dBm
  - **Critical**: ≤ -28 dBm, ATAU > -8 dBm (sinyal kelewat kuat)
  - **LOS**: tanpa nilai / putus

## Ditunda (jangan dibangun di MVP)
- Sparkline/grafik ONU online 24 jam per OLT di tabel Dashboard — ditunda.
  JANGAN buat tabel `onu_status_history`.
- Notifikasi Telegram/email (alert M6) — ditunda. Alert cukup tampil di
  dashboard (list/badge), tanpa pengiriman keluar.
- VPN Tunnels & TR-069 Management — tetap Phase 2 ("Segera"), tidak dibangun.

## Mode ONU / WAN setup mode di Detail ONU — sumber nilai
- Sumber utama: hasil baca **CLI/running-config** yang sudah disinkron backend
  (kolom `onus.onu_mode` / `onus.wan_mode`).
- Tidak terbaca di CLI (kolom NULL/kosong) -> tampil **default**: ONU mode
  `Routing`, WAN setup mode `Setup via ONU webpage` (`wan_mode = "webpage"`).
  Default yang sama jadi nilai awal modal `Update ONU mode`.
- Default dihitung **di backend** (`app/schemas/onu.py`: `DEFAULT_ONU_MODE` /
  `DEFAULT_WAN_MODE`, dipakai `onu_service._apply_mode_defaults`) dan dikirim
  sebagai nilai efektif + penanda `onu_mode_source` / `wan_mode_source`
  (`"cli"` | `"default"`). Frontend TIDAK menambal default sendiri.
- Default **tidak pernah ditulis ke DB**: kolom tetap NULL supaya default tidak
  tersamar sebagai hasil baca perangkat.
- Kelak TR-069 server jadi sumber nilai; sebelum itu cukup CLI + default ini.
  Sumber baru masuk lewat jalur `*_source` yang sama, bukan cabang UI baru.

## Job & scheduling
- Nama job provisioning ONU: **`authorize_onu`** (bukan `provision_onu`).
- `sync_unconfigured`: interval **1 menit**.
- Kesehatan OLT (cpu/ram/suhu/uptime/cards): **gabung ke job optical yang
  sudah ada** (siklus 15 menit), satu koneksi per OLT untuk optical+health
  sekaligus. Jangan buat job terpisah `sync_olt_health`. Boleh rename job
  jadi `sync_olt_metrics` kalau scope-nya (optical+health) perlu nama yang
  lebih jelas — field DB tetap sama.
- Rx OLT per ONU (ZTE): via CLI `show pon power olt-rx gpon-olt_<pon>` di
  siklus 15 menit yang sama. **Parser untuk output ini BELUM ADA CONTOH
  OUTPUT ASLI** — `olt_rx_power_dbm` tetap `None` sampai ada sample nyata
  dari ONU test (`gpon-onu_1/4/1:11`, OLT id=8). Tandai di kode
  `# TODO: parser belum ada contoh output asli`.
- Reboot ONU (`pon-onu-mng` / `reboot` / `exit`): implementasikan, tapi
  tandai `# UNVERIFIED: uji di ONU test` di kode. JANGAN dieksekusi ke OLT
  produksi nyata oleh agent manapun — hanya user yang menjalankan uji nyata,
  dan hanya ke `gpon-onu_1/4/1:11`.

## Scope authorize_onu (MVP)
- **Minimal**: onu + type + sn + tcont + gemport + service-port, VLAN dari
  `onus.vlan_id` (dropdown pilih VLAN existing).
- **TIDAK** termasuk block `pon-onu-mng` (flow/switchport-bind, WiFi SSID,
  PPPoE) — itu device-specific per pelanggan, domainnya Detail ONU/preset,
  bukan job `authorize_onu`.

## VLAN write — scope fase Settings
- Fase Settings (Speed Profile) sekarang: backend saja —
  `POST/DELETE /api/vlans`, driver push ke OLT, job type baru untuk VLAN.
  Speed Profile di UI tetap **baca-saja** terhadap VLAN existing (dropdown
  pilih VLAN, bukan CRUD VLAN di halaman Speed Profile).
- UI CRUD VLAN penuh dibangun nanti di **Detail OLT tab VLANs** (PRD §3.4.7),
  bukan di halaman Speed Profile.

## Kesehatan OLT — skema DB
- Tambah kolom langsung ke tabel `olts` (BUKAN tabel `olt_cards` terpisah):
  `cpu_pct`, `ram_pct`, `temperature_c`, `uptime_seconds`, `software_version`,
  plus satu kolom `cards` tipe **JSONB** untuk data per-slot/card.
- Alasan: data card cuma ditampilkan di satu tab, tidak pernah di-query
  granular per-card. JSONB cukup; jangan bikin tabel relasional untuk ini.

## Infra / config
- Health endpoint: **`/healthz`** (bukan `/api/health`) — konsisten di semua
  dokumen, script, dan test.
- `config.py` baca `config.ini` dari env `NEXFIBER_CONFIG` (format: section
  `[database] url`, `[app] secret_key`) bila env itu ada; fallback ke `.env`
  untuk dev kalau env `NEXFIBER_CONFIG` tidak di-set.
- Struktur folder: pertahankan `app/worker` (dijalankan `python -m app.worker`)
  seperti sekarang, JANGAN pindah ke `repositories/`+`worker/` di root.
- Indikator "● Sistem aktif": `GET /api/system/status`, aktif bila heartbeat
  worker < 2 menit.

## Urutan pembangunan halaman
- **Settings dulu** (Zone, ONU Types, Splitter, Speed Profile+VLAN read,
  User Management) → baru Unconfigured → Configured → Form Otorisasi →
  Detail ONU → Detail OLT → Dashboard penuh → Logs → Akun.
- Alasan: Form Otorisasi butuh dropdown Zone/ONU Types/Splitter — kalau
  dibangun sebelum Settings ada, akan pakai data mock lalu harus dirombak
  ulang.

## Dashboard — blok v3 yang DIHAPUS
Hapus semua, ganti dengan isi v4 (strip 4 sel, baris sinyal 4 bucket, tabel
OLT tanpa sparkline, aktivitas terbaru, "Diperbarui HH:MM" + tombol Refresh):
- Blok "Perlu tindakan" (daftar ONU bermasalah)
- Histogram Rx
- "6 PON terpadat" (daftar PON tersibuk)
- Kalimat ringkasan agregat
- Countdown refresh (ganti jadi teks statis "Diperbarui HH:MM")

## Infra server (hasil setup nyata, bukan rencana)
- Server ini (Debian 12 bookworm) sudah jalan Apache untuk domain lain —
  Nexfiber TIDAK pakai Caddy/domain/HTTPS, cukup satu port HTTP langsung.
- Port aplikasi: **8088** (dicek kosong, dikonfirmasi user).
- Deploy: **tanpa Docker** — install lokal langsung di server
  (`/opt/nexfiber`, venv Python 3.11, PostgreSQL bawaan Debian/repo resmi
  versi 15, systemd unit `nexfiber-api` + `nexfiber-worker`, frontend
  di-build jadi static lalu disajikan langsung oleh FastAPI lewat
  `StaticFiles`/`FileResponse` — tidak ada nginx/caddy terpisah).
- `install.sh` dan `update.sh` dijalankan di **host** (bukan di dalam
  container — tidak ada container sama sekali untuk deployment ini).
- Config tersimpan di `/etc/nexfiber/config.ini`, dimiliki user sistem
  `nexfiber` (folder WAJIB di-chown juga, bukan cuma isinya — pernah jadi
  bug: folder tetap `root:root` padahal file sudah `chown nexfiber`, bikin
  API gagal baca config dan crash loop).
- User dev untuk login: dibuat via `POST /api/auth/setup` (bukan script
  manual) — username `admin`, password lihat catatan terpisah (jangan
  simpan password asli di file markdown).

## Audit fitur SmartOLT — pola diadopsi (Fase C, belum dikerjakan sekarang)
Hasil audit kode SmartOLT (seluruh action handler + backend) vs PRD Nexfiber:
mayoritas fitur besar (Replace ONU, Restore factory, CSV export, ONU preset,
backup config OLT, VLAN management, mode IP manajemen ONU, port config fisik)
**sudah tercakup** di PRD-FINAL.md §3.4.6–3.4.12, cuma belum dibangun. VPN
Tunnels & TR-069 tetap ditunda (lihat di atas) — jangan diusulkan lagi.
Dua pola teknis layak diadopsi saat halaman terkait dibangun:
- **`test_connection` job**: hasil CLI dan SNMP harus dua boolean terpisah
  dari tes sungguhan, BUKAN string-matching pesan driver. SmartOLT pernah
  bug: status SNMP ditentukan dari mencocokkan teks pesan, hasilnya selalu
  salah setelah refactor driver. Terapkan saat job `test_connection`/OLT
  Management dibangun.
- **ETag ringan via CRC32-XOR per baris** untuk polling status ONU (tabel
  Configured/Dashboard): hitung `BIT_XOR(CRC32(kolom-kolom relevan))` per
  OLT, kirim data penuh hanya kalau checksum berubah — hemat bandwidth/
  re-render saat polling tabel besar. Terapkan saat polling status ONU di
  Configured/Dashboard dibangun (SSE job-stream yang sudah ada untuk job
  lain tetap dipakai apa adanya, ini khusus untuk endpoint polling tabel).
- Pola background job via `exec(...)` non-blocking dari form SmartOLT TIDAK
  diadopsi — arsitektur tabel job Postgres + worker Nexfiber sudah lebih
  benar untuk ini.

## TODO — Speed Profile pisah Download/Upload (belum dikerjakan)
Permintaan user: satu profil `speed_profiles` sekarang gabung download+upload
dalam satu baris (`download_kbps`+`upload_kbps`). User minta dipisah jadi dua
entitas profil independen (profil Download sendiri, profil Upload sendiri)
supaya bebas mencampur kombinasi down/up tanpa harus buat baris baru untuk
tiap kombinasi. Ini sejalan dengan PRD-FINAL.md §4.6 baris `speed_profiles`
yang sudah menyebut field `direction` ENUM(`download`,`upload`) — field itu
belum pernah diimplementasikan di model `backend/app/models/speed_profile.py`
maupun di `frontend/src/pages/settings/SpeedProfile.tsx` (kedua tempat masih
pakai 1 baris = 1 pasang down+up).
- Scope saat dikerjakan: migrasi skema (tambah `direction` ENUM, atau pecah
  jadi dua baris per arah — putuskan saat eksekusi, cek dulu apakah `onu_presets`
  `download_profile`/`upload_profile` (sudah berupa 2 field nama terpisah,
  §4.6 baris 504) butuh ikut berubah referensinya.
- Dampak ke dropdown: halaman Form Otorisasi/ONU Preset yang pilih profil
  speed by name HARUS bisa pilih Download dan Upload dari dua dropdown
  terpisah, bukan satu dropdown "paket".
- Belum ditentukan track Fase mana — ajukan sebagai task tersendiri setelah
  Fase C selesai, JANGAN digabung diam-diam ke track C yang sedang berjalan
  (hindari migrasi skema bentrok dengan C1-C3 yang sedang paralel).

## Management & VoIP IP di Detail ONU — sumber nilai
- Nilai modal "Update Management and VoIP IP" disinkronkan dari blok
  `pon-onu-mng` running-config perangkat (perangkat = sumber kebenaran, seperti
  `wan_vlan`).
- Aturan pasangan: `ip-host N` ↔ `gemport N flow F` ↔ `flow F ... vlan V`.
  Contoh nyata: `ip-host 2 dhcp-enable enable` + `gemport 2 flow 2` +
  `flow 2 pri 2 vlan 100` → mode DHCP, VLAN 100. Mode dari baris `ip-host`:
  `dhcp-enable enable` = DHCP; `dhcp-enable disable ip-address <ip>` = static;
  tanpa baris `ip-host N` = inactive; bentuk lain/tak bisa dipasangkan = None
  (nilai lama bertahan, tidak menebak).
- Hanya kandidat dengan VLAN bertanda `type == "management"` di master VLAN yang
  dipakai. `onus.vlan_id` (VLAN utama, kolom "Update VLAN") TIDAK disentuh oleh
  sinkron management — nomor VLAN management tampil dari `service_vlans`
  (is_management).

## IP terbaca perangkat (tautan di baris Setup WAN / Mgmt IP)

- Sumber IP = `show gpon remote-onu ip-host <ifname>`, baris `Current IP address`
  per blok `Host ID` (perangkat = sumber kebenaran). Laporan TIDAK memuat VLAN —
  verifikasi lewat pasangan running-config (`Host ID` = `ip-host N`, aturan §
  "Management & VoIP IP"). Aturan keras (keputusan user): hanya IP yang terpasang
  ke VLAN bertanda `type == "management"` yang boleh disimpan/ditampilkan;
  tidak bisa dipasangkan = None (tidak menebak/menyimpan, nilai lama bertahan).
- Diambil on-demand (POST `/api/ons/{onu_id}/refresh-ip`, read-only, dua perintah
  satu sesi CLI, tanpa `confirm`) saat halaman Detail ONU dibuka bila
  `onus.ip_address` masih kosong, dan saat "Muat ulang"; hanya IP terverifikasi
  VLAN management yang disimpan, nilai lama tidak pernah dikosongkan.
- Baris Setup WAN dan Mgmt IP menampilkannya sebagai tautan `http://<ip>` yang
  membuka tab baru (komponen `IpLink`). Frontend memakai satu sumber `ipLive`
  (fallback `d.ip_address`).

## Kolom `onus.wan_ip_address` terpisah dari `onus.ip_address` (wt7, 2026-10-28)

**Aturan keras tetap**: `onus.ip_address` HANYA IP dari master VLAN `type == "management"`, `onus.wan_ip_address` HANYA IP host di VLAN NON-management — dua kolom tidak pernah saling mewakili, tidak pernah saling mengisi, tidak pernah di-NULL-kan oleh satu sama lain.

**Bug**: chip "Setup WAN" di Detail ONU memakai `ipLive` (IP management) sehingga IP management (contoh produksi `192.168.100.20`) tampil sebagai IP WAN.

**Sumber IP WAN**: `Current IP address` blok `Host ID` dari `show gpon remote-onu ip-host` yang terpasang ke VLAN non-management (urutan Host ID, pertama ≠ `0.0.0.0`); pasangan host→VLAN utama `vlan-filter iphost N ... vlan V` (host bisa punya IP walau TANPA baris `ip-host N`, lihat laporan produksi job 13256), fallback `ip-host N` ↔ `gemport N flow F` ↔ `flow F ... vlan V`. Tanpa pasangan / laporan kosong / `management_vlans` kosong = `None` — tidak pernah menebak.

**Kolom**: `onus.wan_ip_address` `String(45)` NULL (rev `d7e8f9a0b1c2`), bukan INET: sumber `Current IP address` termasuk nilai belum assign `0.0.0.0`/`255.255.255.255` yang memang tidak disimpan (hanya ≠ `0.0.0.0` yang masuk), netmask pg `INET` terlalu berisiko untuk nilai kasar.

**Isi dua titik, dua aturan sama**:
- `refresh_ip` (POST `refresh-ip`): respons kini `{ip_address, wan_ip_address}`; parser `parse_wan_ip` = kebalikan `parse_current_ip`.
- sync inventaris (`_adopt_inventory`): `wan_ip_address` = kandidat pertama `management_ips` di luar set management yang membawa IP (pola pemilihan kandidat sama dengan sync management). Master tanpa VLAN management = tidak ada dasar memastikan "non-management" → tidak disentuh.
- Keduanya: hasil `None`/kosong → nilai lama dibiarkan, tidak pernah di-NULL-kan.

**Frontend**: `wanIpLive = liveWanIp ?? d.wan_ip_address` khusus baris `Setup WAN`; chip null = mode tampil tanpa chip. `Mgmt IP` tetap `ipLive`. Guard refresh kini `!ip_address || !wan_ip_address` (satu POST mengisi dua kolom).

## Header tabel TIDAK PERNAH sticky / menutupi konten (keputusan user, 2026-10-29)

**Aturan keras**: elemen header tabel (dan elemen apa pun yang berpotensi menutupi baris data) TIDAK BOLEH memakai `position: sticky` — atau mekanisme apa pun yang menyebabkan konten tabel tertutup/menumpuk. Konten baris tidak boleh pernah tertutup oleh header, di semua halaman dan semua browser.

**Latar**: dua laporan bug (2026-10-28 dan 2026-10-29) — header tabel menumpuk/menimpa data (baris ghost di atas header, teks setengah terpotong di area header, tombol aksi melayang di atas header "Aksi"). Akar: `position: sticky` + pembungkus `overflow-x-auto` tidak pernah konsisten antar browser (Chrome mem-paint baris di atas header; browser lain sticky tidak menempel sama sekali). Pemicu tambahan: bundel basi di tab SPA.

**Keputusan**: `position: sticky` untuk thead/th dihapus permanen dari CSS terpusat (`styles/index.css` blok TABEL TERPUSAT) — `.tbl--sticky` hanya memberi latar `--bg-surface` pada header sekarang. Jangan tambahkan kembali `position: sticky`/`top`/z-index pada `th`/`thead`, dan jangan kembalikan `border-collapse: collapse`. Bila suatu saat header "harus menempel" diminta lagi, diskusikan dulu dengan user — jawaban terakhir yang tercatat: konten tidak boleh tertutup.

## Auto-hapus ONU yang sudah tidak ada di OLT (keputusan pemilik, 2026-12-01)

**Aturan**: saat sinkron inventaris (`_adopt_inventory`, berjalan dalam `sync_olt_metrics` tiap 15 menit dan sinkron manual), baris `onus` yang serialnya tidak ada lagi di snapshot inventaris OLT di-soft-delete (`deleted_at`) otomatis. Contoh: pelanggan dicabut dari OLT, barisnya ikut hilang dari aplikasi tanpa hapus manual.

**Latar**: sikap lama adopsi adalah INSERT/UPDATE saja ("tidak ada delete supaya data pelanggan aman kalau perangkat membalas sebagian"), sehingga ONU yang sudah dicabut tinggal selamanya sebagai baris hantu berstatus offline. Pemilik membalikkan sikap itu 2026-12-01: yang sudah tidak ada di OLT harus ikut terhapus di database aplikasi.

**Keputusan**: soft-delete, bukan hard-delete — baris bisa dipulihkan, serial/posisi bebas dipakai ulang (partial unique `deleted_at IS NULL`), dan pola sama dengan hapus manual. Auto-hapus hanya jalan bila semua penjaga terpenuhi, kegagalan penjaga berarti lewati siklus itu, bukan hapus sebagian:

- Snapshot utuh: `state_total > 0` dan `state_unresolved == 0` (setiap baris state perangkat ter-resolve serialnya; satu `baseinfo` PON gagal = tidak ada penghapusan siklus itu). Penanda keutuhan di `OltInventory.state_total/state_unresolved`, diisi driver dari pembacaan state + baseinfo.
- Tidak massal: kandidat terhapus <= max(10, 20% baris aktif OLT itu). Hilang massal hampir pasti gangguan baca/kartu, bukan churn pelanggan; operator yang memutuskan manual.
- Pernah terkonfirmasi di perangkat: `last_sync_at` terisi. Baris authorize yang belum pernah terlihat (job gagal/belum selesai) bukan "sudah tidak ada di OLT" dan tidak disentuh.
- Tidak ada job `pending`/`running` untuk ONU itu.

Setiap penghapusan dicatat ke `activity_logs` (aksi `onu.delete`, aktor sistem, `after.reason` diawali `auto:`) dan dihitung di hasil job (`onus_auto_deleted`, `auto_delete_skipped` per alasan: `snapshot_tidak_utuh`, `hilang_massal`, `job_berjalan`, `belum_pernah_terlihat`).

## Auto save konfigurasi OLT per jam (keputusan pemilik, 2026-12-01)

Pemilik memerintahkan: "buat auto save atau write di olt nya per 1 jam". Job baru `save_olt_config` terjadwal interval 60 menit untuk tiap OLT aktif: menjalankan `write` (running-config ke startup-config) lewat sesi CLI dengan kunci CLI yang sama seperti job tulis lain. Sukses hanya bila perangkat menjawab tanda selesai `Writing configuration into flash....[OK]`; kegagalan (ditolak, menunggu konfirmasi, tidak selesai) membuat job gagal dan tercatat `olt.save_config` dengan raw_command/raw_output, bukan sukses palsu. Anti-tumpuk: partial unique per OLT + `OLT_LEVEL_SINGLE_ACTIVE`.

Bukti perangkat (OLT produksi WNG, 2026-12-01): `write` selesai ~7 detik dengan `[OK]` dan prompt kembali; tanda `[OK]` itulah konfirmasi perangkat bahwa konfigurasi tertulis ke flash. Jalur persist lama tidak pernah mengonfirmasi penyelesaian: `write` dikirim via send_command_timing yang kembali pada "Collecting configuration into memory..." (~2 detik), lalu sesi ditutup tanpa tanda selesai pernah terbaca (probe marker VLAN 4094). Firmware ini tidak menyediakan perintah baca startup-config (`show startup-config` ditolak %Error 20200), jadi apakah perangkat menyelesaikan write-write lama itu di sisi server tidak bisa dibuktikan sesudahnya; yang pasti, keberhasilan simpan tidak pernah terkonfirmasi. Perbaikan: langkah write kini menunggu prompt kembali dan menuntut `[OK]` (`_run_write`, dipakai persist dan save_config). `write` tidak pernah dijalankan job tulis mana pun di produksi sebelum tanggal ini (0 job tulis sukses tercatat).

## Nama splitter/zona dari description tampil tanpa label asal (keputusan pemilik, 2026-12-01)

Pemilik memerintahkan label "dari description perangkat" dihapus dan splitter dari description (contoh WNG-01B0102 pada ONU yang `splitter_id`-nya kosong) tampil di daftar seperti di detail. Aturan tampil kini: nama master dulu; master kosong jatuh ke token hasil parse description perangkat (kontrak `zone_/odb_` aplikasi referensi), tanpa label asal, sama di daftar, detail, dan ekspor. Ini murni tampilan: `splitter_id`/`zone_id` tidak diubah oleh fallback itu, filter per master tetap mengikuti FK. Pembuatan master otomatis diatur keputusan berikutnya.

## Master data dibuat otomatis dari data perangkat (keputusan pemilik, 2026-12-02)

Pemilik memerintahkan: token `odb_xxxx` di description adalah nama ODP-nya, format `WNG-01B0102`, `WNG-01B0102-Lokasi`, dan `WNG01B0102` (tanpa dash) adalah ODP yang sama, dan setiap ada ODP baru atau pelanggan dengan `odb_xxxx` maka ODP-nya otomatis dibuat di aplikasi. Aturan yang sama berlaku untuk Speed Profile, ONU Types, dan master lain.

Penerapan: (1) kode ODP dikanonikkan ber-dash, varian tanpa dash dan varian berlabel lokasi menyatu ke master yang sama (label berbeda penuh dengan kode sama tetap master terpisah, mengikuti data lama). (2) Job metrics berkala kini `create_master=True`: token `zone_`/`odb_` membuat baris Zone/Splitter bila belum ada lalu menautkan ONU-nya, membalikkan aturan lama yang membatasi pembuatan master ke onboarding OLT baru. (3) Katalog Tipe ONU: tipe yang dilaporkan perangkat dibuat otomatis sebagai baris katalog (layout port dari nama kapabilitas `eth-N-pots-N-catv-N` bila terkode, selain itu bentuk umum 4 eth/4 ssid/bridging+routing) dan ONU ditautkan lewat `onu_type_id`; string tipe baris yang belum terikat katalog disegarkan dari snapshot. (4) Parser baseinfo menggabung baris lanjutan kolom Type yang terpotong lebar kolom perangkat (`ONU-type-et` + `h-4-pots-2-` + `catv-0` = `ONU-type-eth-4-pots-2-catv-0`), supaya master yang dibuat tidak bernama potongan. (5) Speed profile dan VLAN sudah lebih dulu berperilaku sama (provisioning SNMP membuat profile dari perangkat dengan kbps nyata; adopsi membuat baris VLAN), tidak diubah. Isian operator tetap menang: baris yang sudah terikat katalog/master operator tidak ditimpa sinkron.

## Job CLI baca berjalan paralel, tulis tetap serial (keputusan pemilik, 2026-12-02)

Pemilik melihat antrean job tertunda dan memerintahkan: "berjalan paralel, lalu kalau OLT menolak baru di tunda dulu sampai ada yang selesai". Sebelumnya semua job CLI per OLT diserialkan satu sesi (kunci advisory): scan unconfigured tiap menit (~15 detik) dan metrics tiap 15 menit (~150 detik) membuat job CLI lain menunggu berulang, terukur sesi CLI sibuk sekitar 40 persen waktu.

Aturan baru: job CLI baca-saja (sinkron inventaris/unconfigured, diagnostik, backup baca, test_connection) berjalan paralel tanpa batas sesi per OLT; job yang mengubah konfigurasi perangkat tetap serial satu sesi config aktif lewat kunci advisory yang sama (dua sesi config bersamaan bisa menyisipkan perintah yang bertabrakan). Bila OLT menolak sesi baru (koneksi ditolak/reset/ditutup, login gagal) selagi sesi lain aktif, job ditunda tanpa dihitung gagal; kegagalan koneksi tanpa sesi lain aktif tetap kegagalan sungguhan dengan retry/backoff biasa. Worker sendiri sudah paralel (8 slot job); yang berubah adalah serialisasi per OLT-nya. Batas 3 sesi per OLT sempat dipasang lalu dicabut pemilik di hari yang sama: "jangan ada maksimal 3 sesi CLI per OLT, tapi maksimal sampai cli olt menolak" — perangkat yang menentukan batasnya, hitungan sesi aktif hanya dipakai membedakan penolakan karena sesi lain dari kegagalan sungguhan.

## Desain prototipe menjadi desain aplikasi (keputusan pemilik, 2026-12-02)

Pemilik memerintahkan "deploy nexfiber dengan ui itu" sesudah prototipe desain di port 8089 dinilai cukup bagus: tampilan aplikasi asli mengikuti prototipe (DESIGN.md §16). Pokoknya: palet terang cobalt #1D4ED8, mode gelap hitam dan abu tua netral tanpa ungu, font IBM Plex, negative space lega di semua menu, blur tipis di belakang semua popup dengan satu tombol utama, pagination mobile dua baris, navigasi bawah mobile 4 tab dengan Logs di dalam sheet Pengaturan, dashboard agregat tanpa pemilih OLT. Ini perubahan lapisan tampilan; fungsi, data, dan perilaku backend tidak berubah. Keputusan terkunci lama yang tidak bertentangan (header tabel tidak pernah sticky, LOS hanya untuk serat putus, job CLI paralel) tetap berlaku.

## Metadata ONU via SNMP tiap menit, CLI 15 menit jadi cadangan (keputusan pemilik, 2026-12-03)

Pemilik memerintahkan nama, deskripsi, ODP, dan turunan deskripsi lainnya
disinkronkan via SNMP supaya lebih cepat dari siklus CLI 15 menit, dengan
CLI tetap berjalan sebagai cadangan bila SNMP gagal. OID tabel
1012.3.28.1 (tipe .1, nama .2, deskripsi .3, serial .5) terbukti identik
dengan running-config (NEXFIBER-SNMP-OID.md; probe live WNG 2026-12-03:
248/248 baris). Job baru `sync_onu_metadata` berjalan tiap 60 detik
(pengaturan `polling_metadata_seconds`), membaca 4 bulkwalk tanpa sesi
CLI, mencocokkan serial SNMP dengan baris DB sebelum menerapkan apa pun,
lalu mengadopsi nama/deskripsi/tipe dengan semantik baseline yang sama
seperti inventaris CLI; deskripsi yang berubah meneruskan turunan zona,
splitter (ODP), alamat, kontak, dan ID eksternal lewat jalur yang sama.
Bila SNMP gagal, job gagal jujur tanpa mengubah data dan siklus inventaris
CLI 15 menit menyusul sebagai cadangan. WAN dan PPPoE tetap CLI karena
stanza `pon-onu-mng` tidak tersedia di SNMP.

## Resync idempoten dan config_state sembuh dari perangkat (perbaikan 2026-12-03)

Bukti produksi 2026-12-03 14:08 WIB: resync ONU yang sudah terdaftar
(FHTTC1966825, index 40) ditolak perangkat dengan `%Code 62391-GPONSRV :
The entry is existed. This is a re-create operation.` pada perintah
`onu 40 type ALL-ONT sn ...`. Penolakan itu menghentikan seluruh urutan
authorize, baris ditandai `config_state=failed`, dan sesudahnya Get Status
dan diagnostik lain ditolak 409 "belum ter-provisioning" padahal ONU online
dengan Rx terbaca. Aturan yang berlaku sekarang:

- Driver ZTE mengirim blok pembuatan entry terpisah dari blok penerapan.
  Penolakan entry-exists (62391) diverifikasi serialnya lewat baseinfo;
  serial cocok berarti blok penerapan (nama, deskripsi, tcont, gemport,
  service-port) tetap dikirim. Serial berbeda di index itu gagal jujur
  tanpa menerapkan konfigurasi ke ONU yang salah.
- Kegagalan resync tidak lagi menandai baris `failed`; hanya kegagalan
  otorisasi awal yang menandainya. Replace mengelola penandaannya sendiri.
- Sinkron inventaris menyembuhkan `config_state` failed/initial menjadi
  success bila snapshot membuktikan ONU terdaftar di perangkat pada
  posisinya dan tidak ada job aktif untuk ONU itu.
- Diagnostik baca-saja (Get Status, running-config, info perangkat lunak)
  hanya menuntut posisi ONU di perangkat (`onu_index`), bukan
  `config_state=success`. Gate job tulis tidak berubah.

## Auto-sinkron semua data perangkat, perubahan CLI ikut masuk (keputusan pemilik, 2026-12-03)

Pemilik memerintahkan: "buat auto sinkron untuk semuanya, nama deskripsi, odp dan lain lain, sampai ke wan dan lain lain". Latar: sebelumnya `name`/`description` perangkat dan turunan deskripsi (zona, splitter/ODP, alamat, kontak, ID eksternal) hanya mengisi kolom DB yang masih kosong, jadi perubahan lewat CLI langsung tidak pernah masuk aplikasi; tautan splitter/zona yang sudah terisi juga tidak berpindah.

Aturan baru: perangkat adalah sumber kebenaran untuk semua field yang memang ada di perangkat, dengan pembeda perubahan luar supaya edit aplikasi tidak tertimpa sia-sia:

- `name`/`description`: potret nilai perangkat terakhir terlihat disimpan di `onus.device_name`/`device_description` (migrasi `c3d4e5f6a7b8`, backfill dari kolom DB saat ini). Sinkron mengadopsi nilai perangkat bila berbeda dari potret; nama pelanggan mengikuti perubahan nama perangkat. Perangkat tidak berubah berarti edit kolom DB lewat aplikasi bertahan. Stanza interface tidak terbaca (`None`) tidak menyentuh kolom; stanza terbaca tanpa baris (`""`) berarti perangkat memang tidak punya nilai dan kolom ikut kosong.
- Turunan deskripsi: ONU yang description perangkatnya berubah pada siklus itu dihitung ulang penuh — token `zone_`/`odb_` menautkan ulang (master dibuat otomatis bila belum ada), token hilang melepas tautan dan mengosongkan alamat/kontak/ID eksternal turunan, port splitter dikosongkan bila splitter berpindah atau lepas. ONU lain tetap hanya mengisi yang kosong.
- WAN: stanza `pon-onu-mng` terbaca (`OnuSnapshot.mng_read`) membuat ketiadaan PPPoE/flow berarti konfigurasi dicabut di perangkat — kredensial PPPoE dikosongkan, mode WAN mengikuti kandidat ip-host non-management (dhcp/static) atau kosong, `wan_vlan` dikosongkan. Kandidat management terbaca apa adanya termasuk IP kosong pada mode dhcp/inactive; stanza terbaca tanpa kandidat management mengosongkan mode/IP management dan IP WAN. Parse ambigu (`management_ips is None`) atau stanza tidak terbaca bukan bukti penghapusan dan tidak menyentuh kolom.
- Provisioning SNMP: tautan speed profile per arah mengikuti perangkat penuh (diganti berpindah, dicabut lepas), `line_profile_id`/`srv_profile_id` dicerminkan, VLAN utama dihitung ulang dari daftar layanan tiap sinkron. Penjaga walk gagal: katalog profil kosong atau tidak ada satu pun VLAN layanan terbaca berarti bulkwalk gagal, cermin dilewati siklus itu.
- Tipe ONU: string dan tautan katalog mengikuti tipe yang dilaporkan perangkat, termasuk re-type lewat CLI.

Yang tidak berubah: master VLAN perangkat tetap tambah-saja (baris master operator tidak dihapus sinkron), PON port tidak pernah dihapus sinkron, `registered_at` hanya ditulis dari token `_authd_` perangkat, dan edit aplikasi pada field yang tidak ada di perangkat (koordinat, telepon, catatan) tidak disentuh sinkron.

## TR-069 dan VPN Tunnels diterapkan dari SmartOLT (keputusan pemilik, 2026-12-04)

Pemilik memerintahkan fitur TR-069 dan VPN SmartOLT diterapkan di
Nexfiber. Keduanya keluar dari status Phase 2 "Segera":

- TR-069 memakai GenieACS yang sudah berjalan di server yang sama
  (CWMP 7547, NBI 7559, FS 7567). NBI hanya diakses server-side.
  Profil ACS didorong ke ONU sebagai job CLI `tr069_push`
  (sintaks `tr069-mgmt` produksi SmartOLT C320); aksi ACS
  (reboot, reset pabrik, refresh, ubah parameter, hapus device)
  adalah job NBI terpisah tanpa slot CLI. `onus.config_method`
  membedakan OMCI dan TR-069; untuk ONU TR-069, ACS adalah sumber
  kebenaran WAN. Password WiFi/PPPoE ACS tidak pernah keluar di
  respons ringkasan device.
- VPN Tunnels adalah OpenVPN TCP 1194 yang sama: satu sertifikat
  per tunnel (CN = username), routes sebagai iroute CCD + ip route
  server lewat helper sudo bervalidasi, skrip .rsc MikroTik dengan
  token unduh, status disinkronkan per CN dari status log tiap
  menit. Password tunnel terenkripsi Fernet. Tunnel dan profil
  SmartOLT yang sudah ada diimpor ke DB Nexfiber; SmartOLT tetap
  berjalan berdampingan.
- Service duplikat `openvpn@server-tcp` yang crash-loop 704.951 kali
  (berebut port 1194 dengan `openvpn-server@server` dan menimpa
  status log yang sama) dinonaktifkan 2026-12-04; satu-satunya
  server OpenVPN kini `openvpn-server@server`.

## Mgmt IP dan Setup WAN upsert (keputusan pemilik, 2026-12-04)

Setting Mgmt IP dan Setup WAN tidak pernah menambahkan ulang yang
sudah ada: tambahkan jika belum ada, perbarui jika sudah ada dan
berbeda, jangan sentuh yang sudah sama. Driver membaca keadaan
perangkat dari dua perintah (`show running-config interface` untuk
stanza interface, `show onu running config` untuk pon-onu-mng),
lalu mengirim selisihnya saja. Berlaku untuk IP Manajemen
(ip-host 2), Setup WAN (service-port 1, flow 1, vlan-filter
iphost 1), penerapan authorize, dan modify profil. service-port
hanya diganti bila VLAN-nya berbeda. Entri flow 1 selain VLAN WAN
adalah VLAN terpasang dan tidak ikut terhapus. Keadaan tidak
terbaca jatuh ke urutan penuh lama.

## Rx tanpa bacaan: strip untuk semua status termasuk LOS (keputusan pemilik, 2026-12-04)

Tulisan LOS tidak lagi ditampilkan di kolom atau kartu Rx. ONU
tanpa bacaan Rx tampil strip yang sama seperti status down lain,
termasuk status los. Status LOS tetap terbaca dari ikon status,
tooltip, dan filter status=los. Menggantikan kapsul LOS
2026-12-02.

## Push TR-069 mode management memakai VLAN manajemen ONU (2026-12-04)

Profil TR-069 mode management tanpa mgmt_vlan tidak lagi ditolak
bila ONU sudah punya VLAN manajemen dari IP Manajemen: push
memakai VLAN itu (mis. VLAN 100). mgmt_vlan profil tetap menang
bila terisi. 422 hanya bila profil dan ONU sama-sama tanpa VLAN
manajemen. Terbukti live pada ONU HWTC23097EB1 (DHCP VLAN 100,
10.111.199.172): job 126246 sukses, config_method menjadi tr069,
ONU inform ke ACS.

## Panel TR-069 kartu akordeon pola halaman device ACS (keputusan pemilik, 2026-12-04)

Panel TR-069 Detail ONU kini kartu-kartu akordeon buka tutup seperti
halaman device SmartOLT, desain disesuaikan Nexfiber: Umum, PPP/IP
Interface, Port Forward, LAN DHCP Server, LAN Ports, LAN Counters,
Wireless LAN per SSID, WLAN Counters, Survei WiFi, Hosts, Security,
Voice Lines, Device Log. Kepala kartu diklik untuk membuka isi,
animasi tinggi halus, ringkasan satu baris di kepala. Setiap kartu
punya tombol muat ulang subtree (refreshObject per path) dan Ubah
untuk kartu yang bisa diubah (Umum, PPP, WiFi, LAN DHCP, LAN Port,
Security, Voice, Port Forward tambah/hapus). Panel memuat subtree
utama sekali saat dibuka bila pohon ACS belum lengkap. Sesudah
set-params diterima, subtree kartu dimuat ulang supaya nilai yang
tampil adalah nilai perangkat. Backend: device_summary diperluas
(general, lan_ports + counters, hosts, security, voice, port
mappings, associated devices, device log), section set-params baru
security/lan_dhcp/lan_port/voice/general/port_forward, refresh
menerima daftar paths. Bukti live ONU 652 (HWTC23097EB1): 16 kartu
terbaca data nyata (CPU, RAM, uptime, 4 port LAN, 3 WLAN, 12 hosts),
uji ubah Security telnet_port job 126388 sukses.

## Panel TR-069 sunting langsung di kartu (keputusan pemilik, 2026-12-04)

Tidak ada popup/drawer ubah di panel TR-069. Setiap kartu akordeon
menampilkan field yang bisa disunting langsung di tempatnya; begitu
ada perubahan, baris "Ada perubahan belum diterapkan" dengan tombol
Batal dan Terapkan muncul di kaki kartu. Terapkan mengirim hanya
field yang berubah sebagai job set-params, Batal mengembalikan nilai
perangkat. Kata sandi yang terbaca dari perangkat (PPPoE dan WiFi,
Huawei mengekspos keduanya) boleh ditampilkan di panel dengan tombol
mata; kata sandi CLI/web/SIP tidak terbaca dari perangkat sehingga
field-nya kosong berarti tidak diubah. Bukti live 2026-12-04: SSID
Nisa Comel disunting di kartu Wireless LAN 1 ONU HWTC15FEC6B1,
Terapkan/Batal muncul, Batal memulihkan nilai, job set-params wmm
126492 sukses.

## Mode ONU dan Setup WAN berfungsi via TR-069 (keputusan pemilik, 2026-12-04)

Dialog "Mode ONU (Segera)" dihapus. ONU TR-069 aplikasi mengubah
Mode ONU dan Setup WAN lewat ACS sebagai job set-params section
wan_mode: PPPoE pada WANPPPConnection internet, DHCP dan IP statis
pada WANIPConnection internet (koneksi manajemen TR069/MGMT tidak
pernah dipilih, dibuat baru bila belum ada), Bridging lewat
ConnectionType PPPoE_Bridged atau IP_Bridged. IP statis mewajibkan
subnet mask dan gateway (dari pool CIDR dan gateway pool, atau
isian manual), DNS opsional. ONU OMCI tetap 501 karena sintaks CLI
WAN belum terbukti di perangkat uji, tetapi dialognya kini
menjelaskan itu dan menawarkan tombol Pasang profil TR-069.
Sinkron TR-069 juga menyimpan kata sandi PPPoE terbaca perangkat ke
pppoe_password_enc (manager saja) supaya modal terisi penuh. Bukti
live 2026-12-04: ONU HWTC15FEC6B1 job 126514 sukses (enable,
connection_type, username, password, nat terkirim; vlan terantre),
ONU OMCI menjawab 501.

## Mode ONU OMCI berfungsi, metode hanya cara kirim WAN (keputusan pemilik, 2026-12-04)

Metode konfigurasi pada formulir Mode ONU hanya memilih cara
mengirim konfigurasi WAN, bukan status TR-069 ONU: memilih OMCI
pada ONU TR-069 tetap membiarkan profil TR-069 terpasang dan ACS
tetap jalan, WAN-nya saja yang didorong lewat CLI OLT. Jalur OMCI
memakai sintaks produksi driver SmartOLT di OLT yang sama
(`pppoe 1 nat enable user ... password ...`, `ip-host 1 ip ...
mask ... gateway ...`, DHCP `ip-host 1 dhcp-enable enable ...`),
L2 memakai upsert service-port/flow/vlan-filter yang sudah
terbukti, Bridging dan webpage melepas pppoe/ip-host 1 OMCI, dan
seluruhnya berjalan sebagai job onu_mode (migrasi e2130a000014).
Akses jarak jauh WAN "Dari mana saja" memetakan security-mgmt 1/2
forward, "Mati" discard; pilihan Remote ACL ditolak 422 jujur
karena belum ada sintaks ACL terbukti. Payload job onu_mode ikut
disensor redact_job dan dibersihkan housekeeping seperti
tr069_set_params. Bukti live 2026-12-05: job onu_mode 126655 (Bridging) dan 126656
(PPPoE) sukses pada F609 ZTEGCC574F39, perintah `pppoe 1 nat
enable` diterima OLT dan IP WAN kembali. Pengecualian perangkat:
Huawei HG8145V5 menolak `pppoe 1` dengan 63993 unknown ME (ONT
tidak punya ME PPPoE OMCI; SmartOLT menelan kode ini sebagai
benign), jadi Nexfiber melaporkannya jujur dan PPPoE Huawei tetap
lewat TR-069, sedangkan DHCP/IP statis/Bridging/VLAN OMCI memakai
ME IP host yang didukung.

## 2026-12-05: Device TR-069 dicocokkan juga lewat IP manajemen, job push menunggu inform

ONU 621 (ZTEGC18DB646, F660) profil TR-069 terpasang dan device terdaftar di GenieACS dalam sekitar 30 detik, tetapi panel tetap menjawab belum terdaftar: serial pabrik F660 (ZTENQCPG2G19054) tidak berhubungan dengan serial GPON, jadi pencarian serial tidak pernah menemukan device-nya. Pencocokan kini punya cadangan IP manajemen: host ConnectionRequestURL device harus persis IP manajemen ONU dari sinkron OLT. IP manajemen dibaca eksplisit dari DB karena objek ONU jalur baca bisa membawa ip_address belum termuat. Job push profil menunggu inform pertama maks 90 detik (cek tiap 5 detik) dan menyimpan genieacs_device_id, supaya panel langsung menemukan device begitu job selesai. Lepas profil membersihkan genieacs_device_id.

## Kata sandi tanpa panjang minimum (keputusan pemilik 2026-12-05)
- Syarat minimal 12 karakter dicabut dari semua jalur kata sandi:
  buat/ubah pengguna, setup awal, dan ganti kata sandi. Yang tetap
  berlaku: kata sandi wajib terisi pada jalur yang mewajibkannya
  (kosong pada ubah pengguna berarti tidak diubah) dan maksimal 128
  karakter. Meter kekuatan di halaman ganti kata sandi tetap ada
  sebagai petunjuk, bukan syarat.

## Pendaftaran TR-069 pertama FiberHome membuka akses WAN bawaan (keputusan pemilik 2026-12-05)

ONU FiberHome yang baru terdaftar pertama ke TR-069 langsung bisa diakses remote: job push, sesudah device terdaftar di GenieACS, menyalakan saklar utama ACL (plus RemoteAccess bila parameternya ada) dan menambah aturan aktif ALL dari WAN bila belum ada aturan WAN aktif, persis bawaan pada tangkapan pemilik. Hanya pendaftaran pertama (genieacs_device_id sebelumnya kosong): push ulang tidak membuka lagi ACL yang sengaja ditutup operator. Gagal membuka tidak menggagalkan push; sebabnya disebut di pesan hasil job. Bukti live ONU 823 (FHTTC1966825): saklar dimatikan (probe tertutup), profil dilepas, push ulang menjawab "Akses WAN FiberHome dibuka bawaan (saklar utama)", master kembali 1, probe WAN HTTP 200.

## ZTE C300 dan C320 satu driver (keputusan pemilik 2026-12-05)

C300 dan C320 disiapkan sebagai satu driver bersama karena himpunan
perintah CLI dan OID SNMP keduanya sama (terverifikasi read-only di
OLT SBI C300 dan OLT WNG C320). Perbedaan yang diketahui ditangani
generik di driver: "show version" ambigu di C300 (dipakai
show version-running), ifDescr SNMP kosong di C300 produksi
(fallback decode ifIndex), slot C300 sampai 14 (batas parser 64).
Model OLT kini pilihan (C320/C300) di formulir dan terkanonisasi di
backend ("ZXA10 C300" menjadi "C300") supaya salah ketik tidak
menolak OLT sebagai belum didukung; driver menerima model kanonis
untuk divergensi firmware berikutnya. Batas jumlah port PON naik
128 menjadi 256 karena C300 penuh 14 slot x 16 port = 224.

## Jumlah port PON hasil scan, community SNMP otomatis dari CLI (keputusan pemilik 2026-12-05)

Jumlah port PON tidak lagi dipilih operator: aplikasi memindai port
dari perangkat (list_pon_ports SNMP + posisi ONU terdeteksi) dan
pon_port_count ditulis dari hitungan baris PonPort hasil pindaian.
OLT baru mulai 0 sampai scan pertama; tampilan kapasitas menjawab
"belum terdeteksi" selama 0.

Community SNMP pada formulir OLT punya dua cara: Otomatis dari
perangkat (bawaan saat buat) membaca community dari konfigurasi
perangkat lewat CLI SSH/Telnet (show running-config | include
snmp-server community, cadangan show snmp config lalu running-config
penuh; baris terenkripsi dilewati jujur), dan Isi manual. Deteksi
berjalan saat Simpan atau lewat tombol Deteksi; gagal deteksi
menampilkan sebabnya dan operator beralih manual. Community hasil
deteksi hanya dikembalikan ke operator yang membuktikan akses CLI
dan tidak pernah masuk log aktivitas.

## Hapus OLT membatalkan job baca, community dibuat bila belum ada (2026-12-05)

Dua keputusan pemilik pada hari yang sama. Pertama, kasus OLT TGR:
hapus ditolak "sedang menjalankan 4 job" padahal jobnya sinkron
berkala yang selalu menyisakan job running, sehingga OLT aktif
praktis tidak pernah bisa dihapus. delete_olt kini membatalkan job
baca yang running (aman karena penanda akhir worker bersyarat token
klaim) dan hanya menolak bila ada job tulis ke perangkat yang
running, dengan nama job disebut di pesan. Kedua, community SNMP
otomatis: baca dari konfigurasi bila sudah ada; bila belum ada,
buat view 1.3 (bila belum ada) dan community baca+tulis acak lewat
CLI, simpan ke startup, baca ulang, lalu uji SNMP sysDescr. Hasil
probe membawa penanda created dan verified; SNMP yang belum
menjawab sesudah pembuatan dilaporkan apa adanya, bukan sukses
palsu. Community hasil pembuatan tidak pernah masuk log.

## Metrik ringan/penuh, inventaris paralel, driver per model (2026-12-05)

Tiga keputusan pemilik pada hari yang sama, dipicu onboarding TGR
(C300, 2056 ONU, 48 PON) yang tahap metriknya 403,8 detik.
Pengukuran per perintah di perangkat: show running-config 157,2
detik (3,5 MB), show gpon onu state 31,1 detik, baseinfo 0,6
detik per PON, provisioning SNMP 13,9 detik, health 6,2 detik.
Bacaan pon-onu-mng per ONU terukur 1,8+2,2 detik dan filter
section tidak ada di firmware ini, jadi satu bacaan running-config
penuh tetap sumber massal termurah (0,08 detik per stanza) dan
tidak diganti bacaan per PON.

Pertama, job sync_olt_metrics punya mode ringan dan penuh. Mode
penuh (inventaris CLI + adopsi + auto-hapus) berjalan saat
onboarding, sinkron manual operator, atau rekonsiliasi berkala
bila last_full_inventory_at belum ada atau berumur lebih dari satu
jam; siklus 15 menit lainnya ringan (optik, metadata, kesehatan,
PON lewat SNMP saja). ONU baru tetap muncul di mode ringan lewat
sinkron metadata SNMP semenit; detail CLI-nya menyusul pada
rekonsiliasi penuh berikutnya. Kedua, fetch_inventory membaca
running-config, state+vlan, dan baseinfo sejajar di sesi CLI
terpisah (daftar PON baseinfo dari SNMP), dan adopsi menulis
INSERT massal per 500 baris serta last_sync_at/last_seen_at massal
untuk baris yang tidak berubah lain. Ketiga, C300 dan C320 kini
driver terpisah (ZteC300Driver, ZteC320Driver) di atas basis
bersama ZteGponBaseDriver, supaya divergensi firmware per model
dan model ZTE berikutnya punya tempatnya tanpa menyalin driver;
perintah dan OID kedua model tetap sama, perbedaan yang diketahui
dinyatakan sebagai hook kelas turunan.
