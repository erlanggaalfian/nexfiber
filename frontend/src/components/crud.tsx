/** Shared list+dialog CRUD bits for the Settings pages (DESIGN 12.8: judul + tambah, filter, tabel,
 *  form edit = dialog tengah seperti modal, hapus = dialog konfirmasi kecil). Satu sumber supaya tiap halaman tidak
 *  menulis ulang markup yang sama.
 */
import { CaretDown, CheckCircle, CircleNotch, MagnifyingGlass, X, XCircle } from "@phosphor-icons/react";
import { Popover } from "radix-ui";
import type { ReactNode, RefObject } from "react";
import { useEffect, useId, useRef, useState } from "react";
import { jobStatusLabel, useJob, jobIsDone, jobStatusIs } from "../lib/jobs";
import { ConfirmShell, DrawerShell, fieldError, fieldHint, fieldLabel, injectFieldAria } from "./onu/modals/ModalShell";
import { Bar, Dash, ErrorState, NoticeBanner, Skeleton, StaleBanner, dashSr, nf, orDash, orDashSr, pluralUnit, retryRestoringFocus } from "./data";
/* Helper pemulihan fokus Try Again tinggal di data.tsx sejak
   putaran 518 (ErrorState/StaleBanner memakainya langsung dan
   berkas ini mengimpor dari sana, jadi sumbernya tidak bisa di
   sini tanpa siklus impor); diteruskan lagi supaya pemakai lama
   yang mengimpor dari crud tidak berubah. */
export { retryRestoringFocus };
import { EmptyState } from "./ui/EmptyState";
import { Pagination } from "./ui/Pagination";
import { tableCardShell } from "./ui/Card";
import { SectionHeader } from "./ui/SectionHeader";
import { Button } from "./ui/button";

/* SATU tinggi form di seluruh aplikasi: crud.input dan ModalShell.field
   memakai nilai yang sama persis, 42px di desktop dan 44px di bawah lg
   (target sentuh mengikuti navigasi bawah <1024px, DESIGN S9). min-w-0 mencegah input
   meluber di grid sempit (mis. lat/long AuthorizeOnu). */
/* Padding kanan 36px (pr-9) di kedua token: chevron select bawaan
   peramban, ikon kalender isian tanggal, dan tombol hapus isian cari
   semuanya tinggal di tepi kanan; padding 14px lama membuat teks
   panjang ("Semua pengguna") tertutup chevron. Isian teks biasa ikut
   mendapat ruang kanan yang sama, tidak ada yang tertutup. */
/* Keadaan nonaktif isian satu pola dengan tombol nonaktif (putaran 26):
   permukaan sunken dan teks muted berkontras penuh, bukan opacity yang
   memudarkan nilai sampai sulit dibaca dan bukan gaya bawaan peramban. */
export const input =
  "h-[42px] w-full min-w-0 rounded-md border border-strong bg-surface pl-3.5 pr-9 text-sm text-primary max-lg:h-11 disabled:cursor-not-allowed disabled:border-line disabled:bg-sunken disabled:text-muted";
/** Isian identifier mono satu pola (putaran 240): isian
 *  input berfont mono untuk nilai teknis (host, port,
 *  username, koordinat, speed) di Authorize dan drawer
 *  settings rute fokus. Sebelumnya komposisi yang sama
 *  ditulis tangan tujuh belas kali sehingga isian teknis
 *  bisa kehilangan font mono-nya saat salah satu diubah. */
export const monoInput = `${input} font-mono-num`;
/** Nilai teknis mono sebaris satu pola (putaran 243):
 *  angka dan identifier mono yang tidak boleh patah baris
 *  (waktu, CIDR, host, serial, label PON) di Detail ONU,
 *  Detail OLT, TR-069, VPN, dan daftar. Sebelumnya pasangan
 *  kelas yang sama ditulis tangan tiga puluh kali sehingga
 *  nilai teknis bisa kehilangan nowrap-nya saat salah satu
 *  diubah. Pemanggil menambah warna sesudah token. */
export const monoNowrap = "font-mono-num whitespace-nowrap";
/** Sel angka mono rata kanan satu pola (putaran 244):
 *  kolom angka tabel settings (host OLT, hitungan user,
 *  tipe ONU, speed, preset, splitter, zone) berfont mono
 *  rata kanan. Sebelumnya pasangan kelas yang sama ditulis
 *  tangan delapan belas kali sehingga kolom angka bisa
 *  kehilangan rata kanannya saat salah satu diubah.
 *  Pemanggil menambah varian tampil sesudah token. */
export const monoRight = "font-mono-num text-right";
/** Identifier mono patah kata satu pola (putaran 244):
 *  serial, username, tipe ONU, kode splitter, dan ID
 *  eksternal mono yang boleh patah di sel dan kartu
 *  daftar. Sebelumnya pasangan kelas yang sama ditulis
 *  tangan sembilan belas kali. Pemanggil menambah warna
 *  atau varian tampil sesudah token. */
export const monoBreak = "font-mono-num break-words";
/** Angka mono tebal satu pola (putaran 244): angka
 *  penentu mono semibold di Dashboard (online per OLT,
 *  sinkron, Unconfigured), VLAN Configured, dan serial
 *  ringkasan Authorize. Sebelumnya pasangan kelas yang
 *  sama ditulis tangan sepuluh kali. Pemanggil menambah
 *  warna sesudah token. */
export const monoStrong = "font-mono-num font-semibold";
/** Nama tebal patah kata satu pola (putaran 244): nama
 *  entitas semibold yang boleh patah di sel tabel dan
 *  kartu (OLT, user, speed profile, preset, splitter,
 *  zone, judul aksi Dashboard dan Logs). Sebelumnya
 *  pasangan kelas yang sama ditulis tangan sembilan
 *  belas kali sehingga nama panjang bisa meluber saat
 *  salah satu kehilangan break-words-nya. */
export const strongBreak = "font-semibold break-words";
/** Teks pendamping satu pola (putaran 244): kalimat
 *  dan label pendamping 14px muted di rute fokus
 *  (Dashboard, daftar ONU, Authorize, Logs, settings).
 *  Sebelumnya pasangan kelas yang sama ditulis tangan
 *  lebih dari seratus kali di seluruh aplikasi sehingga
 *  teks pendamping bisa menyimpang ukuran atau warnanya
 *  antar halaman. Pemanggil menambah jarak sesudah
 *  token. */
export const mutedText = "text-sm text-muted";
/** Kalimat utama tinta satu pola (putaran 249): kalimat
 *  isi modal Detail ONU sewarna tinta 14px (ringkasan
 *  terakhir ditulis popup port, hasil job dan peringatan
 *  VoIP popup aksi), pasangan mutedText untuk kalimat
 *  yang memang isi utama, bukan pendamping. Sebelumnya
 *  pasangan kelas yang sama ditulis tangan empat kali
 *  di modal rute fokus sehingga kalimat utama bisa
 *  menyimpang ukuran atau warnanya antar popup. */
export const inkText = "text-sm text-ink";
/** Nilai teknis mono pendamping satu pola (putaran 249):
 *  nilai mono 14px muted di modal Detail ONU (serial
 *  saat ini Replace SN, label PON asal Move, kode port
 *  VoIP). Sebelumnya trio kelas yang sama ditulis tangan
 *  tiga kali sehingga nilai teknis pendamping bisa
 *  menyimpang dari mutedText saat tokennya diubah. */
export const monoMutedText = "font-mono-num text-sm text-muted";
/** Teks pendamping kecil satu pola (putaran 245):
 *  nota dan label pendamping 12px muted di rute fokus
 *  (Detail ONU, Detail OLT, TR-069, Graph Data, auth),
 *  pasangan mutedText 14px untuk teks pendamping yang
 *  lebih kecil dari kalimat utama. Sebelumnya pasangan
 *  kelas yang sama ditulis tangan di rute fokus saja
 *  puluhan kali sehingga nota kecil bisa menyimpang
 *  ukuran atau warnanya antar kartu. Pemanggil menambah
 *  jarak sesudah token. */
export const mutedTextXs = "text-xs text-muted";
/** Label sumbu dan legenda grafik satu pola (putaran 247):
 *  teks 11px muted untuk sumbu waktu dan nilai grafik,
 *  legenda pita status, dan nota sampel terakhir di
 *  Detail ONU (grafik optik, panel LIVE, kepala ONU,
 *  kartu Layanan). Sebelumnya pasangan kelas yang sama
 *  ditulis tangan delapan belas kali sehingga label
 *  sumbu bisa menyimpang ukuran atau warnanya antar
 *  grafik. Pasangan mutedTextXs 12px untuk nota yang
 *  lebih besar dari label sumbu. Pemanggil menambah
 *  jarak, mono, atau perataan sesudah token. */
export const mutedText11 = "text-[11px] text-muted";
/** Isi sel blok patah kata satu pola (putaran 245):
 *  nama dan catatan yang membungkus utuh sebagai blok
 *  di sel tabel dan kartu rute fokus (nama ONU Daftar
 *  ONU dan pratinjau Detail OLT, catatan pool dan ACL,
 *  deskripsi uplink, SSID dan profil Detail ONU, nama
 *  ONU Graph Data). Sebelumnya pasangan kelas yang
 *  sama ditulis tangan sebelas kali sehingga nama
 *  panjang bisa meluber saat salah satu kehilangan
 *  break-words-nya. Pemanggil menambah mono atau
 *  bobot sesudah token. */
export const blockBreak = "block break-words";
/** Penekanan tinta satu pola (putaran 245): nilai dan
 *  label penentu semibold sewarna tinta di rute fokus
 *  (persen Kartu OLT dan KPI, nama profil Detail ONU,
 *  label ACS dan Username kartu TR-069, penanda daftar
 *  Graph Data). Sebelumnya pasangan kelas yang sama
 *  ditulis tangan empat belas kali. Pemanggil menambah
 *  ukuran atau penempatan sesudah token. */
export const strongInk = "font-semibold text-ink";
/** Judul kecil satu pola (putaran 245): judul kartu
 *  dan bagian 14px semibold tinta di rute fokus
 *  (judul grafik Detail ONU, kepala kartu TR-069,
 *  judul Traffic, Signal, dan Hapus manual Graph
 *  Data, penanda Semua sehat). Sebelumnya trio kelas
 *  yang sama ditulis tangan tiga belas kali sehingga
 *  judul kecil bisa menyimpang ukuran atau bobotnya
 *  antar kartu. Pemanggil menambah jarak sesudah
 *  token. */
export const titleSm = "text-sm font-semibold text-ink";
/** Teks galat satu pola (putaran 246): kalimat galat
 *  14px warna down untuk alert sejajar isian dan
 *  banner galat rute fokus (Logs, OLT Management,
 *  User Management, drawer Splitter, ErrorState di
 *  berkas ini), pasangan fieldError 12px untuk galat
 *  per isian. Sebelumnya pasangan kelas yang sama
 *  ditulis tangan enam kali sehingga teks galat bisa
 *  menyimpang ukuran atau warnanya antar formulir.
 *  Pemanggil menambah jarak atau perataan sesudah
 *  token. */
export const errorText = "text-sm text-down";
/** Teks galat kecil satu pola (putaran 247): penanda
 *  galat 12px warna down untuk pesan galat push VLAN
 *  di sel dan kartu tab VLAN Detail OLT dan penanda
 *  log gagal di popover log Detail ONU, pasangan
 *  errorText 14px untuk kalimat galat penuh.
 *  Sebelumnya pasangan kelas yang sama ditulis tangan
 *  tiga kali di rute fokus sehingga penanda galat
 *  kecil bisa menyimpang ukuran atau warnanya. */
export const errorTextXs = "text-xs text-down";
/** Satuan nilai satu pola (putaran 245): satuan sans
 *  11px muted sesudah angka mono (dBm, mA, satuan
 *  speed uplink) di Detail ONU, Detail OLT, dan
 *  OpticalBadge. Sebelumnya trio kelas yang sama
 *  ditulis tangan tujuh kali sehingga satuan bisa
 *  ikut bermono atau membesar saat salah satu diubah. */
export const unitMuted = "font-sans text-[11px] text-muted";
/** Tombol aksi lebar mobile satu pola (putaran 245):
 *  tombol selebar layar di ponsel dan selebar isinya
 *  mulai sm, untuk aksi kartu TR-069 Detail ONU dan
 *  formulir Lanjutan Detail OLT. Sebelumnya pasangan
 *  kelas yang sama ditulis tangan delapan kali
 *  sehingga tombol aksi bisa menyusut di mobile saat
 *  salah satu diubah. */
export const btnWide = "w-full sm:w-auto";
/** Tombol utama penuh lebar satu pola (putaran 245):
 *  tombol kirim selebar kartu auth (Login, Setup,
 *  ganti password) dengan label terpusat. Sebelumnya
 *  pasangan kelas yang sama ditulis tangan lima kali
 *  sehingga tombol utama auth bisa kehilangan lebar
 *  penuhnya saat salah satu diubah. Pemanggil
 *  menambah jarak sesudah token. */
export const btnFull = "w-full justify-center";
/* Textarea satu pola dengan input tetapi tanpa tinggi tetap: token
   input ber-h-[42px] membuat rows textarea mati dan kotak edit
   banyak baris (rute VPN) menyusut setinggi satu baris yang harus
   digulir di dalam (putaran 125). Bantalan vertikal 10px memberi
   baris pertama ruang napas yang sama dengan isian satu baris. */
export const textareaInput =
  "min-h-[104px] w-full min-w-0 rounded-md border border-strong bg-surface px-3.5 py-2.5 text-sm text-primary disabled:cursor-not-allowed disabled:border-line disabled:bg-sunken disabled:text-muted";
/* Dipertahankan untuk halaman yang masih memakainya; TableCard sendiri tidak
   lagi memakai token ini — padding selnya diatur .tbl di index.css. */
export const filterInput =
  "h-[42px] min-w-0 rounded-md border border-strong bg-surface pl-3.5 pr-9 text-sm text-primary placeholder:text-faint max-lg:h-11 disabled:cursor-not-allowed disabled:border-line disabled:bg-sunken disabled:text-muted";

/** Isian cari daftar satu pola untuk semua bilah alat (putaran 98):
 *  ikon kaca pembesar di kiri + filterInput berpadding kiri, satu
 *  lebar bersama (flex-1, maks 384px mulai sm) supaya kotak cari
 *  tidak melompat lebar antarhalaman (256/288px tetap di Settings
 *  lama vs 384/448px di daftar utama). Di mobile flex-1 membuatnya
 *  selebar baris yang tersedia di baris flex-wrap bilah alatnya.
 *  Pemanggil yang butuh perilaku lebar lain (Configured: baris
 *  sendiri di bawah sm, maks 448px) menimpa lewat wrapperClassName.
 *  Komponen tingkat modul: identitasnya stabil antar-render,
 *  jadi fokus ketik tidak hilang (alasan lama fungsi render
 *  per halaman). */
