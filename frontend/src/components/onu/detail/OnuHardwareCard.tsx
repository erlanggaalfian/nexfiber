/** Kartu device keras Detail ONU (Tahap 2A): `OnuHardwareRearPanel`
 *  (panel port fisik), section `Ethernet Ports`, section `WiFi (WLAN)`,
 *  dan section `Additional Services` (VoIP/IPTV/CATV).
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
 *  device untuk keduanya; (2) jumlah port telepon (`voip_ports`) hanya
 *  terbaca di `aria-label`, jack telepon tidak digambar (keputusan desain
 *  tercatat di `OnuRearPanel.tsx`); (3) WiFi sengaja tidak digambar di panel
 *  (DESIGN.md §15.4), statusnya tetap di tabel WiFi; (4) `ethEnabled` BUKAN
 *  baca live device, jadi port yang belum pernah ditulis Nexfiber tampil
 *  netral ("unknown"), bukan nonaktif; (5) PON selalu 1, tidak ada
 *  field jumlah PON di katalog/API; (6) tidak ada data live (link speed,
 *  duplex) per port di API. Tidak ada data yang dikarang untuk menutup celah ini.
 */
import { cardTitle, retryRestoringFocus, tableScrollMd, tblFixed, blockBreak, cellSubMono, mutedTextXs, strongInk } from "../../crud";
import { NoticeBanner, dashSr, ethDhcpLabel, ethModeLabel, kindIs, oltDisplayName, oltDownAdjective, onuStatusIs, pluralUnit } from "../../data";
import { OnuRearPanel } from "../OnuRearPanel";
import type { OnuModalState } from "../modals/OnuActionModals";
import type { OnuType } from "../../../lib/api";
import { Button } from "../../ui/button";
import { ConfigureLink, DRow, insetPanel, oltInactive, oltInactiveReason, oltUnreachable, Section } from "./shared";

/** Keadaan muatan katalog ONU Types. "ready" mencakup katalog lama
 *  yang masih tampil saat refresh gagal (data ada): specs dari
 *  data itu tetap sah dipakai. Pending/error tanpa data tidak boleh
 *  terbaca sebagai "type not registered yet" (putaran 89). */
export type OnuTypeCatalogState = "pending" | "error" | "partial" | "ready";

function CatalogFallback({ catalog, onCatalogRetry }: {
  catalog: OnuTypeCatalogState; onCatalogRetry?: () => Promise<unknown> | void;
}) {
  if (catalog === "pending") return <span className="text-muted">Loading ONU type catalog…</span>;
  /* Katalog terpotong plafon master (putaran 286): tipe di luar
     baris termuat belum tentu tidak terdaftar. */
  if (catalog === "partial") return <span className="text-muted">The ONU type catalog is incomplete, so this type could not be verified yet.</span>;
  if (catalog === "error") {
    return (
      /* gap-x-3 gap-y-2 setoken pasangan teks + tombol banner
         (putaran 232-233): gap-3 rata lama membuat tombol Coba
         lagi yang turun baris berjarak 12px dari teks galatnya. */
      <span className="flex flex-wrap items-center gap-x-3 gap-y-2 text-muted">
        Failed to load the ONU type catalog.
        <Button size="sm" variant="secondary" onClick={(e) => {
          const container = e.currentTarget.closest('[role="region"]') ?? e.currentTarget.closest("section");
          void retryRestoringFocus(() => onCatalogRetry?.(), container);
        }}>Try Again</Button>
      </span>
    );
  }
  return <span className="text-muted">ONU type is not registered in ONU Types yet.</span>;
}
import { CountPill, InfoTag, TonePill } from "../../ui/StatusBadge";
import type { DetailWithVlans } from "./shared";

/** Strip port bersalinan sr-only (putaran 211): strip polos
 *  tidak terumumkan pembaca layar, jadi baris port terbaca
 *  tanpa keadaan sama sekali. Port tanpa konfigurasi tertulis
 *  = not read yet; konfigurasi ada tetapi fieldnya kosong =
 *  not recorded. */
const UNREAD = dashSr("not read yet");
const UNRECORDED = dashSr("not recorded");

/** Pill status port: TonePill bersama; belum dibaca tampil strip
 *  redup bersalinan sr-only di atas (putaran 161, 211). */
function PortStatus({ enabled }: { enabled: boolean | null }) {
  if (enabled === null) return UNREAD;
  return <TonePill tone={enabled ? "up" : "idle"}>{enabled ? "Active" : "Inactive"}</TonePill>;
}

