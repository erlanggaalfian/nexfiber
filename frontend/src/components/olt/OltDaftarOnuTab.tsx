import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { MobileCard, TableCard } from "../crud";
import { statusAccent } from "../data";
import { OpticalBadge } from "../ui/OpticalBadge";
import { StatusBadge } from "../ui/StatusBadge";
import { Pagination } from "../ui/Pagination";
import { api, qs, type OnuRow, type Page } from "../../lib/api";
import { TabHead } from "./TabHead";

/** Tab Daftar ONU Detail OLT: tabel ringkas ONU di OLT ini, dipaginasi. */
export function OltDaftarOnuTab({ oltId }: { oltId: number }) {
  // Sebelumnya size=200 tanpa page dan tanpa label total: OLT dengan >200 ONU
  // diam-diam terpotong. Sekarang paginasi penuh (page/total dari endpoint)
  // dengan ukuran 50 per halaman — halaman lain tetap bisa dibuka.
  const [page, setPage] = useState(1);
  const q = useQuery({
    queryKey: ["onus", { olt_id: oltId, page }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId, page, size: 50 })}`),
  });
  const rows = { ...q, data: q.data?.items };
  const total = q.data?.total ?? 0;
  const size = q.data?.size ?? 50;
  const pages = total === 0 ? 1 : Math.ceil(total / size);
  const from = total === 0 ? 0 : (page - 1) * size + 1;
  const to = Math.min(page * size, total);
  return (
    <>
      <TabHead title="Daftar ONU" action={
        <Link to={`/configured?olt_id=${oltId}`} className="text-sm text-fiber hover:underline">
          Buka di Configured
        </Link>
      } />
      <TableCard
        query={rows}
        /* "Serial" dilebur ke kolom Pelanggan (Tahap 3): nama di atas, SN
           mono-num di bawah dalam sel yang sama. */
        columns={["Pelanggan", "PON", "Status", "Rx"]}
        card={(o) => {
          /* Desain ulang kartu 2026-12-01, pola sama dengan kartu
             Configured: aksen tepi status, nama 15px, status kiri / Rx
             kanan, sebab hanya bila ONU tidak online dan bukan nama
             statusnya sendiri, meta satu baris terpotong rapi. */
          const showReason = o.status !== "online" && o.last_down_reason && o.last_down_reason !== o.status;
          return (
            <MobileCard key={o.id} className={statusAccent(o.status)}>
              <Link to={`/onu/${o.id}`} className="line-clamp-2 block text-[15px] font-semibold leading-snug text-fiber hover:underline">
                {o.customer_name ?? o.name ?? "—"}
              </Link>
              <div className="mt-2 flex items-center justify-between gap-2">
                <StatusBadge status={o.status} withLabel />
                <OpticalBadge dbm={o.rx_power_dbm} />
              </div>
              {showReason && (
                <p className="mt-1.5 truncate text-xs text-muted">Sebab: <span className="font-mono-num">{o.last_down_reason}</span></p>
              )}
              <p className="mt-2 truncate font-mono-num text-xs text-muted">
                {o.serial_number} · {o.slot}/{o.port}:{o.onu_index ?? "—"}
              </p>
            </MobileCard>
          );
        }}
        empty="Belum ada ONU terdaftar di OLT ini."
        emptyAction={(
          <Link to={`/configured?olt_id=${oltId}`} className="text-fiber hover:underline">
            Buka di Configured
          </Link>
        )}
        loadingText="Memuat ONU ..."
        row={(o) => (
          <tr key={o.id}>
            {/* Identitas berpasangan (dokumen §5.3, Tahap 3): nama pelanggan
                semibold (tautan ke detail, sama seperti kartu mobile) di
                atas, SN mono-num muted di bawah. */}
            <td>
              <Link to={`/onu/${o.id}`} className="block max-w-56 truncate text-sm font-semibold text-fiber hover:underline">
                {o.customer_name ?? o.name ?? "—"}
              </Link>
              <span className="block font-mono-num text-xs text-muted">{o.serial_number}</span>
            </td>
            <td className="font-mono-num">{o.slot}/{o.port}:{o.onu_index ?? "—"}</td>
            <td><StatusBadge status={o.status} reason={o.last_down_reason} withLabel /></td>
            <td><OpticalBadge dbm={o.rx_power_dbm} /></td>
          </tr>
        )}
      />
      <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs text-muted">
          Menampilkan {from}–{to} dari {total} ONU
          {total > 200 ? " — daftar ini dipaginasi, halaman lain bisa dibuka." : ""}
        </p>
        <Pagination page={page} pages={pages} onPage={(p) => setPage(p)} />
      </div>
    </>
  );
}