export function SearchField({ value, onChange, placeholder, ariaLabel, wrapperClassName = "relative min-w-52 flex-1 sm:max-w-sm", inputRef, maxLength }: {
  value: string; onChange: (v: string) => void; placeholder: string; ariaLabel: string; wrapperClassName?: string;
  /** Ref isian untuk pemanggil yang mengembalikan fokus sesudah
   *  "Hapus pencarian" (tab Daftar ONU/VLAN, device TR-069):
   *  tanpa ini adopsi SearchField memutus pemulihan fokus itu. */
  inputRef?: RefObject<HTMLInputElement | null>;
  /** Batas panjang kata cari backend (daftar ONU dan Logs
   *  menolak q di atas 200 karakter): tempelan raksasa berhenti
   *  di isian, bukan menjadi galat 422 (putaran 268). */
  maxLength?: number;
}) {
  return (
    <span className={wrapperClassName}>
      <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
      {/* spellCheck/autoCapitalize/autoCorrect mati dan tombol
          Enter ponsel berlabel Search: pencarian rute fokus
          mencakup serial number dan kode, garis merah ejaan,
          kapital, dan koreksi otomatis ponsel mengotori kode
          yang diketik (putaran 160, 339). */}
      {/* Karakter kontrol dibuang di isian bersama: backend
          clean_search_term menolaknya 422, tempelan ber-tab
          lama mengunci daftar di ErrorState (putaran 272). */}
      {/* Batas dijepit per code point di onChange, bukan atribut
          maxLength HTML yang menghitung unit UTF-16: ketikan
          astral lama berhenti di separuh batas backend
          (putaran 282). */}
      <input ref={inputRef} type="search" value={value} onChange={(e) => {
        const clean = e.target.value.replace(/[\u0000-\u001f\u007f]/g, "");
        onChange(maxLength ? [...clean].slice(0, maxLength).join("") : clean);
      }}
             placeholder={placeholder} aria-label={ariaLabel}
             autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" enterKeyHint="search"
             className={`${filterInput} w-full pl-9`} />
    </span>
  );
}

/** Aksi baris tabel satu pola: sebaris rata kanan, tidak pernah
 *  bertumpuk. Kolom Aksi halaman wajib cukup lebar untuk isinya
 *  (putaran 17: kolom 11% membuat Ubah/Hapus bertumpuk dan baris
 *  setinggi 110px untuk isi satu baris). */
export const rowActions = "flex flex-nowrap items-center justify-end gap-1.5";
/** Tinggi sentuh tombol kecil satu pola (putaran 243):
 *  minimal 44px di bawah lg dan 42px mulai lg, satu
 *  tinggi dengan isian form, untuk tombol sekunder
 *  diagnostik dan kartu grafik Detail ONU. Sebelumnya
 *  kelas yang sama ditulis tangan sepuluh kali sehingga
 *  target sentuh bisa menyimpang dari tinggi isian. */
export const touchH = "min-h-11 lg:min-h-[42px]";
/** Baris bungkus chip rapat satu pola (putaran 243):
 *  deretan chip atau lencana kecil yang membungkus
 *  rapat di kartu TR-069 Detail ONU dan kartu tunnel
 *  VPN. Sebelumnya kelas yang sama ditulis tangan
 *  tiga kali. */
export const chipWrapRow = "flex flex-wrap gap-x-1.5 gap-y-0.5";
/** Baris legenda titik-label satu pola (putaran 247):
 *  titik warna dan labelnya berjarak 6px sebaris untuk
 *  legenda pita status dan grafik Detail ONU, baris
 *  arah traffic panel LIVE, dan baris Rx kartu grafik
 *  Graph Data. Sebelumnya trio kelas yang sama ditulis
 *  tangan enam kali sehingga jarak titik ke label bisa
 *  menyimpang antar legenda. Pemanggil menambah bobot
 *  atau warna sesudah token. */
export const legendRow = "flex items-center gap-1.5";
/** Baris aksi formulir rata kanan satu pola
 *  (putaran 247): tombol simpan di kanan bawah
 *  formulir berjarak 16px dari isian terakhir, untuk
 *  formulir ganti password dan baris Tambah port
 *  forward serta aturan ACL kartu TR-069 Detail ONU.
 *  Sebelumnya trio kelas yang sama ditulis tangan tiga
 *  kali sehingga jarak tombol simpan bisa menyimpang
 *  antar formulir. */
export const formActionsEnd = "mt-4 flex justify-end";

/** Aksi kartu mobile satu pola: grid dua kolom, tombol selebar selnya
 *  (target sentuh 44px dari size sm di bawah lg). Flex-wrap lama
 *  menyisakan tombol yatim di baris kedua (Hapus pada kartu pengguna).
 *  Tombol terakhir ganjil diberi col-span-2 oleh pemanggil. */
/* Blok aksi kartu mobile berjarak 16px dari meta di atasnya:
   token antarblok dalam kartu yang sama dengan tombol tunggal
   Unconfigured (mt-4) dan panel Configured (mt-4); mt-3 lama
   membuat blok aksi kartu settings 4px lebih rapat dari blok
   aksi kartu daftar ONU (putaran 170). Tinggi skeleton kartu
   beraksi naik 4px mengikuti (aksi 56 menjadi 60, dua baris
   108 menjadi 112). */
export const cardActions = "mt-4 grid grid-cols-2 gap-2";

/** Metadata satu pola (label kecil di atas nilai, pola .drow
 *  prototipe): SATU bahasa label/nilai bertumpuk untuk semua permukaan
 *  (kartu mobile Configured/Unconfigured/Daftar ONU, grid Informasi
 *  OLT, statistik Graph Data) lewat komponen MetaItem di bawah,
 *  supaya label dan nilai tidak ditulis ulang per halaman dengan
 *  ukuran dan bobot yang menyimpang. Nilai membungkus penuh, tidak
 *  truncate: sel setengah lebar kartu memotong nama splitter berlabel
 *  lokasi dan tipe ONU panjang tanpa jalan pulih di sentuh.
 *  [overflow-wrap:anywhere] (bukan break-words saja): token panjang
 *  tanpa spasi (alamat hasil parse description berunderscore, serial)
 *  harus patah di tepi sel; break-word tidak memecah token seperti
 *  itu di semua konteks flex/grid sehingga nilai meluber keluar
 *  kartu di mobile (tangkapan putaran 46, Detail ONU 652). */
/* Nilai kosong tabel satu bahasa: strip redup (muted), bukan strip
   sewarna tinta yang terbaca seperti data. Kata None miring adalah
   konvensi khusus blok identitas Detail ONU (onu/detail/shared.tsx,
   acuan pemilik), bukan bahasa tabel umum; di tabel daftar dan
   settings nilai kosong selalu strip redup ini. Definisi Dash dan
   orDash kini satu sumber di data.tsx (putaran 165) dan diteruskan
   dari sini supaya pemanggil crud tidak berubah. */
export { Dash, dashSr, orDash, orDashSr };

export const metaLabel = "text-[11px] font-medium uppercase tracking-wide text-muted";
export const metaValue = "mt-0.5 text-[13px] leading-snug font-medium text-ink [overflow-wrap:anywhere]";
export const metaMono = "mt-0.5 font-mono-num text-[13px] leading-snug font-medium text-ink [overflow-wrap:anywhere]";

/** Judul kartu mobile satu bahasa (putaran 234): 15px semibold
 *  leading-snug yang membungkus utuh, satu sumber untuk semua judul
 *  kartu daftar (sebelumnya kelas yang sama ditulis tangan di sepuluh
 *  kartu rute fokus dengan text-ink yang kadang ada kadang tidak;
 *  text-ink di sini sama dengan warna body sehingga tampilan tidak
 *  berubah). Pemanggil menambah varian penempatan (block, flex-1)
 *  atau mono untuk judul berkode (serial number, nama tipe). */
export const cardTitle = "text-[15px] font-semibold leading-snug break-words text-ink";

/** Label di atas isian saringan satu bahasa (putaran 236):
 *  label kecil muted bertumpuk di atas select/tanggal bilah
 *  alat, satu sumber untuk Unconfigured, Logs, Speed Profile,
 *  ONU Types, User Management, dan tab Splitter. Sebelumnya
 *  kelas yang sama ditulis tangan di sepuluh label dengan
 *  varian responsif disisipkan di posisi berbeda-beda,
 *  sehingga celah label ke isian dan ukuran label saringan
 *  bisa menyimpang antar bilah alat. Pemanggil menambah
 *  varian lebar/urutan responsifnya sesudah token. Beda
 *  keluarga dari label Field (13px semibold tinta): label
 *  saringan memang kecil dan muted karena bilah alat adalah
 *  kontrol pendukung, bukan isian formulir. */
export const filterLabel = "flex flex-col gap-1 text-xs font-medium text-muted";

/** Transisi hover satu pola (putaran 246, dipulihkan
 *  putaran 248 sesudah terjemahan Inggris 344c268
 *  meng-inline tokennya): transisi semua properti
 *  berdurasi motion-hover 150ms ease-out (token
 *  motion-hover DESIGN 2.1) untuk permukaan klikabel
 *  rute fokus (ubin Dashboard, tautan judul perhatian
 *  dan log, tombol ikon Configured, tautan Authorize,
 *  OLT Management, dan User Management) dan tautan
 *  bersama di berkas ini (headLink, onuCardNameLink,
 *  onuRowLink, CheckField, MultiFilter, FilterChip,
 *  Jejak CLI, MobileCard). Sebelumnya trio kelas yang
 *  sama ditulis tangan belasan kali sehingga durasi
 *  atau easing hover bisa menyimpang antar permukaan.
 *  Pemanggil menambah motion-reduce dan umpan hover
 *  atau tekannya sesudah token. */
export const hoverTransition = "transition duration-[var(--motion-hover)] ease-out";

/** Tautan kepala bagian satu pola (putaran 236): tautan
 *  brand 14px di kanan kepala kartu/section ("Lihat semua",
 *  "Kelola OLT") setinggi target sentuh 44px (40px desktop)
 *  dengan bantalan px-1 py-2.5 yang diperluas margin negatif
 *  -mx-1 -my-2.5 supaya area sentuhnya melebar tanpa
 *  menggeser teks dari tepi kepala. Sebelumnya kelas yang
 *  sama ditulis tangan tiga kali di Dashboard, dan tautan
 *  kepala yang sama di tab Detail OLT dan Daftar ONU tidak
 *  memakai perluasan margin itu sehingga area sentuhnya
 *  lebih sempit dari tautan kepala Dashboard. */
export const headLink =
  `-mx-1 -my-2.5 inline-flex min-h-11 items-center px-1 py-2.5 text-sm font-medium text-brand-text ${hoverTransition} motion-reduce:transition-none hover:underline active:scale-[0.98] lg:min-h-10`;

/** Baris kontrol membungkus satu ritme (putaran 238): flex-wrap
 *  bercelah kolom 12px dan celah baris bungkus 16px untuk bilah
 *  alat dan grup kontrol rute fokus. Sebelumnya ritme yang sama
 *  ditulis tangan enam belas kali (Configured 7 termasuk grup
 *  filter dan baris desktop tersembunyi, Logs 2, Unconfigured,
 *  Users, ONU Types, Speed Profile, OLT Management, FilterBar
 *  Splitters, dan baris isian InlineSettingCard di berkas ini)
 *  sehingga celah bungkus 16px putaran 192/226 bisa
 *  menyimpang antar bilah alat. Pemanggil menambah margin dan
 *  perataan keluarganya: items-end untuk bilah alat berlabel,
 *  items-center untuk baris cari/tombol tanpa label, items-start
 *  Speed Profile (petunjuk di bawah pemilih OLT, putaran 134).
 *  Baris desktop tersembunyi menulis hidden di depan token dan
 *  md:flex sesudahnya: .hidden sesudah .flex pada CSS terbangun
 *  sehingga tampilan tidak berubah. Baris OLT Management yang
 *  semula tanpa perataan (stretch bawaan) kini items-center
 *  eksplisit setoken baris cari Configured; isian dan tombolnya
 *  sama tinggi 42/44px sehingga render identik. */
export const wrapRow = "flex flex-wrap gap-x-3 gap-y-4";
/** Tumpukan bagian satu pola (putaran 244): kolom
 *  bagian berjarak 24px Dashboard, dipakai tumpukan
 *  aslinya dan cermin skeletonnya sekaligus supaya
 *  jarak antar bagian tidak bergeser saat data tiba.
 *  Sebelumnya kelas yang sama ditulis tangan enam kali
 *  di satu berkas. Pemanggil menambah span grid sesudah
 *  token. */
export const sectionStack = "flex flex-col gap-6";

/** Baris bungkus tengah satu ritme (putaran 242): baris
 *  membungkus sejajar tengah bercelah kolom 12px dan celah
 *  baris bungkus 8px untuk pasangan teks + tombol galat,
 *  baris tombol drawer OLT, baris Perlu perhatian
 *  Dashboard, cermin banner Dashboard, dan bar aksi massal
 *  Configured. Sebelumnya ritme yang sama ditulis tangan
 *  sepuluh kali di rute fokus dan dua baris galat berkas
 *  ini sehingga celah bungkus 8px pasangan teks-tombol
 *  putaran 227-232 bisa menyimpang antar baris. Berbeda
 *  dari wrapRow (celah baris 16px untuk bilah alat
 *  berlabel): baris ini isi satu baris teks/tombol pendek
 *  sehingga celah bungkusnya 8px. Pemanggil menambah
 *  margin, warna, dan permukaan keluarganya. */
export const wrapCenterRow = "flex flex-wrap items-center gap-x-3 gap-y-2";

/** Bilah alat halaman satu ritme (putaran 240): baris
 *  bungkus wrapRow berjarak 20px ke isi di bawahnya untuk
 *  bilah alat Unconfigured, Configured (termasuk baris
 *  desktop tersembunyi), OLT Management, Users, ONU
 *  Types, Speed Profile, dan FilterBar Splitters.
 *  Sebelumnya komposisi mb-5 + wrapRow ditulis tangan
 *  delapan kali sehingga jarak bilah alat ke tabelnya
 *  bisa menyimpang antar halaman. Pemanggil menambah
 *  perataan keluarganya seperti wrapRow. Bilah Logs tetap
 *  wrapRow polos: jarak 20px-nya milik pembungkus kolom
 *  dua barisnya, bukan baris bungkusnya. */
export const toolbarRow = `mb-5 ${wrapRow}`;
/** Bilah alat sejajar tengah satu pola (putaran 243):
 *  bilah alat dengan kontrol sebaris tengah tegak untuk
 *  tab Detail OLT, TR-069, OLT Management, dan Configured.
 *  Sebelumnya komposisi yang sama ditulis tangan tujuh
 *  kali. Pemanggil menambah varian tampil sesudah token. */