/** Label mode port Ethernet dari peta bersama data.tsx (tabel desktop
 *  dan kartu mobile memakai label yang sama dengan popup port). */

/** Panel port fisik: satu-satunya tempat penurunan `specs` + `port_configs`
 *  menjadi props `OnuRearPanel` (jumlah LAN, status aktif tiap jack, lampu PON).
 *  Tidak dirender bila katalog tidak mengenal tipe ONU ini, supaya tidak ada
 *  port karangan yang digambar. */
export function OnuHardwareRearPanel(
  { specs, portConfigs, online, catalog = "ready", onCatalogRetry }:
  {
    specs: OnuType | undefined;
    catalog?: OnuTypeCatalogState; onCatalogRetry?: () => Promise<unknown> | void;
    portConfigs: DetailWithVlans["port_configs"];
    online: boolean;
  },
) {
  const ethEnabled = specs
    ? Array.from({ length: specs.eth_ports }, (_, i) =>
        portConfigs?.eth?.[String(i + 1)]?.enabled ?? null)
    : [];
  if (specs && (specs.eth_ports > 0 || specs.voip_ports > 0)) {
    return (
      <OnuRearPanel
        ethPorts={specs.eth_ports} voipPorts={specs.voip_ports}
        ethEnabled={ethEnabled} online={online} />
    );
  }
  // Katalog belum termuat/gagal: panel kosong tanpa keterangan akan
  // terbaca sebagai ONU tanpa port. Tipe tak dikenal sesudah katalog
  // termuat tetap tanpa panel (tidak ada port karangan).
  if (!specs && catalog !== "ready") {
    return <p className="text-sm"><CatalogFallback catalog={catalog} onCatalogRetry={onCatalogRetry} /></p>;
  }
  return null;
}


