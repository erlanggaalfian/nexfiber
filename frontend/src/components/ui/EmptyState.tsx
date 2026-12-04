import type { ReactNode } from "react";
import { Empty } from "../data";

/** State kosong terpusat (MISMATCH-03, DESIGN.md §8 "State data").
 *
 *  Membungkus `Empty` dari `components/data.tsx` (wadah `p-4` teks
 *  muted) dengan bentuk baku: ikon opsional + sebab + satu aksi,
 *  ditumpuk vertikal dan rata tengah — bentuk untuk area kosong
 *  seukuran kartu/section. Untuk sel kosong inline di dalam panel
 *  (mis. "Belum tersinkron."), `Empty` mentah tetap dipakai apa adanya.
 *
 *  Isi mengikuti pola DESIGN §8: sebab singkat + SATU aksi
 *  (mis. tombol Tambah / Hapus filter). Tanpa teks penjelas panjang. */
export function EmptyState({
  message,
  action,
  icon,
  children,
  className = "",
}: {
  /** Sebab kosong, satu baris (mis. "Belum ada OLT terdaftar."). */
  message: ReactNode;
  /** Satu aksi (mis. `<Button>Tambah OLT</Button>`). */
  action?: ReactNode;
  /** Ikon Phosphor (ukuran 20px dari pemanggil), tampil muted. */
  icon?: ReactNode;
  /** Baris tambahan opsional di bawah aksi. */
  children?: ReactNode;
  className?: string;
}) {
  return (
    <Empty>
      {/* Ruang napas lega (putaran 20): keadaan kosong seukuran kartu
          tidak rapat di tengah kartu besar. */}
      <div className={`flex w-full flex-col items-center gap-3 py-8 text-center ${className}`}>
        {icon && (
          <span aria-hidden className="text-muted">
            {icon}
          </span>
        )}
        <p className="text-sm text-ink">{message}</p>
        {action}
        {children}
      </div>
    </Empty>
  );
}
