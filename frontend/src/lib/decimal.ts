/** Angka desimal gaya Indonesia: koma adalah pemisah desimal.
 *
 * Satu definisi untuk semua isian desimal (koordinat, redaman):
 * sebelumnya redaman menerima "3,5" tetapi koordinat menolak
 * "-7,123456" karena Number() hanya mengenal titik, padahal operator
 * mengetik koma di semua isian. Kosong = null; selain itu angka sah
 * atau NaN (penolakannya urusan validator pemanggil, bukan diam-diam
 * menjadi null saat submit).
 */
export function parseDecimal(v: string): number | null {
  const t = v.trim();
  if (t === "") return null;
  // "1.234,5" (titik ribuan + koma desimal) dan "3,5" sama-sama sah.
  const normalized = t.includes(",")
    ? t.replace(/\./g, "").replace(",", ".")
    : t;
  return Number(normalized);
}

/** Kosong sah (null); selain itu harus angka dalam rentang. */
export function decimalInRange(v: string, min: number, max: number): boolean {
  const n = parseDecimal(v);
  return n === null || (Number.isFinite(n) && n >= min && n <= max);
}
