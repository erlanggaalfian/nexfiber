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
}: {
  icon: ReactNode;
  tint?: KpiTint;
  /** md = 32px (kepala kartu/section), sm = 24px (header section, judul halaman). */
  size?: "md" | "sm";
}) {
  return (
    <span
      aria-hidden
      className={`flex shrink-0 items-center justify-center rounded-md border ${TINTS[tint]} ${size === "md" ? "size-8" : "size-6"}`}
    >
      {icon}
    </span>
  );
}

/** Kartu KPI (DESIGN.md §12.2/§15.3, Precision Utility 2026-12-01):
 *  metrik minimalis rata kiri — label uppercase 11px muted di atas,
 *  angka text-kpi (30px) bold `.font-mono-num` tabular-nums di tengah,
 *  baris konteks 12px di bawah. TANPA ikon dekoratif besar: prop `icon`
 *  dan `tint` dipertahankan demi API (pemanggil lama tetap mengirimnya)
 *  tapi tidak lagi dirender di kartu. Isi HANYA menyajikan ulang data
 *  yang sudah ada. Bila `to` diisi, seluruh kartu jadi tautan
 *  (hover-lift, seperti sel strip Dashboard sebelumnya); bila tidak, kartu
 *  statis tanpa lift. `changed` = angka berubah di auto-refresh: tint latar
 *  bg-sunken sekali, hilang 2 detik (DESIGN §12.2, dulu di sel strip).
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
  changed = false,
  flat = false,
}: {
  label: string;
  value: ReactNode;
  /** Baris bawah: konteks angka ("dari 4.849", "LOS 21 · DG 9", ...). */
  context?: ReactNode;
  /** Baris penuh di bawah konteks (mis. progress bar). */
  foot?: ReactNode;
  /** Ikon pemanggil (API lama): tidak dirender — kartu KPI kini tanpa ikon. */
  icon: ReactNode;
  /** Tint ikon lama (API lama): tidak dipakai lagi sejak tile dihapus. */
  tint?: KpiTint;
  /** Tautan tujuan bila angka bisa diklik (filter Configured/Unconfigured). */
  to?: string;
  /** Angka berubah di auto-refresh: tint latar sekali (DESIGN §12.2). */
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
      <p className="mt-3 text-xl leading-none font-bold font-mono-num tracking-[-0.015em] text-ink sm:text-kpi">{value}</p>
      {/* mt-auto: konteks menempel di dasar kartu supaya baris konteks
          sejajar antar kartu dalam satu baris grid (tile 2 kolom mobile
          dan 4 kolom desktop sama-sama rata, tidak ada ruang kosong
          menggantung di satu kartu). */}
      {context && <div className="mt-auto flex flex-wrap items-center gap-1.5 pt-2 text-xs font-medium text-muted sm:pt-3">{context}</div>}
      {foot && <div className="mt-2 sm:mt-3">{foot}</div>}
    </>
  );
  const cls = `flex flex-col rounded-xl border border-line p-5 ${flat ? "" : "shadow-card"} transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none sm:p-6 ${changed ? "bg-sunken" : "bg-surface"}`;
  if (to) {
    return (
      <Link to={to} className={`${cls} hover-lift entrance`}>
        {body}
      </Link>
    );
  }
  return <div className={`${cls} entrance`}>{body}</div>;
}

/** Header section (DESIGN.md §15.3, pola SmartOLT §1.4/§1.6): tile ikon
 *  24px tint + judul text-lg semibold + konten kanan opsional (pill/aksi).
 *  Dipakai Dashboard, daftar, dan detail — jangan tulis header section
 *  ad hoc di halaman. */
export function SectionHead({
  icon,
  tint = "fiber",
  title,
  right,
}: {
  icon: ReactNode;
  tint?: KpiTint;
  title: ReactNode;
  right?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-center gap-2.5">
      <IconTile icon={icon} tint={tint} size="sm" />
      {/* min-w-0: judul panjang dan meta kanan tidak saling mendesak
          keluar tepi kartu di mobile (probe clipped putaran 46). */}
      <h2 className="min-w-0 text-lg font-semibold text-balance text-ink">{title}</h2>
      {right && <div className="ml-auto flex min-w-0 flex-wrap items-center gap-2">{right}</div>}
    </div>
  );
}
