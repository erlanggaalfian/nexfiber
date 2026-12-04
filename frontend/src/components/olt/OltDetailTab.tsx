import { ListBullets } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { MobileCard, TableCard } from "../crud";
import { StatusBadge, fmt1, fmtDateTime, nf, onuStatusKey, ponLabel, vendorLabel } from "../data";
import { OpticalBadge } from "../ui/OpticalBadge";
import { StatusBadge as OnuStatusBadge } from "../ui/StatusBadge";
import { api, qs, type OltDetail as Detail, type OnuRow, type OltSettings, type Page } from "../../lib/api";
import { TabHead } from "./TabHead";
import { OltSettingsModal } from "./OltNetworkTabs";
import { Button } from "../ui/button";
import { fmtUptime } from "./oltFormat";

function InfoItem({ label, value, mono = false }: { label: string; value: React.ReactNode; mono?: boolean }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs font-medium text-muted">{label}</dt>
      <dd className={`mt-1 min-w-0 break-words text-sm font-medium text-ink ${mono ? "font-mono-num" : ""}`}>{value}</dd>
    </div>
  );
}

/** Pratinjau 10 ONU pertama OLT ini (pola prototipe "ONU pada OLT ini").
 *  Daftar lengkapnya tetap di tab Daftar ONU dan Configured. */
function OnuPreview({ oltId, onOpenAll }: { oltId: number; onOpenAll: () => void }) {
  const q = useQuery({
    queryKey: ["onus", { olt_id: oltId, preview: true }],
    queryFn: () => api<Page<OnuRow>>(`/api/onus${qs({ olt_id: oltId, page: 1, size: 10 })}`),
  });
  const rows = { ...q, data: q.data?.items };
  const total = q.data?.total ?? 0;
  return (
    <section className="entrance mt-6">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-base font-semibold text-ink">ONU pada OLT ini</h3>
        <button type="button" onClick={onOpenAll} className="inline-flex min-h-11 items-center text-sm font-medium text-brand-text hover:underline">
          {/* Total hanya disebut sesudah data tiba: selama memuat angka
              0 akan terbaca sebagai OLT tanpa ONU. */}
          {q.data ? `Lihat semua ${nf.format(total)} ONU` : "Lihat semua ONU"}
        </button>
      </div>
      <TableCard
        query={rows}
        columns={[{ label: "Pelanggan", className: "w-[38%]" }, { label: "PON", className: "w-[14%]" },
          { label: "Status", className: "w-[24%] text-center" }, { label: "Rx", className: "w-[24%] text-right" }]}
        card={(o) => (
          <MobileCard key={o.id}>
            {/* Nama adalah jalan utama ke Detail ONU: target sentuh
                44px, bukan baris teks 20px (probe tangkapan 0200). */}
            <Link to={`/onu/${o.id}`} title={o.customer_name ?? o.name ?? undefined}
                  className="flex min-h-11 items-center font-medium text-brand-text hover:underline">
              <span className="line-clamp-2">{o.customer_name ?? o.name ?? "—"}</span>
            </Link>
            <p className="mt-1 truncate font-mono-num text-xs text-muted" title={o.serial_number}>{o.serial_number}</p>
            {/* flex-wrap: pill status panjang (Dying Gasp) dan PON
                tidak saling menyempitkan di layar sempit. */}
            <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1.5">
              <OnuStatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel />
              <span className="ml-auto font-mono-num text-xs whitespace-nowrap text-muted">{ponLabel(o.slot, o.port, o.onu_index)}</span>
            </div>
            {/* Rx sama seperti kolom tabel desktop dan kartu Daftar ONU:
                pratinjau mobile tidak boleh menghilangkan sinyalnya. */}
            <p className="mt-2 flex items-center gap-2 text-xs text-muted">
              <span className="font-semibold tracking-wide">RX ONU</span>
              <OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} />
            </p>
          </MobileCard>
        )}
        empty="Belum ada ONU terdaftar di OLT ini."
        emptyIcon={<ListBullets size={22} aria-hidden />}
        loadingText="Memuat ONU…"
        row={(o) => (
          <tr key={o.id}>
            <td>
              {/* Nama + nomor seri satu tautan 44px, pola sama dengan
                  tab Daftar ONU (probe tablet 0810: nama saja 18px). */}
              <Link to={`/onu/${o.id}`} title={o.customer_name ?? o.name ?? undefined}
                    className="group flex min-h-11 flex-col justify-center">
                <span className="block truncate text-sm font-semibold text-brand-text group-hover:underline">
                  {o.customer_name ?? o.name ?? "—"}
                </span>
                <span className="block font-mono-num text-xs text-muted">{o.serial_number}</span>
              </Link>
            </td>
            <td className="font-mono-num">{ponLabel(o.slot, o.port, o.onu_index)}</td>
            <td className="text-center"><OnuStatusBadge status={onuStatusKey(o)} reason={o.last_down_reason} withLabel /></td>
            <td className="text-right"><OpticalBadge dbm={o.rx_power_dbm} status={onuStatusKey(o)} /></td>
          </tr>
        )}
      />
    </section>
  );
}

