/** Decimal numbers in form fields (coordinates, attenuation).
 *
 * The app displays English format (1,234.5), and input accepts that
 * shape plus the comma-decimal shape operators may still type
 * ("-7,123456", "1.234,5"): a thousands-grouped pattern is read as
 * grouping, any other single comma as the decimal point. Empty =
 * null; anything else is a valid number or NaN (rejecting it is the
 * caller's validator's job, not a silent null on submit).
 */
export function parseDecimal(v: string): number | null {
  const t = v.trim();
  if (t === "") return null;
  if (/^-?\d{1,3}(,\d{3})+(\.\d+)?$/.test(t)) return Number(t.replace(/,/g, ""));
  if (/^-?\d{1,3}(\.\d{3})+(,\d+)?$/.test(t)) return Number(t.replace(/\./g, "").replace(",", "."));
  return Number(t.replace(",", "."));
}

/** Kosong sah (null); selain itu harus angka dalam rentang. */
export function decimalInRange(v: string, min: number, max: number): boolean {
  const n = parseDecimal(v);
  return n === null || (Number.isFinite(n) && n >= min && n <= max);
}

/** Jumlah desimal sesudah pemisah (koma atau titik): kolom backend
 *  Numeric(9,6) koordinat dan Numeric(5,2) attenuation membulatkan
 *  desimal berlebih diam-diam, jadi batasnya dinyatakan di isian
 *  (putaran 272, dipakai bersama sejak putaran 273). */
export function decimalPlaces(v: string): number {
  const m = /^[+-]?\d*(?:[.,](\d+))?$/.exec(v.trim());
  return m?.[1]?.length ?? 0;
}
