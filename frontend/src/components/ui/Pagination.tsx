import { useEffect, useRef, type ReactNode } from "react";
import { CaretDoubleLeft, CaretDoubleRight, CaretLeft, CaretRight } from "@phosphor-icons/react";
import { Button } from "./button";
import { nf, pluralUnit } from "../data";
import { pageWindow } from "../../lib/pagination";

/** Pager bersama untuk semua daftar terpaginasi (Logs, Configured, tab ONU
 *  OltDetail). Satu tempat, satu pola — jangan tulis pager inline lagi.
 *
 *  Pola: panah ganda, panah tunggal, nomor 1 2 3 4 5, panah tunggal,
 *  panah ganda — jendela geser 5 nomor (lihat `pageWindow`), panah memakai
 *  ikon Phosphor Caret supaya konsisten dengan ikon lain di aplikasi dan
 *  terbaca jelas pada target sentuh 44px. Halaman aktif solid brand
 *  (bg-brand + teks on-fiber yang kontras), nomor lain quiet, panah
 *  secondary. Nomor halaman memakai .font-mono-num (angka tabular). Di bawah 768px (md) dua baris (pola yang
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
  label = "Pagination",
  compact = false,
}: {
  page: number;
  pages: number;
  onPage: (p: number) => void;
  className?: string;
  /** Nama daftar pemilik pager ini: halaman berpager ganda (device
   *  dan kesalahan TR-069, kartu mobile dan footer Daftar ONU)
   *  tidak boleh punya dua landmark "Paginasi" dan tombol "Halaman 2"
   *  kembar tanpa sasaran. Konteksnya ikut di nama tiap tombol. */
  label?: string;
  /** Bentuk ringkas untuk pager sekunder (potongan kartu mobile di
   *  dalam halaman server): panah + "Halaman X dari Y", tanpa deret
   *  nomor. Dua pager bernomor identik bertumpuk (kartu 1-5 di atas
   *  server 1-5, tangkapan Configured mobile putaran 104) terbaca
   *  duplikasi dan mengaburkan mana pager utama daftarnya; bentuk
   *  ringkas menyatakan hierarkinya sambil mempertahankan target
   *  44px dan pemulihan fokus yang sama. */
  compact?: boolean;
}) {
  const numbers = pageWindow(page, pages);
  const context = label === "Pagination" ? "" : `, ${label.replace(/^Pagination\s*/i, "")}`;
  /* Panah mati menyatakan sebabnya di nama aksesibel seperti
     kontrol mati lain (putaran 314): label aksi polos lama
     tidak menyebut mengapa panahnya mati. */
  const firstReason = page <= 1 ? " (already on the first page)" : "";
  const lastReason = page >= pages ? " (already on the last page)" : "";
  const navRef = useRef<HTMLElement>(null);
  /* Pindah halaman bisa melepas tombol yang sedang terfokus
     (nomor yang keluar dari jendela geser) atau menonaktifkannya
     (panah berikutnya di halaman terakhir): fokus jatuh ke body
     dan pengguna keyboard kehilangan tempatnya di daftar. Bila
     fokus memang hilang sesudah halaman berubah, pulihkan ke
     tombol halaman aktif; tombol yang masih hidup dan terfokus
     tidak diganggu.
     Pemeriksaannya sesudah render halaman baru terpasang
     (useEffect [page]), bukan satu frame sesudah klik
     (putaran 500): frame itu berjalan sebelum render halaman
     tujuan menonaktifkan panah batasnya, jadi tombolnya masih
     terbaca hidup dan terfokus, lalu render berikutnya
     menonaktifkannya dan fokus jatuh ke body tanpa ada yang
     memulihkannya (terbukti live daftar OLT 45 baris sintetis:
     Next ke halaman terakhir dan First dari halaman terakhir
     sama-sama berakhir BODY di desktop dan mobile, sedangkan
     tombol nomor yang tetap hidup mempertahankan fokusnya).
     Penanda pending memastikan pemulihan hanya untuk pindah
     halaman yang dimulai pager ini, bukan perubahan halaman
     dari luar atau render pertama. */
  const pendingFocusRef = useRef(false);
  useEffect(() => {
    if (!pendingFocusRef.current) return;
    pendingFocusRef.current = false;
    const active = document.activeElement as HTMLElement | null;
    const lost = !active || active === document.body
      || (active instanceof HTMLButtonElement && active.disabled);
    if (lost) navRef.current?.querySelector<HTMLElement>('[aria-current="page"]')?.focus();
  }, [page]);
  const goPage = (p: number) => {
    if (p !== page) {
      pendingFocusRef.current = true;
      /* Halaman tujuan yang dijepit induk kembali ke halaman
         ini tidak memicu effect di atas; penandanya tidak
         boleh menggantung untuk perubahan halaman berikutnya. */
      setTimeout(() => { pendingFocusRef.current = false; }, 2000);
    }
    onPage(p);
  };
  if (compact) {
    return (
      <nav ref={navRef} aria-label={label} className={`flex items-center gap-2 ${className}`}>
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page <= 1} onClick={() => goPage(page - 1)} aria-label={`Previous page${context}${firstReason}`}>
          <CaretLeft size={16} aria-hidden />
        </Button>
        {/* Teks halaman aktif menerima aria-current + tabIndex -1:
            pemulihan fokus goPage menunjuk [aria-current="page"]
            yang sama seperti deret nomor bentuk penuh. */}
        {/* "Card page": bentuk ringkas hanya dipakai pager kartu
            mobile, dan "Page 1 of 5" polos di atas pager server
            bernomor terbaca halaman daftar yang sama (putaran 329). */}
        <span tabIndex={-1} aria-current="page" className="rounded-sm text-sm whitespace-nowrap text-muted outline-none focus-visible:ring-2 focus-visible:ring-fiber/50">
          Card page <span className="font-mono-num font-semibold text-ink">{nf.format(page)}</span> of <span className="font-mono-num">{nf.format(pages)}</span>
        </span>
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page >= pages} onClick={() => goPage(page + 1)} aria-label={`Next page${context}${lastReason}`}>
          <CaretRight size={16} aria-hidden />
        </Button>
      </nav>
    );
  }
  return (
    <nav
      ref={navRef}
      aria-label={label}
      /* Celah baris bungkus 16px (gap-y-4): di mobile deret nomor
         turun ke baris kedua di bawah panah, berjarak setoken baris
         kontrol membungkus lain (bilah alat, baris chip Configured
         sejak putaran 230, PageFooter); celah 12px lama menunjuk
         ritme chip/PageFooter yang sudah tidak ada lagi. Celah
         mendatar antar tombol tetap 8px (putaran 194, 234). */
      className={`flex flex-wrap items-center justify-center gap-x-2 gap-y-4 md:justify-start ${className}`}
    >
      <div className="flex items-center gap-2">
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page <= 1} onClick={() => goPage(1)} aria-label={`First page${context}${firstReason}`}>
          <CaretDoubleLeft size={16} aria-hidden />
        </Button>
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page <= 1} onClick={() => goPage(page - 1)} aria-label={`Previous page${context}${firstReason}`}>
          <CaretLeft size={16} aria-hidden />
        </Button>
      </div>
      {/* gap-2 setoken kelompok panah di nav yang sama dan
          deret tombol lain (PillTabs, cardActions): gap-1.5
          lama membuat nomor halaman 2px lebih rapat dari
          panahnya sendiri (putaran 180). */}
      <div className="order-3 flex w-full items-center justify-center gap-2 md:order-none md:w-auto">
        {numbers.map((n) => (
          <Button
            key={n}
            size="sm"
            variant={n === page ? "primary" : "quiet"}
            className="min-h-11 min-w-11 font-mono-num lg:min-h-[42px] lg:min-w-[42px]"
            aria-label={`${nf.format(n)}: page${context}`}
            aria-current={n === page ? "page" : undefined}
            onClick={() => goPage(n)}
          >
            {/* Nomor halaman diformat id-ID seperti angka lain:
                halaman 1000 ke atas (Logs) tampil 1.000, bukan
                1000 mentah (putaran 126). */}
            {nf.format(n)}
          </Button>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page >= pages} onClick={() => goPage(page + 1)} aria-label={`Next page${context}${lastReason}`}>
          <CaretRight size={16} aria-hidden />
        </Button>
        <Button size="sm" className="min-h-11 min-w-11 lg:min-h-[42px] lg:min-w-[42px]" disabled={page >= pages} onClick={() => goPage(pages)} aria-label={`Last page${context}${lastReason}`}>
          <CaretDoubleRight size={16} aria-hidden />
        </Button>
      </div>
    </nav>
  );
}

