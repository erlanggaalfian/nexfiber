/** Kartu layanan Detail ONU (Tahap 2A): blok `Jaringan & Layanan`
 *  (WAN IP, VLAN, Mode ONU, PPPoE) + section `Profil Kecepatan`.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. Panel port fisik di kepala
 *  blok ini dirender lewat `OnuHardwareRearPanel` (berkas `OnuHardwareCard.tsx`)
 *  supaya penurunan dinamisnya (katalog ONU Types + `port_configs`) tinggal di
 *  satu tempat; posisi dan tampilannya di blok ini tidak berubah.
 */
import { CircleNotch } from "@phosphor-icons/react";
import type { OnuModalState } from "../modals/OnuActionModals";
import { cleanProfileName } from "../../../lib/profileName";
import {
  Block, ConfigureLink, DASH, dash, DRow, IpLink, IpStatic, MGMT_MODE_LABEL, NONE, onuLabel, onuOnline,
  PppoePassword, PppoeUsername, Section, serviceVlans, wanLabel,
} from "./shared";
import type { DetailWithVlans } from "./shared";
import { onuStatusKey, profileMbps, profileSpeedRedundant } from "../../data";
import { RxBox } from "./OnuHeaderCard";
import { InfoTag } from "../../ui/StatusBadge";


