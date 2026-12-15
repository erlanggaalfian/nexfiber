/** Kartu layanan Detail ONU (Tahap 2A): blok `Network & Services`
 *  (WAN IP, VLAN, ONU Mode, PPPoE) + section `Speed Profile`.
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
  Block, ConfigureLink, dash, DRow, insetPanel, IpLink, IpStatic, MGMT_MODE_LABEL, NONE, oltInactive, oltInactiveReason, onuLabel, onuOnline,
  PppoePassword, PppoeUsername, Section, serviceVlans, wanLabel,
} from "./shared";
import type { DetailWithVlans } from "./shared";
import { dashSr, kindIs, oltDisplayName, onuStatusKey, profileSpeedParts, profileSpeedRedundant } from "../../data";
import { RxBox } from "./OnuHeaderCard";
import { MetaSegments, mutedText11, tableScrollMd, tblFixed, blockBreak, monoBreak, mutedTextXs, strongInk } from "../../crud";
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
    /* Derive WAN dari ACS masih berjalan: nilai WAN Setup bisa
       berubah begitu penyelarasan selesai, jadi ditandai jujur.
       Stalled = batas ambil ulang halaman habis, penyelarasan
       berlanjut di latar belakang tanpa pemutar selamanya. */
    derivePending?: boolean;
    deriveStalled?: boolean;
  },
) {
  /** `null` = backend belum mengirim daftar VLAN (field `vlans`), bukan "no VLAN". */
  const vlanList = serviceVlans(d);
  /* OLT nonaktif menolak aksi perangkat 409 (putaran 282):
     pensil baris layanan mati beralasan ini. */
  const editBlocked = oltInactive(d) ? oltInactiveReason(oltDisplayName(d.olt_name, d.olt_host)) : undefined;
  /** Teks baris spesifikasi koneksi. Nilai mode datang EFEKTIF dari backend: hasil baca
   *  CLI/running-config, atau default pemilik (`routing` / `webpage`) bila tidak terbaca —
   *  `onu_mode_source`/`wan_mode_source` menyebut asalnya. Halaman tidak menambal sendiri. */
  const onuMode = onuLabel(d.onu_mode);
  const wanMode = wanLabel(d.wan_mode);
  /** Nilai bawaan backend (not read yet CLI) tidak boleh tampil sebagai fakta
   *  device: ditandai "· default" redup, nilainya tetap tampil (DECISIONS.md). */
  /* Penjelasan penanda ikut sebagai salinan sr-only (putaran 207):
     title saja tidak terbaca pembaca layar, jadi "bawaan" terbaca
     tanpa sebabnya padahal penanda ini membedakan nilai bawaan
     dari bacaan device. */
  const defaultMark = <span className="ml-1.5 text-muted" title="Not read from the device yet, default value">· default<span className="sr-only"> (not read from the device yet, default value)</span></span>;
  /** Nilai sinkron dari pohon ACS device (ONU TR-069 aplikasi). */
  const tr069Mark = <span className="ml-1.5 text-muted" title="Synced from the device via TR-069">· TR-069<span className="sr-only"> (synced from the device via TR-069)</span></span>;
  const isPppoe = (d.wan_mode ?? "").trim().toLowerCase() === "pppoe";
  /** `webpage` = konfigurasi dilakukan di halaman web ONU, tidak ada IP WAN yang dibaca OLT. */
  const wanHasIp = wanMode !== null && (d.wan_mode ?? "").trim().toLowerCase() !== "webpage";
  /** ONU tidak online: IP yang tampil adalah bacaan terakhir, chip-nya
   *  tanpa tautan dan ditandai (terakhir) — tautan hidup ke web ONU yang
   *  mati menyesatkan (prototipe putaran 15). */
  const online = onuOnline(d);
  /** Mgmt IP hanya punya mode Static/DHCP di acuan; nilai lain tampil apa adanya. */
  const mgmtModeRaw = (d.mgmt_ip_mode ?? "").trim();
  const mgmtMode = mgmtModeRaw === ""
    ? null
    : (MGMT_MODE_LABEL[mgmtModeRaw.toLowerCase()] ?? mgmtModeRaw);
  // Nomor Primary VLAN dibaca sekali: baris Primary VLAN dan
  // fallback daftar VLAN memakainya tanpa bergantung pada
  // satu vlan_number di tempat lain.
  const vlanPrimer = d.vlan_number;
  // Tanpa h-full setoken kartu Informasi di sebelahnya: kedua
  // kartu memeluk isinya (putaran 129).
  return (
        <Block title="Status and Services" sub="WAN and management" id="network" className="lg:col-span-6">
          <div className="flex flex-col">
            {/* Rx signal level (prototipe): dua kotak ONU Rx + OLT Rx di kepala
                kartu. Bucket tetap dari RX_BUCKETS bersama lewat RxBox. */}
            {/* mb-4, bukan mb-2: chip IpLink baris Mgmt IP pertama
                ber--my-2 sehingga tepinya meluber 8px ke atas dan
                menempel garis bawah ubin Rx pada jarak 8px lama
                (tangkapan putaran 415); 16px memberi ruang napas
                setoken gap-4 antar ubinnya. */}
            <div className="mb-4">
              {/* gap-3 setoken kepala justify-between lain
                  (kepala kartu KPI, kartu mobile Detail OLT,
                  VPN, Graph Data): gap-2 lama membuat label
                  dan catatan ambang kepala ini satu-satunya
                  pasangan kepala kartu berklaster 8px saat
                  keduanya hampir bertemu di kartu sempit
                  (putaran 223). */}
              <div className="mb-1.5 flex items-center justify-between gap-3">
                <span className="text-xs font-semibold text-muted">Rx signal level</span>
                {/* Kata sans, angka mono, satuan sans: pola catatan
                    kaki ambang grafik signal di kartu optik. Bentuk
                    lama memono-kan kata Good dan s/d (putaran 163). */}
                <span className={mutedText11}>Good <span className="font-mono-num">−25</span> to <span className="font-mono-num">−8</span> dBm</span>
              </div>
              {/* Distance antar ubin 16px setoken grid ubin lain
                  (Dashboard putaran 108, grid Device di halaman
                  ini): gap-3 lama membuat pasangan ubin Rx ini
                  satu-satunya grid ubin 12px di Detail ONU
                  (putaran 137). */}
              <div className="grid grid-cols-2 gap-4">
                <RxBox title="ONU Rx 1490 nm" value={d.rx_power_dbm} status={onuStatusKey(d)} lastSample={lastRxSample} />
                <RxBox title="OLT Rx 1310 nm" value={d.olt_rx_power_dbm} status={onuStatusKey(d)} lastSample={lastOltRxSample} neutral />
              </div>
            </div>
            {/* Mgmt IP: "<Static|DHCP> · VLAN N" + chip IP hijau menuju
                Web GUI ONU. Mode kosong = device tak melaporkan → tampil "None"
                (bukan fakta `Inactive`, bukan "not read yet"). */}
            <DRow label="Mgmt IP" value={
              <>
                {mgmtMode === null ? NONE : (
                  <MetaSegments segments={[
                    mgmtMode,
                    ...(d.mgmt_vlan != null ? [<span key="v" className="whitespace-nowrap">VLAN <span className="font-mono-num">{d.mgmt_vlan}</span></span>] : []),
                  ]} />
                )}
                {/* IP live tetap ditampilkan meski mode null: IP yang berhasil dibaca
                    tidak boleh disembunyikan hanya karena modenya tidak dilaporkan. */}
                {ipLive && (online && !d.ip_address_stale
                  ? <IpLink ip={ipLive} title="Open the ONU Web GUI" className="ml-1" />
                  : <IpStatic ip={ipLive} className="ml-1" />)}
              </>
              /* Mgmt IP bukan kind manager di backend
                 (MANAGER_KINDS hanya delete, restore factory,
                 move): pensilnya tidak digerbang peran,
                 sama seperti ONU Mode di bawah (putaran 281). */
            } onEdit={() => onAction({ kind: "mgmt-ip" })} editBlockedReason={editBlocked} />
            {/* Keadaan TR-069 nyata dari config_method ONU (GenieACS aktif
                sejak 2026-12-04): aktif hanya bila profil ACS terpasang.
                Pensil melompat ke panel TR-069 di halaman ini. */}
            <DRow
              label="TR-069 Profile"
              value={kindIs(d.config_method, "tr069")
                ? (d.tr069_profile_name ? (
                  <MetaSegments segments={[
                    "Active",
                    <span key="p" className="break-words">{d.tr069_profile_name}</span>,
                  ]} />
                ) : "Active")
                : "Inactive"}
              dot={kindIs(d.config_method, "tr069") ? "up" : "idle"}
              onEdit={isManager ? onOpenTr069 : undefined}
              linkValue editBlockedReason={editBlocked}
            />
            <DRow label="Authentication" value={kindIs(d.auth_type, "loid") ? (
              <MetaSegments segments={[
                "LOID",
                d.loid ? <span key="l" className={monoBreak}>{d.loid}</span> : dashSr("LOID not read yet"),
              ]} />
            ) : kindIs(d.auth_type, "sn") ? "Serial Number" : kindIs(d.auth_type, "password") ? "Password" : d.auth_type.trim().toUpperCase()} />
            <DRow label="Installed VLANs" value={
              vlanList === null ? (
                <>
                  {/* Nomor VLAN mono seperti baris Primary VLAN;
                      kosong tampil DASH redup, bukan strip tinta
                      sebaris angka (putaran 159). */}
                  {vlanPrimer != null ? <span className="font-mono-num">{vlanPrimer}</span> : dashSr("not read yet")}
                  <span className="text-muted">full list not sent by the backend yet</span>
                </>
              ) : vlanList.length === 0 ? (
                dashSr("no VLAN installed")
              ) : (
                <>
                  {vlanList.map((v) => (
                    <InfoTag key={v.vlan_id} mono title={v.name ?? undefined}>
                      VLAN {v.vlan_id}
                      {/* Nama VLAN hanya ada di title: salinan sr-only
                          menyebutnya bila berbeda dari nomornya
                          (putaran 209, pola status kartu putaran 207),
                          title dipertahankan untuk hover. */}
                      {v.name && v.name.replace(/\s+/g, "").toUpperCase() !== `VLAN${v.vlan_id}` && <span className="sr-only"> ({v.name})</span>}
                      {v.in_master === false && <span className="text-warn">*</span>}
                    </InfoTag>
                  ))}
                  {vlanList.some((v) => v.in_master === false) && (
                    <span className="text-muted">* not registered in the VLAN master yet</span>
                  )}
                </>
              )
            } onEdit={() => onAction({ kind: "attached-vlans" })} editBlockedReason={editBlocked} />
            {/* Nomor VLAN mono seperti segmen VLAN baris Mgmt
                IP; kosong tampil DASH redup sans seperti Mode
                ONU dan WAN Setup di kartu yang sama: strip
                tinta tombol linkValue terbaca nomor terpasang
                (putaran 151, 159). */}
            {/* Set VLAN primer (job set_onu_vlan) tidak
                digerbang manager di backend: gerbang peran
                enqueue hanya delete, restore factory, dan
                move (putaran 281). */}
            <DRow label="Primary VLAN" value={vlanPrimer != null ? <span className="font-mono-num">{vlanPrimer}</span> : dashSr("not read yet")}
                  onEdit={onVlanPrimer} linkValue editBlockedReason={editBlocked} />
            {/* ONU Mode: nilai efektif dari backend (CLI atau default `routing`), cukup
                modenya saja — nomor VLAN sudah tampil di baris Installed VLANs. */}
            <DRow label="ONU Mode" value={onuMode === null ? dashSr("not read yet") : (
                    <>{onuMode}{kindIs(d.onu_mode_source, "default") && defaultMark}
                    {kindIs(d.onu_mode_source, "tr069") && tr069Mark}</>
                  )}
                  onEdit={() => onAction({ kind: "onu-mode" })} linkValue editBlockedReason={editBlocked} />
            {/* WAN Setup: label mode dari WAN_MODE_LABEL (huruf kapital di teks, bukan
                CSS uppercase) + chip IP tab baru — IP dari host di VLAN NON-management
                (`wanIpLive`), BUKAN IP management. `webpage` tidak punya IP WAN; IP WAN
                not read yet = mode tetap tampil tanpa chip. */}
            <DRow label="WAN Setup" value={
              wanMode === null ? dashSr("not read yet") : (
                <>
                  <span>{wanMode}</span>
                  {kindIs(d.wan_mode_source, "default") && defaultMark}
                  {kindIs(d.wan_mode_source, "tr069") && tr069Mark}
                  {/* Chip berjarak lebih lega dari teks mode: celah
                      flex 6px membuat chip 40px terbaca menimpa
                      label PPPoE pada tangkapan putaran 289. */}
                  {wanHasIp && wanIpLive && (online && !d.wan_ip_address_stale
                    ? <IpLink ip={wanIpLive} title="Open the modem WAN IP" className="ml-1" />
                    : <IpStatic ip={wanIpLive} className="ml-1" />)}
                  {derivePending && (
                    <span className={`inline-flex items-center gap-1.5 ${mutedTextXs}`} role="status">
                      {/* Spinner 14 setoken spinner busy Button:
                          13 lama satu-satunya CircleNotch di luar
                          keluarga 14. */}
                      <CircleNotch size={14} aria-hidden className="shrink-0 animate-spin text-brand motion-reduce:animate-none" />
                      Syncing from ACS
                    </span>
                  )}
                  {deriveStalled && (
                    <span className={mutedTextXs} role="status">
                      ACS sync continues in the background; values may change when the page is refreshed.
                    </span>
                  )}
                </>
              )
            } onEdit={() => onAction({ kind: "onu-mode" })} editBlockedReason={editBlocked} />
            {/* Kredensial PPPoE hanya untuk mode pppoe; static/dhcp/webpage menyembunyikan
                dua baris ini sepenuhnya. DUA baris terpisah (mock): username apa adanya dari
                backend, password mask default + tombol mata. Keduanya disunting lewat modal
                "Update ONU mode" (satu form untuk mode WAN + kredensial PPPoE). */}
            {isPppoe && (
              <>
                <DRow label="PPPoE username" value={
                  <PppoeUsername key={d.serial_number} username={d.pppoe_username ?? null} />
                } onEdit={() => onAction({ kind: "onu-mode" })} editBlockedReason={editBlocked} />
                <DRow label="PPPoE password" value={<PppoePassword key={d.serial_number} password={d.pppoe_password ?? null} isManager={isManager} />}
                      onEdit={() => onAction({ kind: "onu-mode" })} editBlockedReason={editBlocked} />
              </>
            )}
          </div>
        </Block>  );
}

