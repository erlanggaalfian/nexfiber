import { Button } from "./button";
import { pageWindow } from "../../lib/pagination";

/** Pager bersama untuk semua daftar terpaginasi (Logs, Configured, tab ONU
 *  OltDetail). Satu tempat, satu pola — jangan tulis pager inline lagi.
 *
 *  Pola: `« ‹ 1 2 3 4 5 › »` — jendela geser 5 nomor (lihat `pageWindow`),
 *  simbol « ‹ › » (bukan `<< < > >>` harfiah). Halaman aktif solid brand
 *  (bg-brand + teks on-fiber yang kontras), nomor lain quiet, panah
 *  secondary. Nomor halaman memakai .font-mono-num (angka tabular). Di bawah 768px dua baris (pola yang
 *  sama seperti Pagination NetraVision): baris 1 panah « ‹ › », baris 2
 *  nomor — supaya muat tanpa mengecilkan target sentuh (DESIGN §9: semua
 *  tombol pager `min-w-11` = 44px).
 *
 *  Yang TIDAK diubah komponen ini: teks jumlah ("X–Y dari Z") dan pemilih
 *  ukuran halaman tetap di halaman pemakai, karena itu milik konteks
 *  masing-masing, bukan pager.
 */
export function Pagination({
  page,
  pages,
  onPage,
  className = "",
}: {
  page: number;
  pages: number;
  onPage: (p: number) => void;
  className?: string;
}) {
  const numbers = pageWindow(page, pages);
  return (
    <nav
      aria-label="Pagination"
      className={`flex flex-wrap items-center justify-center gap-x-2 gap-y-2 sm:justify-start ${className}`}
    >
      <div className="flex items-center gap-2">
        <Button size="sm" className="min-h-11 min-w-11" disabled={page <= 1} onClick={() => onPage(1)} aria-label="Halaman pertama">
          «
        </Button>
        <Button size="sm" className="min-h-11 min-w-11" disabled={page <= 1} onClick={() => onPage(page - 1)} aria-label="Halaman sebelumnya">
          ‹
        </Button>
      </div>
      <div className="order-3 flex w-full items-center justify-center gap-1.5 sm:order-none sm:w-auto">
        {numbers.map((n) => (
          <Button
            key={n}
            size="sm"
            variant={n === page ? "primary" : "quiet"}
            className="min-h-11 min-w-11 font-mono-num"
            aria-label={`Halaman ${n}`}
            aria-current={n === page ? "page" : undefined}
            onClick={() => onPage(n)}
          >
            {n}
          </Button>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button size="sm" className="min-h-11 min-w-11" disabled={page >= pages} onClick={() => onPage(page + 1)} aria-label="Halaman berikutnya">
          ›
        </Button>
        <Button size="sm" className="min-h-11 min-w-11" disabled={page >= pages} onClick={() => onPage(pages)} aria-label="Halaman terakhir">
          »
        </Button>
      </div>
    </nav>
  );
}
