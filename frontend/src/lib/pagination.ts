/** Jendela nomor halaman untuk Pagination bersama (`components/ui/Pagination`).
 *
 *  Pola yang diminta pemilik (2026-11-17, dipakai dulu di NetraVision):
 *  jendela geser 5 nomor dengan tombol awal/mundur/maju/akhir —
 *  `« ‹ 1 2 3 4 5 › »`. Halaman aktif menggeser jendela: di awal jendela
 *  menempel di 1 (`1 2 3 4 5`), di tengah halaman aktif di tengah
 *  (`N-2 N-1 N N+1 N+2`), di akhir jendela menempel di halaman terakhir.
 *  Bila total halaman kurang dari `size`, semua nomor ditampilkan.
 *  `page` di luar rentang dijepit ke 1..pages (sama seperti sanitasi
 *  page di Logs/Configured).
 */
/** Id dari parameter alamat dalam bentuk kanonis backend
 *  (`IdInt`: 1..9223372036854775807): digit saja belum cukup —
 *  "0" dan digit di atas bigint ditolak 422 backend sehingga
 *  daftar terjebak keadaan galat yang coba-ulangnya tidak akan
 *  pernah berhasil, dan nol di depan ("007") membuat alamat
 *  mengaku id lain dari yang dinilai backend. Nilai tak sah
 *  menjadi "" (filter dilepas dan normalisasi alamat menulis
 *  ulang), nilai sah kehilangan nol depannya (putaran 270). */
export function canonicalIdParam(v: string | null): string {
  if (!v || !/^\d+$/.test(v)) return "";
  const n = BigInt(v);
  return n >= 1n && n <= 9223372036854775807n ? String(n) : "";
}

/** Nomor halaman dari parameter alamat dalam bentuk kanonis
 *  1..10000: nilai tak sah menjadi 1. Penulis alamat menulis
 *  halaman 1 sebagai ketiadaan parameter, jadi pemanggil
 *  hanya menulis parameternya bila hasilnya > 1 (putaran 285). */
export function canonicalPageParam(v: string | null): number {
  const n = Number(v);
  return Number.isFinite(n) && n >= 1 ? Math.min(10000, Math.floor(n)) : 1;
}

export function pageWindow(page: number, pages: number, size = 5): number[] {
  const total = Math.max(Math.floor(pages) || 1, 1);
  const current = Math.min(Math.max(Math.floor(page) || 1, 1), total);
  const count = Math.min(Math.max(Math.floor(size) || 1, 1), total);
  let start = current - Math.floor(count / 2);
  start = Math.max(start, 1);
  start = Math.min(start, total - count + 1);
  return Array.from({ length: count }, (_, i) => start + i);
}