export function OnuHardwareCard(
  { d, specs, onAction, catalog = "ready", onCatalogRetry }:
  {
    d: DetailWithVlans; specs: OnuType | undefined;
    onAction: (state: OnuModalState) => void;
    catalog?: OnuTypeCatalogState; onCatalogRetry?: () => Promise<unknown> | void;
  },
) {
  // Konfigurasi port menulis ke device: nonaktif saat OLT tidak
  // terjangkau atau status ONU unknown (prototipe putaran 15).
  // Sebabnya tampil sebagai catatan terlihat di kedua section port,
  // bukan hanya title tombol nonaktif yang tidak tampil di sentuh.
  const cfgBlocked = oltInactive(d) || oltUnreachable(d) || onuStatusIs(d.status, "unknown");
  const cfgReason = oltInactive(d)
    ? `${oltInactiveReason(oltDisplayName(d.olt_name, d.olt_host))} Port configuration cannot be changed yet.`
    : oltUnreachable(d)
      ? `OLT ${oltDownAdjective(d.olt_status ?? "")}: port configuration cannot be changed yet.`
      : "ONU status unknown: port configuration cannot be changed until the status is read.";
  return (
    <>
        {/* Alasan konfigurasi terhalang cukup sekali di kepala
            kartu: kalimat yang sama lama diulang di seksi Port
            Ethernet dan WiFi (putaran 125). */}
        {cfgBlocked && (
          <NoticeBanner tone="warn" role="status">{cfgReason}</NoticeBanner>
        )}
        <Section label="Ethernet Ports" note={specs ? specs.name : undefined} card id="port">
        {specs && specs.eth_ports > 0 ? (
          <>
            {/* Tanpa mb-2: chip asal data di bawahnya sudah
                berjarak mt-4 (16px) seperti komentarnya; mb-2
                lama membuat jarak desktop dan mobile berbeda
                untuk chip yang sama (putaran 137, 175). */}
            {/* Radius pembungkus tabel dan kartu sisipan mobile
                rounded-xl setoken kartu TableCard dan MobileCard:
                rounded-lg lama membuat sudut pita kepala tabel dan
                kartu port ini satu-satunya permukaan tabel Detail
                ONU bersudut 8px, dan bantalan kartu sisipan p-4
                kalah lega dari inset Speed Profile p-5 di
                halaman yang sama (putaran 143). */}
            <div className={tableScrollMd}>
              <table className={tblFixed}>
                <caption className="sr-only">LAN port list</caption>
                <thead>
                  <tr>
                    <th scope="col" className="w-[24%]">Port</th>
                    {/* Kolom pill rata tengah setoken kolom status
                        tabel lain: Admin status dua tabel port ini
                        satu-satunya kolom pill yang rata kiri
                        (putaran 147). */}
                    <th scope="col" className="w-[22%] text-center">Admin status</th>
                    <th scope="col" className="w-[20%]">Mode</th>
                    <th scope="col" className="w-[20%]">DHCP</th>
                    <th scope="col" className="w-[14%] text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {Array.from({ length: specs.eth_ports }, (_, i) => {
                    const cfg = d.port_configs?.eth?.[String(i + 1)];
                    return (
                    <tr key={i}>
                      <td>
                        <span className={`block ${strongInk}`}>LAN {i + 1}</span>
                        {/* Subbaris kode port mt-0.5 setoken subbaris
                            berpasangan lain (putaran 178-179); pitch
                            baris tetap ditentukan ConfigureLink
                            40/44px sehingga tidak ada lompatan
                            (putaran 183). */}
                        <span className={cellSubMono}>eth_0/{i + 1}</span>
                      </td>
                      {cfg ? (<>
                        <td className="text-center"><PortStatus enabled={cfg.enabled} /></td>
                        <td className="text-muted">{cfg.mode ? ethModeLabel(cfg.mode) : UNRECORDED}</td>
                        <td className="text-muted">{cfg.dhcp ? ethDhcpLabel(cfg.dhcp) : UNRECORDED}</td>
                      </>) : (<>
                        {/* Port not read yet: strip per kolom bersalinan
                            sr-only (putaran 211), keterangan asal data
                            sekali di chip bawah tabel (sama seperti
                            kartu mobile), bukan kalimat yang diulang
                            di setiap baris. */}
                        <td className="text-center text-muted">{UNREAD}</td>
                        <td className="text-muted">{UNREAD}</td>
                        <td className="text-muted">{UNREAD}</td>
                      </>)}
                      <td className="text-right">
                        <ConfigureLink disabled={cfgBlocked} disabledReason={cfgBlocked ? cfgReason : undefined} label={`Configure eth_0/${i + 1}`}
                                       onClick={() => onAction({ kind: "eth-port", port: i + 1 })} />
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="grid min-w-0 gap-4 md:hidden">
              {Array.from({ length: specs.eth_ports }, (_, i) => {
                const cfg = d.port_configs?.eth?.[String(i + 1)];
                return (
                <article key={i} className={insetPanel}>
                  {/* gap-3 kepala kartu sisipan setoken kepala justify-between
                    lain (putaran 223): gap-2 lama menempelkan tautan Atur
                    ke blok judul port (putaran 227). */}
                  <div className="flex min-w-0 items-center gap-3">
                    <div className="min-w-0 grow">
                      {/* Judul kartu sisipan mobile 15px semibold
                          satu keluarga dengan judul kartu mobile
                          lain (putaran 111). */}
                      <p className={cardTitle}>LAN {i + 1}</p>
                      <p className={`mt-0.5 break-words font-mono-num ${mutedTextXs}`}>eth_0/{i + 1}</p>
                    </div>
                    <ConfigureLink disabled={cfgBlocked} disabledReason={cfgBlocked ? cfgReason : undefined} label={`Configure eth_0/${i + 1}`}
                                   onClick={() => onAction({ kind: "eth-port", port: i + 1 })} />
                  </div>
                  {/* Port yang belum pernah terbaca tidak menampilkan
                      tiga strip Status/Mode/DHCP berulang: keterangan
                      "Not read from the OLT yet" di bawah daftar sudah
                      menjelaskannya sekali untuk semua port. */}
                  {cfg && (
                    /* Distance blok judul ke meta 8px setoken ritme
                       kartu mobile lain (putaran 92): mt-1 lama
                       membuat grid meta menempel blok judul
                       (putaran 137). Celah kolom gap-x-4 gap-y-3
                       setoken grid meta kartu mobile lain (Uplink,
                       Daftar ONU, Unconfigured): gap-2 lama
                       membuat kolom Status, Mode, dan DHCP
                       berdesakan 8px di kartu 390px (putaran 231). */
                    <div className="mt-2 grid grid-cols-3 gap-x-4 gap-y-3 text-xs max-[360px]:grid-cols-2">
                      <p className="min-w-0"><span className="text-muted">Status</span><br /><PortStatus enabled={cfg.enabled} /></p>
                      <p className="min-w-0"><span className="text-muted">Mode</span><br />{cfg.mode ? ethModeLabel(cfg.mode) : UNRECORDED}</p>
                      <p className="min-w-0"><span className="text-muted">DHCP</span><br />{cfg.dhcp ? ethDhcpLabel(cfg.dhcp) : UNRECORDED}</p>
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
            {/* Chip asal data berjarak 16px dari tabel/kartu di atasnya
                setoken antarblok dalam kartu: tanpa jarak, chip
                menempel ke kartu mobile terakhir (putaran 113,
                token 16px putaran 175). */}
            <span className="mt-4 inline-flex flex-wrap gap-x-1.5 gap-y-2">
              {d.port_configs?.eth && Object.keys(d.port_configs.eth).length > 0 && (
                <InfoTag>Last written by Nexfiber</InfoTag>
              )}
              {(!d.port_configs?.eth || Object.keys(d.port_configs.eth).length < specs.eth_ports) && (
                <InfoTag>
                  {kindIs(d.config_method, "tr069") ? "Port data is managed by TR-069" : "Not read from the OLT yet"}
                </InfoTag>
              )}
            </span>
          </>
        ) : (
          specs
            ? <span className="text-muted">No Ethernet ports</span>
            : <CatalogFallback catalog={catalog} onCatalogRetry={onCatalogRetry} />
        )}
      </Section>
      <Section label="WiFi (WLAN)" note={specs ? <><span className="font-mono-num">{specs.wifi_ssids}</span> {pluralUnit("SSID", specs.wifi_ssids)}</> : undefined} card id="wifi">
        {specs && specs.wifi_ssids > 0 ? (
          <>
            {/* Tanpa mb-2 seperti Ethernet Ports di atas: jarak
                chip asal data 12px di kedua lebar (putaran 137). */}
            <div className={tableScrollMd}>
              <table className={tblFixed}>
                <caption className="sr-only">Wireless SSID list</caption>
                <thead>
                  <tr>
                    <th scope="col" className="w-[24%]">Port</th>
                    <th scope="col" className="w-[22%] text-center">Admin status</th>
                    <th scope="col" className="w-[20%]">Mode</th>
                    <th scope="col" className="w-[20%]">SSID</th>
                    <th scope="col" className="w-[14%] text-right">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {Array.from({ length: specs.wifi_ssids }, (_, i) => {
                    const cfg = d.port_configs?.wifi?.[String(i + 1)];
                    return (
                    <tr key={i}>
                      <td>
                        <span className={`block ${strongInk}`}>SSID {i + 1}</span>
                        <span className={cellSubMono}>wifi_0/{i + 1}</span>
                      </td>
                      {cfg ? (<>
                        <td className="text-center"><PortStatus enabled={cfg.enabled} /></td>
                        <td className="text-muted">{cfg.mode ? ethModeLabel(cfg.mode) : UNRECORDED}</td>
                        {/* SSID membungkus utuh seperti kartu mobile
                            (putaran 211): truncate + title lama
                            menyembunyikan ujung SSID panjang dari
                            sentuh dan keyboard. */}
                        <td className="font-mono-num text-muted"><span className={blockBreak}>{cfg.ssid ? cfg.ssid : UNRECORDED}</span></td>
                      </>) : (<>
                        <td className="text-center text-muted">{UNREAD}</td>
                        <td className="text-muted">{UNREAD}</td>
                        <td className="text-muted">{UNREAD}</td>
                      </>)}
                      <td className="text-right">
                        <ConfigureLink disabled={cfgBlocked} disabledReason={cfgBlocked ? cfgReason : undefined} label={`Configure wifi_0/${i + 1}`}
                                       onClick={() => onAction({ kind: "wifi-port", port: i + 1 })} />
                      </td>
                    </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="grid min-w-0 gap-4 md:hidden">
              {Array.from({ length: specs.wifi_ssids }, (_, i) => {
                const cfg = d.port_configs?.wifi?.[String(i + 1)];
                return (
                <article key={i} className={insetPanel}>
                  <div className="flex min-w-0 items-center gap-3">
                    <div className="min-w-0 grow">
                      <p className={cardTitle}>SSID {i + 1}</p>
                      <p className={`mt-0.5 break-words font-mono-num ${mutedTextXs}`}>wifi_0/{i + 1}</p>
                    </div>
                    <ConfigureLink disabled={cfgBlocked} disabledReason={cfgBlocked ? cfgReason : undefined} label={`Configure wifi_0/${i + 1}`}
                                   onClick={() => onAction({ kind: "wifi-port", port: i + 1 })} />
                  </div>
                  {cfg && (
                    /* Distance blok judul ke meta 8px dan celah
                       kolom gap-x-4 gap-y-3 seperti kartu Port
                       Ethernet di atas (putaran 137, 231). */
                    <div className="mt-2 grid grid-cols-3 gap-x-4 gap-y-3 text-xs max-[360px]:grid-cols-2">
                      <p className="min-w-0"><span className="text-muted">Status</span><br /><PortStatus enabled={cfg.enabled} /></p>
                      <p className="min-w-0"><span className="text-muted">Mode</span><br />{cfg.mode ? ethModeLabel(cfg.mode) : UNRECORDED}</p>
                      <p className="min-w-0"><span className="text-muted">SSID</span><br /><span className={`${blockBreak} font-mono-num`}>{cfg.ssid ? cfg.ssid : UNRECORDED}</span></p>
                    </div>
                  )}
                </article>
                );
              })}
            </div>
            {/* Chip asal data berjarak 16px dari tabel/kartu di atasnya
                setoken antarblok dalam kartu: tanpa jarak, chip
                menempel ke kartu mobile terakhir (putaran 113,
                token 16px putaran 175). */}
            <span className="mt-4 inline-flex flex-wrap gap-x-1.5 gap-y-2">
              {d.port_configs?.wifi && Object.keys(d.port_configs.wifi).length > 0 && (
                <InfoTag>Last written by Nexfiber</InfoTag>
              )}
              {(!d.port_configs?.wifi || Object.keys(d.port_configs.wifi).length < specs.wifi_ssids) && (
                <InfoTag>
                  {kindIs(d.config_method, "tr069") ? "WiFi data is managed by TR-069" : "Not read from the OLT yet"}
                </InfoTag>
              )}
            </span>
          </>
        ) : (
          specs
            ? <span className="text-muted">No WiFi SSIDs</span>
            : <CatalogFallback catalog={catalog} onCatalogRetry={onCatalogRetry} />
        )}
        </Section>    </>
  );
}

export function OnuExtraServicesCard(
  { specs, onAction, catalog = "ready", onCatalogRetry, editBlockedReason }:
  {
    specs: OnuType | undefined;
    onAction: (state: OnuModalState) => void;
    catalog?: OnuTypeCatalogState; onCatalogRetry?: () => Promise<unknown> | void;
    /** OLT nonaktif (putaran 282): suntingan layanan terhalang. */
    editBlockedReason?: string;
  },
) {
  // Tanpa specs, nilai mengikuti keadaan katalog: memuat/gagal
  // tidak boleh terbaca sebagai tipe yang belum terdaftar.
  // Satu sumber CatalogFallback (putaran 233): salinan tangan
  // lama menduplikasi ketiga cabangnya di berkas yang sama dan
  // bisa menyimpang diam-diam saat teks katalog diubah.
  const noSpecs = <CatalogFallback catalog={catalog} onCatalogRetry={onCatalogRetry} />;
  return (
      <Section label="CATV, VoIP, and IPTV" card id="services">
        <div className="flex flex-col">
          {/* Status services satu keluarga TonePill seperti
              PortStatus: teks hijau polos dan InfoTag lama dua
              bentuk lain dalam kartu yang sama (putaran 125). */}
          <DRow label="CATV" value={
            specs?.catv
              ? <TonePill tone="up" dot={false}>Supported</TonePill>
              : specs
                ? <span className="text-muted italic">Not supported by this ONU type</span>
                : noSpecs
          } />
          <DRow label="VoIP Service" value={
            specs
              ? (specs.voip_ports > 0
                  ? <CountPill count={specs.voip_ports} unit={specs.voip_ports === 1 ? "port" : "ports"} />
                  : <span className="text-muted italic">Not supported by this ONU type</span>)
              : noSpecs
          } onEdit={specs && specs.voip_ports > 0
            ? () => onAction({ kind: "voip-enable", port: 1, ports: specs.voip_ports })
            : undefined} linkValue editBlockedReason={editBlockedReason} />
          <DRow label="IPTV" value={
            <TonePill tone="idle" dot={false}>Coming soon</TonePill>
          } onEdit={() => onAction({ kind: "iptv" })} editBlockedReason={editBlockedReason} />
        </div>
      </Section>  );
}
