/** Kartu layanan Detail ONU (Tahap 2A): blok `Jaringan & Layanan`
 *  (WAN IP, VLAN, Mode ONU, PPPoE) + section `Profil Kecepatan`.
 *
 *  Dipindah verbatim dari `pages/OnuDetail.tsx`. Panel port fisik di kepala
 *  blok ini dirender lewat `OnuHardwareRearPanel` (berkas `OnuHardwareCard.tsx`)
 *  supaya penurunan dinamisnya (katalog ONU Types + `port_configs`) tinggal di
 *  satu tempat; posisi dan tampilannya di blok ini tidak berubah.
 */
import type { OnuModalState } from "../modals/OnuActionModals";
import type { OnuType } from "../../../lib/api";
import { cleanProfileName } from "../../../lib/profileName";
import {
  Block, ConfigureLink, DASH, dash, DRow, IpLink, MGMT_MODE_LABEL, onuLabel,
  PppoePassword, Section, serviceVlans, wanLabel,
} from "./shared";
import type { DetailWithVlans } from "./shared";
import { OnuHardwareRearPanel } from "./OnuHardwareCard";


export function OnuServiceCard(
  { d, specs, ipLive, wanIpLive, isManager, onAction, onVlanPrimer }:
  {
    d: DetailWithVlans; specs: OnuType | undefined;
    ipLive: string | null | undefined; wanIpLive: string | null | undefined;
    isManager: boolean; onAction: (state: OnuModalState) => void;
    onVlanPrimer: () => void;
  },
) {
  /** `null` = backend belum mengirim daftar VLAN (field `vlans`), bukan "tidak ada VLAN". */
  const vlanList = serviceVlans(d);
  /** Teks baris spesifikasi koneksi. Nilai mode datang EFEKTIF dari backend: hasil baca
   *  CLI/running-config, atau default pemilik (`routing` / `webpage`) bila tidak terbaca —
   *  `onu_mode_source`/`wan_mode_source` menyebut asalnya. Halaman tidak menambal sendiri. */
  const onuMode = onuLabel(d.onu_mode);
  const wanMode = wanLabel(d.wan_mode);
  const isPppoe = (d.wan_mode ?? "").toLowerCase() === "pppoe";
  /** `webpage` = konfigurasi dilakukan di halaman web ONU, tidak ada IP WAN yang dibaca OLT. */
  const wanHasIp = wanMode !== null && (d.wan_mode ?? "").toLowerCase() !== "webpage";
  /** Mgmt IP hanya punya mode Static/DHCP di acuan; nilai lain tampil apa adanya. */
  const mgmtMode = d.mgmt_ip_mode === null || d.mgmt_ip_mode === ""
    ? null
    : (MGMT_MODE_LABEL[d.mgmt_ip_mode.toLowerCase()] ?? d.mgmt_ip_mode);
  return (
        <Block title="Jaringan & Layanan" id="jaringan" className="lg:col-span-6">
          <div className="flex flex-col gap-1">
            {/* Panel Port Fisik (mock) = versi padat OnuRearPanel: PON menyala, LAN1..N,
                Reset, Power + chip "1 PON · N LAN". Hanya bila katalog ONU Types tahu
                jumlah port nyatanya — lebih baik kosong daripada port karangan. */}
            <OnuHardwareRearPanel specs={specs} portConfigs={d.port_configs ?? null}
                                  online={d.status === "online" && d.admin_state !== "disabled"} />
            {/* Mgmt IP mengikuti mock: "<Static|DHCP> - vlan: N" + chip IP hijau menuju
                Web GUI ONU. Mode kosong = perangkat tak melaporkan → tampil "None"
                (bukan fakta `Inactive`, bukan "belum terbaca"). */}
            <DRow label="Mgmt IP" value={
              <>
                {mgmtMode === null ? <span className="text-faint">None</span> : (
                  <span>
                    {mgmtMode}
                    {d.mgmt_vlan != null && ` - vlan: ${d.mgmt_vlan}`}
                  </span>
                )}
                {/* IP live tetap ditampilkan meski mode null: IP yang berhasil dibaca
                    tidak boleh disembunyikan hanya karena modenya tidak dilaporkan. */}
                {ipLive && (
                  <IpLink ip={ipLive} title={`Buka Web GUI ONU (${ipLive})`} />
                )}
              </>
            } onEdit={isManager ? () => onAction({ kind: "mgmt-ip" }) : undefined} />
            {/* Nexfiber belum punya profil ACS/TR-069 internal (DECISIONS.md), jadi nilainya
                selalu `Inactive` apa adanya dengan titik netral — bukan badge "via Mgmt IP"
                milik aplikasi lain. */}
            <DRow label="Profil TR069" value={<>Inactive <span className="text-faint">· Segera rilis</span></>} dot="idle" />
            <DRow label="Otentikasi" value={d.auth_type === "loid" ? `LOID · ${dash(d.loid)}` : d.auth_type.toUpperCase()} />
            <DRow label="VLAN terpasang" value={
              vlanList === null ? (
                <>
                  <span>{dash(d.vlan_number)}</span>
                  <span className="text-faint">daftar lengkap belum dikirim backend</span>
                </>
              ) : vlanList.length === 0 ? (
                DASH
              ) : (
                <>
                  {vlanList.map((v) => (
                    <span key={v.vlan_id} className="inline-flex items-center rounded-sm border border-line bg-sunken px-2 py-0.5 font-mono-num font-semibold text-ink"
                          title={v.name ?? undefined}>
                      VLAN {v.vlan_id}
                      {v.in_master === false && <span className="ml-0.5 text-warn">*</span>}
                    </span>
                  ))}
                  {vlanList.some((v) => v.in_master === false) && (
                    <span className="text-faint">* belum terdaftar di master VLAN</span>
                  )}
                </>
              )
            } onEdit={() => onAction({ kind: "attached-vlans" })} />
            <DRow label="VLAN primer" value={dash(d.vlan_number)}
                  onEdit={isManager ? onVlanPrimer : undefined} />
            {/* Mode ONU: nilai efektif dari backend (CLI atau default `routing`), cukup
                modenya saja — nomor VLAN sudah tampil di baris VLAN terpasang. */}
            <DRow label="Mode ONU" value={onuMode === null ? DASH : onuMode}
                  onEdit={() => onAction({ kind: "onu-mode" })} />
            {/* Setup WAN: label mode dari WAN_MODE_LABEL (huruf kapital di teks, bukan
                CSS uppercase) + chip IP tab baru — IP dari host di VLAN NON-management
                (`wanIpLive`), BUKAN IP management. `webpage` tidak punya IP WAN; IP WAN
                belum terbaca = mode tetap tampil tanpa chip. */}
            <DRow label="Setup WAN" value={
              wanMode === null ? DASH : (
                <>
                  <span>{wanMode}</span>
                  {wanHasIp && wanIpLive && (
                    <IpLink ip={wanIpLive} title="Buka IP WAN modem di tab baru" />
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
                <DRow label="Username PPPoE" value={
                  d.pppoe_username ? <span className="font-mono-num text-ink">{d.pppoe_username}</span> : DASH
                } onEdit={() => onAction({ kind: "onu-mode" })} />
                <DRow label="Password PPPoE" value={<PppoePassword key={d.serial_number} password={d.pppoe_password ?? null} />}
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
  return (
      <Section label="Profil Kecepatan" note="Rate-limit QoS" card id="profil">
        <div className="mb-2 hidden overflow-x-auto md:block">
          <table className="tbl tbl--fixed">
            <thead>
              <tr>
                <th className="w-[42%] text-left align-middle">Download</th>
                <th className="w-[42%] text-left align-middle">Upload</th>
                <th className="w-[16%] text-center align-middle">Aksi</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="truncate text-left align-middle font-mono-num"
                    title={`${dash(d.download_profile_name)} (${dash(cleanProfileName(d.line_profile_id))})`}>
                  <span className="font-semibold text-fiber">{dash(d.download_profile_name)}</span>
                  <span className="ml-2 text-xs text-faint">({dash(cleanProfileName(d.line_profile_id))})</span>
                </td>
                <td className="truncate text-left align-middle font-mono-num"
                    title={`${dash(d.upload_profile_name)} (${dash(cleanProfileName(d.srv_profile_id))})`}>
                  <span className="font-semibold text-fiber">{dash(d.upload_profile_name)}</span>
                  <span className="ml-2 text-xs text-faint">({dash(cleanProfileName(d.srv_profile_id))})</span>
                </td>
                <td className="text-center align-middle">
                  <ConfigureLink label="Konfigurasi profil kecepatan"
                                 onClick={() => onAction({ kind: "speed-profile" })} />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div className="grid min-w-0 grid-cols-2 gap-x-3 rounded-lg bg-sunken/20 px-3 py-2 md:hidden">
          <div className="min-w-0">
            <p className="text-xs text-muted">Download</p>
            <p className="truncate font-mono-num text-fiber">{dash(d.download_profile_name)}</p>
            <p className="truncate font-mono-num text-xs text-faint">({dash(cleanProfileName(d.line_profile_id))})</p>
          </div>
          <div className="min-w-0 border-l pl-3">
            <p className="text-xs text-muted">Upload</p>
            <p className="truncate font-mono-num text-fiber">{dash(d.upload_profile_name)}</p>
            <p className="truncate font-mono-num text-xs text-faint">({dash(cleanProfileName(d.srv_profile_id))})</p>
          </div>
          <div className="col-span-2 mt-1 flex justify-end">
            <ConfigureLink label="Konfigurasi profil kecepatan"
                           onClick={() => onAction({ kind: "speed-profile" })} />
          </div>
        </div>
      </Section>  );
}
