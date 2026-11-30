import { StatusBadge as DataStatusBadge } from "../data";

/** Primitif badge status terpusat (MISMATCH-03, DESIGN.md §8).
 *
 *  Membungkus `StatusBadge` dari `components/data.tsx` — peta status ->
 *  ikon/warna/label (ONU_STATUS) TETAP di sana, satu-satunya sumber
 *  (AGENTS.md "DRY"). Primitif ini hanya memberi jalur impor kanonik
 *  `components/ui/` untuk pemakaian baru, supaya pemanggil tidak lagi
 *  mengimpor langsung dari `data.tsx` dan tidak menulis badge ad hoc.
 *
 *  Bentuk mengikuti DESIGN §8: teks + ikon pembeda per status (bukan
 *  warna saja), radius-sm, tanpa glow, tanpa pulse. Kunci status =
 *  nilai enum backend (`onus.status`, `olts.status`, `admin_state`
 *  "disabled") — termasuk status kesehatan OLT (online/offline/
 *  unreachable). Status tak dikenal jatuh ke "Belum diketahui".
 *  `withLabel=false` hanya untuk kolom sempit (lihat pengecualian
 *  Configured di DESIGN §8): label tetap ada untuk pembaca layar
 *  (sr-only) dan tooltip lengkap di `title`. */
export function StatusBadge({
  status,
  reason,
  withLabel = true,
  className = "",
}: {
  status: string;
  /** Keterangan tambahan perangkat (mis. last_down_reason): masuk
   *  tooltip + label pembaca layar, tidak mengubah ikon. */
  reason?: string | null;
  /** Default berlabel; false = ikon saja (hanya bila ruang terbukti
   *  tidak cukup, DESIGN §8). */
  withLabel?: boolean;
  className?: string;
}) {
  return (
    <span className={className || undefined}>
      <DataStatusBadge status={status} reason={reason} withLabel={withLabel} />
    </span>
  );
}