export const toolbarRowCenter = `${toolbarRow} items-center`;

/** Daftar berdivide di dalam kartu satu ritme (putaran 238):
 *  jarak judul ke daftar 16px dan garis pemisah line/60 untuk
 *  daftar Dashboard dan Ringkasan Authorize beserta cermin
 *  skeletonnya. Sebelumnya kelas yang sama ditulis tangan
 *  delapan kali (Dashboard 6, Authorize 2) sehingga jarak
 *  judul ke daftar dan garis skeleton bisa menyimpang dari
 *  daftar aslinya saat salah satu diubah. */
export const divideList = "mt-4 divide-y divide-line/60";

/** Baris fakta label/nilai satu pitch (putaran 240):
 *  label kiri nilai kanan sejajar baseline, bantalan
 *  vertikal 14px (pitch 46px dengan teks 18px), teks 14px
 *  untuk daftar Ringkasan network Dashboard dan Ringkasan
 *  Authorize. Sebelumnya kelas yang sama ditulis tangan di
 *  kedua daftar sehingga pitch ringkasan bisa menyimpang
 *  antar halaman (putaran 166 menyamakan ritmenya). Isi
 *  dt/dd tetap milik pemanggil: nilai Dashboard mono
 *  semibold, nilai Authorize teks biasa. */
export const factRow = "flex items-baseline justify-between gap-4 py-3.5 text-sm";

/** Grid formulir dua kolom satu pola (putaran 238): satu kolom
 *  di mobile, dua kolom mulai sm bercelah kolom 16px untuk
 *  pasangan isian formulir Authorize, drawer Splitters, dan
 *  drawer OLT. Sebelumnya pola yang sama ditulis tangan enam
 *  belas kali, dan sepuluh titik Authorize tanpa grid-cols-1
 *  eksplisit (render sama, satu kolom bawaan grid) sehingga
 *  pasangan isian Authorize bisa menyimpang dari pasangan
 *  drawer settings. Pemanggil menambah margin atasnya. */
export const formGrid2 = "grid grid-cols-1 gap-x-4 sm:grid-cols-2";
/** Pasangan isian pendek yang tetap dua kolom di mobile
 *  (putaran 468): Type/Ratio dan Latitude/Longitude drawer
 *  Splitter serta Latitude/Longitude drawer Zone. Bertumpuk
 *  satu kolom lewat formGrid2 menambah 82px per pasangan ke
 *  drawer yang sudah harus digulir di 390x844, pola trio angka
 *  ONU Types putaran 467; nilai pasangan ini pendek sehingga
 *  kolom sekitar 163px cukup. */
export const formGrid2Always = "grid grid-cols-2 gap-x-4";

/** Meta kartu mobile satu ritme (putaran 238, ritme putaran
 *  92): meta pertama berjarak 8px dari judul kartu, meta
 *  berikutnya 4px antarbaris, teks 12px leading-relaxed muted.
 *  Sebelumnya ritme yang sama ditulis tangan delapan belas
 *  kali di kartu Logs, OLT Management, Users, ONU Types, Speed
 *  Profile, dan tiga tab Splitters sehingga jarak judul ke
 *  meta dan antarmeta bisa menyimpang antar kartu. Pemanggil
 *  menambah break-words atau font-mono-num sesudah token.
 *  Baris peringatan password sementara Users tetap literal:
 *  warnanya text-warn, keluarga lain dari meta muted. */
export const cardMetaFirst = "mt-2 text-xs leading-relaxed text-muted";
export const cardMetaNext = "mt-1 text-xs leading-relaxed text-muted";

/** Grid meta kartu mobile satu pola (putaran 240): dua
 *  kolom bercelah kolom 16px dan baris 12px berjarak 16px
 *  dari kepala kartu untuk dl meta kartu Unconfigured dan
 *  Configured. Sebelumnya kelas yang sama ditulis tangan
 *  di kedua kartu sehingga celah meta bisa menyimpang
 *  antar daftar. */
export const cardMetaGrid = "mt-4 grid grid-cols-2 gap-x-4 gap-y-3";

/** Kotak centang satu ukuran (putaran 238): glif 20px
 *  accent-brand yang tidak menyusut untuk centang Configured,
 *  popover MultiFilter, dan isian centang drawer settings rute
 *  fokus. Sebelumnya kelas yang sama ditulis tangan sembilan
 *  kali dan centang baris tabel desktop Configured tanpa
 *  shrink-0, satu-satunya centang rute fokus yang bisa
 *  menyusut di label sempit. Target sentuh tetap milik label
 *  pembungkusnya (44px), token ini hanya glifnya. */
export const checkboxClass = "size-5 shrink-0 accent-brand";

/** Subbaris sel utama dua baris (putaran 239, pola DESIGN 8):
 *  identifier/subjudul 12px muted berjarak 2px di bawah label
 *  utama sel tabel Detail OLT. Sebelumnya kelas yang sama
 *  ditulis tangan tiga belas kali (Kartu, Uplink tujuh, VLAN,
 *  Daftar ONU, pratinjau Detail OLT, Eth/WiFi Detail ONU)
 *  sehingga jarak subbaris ke label utamanya bisa menyimpang
 *  antar tabel. Pemanggil identifier mono memakai
 *  cellSubMono di bawah. */
export const cellSub = "mt-0.5 block text-xs text-muted";
/** Subbaris identifier mono satu pola (putaran 245):
 *  varian cellSub berfont mono untuk serial number
 *  subbaris sel Daftar ONU dan pratinjau Detail OLT
 *  serta identifier eth/wifi Detail ONU. Sebelumnya
 *  komposisi yang sama ditulis tangan empat kali
 *  sehingga identifier subbaris bisa kehilangan font
 *  mono-nya saat salah satu diubah. */
export const cellSubMono = `${cellSub} font-mono-num`;

/** Pembungkus gulir tabel desktop satu pola (putaran 239):
 *  tabel tersembunyi di mobile (kartu ber-pembatas yang tampil)
 *  dan bergulir menyamping di dalam pembungkusnya saja di
 *  desktop. Penahan rambatan hanya sumbu mendatar
 *  (overscroll-x-contain): contain penuh membuat halaman
 *  tidak bisa digulir tegak saat kursor di atas tabel yang
 *  meluber mendatar (keluhan pemilik 2026-12-09, terbukti
 *  Configured dan Logs berhenti di scrollY 0). Sebelumnya kelas
 *  yang sama ditulis tangan delapan kali (tab Detail OLT dan
 *  kartu Detail ONU) dalam dua varian breakpoint. Pemanggil
 *  menambah breakpoint tampilnya: lg:block untuk tabel tab
 *  Detail OLT dan TR-069, rounded-xl md:block untuk tabel
 *  Eth/WiFi dan Layanan Detail ONU yang tampil mulai tablet. */
export const tableScroll = "hidden overflow-x-auto overscroll-x-contain";
/** Pembungkus tabel desktop tampil mulai lg satu pola
 *  (putaran 243): varian breakpoint tabel tab Detail OLT
 *  dan tabel TR-069 Detail ONU. Sebelumnya komposisi yang
 *  sama ditulis tangan lima kali. */
export const tableScrollLg = `${tableScroll} lg:block`;
/** Pembungkus tabel tampil mulai md berbingkai satu pola
 *  (putaran 243): varian breakpoint tabel Eth/WiFi dan
 *  Layanan Detail ONU yang tampil mulai tablet. Sebelumnya
 *  komposisi yang sama ditulis tangan tiga kali. */
export const tableScrollMd = `${tableScroll} rounded-xl md:block`;
/** Tabel tata letak tetap satu pola (putaran 247):
 *  tabel .tbl--fixed berlebar kolom persen untuk tabel
 *  port dan layanan Detail ONU, tabel pool IP, ACL
 *  Remote, dan Profil VoIP Detail OLT, dan tabel
 *  pengaturan tab Detail OLT. Sebelumnya pasangan
 *  kelas yang sama ditulis tangan tujuh kali sehingga
 *  satu tabel bisa kehilangan tata letak tetapnya dan
 *  lebar kolom persennya diabaikan peramban. */
export const tblFixed = "tbl tbl--fixed";

/** Bilah isian skeleton satu tinggi (putaran 239): blok
 *  sunken setinggi isian asli (42px desktop, 44px sentuh di
 *  bawah lg) untuk cermin skeleton formulir Login, Graph
 *  Data, dan tab Detail OLT. Sebelumnya kelas yang sama
 *  ditulis tangan empat belas kali sehingga tinggi cermin
 *  isian bisa menyimpang dari isian aslinya saat tinggi
 *  kontrol berubah. */
export const skeletonField = "h-[42px] rounded-md bg-sunken max-lg:h-11";
/** Bilah judul skeleton satu pola (putaran 243): bilah
 *  sunken 20px selebar 160px untuk cermin judul kartu
 *  Detail ONU, Detail OLT, dan Graph Data. max-w-full
 *  menjaga bilah tidak meluber di kartu sempit; wadah
 *  ketujuh titiknya kartu di atas 300px sehingga hasil
 *  pikselnya sama dengan varian tanpa max-w-full lama. */
export const skeletonTitle = "h-5 w-40 max-w-full bg-sunken";
/** Bilah judul skeleton besar satu pola (putaran 244):
 *  bilah sunken 24px selebar 160px untuk cermin judul
 *  bagian Dashboard (Perlu perhatian, Daftar OLT,
 *  Aktivitas terbaru) yang judul aslinya 24px, pasangan
 *  skeletonTitle 20px untuk judul kartu. Sebelumnya
 *  kelas yang sama ditulis tangan tiga kali. */
export const skeletonTitleLg = "h-6 w-40 bg-sunken";
/** Kotak ikon skeleton satu pola (putaran 245): kotak
 *  sunken 16px tidak menyusut untuk cermin glif centang
 *  dan ikon kepala kartu di skeleton tab Lanjutan
 *  Detail OLT dan kartu TR-069 Detail ONU. Sebelumnya
 *  trio kelas yang sama ditulis tangan enam kali
 *  sehingga cermin glif bisa menyusut di baris sempit
 *  saat salah satu diubah. */
export const skeletonIcon = "size-4 shrink-0 bg-sunken";
/** Baris centang skeleton satu pola (putaran 245):
 *  baris cermin CheckField setinggi target sentuh
 *  44px berjarak 6px ke isian di bawahnya, untuk
 *  skeleton formulir Lanjutan Detail OLT. Sebelumnya
 *  kelas yang sama ditulis tangan lima kali sehingga
 *  tinggi cermin baris centang bisa menyimpang dari
 *  CheckField aslinya saat salah satu diubah. */
export const skeletonCheckRow = "mb-1.5 flex min-h-11 items-center gap-2.5 px-2";

/** Unit isian skeleton formulir satu pola (putaran 240):
 *  pembungkus beritme antar isian 14px (mb-3.5 Field
 *  asli), bilah label 18px, lalu bilah isian berjarak 6px
 *  setinggi isian asli untuk cermin skeleton Authorize.
 *  Sebelumnya unit yang sama ditulis tangan dua belas kali
 *  (termasuk dua peta isian) sehingga ritme cermin bisa
 *  menyimpang dari formulir aslinya. labelW untuk label
 *  pendek grid statis (w-16), fieldClass untuk kontrol
 *  radio Mode ONU yang lebih tinggi dari isian, className
 *  untuk rentang kolom pembungkus, children untuk bilah
 *  petunjuk di bawah isian. */
export function SkeletonField({ labelW = "w-24", fieldClass = skeletonField, className = "", children }: {
  labelW?: string; fieldClass?: string; className?: string; children?: ReactNode;
}) {
  return (
    <div className={`mb-3.5 ${className}`}>
      <div className={`h-[18px] ${labelW} bg-sunken`} />
      <div className={`mt-1.5 ${fieldClass}`} />
      {children}
    </div>
  );
}

/** Kepala kartu skeleton judul + deskripsi satu pola
 *  (putaran 240): bilah judul 22px dan bilah deskripsi
 *  18px berjarak 4px untuk cermin kartu formulir
 *  Authorize. Sebelumnya pasangan bilah yang sama ditulis
 *  tangan empat kali sehingga tinggi kepala cermin bisa
 *  menyimpang antar kartu. */
export function SkeletonCardHead() {
  return (
    <>
      <div className="h-[22px] w-28 bg-sunken" />
      <div className="mt-1 h-[18px] w-56 max-w-full bg-sunken" />
    </>
  );
}

/** Grid dua kolom kartu grafik satu ritme (putaran 239):
 *  satu kolom di mobile, dua kolom mulai lg bercelah 24px
 *  untuk pasangan kartu grafik Graph Data beserta cermin
 *  skeletonnya di Detail ONU. Sebelumnya kelas yang sama
 *  ditulis tangan lima kali sehingga celah antar kartu
 *  grafik dan cermin skeletonnya bisa menyimpang diam-diam. */
export const cardGrid2 = "grid gap-6 lg:grid-cols-2";
/** Grid kartu mobile daftar satu pola (putaran 249):
 *  satu kolom di ponsel, dua mulai sm, hilang mulai lg
 *  saat tabel desktop tampil, kartu sejajar atas
 *  bercelah 16px. Dipakai TableCard bersama dan tiga
 *  daftar kartu tab network Detail OLT (pool, ACL,
 *  VoIP) yang sebelumnya menulis tangan kelas yang sama
 *  tiga kali sehingga susunan kartu tab network bisa
 *  menyimpang dari kartu TableCard. */
export const cardGridMobile = "grid grid-cols-1 items-start gap-4 sm:grid-cols-2 lg:hidden";

/** Grid info statis tiga kolom satu pola (putaran 240):
 *  dua kolom di mobile, tiga mulai sm bercelah kolom
 *  16px untuk grid statis OLT/Slot/Port Authorize beserta
 *  cermin skeletonnya. Sebelumnya kelas yang sama ditulis
 *  tangan di grid asli dan cerminnya sehingga lebar kolom
 *  skeleton bisa menyimpang dari grid aslinya. */
export const infoGrid3 = "mt-4 grid grid-cols-2 gap-x-4 sm:grid-cols-3";

/** Grid ubin bucket signal satu pola (putaran 240): dua
 *  kolom di mobile, tiga mulai sm, lima mulai lg bercelah
 *  16px untuk ubin bucket Distribusi signal Dashboard
 *  beserta cermin skeletonnya. Sebelumnya kelas yang sama
 *  ditulis tangan di grid asli dan cerminnya sehingga
 *  susunan ubin skeleton bisa menyimpang dari aslinya. */
