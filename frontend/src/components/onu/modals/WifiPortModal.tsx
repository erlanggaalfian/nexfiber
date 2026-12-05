/** Configure WiFi port wifi_0/N — acuan `configureWifiPort`.
 *  Encryption AES tetap (satu-satunya nilai pada acuan), password lewat tombol mata dan
 *  hanya di state lokal, "Clear WiFi port settings" memakai kind `wifi-clear`.
 *  Tidak ada field DHCP: tidak ada sintaks DHCP WiFi yang terbukti di repo, jadi field
 *  itu hanya akan dibuang diam-diam oleh backend kalau tetap ditampilkan. */
import { useState, type ReactNode } from "react";
import { serviceVlanOptions, type OnuConfigOptions } from "../../../lib/onuActions";
import { ETH_MODE_OPTIONS, ethModeLabel } from "../../data";
import { ConfirmShell, Help, ModalShell, PasswordInput, Radios, Row, Select, VlanMulti, field } from "./ModalShell";
import { Button } from "../../ui/button";

export type WifiPortBody = {
  port: number; enabled: boolean; mode: string; vlan_id: number | null;
  allowed_vlans: number[]; ssid: string | null; auth_mode: string;
  password: string | null;
};

const MODES = ETH_MODE_OPTIONS.filter((m) => m.value !== "transparent");
// Tanpa opsi Terbuka: firmware tidak bisa menghapus auth WPA lama
// (backend menolak open), jadi opsi itu hanya akan mengklaim keadaan
// yang tidak pernah terjadi di perangkat.
const AUTH = [
  { value: "wpa2", label: "WPA2" }, { value: "auto", label: "Otomatis" },
];

/** Lihat EthPortCurrent: backend saat ini tidak mengirim konfigurasi port,
 *  jadi `current` opsional dan ringkasan "belum dibaca" dipakai bila tidak ada.
 *  Sandi tidak pernah di-prefill (tidak tersimpan di Nexfiber). */
export type WifiPortCurrent = {
  enabled?: boolean; mode?: string | null; vlan_id?: number | null;
  allowed_vlans?: number[]; ssid?: string | null; auth_mode?: string;
};