export function OnuSpeedProfileCard(
  { d, onAction }:
  { d: DetailWithVlans; onAction: (state: OnuModalState) => void },
) {
  // Kolom mengikuti prototipe (Services, VLAN, Download, Upload, Aksi) sejauh
  // data asli mendukung: satu baris Internet dari profil yang terpasang dan
  // daftar VLAN layanan nyata. Baris Manajemen prototipe tidak dibuat karena
  // Nexfiber tidak punya profil manajemen per-ONU (nomor VLAN manajemen juga
  // tidak pernah di-hardcode di halaman ini).
  const vlanList = serviceVlans(d);
  const vlanText = vlanList && vlanList.length > 0
    ? vlanList.map((v) => v.vlan_id).join(", ")
    : null;
  /* OLT nonaktif menolak job speed profile 409 (putaran 282). */
  const speedBlocked = oltInactive(d) ? oltInactiveReason(oltDisplayName(d.olt_name, d.olt_host)) : undefined;
  const dnName = dash(d.download_profile_name);
  const upName = dash(d.upload_profile_name);
  /* Kurung nama device hanya untuk nama hasil bersih yang
     benar-benar ada (putaran 287): dash(null) lama membuat
     kurung berisi strip seolah strip adalah nama profil. */
  const dnDevName = cleanProfileName(d.line_profile_id);
  const upDevName = cleanProfileName(d.srv_profile_id);
  const dnDev = dash(dnDevName);
  const upDev = dash(upDevName);
  return (
      <Section label="Speed Profile" note="QoS rate limit" card id="profil">
        {/* Tanpa mb-2: tidak ada isi sesudah tabel di kartu ini,
            jadi margin itu hanya menambah 8px di atas bantalan
            bawah kartu (28/32px melawan token 20/24px)
            (putaran 137). */}
        {/* overscroll-x-contain lewat token tableScroll: geser
            mendatar yang mentok di tabel dalam kartu ini tidak
            merambat, gulir tegak tetap merambat ke halaman
            (keluhan pemilik 2026-12-09). */}
        <div className={tableScrollMd}>
          <table className={tblFixed}>
            <caption className="sr-only">ONU service list</caption>
            <thead>
              <tr>
                <th scope="col" className="w-[18%]">Services</th>
                <th scope="col" className="w-[14%]">VLAN</th>
                <th scope="col" className="w-[27%]">Download</th>
                <th scope="col" className="w-[27%]">Upload</th>
                <th scope="col" className="w-[14%] text-right">Actions</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="text-left align-middle font-medium text-ink">Internet</td>
                <td className="text-left align-middle text-muted">{vlanText ? <span className="font-mono-num">{vlanText}</span> : dashSr("no service VLAN")}</td>
                <td className="text-left align-middle">
                  {/* Nama profil membungkus utuh (putaran 211):
                      truncate + title lama menyembunyikan ujung
                      nama panjang dari sentuh dan keyboard;
                      speed dan nama device tetap utuh
                      sebaris dan turun baris bila perlu. */}
                  <span className={blockBreak}>
                  {/* Profil belum terpasang tampil strip redup
                      bersalinan sr-only (putaran 159, 211):
                      strip semibold tinta terbaca nama profil,
                      strip polos tidak terumumkan. */}
                  {d.download_profile_name ? <span className={strongInk}>{dnName}</span> : dashSr("profile not installed yet")}
                  {d.download_profile_kbps && !profileSpeedRedundant(dnName, d.download_profile_kbps) ? <span className="ml-2 text-xs whitespace-nowrap text-muted"><span aria-hidden>·</span> <span className="font-mono-num">{profileSpeedParts(d.download_profile_kbps).value}</span> {profileSpeedParts(d.download_profile_kbps).unit}</span> : null}
                  {dnDevName !== null && dnDev !== dnName && <span className="ml-2 font-mono-num text-xs break-words text-muted">({dnDev})</span>}
                  </span>
                </td>
                <td className="text-left align-middle">
                  <span className={blockBreak}>
                  {d.upload_profile_name ? <span className={strongInk}>{upName}</span> : dashSr("profile not installed yet")}
                  {d.upload_profile_kbps && !profileSpeedRedundant(upName, d.upload_profile_kbps) ? <span className="ml-2 text-xs whitespace-nowrap text-muted"><span aria-hidden>·</span> <span className="font-mono-num">{profileSpeedParts(d.upload_profile_kbps).value}</span> {profileSpeedParts(d.upload_profile_kbps).unit}</span> : null}
                  {upDevName !== null && upDev !== upName && <span className="ml-2 font-mono-num text-xs break-words text-muted">({upDev})</span>}
                  </span>
                </td>
                <td className="text-right">
                  <ConfigureLink label="Configure speed profile" disabled={!!speedBlocked} disabledReason={speedBlocked}
                                 onClick={() => onAction({ kind: "speed-profile" })} />
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        {/* Nama profil membungkus penuh di mobile dan desktop
            (putaran 211): truncate + title tidak punya jalan
            pulih di sentuh dan keyboard. */}
        {/* Bantalan inset p-5 setoken inset lain (Panel Port
            Fisik putaran 135, kartu sakelar Lanjutan) dan jarak
            kolom 16px: p-4 + gap-x-3 lama membuat inset mobile
            ini yang tersempit di Detail ONU, kolom Download dan
            Upload berdesakan di layar 390px (putaran 137).
            Radiusnya rounded-xl setoken kartu tabel lain,
            menyusul bantalan yang sudah disamakan (putaran 143). */}
        {/* Kolom sama lebar: gap-x-4 lama menggeser pembatas
            dari tengah karena kolom kanan ber-pl-4; kiri kini
            pr-4 dan gap 0 (putaran 163). */}
        <div className={`grid grid-cols-2 gap-x-0 ${insetPanel} md:hidden`}>
          {/* Kepala layanan seperti kartu LAN/SSID mobile (nama kiri,
              Set kanan): inset lama langsung Download/Upload tanpa
              nama layanan, jadi baris Internet tabel desktop hilang
              di ponsel (putaran 477). */}
          <div className="col-span-2 mb-3 flex items-center justify-between gap-3">
            <p className="font-medium text-ink">Internet</p>
            <ConfigureLink label="Configure speed profile" disabled={!!speedBlocked} disabledReason={speedBlocked}
                           onClick={() => onAction({ kind: "speed-profile" })} />
          </div>
          <div className="min-w-0 pr-4">
            <p className={mutedTextXs}>Download</p>
            <p className="break-words font-medium text-ink">{d.download_profile_name ? dnName : dashSr("profile not installed yet")}</p>
            {d.download_profile_kbps && !profileSpeedRedundant(dnName, d.download_profile_kbps) ? <p className={`break-words ${mutedTextXs}`}><span className="font-mono-num">{profileSpeedParts(d.download_profile_kbps).value}</span> {profileSpeedParts(d.download_profile_kbps).unit}</p> : null}
            {dnDevName !== null && dnDev !== dnName && <p className={`break-words font-mono-num ${mutedTextXs}`}>({dnDev})</p>}
          </div>
          {/* border-line eksplisit: border-l polos mewarisi warna
              teks di Tailwind v4 sehingga pembatasnya sekuat tinta,
              bukan garis rambut keluarga lain (putaran 113). */}
          <div className="min-w-0 border-l border-line pl-4">
            <p className={mutedTextXs}>Upload</p>
            <p className="break-words font-medium text-ink">{d.upload_profile_name ? upName : dashSr("profile not installed yet")}</p>
            {d.upload_profile_kbps && !profileSpeedRedundant(upName, d.upload_profile_kbps) ? <p className={`break-words ${mutedTextXs}`}><span className="font-mono-num">{profileSpeedParts(d.upload_profile_kbps).value}</span> {profileSpeedParts(d.upload_profile_kbps).unit}</p> : null}
            {upDevName !== null && upDev !== upName && <p className={`break-words font-mono-num ${mutedTextXs}`}>({upDev})</p>}
          </div>
          <div className="col-span-2 mt-3">
            <span className={`min-w-0 [overflow-wrap:anywhere] ${mutedTextXs}`}>VLAN {vlanText ? <span className="font-mono-num">{vlanText}</span> : dashSr("no service VLAN")}</span>
          </div>
        </div>
      </Section>  );
}