export function OnuServiceCard(
  { d, ipLive, wanIpLive, isManager, onAction, onVlanPrimer, onOpenTr069, lastRxSample, lastOltRxSample, derivePending, deriveStalled }:
  {
    d: DetailWithVlans;
    ipLive: string | null | undefined; wanIpLive: string | null | undefined;
    isManager: boolean; onAction: (state: OnuModalState) => void;
    onVlanPrimer: () => void;
    onOpenTr069?: () => void;
    lastRxSample?: { value: number; at: string } | null;
    lastOltRxSample?: { value: number; at: string } | null;
    /* Derive WAN dari ACS masih berjalan: nilai Setup WAN bisa
       berubah begitu penyelarasan selesai, jadi ditandai jujur.
       Stalled = batas ambil ulang halaman habis, penyelarasan
       berlanjut di latar belakang tanpa pemutar selamanya. */
    derivePending?: boolean;
    deriveStalled?: boolean;
  },
) {
  /** `null` = backend belum mengirim daftar VLAN (field `vlans`), bukan "tidak ada VLAN". */
  const vlanList = serviceVlans(d);
  /** Teks baris spesifikasi koneksi. Nilai mode datang EFEKTIF dari backend: hasil baca
   *  CLI/running-config, atau default pemilik (`routing` / `webpage`) bila tidak terbaca —
   *  `onu_mode_source`/`wan_mode_source` menyebut asalnya. Halaman tidak menambal sendiri. */
  const onuMode = onuLabel(d.onu_mode);
  const wanMode = wanLabel(d.wan_mode);
  /** Nilai bawaan backend (belum terbaca CLI) tidak boleh tampil sebagai fakta
   *  perangkat: ditandai "· bawaan" redup, nilainya tetap tampil (DECISIONS.md). */
  const defaultMark = <span className="ml-1.5 text-muted" title="Belum terbaca dari perangkat, nilai bawaan">· bawaan</span>;
  /** Nilai sinkron dari pohon ACS perangkat (ONU TR-069 aplikasi). */
  const tr069Mark = <span className="ml-1.5 text-muted" title="Sinkron dari perangkat via TR-069">· TR-069</span>;
  const isPppoe = (d.wan_mode ?? "").toLowerCase() === "pppoe";
  /** `webpage` = konfigurasi dilakukan di halaman web ONU, tidak ada IP WAN yang dibaca OLT. */
  const wanHasIp = wanMode !== null && (d.wan_mode ?? "").toLowerCase() !== "webpage";
  /** ONU tidak online: IP yang tampil adalah bacaan terakhir, chip-nya
   *  tanpa tautan dan ditandai (terakhir) — tautan hidup ke web ONU yang
   *  mati menyesatkan (prototipe putaran 15). */
  const online = onuOnline(d);
  /** Mgmt IP hanya punya mode Static/DHCP di acuan; nilai lain tampil apa adanya. */
  const mgmtMode = d.mgmt_ip_mode === null || d.mgmt_ip_mode === ""
    ? null
    : (MGMT_MODE_LABEL[d.mgmt_ip_mode.toLowerCase()] ?? d.mgmt_ip_mode);
  return (
        <Block title="Status dan Layanan" sub="WAN dan manajemen" id="jaringan" className="h-full lg:col-span-6">
          <div className="flex flex-col">
            {/* Level sinyal Rx (prototipe): dua kotak ONU Rx + OLT Rx di kepala
                kartu. Bucket tetap dari RX_BUCKETS bersama lewat RxBox. */}
            <div className="mb-2">
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-muted">Level sinyal Rx</span>
                <span className="font-mono-num text-[11px] text-muted">Baik −8 s/d −25 dBm</span>
              </div>
              <div className="grid grid-cols-2 gap-3">
                <RxBox title="ONU Rx 1490nm" value={d.rx_power_dbm} status={onuStatusKey(d)} lastSample={lastRxSample} />
                <RxBox title="OLT Rx 1310nm" value={d.olt_rx_power_dbm} status={onuStatusKey(d)} lastSample={lastOltRxSample} neutral />
              </div>
            </div>
            {/* Mgmt IP: "<Static|DHCP> · VLAN N" + chip IP hijau menuju
                Web GUI ONU. Mode kosong = perangkat tak melaporkan → tampil "None"
                (bukan fakta `Inactive`, bukan "belum terbaca"). */}
            <DRow label="Mgmt IP" value={
              <>
                {mgmtMode === null ? NONE : (
                  <span>
                    {mgmtMode}
                    {d.mgmt_vlan != null && ` · VLAN ${d.mgmt_vlan}`}
                  </span>
                )}
                {/* IP live tetap ditampilkan meski mode null: IP yang berhasil dibaca
                    tidak boleh disembunyikan hanya karena modenya tidak dilaporkan. */}
                {ipLive && (online
                  ? <IpLink ip={ipLive} title={`Buka Web GUI ONU (${ipLive})`} />
                  : <IpStatic ip={ipLive} />)}
              </>
            } onEdit={isManager ? () => onAction({ kind: "mgmt-ip" }) : undefined} />
            {/* Keadaan TR-069 nyata dari config_method ONU (GenieACS aktif
                sejak 2026-12-04): aktif hanya bila profil ACS terpasang.
                Pensil melompat ke panel TR-069 di halaman ini. */}
            <DRow
              label="Profil TR-069"
              value={d.config_method === "tr069"
                ? (d.tr069_profile_name ? `Aktif · ${d.tr069_profile_name}` : "Aktif")
                : "Tidak aktif"}
              dot={d.config_method === "tr069" ? "up" : "idle"}
              onEdit={isManager ? onOpenTr069 : undefined}
              linkValue
            />
            <DRow label="Autentikasi" value={d.auth_type === "loid" ? `LOID · ${dash(d.loid)}` : d.auth_type === "sn" ? "Nomor seri" : d.auth_type === "password" ? "Kata sandi" : d.auth_type.toUpperCase()} />
            <DRow label="VLAN terpasang" value={
              vlanList === null ? (
                <>
                  <span>{dash(d.vlan_number)}</span>
                  <span className="text-muted">daftar lengkap belum dikirim backend</span>
                </>
              ) : vlanList.length === 0 ? (
                DASH
              ) : (
                <>
                  {vlanList.map((v) => (
                    <InfoTag key={v.vlan_id} mono title={v.name ?? undefined}>
                      VLAN {v.vlan_id}
                      {v.in_master === false && <span className="text-warn">*</span>}
                    </InfoTag>
                  ))}
                  {vlanList.some((v) => v.in_master === false) && (
                    <span className="text-muted">* belum terdaftar di master VLAN</span>
                  )}
                </>
              )
            } onEdit={() => onAction({ kind: "attached-vlans" })} />
            <DRow label="VLAN primer" value={dash(d.vlan_number)}
                  onEdit={isManager ? onVlanPrimer : undefined} linkValue />
            {/* Mode ONU: nilai efektif dari backend (CLI atau default `routing`), cukup
                modenya saja — nomor VLAN sudah tampil di baris VLAN terpasang. */}
            <DRow label="Mode ONU" value={onuMode === null ? DASH : (
                    <>{onuMode}{d.onu_mode_source === "default" && defaultMark}
                    {d.onu_mode_source === "tr069" && tr069Mark}</>
                  )}
                  onEdit={() => onAction({ kind: "onu-mode" })} linkValue />
            {/* Setup WAN: label mode dari WAN_MODE_LABEL (huruf kapital di teks, bukan
                CSS uppercase) + chip IP tab baru — IP dari host di VLAN NON-management
                (`wanIpLive`), BUKAN IP management. `webpage` tidak punya IP WAN; IP WAN
                belum terbaca = mode tetap tampil tanpa chip. */}
            <DRow label="Setup WAN" value={
              wanMode === null ? DASH : (
                <>
                  <span>{wanMode}</span>
                  {d.wan_mode_source === "default" && defaultMark}
                  {d.wan_mode_source === "tr069" && tr069Mark}
                  {wanHasIp && wanIpLive && (online
                    ? <IpLink ip={wanIpLive} title="Buka IP WAN modem di tab baru" />
                    : <IpStatic ip={wanIpLive} />)}
                  {derivePending && (
                    <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
                      <CircleNotch size={13} aria-hidden className="shrink-0 animate-spin text-brand motion-reduce:animate-none" />
                      Menyelaraskan dari ACS
                    </span>
                  )}
                  {deriveStalled && (
                    <span className="text-xs text-muted">
                      Penyelarasan ACS berlanjut di latar belakang, nilai bisa berubah saat halaman dimuat ulang.
                    </span>
                  )}
                </>
              )
            } onEdit={() => onAction({ kind: "onu-mode" })} />
            {/* Kredensial PPPoE hanya untuk mode pppoe; static/dhcp/webpage menyembunyikan
                dua baris ini sepenuhnya. DUA baris terpisah (mock): username apa adanya dari
                backend, kata sandi mask default + tombol mata. Keduanya disunting lewat modal
                "Update ONU mode" (satu form untuk mode WAN + kredensial PPPoE). */}
            {isPppoe && (
              <>
                <DRow label="Nama pengguna PPPoE" value={
                  <PppoeUsername key={d.serial_number} username={d.pppoe_username ?? null} />
                } onEdit={() => onAction({ kind: "onu-mode" })} />
                <DRow label="Kata sandi PPPoE" value={<PppoePassword key={d.serial_number} password={d.pppoe_password ?? null} />}
                      onEdit={() => onAction({ kind: "onu-mode" })} />
              </>
            )}
          </div>
        </Block>  );
}

