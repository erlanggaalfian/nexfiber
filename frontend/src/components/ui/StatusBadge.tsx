import { StatusBadge as DataStatusBadge, statusTone } from "../data";

/** Kapsul status ramping (Precision Utility 2026-12-01): `text-xs
 *  font-medium px-2 py-0.5 rounded-full` + dot 6px + latar tint lembut
 *  (bg 10% / border 20% dari warna status).
 *
 *  Membungkus `StatusBadge` dari `components/data.tsx` — peta status ->
 *  ikon/warna/label (ONU_STATUS) TETAP di sana, satu-satunya sumber
 *  (AGENTS.md "DRY"). Tint kapsul di sini dikunci ke token warna
 *  kanonik lewat `statusTone()` (bukan peta status kedua): satu status
 *  hanya punya satu warna, di semua permukaan.
 *
 *  Bentuk mengikuti DESIGN §8: teks + ikon pembeda per status (bukan
 *  warna saja), tanpa glow, tanpa pulse. Kunci status = nilai enum
 *  backend (`onus.status`, `olts.status`, `admin_state` "disabled") —
 *  termasuk status kesehatan OLT (online/offline/unreachable). Status
 *  tak dikenal jatuh ke "Belum diketahui". `withLabel=false` hanya
 *  untuk kolom sempit (lihat pengecualian Configured di DESIGN §8):
 *  label tetap ada untuk pembaca layar (sr-only) dan tooltip lengkap
 *  di `title`; dot tidak dirender dalam mode ikon-saja (ikon pembeda
 *  sudah menjadi penanda).
 *
 *  CATATAN: kapsul (rounded-full) adalah penyimpangan sadar dari
 *  larangan pill DESIGN §6 — diputuskan spesifikasi Precision Utility
 *  2026-12-01 (badge status memakai kapsul ramping, bukan blok warna). */
const PILL: Record<string, string> = {
  "text-up": "border-up/20 bg-up/10 text-up",
  "text-down": "border-down/20 bg-down/10 text-down",
  "text-warn": "border-warn/20 bg-warn/10 text-warn",
  "text-idle": "border-line bg-subtle text-muted",
  "text-offline": "border-line bg-subtle text-offline",
};

/** Kapsul nada bersama untuk status non-enum (kartu OLT, tautan uplink,
 *  hasil log, port ONU, aktif/nonaktif settings): satu bentuk kapsul
 *  StatusBadge, nada dari peta PILL yang sama. */
export function TonePill({ tone, title, className = "", children }: {
  tone: "up" | "down" | "warn" | "idle";
  title?: string;
  className?: string;
  children: React.ReactNode;
}) {
  const pill = PILL[`text-${tone}`] ?? PILL["text-idle"];
  return (
    <span title={title} className={`inline-flex shrink-0 items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium whitespace-nowrap ${pill} ${className}`}>
      <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-current" />
      {children}
    </span>
  );
}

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
  const tone = statusTone(status);
  const pill = PILL[tone] ?? PILL["text-idle"];
  /* Tanpa label (kartu mobile + kolom Status tabel): ikon saja dalam
     lingkaran bertint 32px — logo status cukup menunjukkan keadaan,
     label penuh tetap di tooltip + pembaca layar (perintah pemilik
     2026-12-01: status mobile cukup logonya). */
  if (!withLabel) {
    return (
      <span className={`inline-flex size-8 shrink-0 items-center justify-center rounded-full border ${pill} ${className}`}>
        <DataStatusBadge status={status} reason={reason} withLabel={false} />
      </span>
    );
  }
  return (
    <span className={`inline-flex max-w-full items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium ${pill} ${className}`}>
      <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-current" />
      <DataStatusBadge status={status} reason={reason} withLabel={withLabel} />
    </span>
  );
}
