/** Tab Preset: filter + tabel daftar preset ONU (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C). Tahap 3D: baris filter sticky di
 *  mobile (FilterBar); kolom Mode disembunyikan di bawah lg (pola DESIGN §9).
 *  Download/Upload sengaja TIDAK disembunyikan: keduanya data penentu preset
 *  dan tabel sudah muat dari lg ke atas bila Mode disembunyikan; di bawah lg
 *  keduanya tetap ada di kartu mobile. */
import { MagnifyingGlass } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { MobileCard, TableCard, filterInput } from "../../crud";
import { Button } from "../../ui/button";
import type { OnuPreset, OnuType } from "../../../lib/api";
import { FilterBar } from "./FilterBar";
import type { TableQuery } from "./types";

export function PresetTab({ query, onuTypes, q, onQChange, isManager, emptyAction, addAction,
  onEdit, onDelete }: {
  query: TableQuery<OnuPreset[]>;
  onuTypes: OnuType[];
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  addAction?: ReactNode;
  onEdit: (p: OnuPreset) => void;
  onDelete: (p: OnuPreset) => void;
}) {
  return (
    <>
      <FilterBar addAction={addAction}>
        <span className="relative w-60 max-lg:w-auto max-lg:flex-1">
          <MagnifyingGlass size={16} aria-hidden className="pointer-events-none absolute top-1/2 left-3 -translate-y-1/2 text-faint" />
          <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
                 placeholder="Cari preset" aria-label="Cari preset" className={`${filterInput} w-full pl-9`} />
        </span>
      </FilterBar>
      <TableCard
        query={query}
        loadingText="Memuat preset ..."
        empty="Belum ada preset."
        emptyAction={emptyAction}
        columns={[
          { label: "Nama", className: "w-[20%]" }, { label: "Tipe ONU", className: "w-[18%]" },
          { label: "VLAN", className: "w-[10%] text-right" }, { label: "Download", className: "w-[14%]" },
          { label: "Upload", className: "w-[14%]" }, { label: "Mode", className: "hidden w-[12%] lg:table-cell" },
          { label: "Aksi", className: "w-[12%] text-right" },
        ]}
        card={(p) => (
          <MobileCard key={p.id}>
            <p className="truncate font-medium">{p.name}</p>
            <p className="mt-1 truncate text-xs text-muted">
              {onuTypes.find((t) => t.id === p.onu_type_id)?.name ?? p.onu_type_id}
              {p.vlan != null ? ` · VLAN ${p.vlan}` : ""}
            </p>
            <p className="mt-0.5 truncate text-xs text-muted">
              {p.download_profile ?? "—"} / {p.upload_profile ?? "—"} · {p.onu_mode}/{p.wan_mode}
            </p>
            {isManager && (
              <div className="mt-3 flex flex-wrap gap-2">
                <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Ubah</Button>
                <Button size="sm" variant="danger" onClick={() => onDelete(p)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(p) => (
          <tr key={p.id}>
            <td className="font-semibold">{p.name}</td>
            <td>{onuTypes.find((t) => t.id === p.onu_type_id)?.name ?? p.onu_type_id}</td>
            <td className="font-mono-num text-right">{p.vlan ?? "—"}</td>
            <td>{p.download_profile ?? "—"}</td>
            <td>{p.upload_profile ?? "—"}</td>
            <td className="hidden lg:table-cell">{p.onu_mode}/{p.wan_mode}</td>
            <td className="text-right">
              {isManager ? (
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Ubah</Button>
                  <Button size="sm" variant="danger" onClick={() => onDelete(p)}>Hapus</Button>
                </div>
              ) : "—"}
            </td>
          </tr>
        )}
      />
    </>
  );
}
