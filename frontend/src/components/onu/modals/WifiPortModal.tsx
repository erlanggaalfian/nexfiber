/** Configure WiFi port wifi_0/N — acuan `configureWifiPort`.
 *  Encryption AES tetap (satu-satunya nilai pada acuan), password lewat tombol mata dan
 *  hanya di state lokal, "Clear WiFi port settings" memakai kind `wifi-clear`.
 *  Tidak ada field DHCP: tidak ada sintaks DHCP WiFi yang terbukti di repo, jadi field
 *  itu hanya akan dibuang diam-diam oleh backend kalau tetap ditampilkan. */
import { useState, type ReactNode } from "react";
import { serviceVlanOptions, vlanNoEgressReason, type OnuConfigOptions } from "../../../lib/onuActions";
import { ETH_MODE_OPTIONS, NoticeBanner, ethModeLabel , vlanOptionLabel } from "../../data";
import { FilterStateNote, inkText } from "../../crud";
import { ConfirmShell, Help, ModalShell, PasswordInput, Radios, Row, Select, VlanMulti, field, type OptionsState, type SupportErrProps } from "./ModalShell";
import { DASH } from "../detail/shared";
import { Button } from "../../ui/button";

export type WifiPortBody = {
  port: number; enabled: boolean; mode: string; vlan_id: number | null;
  allowed_vlans: number[]; ssid: string | null; auth_mode: string;
  password: string | null;
};

const MODES = ETH_MODE_OPTIONS.filter((m) => m.value !== "transparent");
// Tanpa opsi Terbuka: firmware tidak bisa menghapus auth WPA lama
// (backend menolak open), jadi opsi itu hanya akan mengklaim keadaan
// yang tidak pernah terjadi di device.
const AUTH = [
  { value: "wpa2", label: "WPA2" }, { value: "auto", label: "Automatic" },
];

/** Lihat EthPortCurrent: backend saat ini tidak mengirim konfigurasi port,
 *  jadi `current` opsional dan ringkasan "belum dibaca" dipakai bila tidak ada.
 *  Sandi tidak pernah di-prefill (tidak tersimpan di Nexfiber). */
export type WifiPortCurrent = {
  enabled?: boolean; mode?: string | null; vlan_id?: number | null;
  allowed_vlans?: number[]; ssid?: string | null; auth_mode?: string;
};

