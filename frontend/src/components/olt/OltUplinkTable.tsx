import { MobileCard, TableCard } from "../crud";
import { Button } from "../ui/button";
import type { OltInterface } from "../../lib/api";

/** Bentuk query yang dipakai TableCard (dipakai ulang dari hasil useQuery). */
export type UplinkQuery = {
  isPending: boolean; isError: boolean; error: Error | null;
  data?: OltInterface[]; refetch: () => void;
};

/** Chip status tautan uplink: port hidup "Aktif", mati "Down" (prototipe
 *  putaran 12; label Online/Offline milik status ONU tidak dipakai di sini). */
function LinkChip({ up }: { up: boolean }) {
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium ${
      up ? "border-up/20 bg-up/10 text-up" : "border-down/20 bg-down/10 text-down"
    }`}>
      <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${up ? "bg-up" : "bg-down"}`} />
      {up ? "Aktif" : "Down"}
    </span>
  );
}

/** Tabel port uplink (tab Interfaces Detail OLT). Dibaca live dari OLT,
 *  jadi query-nya dilempar dari tab, bukan dibuat di sini. */
export function OltUplinkTable({ query, onEdit }: {
  query: UplinkQuery; onEdit: (p: OltInterface) => void;
}) {
  return (
    <TableCard
      query={query}
      /* Media dan Admin dilebur ke subteks sel Port, Duplex ke Speed
         (prototipe putaran 12): kolom Aksi muat utuh, lebar kolom tetap. */
      columns={[
        { label: "Port", className: "w-[16%]" },
        { label: "Deskripsi", className: "w-[20%]" },
        { label: "PVID", className: "w-[8%] text-right" },
        { label: "Mode dan VLAN", className: "w-[16%]" },
        { label: "MTU", className: "w-[8%] text-right" },
        { label: "Auto nego", className: "w-[10%]" },
        { label: "Speed", className: "w-[10%] text-right" },
        { label: "Link", className: "w-[10%]" },
        { label: "Aksi", className: "w-[8%] text-right" },
      ]}
      card={(p) => (
        <MobileCard key={p.name}>
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono-num font-medium">{p.name}</span>
            <LinkChip up={p.link === "up"} />
          </div>
          {p.link !== "up" ? (
            <p className="mt-2 text-sm text-muted">Port down, belum ada tautan. Kecepatan dan duplex tidak terbaca.</p>
          ) : (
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
          )}
          <Button size="sm" variant="quiet" className="mt-2" onClick={() => onEdit(p)}>Edit</Button>
        </MobileCard>
      )}
      empty="Tidak ada port uplink terbaca di OLT ini."
      loadingText="Membaca port uplink dari OLT ..."
      row={(p) => (
        <tr key={p.name}>
          {/* Port + media + admin berpasangan: nama port mono-num semibold
              di atas, media dan admin mono-num muted di bawah. */}
          <td>
            <span className="block font-mono-num text-sm font-semibold">{p.name}</span>
            <span className="block font-mono-num text-xs text-muted">
              {p.media ?? "—"}{p.admin_status ? ` · Admin ${p.admin_status}` : ""}
            </span>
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
          <td><LinkChip up={p.link === "up"} /></td>
          <td className="text-right">
            <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Edit</Button>
          </td>
        </tr>
      )}
    />
  );
}
