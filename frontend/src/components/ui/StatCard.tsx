/** Kartu statistik ringkas halaman settings (TR-069, VPN Tunnels):
 *  label uppercase kecil, nilai mono besar, konteks opsional menempel
 *  di dasar kartu. Satu sumber di sini: sebelumnya kedua halaman
 *  menulis markup yang sama sendiri-sendiri (aturan DRY AGENTS.md).
 *  Bentuk mengikuti KpiCard (label text-xxs, konteks mt-auto)
 *  supaya kartu angka di Graph Data dan settings terasa satu
 *  keluarga; bedanya StatCard tanpa tile ikon dan rata tanpa
 *  bingkai maupun bantalan di bawah lg, mengikuti pola section
 *  settings lain (bantalan lg:p-6 hanya saat berbingkai).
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

export function StatCard({ label, value, context, tone, smallValue = false, mono = true, loading = false, emptyReason = "not read yet" }: {
  label: string;
  value: string;
  /** Sebab spesifik strip kosong untuk pembaca layar (putaran 215):
   *  strip generik "belum terbaca" menyamakan status layanan yang
   *  gagal dimuat, jumlah yang belum tiba, dan subnet yang belum
   *  terbaca; pemanggil menyebut sebab kartunya sendiri. */
  emptyReason?: string;
  /** Sedang memuat: nilai tampil sebagai bar skeleton setinggi
   *  kotak baris nilainya, bukan strip. Strip adalah penanda nilai
   *  tidak diketahui; selama muatan pertama ia terbaca "tidak ada
   *  data" sesaat sebelum angka tiba, dan konteks di bawahnya
   *  sudah skeleton sejak putaran 119 (putaran 123). Galat tetap
   *  strip karena pemanggil hanya menyalakan loading saat pending. */
  loading?: boolean;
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
   *  ini, satu signal status tanpa pill duplikat. */
  tone?: "up" | "down" | "warn" | "idle";
  /** Nilai panjang (mis. subnet "10.198.198.0/24") memakai ukuran
   *  lebih kecil supaya tidak terpotong di tengah angka. */
  smallValue?: boolean;
}) {
  return (
    /* Di bawah lg kartu ini pipih tanpa bingkai (pola section
       settings): bantalan ikut nol supaya label jatuh pada rel kiri
       yang sama dengan judul section polos dan tepi TableCard di
       bawahnya. Bantalan p-5 lama menggeser label 20px ke dalam dan
       menyisakan ruang mati antar baris KPI (tangkapan putaran 57,
       terukur label di x=41 melawan tepi kartu x=21). */
    <div className="flex flex-col rounded-xl border border-line bg-surface shadow-card max-lg:border-0 max-lg:p-0 max-lg:shadow-none lg:p-6">
      <p className="text-xxs font-semibold tracking-wider text-muted uppercase">{label}</p>
      {/* Label ke nilai dan nilai ke konteks 12px setoken
          KpiCard dan Metric Monitoring: mt-2/pt-2 lama
          membuat kartu angka settings 4px lebih rapat di
          kedua celahnya dari keluarga kartu angka yang
          bentuknya diikuti komponen ini (putaran 181). */}
      {/* gap-1.5: titik nada 8px ke nilai setoken klaster titik
          lain (ubin bucket Dashboard, baris grafik hover, strip
          kesehatan OLT): gap-2 lama satu-satunya klaster titik
          8px rute fokus yang 2px lebih lebar (putaran 232). */}
      <div className="mt-3 flex items-center gap-1.5">
        {/* Titik nada ikut disembunyikan selama memuat: nada idle
            pemanggil saat data belum ada akan terbaca keadaan
            sungguhan di samping bar skeleton. */}
        {tone && !loading && <span aria-hidden className={`size-2 shrink-0 rounded-full bg-current ${TONE_TEXT[tone]}`} />}
        {loading ? (
          <>
            {/* Setinggi kotak baris nilai aslinya (text-xl
                leading-none 22px, sm:text-kpi 30px; smallValue
                text-base 20px, sm:text-xl 28px) seperti bar nilai
                skeleton KPI Dashboard putaran 120, supaya baris KPI
                tidak melompat saat angka tiba. */}
            <span aria-hidden className={`block rounded-sm bg-sunken ${smallValue ? "h-5 w-28 sm:h-7" : "h-[22px] w-16 sm:h-[30px]"}`} />
            <span className="sr-only" role="status">Loading</span>
          </>
        ) : (
          /* Strip tanpa bacaan diredupkan seperti strip ubin Rx:
             strip tinta penuh seukuran nilai terbaca seperti
             angka terukur saat status gagal dimuat (putaran 159).
             Stripnya membawa salinan sr-only "belum terbaca"
             (putaran 211): strip polos tidak terumumkan pembaca
             layar, jadi kartu galat terbaca label + konteks
             tanpa nilai sama sekali. */
          <span className={`${mono ? "font-mono-num" : ""} font-bold tracking-[-0.015em] ${value === "—" ? "text-muted" : tone ? TONE_TEXT[tone] : "text-ink"} ${smallValue ? "text-base sm:text-xl" : "text-xl leading-none sm:text-kpi"}`}>{value}{value === "—" && <span className="sr-only"> {emptyReason}</span>}</span>
        )}
      </div>
      {context && <p className="mt-auto pt-3 text-xs text-muted">{context}</p>}
    </div>
  );
}
