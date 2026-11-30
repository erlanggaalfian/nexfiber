# Audit & Analisis Ulang UI/UX NexFiber (Modern, Minimalis, Simpel, Anti-Slop)

## 1. Ringkasan Eksekutif & Diagnosis Saat Ini
Berdasarkan struktur proyek `nexfiber` (React + Vite + Tailwind CSS + sistem manajemen OLT/ONU GPON ZTE C320), aplikasi ini memiliki kepadatan data teknis yang tinggi (*data-dense telemetry & provisioning*). 

Namun, ketika antarmuka manajemen jaringan dibuat secara iteratif dengan bantuan AI, sering muncul gejala **"AI Design Slop"**:
1. **Border & Shadow Berlebihan (*Box-in-a-Box Fatigue*):** Terlalu banyak kontainer kartu (`Card.tsx`) bertumpuk dengan garis batas tebal dan bayangan (*drop shadow*) yang membuat mata cepat lelah saat memindai ratusan baris ONU.
2. **Inflasi Warna Status:** Penggunaan warna cerah penuh (*high-saturation fills*) secara serentak untuk badge status (`Online`, `LOS`, `DyingGasp`), sinyal optik (`-18.5 dBm`), dan tombol aksi, sehingga hierarki visual hilang—semuanya berteriak meminta perhatian.
3. **Inkonsistensi Spasi & Tipografi Angka:** Data telemetri (redaman optik `dBm`, jarak `m`, VLAN ID, SN GPON, MAC Address, dan *uptime*) sering bercampur antara font proporsional biasa dan monospace tanpa `tabular-nums`, menyebabkan pergeseran horizontal saat data di-refresh.
4. **Layout Kaku pada Detail & Tabel:** Halaman seperti `OnuDetail.tsx`, `OltDetail.tsx`, dan `Configured.tsx` menampilkan banyak metadata penting, tetapi pemisahan antara **informasi baca-saja (telemetri)** dan **kontrol tindakan (aksi/modal)** belum cukup bersih secara visual.

---

## 2. Prinsip Desain Baru: "Precision Utility" (Anti-Slop)
Untuk mencapai kesan **modern, minimalis, simpel, namun tetap mempertahankan 100% data dan struktur layout yang familier**, kita mengadopsi pendekatan desain ala **Linear, Vercel Dashboard, dan Stripe Infrastructure**:

* **Tenang secara Visual (*Calm Surface*):** Mengurangi penggunaan *drop-shadow* dan menggantinya dengan perbedaan kontras latar belakang yang sangat halus (*1-step luminance shift*) serta garis batas (*hairline border*) `1px` yang lembut.
* **Warna sebagai Sinyal, Bukan Dekorasi:** 90% antarmuka menggunakan palet monokromatik netral (Slate/Zinc). Warna aksen dan semantik hanya muncul pada titik kritis (status koneksi, anomali sinyal optik, dan tombol aksi utama).
* **Kepadatan Terkontrol (*Structured Density*):** Tidak membuang data apa pun, melainkan merapikan ritme grid, menyelaraskan label dengan nilai menggunakan `tabular-nums`, dan mengelompokkan aksi sekunder ke dalam menu yang rapi.
* **Evolusi Layout (Bukan Revolusi):** Navigasi utama (`Layout.tsx`), struktur tab OLT (`OltDetail.tsx`), tabel ONU (`Configured.tsx`, `Unconfigured.tsx`), dan kartu-kartu pada `OnuDetail.tsx` tetap berada di posisi mental model yang sama sehingga operator jaringan tidak perlu belajar ulang.

---

## 3. Sistem Warna & Token Desain (Light & Dark Mode)

### A. Palet Netral (Zinc / Slate Terkalibrasi)
Hindari hitam pekat `#000000` atau putih menyilaukan tanpa kontras permukaan.
* **Light Mode:**
  * App Background: `#F8FAFC` (Slate 50)
  * Card / Elevated Surface: `#FFFFFF`
  * Subtle / Table Header / Hover Surface: `#F1F5F9` (Slate 100)
  * Hairline Border: `#E2E8F0` (Slate 200)
  * Primary Text: `#0F172A` (Slate 900)
  * Secondary / Label Text: `#64748B` (Slate 500)
* **Dark Mode (Utama untuk NOC / Engineer):**
  * App Background: `#09090B` (Zinc 950)
  * Card / Elevated Surface: `#111114` (Custom Deep Neutral)
  * Subtle / Table Header / Hover Surface: `#18181B` (Zinc 900)
  * Hairline Border: `#27272A` (Zinc 800)
  * Primary Text: `#FAFAFA` (Zinc 50)
  * Secondary / Label Text: `#A1A1AA` (Zinc 400)

