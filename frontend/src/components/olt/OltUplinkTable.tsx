import { PlugsConnected } from "@phosphor-icons/react";
import type { ReactNode } from "react";
import { MobileCard, TableCard, cardActions, orDash } from "../crud";
import { Button } from "../ui/button";
import { TonePill } from "../ui/StatusBadge";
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
  if (link === "up") return <TonePill tone="up">Aktif</TonePill>;
  if (link === "down") return <TonePill tone="down">Tidak aktif</TonePill>;
  return <TonePill tone="idle">Belum diketahui</TonePill>;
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
/** Negosiasi otomatis sebagai kapsul yang sama bahasanya dengan Link. */
function NegoCell({ v }: { v: string | null }) {
  const label = negoLabel(v);
  if (label === "Aktif") return <TonePill tone="up">Aktif</TonePill>;
  if (label === "Nonaktif") return <TonePill tone="idle">Nonaktif</TonePill>;
  return <>{label}</>;
}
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
      caption="Daftar port uplink"
      query={query}
      /* Media dan Admin dilebur ke subteks sel Port, Duplex ke Speed
         (prototipe putaran 12): kolom Aksi muat utuh, lebar kolom tetap. */
      columns={[
        { label: "Port", className: "w-[16%]" },
        { label: "Deskripsi", className: "w-[11%]" },
        { label: "PVID", className: "w-[8%] text-right" },
        { label: "Mode dan VLAN", className: "w-[13%]" },
        { label: "MTU", className: "w-[8%] text-right" },
        { label: "Negosiasi otomatis", className: "w-[12%]" },
        { label: "Kecepatan", className: "w-[12%] text-right" },
        { label: "Link", className: "w-[10%]" },
        /* Aksi 10%: tombol Ubah butuh sekitar 60px; 7% lama meluber
           ke kolom Link pada lebar lg. */
        { label: "Aksi", className: "w-[10%] text-right" },
      ]}
      card={(p) => {
        /* Baris bernilai kosong dilewati seluruhnya (bukan hanya
           Deskripsi dan Mode): enam baris strip berulang di semua
           kartu hanya menambah keramaian (pola kartu splitter).
           Port tidak aktif tetap menampilkan data konfigurasinya
           yang terbaca seperti tabel desktop. Bila tidak ada satu
           pun yang terbaca, satu kalimat jujur menggantikannya. */
        const rows: [string, ReactNode][] = [
          ...(p.media !== null ? [["Media", mediaLabel(p.media)] as [string, ReactNode]] : []),
          ...(p.pvid !== null ? [["PVID", <span className="font-mono-num">{p.pvid}</span>] as [string, ReactNode]] : []),
          ...(p.speed !== null ? [["Kecepatan", <span className="font-mono-num">{speedLabel(p.speed)}</span>] as [string, ReactNode]] : []),
          ...(p.duplex !== null ? [["Dupleks", duplexLabel(p.duplex)] as [string, ReactNode]] : []),
          ...(p.admin_status !== null ? [["Admin", adminLabel(p.admin_status)] as [string, ReactNode]] : []),
          ...(p.auto_nego !== null ? [["Negosiasi otomatis", negoLabel(p.auto_nego)] as [string, ReactNode]] : []),
          ...(p.description ? [["Deskripsi", p.description] as [string, ReactNode]] : []),
          ...(p.mode ? [["Mode", `${modeLabel(p.mode)}${p.tagged_vlans ? ` · VLAN bertag ${p.tagged_vlans}` : ""}`] as [string, ReactNode]] : []),
        ];
        return (
          <MobileCard key={p.name}>
            <div className="flex items-center justify-between gap-2">
              <span className="font-mono-num font-medium">{p.name}</span>
              <LinkChip link={p.link} />
            </div>
            {rows.length > 0 ? (
              <div className="mt-2 grid grid-cols-2 gap-x-4 gap-y-3 text-xs">
                {rows.map(([label, value]) => (
                  /* min-w-0 + break-words: nilai token panjang tanpa
                     spasi (deskripsi, daftar VLAN bertag) patah di tepi
                     sel grid, bukan meluber keluar kartu. */
                  <p key={label} className="min-w-0 break-words"><span className="text-muted">{label}</span><br />{value}</p>
                ))}
              </div>
            ) : (
              <p className="mt-2 text-xs text-muted">Data port belum terbaca dari OLT.</p>
            )}
            {p.link === "down" && (
              <p className="mt-2 text-xs text-muted">Belum ada tautan pada port ini.</p>
            )}
            <div className={cardActions}>
              <Button size="sm" variant="secondary" className="col-span-2 w-full" aria-label={`Ubah port uplink ${p.name}`} onClick={() => onEdit(p)}>Ubah</Button>
            </div>
          </MobileCard>
        );
      }}
      empty="Tidak ada port uplink terbaca di OLT ini."
      emptyIcon={<PlugsConnected size={22} aria-hidden />}
      loadingText="Membaca port uplink dari OLT…"
      row={(p) => (
        <tr key={p.name}>
          {/* Port + media + admin berpasangan: nama port mono-num semibold
              di atas, media dan admin mono-num muted di bawah. */}
          <td>
            <span className="block font-mono-num text-sm font-semibold">{p.name}</span>
            <span className="block truncate text-xs text-muted"
                  title={`${mediaLabel(p.media)}${p.admin_status ? ` · ${adminLabel(p.admin_status)}` : ""}`}>
              {mediaLabel(p.media)}{p.admin_status ? ` · ${adminLabel(p.admin_status)}` : ""}
            </span>
          </td>
          <td><span className="block max-w-56 truncate" title={p.description ?? undefined}>{orDash(p.description)}</span></td>
          <td className="font-mono-num text-right">{orDash(p.pvid)}</td>
          <td>
            <span className="block">{modeLabel(p.mode)}</span>
            {p.tagged_vlans && (
              <span className="block font-mono-num text-xs break-words text-muted">{`VLAN bertag ${p.tagged_vlans}`}</span>
            )}
          </td>
          <td className="font-mono-num text-right">{orDash(p.mtu)}</td>
          <td><NegoCell v={p.auto_nego} /></td>
          {/* Kecepatan + duplex berpasangan: kecepatan mono di atas,
              duplex muted di bawah. */}
          <td className="text-right">
            <span className="block font-mono-num">{speedLabel(p.speed)}</span>
            <span className="block text-xs text-muted">{duplexLabel(p.duplex)}</span>
          </td>
          <td><LinkChip link={p.link} /></td>
          <td className="text-right">
            <Button size="sm" variant="quiet" aria-label={`Ubah port uplink ${p.name}`} onClick={() => onEdit(p)}>Ubah</Button>
          </td>
        </tr>
      )}
    />
  );
}
