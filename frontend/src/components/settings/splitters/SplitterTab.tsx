/** Tab Splitter: filter + tabel daftar splitter (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), kolom sekunder disembunyikan di bawah breakpoint
 *  (pola DESIGN §9 / Configured), dan kartu mobile memuat semua data. */
import { MagnifyingGlass, ShareNetwork } from "@phosphor-icons/react";
import { useEffect, useState, type ReactNode } from "react";
import { MobileCard, TableCard, UsageBar, cardActions, filterInput, rowActions } from "../../crud";
import { fmt1 } from "../../data";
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
        <span className="relative w-60 max-lg:w-auto max-lg:flex-1">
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
        query={{ ...query, data: pageRows }}
        loadingText="Memuat splitter…"
        empty={filtering ? "Tidak ada splitter yang cocok dengan pencarian." : "Belum ada splitter."}
        emptyIcon={filtering ? <MagnifyingGlass size={22} aria-hidden /> : <ShareNetwork size={22} aria-hidden />}
        emptyAction={filtering
          ? <Button size="sm" onClick={() => { onQChange(""); onZoneIdChange(""); }}>Hapus filter</Button>
          : emptyAction}
        columns={[
          { label: "Nama", className: "w-[21%]" },
          { label: "ID eksternal", className: "hidden w-[10%] xl:table-cell" },
          { label: "Tipe", className: "w-[7%]" },
          { label: "Induk", className: "hidden w-[7%] xl:table-cell" },
          /* Koordinat lima desimal butuh ruang lebih dari 7 persen
             supaya pasangan lintang/bujur tidak pecah tiga baris. */
          { label: "Koordinat", className: "hidden w-[11%] text-right lg:table-cell" },
          { label: "Penggunaan", className: "w-[15%]" }, { label: "Zona", className: "w-[11%]" },
          /* Aksi 18%: Ubah + Hapus sebaris butuh sekitar 155px; 11% lama
             membuat keduanya bertumpuk dan baris setinggi 110px. */
          { label: "Aksi", className: "w-[18%] text-right" },
        ]}
        card={(s: Splitter) => (
          <MobileCard key={s.id}>
            <p className="font-medium leading-snug break-words">{s.name}</p>
            <p className="mt-1 truncate font-mono-num text-xs text-muted"
               title={[s.code, s.type.toUpperCase(), s.zone_name,
                 s.insertion_loss_db != null ? `redaman ${fmt1(s.insertion_loss_db)} dB` : null,
               ].filter(Boolean).join(" · ")}>
              {[s.code, s.type.toUpperCase(), s.zone_name,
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
              <p className="truncate font-mono-num text-xs text-muted"
                 title={[s.parent_name ? `Induk ${s.parent_name}` : null,
                   s.latitude != null && s.longitude != null ? `${Number(s.latitude).toFixed(5)}, ${Number(s.longitude).toFixed(5)}` : null,
                 ].filter(Boolean).join(" · ")}>
                {[s.parent_name ? `Induk ${s.parent_name}` : null,
                  s.latitude != null && s.longitude != null ? `${Number(s.latitude).toFixed(5)}, ${Number(s.longitude).toFixed(5)}` : null,
                ].filter(Boolean).join(" · ")}
              </p>
            )}
            {isManager && (
              <div className={cardActions}>
                <Button size="sm" variant="secondary" className="w-full" onClick={() => onEdit(s)}>Ubah</Button>
                <Button size="sm" variant="danger" className={`w-full ${s.onu_count > 0 ? "opacity-50" : ""}`}
                        title={s.onu_count > 0 ? `Dipakai ${s.onu_count} ONU, tidak bisa dihapus` : undefined}
                        aria-label={s.onu_count > 0 ? `Hapus ${s.name} (dipakai ${s.onu_count} ONU, tidak bisa dihapus)` : undefined}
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
            <td className="hidden font-mono-num break-all xl:table-cell">{s.code ?? "—"}</td>
            <td>{s.type.toUpperCase()}</td>
            <td className="hidden break-words xl:table-cell">{s.parent_name ?? "—"}</td>
            <td className="hidden font-mono-num text-right lg:table-cell">
              {s.latitude != null && s.longitude != null ? `${Number(s.latitude).toFixed(5)}, ${Number(s.longitude).toFixed(5)}` : "—"}
            </td>
            <td>
              <UsageBar used={s.onu_count} capacity={s.capacity} />
            </td>
            <td className="break-words">{s.zone_name ?? "—"}</td>
            <td className="text-right">
              {isManager ? (
                <div className={rowActions}>
                  <Button size="sm" variant="quiet" onClick={() => onEdit(s)}>Ubah</Button>
                  <Button size="sm" variant="dangerQuiet" className={s.onu_count > 0 ? "opacity-50" : ""}
                          title={s.onu_count > 0 ? `Dipakai ${s.onu_count} ONU, tidak bisa dihapus` : undefined}
                          aria-label={s.onu_count > 0 ? `Hapus ${s.name} (dipakai ${s.onu_count} ONU, tidak bisa dihapus)` : undefined}
                          onClick={() => onDelete(s)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
      {pages > 1 && (
        <PageFooter from={(safePage - 1) * PAGE_SIZE + 1} to={(safePage - 1) * PAGE_SIZE + pageRows.length} total={all.length} unit="splitter">
          <Pagination page={safePage} pages={pages} onPage={setPage} />
        </PageFooter>
      )}
    </>
  );
}
