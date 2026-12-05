/** Tab Splitter: filter + tabel daftar splitter (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), kolom sekunder disembunyikan di bawah breakpoint
 *  (pola DESIGN §9 / Configured), dan kartu mobile memuat semua data. */
import { MagnifyingGlass, ShareNetwork } from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { MobileCard, TableCard, UsageBar, cardActions, filterInput, focusFirstVisible, orDash, rowActions } from "../../crud";
import { coordText, fmt1, nf } from "../../data";
import { PageFooter, Pagination } from "../../ui/Pagination";
import { Button } from "../../ui/button";
import type { Splitter, Zone } from "../../../lib/api";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function SplitterTab({ query, zones, q, onQChange, zoneId, onZoneIdChange,
  isManager, emptyAction, addAction, onEdit, onDelete }: {
  query: TableQuery<Splitter[]>;
  zones: Zone[];
  q: string; onQChange: (v: string) => void;
  zoneId: string; onZoneIdChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (s: Splitter) => void;
  onDelete: (s: Splitter) => void;
}) {
  // Daftar splitter bisa puluhan baris: terpaginasi 20 per halaman,
  // halaman kembali ke 1 setiap filter berubah.
  const PAGE_SIZE = 20;
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [q, zoneId]);
  const all = query.data ?? [];
  const pages = Math.max(1, Math.ceil(all.length / PAGE_SIZE));
  const safePage = Math.min(page, pages);
  const pageRows = all.slice((safePage - 1) * PAGE_SIZE, safePage * PAGE_SIZE);
  const anyNoCapacity = all.some((s) => s.capacity === null);
  const filtering = q.trim() !== "" || zoneId !== "";
  return (
    <>
      <FilterBar addAction={addAction}>
        <span className="relative w-72 max-lg:w-auto max-lg:flex-1">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
                 placeholder="Cari splitter…" aria-label="Cari splitter" className={`${filterInput} w-full pl-9`} />
        </span>
        <select value={zoneId} onChange={(e) => onZoneIdChange(e.target.value)}
                aria-label="Filter zona" className={`${filterInput} max-lg:order-3 max-lg:w-full`}>
          <option value="">Semua zona</option>
          {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
        </select>
      </FilterBar>
      {anyNoCapacity && (
        <p className="mb-3 text-sm text-muted">
          Sebagian splitter belum punya kapasitas. Isi lewat Ubah supaya bar penggunaan tampil.
        </p>
      )}
      <TableCard
        caption="Daftar splitter"
        query={{ ...query, data: pageRows }}
        loadingText="Memuat splitter…"
        empty={filtering ? "Tidak ada splitter yang cocok dengan pencarian." : "Belum ada splitter."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <ShareNetwork size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button size="sm" onClick={() => { onQChange(""); onZoneIdChange(""); requestAnimationFrame(() => focusFirstVisible('main input[type="search"]')); }}>Hapus filter</Button>
          : emptyAction}
        columns={[
          { label: "Nama", className: "w-[18%]" },
          { label: "ID eksternal", className: "hidden w-[10%] xl:table-cell" },
          { label: "Tipe", className: "w-[7%]" },
          { label: "Induk", className: "hidden w-[7%] xl:table-cell" },
          /* Koordinat 14%: pasangan lintang/bujur lima desimal muat
             satu baris di desktop, tidak pecah dua/tiga baris. */
          { label: "Koordinat", className: "hidden w-[14%] text-right lg:table-cell" },
          /* Penggunaan rata kanan seperti nilainya (UsageBar alignEnd):
             kepala rata kiri membuat angka "1 ONU" menggantung jauh
             dari judul kolomnya (tangkapan putaran 63). */
          { label: "Penggunaan", className: "w-[15%] text-right" }, { label: "Zona", className: "w-[11%]" },
          /* Aksi 18%: Ubah + Hapus sebaris butuh sekitar 155px; 11% lama
             membuat keduanya bertumpuk dan baris setinggi 110px. */
          { label: "Aksi", className: "w-[18%] text-right" },
        ]}
        card={(s: Splitter) => (
          <MobileCard key={s.id}>
            <p className="font-medium leading-snug break-words">{s.name}</p>
            {/* Meta membungkus penuh: di sentuhan tidak ada tooltip
                untuk memulihkan teks yang terpotong elipsis. */}
            {/* Zona kosong dinyatakan "tanpa zona" seperti kolom Zona
                desktop yang menampilkan strip: segmen yang hilang
                terbaca belum diketahui. */}
            <p className="mt-1 font-mono-num text-xs break-words text-muted"
               title={[s.code, s.type.toUpperCase(), s.zone_name ?? "tanpa zona",
                 s.insertion_loss_db != null ? `redaman ${fmt1(s.insertion_loss_db)} dB` : null,
               ].filter(Boolean).join(" · ")}>
              {[s.code, s.type.toUpperCase(), s.zone_name ?? "tanpa zona",
                s.insertion_loss_db != null ? `redaman ${fmt1(s.insertion_loss_db)} dB` : null,
              ].filter(Boolean).join(" · ")}
            </p>
            <p className="mt-1 text-xs text-muted">
              <UsageBar used={s.onu_count} capacity={s.capacity} />
            </p>
            {/* Baris ke-4 (di luar maks 3 baris DESIGN §12.10): Induk +
              Koordinat tidak punya halaman detail baca-saja di halaman ini
              (drawer edit hanya untuk manager), jadi kartu adalah satu-satunya
              jalan bagi peran baca-saja untuk mencapai kedua data itu.
              Baris hanya tampil bila salah satunya terisi: "Induk — · —"
              berulang di semua kartu hanya menambah keramaian. */}
            {(s.parent_name || (s.latitude != null && s.longitude != null)) && (
              <p className="mt-1.5 font-mono-num text-xs break-words text-muted"
                 title={[s.parent_name ? `Induk ${s.parent_name}` : null,
                   coordText(s.latitude, s.longitude),
                 ].filter(Boolean).join(" · ")}>
                {[s.parent_name ? `Induk ${s.parent_name}` : null,
                  coordText(s.latitude, s.longitude),
                ].filter(Boolean).join(" · ")}
              </p>
            )}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" aria-label={`Ubah ${s.name}`} onClick={() => onEdit(s)}>Ubah</Button>
                <Button size="sm" variant="danger" className="w-full" blocked={s.onu_count > 0}
                        title={s.onu_count > 0 ? `Dipakai ${nf.format(s.onu_count)} ONU, tidak bisa dihapus` : undefined}
                        aria-label={s.onu_count > 0 ? `Hapus ${s.name} (dipakai ${nf.format(s.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${s.name}`}
                        onClick={() => onDelete(s)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(s: Splitter) => (
          <tr key={s.id}>
            <td>
              <span className="block font-semibold break-words">{s.name}</span>
              {s.insertion_loss_db != null && (
                <span className="block font-mono-num text-xs text-muted">redaman {fmt1(s.insertion_loss_db)} dB</span>
              )}
            </td>
            <td className="hidden font-mono-num break-all xl:table-cell">{orDash(s.code)}</td>
            <td>{s.type.toUpperCase()}</td>
            <td className="hidden break-words xl:table-cell">{orDash(s.parent_name)}</td>
            <td className="hidden font-mono-num text-right lg:table-cell">
              {orDash(coordText(s.latitude, s.longitude))}
            </td>
            <td>
              <UsageBar used={s.onu_count} capacity={s.capacity} alignEnd />
            </td>
            <td className="break-words">{orDash(s.zone_name)}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" aria-label={`Ubah ${s.name}`} onClick={() => onEdit(s)}>Ubah</Button>
                  <Button size="sm" variant="dangerQuiet" blocked={s.onu_count > 0}
                          title={s.onu_count > 0 ? `Dipakai ${nf.format(s.onu_count)} ONU, tidak bisa dihapus` : undefined}
                          aria-label={s.onu_count > 0 ? `Hapus ${s.name} (dipakai ${nf.format(s.onu_count)} ONU, tidak bisa dihapus)` : `Hapus ${s.name}`}
                          onClick={() => onDelete(s)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="splitter">
          <Pagination page={safePage} pages={pages} onPage={setPage} label="Paginasi daftar splitter" />
        </PageFooter>
      )}
    </>
  );
}