export const signalGrid = "mt-4 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-5";
/** Grid ubin KPI empat kolom halaman pengaturan TR-069
 *  dan VPN (putaran 241): dua kolom di ponsel dengan celah
 *  tegak 24px supaya ubin bertumpuk bernapas, empat kolom
 *  rapat 16px mulai lg. Kelas yang sama sebelumnya ditulis
 *  tangan di kedua halaman sehingga ritme ubin KPI bisa
 *  menyimpang antar halaman pengaturan. */
export const kpiGrid4 = "mb-6 grid grid-cols-2 gap-x-4 gap-y-6 lg:grid-cols-4 lg:gap-4";

/** Grid ubin KPI lima kolom (putaran 317): ritme celah yang
 *  sama dengan kpiGrid4, lima kolom mulai lg untuk baris KPI
 *  yang ubin kelimanya bersyarat (KPI Unknown VPN hanya
 *  tampil bila hitungannya di atas nol). */
export const kpiGrid5 = "mb-6 grid grid-cols-2 gap-x-4 gap-y-6 lg:grid-cols-5 lg:gap-4";

/** Grid ubin KPI empat kolom bercelah rata (putaran 242):
 *  dua kolom di ponsel, empat mulai lg, celah 16px rata
 *  dua arah untuk baris KPI Dashboard beserta cermin
 *  skeletonnya dan baris KPI Detail OLT beserta cerminnya.
 *  Kelas yang sama sebelumnya ditulis tangan enam kali
 *  sehingga susunan ubin cermin bisa menyimpang dari
 *  baris aslinya. Berbeda dari kpiGrid4 (celah tegak
 *  ponsel 24px untuk ubin pengaturan TR-069/VPN yang
 *  bertumpuk): ubin Dashboard/Detail OLT bercelah rata
 *  16px (DESIGN 16.4). Pemanggil menambah margin dan
 *  animasi masuk keluarganya. */
export const kpiGrid4Rata = "grid grid-cols-2 gap-4 lg:grid-cols-4";

/** Kepala kartu mobile judul + kapsul kanan satu pola (putaran 234):
 *  judul membungkus di kiri, kapsul status/hasil di kanan sejajar
 *  baris pertama judul (items-start, gap-3 putaran 136). Sebelumnya
 *  baris yang sama ditulis ulang di kartu OLT, Users, ONU Types,
 *  Speed Profile, dan Logs, termasuk pembungkus shrink-0 berlebih di
 *  sekeliling TonePill yang sudah shrink-0 sendiri. `mono` untuk
 *  judul berkode model. Kepala berstruktur lain (Configured dengan
 *  badge + kontrol, Unconfigured dengan tag OLT) tetap memakai
 *  cardTitle di markupnya sendiri. */
export function MobileCardHead({ title, mono = false, children }: {
  title: ReactNode; mono?: boolean; children?: ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-3">
      <span className={`min-w-0 ${mono ? "font-mono-num " : ""}${cardTitle}`}>{title}</span>
      {children}
    </div>
  );
}

/** Nama ONU sebagai tautan judul kartu mobile satu pola (putaran
 *  235): judul 15px brand setinggi target sentuh 44px yang membuka
 *  Detail ONU. Sebelumnya kelas yang sama ditulis tangan di kartu
 *  Daftar ONU, pratinjau Detail OLT, dan kartu grafik Graph Data
 *  (varian Graph Data menambah min-w-0; token ini memuatnya supaya
 *  nama panjang membungkus di tepi kartu dan tidak menyempitkan
 *  lencana status di sebelahnya). Isi tautan tetap span
 *  `block break-words` pemanggil. */
export const onuCardNameLink =
  `flex min-h-11 min-w-0 origin-left items-center text-[15px] font-semibold leading-snug text-brand-text ${hoverTransition} motion-reduce:transition-none hover:underline active:scale-[0.99]`;

/** Nama ONU sebagai tautan sel identitas tabel desktop satu pola
 *  (putaran 235): nama + serial number satu tautan setinggi 44px.
 *  Sebelumnya pembungkus grup yang sama ditulis tangan di
 *  Configured, Daftar ONU, dan pratinjau Detail OLT. Span nama di
 *  dalamnya sengaja tetap milik pemanggil: Configured memakai
 *  tinta yang mem-brand saat hover (putaran 124), tab OLT brand
 *  permanen seperti kartu mobilenya. */
export const onuRowLink =
  `group flex min-h-11 origin-left flex-col justify-center ${hoverTransition} motion-reduce:transition-none active:scale-[0.99]`;

/** Satu item metadata bertumpuk (dt di atas dd) di dalam <dl> grid.
 *  `mono` untuk nilai angka/serial/tanggal, `truncate` hanya untuk
 *  nilai yang memang harus satu baris dengan title penuh (serial di
 *  sel sempit Daftar ONU); nilai lain membungkus penuh. Baris
 *  horizontal label-kiri (DRow Detail ONU) adalah keluarga layout
 *  berbeda dan tetap memakai polanya sendiri. */
export function MetaItem({ label, mono = false, truncate = false, title, className = "", children }: {
  label: string;
  mono?: boolean;
  truncate?: boolean;
  title?: string;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={`min-w-0 ${className}`}>
      <dt className={metaLabel}>{label}</dt>
      <dd className={`${mono ? metaMono : metaValue} ${truncate ? "truncate" : ""}`} title={title}>{children}</dd>
    </div>
  );
}

/** Baris meta kartu mobile berfrasa segmen (pola rincian Tidak online
 *  Dashboard dan meta kartu Speed Profile): pemisah menempel pada
 *  segmen berikutnya dalam satu pembungkus flex, jadi bungkus baris
 *  hanya jatuh di antara segmen dan pemisah tidak pernah menggantung
 *  sendirian di ujung baris (tangkapan putaran 84: kartu ONU Types
 *  mematahkan "VoIP 0 ·" di tepi baris). Pemisah aria-hidden supaya
 *  pembaca layar membaca segmennya berurutan tanpa bunyi titik tengah.
 *  Segmen pendek yang tidak boleh patah di tengah frasa (mis. "ONU 475")
 *  diteruskan pemanggil sebagai node whitespace-nowrap atau string
 *  ber-NBSP; nama panjang tetap membungkus lewat break-words.
 *  `stacked` menumpuk segmen per baris tanpa pemisah untuk sel sempit
 *  yang bungkusnya pasti jatuh (sel TRAFIK VPN: pemisah membuka baris
 *  kedua sebagai yatim, tangkapan putaran 95). `stackBelowSm` sama
 *  hanya di bawah sm: desktop tetap sebaris berpemisah, mobile
 *  bertumpuk tanpa pemisah yatim di awal baris.
 *  Bentuk bertumpuk wajib selebar kontainer dan segmennya meregang
 *  penuh (bukan items-start selebar isi): lebar isi membuat token
 *  mono panjang tanpa spasi (nama koneksi PPP
 *  "2_INTERNET_R_VID_15") tidak pernah mendapat batas lebar untuk
 *  patah, lalu terpotong elipsis oleh ringkasan ber-line-clamp di
 *  kepala kartu TR-069 mobile (tangkapan putaran 99). Teks segmen
 *  memakai overflow-wrap break-word dan pembungkus segmennya tidak
 *  lagi min-w-0: anywhere lama ikut menyusutkan min-content
 *  segmen whitespace-nowrap pemanggil sehingga segmen utuh seperti
 *  "47 min ago" menyusut di baris flex lalu patah di spasinya,
 *  menyisakan "ago" yatim di baris kedua kartu PON mobile
 *  (tangkapan putaran 255). break-word tidak menyusutkan
 *  min-content: segmen nowrap membungkus utuh ke baris berikut,
 *  sedangkan token panjang tanpa spasi tetap patah di tepi
 *  kontainer karena pembungkusnya dibatasi max-w-full
 *  (putaran 255). */
export function MetaSegments({ segments, className = "", stacked = false, stackBelowSm = false }: {
  segments: ReactNode[]; className?: string; stacked?: boolean; stackBelowSm?: boolean;
}) {
  /* Bertumpuk di bawah sm: segmen meregang selebar kontainer
     (max-sm:items-stretch) supaya token mono panjang punya batas
     lebar untuk patah (putaran 99) dan teksnya rata kiri seperti
     meta lain. items-center baris sebaris yang terbawa ke arah
     kolom membuat segmen bertumpuk terpusat di tengah kartu
     (konteks Temperature KPI dan kartu VPN mobile, putaran 101). */
  return (
    <span className={`flex min-w-0 max-w-full flex-wrap gap-x-1.5 ${stacked ? "w-full flex-col gap-y-0.5" : "items-center"} ${stackBelowSm ? "max-sm:w-full max-sm:flex-col max-sm:items-stretch max-sm:gap-y-0.5" : ""} ${className}`}>
      {segments.map((s, i) => (
        <span key={i} className="flex max-w-full items-center gap-x-1.5">
          <span className="min-w-0 [overflow-wrap:break-word]">{s}</span>
          {/* Pemisah menempel di akhir segmen sebelumnya, bukan di
              awal segmen berikutnya: segmen yang membungkus ke baris
              baru tidak lagi membawa "·" yatim sebagai pemimpin
              baris (kartu Users mobile dan konteks Temperature desktop,
              putaran 96). */}
          {i < segments.length - 1 && !stacked && <span aria-hidden className={stackBelowSm ? "max-sm:hidden" : undefined}>·</span>}
        </span>
      ))}
    </span>
  );
}

/** Kartu pengaturan sebaris satu pola (Pengaturan ACS TR-069 dan Host
 *  publik OpenVPN VPN): judul section, satu isian berlabel di atas,
 *  tombol Simpan di kanan (penuh lebar di mobile), galat simpan dan
 *  catatan di bawahnya. Sebelumnya kedua halaman menulis cangkang dan
 *  baris isian yang sama sendiri-sendiri. `banner` tampil di atas
 *  baris isian (mis. status gagal dimuat), `note` di bawahnya. */
export function InlineSettingCard({ title, label, value, onChange, placeholder, disabled, canWrite, saveDisabled, saveReason, busy, onSave, error, banner, note, saved }: {
  title: string; label: string; value: string; onChange: (v: string) => void;
  placeholder?: string; disabled?: boolean; canWrite: boolean;
  saveDisabled?: boolean; busy?: boolean; onSave: () => void;
  /** Sebab Simpan mati (belum berubah, kosong, data belum terbaca):
   *  dinyatakan terlihat di bawah baris isian seperti kaki DrawerShell,
   *  bukan dibiarkan operator menebak kenapa tombol utamanya mati. */
  saveReason?: string;
  /** Simpan terakhir berhasil dan isian belum diubah lagi: penanda
   *  "Tersimpan" satu bahasa dengan retensi Graph Data, menggantikan
   *  sebab mati "Belum ada perubahan" yang sendirian terbaca seolah
   *  simpanan tidak pernah terjadi (putaran 125). Pemanggil
   *  mematikan penanda ini begitu isian diubah. */
  saved?: boolean;
  error?: string | null; banner?: ReactNode; note?: ReactNode;
}) {
  const reasonId = useId();
  const noteId = useId();
  const showReason = !!saveDisabled && !busy && !!saveReason && !saved;
  /* Isian mati (bukan Superadmin, data belum terbaca) menunjuk
     sebabnya sendiri (putaran 205): sebab mati sebelumnya hanya
     terhubung ke tombol Simpan dan catatan peran adalah paragraf
     lepas, jadi pembaca layar yang memfokuskan isian mati tidak
     mendengar sebabnya. Gabungan id sebab Simpan dan catatan. */
  const inputDescribedBy = [showReason ? reasonId : undefined, note ? noteId : undefined].filter(Boolean).join(" ") || undefined;
  // Bantalan nol di bawah lg seperti StatCard: section pipih tanpa
  // bingkai tidak boleh menggeser judul dan isiannya 20px dari rel
  // kiri halaman (tangkapan putaran 57).
  return (
    <section className="mb-6 rounded-xl border border-subtle bg-surface shadow-card max-lg:border-0 max-lg:p-0 max-lg:shadow-none lg:p-6">
      {/* Kepala polos di dalam kartu berjarak 16px ke isinya
          setoken kepala kartu Informasi/Pengaturan OLT dan kartu
          OLT Graph Data: mb-3 lama membuat dua kartu pengaturan
          sebaris ini satu-satunya kepala dalam kartu yang 4px
          lebih rapat dari saudaranya (putaran 139). */}
      <SectionHeader title={title} className="mb-4" />
      {banner}
      {/* Celah baris bungkus 16px (gap-y-4, putaran 192): tombol
          Simpan yang membungkus ke baris sendiri di ponsel
          berjarak setoken ritme judul ke isi kartu dari isian
          berlabel di atasnya, bukan 12px ritme sebaris. */}
      <div className={`${wrapRow} items-end`}>
        {/* Margin bawah Field dinetralkan di baris ini: items-end
            meratakan tombol ke tepi bawah item flex, jadi margin
            14px Field membuat tombol duduk lebih rendah dari isian. */}
        <div className="min-w-64 flex-1 [&>div]:mb-0">
          <Field label={label}>
            {/* aria-busy selagi simpan berjalan (putaran 330,
                pola select retensi Graph Data putaran 328):
                isian tetap bisa diketik, tetapi keadaan
                simpannya dinyatakan ke pembaca layar, bukan
                hanya spinner di tombol Simpan. */}
            {/* autoCapitalize/autoCorrect mati setoken isian URL
                drawer TR-069 dan host drawer OLT: kapital awal
                dan koreksi ponsel tidak boleh mengubah host
                atau URL yang diketik (putaran 348). */}
            <input className={monoInput} value={value} placeholder={placeholder} spellCheck={false} autoComplete="off" autoCapitalize="none" autoCorrect="off" inputMode="url"
                   disabled={disabled} aria-busy={busy || undefined} aria-describedby={inputDescribedBy} onChange={(e) => onChange(e.target.value)} />
          </Field>
        </div>
        {canWrite && (
          <Button variant="primary" className="w-full sm:w-auto"
                  disabled={saveDisabled} busy={busy} onClick={onSave}
                  title={showReason ? saveReason : undefined}
                  aria-describedby={showReason ? reasonId : undefined}>
            Save
          </Button>
        )}
      </div>
      {/* Sebab mati dan penanda Tersimpan adalah petunjuk di bawah
          isian: mt-1.5 setoken petunjuk Field, bukan mt-2 (putaran 173). */}
      {showReason && <p id={reasonId} className="mt-1.5 text-xs text-muted">{saveReason}</p>}
      {saved && !error && <p className="mt-1.5 text-xs text-up">Saved</p>}
      {/* Wilayah status selalu ter-render kosong lalu terisi,
          pola status salin (putaran 332): aria-live yang baru
          disisipkan bersama isinya tidak selalu diumumkan
          pembaca layar, jadi penanda Saved visual lama bisa
          lewat tanpa pengumuman. */}
      <span className="sr-only" role="status">{saved && !error ? "Saved" : ""}</span>
      {/* Galat simpan diumumkan: tanpa peran, pembaca layar hanya
          menemukan kegagalan ini bila menjelajah ulang sesudah Simpan.
          Bentuknya keluarga banner halaman yang sama: teks merah
          lepas lama terbaca galat isian padahal simpanan gagal,
          dan slot banner di kartu yang sama sudah berbentuk banner
          (putaran 115). */}
      {/* mt-4: banner galat antarblok dalam kartu 16px setoken
          slot banner di kartu yang sama (mb-4 pemanggil) dan
          sapuan banner putaran 171; mt-3 lama satu-satunya
          banner kartu pengaturan yang 4px lebih rapat. */}
      {error && <NoticeBanner tone="down" className="mt-4">{error}</NoticeBanner>}
      {note && <div id={noteId}>{note}</div>}
    </section>
  );
}

