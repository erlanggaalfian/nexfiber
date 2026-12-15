import type { ReactNode } from "react";
import { Link } from "react-router";

/** Warna tile ikon (DESIGN.md §15.3, bahasa SmartOLT, Precision Utility
 *  2026-12-01): latar tint 10% + teks token yang sama, border tint 20%.
 *  Satu sumber di sini, jangan tulis pasangan tint ad hoc di halaman.
 *  Tile dibuat kecil dan subtle (bukan lingkaran warna besar): tint
 *  lembut, ikon 16px dari pemanggil. */
const TINTS = {
  fiber: "border-brand-soft bg-brand-soft text-brand-text",
  up: "border-up/20 bg-up/10 text-up",
  down: "border-down/20 bg-down/10 text-down",
  warn: "border-warn/20 bg-warn/10 text-warn",
  idle: "border-line bg-subtle text-muted",
} as const;

export type KpiTint = keyof typeof TINTS;

/** Label kartu metrik satu bahasa: dipakai KpiCard dan kartu Metric
 *  Monitoring OLT supaya label angka besar tidak ditulis dua kali
 *  dengan tracking dan bobot yang bisa menyimpang. */
export const kpiLabel = "text-xxs font-semibold uppercase tracking-wider text-muted";

/** Tile ikon kecil dan subtle (Precision Utility 2026-12-01): bentuk
 *  rounded-md, ikon Phosphor 16px dari pemanggil di tengah. Dipakai
 *  SectionHead, PageTitle (data.tsx), dan Dashboard (aktivitas).
 *  Bukan lagi lingkaran warna besar: md = 32px, sm = 24px. */
export function IconTile({
  icon,
  tint = "fiber",
  size = "md",
  className = "",
}: {
  icon: ReactNode;
  tint?: KpiTint;
  /** md = 32px (kepala kartu/section), sm = 24px (header section, judul halaman). */
  size?: "md" | "sm";
  /** Kelas penempatan pemanggil (mis. row-span pada grid kepala
      akordeon TR-069): bentuk tile tetap dari sini supaya tile
      32px tidak ditulis ulang ad hoc di halaman. */
  className?: string;
}) {
  return (
    <span
      aria-hidden
      className={`flex shrink-0 items-center justify-center rounded-md border ${TINTS[tint]} ${size === "md" ? "size-8" : "size-6"} ${className}`}
    >
      {icon}
    </span>
  );
}

/** Kartu KPI (DESIGN.md §12.2/§15.3, Precision Utility 2026-12-01):
 *  metrik minimalis rata kiri — label uppercase 11px muted di atas,
 *  angka text-kpi (30px) bold `.font-mono-num` tabular-nums di tengah,
 *  baris konteks 12px di bawah. Ikon tampil sebagai tile kecil 32px
 *  di kanan label (IconTile md, tint dari prop `tint`), bukan ikon
 *  dekoratif besar. Isi HANYA menyajikan ulang data
 *  yang sudah ada. Bila `to` diisi, seluruh kartu jadi tautan
 *  (hover-lift, seperti sel strip Dashboard sebelumnya); bila tidak, kartu
 *  statis tanpa lift. `changed` = angka berubah di auto-refresh: penanda
 *  cobalt sesaat 2 detik (DESIGN §12.2, dulu di sel strip): garis
 *  border-brand + tint latar bg-sunken. Garis yang sama dipakai
 *  ubin bucket SignalCard supaya satu halaman tidak punya dua
 *  bahasa "berubah" (putaran 156: ubin bucket lama menukar
 *  latarnya ke brand-soft yang di mode gelap terbaca permukaan
 *  biru permanen, bukan penanda sesaat).
 *  `foot` = baris penuh di bawah konteks (mis. progress bar tipis kartu ONU
 *  Online, audit §5A). */
