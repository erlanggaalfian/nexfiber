import type { ReactNode } from "react";
import { Empty, StateActions } from "../data";

/** State kosong terpusat (MISMATCH-03, DESIGN.md §8 "State data").
 *
 *  Membungkus `Empty` dari `components/data.tsx` (wadah `p-6` teks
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
      {/* Ruang napas lega setoken ErrorState (putaran 20, 170):
          bantalan wadah Empty p-6 + py-4 = 40px, sama dengan
          py-10 ErrorState di slot kartu yang sama; py-8 lama
          membuat keadaan kosong 16px lebih tinggi dari keadaan
          galat sekeluarganya. Baris aksi StateActions bersama
          (putaran 234) supaya jarak pesan ke tombolnya satu sumber
          dengan ErrorState, bukan salinan kelasnya. */}
      <div className={`flex w-full flex-col items-center gap-3 py-4 text-center ${className}`}>
        {icon && (
          <span aria-hidden className="text-muted">
            {icon}
          </span>
        )}
        <p className="text-sm text-ink">{message}</p>
        {action && <StateActions>{action}</StateActions>}
        {children}
      </div>
    </Empty>
  );
}
