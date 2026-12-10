import type { ReactNode } from "react";

/** Wadah kartu generik (MISMATCH-03, DESIGN.md §6/§8, §15.3 D3, Precision
 *  Utility 2026-12-01).
 *
 *  Cangkang baku semua kartu: `rounded-xl` (12px) + hairline `border-line`
 *  + `bg-surface` + `shadow-none` + `p-6`, selaras dengan `Panel` di
 *  `components/data.tsx` (bedanya Card TIDAK membawa header judul).
 *  Pakai Card untuk section yang judulnya diatur `SectionHeader`, atau
 *  untuk konten tanpa judul sama sekali; pakai Panel bila butuh header
 *  sub-panel bawaan. Jangan menulis cangkang kartu ad hoc di halaman.
 *
 *  Tanpa shadow permanen (DESIGN §7): kedalaman dari satu langkah nada,
 *  bukan bayangan. `interactive` hanya untuk kartu yang bisa diklik
 *  (mis. dibungkus Link): menambah `hover-lift` (naik 2px + shadow
 *  150ms, DESIGN §2.1) — kartu statis tidak memakai lift. */
/** Cangkang kartu tanpa animasi masuk dan tanpa shadow (putaran
 *  236): satu sumber radius, garis, latar, dan bantalan kartu
 *  untuk Card di bawah dan cermin skeletonnya di Dashboard,
 *  Authorize, dan baris KPI OLT. Skeleton menambahkan
 *  `shadow-card` sendiri seperti kartu aslinya (Card dan
 *  KpiCard sama-sama ber-shadow): cangkang skeleton tulisan
 *  tangan lama tanpa shadow membuat kartu skeleton rata lalu
 *  bayangannya muncul mendadak saat data tiba, satu-satunya
 *  permukaan skeleton yang tidak mencerminkan elevasi aslinya
 *  (baris KPI OLT sudah mencerminkan shadow kondisionalnya).
 *  `entrance` tetap hanya milik Card: skeleton tidak perlu
 *  beranimasi masuk sebelum digantikan data. */
export const cardShell = "rounded-xl border border-line bg-surface p-5 sm:p-6";

/** Cangkang kartu ber-shadow untuk cermin skeleton
 *  (putaran 240): cardShell + shadow-card yang sama untuk
 *  cermin skeleton kartu Dashboard dan Authorize, meniru
 *  elevasi Card dan KpiCard aslinya (putaran 236).
 *  Sebelumnya komposisi yang sama ditulis tangan sebelas
 *  kali sehingga bayangan cermin bisa menyimpang dari
 *  kartu aslinya. */
export const cardShellShadow = `${cardShell} shadow-card`;

/** Cangkang kartu Detail ber-shadow (putaran 237): radius kartu
 *  (rounded-card), garis subtle, dan shadow-card yang sama untuk
 *  kartu isi Detail OLT, kartu grafik Graph Data, ubin Monitoring,
 *  panel tak terjangkau, dan kartu Ubah password, beserta cermin
 *  skeletonnya. Sebelumnya cangkang yang sama ditulis tangan
 *  enam belas kali di rute fokus putaran ini sehingga bantalan
 *  dan bayangan kartu Detail bisa menyimpang dari cermin
 *  skeletonnya saat salah satu diubah. Pemanggil menambah
 *  entrance, margin, dan varian tata letaknya (flex, text-center,
 *  w-full overflow-hidden) di sekitar token. Beda keluarga dari
 *  cardShell di atas (garis line tanpa shadow bawaan, milik Card
 *  Dashboard/Authorize) dan dari Panel data.tsx (garis line):
 *  keluarga Detail memang bergaris subtle ber-shadow. */
export const detailCardShell = "rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6";

/** Cangkang kartu sisipan (putaran 237): kartu di dalam kartu
 *  bergaris subtle berlatar subtle berbantalan kartu 20/24px
 *  untuk ubin Rx dan sisipan grafik Detail ONU, kartu kepala
 *  device, panel port fisik, sisipan grafik Graph Data, dan
 *  kartu sakelar tab Lanjutan, beserta cermin skeletonnya.
 *  Sebelumnya cangkang yang sama ditulis tangan sepuluh kali,
 *  dan dua kartu sakelar Lanjutan beserta cerminnya berhenti di
 *  p-5 rata sehingga bantalan desktopnya 20px, satu-satunya
 *  kartu sisipan yang lebih sempit dari bantalan kartu 24px
 *  DESIGN 16.4. Pemanggil menambah varian tata letaknya
 *  (flex, tinggi ubin, margin) di sekitar token. */
export const insetCardShell = "rounded-xl border border-subtle bg-subtle p-5 sm:p-6";
/** Cangkang kartu tabel beroverflow-hidden (putaran 241):
 *  kartu tabel TableCard, tab network Detail OLT, dan
 *  cermin skeletonnya. Di bawah lg kartu melebur ke latar
 *  halaman (tanpa border dan bayangan) karena daftar
 *  mobile tampil sebagai kartu-kartu sendiri. Kelas yang
 *  sama sebelumnya ditulis tangan lima kali sehingga
 *  pelelehan mobile cermin skeleton bisa menyimpang dari
 *  kartu tabel aslinya. */
export const tableCardShell = "w-full overflow-hidden rounded-xl border border-subtle bg-surface shadow-card max-lg:border-0 max-lg:bg-transparent max-lg:shadow-none";
/** Cangkang strip status Detail OLT (putaran 241): strip
 *  kesehatan satu baris berbantalan mendatar kartu dan
 *  tegak 16px, beserta cermin skeletonnya. Kelas yang
 *  sama sebelumnya ditulis tangan tiga kali dan cermin
 *  skeletonnya membawa shadow-card yang tidak dimiliki
 *  strip aslinya sehingga bayangan melompat saat data
 *  tiba. */
export const stripShell = "rounded-card border border-subtle bg-surface px-5 py-4 sm:px-6";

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
      className={`entrance ${cardShell} shadow-card ${interactive ? "hover-lift" : ""} ${className}`}
    >
      {children}
    </section>
  );
}