export function KpiCard({
  label,
  value,
  context,
  foot,
  icon,
  tint = "fiber",
  to,
  linkHint,
  changed = false,
  flat = false,
}: {
  label: string;
  value: ReactNode;
  /** Baris bawah: konteks angka ("dari 4.849", "LOS 21 · DG 9", ...). */
  context?: ReactNode;
  /** Baris penuh di bawah konteks (mis. progress bar). */
  foot?: ReactNode;
  /** Ikon Phosphor 16px pemanggil, dirender sebagai tile 32px. */
  icon: ReactNode;
  /** Tint tile ikon. */
  tint?: KpiTint;
  /** Tautan tujuan bila angka bisa diklik (filter Configured/Unconfigured). */
  to?: string;
  /** Tujuan tautan untuk pembaca layar, dirender sr-only sesudah isi
   *  kartu: nama tautan dari isi saja (label, angka, konteks) tidak
   *  menyebut halaman tujuannya, beda tautan judul kartu lain yang
   *  berlabel "details for ..." (putaran 349). aria-label tidak
   *  dipakai supaya konteks angka tetap ikut terbaca. */
  linkHint?: string;
  /** Angka berubah di auto-refresh: penanda cobalt sesaat (DESIGN §12.2). */
  changed?: boolean;
  /** Kartu di dalam kartu (ubin KPI di dalam section OLT Graph
   *  Data): tanpa shadow sendiri, elevasi ganda di dalam kartu
   *  ber-shadow terbaca bingkai bersarang (DESIGN §6 de-boxing,
   *  tangkapan putaran 57). Border tetap membedakan ubin. */
  flat?: boolean;
}) {
  const body = (
    <>
      <div className="flex items-start justify-between gap-3">
        {/* min-h dua baris di semua ukuran: label panjang ("TIDAK
            ONLINE") membungkus dua baris di kartu 2 kolom mobile dan
            bisa juga di grid 4 kolom desktop; tanpa ruang cadangan
            ini angka kartu sebelahnya tidak sejajar (putaran 20). */}
        <p className={`min-h-[2.75em] pt-1 leading-snug ${kpiLabel}`}>{label}</p>
        <IconTile icon={icon} tint={tint} size="md" />
      </div>
      {/* text-xl, bukan text-2xl: tema mereset skala teks dan hanya
          mendefinisikan xl/metric/kpi, jadi text-2xl tidak menghasilkan
          ukuran apa pun dan angka KPI mobile jatuh ke ukuran warisan. */}
      {/* Strip tanpa bacaan diredupkan seperti strip ubin Rx dan
          sel kosong lain: strip tinta penuh seukuran angka KPI
          terbaca seperti nilai terukur (putaran 159). */}
      {/* Strip KPI bersalinan sr-only seperti StatCard (putaran 214):
          strip polos tidak dibunyikan pembaca layar. */}
      <p className={`mt-3 text-xl leading-none font-bold font-mono-num tracking-[-0.015em] sm:text-kpi ${value === "—" ? "text-muted" : "text-ink"}`}>{value}{value === "—" && <span className="sr-only"> not read yet</span>}</p>
      {/* mt-auto: konteks menempel di dasar kartu supaya baris konteks
          sejajar antar kartu dalam satu baris grid (tile 2 kolom mobile
          dan 4 kolom desktop sama-sama rata, tidak ada ruang kosong
          menggantung di satu kartu). */}
      {/* Distance angka ke konteks 12px di semua lebar: pt-2 mobile
          lama 4px lebih rapat dari desktop dan dari bar konteks
          skeleton Dashboard (mt-3), jadi konteks mobile melompat
          4px saat data menggantikan skeleton (putaran 136). */}
      {/* Celah bungkus gap-y-2 setoken baris bungkus berklaster
          lain: gap-1.5 dua sumbu lama menempelkan baris konteks
          kedua 6px ke baris pertama saat konteks membungkus di
          tile 2 kolom mobile (putaran 188); gap-x-1.5
          dipertahankan dan cermin skeleton KPI tidak berubah
          karena dua baris konteksnya datang dari MetaSegments
          di dalam satu anak, bukan celah wadah ini. */}
      {context && <div className="mt-auto flex flex-wrap items-center gap-x-1.5 gap-y-2 pt-3 text-xs font-medium text-muted">{context}</div>}
      {foot && <div className="mt-3">{foot}</div>}
    </>
  );
  const cls = `flex flex-col rounded-xl border p-5 ${flat ? "" : "shadow-card"} transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none sm:p-6 ${changed ? "border-brand bg-sunken" : "border-line bg-surface"}`;
  if (to) {
    return (
      <Link to={to} className={`${cls} hover-lift entrance`}>
        {body}
        {linkHint && <span className="sr-only">{linkHint}</span>}
      </Link>
    );
  }
  return <div className={`${cls} entrance`}>{body}</div>;
}

/** Header section (DESIGN.md §15.3, pola SmartOLT §1.4/§1.6): tile ikon
 *  24px tint + judul text-lg semibold + konten kanan opsional (pill/aksi).
 *  Dipakai Dashboard, daftar, dan detail — jangan tulis header section
 *  ad hoc di halaman. */
/** Judul section satu gaya (putaran 239): text-lg semibold
 *  ink berimbang untuk kepala section berikon maupun tanpa
 *  ikon, kepala tab Detail OLT, judul kartu Graph Data, dan
 *  judul keadaan belum tersedia Detail OLT. Sebelumnya kelas
 *  yang sama ditulis tangan delapan kali sehingga ukuran
 *  dan bobot judul section bisa menyimpang antar kepala.
 *  Pemanggil menambah min-w-0 atau marginnya sendiri. */
export const sectionTitle = "text-lg font-semibold text-balance text-ink";

export function SectionHead({
  icon,
  tint = "fiber",
  title,
  right,
  rightClassName = "",
}: {
  icon: ReactNode;
  tint?: KpiTint;
  title: ReactNode;
  right?: ReactNode;
  /** Kelas tambahan wadah kanan untuk meta panjang yang di mobile
   *  harus mengambil baris penuh rata kiri di bawah judul
   *  (max-sm:basis-full max-sm:ml-0): tanpa itu meta yang
   *  membungkus ke baris sendiri tetap terdorong ml-auto ke kanan
   *  dan terbaca baris yatim menjorok (Distribusi signal Rx,
   *  putaran 102). Aksi kanan pendek tidak memakainya supaya tetap
   *  sebaris judul di tepi kanan. */
  rightClassName?: string;
}) {
  return (
    /* gap-x-2.5 jarak tile ke judul dan judul ke meta sebaris;
       celah baris bungkus 12px (gap-y-3, putaran 192): meta
       kanan yang turun ke baris sendiri di mobile (Distribusi
       signal Rx) berjarak 10px lama menempel ke judul,
       padahal judul ke isi kartu di bawahnya 16px. */
    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-3">
      <IconTile icon={icon} tint={tint} size="sm" />
      {/* min-w-0: judul panjang dan meta kanan tidak saling mendesak
          keluar tepi kartu di mobile (probe clipped putaran 46). */}
      <h2 className={`min-w-0 ${sectionTitle}`}>{title}</h2>
      {/* gap-3: klaster kanan kepala section berjarak 12px
          setoken klaster aksi PageTitle (putaran 138); gap-2 lama
          menempelkan meta dan tautan kanannya (mis. "dari semua
          OLT" dan "Lihat semua" Dashboard) 4px lebih rapat dari
          ritme klaster judul lain (putaran 220). */}
      {right && <div className={`ml-auto flex min-w-0 flex-wrap items-center gap-3 ${rightClassName}`}>{right}</div>}
    </div>
  );
}
