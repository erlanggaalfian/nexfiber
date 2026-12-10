/** Baris filter tab Splitters yang menempel di mobile (Tahap 3D, UX-05).
 *  Di bawah lg (1024px, wilayah sentuh DESIGN §9) baris ini sticky tepat di
 *  bawah top bar mobile (`calc(3.5rem + safe-area-inset-top)`, sama seperti
 *  tinggi MobileTopBar di Layout.tsx) dengan latar `bg-surface` + garis bawah
 *  supaya daftar yang digulir tidak tembus di belakangnya; z-20 di bawah
 *  top bar (z-30) dan di atas konten. BUKAN header tabel sticky (putusan
 *  terkunci DECISIONS.md 2026-10-29) — ini baris filter, bukan thead/th.
 *  Desktop (lg ke atas) tidak sticky dan tanpa latar/garis: perilaku lama.
 *
 *  `addAction` = tombol tambah tab aktif; hanya tampil di bawah lg, karena
 *  di desktop tombol yang sama ada di baris judul PageTitle. */
import type { ReactNode } from "react";
import { toolbarRow } from "../../crud";

export function FilterBar({ addAction, children }: {
  addAction?: ReactNode;
  children: ReactNode;
}) {
  return (
    /* Margin negatif mengikuti bantalan main Layout (p-5 di bawah sm,
       sm:p-8): -mx-6 lama meluber 4px per sisi di layar 390px dan
       memicu gulir menyamping. */
    /* items-end: select zone tab Splitter kini berlabel terlihat
       di atas isian (putaran 140, sapuan pola Logs putaran 124
       yang terlewat di tab ini), pembungkusnya lebih tinggi dari
       isian cari; tepi bawah yang sejajar membuat kontrol
       sebaris seperti bilah alat Users dan ONU Types. Tab Zone
       dan Preset hanya berisi kontrol setinggi sama, tidak
       berubah. Celah baris bungkus 16px (gap-y-4, putaran
       192) setoken bilah alat berlabel Logs. */
    <div className={`${toolbarRow} items-end max-lg:sticky max-lg:top-[calc(3.5rem+env(safe-area-inset-top))] max-lg:z-20 max-lg:-mx-5 max-lg:border-b max-lg:border-line max-lg:bg-surface max-lg:px-5 max-lg:py-2 sm:max-lg:-mx-8 sm:max-lg:px-8`}>
      {children}
      {addAction ? <span className="ml-auto shrink-0 lg:hidden">{addAction}</span> : null}
    </div>
  );
}
