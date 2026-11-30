/** Tab Splitter: filter + tabel daftar splitter (dipindah utuh dari
 *  pages/settings/Splitters.tsx, Tahap 2C — tanpa perubahan perilaku/tampilan). */
import type { ReactNode } from "react";
import { MobileCard, TableCard, UsageBar, filterInput } from "../../crud";
import { Button } from "../../ui/button";
import type { Splitter, Zone } from "../../../lib/api";
import type { TableQuery } from "./types";

export function SplitterTab({ query, zones, q, onQChange, zoneId, onZoneIdChange,
  isManager, emptyAction, onEdit, onDelete }: {
  query: TableQuery<Splitter[]>;
  zones: Zone[];
  q: string; onQChange: (v: string) => void;
  zoneId: string; onZoneIdChange: (v: string) => void;
  isManager: boolean;
  emptyAction?: ReactNode;
  onEdit: (s: Splitter) => void;
  onDelete: (s: Splitter) => void;
}) {
  return (
    <>
      <div className="mb-3 flex flex-wrap gap-2">
        <input type="search" value={q} onChange={(e) => onQChange(e.target.value)}
               placeholder="Cari splitter" aria-label="Cari splitter" className={`${filterInput} w-60`} />
        <select value={zoneId} onChange={(e) => onZoneIdChange(e.target.value)}
                aria-label="Filter zone" className={filterInput}>
          <option value="">Semua zone</option>
          {zones.map((zn) => <option key={zn.id} value={zn.id}>{zn.name}</option>)}
        </select>
      </div>
      <TableCard
        query={query}
        loadingText="Memuat splitter ..."
        empty="Belum ada splitter."
        emptyAction={emptyAction}
        columns={["Nama", "External ID", "Tipe", "Induk", { label: "Koordinat", className: "text-right" }, "Penggunaan", "Zone", { label: "Aksi", className: "text-right" }]}
        card={(s: Splitter) => (
          <MobileCard key={s.id}>
            <p className="truncate font-medium">{s.name}</p>
            <p className="truncate font-mono-num text-xs text-muted">
              {s.code ?? "—"} · {s.type.toUpperCase()} · {s.zone_name ?? "—"}
            </p>
            <p className="text-xs text-muted">
              <UsageBar used={s.onu_count} capacity={s.capacity} />
              {s.capacity === null && <span className="ml-2 text-xs text-down">Kapasitas belum diisi</span>}
            </p>
            {isManager && (
              <div className="mt-1 flex flex-wrap gap-2">
                <Button size="sm" variant="quiet" onClick={() => onEdit(s)}>Edit</Button>
                <Button size="sm" variant="danger" onClick={() => onDelete(s)}>Hapus</Button>
              </div>
            )}
          </MobileCard>
        )}
        row={(s: Splitter) => (
          <tr key={s.id}>
            <td className="font-semibold">{s.name}</td>
            <td className="font-mono-num">{s.code ?? "—"}</td>
            <td>{s.type.toUpperCase()}</td>
            <td>{s.parent_name ?? "—"}</td>
            <td className="font-mono-num text-right">
              {s.latitude != null && s.longitude != null ? `${s.latitude}, ${s.longitude}` : "—"}
            </td>
            <td>
              <UsageBar used={s.onu_count} capacity={s.capacity} />
              {s.capacity === null && (
                <span className="ml-2 text-xs text-down">Kapasitas belum diisi</span>
              )}
            </td>
            <td>{s.zone_name ?? "—"}</td>
            <td className="text-right">
              {isManager ? (
                <div className="flex justify-end gap-2">
                  <Button size="sm" variant="quiet" onClick={() => onEdit(s)}>Edit</Button>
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
