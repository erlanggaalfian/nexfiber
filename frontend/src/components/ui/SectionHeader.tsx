import type { ReactNode } from "react";
import { SectionHead, type KpiTint } from "./KpiCard";

/** Header section halaman (MISMATCH-03, DESIGN.md §8, §15.3).
 *
 *  Selaras dengan `SectionHead` di `ui/KpiCard.tsx` (tile ikon 24px +
 *  judul text-lg semibold ink + konten kanan) dan dengan `PageTitle`
 *  di `components/data.tsx` (judul halaman text-xl bold): SectionHeader
 *  adalah level section DI BAWAH judul halaman — judul text-lg, bukan
 *  text-xl. Bila `icon` diisi, render didelegasikan penuh ke
 *  `SectionHead` (jangan tulis ulang pola tile+judul di sini); tanpa
 *  ikon, judul polos dengan aksi kanan yang sama.
 *
 *  `description` = satu baris keterangan di bawah judul (teks muted);
 *  ini yang TIDAK dimiliki `PageTitle` (DESIGN §15.4: deskripsi header
 *  settings ditulis per halaman) — SectionHeader menyediakannya
 *  terpusat supaya tidak ditulis `<p>` ad hoc di tiap halaman. */
export function SectionHeader({
  title,
  icon,
  tint = "fiber",
  actions,
  description,
  className = "",
}: {
  title: ReactNode;
  /** Ikon Phosphor 16px; bila diisi, tampil sebagai tile 32px. */
  icon?: ReactNode;
  tint?: KpiTint;
  /** Konten kanan (aksi/pill), rata kanan. */
  actions?: ReactNode;
  /** Satu baris keterangan di bawah judul. */
  description?: ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      {icon ? (
        <SectionHead icon={icon} tint={tint} title={title} right={actions} />
      ) : (
        <div className="flex flex-wrap items-center gap-2.5">
          <h2 className="min-w-0 text-lg font-semibold text-balance text-ink">{title}</h2>
          {actions && <div className="ml-auto flex min-w-0 flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      {description && (
        <p className={`mt-1 text-sm text-muted ${icon ? "pl-[34px]" : ""}`}>{description}</p>
      )}
    </div>
  );
}
