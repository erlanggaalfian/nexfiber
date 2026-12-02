/** Tab Splitter: filter + tabel daftar splitter (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), kolom sekunder disembunyikan di bawah breakpoint
 *  (pola DESIGN §9 / Configured), dan kartu mobile memuat semua data. */
import { MagnifyingGlass } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { MobileCard, TableCard, UsageBar, filterInput } from "../../crud";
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
  return (
    <>
      <FilterBar addAction={addAction}>
        <span className="relative w-60 max-lg:w-auto max-lg:flex-1">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
                 placeholder="Cari splitter" aria-label="Cari splitter" className={`${filterInput} w-full pl-9`} />
        </span>
        <select value={zoneId} onChange={(e) => onZoneIdChange(e.target.value)}
                aria-label="Filter zona" className={`${filterInput} max-lg:order-3 max-lg:w-full`}>
          <option value="">Semua zona</option>
          {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
        </select>
      </FilterBar>
      <TableCard
        query={query}
        loadingText="Memuat splitter ..."
        empty="Belum ada splitter."
        emptyAction={emptyAction}
        columns={[
          { label: "Nama", className: "w-[18%]" },
          { label: "ID eksternal", className: "hidden w-[14%] xl:table-cell" },
          { label: "Tipe", className: "w-[10%]" },
          { label: "Induk", className: "hidden w-[14%] xl:table-cell" },
          { label: "Koordinat", className: "hidden w-[14%] text-right lg:table-cell" },
          { label: "Penggunaan", className: "w-[18%]" }, { label: "Zona", className: "w-[12%]" },
          { label: "Aksi", className: "w-[12%] text-right" },
        ]}
        card={(s: Splitter) => (
          <MobileCard key={s.id}>
            <p className="truncate font-medium">{s.name}</p>
            <p className="mt-1 truncate font-mono-num text-xs text-muted">
              {s.code ?? "—"} · {s.type.toUpperCase()} · {s.zone_name ?? "—"}
            </p>
            <p className="mt-1 text-xs text-muted">
              <UsageBar used={s.onu_count} capacity={s.capacity} />
              {s.capacity === null && <span className="ml-2 text-[11px] text-warn">Kapasitas belum diisi</span>}
            </p>
            {/* Baris ke-4 (di luar maks 3 baris DESIGN §12.10): Induk +
              Koordinat tidak punya halaman detail baca-saja di halaman ini
              (drawer edit hanya untuk manager), jadi kartu adalah satu-satunya
              jalan bagi peran baca-saja untuk mencapai kedua data itu. */}
            <p className="truncate font-mono-num text-xs text-muted">
              Induk {s.parent_name ?? "—"} · {s.latitude != null && s.longitude != null ? `${s.latitude}, ${s.longitude}` : "—"}
            </p>
            {isManager && (
              <div className="mt-3 flex flex-wrap gap-2">
                <Button size="sm" variant="quiet" onClick={() => onEdit(s)}>Ubah</Button>
                <Button size="sm" variant="danger" onClick={() => onDelete(s)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(s: Splitter) => (
          <tr key={s.id}>
            <td className="font-semibold">{s.name}</td>
            <td className="hidden font-mono-num xl:table-cell">{s.code ?? "—"}</td>
            <td>{s.type.toUpperCase()}</td>
            <td className="hidden xl:table-cell">{s.parent_name ?? "—"}</td>
            <td className="hidden font-mono-num text-right lg:table-cell">
              {s.latitude != null && s.longitude != null ? `${s.latitude}, ${s.longitude}` : "—"}
            </td>
            <td>
              <UsageBar used={s.onu_count} capacity={s.capacity} />
              {s.capacity === null && (
                <span className="mt-0.5 block text-[11px] text-warn">Kapasitas belum diisi</span>
              )}
            </td>
            <td>{s.zone_name ?? "—"}</td>
            <td className="text-right">
              {isManager ? (
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="quiet" onClick={() => onEdit(s)}>Ubah</Button>
                  <Button size="sm" variant="danger" onClick={() => onDelete(s)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
    </>
  );
}
