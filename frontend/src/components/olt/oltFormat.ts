/** Format angka metrik OLT yang dipakai lebih dari satu tab Detail OLT. */

export function fmtUptime(seconds: number | null) {
  if (seconds === null) return "—";
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  // Satuan Indonesia: h=hari, j=jam, m=menit — jangan pakai "h" untuk jam supaya tidak rancu.
  return d > 0 ? `${d} hari ${h} jam` : h > 0 ? `${h} jam ${m} mnt` : `${m} menit`;
}

export const pct = (v: number | null) => (v === null ? "—" : `${Number(v).toFixed(0)}%`);
