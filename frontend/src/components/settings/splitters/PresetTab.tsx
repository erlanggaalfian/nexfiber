/** Tab Preset: filter + tabel daftar preset ONU (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C — tanpa perubahan perilaku/tampilan). */
import type { ReactNode } from "react";
import { MobileCard, TableCard, filterInput } from "../../crud";
import { Button } from "../../ui/button";
import type { OnuPreset, OnuType } from "../../../lib/api";
import type { TableQuery } from "./types";

export function PresetTab({ query, onuTypes, q, onQChange, isManager, emptyAction,
  onEdit, onDelete }: {
  query: TableQuery<OnuPreset[]>;
  onuTypes: OnuType[];
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  onEdit: (p: OnuPreset) => void;
  onDelete: (p: OnuPreset) => void;
}) {
  return (
    <>
      <div className="mb-3 flex flex-wrap gap-2">
        <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
               placeholder="Cari preset" aria-label="Cari preset" className={`${filterInput} w-60`} />
      </div>
      <TableCard
        query={query}
        loadingText="Memuat preset ..."
        empty="Belum ada preset."
        emptyAction={emptyAction}
        columns={["Nama", "Tipe ONU", { label: "VLAN", className: "text-right" }, "Download", "Upload", "Mode", { label: "Aksi", className: "text-right" }]}
        card={(p) => (
          <MobileCard key={p.id}>
            <p className="truncate font-medium">{p.name}</p>
            <p className="truncate text-xs text-muted">
              {onuTypes.find((t) => t.id === p.onu_type_id)?.name ?? p.onu_type_id}
              {p.vlan != null ? ` · VLAN ${p.vlan}` : ""}
            </p>
            <p className="truncate text-xs text-muted">
              {p.download_profile ?? "—"} / {p.upload_profile ?? "—"} · {p.onu_mode}/{p.wan_mode}
            </p>
            {isManager && (
              <div className="mt-1 flex flex-wrap gap-2">
                <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Edit</Button>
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
            <td>{p.onu_mode}/{p.wan_mode}</td>
            <td className="text-right">
              {isManager ? (
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Edit</Button>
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