export function OnuSpeedProfileCard(
  { d, onAction }:
  { d: DetailWithVlans; onAction: (state: OnuModalState) => void },
) {
  // Kolom mengikuti prototipe (Layanan, VLAN, Unduh, Unggah, Aksi) sejauh
  // data asli mendukung: satu baris Internet dari profil yang terpasang dan
  // daftar VLAN layanan nyata. Baris Manajemen prototipe tidak dibuat karena
  // Nexfiber tidak punya profil manajemen per-ONU (nomor VLAN manajemen juga
  // tidak pernah di-hardcode di halaman ini).
  const vlanList = serviceVlans(d);
  const vlanText = vlanList && vlanList.length > 0
    ? vlanList.map((v) => v.vlan_id).join(", ")
    : null;
  const dnName = dash(d.download_profile_name);
  const upName = dash(d.upload_profile_name);
  const dnDev = dash(cleanProfileName(d.line_profile_id));
  const upDev = dash(cleanProfileName(d.srv_profile_id));
  return (
      <Section label="Profil Kecepatan" note="Batas laju QoS" card id="profil">
        <div className="mb-2 hidden overflow-x-auto rounded-lg md:block">
          <table className="tbl tbl--fixed">
            <caption className="sr-only">Daftar layanan ONU</caption>
            <thead>
              <tr>
                <th scope="col" className="w-[18%]">Layanan</th>
                <th scope="col" className="w-[14%]">VLAN</th>
                <th scope="col" className="w-[27%]">Unduh</th>
                <th scope="col" className="w-[27%]">Unggah</th>
                <th scope="col" className="w-[14%] text-right">Aksi</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="text-left align-middle font-medium text-ink">Internet</td>
                <td className="text-left align-middle font-mono-num text-muted">{vlanText ?? "—"}</td>
                <td className="text-left align-middle font-mono-num">
                  <span className="block truncate" title={`${dnName}${d.download_profile_kbps && !profileSpeedRedundant(dnName, d.download_profile_kbps) ? ` · ${profileMbps(d.download_profile_kbps)}` : ""}${dnDev !== dnName ? ` (${dnDev})` : ""}`}>
                  <span className="font-semibold text-ink">{dnName}</span>
                  {d.download_profile_kbps && !profileSpeedRedundant(dnName, d.download_profile_kbps) ? <span className="ml-2 text-xs text-muted">· {profileMbps(d.download_profile_kbps)}</span> : null}
                  {dnDev !== dnName && <span className="ml-2 text-xs text-muted">({dnDev})</span>}
                  </span>
                </td>
                <td className="text-left align-middle font-mono-num">
                  <span className="block truncate" title={`${upName}${d.upload_profile_kbps && !profileSpeedRedundant(upName, d.upload_profile_kbps) ? ` · ${profileMbps(d.upload_profile_kbps)}` : ""}${upDev !== upName ? ` (${upDev})` : ""}`}>
                  <span className="font-semibold text-ink">{upName}</span>
                  {d.upload_profile_kbps && !profileSpeedRedundant(upName, d.upload_profile_kbps) ? <span className="ml-2 text-xs text-muted">· {profileMbps(d.upload_profile_kbps)}</span> : null}
                  {upDev !== upName && <span className="ml-2 text-xs text-muted">({upDev})</span>}
                  </span>
                </td>
                <td className="text-right">
                  <ConfigureLink label="Konfigurasi profil kecepatan"
                                 onClick={() => onAction({ kind: "speed-profile" })} />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        {/* Nama profil membungkus penuh di mobile: truncate + title
            tidak punya jalan pulih di sentuh (title hanya hover).
            Tabel desktop di atas tetap truncate + title. */}
        <div className="grid min-w-0 grid-cols-2 gap-x-3 rounded-lg bg-sunken/20 p-4 md:hidden">
          <div className="min-w-0">
            <p className="text-xs text-muted">Unduh</p>
            <p className="break-words font-mono-num font-medium text-ink" title={dnName}>{dnName}</p>
            {d.download_profile_kbps && !profileSpeedRedundant(dnName, d.download_profile_kbps) ? <p className="break-words font-mono-num text-xs text-muted">{profileMbps(d.download_profile_kbps)}</p> : null}
            {dnDev !== dnName && <p className="break-words font-mono-num text-xs text-muted" title={dnDev}>({dnDev})</p>}
          </div>
          <div className="min-w-0 border-l pl-3">
            <p className="text-xs text-muted">Unggah</p>
            <p className="break-words font-mono-num font-medium text-ink" title={upName}>{upName}</p>
            {d.upload_profile_kbps && !profileSpeedRedundant(upName, d.upload_profile_kbps) ? <p className="break-words font-mono-num text-xs text-muted">{profileMbps(d.upload_profile_kbps)}</p> : null}
            {upDev !== upName && <p className="break-words font-mono-num text-xs text-muted" title={upDev}>({upDev})</p>}
          </div>
          <div className="col-span-2 mt-1 flex items-center justify-between">
            <span className="font-mono-num text-xs text-muted">VLAN {vlanText ?? "—"}</span>
            <ConfigureLink label="Konfigurasi profil kecepatan"
                           onClick={() => onAction({ kind: "speed-profile" })} />
          </div>
        </div>
      </Section>  );
}