export function WifiPortModal(
  { port, options, current, supported, note, clearSupported, busy, error, onClose, onSubmit, onClear, icon, subtitle }:
  {
    port: number;
    options: OnuConfigOptions | undefined;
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
  const init = {
    enabled: current?.enabled ?? true,
    mode: current?.mode ?? "lan",
    vlan: current?.vlan_id != null ? String(current.vlan_id) : "",
    allowed: [...(current?.allowed_vlans ?? [])].sort((a, b) => a - b),
    ssid: current?.ssid ?? "",
    // Catatan lama "open" tidak pernah nyata di perangkat (auth WPA
    // lama tidak terhapus): mulai dari WPA2 supaya operator menulis
    // kata sandi baru yang benar-benar terpasang.
    auth: current?.auth_mode === "open" ? "wpa2" : (current?.auth_mode ?? "wpa2"),
  };
  const [enabled, setEnabled] = useState<"on" | "off">(init.enabled ? "on" : "off");
  const [mode, setMode] = useState(init.mode);
  const [vlan, setVlan] = useState(init.vlan);
  const [allowed, setAllowed] = useState<number[]>(init.allowed);
  const [ssid, setSsid] = useState(init.ssid);
  const [auth, setAuth] = useState(init.auth);
  const [pass, setPass] = useState("");
  // Hapus setelan WiFi adalah aksi destruktif ke perangkat: konfirmasi lewat
  // dialog ConfirmShell (satu kalimat dampak + Batal/Hapus), sama seperti
  // konfirmasi destruktif lain. Pola lama klik dua kali pada tombol yang sama
  // diganti karena mudah terklik tanpa membaca akibatnya.
  const [confirmClear, setConfirmClear] = useState(false);
  const vlanList = serviceVlanOptions(options);
  const showAllowed = mode === "trunk" || mode === "hybrid";
  const text = (v: string) => (v.trim() === "" ? null : v.trim());
  // Sama seperti Eth: mode tag/hybrid wajib VLAN, dan password wajib untuk WPA2/Auto
  // (backend menolak password kosong — tidak ada "pertahankan sandi lama" karena sandi
  // lama tidak tersimpan di Nexfiber). Modal ini juga menulis ulang konfigurasi port
  // dari nilai di bawah, bukan hanya field yang diubah, jadi Save mati sampai ada
  // perubahan. Validasi disamakan dengan backend: SSID 1-32 karakter tanpa " dan ?,
  // sandi 8-63 tanpa spasi dan ?. SSID kosong = SSID lama dipertahankan (builder hanya
  // mengirim perintah SSID bila ada), bukan dihapus — jadi jangan diklaim berubah.
  const vlanRequired = mode === "lan" || mode === "access" || mode === "hybrid";
  const ssidBad = ssid !== "" && (ssid.length > 32 || /["?]/.test(ssid) || /\s/.test(ssid.replace(/ /g, "")));
  const passBad = pass !== ""
    && (pass.length < 8 || pass.length > 63 || /\s/.test(pass) || pass.includes("?"));
  const changed = (enabled === "on") !== init.enabled || mode !== init.mode || vlan !== init.vlan
    || allowed.join(",") !== init.allowed.join(",") || ssid !== init.ssid || auth !== init.auth
    || pass !== "";
  const disabled = !changed || ssidBad || passBad
    || (vlanRequired && vlan === "") || (showAllowed && allowed.length === 0)
    || pass.trim() === "";
  const modeLabel = ethModeLabel(init.mode);
  const curModeLabel = ethModeLabel(mode);
  // Alasan Simpan mati tampil di bawah isian penyebabnya (pola Field
  // settings), bukan mati diam-diam: operator tahu yang harus diperbaiki.
  const vlanError = changed && vlanRequired && vlan === ""
    ? `Mode ${curModeLabel} wajib memilih VLAN.` : undefined;
  const allowedError = changed && showAllowed && allowed.length === 0
    ? "Pilih minimal satu VLAN yang diizinkan." : undefined;
  const ssidError = ssidBad
    ? "SSID maksimal 32 karakter, tanpa tanda tanya, kutip, dan spasi khusus." : undefined;
  const passError = passBad
    ? "Kata sandi harus 8 sampai 63 karakter, tanpa spasi dan tanda tanya."
    : changed && pass.trim() === "" ? "Kata sandi wajib diisi untuk WPA2/Otomatis." : undefined;

  return (
    <>
    <ModalShell title={`Konfigurasi port WiFi wifi_0/${port}`} icon={icon} subtitle={subtitle} action="Simpan"
                supported={supported} note={note} busy={busy} error={error} onClose={onClose}
                dirty={changed}
                disabled={disabled}
                extra={
                  /* Dukungan hapus belum terbukti: tombol terhalang
                     berpenjelasan, klik membuka dialog yang menyebut
                     sebabnya, bukan mati diam. */
                  <Button size="md" variant="danger"
                          blocked={clearSupported !== true && !busy} disabled={busy}
                          aria-label={clearSupported !== true ? "Hapus setelan WiFi: belum dapat dijalankan, lihat penjelasannya" : undefined}
                          onClick={() => setConfirmClear(true)}>
                    Hapus setelan WiFi
                  </Button>
                }
                onSubmit={() => onSubmit({
                  port, enabled: enabled === "on", mode,
                  vlan_id: vlanRequired && vlan !== "" ? Number(vlan) : null,
                  allowed_vlans: showAllowed ? allowed : [],
                  ssid: text(ssid), auth_mode: auth,
                  password: text(pass),
                })}>
      <div className="mb-3.5">
        {current ? (
          <Help>Terakhir ditulis Nexfiber: <span className="font-mono-num">{init.enabled ? "Aktif" : "Nonaktif"} · {modeLabel} · VLAN {init.vlan === "" ? "—" : init.vlan} · SSID {init.ssid === "" ? "—" : init.ssid}</span>. Modal ini menulis ulang konfigurasi port dari nilai di bawah.</Help>
        ) : (
          <Help>Konfigurasi saat ini belum dibaca dari perangkat. Nilai di bawah adalah nilai baru yang akan ditulis, bukan konfigurasi saat ini. Simpan aktif setelah ada perubahan.</Help>
        )}
      </div>
      <Row label="Status">
        <Radios name={`wifi-${port}-status`} value={enabled} onChange={setEnabled} autoFocus
                options={[{ value: "on", label: "Aktif" }, { value: "off", label: "Nonaktif" }]} />
      </Row>
      {/* Acuan memakai radio sebaris untuk 4 mode WiFi (bukan select). */}
      <Row label="Mode">
        <Radios name={`wifi-${port}-mode`} value={mode} onChange={setMode} options={MODES} />
      </Row>
      {vlanRequired && (
        <Row label="VLAN-ID" error={vlanError}>
          <Select value={vlan} onChange={setVlan} placeholder="Pilih VLAN…" label="VLAN-ID" mono>
            {vlanList.map((v) => <option key={v.number} value={v.number}>{v.number} - {v.name}</option>)}
          </Select>
        </Row>
      )}
      {showAllowed && (
        <Row label="Daftar VLAN yang diizinkan" error={allowedError}>
          <VlanMulti label="Daftar VLAN yang diizinkan" options={vlanList} value={allowed} onChange={setAllowed} />
        </Row>
      )}
      <Row label="SSID" hint="Kosong = SSID lama dipertahankan, bukan dihapus." error={ssidError}>
        <input className={field} value={ssid} aria-label="SSID" autoComplete="off" maxLength={32}
               onChange={(e) => setSsid(e.target.value)} />
      </Row>
      {ssid.includes(" ") && (
        <div className="mb-3.5">
          <Help warn>SSID berspasi bisa terpotong di CLI OLT (perintah dipisah spasi).</Help>
        </div>
      )}
      <Row label="Mode autentikasi"
           hint={<Help>Enkripsi AES. Kemampuan autentikasi belum dilaporkan oleh ONU.</Help>}>
        <Select value={auth} onChange={setAuth} label="Mode autentikasi">
          {AUTH.map((a) => <option key={a.value} value={a.value}>{a.label}</option>)}
        </Select>
      </Row>
      {current?.auth_mode === "open" && (
        <div className="mb-3.5">
          <Help warn>Catatan lama Terbuka tidak nyata: auth WPA lama di perangkat tidak pernah terhapus. Simpan dengan WPA2 atau Otomatis dan kata sandi baru.</Help>
        </div>
      )}
      {(
        <Row label="Kata sandi baru" hint="Wajib diisi untuk WPA2/Otomatis, 8 sampai 63 karakter." error={passError}>
          <PasswordInput label="Kata sandi WiFi" value={pass} onChange={setPass} />
        </Row>
      )}
    </ModalShell>
    {confirmClear && (
      <ConfirmShell guard title="Hapus setelan WiFi?"
                    body={clearSupported === true
                      ? `Setelan WiFi port wifi_0/${port} di perangkat dihapus: SSID, kata sandi, dan mode port kembali kosong. Pelanggan yang terhubung ke SSID ini akan terputus.`
                      : clearSupported === null
                        ? "Dukungan hapus setelan WiFi masih dimuat. Tunggu sebentar, lalu coba lagi."
                        : "Hapus setelan WiFi belum didukung untuk ONU ini: sintaks hapusnya belum terverifikasi di perangkat, jadi setelan tidak diubah dari sini."}
                    action="Hapus setelan" busy={busy} error={error}
                    disabled={clearSupported !== true}
                    disabledReason={clearSupported === null
                      ? "Dukungan hapus setelan WiFi masih dimuat"
                      : clearSupported !== true
                        ? "Sintaks hapus setelan WiFi belum terverifikasi di perangkat"
                        : undefined}
                    onClose={() => setConfirmClear(false)}
                    onConfirm={() => onClear(port)} />
    )}
    </>
  );
}
