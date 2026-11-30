import type { ReactNode } from "react";

/** Kepala tab seragam (Tahap 5): judul di kiri + aksi di kanan. Dipakai
 *  kelima tab supaya polanya sama; `action` boleh kosong. API tidak berubah.
 *
 *  Gaya disamakan Tahap 3 dengan tab aktif di OltDetail.tsx (bar tab
 *  underline 2px): judul tegas semibold dengan garis bawah 2px brand.
 *  TabHead BUKAN bar navigasi tab itu sendiri (bar itu tinggal di
 *  OltDetail.tsx) — ini hanya kepala isi tiap tab yang menggemakan gaya
 *  tab aktifnya. */
export function TabHead({ title, action }: { title: string; action?: ReactNode }) {
  return (
    <div className="mb-3 flex items-center justify-between gap-2">
      <h2 className="border-b-2 border-brand pb-1 text-sm font-semibold text-brand">{title}</h2>
      {action}
    </div>
  );
}
