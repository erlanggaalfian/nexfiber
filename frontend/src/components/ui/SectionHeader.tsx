import type { ReactNode } from "react";
import { SectionHead, sectionTitle, type KpiTint } from "./KpiCard";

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
  actionsClassName = "",
  description,
  className = "",
}: {
  title: ReactNode;
  /** Ikon Phosphor 16px; bila diisi, tampil sebagai tile 32px. */
  icon?: ReactNode;
  tint?: KpiTint;
  /** Konten kanan (aksi/pill), rata kanan. */
  actions?: ReactNode;
  /** Kelas wadah kanan, diteruskan ke rightClassName SectionHead:
   *  meta panjang memakai baris penuh rata kiri di mobile
   *  (max-sm:basis-full max-sm:ml-0) supaya tidak jatuh yatim
   *  rata kanan; aksi pendek tidak memakainya. */
  actionsClassName?: string;
  /** Satu baris keterangan di bawah judul. */
  description?: ReactNode;
  className?: string;
}) {
  return (
    <div className={className}>
      {icon ? (
        <SectionHead icon={icon} tint={tint} title={title} right={actions} rightClassName={actionsClassName} />
      ) : (
        /* Celah baris bungkus 12px (gap-y-3, putaran 192)
           setoken SectionHead berikon: aksi kanan yang turun
           ke baris sendiri tidak menempel ke judul. */
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-3">
          <h2 className={`min-w-0 ${sectionTitle}`}>{title}</h2>
          {/* gap-3 setoken klaster kanan SectionHead berikon dan
              PageTitle: gap-2 lama membuat kepala section tanpa
              ikon satu-satunya kepala berklaster 8px (putaran 220). */}
          {actions && <div className={`ml-auto flex min-w-0 flex-wrap items-center gap-3 ${actionsClassName}`}>{actions}</div>}
        </div>
      )}
      {description && (
        <p className={`mt-1 text-sm text-muted ${icon ? "pl-[34px]" : ""}`}>{description}</p>
      )}
    </div>
  );
}
