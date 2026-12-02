import { MobileCard, TableCard } from "../crud";
import { StatusBadge } from "../data";
import { Button } from "../ui/button";
import type { OltInterface } from "../../lib/api";

/** Bentuk query yang dipakai TableCard (dipakai ulang dari hasil useQuery). */
export type UplinkQuery = {
  isPending: boolean; isError: boolean; error: Error | null;
  data?: OltInterface[]; refetch: () => void;
};

/** Tabel port uplink (tab Interfaces Detail OLT). Dibaca live dari OLT,
 *  jadi query-nya dilempar dari tab, bukan dibuat di sini. */
export function OltUplinkTable({ query, onEdit }: {
  query: UplinkQuery; onEdit: (p: OltInterface) => void;
}) {
  return (
    <TableCard
      query={query}
      /* "Media" dilebur ke kolom Port dan "Duplex" ke kolom Speed (Tahap 3):
         pasangan vertikal dalam satu sel, tanpa menghilangkan data. */
      columns={["Port", "Deskripsi", { label: "PVID", className: "text-right" }, "Mode dan VLAN", { label: "MTU", className: "text-right" }, "Auto nego", { label: "Speed", className: "text-right" }, "Admin", "Link", { label: "Aksi", className: "text-right" }]}
      card={(p) => (
        <MobileCard key={p.name}>
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono-num font-medium">{p.name}</span>
            <StatusBadge status={p.link === "up" ? "online" : "offline"} withLabel />
          </div>
          <div className="mt-1 grid grid-cols-2 gap-2 text-xs">
            <p><span className="text-muted">Media</span><br /><span className="font-mono-num">{p.media ?? "—"}</span></p>
            <p><span className="text-muted">PVID</span><br /><span className="font-mono-num">{p.pvid ?? "—"}</span></p>
            <p><span className="text-muted">Speed</span><br /><span className="font-mono-num">{p.speed ?? "—"}</span></p>
            <p><span className="text-muted">Duplex</span><br /><span className="font-mono-num">{p.duplex ?? "—"}</span></p>
            <p><span className="text-muted">Admin</span><br />{p.admin_status ?? "—"}</p>
            <p><span className="text-muted">Auto nego</span><br />{p.auto_nego ?? "—"}</p>
            <p><span className="text-muted">Deskripsi</span><br />{p.description ?? "—"}</p>
            <p><span className="text-muted">Mode</span><br />{p.mode ?? "—"}{p.tagged_vlans ? ` · tag ${p.tagged_vlans}` : ""}</p>
          </div>
          <Button size="sm" variant="quiet" className="mt-2" onClick={() => onEdit(p)}>Edit</Button>
        </MobileCard>
      )}
      empty="Tidak ada port uplink terbaca di OLT ini."
      loadingText="Membaca port uplink dari OLT ..."
      row={(p) => (
        <tr key={p.name}>
          {/* Port + media berpasangan (dokumen §5.3, Tahap 3): nama port
              mono-num semibold di atas, media mono-num muted di bawah. */}
          <td>
            <span className="block font-mono-num text-sm font-semibold">{p.name}</span>
            <span className="block font-mono-num text-xs text-muted">{p.media ?? "—"}</span>
          </td>
          <td className="max-w-56 truncate">{p.description ?? "—"}</td>
          <td className="font-mono-num text-right">{p.pvid ?? "—"}</td>
          <td>
            <span className="block">{p.mode ?? "—"}</span>
            <span className="block font-mono-num text-xs text-muted">{p.tagged_vlans ? `tag ${p.tagged_vlans}` : ""}</span>
          </td>
          <td className="font-mono-num text-right">{p.mtu ?? "—"}</td>
          <td>{p.auto_nego ?? "—"}</td>
          {/* Speed + duplex berpasangan: kecepatan mono di atas, duplex
              mono muted di bawah. */}
          <td className="text-right">
            <span className="block font-mono-num">{p.speed ?? "—"}</span>
            <span className="block font-mono-num text-xs text-muted">{p.duplex ?? "—"}</span>
          </td>
          <td>{p.admin_status ?? "—"}</td>
          <td>
            <StatusBadge status={p.link === "up" ? "online" : "offline"} withLabel />
          </td>
          <td className="text-right">
            <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Edit</Button>
          </td>
        </tr>
      )}
    />
  );
}
