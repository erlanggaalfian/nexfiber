import { Broadcast } from "@phosphor-icons/react";
import { MobileCard, TableCard, UsageBar } from "../crud";
import { StatusBadge, fmtDateTime } from "../data";
import { SectionHead } from "../ui/KpiCard";
import type { PonPort } from "../../lib/api";

/** Tabel port PON (tab Monitoring Detail OLT). Data sudah ada di detail OLT,
 *  jadi query-nya objek statis — bukan panggilan API sendiri. */
export function OltPonTable({ ports }: { ports: PonPort[] }) {
  const query = {
    isPending: false, isError: false, error: null, data: ports, refetch: () => {},
  };
  return (
    /* Panel lama dihapus bingkainya: isinya HANYA tabel, dan kartu tabel
        baru dari TableCard akan menjadi bingkai ganda bila Panel dipertahankan.
        Judul dipertahankan polos; tombol Refresh pindah ke kepala tab. */
    <section className="entrance mb-3">
      <div className="mb-2">
        <SectionHead icon={<Broadcast size={16} />} title="Port PON" />
      </div>
      <TableCard
          query={query}
          columns={["PON", "Status", "ONU", "Sinkron terakhir"]}
          card={(p) => (
            <MobileCard key={p.id}>
              <div className="flex items-center justify-between gap-2">
                <span className="font-mono-num font-medium">{p.slot}/{p.port}</span>
                <StatusBadge status={p.oper_state === "up" ? "online" : "offline"} withLabel />
              </div>
              <p className="text-xs text-muted"><UsageBar used={p.onu_count} capacity={p.capacity} /></p>
              <p className="font-mono-num text-xs text-muted">{fmtDateTime(p.last_sync_at)}</p>
            </MobileCard>
          )}
          empty="Belum ada port PON tersinkron. Jalankan Refresh untuk memindai OLT."
          loadingText="Memuat port PON ..."
          row={(p) => (
            <tr key={p.id}>
              <td className="font-mono-num font-semibold">{p.slot}/{p.port}</td>
              <td><StatusBadge status={p.oper_state === "up" ? "online" : "offline"} withLabel /></td>
              <td><UsageBar used={p.onu_count} capacity={p.capacity} /></td>
              <td className="text-right font-mono-num text-muted">{fmtDateTime(p.last_sync_at)}</td>
            </tr>
          )}
      />
    </section>
  );
}