/** Footer daftar terpaginasi: hitungan "Menampilkan X sampai Y dari Z
 *  satuan." (satuan dijamaakkan pluralUnit bersama menurut totalnya,
 *  putaran 250: "3 OLT" dan "3,594 log" lama salah jamak) dan pager
 *  (plus pemilih ukuran halaman bila ada) dalam satu
 *  pola. Desktop sebaris (hitungan kiri, pager kanan); mobile menumpuk
 *  (hitungan di tengah, pagination dua baris di bawahnya). */
export function PageFooter({ from, to, total, unit, totalNote, busy = false, children }: {
  from: number;
  to: number;
  total: number;
  unit: string;
  /** Kualifikasi total dari daftar terpotong (putaran 289):
      total footer adalah baris termuat saja, jadi kalimatnya
      menyebut cakupan itu, bukan total server. */
  totalNote?: string;
  /** Hitungan dan pager menilai baris placeholder selagi
      halaman/saringan baru dimuat (putaran 319): footer
      meredup ber-aria-busy seperti tabelnya, bukan mengaku
      hitungan lama sebagai hasil saringan baru. Pembungkus
      manual per halaman (putaran 318) tetap sah; prop ini
      untuk pemanggil yang footernya berdiri di luar
      pembungkus itu. */
  busy?: boolean;
  children: ReactNode;
}) {
  return (
    /* mt-5: jarak tabel ke footer 20px, simetris dengan jarak
       bilah alat ke tabel (mb-5) di semua daftar; mt-4 lama
       membuat tepi bawah daftar 4px lebih rapat dari tepinya
       yang lain (putaran 136). Celah bungkus 16px (gap-y-4):
       tumpukan hitungan ke pager di mobile dan baris bungkus
       desktop setoken baris kontrol membungkus lain; gap-3 rata
       lama membuat tumpukan footer satu-satunya tumpukan
       teks-ke-kontrol 12px di daftar (putaran 234). */
    <div aria-busy={busy || undefined}
         className={`mt-5 flex flex-col items-center gap-x-3 gap-y-4 md:flex-row md:flex-wrap md:justify-between ${busy ? "opacity-60 transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none" : "transition-opacity duration-[var(--motion-hover)] ease-out motion-reduce:transition-none"}`}>
      {busy && <span className="sr-only" role="status">Loading latest data…</span>}
      {/* Hitungan terumumkan saat halaman atau pencarian berubah:
          tanpa ini pembaca layar tidak tahu daftarnya sudah berganti
          isi sesudah tombol halaman atau isian cari dipakai. */}
      <p className="text-sm text-muted" aria-live="polite">
        {total === 0 ? (
          /* Angka nol mono seperti cabang terisi di bawahnya:
             nol sans polos membuat hitungan kosong satu-satunya
             hitungan footer yang tidak tabular (putaran 154). */
          <>Showing <span className="font-mono-num">0</span> of <span className="font-mono-num">0</span> {pluralUnit(unit, 0)}{totalNote ? ` ${totalNote}` : "."}</>
        ) : (
          <>
            {/* Kata sampai sans di antara dua angka mono:
                pembungkus mono tunggal lama ikut memono-kan
                kata penghubungnya (putaran 162). */}
            Showing <span className="font-mono-num">{nf.format(from)}</span> to <span className="font-mono-num">{nf.format(to)}</span> of{" "}
            <span className="font-mono-num">{nf.format(total)}</span> {pluralUnit(unit, total)}{totalNote ? ` ${totalNote}` : "."}
          </>
        )}
      </p>
      {children}
    </div>
  );
}