export function Field({ label, error, required, hint, className = "", children }: { label: string; error?: string; required?: boolean; hint?: ReactNode; className?: string; children: ReactNode }) {
  /* Label terikat lewat htmlFor + id suntikan ke kontrol pertama,
     pola yang sama dengan Row modal. Anak Field sering ganda (select
     plus PresetTag, atau fragmen cabang Port splitter di Authorize):
     suntikan lama yang hanya bekerja pada anak tunggal membuat
     aria-invalid hilang dan seluruh anak (termasuk teks galat dan
     tombol Coba lagi) ikut masuk nama aksesibel label. Kini label
     hanya membungkus teksnya, galat terhubung lewat aria-describedby,
     dan kontrol pertama tetap menerima id + aria-invalid walau
     anaknya larik atau fragmen. Anak komponen (PasswordInput, Select,
     Radios, VlanMulti) menerima prop aria* yang sama lewat suntikan
     komponen, bukan hanya anak DOM. Wajib ditandai `*` visual saja
     (DESIGN §16: konvensi kanonik), aria-required pada kontrol yang
     menyampaikan kewajiban ke pembaca layar. */
  const id = useId();
  const errorId = useId();
  const hintId = useId();
  /* Suntikan id + aria-* satu sumber dengan Row modal
     (injectFieldAria di ModalShell, putaran 205): salinan suntikan
     di sini dan di Row dulu menyimpang (Row tidak menghubungkan
     petunjuknya dan menimpa aria-describedby anak saat galat). */
  /* Galat menggantikan petunjuk, pola Row ModalShell dan Field
     Login (putaran 431): petunjuk interval Advanced OLT tampil
     persis di atas galat rentangnya (putaran 434), dan id
     petunjuk hanya masuk aria-describedby selagi petunjuk tampil. */
  const { node: control, controlId } = injectFieldAria(children, {
    id, label, error, errorId, required,
    hintId: hint && !error ? hintId : undefined,
  });
  return (
    <div className={`mb-3.5 ${className}`} data-field-invalid={error ? "true" : undefined}>
      {/* Satu gaya label form di seluruh aplikasi, sama dengan Row modal
          ONU (ModalShell) dan label auth: 13px semibold tinta, jarak ke
          isian 6px, jarak antar isian 14px (DESIGN §16.4). Label kecil
          muted lama membuat drawer settings terasa beda keluarga dari
          popup ONU padahal kerangka dialognya sama. */}
      <label htmlFor={controlId} className={fieldLabel}>
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </label>
      {control}
      {/* Petunjuk satu gaya dengan PasswordField: teks kecil muted di
          bawah isian, terhubung aria-describedby. Dipakai menjelaskan
          isian yang mati saat ubah (tipe OLT, nomor VLAN, CN VPN)
          supaya tombol mati tidak terbaca tanpa sebab. hint berupa
          ReactNode seperti Row ModalShell (putaran 100): petunjuk yang
          menyebut kode device (tipe terdeteksi Authorize) bisa
          memono-kan kodenya tanpa paragraf lepas di luar Field. */}
      {hint && !error && <span id={hintId} className={fieldHint}>{hint}</span>}
      {/* role=alert sama seperti galat PasswordField dan Row modal:
          galat yang muncul sesudah kirim diumumkan, bukan hanya
          terbaca lewat aria-describedby saat isian difokuskan. */}
      {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
    </div>
  );
}

/** Grup checkbox/radio settings sebagai fieldset berlegend: label grup
 *  tidak bisa menunjuk satu kontrol, jadi nama grup datang dari legend
 *  dan kewajiban/galat terhubung ke fieldset. Mengganti Field yang
 *  membungkus div checkbox (htmlFor menggantung, grup tak bernama). */
export function FieldGroup({ label, error, required, hint, className = "", children }: { label: string; error?: string; required?: boolean; hint?: ReactNode; className?: string; children: ReactNode }) {
  const errorId = useId();
  const hintId = useId();
  /* Petunjuk grup terhubung ke fieldset lewat aria-describedby
     setoken petunjuk Field (putaran 204): span lepas di dalam grup
     (daftar centang OLT drawer Users) hanya terbaca visual dan
     tidak pernah menyatu dengan nama grupnya. */
  /* Galat menggantikan petunjuk seperti Field di atas (putaran
     434): id petunjuk hanya masuk aria-describedby selagi
     petunjuk itu tampil. */
  const describedBy = [hint && !error ? hintId : undefined, error ? errorId : undefined].filter(Boolean).join(" ") || undefined;
  return (
    <fieldset className={`mb-3.5 min-w-0 ${className}`} data-field-invalid={error ? "true" : undefined}
              aria-required={required || undefined}
              aria-invalid={error ? true : undefined}
              aria-describedby={describedBy}>
      <legend className={fieldLabel}>
        {label}
        {required && <span aria-hidden className="text-down"> *</span>}
      </legend>
      {children}
      {hint && !error && <span id={hintId} className={fieldHint}>{hint}</span>}
      {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
    </fieldset>
  );
}

/** Baris checkbox satu pola untuk semua form settings: kotak dan label
 *  sebaris dalam satu target sentuh 44px (label di atas kotak sendirian
 *  membuat target kecil dan ruang vertikal terbuang). Anak = input checkbox
 *  pemanggil (register/checked tetap milik pemanggil). */
export function CheckField({ label, hint, error, inset = false, children }: {
  label: string; hint?: ReactNode; error?: string;
  /* Baris di dalam kartu sisipan bg-subtle (sakelar Advanced
     Detail OLT): hover bg-sunken bawaan tidak terlihat karena
     --bg-sunken alias --bg-subtle yang sama dengan latar
     kartunya, dan bantalan px-2 label membuat kotak centang
     menjorok 8px dari tepi isian dan teks di bawahnya.
     Varian inset menggeser label -mx-2 supaya kotak centang
     rata tepi kartu dan hover-nya bg-surface yang kontras
     di kedua tema (putaran 436). */
  inset?: boolean; children: ReactNode;
}) {
  /* Hint/error sekeluarga Field (putaran 407): checkbox yang
     keadaannya terikat aturan pasangan (Active profil TR-069
     default) butuh petunjuk dan galat yang sama terbacanya
     dengan isian lain, bukan paragraf lepas di luar label. */
  const id = useId();
  const errorId = useId();
  const hintId = useId();
  /* Galat menggantikan petunjuk seperti Field di atas (putaran
     434): id petunjuk hanya masuk aria-describedby selagi
     petunjuk itu tampil. */
  const { node: control } = injectFieldAria(children, {
    id, label, error, errorId, hintId: hint && !error ? hintId : undefined,
  });
  return (
    <div className="mb-1.5" data-field-invalid={error ? "true" : undefined}>
      <label className={`flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm text-ink ${hoverTransition} motion-reduce:transition-none active:scale-[0.99] ${inset ? "-mx-2 hover:bg-surface" : "hover:bg-sunken"}`}>
        {control}
        <span>{label}</span>
      </label>
      {hint && !error && <span id={hintId} className={fieldHint}>{hint}</span>}
      {error && <span id={errorId} className={fieldError} role="alert">{error}</span>}
    </div>
  );
}

export function Drawer({ title, onClose, onSubmit, busy, busyLabel, error, dirty, disabled, disabledReason, children, submitDescribedBy }: {
  title: string; onClose: () => void; onSubmit: () => void; busy?: boolean; error?: string;
  dirty?: boolean; disabled?: boolean; disabledReason?: string; children: ReactNode;
  /** Label tombol utama selagi sibuk, diteruskan ke DrawerShell:
      pemanggil yang sibuknya bukan simpan (mis. deteksi community
      drawer OLT) menyebut fase yang benar, bukan Saving bawaan
      (putaran 387). */
  busyLabel?: string;
  /** Id paragraf akibat Simpan di badan drawer, diteruskan ke
      tombol Simpan DrawerShell (putaran 205). */
  submitDescribedBy?: string;
}) {
  return (
    <DrawerShell title={title} onClose={onClose} onSubmit={onSubmit} busy={busy} busyLabel={busyLabel} error={error} dirty={dirty} disabled={disabled} disabledReason={disabledReason} submitDescribedBy={submitDescribedBy}>
      {children}
    </DrawerShell>
  );
}

/** Dialog konfirmasi kecil lewat ConfirmShell (ModalShell): SATU backdrop
 *  `bg-black/40 blur 3px` dari ModalFrame, tanpa backdrop sendiri di sini.
 *  `danger` default true (Hapus): pemanggil yang aksinya BUKAN destruktif
 *  (mis. Simpan retensi GraphData) wajib mengisi danger={false} supaya tombol
 *  aksinya primary cobalt, bukan rose. */
export function Confirm({ title, body, action, onConfirm, onClose, error, busy, dirty, disabled, disabledReason, danger = true, children }: {
  title: string; body: string; action: string; onConfirm: () => void; onClose: () => void;
  error?: string; busy?: boolean; dirty?: boolean; disabled?: boolean; disabledReason?: string; danger?: boolean; children?: ReactNode;
}) {
  return (
    <ConfirmShell title={title} body={body} action={action} danger={danger} onConfirm={onConfirm}
                  onClose={onClose} error={error} busy={busy} dirty={dirty} disabled={disabled} disabledReason={disabledReason}>
      {children}
    </ConfirmShell>
  );
}

/** Jejak CLI satu aksi push ke OLT: perintah yang dikirim + respons mentah device.
 *  Hanya untuk sesi saat ini (hilang saat drawer/dialog ditutup) — histori permanen tetap
 *  di halaman Logs. Dipakai tab VLANs dan Interfaces, jangan tulis ulang per halaman.
 */
/** Tampilan memuat status job yang belum selesai (keputusan pemilik
 *  2026-12-05): pemutar + label status + detik berjalan + bar
 *  kemajuan tak tentu, menggantikan teks polos "Job #N: berjalan".
 *  Detik dihitung dari started_at (atau created_at saat mengantre)
 *  dan berdetak tiap detik selama komponen tampil. */
function JobLoading({ jobId, status, since }: {
  jobId: number; status: string | undefined; since: string | null | undefined;
}) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(t);
  }, []);
  const started = since ? Date.parse(since) : NaN;
  const secs = Number.isFinite(started)
    ? Math.max(0, Math.floor((now - started) / 1000)) : null;
  /* Job sinkron bisa berjalan menit-menitan: "150 detik" terbaca
     lambat, jadi menit dipisah supaya lamanya langsung tertangkap.
     Hitungan detik disembunyikan dari pembaca layar: wilayah
     role=status yang berubah tiap detik akan diumumkan berulang. */
  const dur = secs === null ? null
    : secs < 60 ? `${secs} sec`
    : `${Math.floor(secs / 60)} min ${secs % 60} sec`;
  /* Tanpa aria-label: wilayah status mengumumkan perubahan isi teksnya;
     aria-label pada wilayah hidup menimpa isi itu di sebagian pembaca
     layar sehingga perubahan label status tidak terumumkan. Teksnya
     sendiri sudah menyebut nomor job dan statusnya. */
  return (
    <div role="status">
      <p className="flex items-center gap-1.5 text-muted">
        <CircleNotch size={14} aria-hidden
                     className="shrink-0 animate-spin text-brand motion-reduce:animate-none" />
        <span>
          Job #{jobId}: {jobStatusLabel(status)}
          {dur !== null && <span aria-hidden>{` · ${dur}`}</span>}
        </span>
      </p>
      <div className="mt-2 h-1 overflow-hidden rounded-full bg-line" aria-hidden>
        <div className="h-full w-1/3 rounded-full bg-brand animate-[job-progress_1.2s_ease-in-out_infinite] motion-reduce:animate-none" />
      </div>
    </div>
  );
}

