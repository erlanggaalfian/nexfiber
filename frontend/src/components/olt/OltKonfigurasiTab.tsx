import { Empty, Panel, fmtDateTime } from "../data";
import type { OltDetail as Detail } from "../../lib/api";
import { TabHead } from "./TabHead";
import { OltCardsTable } from "./OltCardsTable";

function Row({ label, value }: { label: string; value: string }) {
  // Tanpa px-4: Panel sudah p-4, jadi px-4 di sini = padding ganda 32px.
  // Nilai break-all: string CLI/SNMP panjang tidak punya titik patah alami
  // dan meluber di 390px.
  return (
    <div className="flex justify-between gap-3 border-b py-2 last:border-0">
      <span className="shrink-0 text-muted">{label}</span>
      <span className="min-w-0 break-all font-mono-num text-right">{value}</span>
    </div>
  );
}

/** Tab Konfigurasi Detail OLT: identitas, tabel kartu, daftar port uplink. */
export function OltKonfigurasiTab({ d }: { d: Detail }) {
  return (
    <>
      <TabHead title="Konfigurasi" />
      <Panel title="Identitas" className="mb-3">
        <Row label="Host" value={d.host} />
        <Row label="Vendor / model" value={`${d.vendor} ${d.model}`} />
        <Row label="Versi software" value={d.software_version ?? "—"} />
        <Row label="Nama sistem (sysName)" value={d.sys_name ?? "—"} />
        <Row label="Lokasi (sysLocation)" value={d.sys_location ?? "—"} />
        <Row label="Pemilik" value={d.owner_name} />
        <Row label="CLI" value={`${d.cli_protocol}://${d.cli_username}@${d.host}:${d.cli_port}`} />
        <Row label="SNMP port" value={String(d.snmp_port)} />
        <Row label="Kapasitas" value={`${d.pon_port_count} PON x ${d.max_onu_per_port} ONU`} />
        <Row label="Lokasi" value={d.location ?? "—"} />
        <Row label="Sinkron terakhir" value={fmtDateTime(d.last_sync_at)} />
      </Panel>
      <OltCardsTable cards={d.cards} />
      <Panel title="Port uplink">
        {d.uplink_ports.length === 0 ? (
          <Empty>Belum tersinkron.</Empty>
        ) : (
          <p className="break-all font-mono-num text-sm">{d.uplink_ports.join(", ")}</p>
        )}
      </Panel>
    </>
  );
}
