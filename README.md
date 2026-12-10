# Nexfiber — Manajemen OLT/ONU untuk ISP

**Author:** [Erlangga Alfian](mailto:erlanggaalfian82@gmail.com)
**Source code:** https://github.com/erlanggaalfian/nexfiber.git

Nexfiber adalah aplikasi web untuk operator ISP yang perlu **mengelola OLT dan ONU pelanggan secara terpusat**: provisioning ONU, pemantauan sinyal optik dan trafik, konfigurasi TR-069, sampai tunnel VPN ke MikroTik pelanggan. Semua pekerjaan ke perangkat berjalan sebagai job di server — browser hanya menampilkan antarmuka dan hasil akhirnya.

---

## Daftar Isi

- [Fitur Aplikasi](#fitur-aplikasi)
- [Halaman Web](#halaman-web)
- [Arsitektur](#arsitektur)
- [Persyaratan Server](#persyaratan-server)
- [Struktur Direktori](#struktur-direktori)
- [Struktur Database](#struktur-database)
- [Source Code Resmi](#source-code-resmi)
- [Instalasi Baru](#instalasi-baru)
- [Setup Admin Pertama](#setup-admin-pertama)
- [Upgrade / Pembaruan](#upgrade--pembaruan)
- [Uninstall](#uninstall)
- [Keamanan](#keamanan)
- [Troubleshooting](#troubleshooting)
- [Lisensi & Kontribusi](#lisensi--kontribusi)

---

## Fitur Aplikasi

### Manajemen OLT

| Fitur | Keterangan |
|-------|------------|
| Driver per model | ZTE ZXA10 C300 dan C320 dengan driver terpisah di atas basis bersama |
| Onboarding otomatis | Tambah OLT cukup isi host dan kredensial CLI; jumlah port PON dipindai dari perangkat, bukan dipilih manual |
| SNMP otomatis | Community SNMP dibaca dari konfigurasi perangkat; bila belum ada, aplikasi membuatkannya, atau isi manual |
| Inventaris CLI | ONU terdaftar dibaca dari running-config dan diadopsi otomatis |
| Metrik ringan & penuh | Siklus ringan SNMP untuk status/optik; inventaris penuh saat onboarding, manual, atau rekonsiliasi berkala |
| Tab Uplink | Semua interface termasuk LACP/smartgroup: status, kecepatan terukur, daftar VLAN tagged/untagged |
| Backup konfigurasi | Simpan konfigurasi OLT ke perangkat dan unduh salinan running-config |

### Manajemen ONU

- **Unconfigured** — ONU yang terdeteksi di PON tetapi belum terdaftar, siap di-authorize
- **Authorize** — daftarkan ONU dengan preset layanan (PPPoE, DHCP, static, bridging), splitter, zona, dan profil kecepatan
- **Detail ONU** — status, Rx/Tx optik, jarak, IP WAN dan IP manajemen, PPPoE, port Ethernet/WiFi, riwayat sinyal dan trafik
- **Aksi perangkat** — reboot, factory reset, ganti ONU (replace), pindah PON/splitter, ubah VLAN, ubah mode WAN
- Mode WAN bisa dikonfigurasi lewat **OMCI** maupun **TR-069**
- Semua aksi berjalan sebagai job latar belakang dengan status loading yang jujur (spinner, detik berjalan, hasil akhir sebagai pemberitahuan)

### TR-069 (GenieACS)

- Integrasi GenieACS server-side (NBI); profil ACS didorong ke ONU sebagai job
- Panel TR-069 per ONU: informasi perangkat, WAN, WLAN/SSID, host LAN, penerusan port, keamanan
- Refresh per bagian — hanya subtree kartu yang dimuat ulang, plus tombol Refresh All
- SSID yang tampil hanya yang aktif; SSID nonaktif dibuka lewat baris pengungkap
- Kartu Security untuk FiberHome: saklar ACL utama, tabel aturan, tambah aturan; pendaftaran pertama membuka akses WAN secara bawaan
- Job ACS: reboot, factory reset, refresh, set parameter, hapus device

### VLAN, splitter, dan jaringan

- VLAN per OLT dengan tipe management/internet; tipe bisa diubah dari web dan berlaku konsisten
- Splitter bertingkat dengan kapasitas port; lampiran baru ke splitter tanpa kapasitas ditolak jelas
- Zona, IP pool (tumpang tindih sesama jenis dan cakupan ditolak), speed profile, preset ONU, tipe ONU, profil VoIP
- Port PON per slot/board dengan enable/disable sebagai job terkonfirmasi

### VPN MikroTik (OpenVPN)

- Tunnel OpenVPN per MikroTik dengan sertifikat per tunnel (CN = username)
- Skrip `.rsc` MikroTik dan unduhan sertifikat lewat token
- Status tunnel tersinkron per CN; rute statis per tunnel diterapkan otomatis

### Monitoring dan grafik

- Dashboard: total ONU, online, LOS, dying gasp, kesehatan per OLT, suhu OLT
- Grafik trafik dan sinyal per ONU (live dan riwayat), Graph Data untuk analisis deret waktu
- Riwayat sinyal optik dan trafik disimpan terkompresi per interval
- Log aktivitas hanya menyimpan kejadian penting: kegagalan selalu tercatat, sukses rutin otomatis tidak membanjiri log

### Pengguna dan akses

| Fitur | Keterangan |
|-------|------------|
| Role | Superadmin, Admin, User dengan cakupan akses per OLT |
| Berbagi akses OLT | Admin bisa memberi akses OLT ke pengguna lain |
| Kredensial perangkat | Terenkripsi di database, tidak pernah dikembalikan mentah ke browser |
| Sesi | JWT dengan penguncian login setelah percobaan gagal berulang |

---

## Halaman Web

| Halaman | Fungsi |
|---------|--------|
| Dashboard | Ringkasan jaringan, kesehatan OLT, ONU bermasalah |
| Configured | Daftar ONU terdaftar dengan filter lengkap dan ekspor CSV |
| Unconfigured | ONU terdeteksi yang belum terdaftar |
| Authorize | Pendaftaran ONU baru dengan preset layanan |
| Detail ONU | Status, optik, trafik, TR-069, aksi perangkat |
| Detail OLT | Port PON, VLAN, Uplink, TR-069, VPN, pengaturan OLT |
| Graph Data | Analisis grafik trafik dan sinyal |
| Logs | Riwayat aktivitas penting |
| Settings | Users, Splitters, Zones, IP Pools, Speed Profiles, Presets, ONU Types, profil TR-069, tunnel VPN |
| Setup | Buat akun superadmin pertama |
| Login | Masuk sistem |

Antarmuka tersedia dalam mode terang dan gelap, responsif untuk ponsel, dan seluruh label memakai bahasa Inggris.

---

## Arsitektur

```mermaid
flowchart TD

    subgraph DEVICE["Jaringan ISP"]
        O["OLT ZTE C300/C320"]
        N["ONU Pelanggan"]
        M["MikroTik"]
    end

    subgraph SERVER["Server Nexfiber"]
        A["FastAPI (API + Web)"]
        W["Worker Job"]
        D[("PostgreSQL")]
        G["GenieACS (TR-069)"]
        V["OpenVPN Server"]
    end

    subgraph USER["Pengguna"]
        B["Browser Operator"]
    end

    B --> A
    A --> D
    A --> W
    W -->|"CLI + SNMP"| O
    W -->|"NBI"| G
    G -->|"CWMP"| N
    W --> V
    V --> M
    W --> D
```

### Stack teknologi

| Komponen | Teknologi |
|----------|-----------|
| Backend | Python 3.11+, FastAPI, SQLAlchemy 2 (async), Alembic |
| Worker | Antrean job PostgreSQL (SKIP LOCKED + LISTEN/NOTIFY) |
| Integrasi perangkat | Netmiko (CLI), pysnmp (SNMP), httpx (GenieACS NBI) |
| Frontend | React 19, Vite, TypeScript, Tailwind CSS |
| Database | PostgreSQL 15+ |
| Layanan | systemd (`nexfiber-api`, `nexfiber-worker`), satu port HTTP 8088 |
| TR-069 | GenieACS (opsional, untuk fitur TR-069) |
| VPN | OpenVPN (opsional, untuk tunnel MikroTik) |
| OS | Debian 12/13 atau Ubuntu Server |

### Alur kerja singkat

1. **Setup** → buat akun superadmin pertama
2. **Tambah OLT** → aplikasi memindai port PON, membaca community SNMP, dan mengadopsi inventaris ONU
3. **Authorize** → ONU baru dari daftar Unconfigured didaftarkan dengan preset layanan
4. **Job** → setiap aksi ke perangkat masuk antrean dan dijalankan worker; hasil akhir muncul sebagai pemberitahuan
5. **Monitoring** → siklus SNMP memperbarui status, optik, dan trafik; grafik dan log tersedia di web

---

## Persyaratan Server

- **OS:** Debian 12/13 atau Ubuntu Server
- **CPU/RAM:** 2 vCPU dan 4 GB RAM untuk skala kecil; 8 vCPU dan 8 GB+ untuk ribuan ONU
- **Disk:** SSD, minimal 20 GB
- **Akses:** root/sudo untuk script instalasi
- **Node.js:** wajib terpasang sebelum instalasi (dipakai membangun frontend)
- **Jaringan:** server harus bisa menjangkau IP manajemen OLT (CLI + SNMP). Untuk TR-069, ONU harus bisa menjangkau GenieACS; untuk VPN, MikroTik harus bisa menjangkau port OpenVPN server
- **Keamanan jaringan:** Nexfiber dirancang untuk LAN tepercaya. Jangan port-forward 8088 ke internet; bila akses publik dibutuhkan, pasang reverse proxy TLS di depan dan ikat aplikasi ke 127.0.0.1

---

## Struktur Direktori

```plaintext
nexfiber/
├── install.sh              # Instalasi baru di server ini
├── update.sh               # Upgrade setelah git pull
├── uninstall.sh            # Hapus instalasi
├── README.md
├── LICENSE
├── backend/
│   ├── requirements.txt
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/
│   │   └── versions/       # Migrasi database
│   └── app/
│       ├── main.py         # Entry point FastAPI
│       ├── core/           # Konfigurasi, keamanan, database
│       ├── models/         # Model SQLAlchemy
│       ├── schemas/        # Skema request/response
│       ├── routers/        # Endpoint API
│       ├── services/       # Logika bisnis
│       ├── drivers/        # Driver CLI/SNMP per model OLT
│       └── worker/         # Worker antrean job
└── frontend/
    ├── package.json
    ├── vite.config.ts
    ├── index.html
    ├── public/
    └── src/
        ├── pages/          # Halaman web
        ├── components/     # Komponen UI
        └── lib/            # Utilitas dan klien API
```

Setelah instalasi, aplikasi berada di `/opt/nexfiber`, konfigurasi di `/etc/nexfiber/config.ini`, dan backup di `/var/backups/nexfiber`.

**File sensitif** (dibuat di server, tidak ada di repository):

- `/etc/nexfiber/config.ini` — URL database dan secret aplikasi
- Sertifikat dan kunci OpenVPN di server

---

## Struktur Database

Database default: `nexfiber_db` (PostgreSQL)

| Tabel | Fungsi |
|-------|--------|
| `users` | Akun login dan role |
| `olt_access` | Cakupan akses OLT per pengguna |
| `olts` | Inventaris OLT dan kredensial terenkripsi |
| `pon_ports` | Port PON hasil pemindaian perangkat |
| `onus` | ONU terdaftar beserta konfigurasi layanannya |
| `unconfigured_onus` | ONU terdeteksi yang belum terdaftar |
| `vlans` | VLAN per OLT (management/internet) |
| `splitters`, `zones` | Topologi splitter dan zona pelanggan |
| `ip_pools` | Pool IP untuk layanan static |
| `speed_profiles`, `onu_presets`, `onu_types`, `voip_profiles` | Profil layanan |
| `jobs` | Antrean dan riwayat job perangkat |
| `activity_logs` | Riwayat aktivitas penting |
| `onu_signal_history`, `onu_traffic_history` | Riwayat optik dan trafik |
| `onu_graph_rollup`, `onu_graph_rollup_coarse` | Agregat grafik |
| `olt_config_backups` | Salinan konfigurasi OLT |
| `vpn_tunnels` | Tunnel OpenVPN MikroTik |
| `settings` | Pengaturan sistem dan profil TR-069 |

---

## Source Code Resmi

| | |
|---|---|
| **Git** | `https://github.com/erlanggaalfian/nexfiber.git` |
| **Halaman** | https://github.com/erlanggaalfian/nexfiber |

Unduh source dengan salah satu cara berikut (berlaku untuk **install** dan **upgrade**):

**Opsi A — Git (source code):**

```bash
cd /opt
git clone https://github.com/erlanggaalfian/nexfiber.git
cd nexfiber
```

**Opsi B — ZIP manual (tanpa Git):**

1. Buka https://github.com/erlanggaalfian/nexfiber
2. Klik **Code** → **Download ZIP**
3. Ekstrak ke server, misalnya `/opt/nexfiber-src`
4. Masuk ke folder tersebut

> Untuk **upgrade**, clone ke folder terpisah (mis. `/opt/nexfiber-upgrade`) lalu jalankan `update.sh` dari sana.

---

## Instalasi Baru

### 1. Unduh source

Ikuti langkah unduh di section **[Source Code Resmi](#source-code-resmi)**.

### 2. Jalankan installer

```bash
chmod +x install.sh
sudo bash install.sh
```

**Log instalasi:** `/var/log/nexfiber_install.log`

### Yang dilakukan installer otomatis

1. Memeriksa Node.js/npm (wajib untuk build frontend)
2. Install paket: PostgreSQL, Python venv, git, curl, openssl, snmp
3. Menyalin source ke `/opt/nexfiber`
4. Membuat database dan user PostgreSQL (password auto-generate bila kosong)
5. Menulis `/etc/nexfiber/config.ini` dengan secret aplikasi yang dibuat saat instalasi; config lama dibackup dan secret lama dipertahankan bila instalasi diulang
6. Python venv + dependensi dari `backend/requirements.txt`
7. Migrasi database dengan Alembic
8. Build frontend
9. Unit systemd `nexfiber-api` dan `nexfiber-worker`, lalu verifikasi health check

Aplikasi mendengarkan port **8088** pada IP LAN server yang terdeteksi (bukan 0.0.0.0, kecuali operator sadar memilihnya saat instalasi).

---

## Setup Admin Pertama

1. Buka `http://<IP-server>:8088/` di browser
2. Jika belum ada pengguna, diarahkan ke halaman **Setup**
3. Buat username dan password superadmin
4. Login → Dashboard, lalu tambahkan OLT pertama dari menu OLT

---

## Upgrade / Pembaruan

Gunakan `update.sh` setelah mengambil source terbaru:

```bash
cd /opt/nexfiber-upgrade
git pull --ff-only
sudo bash update.sh
```

Urutan aman yang dijalankan script:

1. Hentikan service
2. Backup kode, config, dan database ke `/var/backups/nexfiber`
3. Salin source terbaru (file sumber yang dihapus tidak tertinggal)
4. Perbarui dependensi dan jalankan migrasi Alembic
5. Build frontend
6. Start service dan health check; bila gagal, kode lama di-restore dan service di-restart

Database tidak di-rollback otomatis; restore manual dari dump di `/var/backups/nexfiber` bila perlu. Alamat bind tidak diubah oleh update.

Setelah upgrade: hard refresh browser `Ctrl+Shift+R`.

---

## Uninstall

```bash
sudo bash uninstall.sh
```

Script menghapus service dan folder aplikasi; database dan backup di `/var/backups/nexfiber` dipertahankan kecuali operator memilih menghapusnya. Paket sistem (PostgreSQL, Python, Node.js) tidak dihapus.

---

## Keamanan

| Lapisan | Implementasi |
|---------|--------------|
| Autentikasi | JWT, penguncian setelah percobaan login gagal berulang |
| Otorisasi | Role Superadmin/Admin/User dengan cakupan akses per OLT; akses di luar cakupan dijawab 404 |
| Kredensial perangkat | Terenkripsi di database, tidak pernah dikembalikan mentah |
| Validasi | Input divalidasi ketat di backend (enum, rentang, dan field asing ditolak 422) |
| Log | Token dan secret disensor di log akses; respons sensitif memakai `Cache-Control: no-store` |
| Job perangkat | Tulis CLI serial per perangkat, baca paralel terbatas; sesi CLI yang ditolak perangkat ditunda tanpa penalti |
| Jaringan | Bind default ke IP LAN, bukan 0.0.0.0; dirancang untuk LAN tepercaya |

**File rahasia — jangan dibagikan atau unggah ke publik:**

- `/etc/nexfiber/config.ini`
- Salinan config dan dump database di `/var/backups/nexfiber`
- Kunci dan sertifikat OpenVPN

---

## Troubleshooting

### Service tidak jalan

```bash
sudo systemctl status nexfiber-api nexfiber-worker
sudo journalctl -u nexfiber-api -n 50
curl http://127.0.0.1:8088/healthz
```

### OLT gagal dibaca

| Penyebab | Solusi |
|----------|--------|
| Sesi CLI penuh di OLT | Job ditunda otomatis; tunggu sesi bebas atau naikkan batas sesi di OLT |
| Community SNMP salah | Pakai mode Otomatis pada OLT, atau isi community manual sesuai perangkat |
| Jaringan manajemen tidak terjangkau | Pastikan server bisa menjangkau IP dan port CLI/SNMP OLT |

### TR-069 tidak terhubung

- Pastikan ONU mendapat IP manajemen dan bisa menjangkau URL CWMP GenieACS
- Periksa fault di GenieACS dan status job push profil di Nexfiber
- Refresh per bagian menunjukkan nilai yang belum terbaca secara jujur, bukan kosong diam-diam

### Instalasi / upgrade gagal

```bash
sudo tail -50 /var/log/nexfiber_install.log
ls /var/backups/nexfiber
```

---

## Lisensi & Kontribusi

**[MIT License](./LICENSE)** — bebas digunakan, dimodifikasi, dan didistribusikan dengan atribusi asli.

### Author

**Erlangga Alfian**
📧 erlanggaalfian82@gmail.com
🌐 https://github.com/erlanggaalfian/nexfiber.git

Jika project ini membantu:

- Berikan ⭐ pada repository
- Fork & improve
- Submit issue atau pull request