export function JobTrace({ jobId }: { jobId: number | null }) {
  const { data: job, isError, error, refetch, isFetching } = useJob(jobId);
  /* Kotak jejak satu sumber untuk cabang galat dan cabang normal
     (putaran 234): kelas yang sama sebelumnya ditulis dua kali di
     komponen ini sehingga bantalan kotaknya bisa menyimpang antara
     keadaan gagal dan berhasil. */
  const box = "mt-3 rounded-sm bg-sunken px-3.5 py-2.5 text-xs";
  if (jobId === null) return null;
  // Query job gagal (mis. 404/403): polling berhenti di useJob, jadi
  // tanpa cabang ini labelnya "menunggu" selamanya. Tampilkan galat
  // jujur dengan jalan coba lagi.
  if (isError) {
    return (
      <div className={box}>
        {/* gap-3 setoken baris galat teks + tombol Coba lagi lain
            (putaran 227-229): gap-2 lama menempelkan tombol Coba
            lagi ke pesan galat jobnya, satu-satunya klaster
            teks-tombol 8px yang tersisa di jejak job bersama
            (putaran 230). */}
        <p className={`${wrapCenterRow} text-down`} role="alert">
          Job #{jobId} status could not be read{error?.message ? `: ${error.message}` : ""}.
          {/* Try Again yang berhasil melepas kotak galat jejak
              job ini dari DOM bersama tombol terfokusnya, jadi
              fokus jatuh ke body tepat saat status job pulih di
              semua pemakai JobTrace (modal dan halaman); pulihkan
              lewat helper bersama ke kontrol aktif pertama yang
              terlihat di section, main, form, atau dialog
              terdekat, hanya bila fokus sudah di body, sedangkan
              Try Again yang gagal lagi masih tampil dan tetap
              dipulihkan Button ke tombolnya sendiri (putaran 520). */}
          <Button size="sm" variant="secondary" aria-label={`Try Again reading job #${jobId} status`} onClick={(e) => void retryRestoringFocus(() => refetch(), e.currentTarget.closest('section, main, form, [role="dialog"]'))} busy={isFetching}>Try Again</Button>
        </p>
      </div>
    );
  }
  const trace = (job?.result as { debug_log?: { command?: string; output?: string } } | null)
    ?.debug_log;
  const done = job ? jobIsDone(job.status) : false;
  const failed = jobStatusIs(job?.status, "failed");
  /* Dibatalkan bukan selesai berhasil: centang hijau lama
     mengaku job tuntas padahal ia berhenti sebelum selesai
     (putaran 287). */
  const cancelled = jobStatusIs(job?.status, "cancelled");
  return (
    /* De-boxing §6: tanpa border sendiri (sudah di dalam modal berborder) —
       latar sunken; status gagal tetap terbaca lewat teks text-down.
       Bantalan px-3.5/py-2.5 dan pre p-3.5 (putaran 136): kotak
       lama px-3/py-2 dengan pre p-2 menempelkan teks kode 8px ke
       tepi, paling rapat di antara blok kode aplikasi. */
    <div className={box}>
      {done ? (
        /* Selesainya job diumumkan: JobLoading (role=status) lepas
           saat job selesai, jadi tanpa peran di sini hasil akhir
           hanya terbaca bila operator menjelajah ulang. Gagal memakai
           alert, sama seperti toast hasil job. */
        <p role={failed ? "alert" : "status"} className={`flex items-center gap-1.5 ${failed ? "text-down" : cancelled ? "text-warn" : "text-muted"}`}>
          {failed || cancelled
            ? <XCircle size={14} aria-hidden className="shrink-0" />
            : <CheckCircle size={14} aria-hidden className="shrink-0 text-up" />}
          <span>
            Job #{jobId}: {jobStatusLabel(job?.status)}
            {job?.error_message ? `: ${job.error_message}` : ""}
          </span>
        </p>
      ) : (
        <JobLoading jobId={jobId} status={job?.status}
                    since={job?.started_at ?? job?.created_at} />
      )}
      {trace ? (
        <details className="mt-1">
          {/* Satu-satunya summary aplikasi: warna hovernya
              memudar setoken permukaan hover lain, bukan
              menyentak (putaran 188). */}
          <summary className={`flex min-h-11 origin-left cursor-pointer items-center text-muted ${hoverTransition} hover:text-ink motion-reduce:transition-none active:scale-[0.99] active:text-ink`}>CLI trace<span className="sr-only"> for job #{jobId}</span></summary>
          {/* Daerah gulir harus bisa difokus keyboard supaya isinya
              bisa digulir tanpa mouse. */}
          {/* text-xs + font-mono-num setoken blok pre lain
              (skrip VPN, log TR-069, terminal CLI): tanpa
              text-xs jejak tampil 13-14px warisan induknya,
              lebih besar dari blok kode saudaranya, dan
              digitnya tidak tabular (putaran 161). */}
          {/* overscroll-x-contain setoken blok pre lain: geser
              mendatar yang mentok tidak merambat, gulir tegak
              yang mentok merambat alami ke halaman/badan dialog
              (contain penuh menahan gulir tegak, keluhan pemilik
              2026-12-09). */}
          {/* role=region + nomor job (putaran 331): pre generik
              tidak mengekspos aria-label, dan beberapa jejak
              sehalaman bernama CLI trace yang sama persis. */}
          <pre tabIndex={0} role="region" aria-label={`CLI trace for job #${jobId}`} className="mt-1.5 max-h-48 overflow-auto overscroll-x-contain bg-surface p-3.5 font-mono-num text-xs whitespace-pre-wrap break-words">
            {`$ ${trace.command ?? "—"}\n${trace.output ?? ""}`.trim()}
          </pre>
        </details>
      ) : (
        done && <p className="mt-1 text-muted">No CLI trace for this job.</p>
      )}
    </div>
  );
}

/** Baris daftar mobile DESIGN §8/§12.10 (maks 3 baris: identitas+status, mono
 *  redup, angka penentu keputusan). Barisnya sendiri BUKAN kartu berkotak
 *  (bahasa kartu 2026-10-29): tanpa bingkai, tanpa latar sendiri, tanpa
 *  shadow, tanpa tinggi minimum — baris menyatu dengan kartu tabel induk
 *  dan dipisah dari baris lain oleh pembatas container TableCard
 *  (divide-y), dengan napas vertikal py-3. Pola yang sama dipakai semua
 *  `card` di bawah supaya daftar HP tidak ditulis ulang per halaman
 *  dengan struktur berbeda-beda. */
export function MobileCard({ children, onClick, className = "" }: { children: ReactNode; onClick?: () => void; className?: string }) {
  /* Kartu mandiri (desain ulang 2026-12-01): tiap baris mobile adalah kartu
     putih berborder di atas tray bg-subtle TableCard, bukan baris divide-y
     dalam satu lembar — daftar terasa seperti aplikasi. `className` untuk
     aksen status (border-l berwarna) dari pemakai. */
  const cls = `rounded-xl border border-subtle bg-surface p-5 shadow-card ${className}`;
  /* Klik kartu hanya kemudahan mouse/sentuh (putaran 335): kartu klik
   *  lama role="button" tabIndex 0, padahal kartu Configured dan daftar
   *  OLT berisi kontrol interaktif sendiri (checkbox, chevron, tombol
   *  Edit/Check/Delete) — keturunan role button bersifat presentasional
   *  bagi teknologi bantu, jadi kontrol di dalamnya tidak terekspos
   *  sebagaimana mestinya (nested-interactive). Pembuka aslinya kini
   *  tautan/tombol judul berkualifikasi di tiap pemanggil; article ini
   *  tidak lagi perhentian Tab dan isinya terbaca utuh mode jelajah. */
  return onClick ? (
    <article onClick={onClick} className={`${cls} cursor-pointer ${hoverTransition} motion-reduce:transition-none active:scale-[0.99] active:bg-subtle`}>{children}</article>
  ) : (
    <article className={cls}>{children}</article>
  );
}

/** Panel tabel + state memuat/gagal/kosong, dipakai semua tabel Settings.
 *  `card` (opsional): bila diisi, di bawah 768px tabel diganti daftar kartu
 *  DESIGN §12.10 dan tabel hanya tampil di md ke atas; tanpa `card`, tabel
 *  tetap scroll horizontal di dalam container (bukan di level halaman). */
/** Kolom tabel: string polos, atau objek bila header butuh node sendiri
 *  (mis. checkbox select-all) atau class sembunyi di bawah 1280px — class yang
 *  sama wajib dipakai di <td> halaman itu, karena <th> dirender TableCard. */
export type TableColumn = string | { label: string; className?: string; header?: ReactNode };

/* Windowing TableCard (DESIGN "Virtualisasi wajib di atas 200 baris"):
 *  ambang dihitung dari baris yang benar-benar ter-mount, bukan dari jumlah
 *  data: TableCard me-mount DUA cabang (kartu mobile + baris tabel, satu
 *  disembunyikan CSS) sehingga 100 baris data = 200 baris ter-render. Di atas
 *  ambang itu hanya 50 baris pertama yang dirender, lalu sentinel di ujung
 *  section (IntersectionObserver, rootMargin 600px) menambah 50 baris tiap
 *  kali pengguna mendekati ujung — tanpa library baru, tanpa tinggi baris
 *  tetap (kartu mobile tingginya variabel, jadi virtualisasi posisi-absolut
 *  dengan tinggi estimasi akan melompat saat estimasi meleset).
 *  Yang sengaja TIDAK berubah: thead (termasuk checkbox select-all) selalu
 *  dirender penuh, urutan/sortir tetap dari server, filter di luar TableCard,
 *  dan kolom hidden di bawah 1280px tetap dari class halaman. `shown` tidak
 *  di-reset saat data berubah (mis. auto-refresh 60 detik): me-reset akan
 *  melipat daftar saat pengguna sedang scroll dalam; slice memotong sendiri
 *  bila data menyusut, dan bila filter berubah daftar baru tetap tampil penuh
 *  bila di bawah ambang. Tanpa IntersectionObserver (browser sangat lama)
 *  tampil tombol "Muat baris lagi" sebagai fallback — di browser modern
 *  tombol ini tidak pernah muncul. */
const TABLE_WINDOW_AT = 100;
const TABLE_CHUNK = 50;

