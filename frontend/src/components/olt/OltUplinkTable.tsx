import { PlugsConnected } from "@phosphor-icons/react";
import { MobileCard, TableCard } from "../crud";
import { Button } from "../ui/button";
import type { OltInterface } from "../../lib/api";

/** Bentuk query yang dipakai TableCard (dipakai ulang dari hasil useQuery). */
export type UplinkQuery = {
  isPending: boolean; isError: boolean; error: Error | null;
  data?: OltInterface[]; refetch: () => void;
};

/** Chip status tautan uplink tiga keadaan jujur (pola port PON): "up"
 *  Aktif, "down" Tidak aktif, nilai lain/kosong Belum diketahui. Token
 *  perangkat di luar up/down tidak boleh tampil sebagai port mati. */
function LinkChip({ link }: { link: string | null }) {
  const state = link === "up" ? "up" : link === "down" ? "down" : "unknown";
  const cls = state === "up"
    ? "border-up/20 bg-up/10 text-up"
    : state === "down"
      ? "border-down/20 bg-down/10 text-down"
      : "border-subtle bg-sunken text-muted";
  const dot = state === "up" ? "bg-up" : state === "down" ? "bg-down" : "bg-faint";
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium ${cls}`}>
      <span aria-hidden className={`h-1.5 w-1.5 rounded-full ${dot}`} />
      {state === "up" ? "Aktif" : state === "down" ? "Tidak aktif" : "Belum diketahui"}
    </span>
  );
}

/** Label Indonesia nilai mentah perangkat (media/admin/duplex/nego):
 *  teks perangkat seperti "Admin activate" tidak tampil apa adanya. */
const mediaLabel = (v: string | null) =>
  v === null ? "—" : v.toLowerCase().includes("optic") ? "Optik" : v.toLowerCase().includes("electric") ? "Elektrik" : v;
const adminLabel = (v: string | null) => {
  if (v === null) return "—";
  const s = v.toLowerCase();
  if (s.includes("deactivate") || s.includes("disable")) return "admin nonaktif";
  if (s.includes("activate") || s.includes("enable")) return "admin aktif";
  return v;
};
const duplexLabel = (v: string | null) =>
  v === null ? "—" : v.toLowerCase().includes("full") ? "dupleks penuh" : v.toLowerCase().includes("half") ? "dupleks setengah" : v.toLowerCase().includes("auto") ? "dupleks otomatis" : v;
const negoLabel = (v: string | null) =>
  v === null ? "—" : v.toLowerCase().includes("enable") ? "Aktif" : v.toLowerCase().includes("disable") ? "Nonaktif" : v;
const modeLabel = (v: string | null) => {
  if (v === null) return "—";
  const s = v.toLowerCase();
  if (s.includes("trunk")) return "Trunk";
  if (s.includes("hybrid")) return "Hybrid";
  if (s.includes("access")) return "Akses";
  return v;
};
const speedLabel = (v: string | null) =>
  v === null ? "—" : /^\d+$/.test(v) ? `${v} Mbps` : v.toLowerCase().includes("auto") ? "Otomatis" : v;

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
        { label: "Deskripsi", className: "w-[13%]" },
        { label: "PVID", className: "w-[8%] text-right" },
        { label: "Mode dan VLAN", className: "w-[13%]" },
        { label: "MTU", className: "w-[8%] text-right" },
        { label: "Negosiasi otomatis", className: "w-[13%]" },
        { label: "Kecepatan", className: "w-[12%] text-right" },
        { label: "Link", className: "w-[10%]" },
        { label: "Aksi", className: "w-[7%] text-right" },
      ]}
      card={(p) => (
        <MobileCard key={p.name}>
          <div className="flex items-center justify-between gap-2">
            <span className="font-mono-num font-medium">{p.name}</span>
            <LinkChip link={p.link} />
          </div>
          {/* Port tidak aktif tetap menampilkan data konfigurasinya
              (deskripsi, PVID, mode) seperti tabel desktop; hanya
              kecepatan dan dupleks yang memang tidak terbaca. */}
          <div className="mt-1 grid grid-cols-2 gap-2 text-xs">
            <p><span className="text-muted">Media</span><br />{mediaLabel(p.media)}</p>
            <p><span className="text-muted">PVID</span><br /><span className="font-mono-num">{p.pvid ?? "—"}</span></p>
            <p><span className="text-muted">Kecepatan</span><br /><span className="font-mono-num">{speedLabel(p.speed)}</span></p>
            <p><span className="text-muted">Dupleks</span><br />{duplexLabel(p.duplex)}</p>
            <p><span className="text-muted">Admin</span><br />{adminLabel(p.admin_status)}</p>
            <p><span className="text-muted">Negosiasi otomatis</span><br />{negoLabel(p.auto_nego)}</p>
            {/* Deskripsi dan Mode kosong dilewati: baris strip berulang di
                semua kartu hanya menambah keramaian (pola kartu splitter). */}
            {p.description && <p><span className="text-muted">Deskripsi</span><br />{p.description}</p>}
            {p.mode && <p><span className="text-muted">Mode</span><br />{modeLabel(p.mode)}{p.tagged_vlans ? ` · tag ${p.tagged_vlans}` : ""}</p>}
          </div>
          {p.link === "down" && (
            <p className="mt-2 text-xs text-muted">Belum ada tautan pada port ini.</p>
          )}
          <Button size="sm" variant="quiet" className="mt-2" onClick={() => onEdit(p)}>Ubah</Button>
        </MobileCard>
      )}
      empty="Tidak ada port uplink terbaca di OLT ini."
      emptyIcon={<PlugsConnected size={22} aria-hidden />}
      loadingText="Membaca port uplink dari OLT…"
      row={(p) => (
        <tr key={p.name}>
          {/* Port + media + admin berpasangan: nama port mono-num semibold
              di atas, media dan admin mono-num muted di bawah. */}
          <td>
            <span className="block font-mono-num text-sm font-semibold">{p.name}</span>
            <span className="block truncate text-xs text-muted">
              {mediaLabel(p.media)}{p.admin_status ? ` · ${adminLabel(p.admin_status)}` : ""}
            </span>
          </td>
          <td className="max-w-56 truncate">{p.description ?? "—"}</td>
          <td className="font-mono-num text-right">{p.pvid ?? "—"}</td>
          <td>
            <span className="block">{modeLabel(p.mode)}</span>
            {p.tagged_vlans && (
              <span className="block font-mono-num text-xs text-muted">{`tag ${p.tagged_vlans}`}</span>
            )}
          </td>
          <td className="font-mono-num text-right">{p.mtu ?? "—"}</td>
          <td>{negoLabel(p.auto_nego)}</td>
          {/* Kecepatan + duplex berpasangan: kecepatan mono di atas,
              duplex muted di bawah. */}
          <td className="text-right">
            <span className="block font-mono-num">{speedLabel(p.speed)}</span>
            <span className="block text-xs text-muted">{duplexLabel(p.duplex)}</span>
          </td>
          <td><LinkChip link={p.link} /></td>
          <td className="text-right">
            <Button size="sm" variant="quiet" onClick={() => onEdit(p)}>Ubah</Button>
          </td>
        </tr>
      )}
    />
  );
}
