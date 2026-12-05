import { ListBullets } from "@phosphor-icons/react";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { Dash, MetaItem, MobileCard, TableCard, orDash } from "../crud";
import { StatusBadge, fmt1, fmtDateTime, nf, onuDisplayName, onuStatusKey, ponLabel, vendorLabel } from "../data";
import { OpticalBadge } from "../ui/OpticalBadge";
import { StatusBadge as OnuStatusBadge } from "../ui/StatusBadge";
import { api, qs, type OltDetail as Detail, type OnuRow, type OltSettings, type Page } from "../../lib/api";
import { TabHead } from "./TabHead";
import { OltSettingsModal } from "./OltNetworkTabs";
import { Button } from "../ui/button";
import { fmtUptime } from "./oltFormat";

/* Grid Informasi OLT memakai MetaItem bersama (crud.tsx): satu
   bahasa label/nilai bertumpuk dengan kartu mobile dan statistik
   Graph Data, bukan InfoItem lokal berukuran menyimpang. */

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
        caption="Daftar ONU pada OLT ini"
        query={rows}
        columns={[{ label: "Pelanggan", className: "w-[38%]" }, { label: "PON", className: "w-[14%]" },
          { label: "Status", className: "w-[24%] text-center" }, { label: "Rx", className: "w-[24%] text-right" }]}
        card={(o) => (
          <MobileCard key={o.id}>
            {/* Nama adalah jalan utama ke Detail ONU: target sentuh
                44px, bukan baris teks 20px (probe tangkapan 0200). */}
            <Link to={`/onu/${o.id}`} title={onuDisplayName(o)}
                  className="flex min-h-11 items-center font-medium text-brand-text hover:underline">
              <span className="line-clamp-2 break-words">{onuDisplayName(o)}</span>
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
              <Link to={`/onu/${o.id}`} title={onuDisplayName(o)}
                    className="group flex min-h-11 flex-col justify-center">
                <span className="block text-sm font-semibold break-words text-brand-text group-hover:underline line-clamp-2">
                  {onuDisplayName(o)}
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
    ["Kapasitas", d.pon_port_count > 0 ? `${nf.format(d.pon_port_count)} port PON × ${nf.format(d.max_onu_per_port)} ONU` : "Port PON belum terdeteksi", false],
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
          <MetaItem label="Nama">{d.name}</MetaItem>
          <MetaItem label="Model">{`${vendorLabel(d.vendor)} ${d.model}`}</MetaItem>
          <MetaItem label="Status"><StatusBadge status={d.status} withLabel /></MetaItem>
          <MetaItem label="Uptime">{d.status !== "online" && d.uptime_seconds !== null ? `${fmtUptime(d.uptime_seconds)} (terakhir)` : fmtUptime(d.uptime_seconds)}</MetaItem>
          <MetaItem label="Alamat manajemen" mono>{d.host}</MetaItem>
          <MetaItem label="Lokasi">{orDash(d.location)}</MetaItem>
          <MetaItem label="Pemilik">{d.owner_name}</MetaItem>
          <MetaItem label="Kredensial">Tersimpan terenkripsi</MetaItem>
          <MetaItem label="Versi perangkat lunak" mono>{orDash(d.software_version)}</MetaItem>
          <MetaItem label="Sinkron metrik terakhir" mono>{fmtDateTime(d.last_sync_at)}</MetaItem>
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
            <table className="tbl tbl--fixed tbl--flush">
              <caption className="sr-only">Pengaturan OLT</caption>
              <thead>
                <tr><th scope="col" className="w-[38%]">Pengaturan</th><th scope="col">Nilai</th></tr>
              </thead>
              <tbody>
                {settings.map(([label, value, mono]) => (
                  <tr key={label}>
                    <td className="text-muted">{label}</td>
                    <td className={`break-words ${mono ? "font-mono-num" : ""}`}>{value === "—" ? Dash : value}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {settingsQ.isPending && (
            <p className="mt-3 text-sm text-muted" role="status">Memuat pengaturan tambahan…</p>
          )}
          {settingsQ.isError && (
            <p className="mt-3 flex flex-wrap items-center gap-2 text-sm text-down" role="alert">
              Pengaturan tambahan gagal dimuat, barisnya belum tampil di tabel ini.
              <Button size="sm" variant="quiet" aria-label="Coba lagi memuat pengaturan tambahan" onClick={() => settingsQ.refetch()} busy={settingsQ.isFetching}>Coba lagi</Button>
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
