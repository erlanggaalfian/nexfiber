import { ErrorState } from "../data";

/** Banner error terpusat (MISMATCH-03, DESIGN.md §8 "State data").
 *
 *  Membungkus `ErrorState` dari `components/data.tsx` (pesan +
 *  penyebab + tombol "Coba lagi", `role="alert"`) di dalam cangkang
 *  banner: border + tint `destructive` (rose, Precision Utility
 *  2026-12-01) supaya tampil sebagai banner
 *  setingkat halaman/section, bukan baris error inline di dalam tabel.
 *  Untuk error inline di dalam konten tabel/kartu, `ErrorState`
 *  mentah tetap dipakai apa adanya.
 *
 *  Isi mengikuti pola DESIGN §8: penyebab + tindakan ("Coba lagi"
 *  bila `onRetry` diisi). Tanpa teks penjelas panjang. */
export function ErrorBanner({
  message,
  cause,
  onRetry,
  className = "",
}: {
  /** Penyebab singkat (mis. "Gagal terhubung ke OLT-1 (timeout 10s)."). */
  message: string;
  /** Detail tambahan, tampil kecil muted di bawah pesan. */
  cause?: string;
  /** Bila diisi, tampil tombol "Coba lagi". */
  onRetry?: () => void;
  className?: string;
}) {
  return (
    <div
      className={`overflow-hidden rounded-lg border border-destructive/30 bg-destructive/10 ${className}`}
    >
      <ErrorState message={message} cause={cause} onRetry={onRetry} />
    </div>
  );
}
