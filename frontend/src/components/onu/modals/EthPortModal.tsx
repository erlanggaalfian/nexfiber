/** Configure ethernet port eth_0/N — acuan `configureNetworkPort`.
 *  `Allowed VLANs` hanya untuk mode Trunk/Hybrid (persis acuan). */
import { useState, type ReactNode } from "react";
import { serviceVlanOptions, type OnuConfigOptions } from "../../../lib/onuActions";
import { ETH_DHCP_OPTIONS, ETH_MODE_OPTIONS, ethDhcpLabel, ethModeLabel } from "../../data";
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
  { port, options, optionsState, current, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy }:
  SupportErrProps & {
    port: number;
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
  const init = {
    enabled: current?.enabled ?? true,
    mode: current?.mode ?? "lan",
    vlan: current?.vlan_id != null ? String(current.vlan_id) : "",
    allowed: [...(current?.allowed_vlans ?? [])].sort((a, b) => a - b),
    dhcp: current?.dhcp ?? "none",
  };
  const [enabled, setEnabled] = useState<"on" | "off">(init.enabled ? "on" : "off");
  const [mode, setMode] = useState(init.mode);
  const [vlan, setVlan] = useState(init.vlan);
  const [allowed, setAllowed] = useState<number[]>(init.allowed);
  const [dhcp, setDhcp] = useState(init.dhcp);
  const vlanList = serviceVlanOptions(options);
  const optionsPending = optionsState?.isPending ?? false;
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
  const changed = (enabled === "on") !== init.enabled || mode !== init.mode || vlan !== init.vlan
    || allowed.join(",") !== init.allowed.join(",") || dhcp !== init.dhcp;
  /* VLAN tersimpan yang hilang dari daftar (terhapus dari master
     OLT atau berubah tipe) tidak boleh tampil sebagai "Select a
     VLAN…" sementara nilainya tetap terkirim sesudah perubahan
     lain: select mengaku kosong padahal VLAN itu yang ditulis
     ulang (kelas cacat opsi cadangan putaran 258). Opsi cadangan
     menampilkannya apa adanya dan Save mati sampai VLAN aktif
     dipilih, pola modal tipe ONU. */
  const vlanStale = !optionsPending && vlan !== "" && !vlanList.some((v) => String(v.number) === vlan);
  /* Allowed VLAN tersimpan yang hilang dari daftar (terhapus,
     nonaktif, atau berubah jadi management) ditolak backend
     per nomor tanpa pengecualian nilai lama: tampilkan
     sebagai baris tercentang yang bisa dilepas dan tahan
     Save sampai dilepas, bukan ikut terkirim menjadi 422
     umum (putaran 271). */
  const staleAllowed = !optionsPending && showAllowed
    ? allowed.filter((n) => !vlanList.some((v) => v.number === n)) : [];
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
    || (showAllowed && allowed.length === 0) || staleAllowed.length > 0 || allowedTooMany
    || modeUnknown || dhcpUnknown || optionsPending;
  const modeLabel = ethModeLabel(init.mode);
  const curModeLabel = ethModeLabel(mode);
  // Alasan Simpan mati tampil di bawah isian penyebabnya, pola yang sama
  // dengan popup WiFi dan Field settings.
  const vlanError = usesVlan && vlanStale
    ? `VLAN ${vlan} is no longer available on this OLT. Select another VLAN.`
    : changed && vlanRequired && vlan === ""
      ? `${curModeLabel} mode requires selecting a VLAN.` : undefined;
  const allowedError = staleAllowed.length > 0
    ? `VLAN ${staleAllowed.join(", ")} is no longer available on this OLT. Uncheck it before saving.`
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
                supported={supported} note={note} busy={busy} error={error} onClose={onClose} supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy}
                dirty={changed}
                disabled={disabled}
                onSubmit={() => onSubmit({
                  port, enabled: enabled === "on", mode,
                  vlan_id: usesVlan && vlan !== "" ? Number(vlan) : null,
                  allowed_vlans: showAllowed ? allowed : [],
                  dhcp,
                })}>
      <div className="mb-3.5">
        {current ? (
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
                  ariaDescribedBy={optionsPending || optionsState?.error ? "eth-vlan-note" : undefined}>
            {vlan !== "" && !vlanList.some((v) => String(v.number) === vlan) && (
              <option value={vlan}>{vlan} {optionsPending ? "(loading)" : "(saved)"}</option>
            )}
            {vlanList.map((v) => <option key={v.number} value={v.number}>{v.number} - {v.name}</option>)}
          </Select>
          <FilterStateNote id="eth-vlan-note" loading={optionsPending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="VLAN" />
        </Row>
      )}
      {showAllowed && (
        <Row label="Allowed VLANs" error={allowedError}>
          <VlanMulti label="Allowed VLANs" options={vlanList} value={allowed} onChange={setAllowed} loading={optionsPending} staleRemovable />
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