export function TableCard<T>({ query, columns, caption, empty, emptyAction, emptyIcon, errorAction, errorRetry = true, row, card, loadingText, cardPageSize, cardPage: cardPageProp, onCardPageChange, tallRows = false, skeletonRowClass, skeletonHeadClass = "h-[43px]", cardSkeletonHeight, cardSkeletonClass, resetKey }: {
  query: { isPending: boolean; isError: boolean; isFetching?: boolean; isPlaceholderData?: boolean; error: Error | null; data?: T[]; dataUpdatedAt?: number; refetch: () => void };
  columns: TableColumn[];
  /** Nama tabel untuk pembaca layar (caption sr-only): tanpa ini
   *  navigasi tabel mengumumkan tabel tanpa nama dan halaman
   *  bertabel banyak (TR-069) tidak bisa dibedakan. */
  caption: string;
  empty: string;
  emptyAction?: ReactNode;
  /** Ikon konteks keadaan kosong (satu bentuk dengan tab network OLT). */
  emptyIcon?: ReactNode;
  /** Aksi pemulihan keadaan galat di samping Try Again (putaran 274):
   *  galat filter hantu (404 backend) tidak pernah sembuh dengan
   *  mencoba lagi, jadi halaman berfilter meneruskan Reset filters
   *  ke sini; tampil di ErrorState dan di banner basi. */
  errorAction?: ReactNode;
  /** false menyembunyikan Try Again keadaan galat (putaran 300):
   *  galat yang tidak pernah sembuh dengan mencoba lagi (filter
   *  404) hanya menawarkan aksi pemulihannya. */
  errorRetry?: boolean;
  row: (item: T) => ReactNode;
  card?: (item: T) => ReactNode;
  loadingText: string;
  /** Paginasi kartu mobile saja; tabel desktop tetap utuh. Daftar
   *  kartu panjang (48 port PON = halaman 13.005px di ponsel, probe
   *  putaran 67) terpaginasi seperti grafik per ONU Graph Data. */
  cardPageSize?: number;
  /** Halaman kartu terkendali alamat (putaran 285): pemanggil
   *  yang menulis halaman kartu ke URL meneruskan pasangan
   *  ini; tanpa itu halaman kartu state internal seperti
   *  sebelumnya. Mode terkendali: resetKey tidak lagi
   *  mereset halaman kartu (pemanggil mereset lewat alamat
   *  saat pencarian/halaman berubah). */
  cardPage?: number;
  onCardPageChange?: (page: number) => void;
  /** Baris tabel dua baris (identitas + subbaris): skeleton meniru
   *  pitch 63px barisnya, bukan 47px baris satu baris. */
  tallRows?: boolean;
  /** Kelas tinggi bar skeleton per tabel (pitch baris asli di
   *  luar 63px tall): diteruskan ke Skeleton sebagai rowClass. */
  skeletonRowClass?: string;
  /** Kelas tinggi bar kepala skeleton: kepala tabel berkepala dua
      baris (label kolom panjang membungkus) setinggi 59px, bukan
      43px satu baris (putaran 163). */
  skeletonHeadClass?: string;
  /** Tinggi kartu mobile tabel ini untuk skeleton (px): padanan
   *  tallRows di wilayah kartu, diikat peran yang sama bila
   *  tombol aksi kartu hanya tampil untuk peran itu. Tanpa ini
   *  skeleton memakai 112px kartu pendek (putaran 119). */
  cardSkeletonHeight?: number;
  /** Kelas tinggi skeleton kartu per rentang lebar bila tinggi
   *  kartu aslinya berubah mengikuti lebar: diteruskan ke Skeleton
   *  sebagai mobileCardClass (putaran 543, kartu Unconfigured). */
  cardSkeletonClass?: string;
  /** Kunci reset halaman kartu dan windowing saat filter/halaman
   *  server berubah, tanpa remount: key remount lama memutar
   *  ulang animasi entrance section tiap ketikan pencarian
   *  sehingga tabel berkedip dan bergeser 8px di tengah
   *  pengetikan (putaran 124). */
  resetKey?: string;
}) {
  const rows = query.data ?? [];
  // Pernah ada data = query pernah sukses (dataUpdatedAt terisi) atau
  // pemanggil menyerahkan array hasil muatan. Galat penyegaran latar
  // dengan data lama tidak mengganti isi tabel dengan layar galat:
  // data terakhir tetap tampil dengan banner penyegaran gagal.
  const hasData = query.dataUpdatedAt !== undefined
    ? query.dataUpdatedAt > 0
    : query.data !== undefined;
  const staleError = query.isError && hasData && !query.isPending;
  const windowing = rows.length > TABLE_WINDOW_AT;
  const [shown, setShown] = useState(TABLE_CHUNK);
  const sentinelRef = useRef<HTMLDivElement | null>(null);
  const shownRows = windowing ? rows.slice(0, shown) : rows;
  // Paginasi kartu: halaman dijepit ke rentang sah supaya penyegaran
  // data yang menyusut tidak menyisakan halaman kartu kosong.
  const [cardPageState, setCardPageState] = useState(1);
  const controlled = cardPageProp !== undefined && onCardPageChange !== undefined;
  const cardPage = controlled ? cardPageProp : cardPageState;
  const setCardPage = (p: number) => { if (controlled) onCardPageChange(p); else setCardPageState(p); };
  const cardPages = cardPageSize ? Math.max(1, Math.ceil(rows.length / cardPageSize)) : 1;
  const safeCardPage = Math.min(cardPage, cardPages);
  /* State halaman kartu ikut dijepit: render saja yang dijepit
     lama membuat halaman lama hidup lagi saat baris menyusut
     lalu membesar tanpa resetKey berubah (putaran 282). */
  useEffect(() => { if (cardPage > cardPages) setCardPage(cardPages); }, [cardPage, cardPages]); // eslint-disable-line react-hooks/exhaustive-deps
  const cardRows = cardPageSize
    ? rows.slice((safeCardPage - 1) * cardPageSize, safeCardPage * cardPageSize)
    : shownRows;
  /* Filter atau halaman server berubah: halaman kartu dan
     windowing kembali ke awal lewat effect, bukan remount,
     supaya animasi entrance section tidak berputar ulang. */
  useEffect(() => {
    if (!controlled) setCardPageState(1);
    setShown(TABLE_CHUNK);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [resetKey]);
  /* Data lama yang tampil selagi query kunci baru berjalan
     (keepPreviousData sesudah filter berubah) dinyatakan
     sedang dimuat: tanpa penanda, baris lama terbaca sebagai
     hasil filter baru. Penyegaran latar kunci yang sama bukan
     placeholder, jadi tabel tidak meredup tiap poll berkala. */
  const staleFetch = !!query.isPlaceholderData && hasData && !query.isPending;
  /* Daftar lama yang kosong selagi filter atau halaman baru dimuat
     (placeholder) tidak boleh tampil sebagai keadaan kosong pilihan
     baru: pesan kosong dan aksinya menilai filter yang datanya belum
     tiba. Keadaan itu tetap skeleton sampai data barunya tiba (pola
     Unconfigured putaran 132, kini terpusat untuk semua TableCard:
     Configured, Logs, tab Daftar ONU, device TR-069). Galat
     penyegaran tetap menjawab banner basinya di atas keadaan
     terakhir, bukan skeleton. */
  const pendingEmpty = !!query.isPlaceholderData && hasData && rows.length === 0 && !query.isError;
  const showSkeleton = query.isPending || pendingEmpty;
  useEffect(() => {
    if (!windowing) return;
    const el = sentinelRef.current;
    if (!el || typeof IntersectionObserver === "undefined") return;
    const io = new IntersectionObserver((entries) => {
      if (entries.some((e) => e.isIntersecting)) {
        setShown((s) => Math.min(s + TABLE_CHUNK, rows.length));
      }
    }, { rootMargin: "600px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [windowing, rows.length]);
  return (
    /* Entrance hanya untuk isi yang sudah tiba: saat pending,
       animasi fadeUp 300ms dari opacity 0 membuat bar skeleton
       nyaris tak terlihat di awal muat (tangkapan fallback
       putaran 121/122), padahal token barnya sama dengan
       skeleton Dashboard dan Authorize yang tampil seketika
       penuh. Skeleton tampil penuh seketika; tabel, keadaan
       kosong, dan galat tetap fadeUp saat menggantikannya. */
    <section aria-busy={staleFetch || undefined} className={`${showSkeleton ? "" : "entrance"} ${tableCardShell}`}>
      {staleError && (
        <div className="p-4 pb-0 max-lg:px-0">
          <StaleBanner onRetry={errorRetry ? () => query.refetch() : undefined} busy={query.isFetching} action={errorAction} />
        </div>
      )}
      {showSkeleton ? (
        <>
          {/* Bar kepala mencerminkan thead asli (43px: bantalan sel
              13px dua sisi + baris teks kepala 16px + garis bawah
              1px, fill subtle) supaya tabel tidak melompat turun
              saat data menggantikan skeleton. Hanya desktop:
              di bawah lg daftar berwujud kartu tanpa kepala. */}
          <div aria-hidden className={`hidden ${skeletonHeadClass} border-b border-strong bg-subtle lg:block`} />
          <Skeleton text={loadingText} rows={4} tall={tallRows} rowClass={skeletonRowClass} mobileCards={!!card} mobileCardHeight={cardSkeletonHeight} mobileCardClass={cardSkeletonClass} />
        </>
      ) : query.isError && !hasData ? (
        <ErrorState message={query.error?.message ?? "Failed to load"} onRetry={errorRetry ? () => query.refetch() : undefined} retryBusy={query.isFetching} action={errorAction} />
      ) : rows.length === 0 ? (
        /* Keadaan kosong satu bentuk dengan tab OLT: pesan di atas, satu
           aksi di bawahnya, rata tengah. Bentuk lama menaruh tombol
           sebaris teks sehingga tombol tambah terbaca menempel kalimat. */
        <EmptyState message={empty} action={emptyAction} icon={emptyIcon} />
      ) : (
        <>
          {/* Data lama selagi filter baru dimuat: isi meredup dan
              keadaan memuat terumumkan, data tetap terbaca
              sebagai data terakhir, bukan hasil filter baru. */}
          {staleFetch && <p className="sr-only" role="status">Loading the latest data…</p>}
          <div className={staleFetch ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}>
          {card && (
            /* Di bawah lg (wilayah navigasi bawah, termasuk tablet
               768-1023): kartu putih terpisah berjarak 16px, tepi kartu
               sejajar tepi kolom konten (judul dan filter) — bukan lagi
               baris divide-y dalam satu lembar (desain ulang 2026-12-01
               atas perintah pemilik). Tabel berkolom persen tetap mulai
               lg: pada 768-1023 tabel itu membungkus berlebihan dan
               meluber, sedangkan kartu memuat data yang sama. Satu
               ritme jarak untuk semua daftar: halaman tidak lagi
               menambah margin sendiri per kartu. */
            /* Tablet (sm sampai lg) dua kolom: kartu selebar ponsel
               berdampingan, bukan satu kartu selebar layar yang
               separuh isinya kosong. Ponsel tetap satu kolom. */
            <div className={cardGridMobile}>{cardRows.map(card)}</div>
          )}
          {card && cardPageSize && cardPages > 1 && (
            /* Celah baris bungkus 16px (gap-y-4) setoken PageFooter
               di bawahnya (putaran 234 menyamakan ritme bungkus
               footer/pager ke 16px): hitungan kartu yang membungkus
               ke atas pager ringkasnya berjarak sama dengan
               tumpukan hitungan-pager footer servernya. Di ponsel
               hitungan + pager ringkas tidak muat sebaris (terukur
               476: pager menempel tepi kiri x20 di atas footer
               server yang terpusat), jadi tumpukannya terpusat
               seperti PageFooter mobile; mulai sm keduanya muat
               sebaris dan kembali ke dua tepi. */
            <div className="mt-4 flex flex-wrap items-center justify-center gap-x-3 gap-y-4 sm:justify-between lg:hidden">
              {/* Satu bahasa hitungan dengan PageFooter (putaran 100):
                  angka mono, satuan "kartu" menyebut yang dihitung
                  adalah halaman kartu di dalam daftar ini (bukan
                  total server PageFooter di bawahnya), titik akhir. */}
              {/* "on this page": angka kartu adalah potongan halaman
                  server yang sedang tampil, bukan total daftar di
                  footer bawahnya; tanpa kualifikasi itu "50 cards"
                  terbaca total daftar (putaran 329). */}
              <p className="text-xs text-muted" aria-live="polite">
                Showing <span className="font-mono-num">{nf.format((safeCardPage - 1) * cardPageSize + 1)}</span> to <span className="font-mono-num">{nf.format((safeCardPage - 1) * cardPageSize + cardRows.length)}</span> of <span className="font-mono-num">{nf.format(rows.length)}</span> {pluralUnit("card", rows.length)} on this page.
              </p>
              {/* Pager kartu ringkas (putaran 104): potongan lokal di
                  dalam halaman server tidak tampil setara pager
                  server PageFooter di bawahnya. Dua deret nomor
                  identik bertumpuk terbaca duplikasi (tangkapan
                  Configured mobile); panah + "Halaman X dari Y"
                  menyatakan pager ini sekunder. */}
              <Pagination compact page={safeCardPage} pages={cardPages} onPage={setCardPage} label={`Pagination ${caption} cards`} />
            </div>
          )}
          {/* overscroll-x-contain: geser tabel mendatar yang
              mentok di tepi tidak merambat menjadi navigasi
              overscroll peramban, tetapi gulir tegak tetap
              merambat ke halaman (contain penuh menahan gulir
              tegak saat kursor di atas tabel, keluhan pemilik
              2026-12-09). */}
          <div className={`overflow-x-auto overscroll-x-contain ${card ? "hidden lg:block" : ""}`}>
            {/* Kolom berlebar persen (w-[..%]) memakai layout tetap supaya
                tabel renggang tidak menyebar (prototipe putaran 12). */}
            <table className={`tbl ${columns.some((c) => typeof c !== "string" && /w-\[/.test(c.className ?? "")) ? "tbl--fixed" : ""}`}>
              <caption className="sr-only">{caption}</caption>
              {/* Bahasa kartu 2026-10-29 (DESIGN §8): section di atas adalah
               *  SATU kartu lembut (audit §3.1 2026-11-30: w-full rounded-xl
               *  12px + border-subtle + bg-surface + shadow-sm, wrapper
               *  luar; wrapper dalam overflow-x-auto di bawah supaya sudut
               *  tidak terpotong saat scroll horizontal) di atas latar
               *  halaman app, dan tabel di dalamnya berbasis pembatas —
               *  bukan kartu per baris.
               *  State loading/empty/error tetap di dalam kartu ini, tidak
               *  dikeluarkan dari section. Tabel ini tanpa modifier sticky/
               *  inset (keduanya dihapus total, jangan dihidupkan lagi).
               *  Padding/garis/header/hover tabel diatur di bagian TABEL
               *  TERPUSAT di frontend/src/styles/index.css — itu sumber
               *  kebenarannya, jangan menulis ulang bg, padding, atau
               *  border di <table>/<th> di sini. Header tabel TIDAK PERNAH
               *  sticky (putusan terkunci DECISIONS.md 2026-10-29: konten
               *  tidak boleh tertutup header; sticky + pembungkus overflow-x
               *  selalu rusak di satu browser, laporan 2026-10-28/29) —
               *  jangan mengembalikan sticky dalam bentuk apa pun. thead
               *  hanya pembungkus tanpa class dan <tr> header sengaja tanpa
               *  border. Tabel memakai border-separate, dan garis digambar
               *  lewat sel karena border di <tr> diabaikan di model itu.
               *  Jangan kembalikan ke border-collapse. Aksi dalam baris
               *  memakai teks tenang warna fiber (varian quiet), bukan
               *  tombol dan bukan biru contoh. Class per kolom
               *  (col.className) tetap dipertahankan apa adanya di tiap <th>. */}
              <thead>
                <tr>{columns.map((c, i) => {
                  const col = typeof c === "string" ? { label: c } : c;
                  return <th key={col.label || i} scope="col" className={col.className ?? ""}>{col.header ?? col.label}</th>;
                })}</tr>
              </thead>
              <tbody>{shownRows.map(row)}</tbody>
            </table>
          </div>
          {windowing && shown < rows.length && (
            typeof IntersectionObserver === "undefined" ? (
              <div className="p-2">
                <Button size="sm" variant="secondary"
                        onClick={() => setShown((s) => Math.min(s + TABLE_CHUNK, rows.length))}>
                  Load {Math.min(TABLE_CHUNK, rows.length - shown)} more rows ({rows.length - shown} remaining)
                </Button>
              </div>
            ) : (
              <div ref={sentinelRef} aria-hidden />
            )
          )}
          </div>
        </>
      )}
    </section>
  );
}

/** Pola "5/8" + bar 48x4 (DESIGN 12.8), sama seperti signal bar.
 *  Bar-nya kini Bar bersama dari data.tsx (bukan salinan markup sendiri). */
export function UsageBar({ used, capacity, active, alignEnd = false }: { used: number; capacity: number | null; active?: number; alignEnd?: boolean }) {
  // active (mis. ONU online pada port PON): bar adalah pangsa aktif
  // dari yang terpasang (active/used), BUKAN dari kapasitas. Bar
  // lama memakai kapasitas sebagai penyebut sehingga port berisi
  // 4 ONU yang semuanya online tampil sebagai segmen kecil 4/128
  // yang terbaca "sedikit yang online" padahal teksnya "Semua
  // online" (tangkapan putaran 54). Kapasitas disebut pemanggil
  // sebagai teks di samping bar, bukan sebagai penyebut bar.
  // Angka active/used juga ditulis pemanggil sebagai teks, jadi
  // cabang ini hanya menggambar barnya.
  if (active !== undefined) {
    const activePct = used > 0 ? Math.min(Math.max(active, 0) / used, 1) * 100 : 0;
    const restPct = used > 0 ? 100 - activePct : 0;
    return (
      <span className="flex h-[7px] w-full min-w-12 overflow-hidden rounded-full bg-[color-mix(in_srgb,var(--text-muted)_24%,transparent)]" aria-hidden>
        <span className="h-full bg-fiber transition-[width] duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none" style={{ width: `${activePct}%` }} />
        <span className="h-full bg-[color-mix(in_srgb,var(--text-muted)_55%,transparent)] transition-[width] duration-[var(--motion-entrance)] ease-out motion-reduce:transition-none" style={{ width: `${restPct}%` }} />
      </span>
    );
  }
  // Kapasitas belum diisi: tampilkan hitungan ONU saja. Bar kosong dan
  // peringatan berulang di setiap baris membuat tabel ramai tanpa menambah
  // informasi; pengingat mengisi kapasitas cukup satu baris di halaman.
  // alignEnd (sel tabel): hitungan rata kanan supaya tepi kanannya
  // sejajar angka "0/8" baris berkapasitas di kolom yang sama;
  // di kartu mobile hitungan tetap rata kiri seperti meta lain.
  /* Angka mono, kata ONU sans seperti segmen meta kartu
     lain: pembungkus mono lama ikut memono-kan katanya
     (putaran 162). Frasa dijaga utuh sebaris. */
  if (!capacity) return alignEnd
    ? <span className="flex w-full min-w-28 items-center justify-end"><span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(used)}</span> {pluralUnit("ONU", used)}</span></span>
    : <span className="whitespace-nowrap"><span className="font-mono-num">{nf.format(used)}</span> {pluralUnit("ONU", used)}</span>;
  const pct = Math.min(used / capacity, 1) * 100;
  const tone = pct >= 100 ? "bg-down" : pct >= 90 ? "bg-warn" : "bg-fiber";
  return (
    <span className="flex w-full min-w-28 items-center gap-2 font-mono-num">
      <Bar pct={pct} tone={tone} className="min-w-12 flex-1" />
      <span className="shrink-0">{nf.format(used)}/{nf.format(capacity)}</span>
    </span>
  );
}

/** Filter multi-pilih DESIGN 12.5: tombol kecil yang jadi "Status · 2" saat aktif,
 *  isinya checkbox. Dipakai semua filter tabel Configured supaya tidak ada tujuh
 *  variasi dropdown yang ditulis tangan. Kotak cari muncul sendiri saat pilihan
 *  lebih dari SEARCH_MIN — jadi tiap filter panjang (OLT/zone/splitter/VLAN)
 *  tersaring tanpa logic pencarian ditulis ulang di halaman.
 */
const SEARCH_MIN = 8;

/** Keadaan pilihan filter (memuat, gagal, kosong sungguhan dibedakan):
 *  pilihan yang gagal dimuat tidak tampil sebagai belum ada pilihan.
 *  Dipakai MultiFilter dan pemilih OLT atau pengguna berbentuk select
 *  biasa supaya kalimat dan tombol Coba lagi-nya satu bentuk. */
/** Fokus ke elemen pertama yang terlihat dari selektor: beberapa
 *  halaman merender kontrol yang sama dua kali (cabang desktop dan
 *  mobile, tombol tambah judul dan baris sticky), dan memfokuskan
 *  salinan display:none tidak memindahkan fokus ke mana pun.
 *  Dipakai pemulihan fokus sesudah chip/baris/tombol yang terfokus
 *  lepas dari DOM (hapus filter, hapus baris, batal pilih). */
export function focusFirstVisible(selector: string) {
  const els = Array.from(document.querySelectorAll<HTMLElement>(selector));
  const visible = els.find((el) => el.offsetParent !== null) ?? els[0];
  visible?.focus();
}

export function FilterStateNote({ loading, error, onRetry, retryBusy, label, truncated, className = "", id }: {
  loading?: boolean;
  error?: string | null;
  /** Promise retry dikembalikan pemanggil supaya bisa ditunggu
      pemulihan fokus di bawah (putaran 516). */
  onRetry?: () => Promise<unknown> | unknown;
  /** Refresh pilihan sedang berjalan: Coba lagi berpola busy. */
  retryBusy?: boolean;
  /** Nama pilihan yang dimuat, untuk nama tombol Coba lagi. */
  label?: string;
  /** Daftar pilihan terpotong plafon master backend
      (putaran 286): pilihan yang tampil bukan seluruhnya,
      jadi select tidak boleh mengaku memuat semua pilihan.
      Boolean true untuk sumber yang hanya mengirim penanda
      terpotong tanpa total (config-options putaran 296):
      notanya tanpa angka karangan (putaran 303). */
  truncated?: { shown: number; total: number } | boolean | null;
  /** Penjajaran tambahan konteks berbingkai (popover MultiFilter px-2). */
  className?: string;
  /** Id nota supaya kontrol yang mati karenanya bisa menunjuk nota
      ini lewat aria-describedby (putaran 203). */
  id?: string;
}) {
  /* mt-1.5 rata kiri setoken petunjuk/galat Field: p-1 lama
     menjorokkan nota 4px dan menempelkannya 4px di bawah
     kontrolnya di sekitar 30 titik formulir, satu-satunya
     nota di bawah kontrol yang tidak rata tepi isian
     (putaran 177). Cabang galatnya gap-x-3 setoken baris galat
     teks + Coba lagi lain (putaran 227) dan gap-y-2 setoken
     pasangan teks + tombol banner NoticeBanner saat tombol
     turun baris (putaran 232): gap-2 lama menempelkan tombol
     ke teks galatnya (putaran 228). */
  if (loading) return <p id={id} className={`mt-1.5 ${mutedText} ${className}`} role="status">Loading options…</p>;
  if (error) {
    return (
      <p id={id} className={`mt-1.5 ${wrapCenterRow} ${errorText} ${className}`} role="alert">
        Options failed to load.
        {onRetry && (
          /* Try Again yang berhasil melepas nota galat ini dari
             DOM bersama tombol yang terfokus, jadi fokus jatuh ke
             body tepat saat pilihannya pulih, di semua modal ONU,
             drawer, dan popover MultiFilter pemakai nota bersama
             ini (kelas cacat putaran 499-515, sisa terakhirnya).
             Wadahnya div pembungkus terdekat: di formulir itu
             bungkus Field/ModalRow berisi kontrol pilihannya
             sendiri, di popover itu badan popovernya. Fokus hanya
             pindah bila sungguh sudah di body sesudah retry
             selesai; Try Again yang gagal lagi masih tampil dan
             tetap dipulihkan Button ke tombolnya sendiri
             (putaran 516). */
          <Button size="sm" variant="quiet" aria-label={label ? `Try Again loading ${label} options` : "Try Again loading options"} busy={retryBusy}
                  onClick={(e) => void retryRestoringFocus(onRetry, e.currentTarget.closest("div, form, section"))}>Try Again</Button>
        )}
      </p>
    );
  }
  /* Terpotong hanya dinilai sesudah memuat dan galat: data
     lama yang terpotong tidak menutupi galat refresh-nya. */
  if (truncated === true) {
    return (
      <p id={id} className={`mt-1.5 ${mutedTextXs} ${className}`} role="status">
        Only the first options are loaded; the full list is incomplete.
      </p>
    );
  }
  if (truncated && truncated.total > truncated.shown) {
    return (
      <p id={id} className={`mt-1.5 ${mutedTextXs} ${className}`} role="status">
        Only the first {nf.format(truncated.shown)} of {nf.format(truncated.total)} options are loaded.
      </p>
    );
  }
  return null;
}

export function MultiFilter({ label, options, value, onChange, loading, error, onRetry, retryBusy, truncated }: {
  label: string;
  options: { value: string; label: string }[];
  value: string[];
  onChange: (next: string[]) => void;
  /** Query opsi masih berjalan: daftar kosong berarti memuat, bukan kosong. */
  loading?: boolean;
  /** Query opsi gagal: tampilkan galat kecil dengan Coba lagi. */
  error?: string | null;
  onRetry?: () => Promise<unknown> | unknown;
  retryBusy?: boolean;
  /** Opsi terpotong plafon master backend (putaran 286). */
  truncated?: { shown: number; total: number } | null;
}) {
  const [q, setQ] = useState("");
  const toggle = (v: string) =>
    onChange(value.includes(v) ? value.filter((x) => x !== v) : [...value, v]);
  /* Nilai terpilih yang hilang dari daftar opsi (tautan dalam,
     daftar belum tiba atau gagal, pilihan terhapus) tetap tampil
     sebagai baris tercentang berlabel cadangan: tanpa ini tombol
     mengaku "OLT · 1" tetapi popover tidak menunjukkan centang
     mana pun dan nilai itu tidak bisa dilepas dari sini, hanya
     dari chip filter aktif (putaran 130, pola opsi cadangan
     select putaran 128/129). */
  const orphanOptions = value
    .filter((v) => !options.some((o) => o.value === v))
    /* Tanda # hanya untuk nilai id digit: nilai yatim onu_type
       lama tampil "ONU Type #F609" padahal # tidak berarti apa
       pun untuk nama (putaran 272). */
    .map((v) => ({ value: v, label: /^\d+$/.test(v) ? `${label} #${v}` : v }));
  const allOptions = [...orphanOptions, ...options];
  const needle = q.trim().toLowerCase();
  const shown = needle ? allOptions.filter((o) => o.label.toLowerCase().includes(needle)) : allOptions;
  return (
    <Popover.Root onOpenChange={(o) => !o && setQ("")}>
      <Popover.Trigger asChild>
        {/* size md = 32px, sama dengan filterInput Settings — bukan sm 28px. */}
        {/* Jumlah terpilih ikut di nama aksesibel: aria-label polos
            menimpa teks terlihat "Status · 2", sehingga pembaca layar
            mendengar filter yang sama persis baik kosong maupun aktif. */}
        <Button size="md" variant={value.length ? "brandSoft" : "secondary"} aria-label={value.length ? `${label} · ${value.length}: filter, ${nf.format(value.length)} selected` : `${label}: filter`}>
          {value.length ? `${label} · ${value.length}` : label}
          <CaretDown size={12} aria-hidden />
        </Button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content
          align="start"
          sideOffset={4}
          collisionPadding={8}
          aria-label={`Filter ${label}`}
          className="z-50 flex max-h-72 w-72 max-w-[calc(100vw-1rem)] flex-col rounded-md border bg-surface p-2 shadow-overlay data-[state=open]:animate-[fade-in_var(--motion-fade)_ease-out] motion-reduce:animate-none"
        >
          {options.length > SEARCH_MIN && (
            /* mb-2 setoken bantalan popover p-2: celah cari ke
               daftar 8px seirama tepi popovernya, mb-1 lama
               menempelkan baris opsi pertama 4px ke isian
               (putaran 176). */
            <input
              className={`${input} mb-2`}
              placeholder="Search…"
              aria-label={`Search…: Search ${label}`}
              autoComplete="off" spellCheck={false} autoCapitalize="none" autoCorrect="off" enterKeyHint="search"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
          )}
          {(loading || error || truncated) && allOptions.length > 0 && (
            /* px-2: di popover nota rata tepi baris opsi (px-2),
               bukan rata tepi bantalan popover; di formulir nota
               yang sama rata tepi isian (putaran 177). Terpotong
               ikut dirender tanpa memuat/galat (putaran 302):
               nota lama hanya tampil saat memuat atau gagal,
               jadi popover daftar terpotong yang sudah termuat
               mengaku memuat semua pilihan. */
            <FilterStateNote loading={loading} error={error} onRetry={onRetry} retryBusy={retryBusy} label={label} truncated={truncated} className="px-2" />
          )}
          {/* Daftar opsi bisa discroll sendiri; overscroll-contain menahan rambatan
              scroll ke halaman di belakang popover (aturan sentral index.css
              hanya menutup badan modal + popover-nya, bukan daftar di dalam). */}
          <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
            {(loading || error) && allOptions.length === 0 ? (
              <FilterStateNote loading={loading} error={error} onRetry={onRetry} retryBusy={retryBusy} label={label} truncated={truncated} className="px-2" />
            ) : shown.length === 0 && (
              /* text-sm setoken FilterStateNote di popover yang
                 sama: tanpa ukuran, teks kosong warisan 14px
                 satu-satunya teks popover yang lebih besar dari
                 nota memuat/galatnya (putaran 176). px-2 rata
                 tepi baris opsi seperti nota popover di atasnya,
                 p-1 lama menjorok 4px dari keduanya
                 (putaran 177). */
              /* Pencarian popover menyaring opsi termuat saja:
                 daftar terpotong tidak boleh memvonis tidak ada
                 yang cocok di server (putaran 302). */
              <p className={`px-2 py-1 ${mutedText}`}>{allOptions.length === 0
                ? truncated ? "No options among the loaded rows." : "No options yet"
                : truncated ? "No matches among the loaded options." : "No matches"}</p>
            )}
            {shown.map((o) => (
              /* gap-2.5 + text-sm setoken baris centang lain
                 (CheckField, daftar OLT Users, VlanMulti):
                 gap-2 dan ukuran warisan 14px lama membuat
                 baris opsi popover satu-satunya baris centang
                 beritme dan berukuran lain (putaran 176). */
              <label key={o.value} className={`flex min-h-11 cursor-pointer items-center gap-2.5 rounded-sm px-2 py-1.5 text-sm ${hoverTransition} motion-reduce:transition-none hover:bg-sunken active:scale-[0.99]`}>
                <input type="checkbox" checked={value.includes(o.value)} onChange={() => toggle(o.value)} className={checkboxClass} />
                {/* Label panjang (nama profil + speed) membungkus utuh,
                    bukan terpotong titik-titik di tengah speed. */}
                <span className="min-w-0 leading-snug break-words">{o.label}</span>
              </label>
            ))}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  );
}

/** Chip filter aktif (DESIGN 12.5): "Status: Offline ✕". Seluruh chip
 *  adalah tombol setinggi 44px: bentuk lama menaruh tombol X 44px
 *  dengan margin negatif di dalam chip 22px sehingga area sentuhnya
 *  meluber dan bertumpuk chip baris sebelah, sementara badan chip
 *  sendiri tidak bisa diklik. */
export function FilterChip({ label, onRemove }: { label: string; onRemove: () => void }) {
  /* Chip yang dihapus melepas dirinya dari DOM: tanpa pemindahan
     fokus, fokus keyboard jatuh ke body dan operator harus menab
     ulang dari awal halaman. Fokus pindah ke chip berikutnya (atau
     sebelumnya), dan bila chip terakhir yang dihapus, ke isian cari
     daftar itu. */
  const handleRemove = (e: React.MouseEvent<HTMLButtonElement>) => {
    const btn = e.currentTarget;
    const chips = Array.from(btn.parentElement?.querySelectorAll<HTMLButtonElement>("button") ?? []);
    const idx = chips.indexOf(btn);
    const next = chips[idx + 1] ?? chips[idx - 1];
    onRemove();
    requestAnimationFrame(() => {
      if (next && document.contains(next)) next.focus();
      else focusFirstVisible('main input[type="search"]');
    });
  };
  return (
    /* Nama diawali label chip yang terlihat, tindakan sesudahnya:
       "Remove filter ..." lama tidak diawali teks terlihatnya
       sehingga perintah suara menyebut label chip yang tidak
       membuka nama aksesibelnya (putaran 359). */
    <button type="button" onClick={handleRemove} aria-label={`${label}: remove filter`}
            /* transition (semua properti) + umpan tekan scale 0.98
               setoken Button: chip ini tombol penuh 44px yang
               umpan tekannya hanya berganti latar tanpa skala
               (DESIGN §2.1, putaran 194). */
            className={`inline-flex min-h-11 items-center gap-1.5 rounded-sm border bg-sunken px-2.5 text-xs text-ink ${hoverTransition} hover:bg-subtle motion-reduce:transition-none active:scale-[0.98]`}>
      {label}
      <X size={12} aria-hidden className="shrink-0 text-muted" />
    </button>
  );
}

/** Ukuran halaman daftar server satu sumber (putaran 234):
 *  Configured dan Logs sebelumnya masing-masing mendefinisikan
 *  SIZES [25, 50, 100, 200] dan menulis markup pemilihnya sendiri,
 *  sehingga daftar ukuran dan bentuk pemilihnya bisa menyimpang
 *  diam-diam antar kedua daftar utama. Sanitasi param URL tetap di
 *  halaman pemakai dengan konstanta ini. */
export const PAGE_SIZES = [25, 50, 100, 200];
export const DEFAULT_PAGE_SIZE = 50;

/** Pemilih jumlah per halaman satu pola: label teks di kanan
 *  select (gap-2.5 klaster label-kontrol putaran 222), select
 *  filterInput yang sama dengan kontrol bilah alat. */
export function PageSizeSelect({ value, onChange }: { value: number; onChange: (size: number) => void }) {
  return (
    <label className={`flex items-center gap-2.5 ${mutedText}`}>
      {/* Nama aksesibel diawali label terlihatnya "per page"
          (putaran 365, pola placeholder cari putaran 363/364):
          "Items per page" lama diawali kata yang tidak terlihat
          dan frasa terlihatnya hanya di tengah nama, sehingga
          perintah suara menyebut "per page" tidak cocok di awal
          nama; makna utuhnya tetap ikut sesudah titik dua. */}
      <select aria-label="per page: items per page" className={filterInput} value={value}
              onChange={(e) => onChange(Number(e.target.value))}>
        {PAGE_SIZES.map((s) => <option key={s} value={s}>{s}</option>)}
      </select>
      per page
    </label>
  );
}

/** Klaster kanan PageFooter daftar server: pager (hanya bila lebih
 *  dari satu halaman, putaran 146) + pemilih per halaman, bertumpuk
 *  rata tengah di mobile dan sebaris mulai sm. Celah bungkus 16px
 *  (gap-y-4) setoken baris kontrol membungkus lain: gap-3 rata lama
 *  membuat pemilih per halaman berjarak 12px di bawah pagernya di
 *  mobile, di bawah ritme bungkus kontrol 16px (putaran 234). */
export function FooterPager({ page, pages, onPage, label, size, onSize }: {
  page: number; pages: number; onPage: (p: number) => void; label: string;
  size: number; onSize: (size: number) => void;
}) {
  return (
    <div className="flex flex-col items-center gap-x-3 gap-y-4 md:flex-row">
      {pages > 1 && <Pagination page={page} pages={pages} onPage={onPage} label={label} />}
      <PageSizeSelect value={size} onChange={onSize} />
    </div>
  );
}
