import type { ReactNode } from "react";
import { Link } from "react-router";

/** Warna tile ikon (DESIGN.md §15.3, bahasa SmartOLT): latar tint 10% +
 *  teks token yang sama, border tint 20%. Satu sumber di sini, jangan
 *  tulis pasangan tint ad hoc di halaman. */
const TINTS = {
  fiber: "border-fiber/20 bg-fiber/10 text-fiber",
  up: "border-up/20 bg-up/10 text-up",
  down: "border-down/20 bg-down/10 text-down",
  warn: "border-warn/20 bg-warn/10 text-warn",
  idle: "border-line bg-sunken text-muted",
} as const;

export type KpiTint = keyof typeof TINTS;

/** Tile ikon 44px untuk kartu KPI (SmartOLT §1.3 diterjemahkan): bentuk
 *  rounded-lg, ikon Phosphor 20px di tengah. Dipakai KpiCard dan
 *  SectionHead (ukuran tile berbeda, tint sama). */
export function IconTile({
  icon,
  tint = "fiber",
  size = "md",
}: {
  icon: ReactNode;
  tint?: KpiTint;
  /** md = 44px (kartu KPI), sm = 32px (header section). */
  size?: "md" | "sm";
}) {
  return (
    <div
      aria-hidden
      className={`flex shrink-0 items-center justify-center rounded-lg border ${TINTS[tint]} ${size === "md" ? "size-11" : "size-8"}`}
    >
      {icon}
    </div>
  );
}

/** Kartu KPI (DESIGN.md §12.2/§15.3, pola SmartOLT §1.3): label uppercase
 *  11px muted, angka text-[30px] leading-none bold .font-mono-num (audit
 *  §5A), tile ikon 44px, baris bawah konteks 12px. Isi HANYA menyajikan ulang
 *  data yang sudah ada. Bila `to` diisi, seluruh kartu jadi tautan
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
}: {
  label: string;
  value: ReactNode;
  /** Baris bawah: konteks angka ("dari 4.849", "LOS 21 · DG 9", ...). */
  context?: ReactNode;
  /** Baris penuh di bawah konteks (mis. progress bar). */
  foot?: ReactNode;
  icon: ReactNode;
  tint?: KpiTint;
  /** Tautan tujuan bila angka bisa diklik (filter Configured/Unconfigured). */
  to?: string;
  /** Angka berubah di auto-refresh: tint latar sekali (DESIGN §12.2). */
  changed?: boolean;
}) {
  const body = (
    <>
      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-xxs font-semibold uppercase tracking-wider text-muted">{label}</p>
          <p className="mt-2 text-[30px] leading-none font-bold font-mono-num text-ink">{value}</p>
        </div>
        <IconTile icon={icon} tint={tint} size="md" />
      </div>
      {context && <div className="mt-4 flex items-center gap-1.5 text-xs font-medium text-muted">{context}</div>}
      {foot && <div className="mt-3">{foot}</div>}
    </>
  );
  const cls = `rounded-card border border-line/60 p-5 transition-colors duration-[var(--motion-hover)] ease-out motion-reduce:transition-none ${changed ? "bg-sunken" : "bg-surface"}`;
  if (to) {
    return (
      <Link to={to} className={`${cls} hover-lift entrance block`} aria-label={label}>
        {body}
      </Link>
    );
  }
  return <div className={`${cls} entrance`}>{body}</div>;
}

/** Header section (DESIGN.md §15.3, pola SmartOLT §1.4/§1.6): tile ikon
 *  32px tint + judul text-lg semibold + konten kanan opsional (pill/aksi).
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
    <div className="flex items-center gap-2.5">
      <IconTile icon={icon} tint={tint} size="sm" />
      <h2 className="text-lg font-semibold text-ink">{title}</h2>
      {right && <div className="ml-auto flex items-center gap-2">{right}</div>}
    </div>
  );
}
