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
        /* px-4 setoken bantalan mendatar tombol md dan inset
           isian (pl-3.5 + ikon): px-3 lama membuat teks "Filter"
           dan chevron 4px lebih menempel ke bingkai bar ini
           daripada kontrol selebar baris lain di mobile; klaster
           hitungan-chevron gap-2.5 setoken jarak tile-judul
           (putaran 220).
           transition (semua properti) + umpan tekan scale 0.98
           setoken Button: transition-colors lama tidak
           menganimasikan hover:opacity-90 keadaan aktifnya
           (opasitas meloncat seketika) dan kepala ini satu-satunya
           tombol penuh lebar tanpa umpan tekan (putaran 194). */
        className={`flex min-h-12 w-full items-center justify-between gap-2 rounded-md border px-4 text-sm font-semibold transition duration-[var(--motion-hover)] ease-out motion-reduce:transition-none active:scale-[0.98] ${
          active
            ? "border-brand bg-brand text-on-fiber hover:opacity-90"
            : "border-line bg-surface text-ink hover:bg-sunken"
        }`}
      >
        <span>Filter</span>
        <span className="flex items-center gap-2.5">
          {/* Angka hitungan mono seperti kapsul hitungan PageTitle
              dan PageFooter (putaran 100). */}
          <span className={`text-xs font-medium ${active ? "text-on-fiber" : "text-muted"}`}><span className="font-mono-num">{activeCount}</span> active</span>
          <CaretDown
            size={16}
            aria-hidden
            className={`${active ? "text-on-fiber" : "text-muted"} transition-transform duration-[var(--motion-micro)] ease-out motion-reduce:transition-none ${open ? "rotate-180" : ""}`}
          />
        </span>
      </button>
      {/* items-end: kontrol berlabel di atas isian (tanggal Log) lebih
          tinggi dari select; tepi bawah yang sejajar membuat isian
          sebaris, bukan melayang di tengah blok label. */}
      {open && (
        /* gap-x-3: jarak antar kontrol sebaris 12px setoken bilah
           alat desktop dan baris cari mobile, bukan 8px yang
           membuat panel terasa lebih sempit dari bilah alat di
           atasnya. Celah baris bungkus 16px (gap-y-4, putaran
           192): kontrol berlabel di panel ini (tanggal dan
           select Logs) membungkus per baris di ponsel, dan
           label baris berikutnya tidak boleh menempel ke isian
           di atasnya. mt-4: kepala toggle ke isi panel 16px
           setoken judul ke isi kartu (SectionHeader mb-4,
           kepala panel Filter lainnya Configured mb-4); mt-3
           lama menyamakan kepala ke panel dengan ritme antar
           kontrol di dalam panel padahal kepala adalah blok
           judulnya (putaran 172). Panelnya grup bernama seperti
           panel Filter lainnya Configured: div generik lama tidak
           bernama bagi pembaca layar yang melompat antar grup,
           padahal toggle-nya sudah menunjuk panel ini lewat
           aria-controls (putaran 333). */
        <div id={panelId} role="group" aria-label="Filter options" className="mt-4 flex animate-[entrance-rise_var(--motion-fade)_ease-out] flex-wrap items-end gap-x-3 gap-y-4 motion-reduce:animate-none">{children}</div>
      )}
    </div>
  );
}
