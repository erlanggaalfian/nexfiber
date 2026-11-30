import type { ReactNode } from "react";

/** Wadah kartu generik (MISMATCH-03, DESIGN.md §6/§8, §15.3 D3).
 *
 *  Selaras dengan `Panel` di `components/data.tsx`: cangkang yang sama
 *  persis (`rounded-card` 16px + `border-line/60` + `bg-surface` + `p-6`
 *  + entrance 300ms) — bedanya Card TIDAK membawa header judul
 *  (Panel punya header sub-panel uppercase text-xs). Pakai Card untuk
 *  section yang judulnya diatur `SectionHeader`, atau untuk konten
 *  tanpa judul sama sekali; pakai Panel bila butuh header sub-panel
 *  bawaan. Jangan menulis cangkang kartu ad hoc di halaman.
 *
 *  Tanpa shadow permanen (DESIGN §7): kedalaman dari satu langkah nada,
 *  bukan bayangan. `interactive` hanya untuk kartu yang bisa diklik
 *  (mis. dibungkus Link): menambah `hover-lift` (naik 2px + shadow
 *  150ms, DESIGN §2.1) — kartu statis tidak memakai lift. */
export function Card({
  children,
  interactive = false,
  className = "",
}: {
  children: ReactNode;
  /** Kartu bisa diklik: aktifkan hover-lift. Default statis. */
  interactive?: boolean;
  className?: string;
}) {
  return (
    <section
      className={`entrance rounded-card border border-line/60 bg-surface p-6 ${interactive ? "hover-lift" : ""} ${className}`}
    >
      {children}
    </section>
  );
}
