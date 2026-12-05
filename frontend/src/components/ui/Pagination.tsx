import { useRef, type ReactNode } from "react";
import { CaretDoubleLeft, CaretDoubleRight, CaretLeft, CaretRight } from "@phosphor-icons/react";
import { Button } from "./button";
import { nf } from "../data";
import { pageWindow } from "../../lib/pagination";

/** Pager bersama untuk semua daftar terpaginasi (Logs, Configured, tab ONU
 *  OltDetail). Satu tempat, satu pola — jangan tulis pager inline lagi.
 *
 *  Pola: panah ganda, panah tunggal, nomor 1 2 3 4 5, panah tunggal,
 *  panah ganda — jendela geser 5 nomor (lihat `pageWindow`), panah memakai
 *  ikon Phosphor Caret supaya konsisten dengan ikon lain di aplikasi dan
 *  terbaca jelas pada target sentuh 44px. Halaman aktif solid brand
 *  (bg-brand + teks on-fiber yang kontras), nomor lain quiet, panah
 *  secondary. Nomor halaman memakai .font-mono-num (angka tabular). Di bawah 768px dua baris (pola yang
 *  sama seperti Pagination NetraVision): baris 1 panah « ‹ › », baris 2
 *  nomor — supaya muat tanpa mengecilkan target sentuh (DESIGN §9: semua
 *  tombol pager `min-w-11` = 44px).
 *
 *  Teks jumlah dan tata letak footer tinggal di `PageFooter` di berkas
 *  yang sama: satu pola untuk semua daftar terpaginasi (sebelumnya footer
 *  settings menengah berkolom sedangkan Configured, Log, dan Daftar ONU
 *  sebaris, dengan kata dan jarak yang berbeda-beda). Pemilih ukuran
 *  halaman tetap milik halaman pemakai, diteruskan sebagai anak footer.
 */
export function Pagination({
  page,
  pages,
  onPage,
  className = "",
  label = "Paginasi",
}: {
  page: number;
  pages: number;
  onPage: (p: number) => void;
  className?: string;
  /** Nama daftar pemilik pager ini: halaman berpager ganda (perangkat
   *  dan kesalahan TR-069, kartu mobile dan footer Daftar ONU)
   *  tidak boleh punya dua landmark "Paginasi" dan tombol "Halaman 2"
   *  kembar tanpa sasaran. Konteksnya ikut di nama tiap tombol. */
  label?: string;
}) {
  const numbers = pageWindow(page, pages);
  const context = label === "Paginasi" ? "" : `, ${label.replace(/^Paginasi\s*/i, "")}`;
  const navRef = useRef<HTMLElement>(null);
  /* Pindah halaman bisa melepas tombol yang sedang terfokus
     (nomor yang keluar dari jendela geser) atau menonaktifkannya
     (panah berikutnya di halaman terakhir): fokus jatuh ke body
     dan pengguna keyboard kehilangan tempatnya di daftar. Bila
     fokus memang hilang sesudah halaman berubah, pulihkan ke
     tombol halaman aktif; tombol yang masih hidup dan terfokus
     tidak diganggu. */
  const goPage = (p: number) => {
    onPage(p);
    requestAnimationFrame(() => {
      const active = document.activeElement as HTMLElement | null;
      const lost = !active || active === document.body
        || (active instanceof HTMLButtonElement && active.disabled);
      if (lost) navRef.current?.querySelector<HTMLElement>('[aria-current="page"]')?.focus();
    });
  };
  return (
    <nav
      ref={navRef}
      aria-label={label}
      className={`flex flex-wrap items-center justify-center gap-x-2 gap-y-2 sm:justify-start ${className}`}
    >
      <div className="flex items-center gap-2">
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page <= 1} onClick={() => goPage(1)} aria-label={`Halaman pertama${context}`}>
          <CaretDoubleLeft size={16} aria-hidden />
        </Button>
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page <= 1} onClick={() => goPage(page - 1)} aria-label={`Halaman sebelumnya${context}`}>
          <CaretLeft size={16} aria-hidden />
        </Button>
      </div>
      <div className="order-3 flex w-full items-center justify-center gap-1.5 sm:order-none sm:w-auto">
        {numbers.map((n) => (
          <Button
            key={n}
            size="sm"
            variant={n === page ? "primary" : "quiet"}
            className="min-h-11 min-w-11 font-mono-num lg:min-h-[42px] lg:min-w-[42px]"
            aria-label={`Halaman ${n}${context}`}
            aria-current={n === page ? "page" : undefined}
            onClick={() => goPage(n)}
          >
            {n}
          </Button>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page >= pages} onClick={() => goPage(page + 1)} aria-label={`Halaman berikutnya${context}`}>
          <CaretRight size={16} aria-hidden />
        </Button>
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page >= pages} onClick={() => goPage(pages)} aria-label={`Halaman terakhir${context}`}>
          <CaretDoubleRight size={16} aria-hidden />
        </Button>
      </div>
    </nav>
  );
}

/** Footer daftar terpaginasi: hitungan "Menampilkan X sampai Y dari Z
 *  satuan." dan pager (plus pemilih ukuran halaman bila ada) dalam satu
 *  pola. Desktop sebaris (hitungan kiri, pager kanan); mobile menumpuk
 *  (hitungan di tengah, pagination dua baris di bawahnya). */
export function PageFooter({ from, to, total, unit, children }: {
  from: number;
  to: number;
  total: number;
  unit: string;
  children: ReactNode;
}) {
  return (
    <div className="mt-4 flex flex-col items-center gap-3 sm:flex-row sm:flex-wrap sm:justify-between">
      {/* Hitungan terumumkan saat halaman atau pencarian berubah:
          tanpa ini pembaca layar tidak tahu daftarnya sudah berganti
          isi sesudah tombol halaman atau isian cari dipakai. */}
      <p className="text-sm text-muted" aria-live="polite">
        {total === 0 ? (
          <>Menampilkan 0 dari 0 {unit}.</>
        ) : (
          <>
            Menampilkan <span className="font-mono-num">{nf.format(from)} sampai {nf.format(to)}</span> dari{" "}
            <span className="font-mono-num">{nf.format(total)}</span> {unit}.
          </>
        )}
      </p>
      {children}
    </div>
  );
}
