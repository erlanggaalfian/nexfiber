/** Kartu perangkat keras Detail ONU (Tahap 2A): `OnuHardwareRearPanel`
 *  (panel port fisik), section `Port Ethernet`, section `WiFi (WLAN)`,
 *  dan section `Layanan Tambahan` (VoIP/IPTV/CATV).
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`, kecuali penurunan props panel
 *  port yang kini terpusat di `OnuHardwareRearPanel` (lihat komentarnya).
 *
 *  MISMATCH-04 (hasil periksa Tahap 2A): panel ini SUDAH dinamis terhadap data
 *  yang tersedia dari API yang dipakai halaman ini, tanpa endpoint/field baru:
 *  jumlah jack LAN dari katalog ONU Types (`GET /api/onu-types`,
 *  `eth_ports`), warna tiap jack dari `port_configs.eth` di respons detail
 *  ONU (konfigurasi terakhir ditulis Nexfiber, `enabled` per port), dan lampu
 *  PON dari status ONU (`online`). Yang tetap TIDAK BISA dinamis dari API yang
 *  ada: (1) ikon Reset dan Power hanya dekorasi statis, tidak ada field
 *  perangkat untuk keduanya; (2) jumlah port telepon (`voip_ports`) hanya
 *  terbaca di `aria-label`, jack telepon tidak digambar (keputusan desain
 *  tercatat di `OnuRearPanel.tsx`); (3) WiFi sengaja tidak digambar di panel
 *  (DESIGN.md §15.4), statusnya tetap di tabel WiFi; (4) `ethEnabled` BUKAN
 *  baca live perangkat, jadi port yang belum pernah ditulis Nexfiber tampil
 *  netral ("belum diketahui"), bukan nonaktif; (5) PON selalu 1, tidak ada
 *  field jumlah PON di katalog/API; (6) tidak ada data live (link speed,
 *  duplex) per port di API. Tidak ada data yang dikarang untuk menutup celah ini.
 */
import { ethModeLabel } from "../../data";
import { OnuRearPanel } from "../OnuRearPanel";
import type { OnuModalState } from "../modals/OnuActionModals";
import type { OnuType } from "../../../lib/api";
import { ConfigureLink, DRow, oltUnreachable, Section } from "./shared";
import { TonePill } from "../../ui/StatusBadge";
import type { DetailWithVlans } from "./shared";

/** Pill status port: TonePill bersama; belum dibaca tampil strip polos. */
function PortStatus({ enabled }: { enabled: boolean | null }) {
  if (enabled === null) return <>—</>;
  return <TonePill tone={enabled ? "up" : "idle"}>{enabled ? "Aktif" : "Nonaktif"}</TonePill>;
}

/** Label mode port Ethernet dari peta bersama data.tsx (tabel desktop
 *  dan kartu mobile memakai label yang sama dengan popup port). */

/** Panel port fisik: satu-satunya tempat penurunan `specs` + `port_configs`
 *  menjadi props `OnuRearPanel` (jumlah LAN, status aktif tiap jack, lampu PON).
 *  Tidak dirender bila katalog tidak mengenal tipe ONU ini, supaya tidak ada
 *  port karangan yang digambar. */
export function OnuHardwareRearPanel(
  { specs, portConfigs, online }:
  {
    specs: OnuType | undefined;
    portConfigs: DetailWithVlans["port_configs"];
    online: boolean;
  },
) {
  const ethEnabled = specs
    ? Array.from({ length: specs.eth_ports }, (_, i) =>
        portConfigs?.eth?.[String(i + 1)]?.enabled ?? null)
    : [];
  return specs && (specs.eth_ports > 0 || specs.voip_ports > 0) ? (
    <OnuRearPanel
      ethPorts={specs.eth_ports} voipPorts={specs.voip_ports}
      ethEnabled={ethEnabled} online={online} />
  ) : null;
}


