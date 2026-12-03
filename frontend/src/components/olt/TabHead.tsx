import type { ReactNode } from "react";

/** Kepala tab seragam: judul di kiri + aksi di kanan. Navigasi tabnya
 *  sendiri berupa pill di OltDetail.tsx, jadi kepala isi tab cukup judul
 *  tegas tanpa garis bawah. */
export function TabHead({ title, action }: { title: string; action?: ReactNode }) {
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-lg font-semibold text-balance text-ink">{title}</h2>
      {action}
    </div>
  );
}
