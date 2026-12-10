/** Update attached VLANs — acuan `updateVlans`: satu multiselect VLAN layanan.
 *  VLAN management tidak muncul (disaring `serviceVlanOptions`). */
import { useState, type ReactNode } from "react";
import { serviceVlanOptions, type OnuConfigOptions } from "../../../lib/onuActions";
import { Help, HelpPanel, ModalShell, Row, VlanMulti, type OptionsState, type SupportErrProps } from "./ModalShell";
import { pluralUnit } from "../../data";

export function AttachedVlansModal(
  { options, optionsState, current, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy }:
  SupportErrProps & {
    options: OnuConfigOptions | undefined;
    optionsState?: OptionsState;
    /** VLAN yang SUDAH terpasang di ONU (nomor device, dari `service_vlans` backend).
     *  Dipakai sebagai centang awal; lihat `attachedVlanNumbers` di OnuDetail. */
    current: number[];
    supported: boolean | null;
    note?: string | null;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    subtitle?: ReactNode;
    onClose: () => void;
    onSubmit: (vlans: number[]) => void;
  },
) {
  /** `current` dibaca sekali saat modal mount. Modal hanya dirender setelah detail ONU
   *  ada (halaman menampilkan skeleton sebelum itu), jadi nilainya sudah final — dan
   *  menyinkronkan ulang dari prop akan membuang centang yang sedang diubah operator
   *  setiap kali query detail refetch di latar. */
  const [vlans, setVlans] = useState<number[]>(current);
  /** VLAN terpasang yang TIDAK ada di daftar pilihan (management, atau belum terdaftar di
   *  master VLAN OLT). Tidak bisa dicentang/di-uncheck di sini, tapi tetap dikirim utuh:
   *  perintah backend menulis ulang seluruh `service-port`, jadi menghilangkannya = ikut
   *  menghapus layanan yang tidak pernah ditampilkan ke operator. */
  const shown = serviceVlanOptions(options);
  // Selama pilihan dimuat semua VLAN saat ini terbaca hidden
  // dan daftar terbaca kosong: keduanya palsu (putaran 125).
  const pending = optionsState?.isPending ?? false;
  const hidden = pending ? [] : vlans.filter((v) => !shown.some((o) => o.number === v));
  // Backend menolak daftar kosong ("Daftar VLAN tidak boleh kosong"): cegah di
  // sini dengan galat per isian, bukan Simpan aktif yang gagal sesudah dikirim.
  // Galat tampil selama ada pilihan yang bisa dicentang: ONU tanpa VLAN
  // awal pun tidak boleh menghadapi Simpan mati tanpa sebab.
  const empty = vlans.length === 0;
  /* validate_vlans backend: maksimum 32, termasuk VLAN
     tersembunyi yang dipertahankan (putaran 273). */
  const tooMany = vlans.length > 32;
  return (
    <ModalShell title="Update attached VLANs" icon={icon} subtitle={subtitle} action="Save" supported={supported} note={note} dirty={vlans.join(",") !== current.join(",")}
                disabled={empty || tooMany || vlans.join(",") === current.join(",") || pending}
                disabledReason={pending ? "Loading VLAN options…"
                  : shown.length === 0 ? "No service VLANs to select yet."
                  : tooMany ? "Select at most 32 VLANs."
                  : empty ? "Select at least one VLAN." : undefined}
                busy={busy} error={error} onClose={onClose} supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy} onSubmit={() => onSubmit(vlans)}>
      <Row label="VLAN" error={tooMany ? "Select at most 32 VLANs in total, including VLANs kept from the device." : empty && shown.length > 0 ? "Select at least one VLAN." : undefined}>
        <VlanMulti label="VLAN" options={shown} value={vlans} onChange={setVlans} autoFocus loading={pending} />
      </Row>
      {/* Acuan: catatan di panel penuh lebar di bawah multiselect, bukan hint kecil. */}
      <HelpPanel>
        <Help>Select all VLANs to be used on this ONU.</Help>
        {hidden.length > 0 && (
          <Help>
            {pluralUnit("VLAN", hidden.length)} {hidden.join(", ")} {hidden.length === 1 ? "remains" : "remain"} attached to the ONU and will be kept
            ({hidden.length === 1 ? "it" : "they"} cannot be changed here).
          </Help>
        )}
      </HelpPanel>
    </ModalShell>
  );
}