### B. Aksen Utama & Warna Semantik (Muted & Terukur)
* **Brand Accent:** Crisp Indigo / Cobalt (`#2563EB` di Light, `#3B82F6` di Dark) — digunakan eksklusif untuk tombol aksi utama (*Authorize*, *Simpan*), indikator tab aktif, dan link interaktif.
* **Status & Optical Thresholds (Gunakan gaya *Subtle Pill + Dot*, bukan blok warna solid):**
  * **Normal / Online (`> -25 dBm`):** Emerald (`#10B981`) dengan background transparan `10%` dan border `20%`.
  * **Warning / High Attenuation (`-25 s/d -28 dBm`):** Amber (`#F59E0B`) dengan background `10%`.
  * **Critical / LOS / DyingGasp (`< -28 dBm`):** Rose (`#F43F5E`) dengan background `10%`.
  * **Offline / Power Off / Unconfigured:** Neutral Slate (`#71717A`).

---

## 4. Tipografi & Hierarki Data Teknis
* **UI Sans:** `Inter` atau `Plus Jakarta Sans` dengan *letter-spacing* sedikit rapat (`-0.015em`) pada judul halaman dan angka KPI besar.
* **Data Monospace (`JetBrains Mono` / `Geist Mono`):** Wajib diterapkan dengan kelas `font-mono tabular-nums` pada:
  * Serial Number (`ZTEGC...`), MAC Address, IP Address
  * PON Interface (`gpon-olt_1/2/1:4`)
  * Nilai Redaman Optik (`-19.42 dBm`), Suhu, Voltase, dan Jarak (`1,240 m`)
  * VLAN ID & Speed Profile
* **Hierarki Label-Nilai:** Ubah label yang terlalu besar menjadi `11px`–`12px` *medium weight* dengan warna *muted*, dan nilai utama menjadi `13px`–`14px` *semibold* kontras tinggi.

---

## 5. Penyesuaian Layout per Halaman (Tetap Familier, Lebih Bersih)

1. **`Layout.tsx` (Sidebar & Topbar):**
   * Rampingkan sidebar dengan item navigasi berjarak rapi (`gap-1`), indikator aktif berupa background lembut + pil tipis di sisi kiri (hindari gradien mencolok).
   * Topbar dibuat transparan dengan `backdrop-blur-md` dan garis bawah `1px`, menampilkan *breadcrumb* singkat dan indikator status sinkronisasi OLT (`OltSyncProgress.tsx`) yang ringkas.
2. **`Dashboard.tsx`:**
   * **KPI Strip (`KpiCard.tsx`):** Hilangkan ikon raksasa dengan latar lingkaran warna-warni. Ganti dengan kartu bersih rata kiri: Label kecil di atas, angka besar `tabular-nums` di tengah, dan indikator tren/persentase minimalis di bawah.
   * **Grafik & Ringkasan OLT:** Gunakan garis grafik tipis (`1.5px`–`2px`) dengan area gradien sangat halus (*opacity max 12%*) serta grid putus-putus samar.
3. **`Configured.tsx` & `Unconfigured.tsx` (Tabel ONU):**
   * Terapkan baris tabel berdensitas optimal (`py-2.5 px-3.5`) dengan efek hover baris yang halus.
   * Gabungkan informasi terkait secara vertikal dalam satu sel bila perlu (misal: Nama Pelanggan di baris atas, Serial Number & SN/MAC monospace di baris bawah) agar tabel tidak melebar berlebihan (*horizontal scroll* berkurang) tanpa menghilangkan satu pun titik data.
   * Filter bar disatukan dalam satu baris horizontal yang ringkas (`MobileFilterHead.tsx` tetap responsif di mobile).
4. **`OnuDetail.tsx` (`OnuHeaderCard`, `OnuOpticalCard`, `OnuHardwareCard`, `OnuServiceCard`, `OnuDiagnosticsPanel`):**
   * Pertahankan struktur grid multi-kartu yang sudah ada, tetapi seragamkan *padding* (`p-5`), *border-radius* (`rounded-xl`), dan header tiap kartu (`SectionHeader.tsx`).
   * Pada `OnuOpticalCard.tsx`, tampilkan angka RX/TX Power secara menonjol sebagai metrik utama, sementara parameter sekunder (Suhu, Bias Current, Voltage) disusun dalam sub-grid rapi di bawahnya.
   * Pada `OnuRearPanel.tsx`, pertahankan visualisasi port fisik LAN/WiFi, namun perhalus warna indikator port agar selaras dengan palet semantik baru.
5. **`OltDetail.tsx` & Modals (`ModalShell.tsx`):**
   * Gunakan tab bergaya *underline minimalist* (garis bawah `2px` pada tab aktif) dibanding tab berbentuk tombol kotak berat.
   * Modal (`ModalShell.tsx`) menggunakan backdrop gelap lembut (`bg-black/40 backdrop-blur-[2px]`), header bersih tanpa warna blok, dan footer tombol aksi yang konsisten (*Batal* ghost/secondary di kiri, *Simpan/Eksekusi* primary di kanan).