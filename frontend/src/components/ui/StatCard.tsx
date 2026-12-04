import { TonePill } from "./StatusBadge";

/** Kartu statistik ringkas halaman settings (TR-069, VPN Tunnels):
 *  label uppercase kecil, nilai mono besar, konteks opsional di baris
 *  sendiri, pill nada opsional di samping nilai. Satu sumber di sini:
 *  sebelumnya kedua halaman menulis markup yang sama sendiri-sendiri
 *  (aturan DRY AGENTS.md). Di bawah lg kartu rata tanpa bingkai,
 *  mengikuti pola section settings lain. */
export function StatCard({ label, value, context, tone, smallValue = false }: {
  label: string;
  value: string;
  /** Baris keterangan di bawah nilai: nilai panjang tidak boleh ikut
   *  membungkus di ubin separuh lebar mobile. */
  context?: string;
  tone?: "up" | "down" | "warn" | "idle";
  /** Nilai panjang (mis. subnet "10.198.198.0/24") memakai ukuran
   *  lebih kecil supaya tidak terpotong di tengah angka. */
  smallValue?: boolean;
}) {
  return (
    <div className="rounded-xl border border-subtle bg-surface p-4 shadow-card max-lg:border-0 max-lg:shadow-none">
      <p className="text-xs font-semibold tracking-wide text-muted uppercase">{label}</p>
      <div className="mt-1.5 flex items-center gap-2">
        <span className={`font-mono-num font-bold ${smallValue ? "text-base" : "text-xl"}`}>{value}</span>
        {tone && <TonePill tone={tone}>{tone === "up" ? "Berjalan" : tone === "down" ? "Mati" : tone}</TonePill>}
      </div>
      {context && <p className="mt-1 text-xs text-muted">{context}</p>}
    </div>
  );
}
