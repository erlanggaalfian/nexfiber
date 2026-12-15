/** Configure ethernet port eth_0/N — acuan `configureNetworkPort`.
 *  `Allowed VLANs` hanya untuk mode Trunk/Hybrid (persis acuan). */
import { useState, type ReactNode } from "react";
import { serviceVlanOptions, vlanNoEgressReason, type OnuConfigOptions } from "../../../lib/onuActions";
import { ETH_DHCP_OPTIONS, ETH_MODE_OPTIONS, NoticeBanner, ethDhcpLabel, ethModeLabel , vlanOptionLabel } from "../../data";
import { FilterStateNote, inkText } from "../../crud";
import { Help, ModalShell, Radios, Row, Select, VlanMulti, type OptionsState, type SupportErrProps } from "./ModalShell";
import { DASH } from "../detail/shared";

export type EthPortBody = {
  port: number; enabled: boolean; mode: string; vlan_id: number | null;
  allowed_vlans: number[]; dhcp: string;
};

const MODES = ETH_MODE_OPTIONS;
const DHCP = ETH_DHCP_OPTIONS;

/** Konfigurasi port saat ini — opsional karena backend saat ini TIDAK
 *  mengirimnya (halaman detail menulis "Belum dibaca" untuk port). Bila
 *  `current` tidak ada, form dibuka dengan nilai baru + ringkasan jujur
 *  "belum dibaca", bukan dengan klaim bahwa default itu konfigurasi saat ini. */
export type EthPortCurrent = {
  enabled?: boolean; mode?: string | null; vlan_id?: number | null;
  allowed_vlans?: number[]; dhcp?: string;
};

