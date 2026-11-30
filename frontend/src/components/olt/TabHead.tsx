import type { ReactNode } from "react";

/** Kepala tab seragam (Tahap 5): judul kecil uppercase muted di kiri + aksi di kanan.
 *  Dipakai kelima tab supaya polanya sama; `action` boleh kosong. */
export function TabHead({ title, action }: { title: string; action?: ReactNode }) {
  return (
    <div className="mb-3 flex items-center justify-between gap-2">
      <h2 className="text-xs font-medium uppercase tracking-[0.02em] text-muted">{title}</h2>
      {action}
    </div>
  );
}