export function WifiPortModal(
  { port, options, optionsState, installedVlans, current, supported, note, clearSupported, busy, error, onClose, onSubmit, onClear, icon, subtitle, supportError, onRetrySupport, supportRetryBusy, blockedReason }:
  SupportErrProps & {
    port: number;
    /** VLAN terpasang/primer ONU ini: tetap boleh dipilih walau
     *  `has_egress` false (gerbang eth/wifi backend menghitung
     *  pemakaian ONU ini sendiri, putaran 280). */
    installedVlans?: number[];
    options: OnuConfigOptions | undefined;
    optionsState?: OptionsState;
    current?: WifiPortCurrent;
    supported: boolean | null;
    note?: string | null;
    clearSupported: boolean | null;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    subtitle?: ReactNode;
    onClose: () => void;
    onSubmit: (body: WifiPortBody) => void;
    onClear: (port: number) => void;
  },
) {
  /* Baseline dibekukan saat modal dibuka (putaran 283). */
  const [init] = useState(() => ({
    enabled: current?.enabled ?? true,
    mode: current?.mode ?? "lan",
    vlan: current?.vlan_id != null ? String(current.vlan_id) : "",
    allowed: [...(current?.allowed_vlans ?? [])].sort((a, b) => a - b),
    ssid: current?.ssid ?? "",
    // Catatan lama "open" tidak pernah nyata di device (auth WPA
    // lama tidak terhapus): mulai dari WPA2 supaya operator menulis
    // password baru yang benar-benar terpasang.
    auth: current?.auth_mode === "open" ? "wpa2" : (current?.auth_mode ?? "wpa2"),
  }));
  const [hadCurrent] = useState(() => current !== undefined);
  const [enabled, setEnabled] = useState<"on" | "off">(init.enabled ? "on" : "off");
  const [mode, setMode] = useState(init.mode);
  const [vlan, setVlan] = useState(init.vlan);
  const [allowed, setAllowed] = useState<number[]>(init.allowed);
  const [ssid, setSsid] = useState(init.ssid);
  const [auth, setAuth] = useState(init.auth);
  const [pass, setPass] = useState("");
  // Hapus setelan WiFi adalah aksi destruktif ke device: konfirmasi lewat
  // dialog ConfirmShell (satu kalimat dampak + Batal/Hapus), sama seperti
  // konfirmasi destruktif lain. Pola lama klik dua kali pada tombol yang sama
  // diganti karena mudah terklik tanpa membaca akibatnya.
  const [confirmClear, setConfirmClear] = useState(false);
  const vlanList = serviceVlanOptions(options);
  /* Pengecualian egress sama dengan modal Eth: VLAN
     terpasang/primer ONU ini plus nilai tersimpan port ini
     tidak terkunci gerbang penambahan (putaran 280). */
  const egressExempt = [...(installedVlans ?? []),
    ...(init.vlan !== "" ? [Number(init.vlan)] : []), ...init.allowed];
  const vlanOptions = vlanList.map((v) => ({ ...v, blockedReason: vlanNoEgressReason(v, egressExempt) }));
  const optionsPending = optionsState?.isPending ?? false;
  /* Muatan pilihan gagal bukan bukti VLAN hilang: vonis
     basi hanya dari daftar termuat tanpa galat, galat
     menahan sebagai belum terverifikasi (putaran 313,
     pola Eth dan optionsLoaded modal Lokasi). */
  const optionsLoaded = options !== undefined && !optionsPending && !optionsState?.error;
  /* Daftar VLAN terpotong plafon juga bukan bukti VLAN hilang
     (putaran 321, pola modal Eth dan tipe ONU): vonis basi
     hanya dari daftar utuh, nilai di luar baris termuat
     daftar terpotong dinilai belum terverifikasi. */
  const vlansTruncated = options?.vlans_truncated === true;
  const optionsComplete = optionsLoaded && !vlansTruncated;
  const showAllowed = mode === "trunk" || mode === "hybrid";
  const text = (v: string) => (v.trim() === "" ? null : v.trim());
  // Sama seperti Eth: mode tag/hybrid wajib VLAN, dan password wajib untuk WPA2/Auto
  // (backend menolak password kosong — tidak ada "pertahankan sandi lama" karena sandi
  // lama tidak tersimpan di Nexfiber). Modal ini juga menulis ulang konfigurasi port
  // dari nilai di bawah, bukan hanya field yang diubah, jadi Save mati sampai ada
  // perubahan. Validasi disamakan dengan backend: SSID 1-32 karakter tanpa " dan ?,
  // sandi 8-63 byte tanpa spasi/kutip/?. SSID wajib menurut
  // builder (validate_ssid menolak kosong): SSID selalu
  // dikirim, tidak ada "SSID lama dipertahankan" (putaran 273).
  const vlanRequired = mode === "lan" || mode === "access" || mode === "hybrid";
  /* Cermin validate_ssid backend: sesudah trim 1-32 byte
     UTF-8, tanpa kontrol, tanpa whitespace selain spasi
     biasa, tanpa kutip dan tanda tanya (putaran 273). */
  const ssidTrim = ssid.trim();
  const ssidBad = ssidTrim === "" || ssidTrim.length > 32
    || new TextEncoder().encode(ssidTrim).length > 32
    || /["?]/.test(ssidTrim) || /[\u0000-\u001f\u007f]/.test(ssidTrim)
    || /\s/.test(ssidTrim.replace(/ /g, ""));
  /* Cermin validate_wpa_key: minimal 8 karakter, maksimal
     63 byte UTF-8, tanpa whitespace, kutip, tanda tanya,
     atau kontrol (putaran 273). */
  const passBad = pass !== ""
    && ([...pass].length < 8 || new TextEncoder().encode(pass).length > 63
      || /\s/.test(pass) || pass.includes("?") || pass.includes('"')
      || /[\u0000-\u001f\u007f]/.test(pass));
  /* Berubah dinilai dari body efektif terkirim (SSID
     ter-trim, allowed hanya mode trunk/hybrid, VLAN
     hanya mode yang memakainya): perbandingan state
     mentah lama mengantre job tulis ulang no-op, mis.
     SSID ditambah spasi tepi atau allowed diubah lalu
     mode kembali LAN (putaran 281). */
  const buildBody = (s: { enabled: boolean; mode: string; vlan: string; allowed: number[]; ssid: string; auth: string; pass: string }): WifiPortBody => {
    const sVlanRequired = s.mode === "lan" || s.mode === "access" || s.mode === "hybrid";
    const sShowAllowed = s.mode === "trunk" || s.mode === "hybrid";
    return {
      port, enabled: s.enabled, mode: s.mode,
      vlan_id: sVlanRequired && s.vlan !== "" ? Number(s.vlan) : null,
      allowed_vlans: sShowAllowed ? [...s.allowed].sort((a, b) => a - b) : [],
      ssid: text(s.ssid), auth_mode: s.auth,
      password: text(s.pass),
    };
  };
  const body = buildBody({ enabled: enabled === "on", mode, vlan, allowed, ssid, auth, pass });
  const changed = JSON.stringify(body) !== JSON.stringify(buildBody({ ...init, pass: "" }));
  /* Konflik suntingan bersamaan (putaran 289). */
  const liveInit = {
    enabled: current?.enabled ?? true,
    mode: current?.mode ?? "lan",
    vlan: current?.vlan_id != null ? String(current.vlan_id) : "",
    allowed: [...(current?.allowed_vlans ?? [])].sort((a, b) => a - b),
    ssid: current?.ssid ?? "",
    auth: current?.auth_mode === "open" ? "wpa2" : (current?.auth_mode ?? "wpa2"),
  };
  const liveBody = JSON.stringify(buildBody({ ...liveInit, pass: "" }));
  const conflict = changed && liveBody !== JSON.stringify(buildBody({ ...init, pass: "" })) && liveBody !== JSON.stringify(body);
  /* VLAN tersimpan di luar daftar opsi: pola modal port Eth
     (putaran 261) — opsi cadangan menampilkannya apa adanya
     dan Save mati sampai VLAN aktif dipilih, bukan select
     mengaku "Select a VLAN…" sementara nilai lama terkirim. */
  const vlanStale = optionsComplete && vlan !== "" && !vlanList.some((v) => String(v.number) === vlan);
  const vlanUnverified = !optionsPending && vlan !== "" && !vlanList.some((v) => String(v.number) === vlan) && !vlanStale;
  /* SSID selalu dikirim dan builder mewajibkannya, jadi
     SSID tersimpan yang melanggar aturan tulis ikut
     menahan Save dengan galat terlihat sesudah perubahan
     apa pun: mengirimnya ulang pasti ditolak backend
     (putaran 273). */
  const ssidBlocked = ssidBad;
  /* Allowed VLAN basi dan mode/auth tersimpan di luar daftar
     opsi ditahan seperti modal Eth: backend menolaknya per
     nomor/nilai tanpa pengecualian nilai lama, dan baris
     basi VlanMulti membuatnya bisa dilepas (putaran 271). */
  const staleAllowed = optionsComplete && showAllowed
    ? allowed.filter((n) => !vlanList.some((v) => v.number === n)) : [];
  const unverifiedAllowed = !optionsPending && showAllowed
    ? allowed.filter((n) => !vlanList.some((v) => v.number === n) && !staleAllowed.includes(n)) : [];
  /* VLAN terpilih tanpa egress di luar pengecualian ditolak
     backend: tahan Save beralasan (putaran 280, pola Eth). */
  const vlanNoEgress = !optionsPending && vlanRequired && vlan !== ""
    && vlanOptions.some((v) => String(v.number) === vlan && v.blockedReason !== undefined);
  const allowedNoEgress = !optionsPending && showAllowed
    ? allowed.filter((n) => vlanOptions.some((v) => v.number === n && v.blockedReason !== undefined)) : [];
  /* validate_vlans backend: maksimum 32 (putaran 273). */
  const allowedTooMany = showAllowed && allowed.length > 32;
  const modeUnknown = !MODES.some((m) => m.value === mode);
  const authUnknown = !AUTH.some((a) => a.value === auth);
  const disabled = !changed || ssidBlocked || passBad
    || (vlanRequired && vlan === "") || (vlanRequired && vlanStale) || (vlanRequired && vlanUnverified) || vlanNoEgress || allowedNoEgress.length > 0 || (showAllowed && allowed.length === 0)
    || staleAllowed.length > 0 || unverifiedAllowed.length > 0 || allowedTooMany || modeUnknown || authUnknown
    || pass.trim() === "" || optionsPending;
  const modeLabel = ethModeLabel(init.mode);
  const curModeLabel = ethModeLabel(mode);
  // Alasan Simpan mati tampil di bawah isian penyebabnya (pola Field
  // settings), bukan mati diam-diam: operator tahu yang harus diperbaiki.
  const vlanError = vlanRequired && vlanStale
    ? `VLAN ${vlan} is no longer available on this OLT. Select another VLAN.`
    : vlanRequired && vlanUnverified
      ? vlansTruncated ? `The VLAN list is incomplete, so VLAN ${vlan} could not be verified yet. Select a loaded VLAN.` : `VLAN ${vlan} could not be verified yet. Try again to reload the VLAN options.`
    : vlanNoEgress
      ? `VLAN ${vlan} has no uplink port on this OLT yet. Select another VLAN.`
      : changed && vlanRequired && vlan === ""
        ? `${curModeLabel} mode requires selecting a VLAN.` : undefined;
  const allowedError = staleAllowed.length > 0
    ? `VLAN ${staleAllowed.join(", ")} is no longer available on this OLT. Uncheck it before saving.`
    : unverifiedAllowed.length > 0
      ? vlansTruncated ? `The VLAN list is incomplete, so VLAN ${unverifiedAllowed.join(", ")} could not be verified yet. Uncheck it before saving, or keep it and save after the full list loads.` : `VLAN ${unverifiedAllowed.join(", ")} could not be verified yet. Try again to reload the VLAN options, or uncheck it before saving.`
    : allowedNoEgress.length > 0
      ? `VLAN ${allowedNoEgress.join(", ")} has no uplink port on this OLT yet. Uncheck it before saving.`
    : allowedTooMany ? "Select at most 32 allowed VLANs."
    : changed && showAllowed && allowed.length === 0
      ? "Select at least one allowed VLAN." : undefined;
  const modeError = modeUnknown
    ? "The saved mode is not recognized. Select a mode from the list." : undefined;
  const authError = authUnknown
    ? "The saved authentication mode is not recognized. Select WPA2 or Automatic." : undefined;
  // SSID tersimpan yang melanggar aturan tulis tidak langsung
  // digalati sebelum operator mengubahnya (putaran 253).
  const ssidError = ssidBad && changed
    ? "SSID is required and must be 1 to 32 bytes, without question marks, quotes, tabs, or control characters." : undefined;
  // Galat password tampil sesudah isian password disentuh: perubahan
  // lain (mis. SSID) lama langsung menuduh password kosong sebelum
  // operator sampai ke isian itu (putaran 253). Petunjuk isian dan
  // keadaan Simpan mati tetap menyebut syaratnya.
  const [passTouched, setPassTouched] = useState(false);
  const passError = !passTouched ? undefined
    : passBad
      ? "Password must be at least 8 characters and at most 63 bytes, without spaces, quotes, or question marks."
      : changed && pass.trim() === "" ? "Password is required for WPA2/Automatic." : undefined;

  return (
    <>
    <ModalShell title={`Configure WiFi port wifi_0/${port}`} icon={icon} subtitle={subtitle} action="Save"
                supported={supported} note={note} busy={busy} error={error} onClose={onClose} supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy} blockedReason={blockedReason}
                dirty={changed}
                disabled={disabled}
                extra={
                  /* Dukungan hapus belum terbukti: tombol terhalang
                     berpenjelasan, klik membuka dialog yang menyebut
                     sebabnya, bukan mati diam. */
                  <Button size="md" variant="danger"
                          blocked={clearSupported !== true && !busy} disabled={busy}
                          aria-label={clearSupported !== true ? "Clear WiFi settings: cannot be run yet, see the explanation" : undefined}
                          onClick={() => setConfirmClear(true)}>
                    Clear WiFi settings
                  </Button>
                }
                onSubmit={() => onSubmit(body)}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <div className="mb-3.5">
        {hadCurrent ? (
          <p className={inkText}>Last written by Nexfiber: {init.enabled ? "Active" : "Inactive"} · {modeLabel} · VLAN {init.vlan === "" ? DASH : <span className="font-mono-num">{init.vlan}</span>} · SSID {init.ssid === "" ? DASH : <span className="font-mono-num">{init.ssid}</span>}. This modal rewrites the port configuration from the values below.</p>
        ) : (
          <Help>The current configuration has not been read from the device yet. The values below are the new values that will be written, not the current configuration. Save becomes active after a change.</Help>
        )}
      </div>
      <Row label="Status">
        <Radios name={`wifi-${port}-status`} value={enabled} onChange={setEnabled} autoFocus
                options={[{ value: "on", label: "Active" }, { value: "off", label: "Inactive" }]} />
      </Row>
      {/* Acuan memakai radio sebaris untuk 4 mode WiFi (bukan select). */}
      <Row label="Mode" error={modeError}>
        <Radios name={`wifi-${port}-mode`} value={mode} onChange={setMode} options={MODES} />
      </Row>
      {vlanRequired && (
        <Row label="VLAN-ID" error={vlanError}>
          <Select value={vlan} onChange={setVlan} placeholder="Select a VLAN…" label="VLAN-ID" mono disabled={optionsPending}
                  ariaDescribedBy={optionsPending || optionsState?.error || vlansTruncated ? "wifi-vlan-note" : undefined}>
            {vlan !== "" && !vlanList.some((v) => String(v.number) === vlan) && (
              <option value={vlan}>{vlan} {optionsPending ? "(loading)" : "(saved)"}</option>
            )}
            {vlanOptions.map((v) => <option key={v.number} value={v.number} disabled={v.blockedReason !== undefined}>{vlanOptionLabel(v.number, v.name)}{v.blockedReason !== undefined ? " · no uplink port on this OLT yet" : ""}</option>)}
          </Select>
          <FilterStateNote id="wifi-vlan-note" loading={optionsPending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="VLAN" truncated={vlansTruncated} />
        </Row>
      )}
      {showAllowed && (
        <Row label="Allowed VLANs" error={allowedError}>
          <VlanMulti label="Allowed VLANs" options={vlanOptions} value={allowed} onChange={setAllowed} loading={optionsPending} unverified={!optionsComplete} staleRemovable truncated={vlansTruncated || (options?.vlans ?? []).some((v) => v.is_management)} />
        </Row>
      )}
      <Row label="SSID" hint="Required. 1 to 32 bytes, without quotes, question marks, or control characters." error={ssidError}>
        <input className={field} value={ssid} aria-label="SSID" spellCheck={false} autoComplete="off" autoCapitalize="none" autoCorrect="off"
               onChange={(e) => setSsid(e.target.value)} />
      </Row>
      {ssid.includes(" ") && (
        <div className="mb-3.5">
          <Help warn>An SSID with spaces may be truncated in the OLT CLI (commands are space-separated).</Help>
        </div>
      )}
      <Row label="Authentication mode" error={authError}
           hint={<Help>AES encryption. Authentication capabilities have not been reported by the ONU yet.</Help>}>
        <Select value={auth} onChange={setAuth} label="Authentication mode">
          {authUnknown && <option value={auth} disabled>{auth} (saved)</option>}
          {AUTH.map((a) => <option key={a.value} value={a.value}>{a.label}</option>)}
        </Select>
      </Row>
      {current?.auth_mode === "open" && (
        <div className="mb-3.5">
          <Help warn>The old Open record is not real: the old WPA auth on the device was never removed. Save with WPA2 or Automatic and a new password.</Help>
        </div>
      )}
      {(
        <Row label="New Password" hint="Required for WPA2/Automatic, 8 to 63 characters." error={passError}>
          <PasswordInput label="WiFi Password" value={pass} onChange={(v) => { setPass(v); setPassTouched(true); }} />
        </Row>
      )}
    </ModalShell>
    {confirmClear && (
      <ConfirmShell guard title="Clear WiFi settings?"
                    body={clearSupported === true
                      ? `The WiFi settings for port wifi_0/${port} on the device will be cleared: the SSID, password, and port mode will be empty again. Customers connected to this SSID will be disconnected.`
                      : clearSupported === null
                        ? "Support for clearing WiFi settings is still loading. Wait a moment, then try again."
                        : "Clearing WiFi settings is not supported for this ONU yet: the clear syntax has not been verified on the device, so the settings are not changed from here."}
                    action="Clear settings" busy={busy} error={error}
                    /* Dukungan memuat dan belum terbukti sudah
                       kalimat badan, sebab kaki yang sama
                       dibuang (putaran 594). */
                    disabled={clearSupported !== true}
                    onClose={() => setConfirmClear(false)}
                    onConfirm={() => onClear(port)} />
    )}
    </>
  );
}