export function EthPortModal(
  { port, options, optionsState, installedVlans, current, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy, blockedReason }:
  SupportErrProps & {
    port: number;
    /** VLAN terpasang/primer ONU ini: tetap boleh dipilih walau
     *  `has_egress` false, karena gerbang eth/wifi backend
     *  menghitung pemakaian ONU ini sendiri (putaran 280). */
    installedVlans?: number[];
    link?: string | null; // Dipertahankan untuk kompatibilitas pemanggil; tidak ada
    // sumber status link di halaman ini, jadi baris Link dihapus (selalu "—").
    options: OnuConfigOptions | undefined;
    optionsState?: OptionsState;
    current?: EthPortCurrent;
    supported: boolean | null;
    note?: string | null;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    subtitle?: ReactNode;
    onClose: () => void;
    onSubmit: (body: EthPortBody) => void;
  },
) {
  /* Baseline dibekukan saat modal dibuka (putaran 283):
     refetch latar tidak menggeser dirty port ini. */
  const [init] = useState(() => ({
    enabled: current?.enabled ?? true,
    mode: current?.mode ?? "lan",
    vlan: current?.vlan_id != null ? String(current.vlan_id) : "",
    allowed: [...(current?.allowed_vlans ?? [])].sort((a, b) => a - b),
    dhcp: current?.dhcp ?? "none",
  }));
  const [hadCurrent] = useState(() => current !== undefined);
  const [enabled, setEnabled] = useState<"on" | "off">(init.enabled ? "on" : "off");
  const [mode, setMode] = useState(init.mode);
  const [vlan, setVlan] = useState(init.vlan);
  const [allowed, setAllowed] = useState<number[]>(init.allowed);
  const [dhcp, setDhcp] = useState(init.dhcp);
  const vlanList = serviceVlanOptions(options);
  /* Pengecualian egress: VLAN terpasang/primer ONU ini plus
     VLAN yang sedang dipakai port ini (nilai tersimpan tidak
     boleh terkunci oleh gerbang penambahan, putaran 280). */
  const egressExempt = [...(installedVlans ?? []),
    ...(init.vlan !== "" ? [Number(init.vlan)] : []), ...init.allowed];
  const vlanOptions = vlanList.map((v) => ({ ...v, blockedReason: vlanNoEgressReason(v, egressExempt) }));
  const optionsPending = optionsState?.isPending ?? false;
  /* Muatan pilihan gagal bukan bukti VLAN hilang: vonis
     basi hanya dari daftar termuat tanpa galat, galat
     menahan sebagai belum terverifikasi (putaran 313,
     pola optionsLoaded modal Lokasi). */
  const optionsLoaded = options !== undefined && !optionsPending && !optionsState?.error;
  /* Daftar VLAN terpotong plafon juga bukan bukti VLAN hilang
     (putaran 321, pola typesTruncated modal tipe ONU): vonis
     basi hanya dari daftar utuh, nilai di luar baris termuat
     daftar terpotong dinilai belum terverifikasi. Backend
     config-options hari ini mengirim daftar VLAN utuh tanpa
     penanda ini, jadi penjaga ini menyelaraskan modal port
     dengan modal Lokasi/tipe sebelum plafon VLAN dipasang. */
  const vlansTruncated = options?.vlans_truncated === true;
  const optionsComplete = optionsLoaded && !vlansTruncated;
  const showAllowed = mode === "trunk" || mode === "hybrid";
  // Mode tag (LAN/Akses) dan hybrid wajib VLAN di backend; matikan Save sampai
  // dipilih, supaya submit tidak selalu ditolak backend. Modal ini menulis ulang
  // konfigurasi port dari nilai di bawah (konfigurasi saat ini tidak dibaca dari
  // device), jadi Save mati sampai ada perubahan — klik tanpa sengaja tidak boleh
  // membuka port dan mengubahnya ke tag/LAN. VLAN-ID hanya untuk mode yang
  // memakainya; trunk/transparent mengabaikannya di backend, jadi disembunyikan dan
  // tidak dikirim. Trunk/hybrid dengan allowed kosong juga ditolak backend (tidak
  // ada perintah hapus daftar lama yang terbukti), jadi wajib minimal satu.
  const vlanRequired = mode === "lan" || mode === "access" || mode === "hybrid";
  const usesVlan = vlanRequired;
  /* Berubah dinilai dari body efektif terkirim: LAN →
     Trunk (centang allowed) → kembali LAN lama mengantre
     job tulis ulang no-op karena allowed state berbeda
     padahal terkirim allowed_vlans kosong (putaran 281). */
  const buildBody = (s: { enabled: boolean; mode: string; vlan: string; allowed: number[]; dhcp: string }): EthPortBody => {
    const sUsesVlan = s.mode === "lan" || s.mode === "access" || s.mode === "hybrid";
    const sShowAllowed = s.mode === "trunk" || s.mode === "hybrid";
    return {
      port, enabled: s.enabled, mode: s.mode,
      vlan_id: sUsesVlan && s.vlan !== "" ? Number(s.vlan) : null,
      allowed_vlans: sShowAllowed ? [...s.allowed].sort((a, b) => a - b) : [],
      dhcp: s.dhcp,
    };
  };
  const body = buildBody({ enabled: enabled === "on", mode, vlan, allowed, dhcp });
  const changed = JSON.stringify(body) !== JSON.stringify(buildBody(init));
  /* Konflik suntingan bersamaan (putaran 289): konfigurasi
     hidup port berubah sejak modal dibuka. */
  const liveInit = {
    enabled: current?.enabled ?? true,
    mode: current?.mode ?? "lan",
    vlan: current?.vlan_id != null ? String(current.vlan_id) : "",
    allowed: [...(current?.allowed_vlans ?? [])].sort((a, b) => a - b),
    dhcp: current?.dhcp ?? "none",
  };
  const liveBody = JSON.stringify(buildBody(liveInit));
  const conflict = changed && liveBody !== JSON.stringify(buildBody(init)) && liveBody !== JSON.stringify(body);
  /* VLAN tersimpan yang hilang dari daftar (terhapus dari master
     OLT atau berubah tipe) tidak boleh tampil sebagai "Select a
     VLAN…" sementara nilainya tetap terkirim sesudah perubahan
     lain: select mengaku kosong padahal VLAN itu yang ditulis
     ulang (kelas cacat opsi cadangan putaran 258). Opsi cadangan
     menampilkannya apa adanya dan Save mati sampai VLAN aktif
     dipilih, pola modal tipe ONU. */
  const vlanStale = optionsComplete && vlan !== "" && !vlanList.some((v) => String(v.number) === vlan);
  const vlanUnverified = !optionsPending && vlan !== "" && !vlanList.some((v) => String(v.number) === vlan) && !vlanStale;
  /* Allowed VLAN tersimpan yang hilang dari daftar (terhapus,
     nonaktif, atau berubah jadi management) ditolak backend
     per nomor tanpa pengecualian nilai lama: tampilkan
     sebagai baris tercentang yang bisa dilepas dan tahan
     Save sampai dilepas, bukan ikut terkirim menjadi 422
     umum (putaran 271). */
  const staleAllowed = optionsComplete && showAllowed
    ? allowed.filter((n) => !vlanList.some((v) => v.number === n)) : [];
  const unverifiedAllowed = !optionsPending && showAllowed
    ? allowed.filter((n) => !vlanList.some((v) => v.number === n) && !staleAllowed.includes(n)) : [];
  /* VLAN terpilih tanpa egress (di luar pengecualian) ditolak
     backend: tahan Save beralasan, cerminan gerbang
     require_vlan_egress eth/wifi (putaran 280). Nilai
     tersimpan port ini termasuk pengecualian, jadi keadaan
     lama tidak terkunci. */
  const vlanNoEgress = !optionsPending && usesVlan && vlan !== ""
    && vlanOptions.some((v) => String(v.number) === vlan && v.blockedReason !== undefined);
  const allowedNoEgress = !optionsPending && showAllowed
    ? allowed.filter((n) => vlanOptions.some((v) => v.number === n && v.blockedReason !== undefined)) : [];
  /* validate_vlans backend: maksimum 32 (putaran 273). */
  const allowedTooMany = showAllowed && allowed.length > 32;
  /* Mode/DHCP tersimpan di luar daftar opsi (catatan lama
     sebelum daftar ini): radio/select mengaku tanpa pilihan
     sementara nilai itu tetap terkirim sesudah perubahan
     lain dan ditolak builder backend. Tahan Save sampai
     nilai dari daftar dipilih (putaran 271). */
  const modeUnknown = !MODES.some((m) => m.value === mode);
  const dhcpUnknown = !DHCP.some((d) => d.value === dhcp);
  const disabled = !changed || (vlanRequired && vlan === "") || (usesVlan && vlanStale)
    || (usesVlan && vlanUnverified) || vlanNoEgress || allowedNoEgress.length > 0
    || (showAllowed && allowed.length === 0) || staleAllowed.length > 0 || unverifiedAllowed.length > 0 || allowedTooMany
    || modeUnknown || dhcpUnknown || optionsPending;
  const modeLabel = ethModeLabel(init.mode);
  const curModeLabel = ethModeLabel(mode);
  // Alasan Simpan mati tampil di bawah isian penyebabnya, pola yang sama
  // dengan popup WiFi dan Field settings.
  const vlanError = usesVlan && vlanStale
    ? `VLAN ${vlan} is no longer available on this OLT. Select another VLAN.`
    : usesVlan && vlanUnverified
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
  const dhcpError = dhcpUnknown
    ? "The saved DHCP control is not recognized. Select one from the list." : undefined;
  const dhcpLabel = ethDhcpLabel(init.dhcp);

  return (
    <ModalShell title={`Configure Ethernet port eth_0/${port}`} icon={icon} subtitle={subtitle} action="Save" wide
                supported={supported} note={note} busy={busy} error={error} onClose={onClose} supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy} blockedReason={blockedReason}
                dirty={changed}
                disabled={disabled}
                onSubmit={() => onSubmit(body)}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <div className="mb-3.5">
        {hadCurrent ? (
          <p className={inkText}>Last written by Nexfiber: {init.enabled ? "Active" : "Inactive"} · {modeLabel} · VLAN {init.vlan === "" ? DASH : <span className="font-mono-num">{init.vlan}</span>} · DHCP {dhcpLabel}. This modal rewrites the port configuration from the values below.</p>
        ) : (
          <Help>The current configuration has not been read from the device yet. The values below are the new values that will be written, not the current configuration. Save becomes active after a change.</Help>
        )}
      </div>
      <Row label="Status">
        <Radios name={`eth-${port}-status`} value={enabled} onChange={setEnabled} autoFocus
                options={[{ value: "on", label: "Active" }, { value: "off", label: "Inactive" }]} />
      </Row>
      {/* Acuan memakai radio sebaris untuk 5 mode (bukan select). */}
      <Row label="Mode" error={modeError}>
        <Radios name={`eth-${port}-mode`} value={mode} onChange={setMode} options={MODES} />
      </Row>
      {usesVlan && (
        <Row label="VLAN-ID" error={vlanError}>
          <Select value={vlan} onChange={setVlan} placeholder="Select a VLAN…" label="VLAN-ID" mono disabled={optionsPending}
                  ariaDescribedBy={optionsPending || optionsState?.error || vlansTruncated ? "eth-vlan-note" : undefined}>
            {vlan !== "" && !vlanList.some((v) => String(v.number) === vlan) && (
              <option value={vlan}>{vlan} {optionsPending ? "(loading)" : "(saved)"}</option>
            )}
            {vlanOptions.map((v) => <option key={v.number} value={v.number} disabled={v.blockedReason !== undefined}>{vlanOptionLabel(v.number, v.name)}{v.blockedReason !== undefined ? " · no uplink port on this OLT yet" : ""}</option>)}
          </Select>
          <FilterStateNote id="eth-vlan-note" loading={optionsPending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="VLAN" truncated={vlansTruncated} />
        </Row>
      )}
      {showAllowed && (
        <Row label="Allowed VLANs" error={allowedError}>
          <VlanMulti label="Allowed VLANs" options={vlanOptions} value={allowed} onChange={setAllowed} loading={optionsPending} unverified={!optionsComplete} staleRemovable truncated={vlansTruncated || (options?.vlans ?? []).some((v) => v.is_management)} />
        </Row>
      )}
      <Row label="DHCP" error={dhcpError}>
        <Select value={dhcp} onChange={setDhcp} label="DHCP">
          {dhcpUnknown && <option value={dhcp} disabled>{dhcp} (saved)</option>}
          {DHCP.map((d) => <option key={d.value} value={d.value}>{d.label}</option>)}
        </Select>
      </Row>
    </ModalShell>
  );
}
