/** Tab Zone: filter + tabel daftar zone (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C — tanpa perubahan perilaku/tampilan). */
import type { ReactNode } from "react";
import { MobileCard, TableCard, filterInput } from "../../crud";
import { Button } from "../../ui/button";
import type { Zone } from "../../../lib/api";
import type { TableQuery } from "./types";

export function ZoneTab({ query, q, onQChange, isManager, emptyAction, onEdit, onDelete }: {
  query: TableQuery<Zone[]>;
  q: string; onQChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  onEdit: (zn: Zone) => void;
  onDelete: (zn: Zone) => void;
}) {
  return (
    <>
      <div className="mb-3 flex flex-wrap gap-2">
        <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
               placeholder="Cari zone" aria-label="Cari zone" className={`${filterInput} w-60`} />
      </div>
      <TableCard
        query={query}
        loadingText="Memuat zone ..."
        empty="Belum ada zone."
        emptyAction={emptyAction}
        columns={["Nama", "External ID", { label: "Splitter", className: "text-right" }, { label: "ONU", className: "text-right" }, { label: "Koordinat", className: "text-right" }, { label: "Aksi", className: "text-right" }]}
        card={(zn: Zone) => (
          <MobileCard key={zn.id}>
            <p className="truncate font-medium">{zn.name}</p>
            <p className="truncate font-mono-num text-xs text-muted">
              {zn.external_id ?? "—"} · Splitter {zn.splitter_count} · ONU {zn.onu_count}
            </p>
            {isManager && (
              <div className="mt-1 flex flex-wrap gap-2">
                <Button size="sm" variant="quiet" onClick={() => onEdit(zn)}>Edit</Button>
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
            <td className="font-mono-num text-right">
              {zn.latitude != null && zn.longitude != null ? `${zn.latitude}, ${zn.longitude}` : "—"}
            </td>
            <td className="text-right">
              {isManager ? (
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="quiet" onClick={() => onEdit(zn)}>Edit</Button>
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
