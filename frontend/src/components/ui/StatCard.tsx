/** Kartu statistik ringkas halaman settings (TR-069, VPN Tunnels):
 *  label uppercase kecil, nilai mono besar, konteks opsional menempel
 *  di dasar kartu. Satu sumber di sini: sebelumnya kedua halaman
 *  menulis markup yang sama sendiri-sendiri (aturan DRY AGENTS.md).
 *  Bentuk mengikuti KpiCard (bantalan p-5 sm:p-6, label text-xxs,
 *  konteks mt-auto) supaya kartu angka di Graph Data dan settings
 *  terasa satu keluarga; bedanya StatCard tanpa tile ikon dan rata
 *  tanpa bingkai di bawah lg, mengikuti pola section settings lain.
 *  Nada status mewarnai nilai dan titiknya, bukan pill terpisah:
 *  nilai status ("Aktif") plus pill ("Berjalan") mengucapkan hal
 *  yang sama dua kali dalam satu kartu. */
import type { ReactNode } from "react";

const TONE_TEXT = {
  up: "text-up",
  down: "text-down",
  warn: "text-warn",
  idle: "text-muted",
} as const;

export function StatCard({ label, value, context, tone, smallValue = false, mono = true }: {
  label: string;
  value: string;
  /** Nilai kata (mis. "Aktif") memakai huruf UI biasa, bukan mono:
   *  mono di aplikasi ini untuk angka dan identifier (DESIGN §4,
   *  pola Metric Monitoring OLT), kata status berhuruf mono besar
   *  terbaca seperti keluaran terminal dan tidak sejajar kartu
   *  angka di sebelahnya (tangkapan TR-069 putaran 54). */
  mono?: boolean;
  /** Baris keterangan di dasar kartu: nilai panjang tidak boleh ikut
   *  membungkus di ubin separuh lebar mobile, dan konteks antar kartu
   *  sebaris sejajar di dasar seperti KpiCard. ReactNode supaya angka
   *  konteks bisa memakai font-mono-num seperti KpiCard. */
  context?: ReactNode;
  /** Nada keadaan hidup: nilai dan titik di depannya berwarna nada
   *  ini, satu sinyal status tanpa pill duplikat. */
  tone?: "up" | "down" | "warn" | "idle";
  /** Nilai panjang (mis. subnet "10.198.198.0/24") memakai ukuran
   *  lebih kecil supaya tidak terpotong di tengah angka. */
  smallValue?: boolean;
}) {
  return (
    <div className="flex flex-col rounded-xl border border-line bg-surface p-5 shadow-card max-lg:border-0 max-lg:shadow-none sm:p-6">
      <p className="text-xxs font-semibold tracking-wider text-muted uppercase">{label}</p>
      <div className="mt-2 flex items-center gap-2">
        {tone && <span aria-hidden className={`size-2 shrink-0 rounded-full bg-current ${TONE_TEXT[tone]}`} />}
        <span className={`${mono ? "font-mono-num" : ""} font-bold tracking-[-0.015em] ${tone ? TONE_TEXT[tone] : "text-ink"} ${smallValue ? "text-base sm:text-xl" : "text-xl leading-none sm:text-kpi"}`}>{value}</span>
      </div>
      {context && <p className="mt-auto pt-2 text-xs text-muted">{context}</p>}
    </div>
  );
}