/** Tab Detail OLT: informasi dua kolom dari data detail yang sama, tabel
 *  pengaturan OLT (data tab Konfigurasi lama, hanya pengelola), dan
 *  pratinjau ONU. Kredensial tidak pernah dikirim backend ke frontend,
 *  jadi baris kredensial hanya menyatakan tersimpan terenkripsi. */
export function OltDetailTab({ d, oltId, isManager, onOpenOnuTab }: {
  d: Detail; oltId: number; isManager: boolean; onOpenOnuTab: () => void;
}) {
  const [editSettings, setEditSettings] = useState(false);
  const settingsQ = useQuery({
    queryKey: ["olt-settings", oltId],
    queryFn: () => api<OltSettings>(`/api/olts/${oltId}/settings`),
    enabled: isManager,
  });
  const extra = settingsQ.data;
  // Nilai teknis (IP, port, angka, versi) mono; nilai kalimat biasa
  // memakai huruf normal supaya tabel tidak terasa seperti keluaran CLI.
  // Nama, alamat manajemen, versi perangkat lunak, dan sinkron terakhir
  // sudah tampil di Informasi OLT di atas; tabel ini hanya memuat
  // pengaturan yang belum terlihat di sana supaya halaman tidak
  // mengulang nilai yang sama dua kali.
  const settings: [string, string, boolean][] = [
    ["Protokol CLI", d.cli_protocol === "ssh" ? "SSH" : d.cli_protocol === "telnet" ? "Telnet" : d.cli_protocol.toUpperCase(), true],
    ["Port CLI", String(d.cli_port), true],
    ["Nama pengguna CLI", "Tersimpan, tidak ditampilkan", false],
    ["Kata sandi CLI", "Tersimpan terenkripsi", false],
    ["Port SNMP", String(d.snmp_port), true],
    ["Community SNMP", "Tersimpan terenkripsi", false],
    ["Nama sistem (sysName)", d.sys_name ?? "—", true],
    ["Lokasi sistem (sysLocation)", d.sys_location ?? "—", false],
    ["Kapasitas", `${nf.format(d.pon_port_count)} port PON × ${nf.format(d.max_onu_per_port)} ONU`, false],
    ["Simpan konfigurasi", "Otomatis tiap jam, atau tombol Simpan konfigurasi", false],
    ...(extra ? ([
      // Maks ONU per port tidak diulang: baris Kapasitas di atas
      // sudah menyebutnya ("16 port PON × 128 ONU").
      ["Ambang sinyal peringatan", `${fmt1(extra.signal_warn_dbm)} dBm`, true],
      ["Ambang sinyal kritis", `${fmt1(extra.signal_critical_dbm)} dBm`, true],
      ["Peringatan Rx di bawah", extra.reject_below_dbm === null ? "Tanpa peringatan" : `${fmt1(extra.reject_below_dbm)} dBm`, extra.reject_below_dbm !== null],
      ["Server NTP", extra.ntp_servers.join(", ") || "—", true],
      ["Modul IPTV", extra.iptv_enabled ? "Aktif" : "Nonaktif", false],
      ["Trap SNMP", extra.snmp_traps_enabled ? "Aktif" : "Nonaktif", false],
      ["Catatan koneksi", extra.connection_note ?? "—", false],
    ] as [string, string, boolean][]) : []),
  ];
  return (
    <>
      <TabHead title="Detail OLT" />
      <section className="entrance rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
        <h3 className="mb-4 text-base font-semibold text-ink">Informasi OLT</h3>
        {/* 10 item: 5 kolom di desktop memberi dua baris penuh, 4 kolom
            menyisakan setengah baris kosong di bawah. */}
        <dl className="grid grid-cols-2 gap-x-6 gap-y-5 lg:grid-cols-5">
          <InfoItem label="Nama" value={d.name} />
          <InfoItem label="Model" value={`${vendorLabel(d.vendor)} ${d.model}`} />
          <InfoItem label="Status" value={<StatusBadge status={d.status} withLabel />} />
          <InfoItem label="Uptime" value={d.status !== "online" && d.uptime_seconds !== null ? `${fmtUptime(d.uptime_seconds)} (terakhir)` : fmtUptime(d.uptime_seconds)} />
          <InfoItem label="Alamat manajemen" value={d.host} mono />
          <InfoItem label="Lokasi" value={d.location ?? "—"} />
          <InfoItem label="Pemilik" value={d.owner_name} />
          <InfoItem label="Kredensial" value="Tersimpan terenkripsi" />
          <InfoItem label="Versi perangkat lunak" value={d.software_version ?? "—"} mono />
          <InfoItem label="Sinkron metrik terakhir" value={fmtDateTime(d.last_sync_at)} mono />
        </dl>
        {d.last_error && (
          <p className="mt-4 rounded-md bg-subtle px-3 py-2 text-sm text-down" role="alert">
            Kesalahan terakhir: {d.last_error}
          </p>
        )}
      </section>

      {editSettings && <OltSettingsModal oltId={oltId} onClose={() => setEditSettings(false)} />}
      {isManager && (
        <section className="entrance mt-6 rounded-card border border-subtle bg-surface p-5 shadow-card sm:p-6">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <h3 className="text-base font-semibold text-ink">Pengaturan OLT</h3>
            <Button size="sm" variant="fiber" onClick={() => setEditSettings(true)}>Ubah pengaturan</Button>
          </div>
          <div className="overflow-x-auto">
            <table className="tbl tbl--fixed">
              <thead>
                <tr><th scope="col" className="w-[38%]">Pengaturan</th><th scope="col">Nilai</th></tr>
              </thead>
              <tbody>
                {settings.map(([label, value, mono]) => (
                  <tr key={label}>
                    <td className="text-muted">{label}</td>
                    <td className={`break-words ${mono ? "font-mono-num" : ""}`}>{value}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {settingsQ.isError && (
            <p className="mt-3 flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
              Pengaturan tambahan gagal dimuat, barisnya belum tampil di tabel ini.
              <Button size="sm" variant="quiet" onClick={() => settingsQ.refetch()}>Coba lagi</Button>
            </p>
          )}
          <p className="mt-3 text-xs text-muted">
            Kata sandi dan community SNMP tidak pernah ditampilkan, hanya tersimpan terenkripsi; isian baru menggantikan yang lama.
          </p>
        </section>
      )}

      <OnuPreview oltId={oltId} onOpenAll={onOpenOnuTab} />
    </>
  );
}
