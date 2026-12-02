/** Tab Zone: filter + tabel daftar zone (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar), Koordinat disembunyikan di bawah lg (pola DESIGN §9),
 *  dan kartu mobile memuat koordinat sebagai baris ke-3. */
import { MagnifyingGlass } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { MobileCard, TableCard, filterInput } from "../../crud";
import { Button } from "../../ui/button";
import type { Zone } from "../../../lib/api";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function ZoneTab({ query, q, onQChange, isManager, emptyAction, addAction, onEdit, onDelete }: {
  query: TableQuery<Zone[]>;
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (zn: Zone) => void;
  onDelete: (zn: Zone) => void;
}) {
  return (
    <>
      <FilterBar addAction={addAction}>
        <span className="relative w-60 max-lg:w-auto max-lg:flex-1">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
                 placeholder="Cari zona" aria-label="Cari zona" className={`${filterInput} w-full pl-9`} />
        </span>
      </FilterBar>
      <TableCard
        query={query}
        loadingText="Memuat zona ..."
        empty="Belum ada zona."
        emptyAction={emptyAction}
        columns={[
          { label: "Nama", className: "w-[22%]" }, { label: "ID eksternal", className: "w-[18%]" },
          { label: "Splitter", className: "w-[12%] text-right" }, { label: "ONU", className: "w-[12%] text-right" },
          { label: "Koordinat", className: "hidden w-[18%] text-right lg:table-cell" },
          { label: "Aksi", className: "w-[14%] text-right" },
        ]}
        card={(zn: Zone) => (
          <MobileCard key={zn.id}>
            <p className="truncate font-medium">{zn.name}</p>
            <p className="mt-1 truncate font-mono-num text-xs text-muted">
              {zn.external_id ?? "—"} · Splitter {zn.splitter_count} · ONU {zn.onu_count}
            </p>
            <p className="mt-0.5 truncate font-mono-num text-xs text-muted">
              {zn.latitude != null && zn.longitude != null ? `${zn.latitude}, ${zn.longitude}` : "—"}
            </p>
            {isManager && (
              <div className="mt-3 flex flex-wrap gap-2">
                <Button size="sm" variant="quiet" onClick={() => onEdit(zn)}>Ubah</Button>
                <Button size="sm" variant="danger" onClick={() => onDelete(zn)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(zn: Zone) => (
          <tr key={zn.id}>
            <td className="font-semibold">{zn.name}</td>
            <td className="font-mono-num">{zn.external_id ?? "—"}</td>
            <td className="font-mono-num text-right">{zn.splitter_count}</td>
            <td className="font-mono-num text-right">{zn.onu_count}</td>
            <td className="hidden font-mono-num text-right lg:table-cell">
              {zn.latitude != null && zn.longitude != null ? `${zn.latitude}, ${zn.longitude}` : "—"}
            </td>
            <td className="text-right">
              {isManager ? (
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="quiet" onClick={() => onEdit(zn)}>Ubah</Button>
                  <Button size="sm" variant="danger" onClick={() => onDelete(zn)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
    </>
  );
}