export function OnuHardwareCard(
  { d, specs, onAction }:
  {
    d: DetailWithVlans; specs: OnuType | undefined;
    onAction: (state: OnuModalState) => void;
  },
) {
  // Konfigurasi port menulis ke perangkat: nonaktif saat OLT tidak
  // terjangkau atau status ONU belum diketahui (prototipe putaran 15).
  const cfgBlocked = oltUnreachable(d) || d.status === "unknown";
  return (
    <>
        <Section label="Port Ethernet" note={specs ? specs.name : undefined} card id="port">
        {specs && specs.eth_ports > 0 ? (
          <>
            <div className="mb-2 hidden overflow-x-auto md:block">
              <table className="tbl tbl--fixed">
                <thead>
                  <tr>
                    <th scope="col" className="w-[24%]">Port</th>
                    <th scope="col" className="w-[22%]">Status admin</th>
                    <th scope="col" className="w-[20%]">Mode</th>
                    <th scope="col" className="w-[20%]">DHCP</th>
                    <th scope="col" className="w-[14%] text-right">Aksi</th>
                  </tr>
                </thead>
                <tbody>
                  {Array.from({ length: specs.eth_ports }, (_, i) => {
                    const cfg = d.port_configs?.eth?.[String(i + 1)];
                    return (
                    <tr key={i}>
                      <td>
                        <span className="block font-semibold text-ink">LAN {i + 1}</span>
                        <span className="block font-mono-num text-xs text-faint">eth_0/{i + 1}</span>
                      </td>
                      {cfg ? (<>
                        <td><PortStatus enabled={cfg.enabled} /></td>
                        <td className="text-muted">{cfg.mode ? ethModeLabel(cfg.mode) : "—"}</td>
                        <td className="text-muted">{cfg.dhcp ? cfg.dhcp : "—"}</td>
                      </>) : (<>
                        {/* Port belum terbaca: strip per kolom, keterangan
                            asal data sekali di chip bawah tabel (sama
                            seperti kartu mobile), bukan kalimat yang
                            diulang di setiap baris. */}
                        <td className="text-faint">—</td>
                        <td className="text-faint">—</td>
                        <td className="text-faint">—</td>
                      </>)}
                      <td className="text-right">
                        <ConfigureLink disabled={cfgBlocked} label={`Konfigurasi eth_0/${i + 1}`}
                                       onClick={() => onAction({ kind: "eth-port", port: i + 1 })} />
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="grid min-w-0 gap-2 md:hidden">
              {Array.from({ length: specs.eth_ports }, (_, i) => {
                const cfg = d.port_configs?.eth?.[String(i + 1)];
                return (
                <article key={i} className="min-w-0 rounded-lg bg-sunken/20 p-4">
                  <div className="flex min-w-0 items-center gap-2">
                    <div className="min-w-0 grow">
                      <p className="font-semibold text-ink">LAN {i + 1}</p>
                      <p className="truncate font-mono-num text-xs text-muted">eth_0/{i + 1}</p>
                    </div>
                    <ConfigureLink disabled={cfgBlocked} label={`Konfigurasi eth_0/${i + 1}`}
                                   onClick={() => onAction({ kind: "eth-port", port: i + 1 })} />
                  </div>
                  {/* Port yang belum pernah terbaca tidak menampilkan
                      tiga strip Status/Mode/DHCP berulang: keterangan
                      "Belum dibaca dari OLT" di bawah daftar sudah
                      menjelaskannya sekali untuk semua port. */}
                  {cfg && (
                    <div className="mt-1 grid grid-cols-3 gap-2 text-xs">
                      <p><span className="text-muted">Status</span><br /><PortStatus enabled={cfg.enabled} /></p>
                      <p><span className="text-muted">Mode</span><br />{cfg.mode ? ethModeLabel(cfg.mode) : "—"}</p>
                      <p><span className="text-muted">DHCP</span><br />{cfg.dhcp ? cfg.dhcp : "—"}</p>
                    </div>
                  )}
                </article>
                );
              })}
            </div>
            {/* Chip asal data sekali untuk seluruh tabel/kartu:
                port terbaca = terakhir ditulis Nexfiber; port belum
                terbaca = belum dibaca dari OLT (ONU TR-069: data port
                dikelola ACS, jadi keterangannya menunjuk panel). */}
            <span className="inline-flex flex-wrap gap-1.5">
              {d.port_configs?.eth && Object.keys(d.port_configs.eth).length > 0 && (
                <span className="inline-block rounded-sm border border-line bg-sunken px-2 py-0.5 text-xs text-muted">Terakhir ditulis Nexfiber</span>
              )}
              {(!d.port_configs?.eth || Object.keys(d.port_configs.eth).length < specs.eth_ports) && (
                <span className="inline-block rounded-sm border border-line bg-sunken px-2 py-0.5 text-xs text-muted">
                  {d.config_method === "tr069" ? "Data port dikelola TR-069" : "Belum dibaca dari OLT"}
                </span>
              )}
            </span>
          </>
        ) : (
          <span className="text-muted">
            {specs ? "Tidak ada port Ethernet" : "Tipe ONU belum terdaftar di ONU Types."}
          </span>
        )}
      </Section>
      <Section label="WiFi (WLAN)" note={specs ? `${specs.wifi_ssids} SSID` : undefined} card id="wifi">
        {specs && specs.wifi_ssids > 0 ? (
          <>
            <div className="mb-2 hidden overflow-x-auto md:block">
              <table className="tbl tbl--fixed">
                <thead>
                  <tr>
                    <th scope="col" className="w-[24%]">Port</th>
                    <th scope="col" className="w-[22%]">Status admin</th>
                    <th scope="col" className="w-[20%]">Mode</th>
                    <th scope="col" className="w-[20%]">SSID</th>
                    <th scope="col" className="w-[14%] text-right">Aksi</th>
                  </tr>
                </thead>
                <tbody>
                  {Array.from({ length: specs.wifi_ssids }, (_, i) => {
                    const cfg = d.port_configs?.wifi?.[String(i + 1)];
                    return (
                    <tr key={i}>
                      <td>
                        <span className="block font-semibold text-ink">SSID {i + 1}</span>
                        <span className="block font-mono-num text-xs text-faint">wifi_0/{i + 1}</span>
                      </td>
                      {cfg ? (<>
                        <td><PortStatus enabled={cfg.enabled} /></td>
                        <td className="text-muted">{cfg.mode ? ethModeLabel(cfg.mode) : "—"}</td>
                        <td className="font-mono-num text-muted"><span className="block truncate" title={cfg.ssid ?? undefined}>{cfg.ssid ? cfg.ssid : "—"}</span></td>
                      </>) : (<>
                        <td className="text-faint">—</td>
                        <td className="text-faint">—</td>
                        <td className="text-faint">—</td>
                      </>)}
                      <td className="text-right">
                        <ConfigureLink disabled={cfgBlocked} label={`Konfigurasi wifi_0/${i + 1}`}
                                       onClick={() => onAction({ kind: "wifi-port", port: i + 1 })} />
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="grid min-w-0 gap-2 md:hidden">
              {Array.from({ length: specs.wifi_ssids }, (_, i) => {
                const cfg = d.port_configs?.wifi?.[String(i + 1)];
                return (
                <article key={i} className="min-w-0 rounded-lg bg-sunken/20 p-4">
                  <div className="flex min-w-0 items-center gap-2">
                    <div className="min-w-0 grow">
                      <p className="font-semibold text-ink">SSID {i + 1}</p>
                      <p className="truncate font-mono-num text-xs text-muted">wifi_0/{i + 1}</p>
                    </div>
                    <ConfigureLink disabled={cfgBlocked} label={`Konfigurasi wifi_0/${i + 1}`}
                                   onClick={() => onAction({ kind: "wifi-port", port: i + 1 })} />
                  </div>
                  {cfg && (
                    <div className="mt-1 grid grid-cols-3 gap-2 text-xs">
                      <p><span className="text-muted">Status</span><br /><PortStatus enabled={cfg.enabled} /></p>
                      <p><span className="text-muted">Mode</span><br />{cfg.mode ? ethModeLabel(cfg.mode) : "—"}</p>
                      <p className="min-w-0"><span className="text-muted">SSID</span><br /><span className="block break-all font-mono-num" title={cfg.ssid ?? undefined}>{cfg.ssid ? cfg.ssid : "—"}</span></p>
                    </div>
                  )}
                </article>
                );
              })}
            </div>
            <span className="inline-flex flex-wrap gap-1.5">
              {d.port_configs?.wifi && Object.keys(d.port_configs.wifi).length > 0 && (
                <span className="inline-block rounded-sm border border-line bg-sunken px-2 py-0.5 text-xs text-muted">Terakhir ditulis Nexfiber</span>
              )}
              {(!d.port_configs?.wifi || Object.keys(d.port_configs.wifi).length < specs.wifi_ssids) && (
                <span className="inline-block rounded-sm border border-line bg-sunken px-2 py-0.5 text-xs text-muted">
                  {d.config_method === "tr069" ? "Data WiFi dikelola TR-069" : "Perlu TR-069"}
                </span>
              )}
            </span>
          </>
        ) : (
          <span className="text-muted">
            {specs ? "Tidak ada SSID WiFi" : "Tipe ONU belum terdaftar di ONU Types."}
          </span>
        )}
        </Section>    </>
  );
}

export function OnuExtraServicesCard(
  { specs, onAction }:
  {
    specs: OnuType | undefined;
    onAction: (state: OnuModalState) => void;
  },
) {
  return (
      <Section label="CATV, VoIP, dan IPTV" card id="layanan">
        <div className="flex flex-col">
          <DRow label="CATV" value={
            specs?.catv
              ? <span className="text-up">Didukung</span>
              : specs
                ? <span className="text-faint italic">Tidak didukung tipe ONU</span>
                : <span className="text-faint">Tipe ONU belum terdaftar</span>
          } />
          <DRow label="Layanan VoIP" value={
            specs
              ? (specs.voip_ports > 0
                  ? `${specs.voip_ports} port`
                  : <span className="text-faint italic">Tidak didukung tipe ONU</span>)
              : <span className="text-faint">Tipe ONU belum terdaftar</span>
          } onEdit={specs && specs.voip_ports > 0
            ? () => onAction({ kind: "voip-enable", port: 1, ports: specs.voip_ports })
            : undefined} linkValue />
          <DRow label="IPTV" value={
            <span className="inline-flex items-center rounded-sm border border-line bg-sunken px-2 py-0.5 text-xs font-medium text-muted">
              Segera
            </span>
          } onEdit={() => onAction({ kind: "iptv" })} />
        </div>
      </Section>  );
}
