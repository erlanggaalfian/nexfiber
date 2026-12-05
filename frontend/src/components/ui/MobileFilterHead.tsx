/** Kepala filter collapsible khusus mobile (adopsi pola vibekoding §3.3, memakai
 *  token Nexfiber — bukan hex/komponen vibekoding). Hanya tampil di bawah 768px
 *  (`md:hidden`); desktop memakai baris filter inline seperti biasa dan tidak
 *  tersentuh komponen ini sama sekali.
 *
 *  Kontrak: label "Filter" + hitungan "N aktif" + chevron yang berputar saat
 *  terbuka; toggle `aria-expanded`; panel berisi `children` (kontrol filter
 *  milik halaman) hanya di-mount saat terbuka. Ketuk pada kontrol di dalam
 *  panel tidak melipat panel — yang melipat hanya kepala.
 *  State aktif (activeCount > 0, ada filter yang sedang dipakai) memakai
 *  bg-brand solid + teks on-fiber yang kontras (audit §3.5); tanpa
 *  filter aktif kepala tetap permukaan biasa (border-line + bg-surface,
 *  Precision Utility 2026-12-01 — sudah sesuai token baru, tidak ada
 *  perubahan kode di komponen ini selain komentar).
 *  Chevron berputar 100ms (motion-micro, DESIGN §2.1 — indikator perubahan
 *  state toggle; bukan 150ms motion-hover yang
 *  hanya untuk umpan hover).
 */
import { CaretDown } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { useId, useState } from "react";

export function MobileFilterHead({ activeCount, children, className = "" }: {
  /** Jumlah filter yang sedang aktif (chip yang tampil di halaman). */
  activeCount: number;
  /** Kontrol filter milik halaman — dipakai ulang apa adanya, tanpa salinan logika. */
  children: ReactNode;
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const panelId = useId();
  const active = activeCount > 0;
  return (
    <div className={`md:hidden ${className}`}>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        aria-controls={panelId}
        className={`flex min-h-12 w-full items-center justify-between gap-2 rounded-md border px-3 text-sm font-semibold transition-colors duration-150 ease-out motion-reduce:transition-none ${
          active
            ? "border-brand bg-brand text-on-fiber hover:opacity-90"
            : "border-line bg-surface text-ink hover:bg-sunken"
        }`}
      >
        <span>Filter</span>
        <span className="flex items-center gap-2">
          <span className={`text-xs font-medium ${active ? "text-on-fiber" : "text-muted"}`}>{activeCount} aktif</span>
          <CaretDown
            size={16}
            aria-hidden
            className={`${active ? "text-on-fiber" : "text-muted"} transition-transform duration-100 ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`}
          />
        </span>
      </button>
      {/* items-end: kontrol berlabel di atas isian (tanggal Log) lebih
          tinggi dari select; tepi bawah yang sejajar membuat isian
          sebaris, bukan melayang di tengah blok label. */}
      {open && (
        <div id={panelId} className="mt-2 flex animate-[entrance-rise_200ms_ease-out] flex-wrap items-end gap-2 motion-reduce:animate-none">{children}</div>
      )}
    </div>
  );
}
