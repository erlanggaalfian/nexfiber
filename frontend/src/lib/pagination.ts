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
export function pageWindow(page: number, pages: number, size = 5): number[] {
  const total = Math.max(Math.floor(pages) || 1, 1);
  const current = Math.min(Math.max(Math.floor(page) || 1, 1), total);
  const count = Math.min(Math.max(Math.floor(size) || 1, 1), total);
  let start = current - Math.floor(count / 2);
  start = Math.max(start, 1);
  start = Math.min(start, total - count + 1);
  return Array.from({ length: count }, (_, i) => start + i);
}
