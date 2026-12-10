import type { ReactNode } from "react";
import { sectionTitle } from "../ui/KpiCard";
import { mutedText } from "../crud";

/** Kepala tab seragam: judul di kiri + aksi di kanan. Navigasi tabnya
 *  sendiri berupa pill di OltDetail.tsx, jadi kepala isi tab cukup judul
 *  tegas tanpa garis bawah. */
export function TabHead({ title, action, description }: { title: string; action?: ReactNode; description?: ReactNode }) {
  return (
    /* Distance kepala bagian ke isinya 16px (mb-4) setoken
       SectionHeader halaman Settings dan kepala daftar
       Dashboard (putaran 166-167): kepala tab Detail OLT
       berjarak sama dari kepala bagian lain yang sama-sama
       text-lg semibold. */
    <div className="mb-4">
      {/* Celah baris bungkus 12px (gap-y-3) dan jarak sebaris
          minimum 10px (gap-x-2.5, putaran 193) setoken kepala
          bagian SectionHeader/SectionHead putaran 192: aksi
          kanan yang turun ke baris sendiri di ponsel (tombol
          Tambah VLAN, tautan Buka di Configured) berjarak
          8px lama menempel ke judul, padahal judul ke isi
          tab di bawahnya 16px. */}
      <div className="flex flex-wrap items-center justify-between gap-x-2.5 gap-y-3">
        <h2 className={sectionTitle}>{title}</h2>
        {action}
      </div>
      {/* Keterangan satu baris di bawah judul setoken description
          SectionHeader (text-sm muted, mt-1): paragraf lepas lama
          di tab Uplink (text-xs mb-3) dan tab network (text-sm
          mb-4) membuat tiga kepala tab yang sama-sama berjudul
          text-lg berjarak dan berukuran beda dari saudaranya
          (putaran 141). */}
      {description && <p className={`mt-1 ${mutedText}`}>{description}</p>}
    </div>
  );
}
