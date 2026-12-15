/** Update attached VLANs — acuan `updateVlans`: satu multiselect VLAN layanan.
 *  VLAN management tidak muncul (disaring `serviceVlanOptions`). */
import { useState, type ReactNode } from "react";
import { serviceVlanOptions, vlanNoEgressReason, type OnuConfigOptions } from "../../../lib/onuActions";
import { Help, HelpPanel, ModalShell, Row, VlanMulti, type OptionsState, type SupportErrProps } from "./ModalShell";
import { FilterStateNote } from "../../crud";
import { NoticeBanner, pluralUnit } from "../../data";

export function AttachedVlansModal(
  { options, optionsState, current, indexRecorded, supported, note, busy, error, onClose, onSubmit, icon, subtitle, supportError, onRetrySupport, supportRetryBusy, blockedReason }:
  SupportErrProps & {
    options: OnuConfigOptions | undefined;
    optionsState?: OptionsState;
    /** VLAN yang SUDAH terpasang di ONU (nomor device, dari `service_vlans` backend).
     *  Dipakai sebagai centang awal; lihat `attachedVlanNumbers` di OnuDetail. */
    current: number[];
    /** Indeks service-port tercatat (`index_recorded` Detail ONU,
     *  putaran 280): false berarti backend menolak pengurangan
     *  VLAN sampai sinkron berikutnya mencatat indeksnya. */
    indexRecorded?: boolean;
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
  /* Baseline dirty/pengurangan dibekukan (putaran 283):
     refetch latar tidak menggeser perbandingan centang.
     Perbandingan sebagai himpunan terurut (putaran 285):
     urutan device yang tidak terurut lama membuat lepas
     lalu pasang kembali himpunan yang sama mengaktifkan
     Save untuk job no-op. */
  const [baseline] = useState<number[]>(() => [...current]);
  const sameSet = [...vlans].sort((a, b) => a - b).join(",") === [...baseline].sort((a, b) => a - b).join(",");
  /* Konflik suntingan bersamaan (putaran 289): daftar hidup
     berubah sejak modal dibuka dan pilihan operator berbeda
     dari daftar hidup itu. */
  const setKey = (xs: number[]) => [...xs].sort((a, b) => a - b).join(",");
  const conflict = !sameSet && setKey(current) !== setKey(baseline) && setKey(current) !== setKey(vlans);
  /** VLAN terpasang yang TIDAK ada di daftar pilihan (management, atau belum terdaftar di
   *  master VLAN OLT). Tidak bisa dicentang/di-uncheck di sini, tapi tetap dikirim utuh:
   *  perintah backend menulis ulang seluruh `service-port`, jadi menghilangkannya = ikut
   *  menghapus layanan yang tidak pernah ditampilkan ke operator. */
  const shown = serviceVlanOptions(options);
  // Selama pilihan dimuat semua VLAN saat ini terbaca hidden
  // dan daftar terbaca kosong: keduanya palsu (putaran 125).
  const pending = optionsState?.isPending ?? false;
  /* Muatan pilihan gagal juga bukan bukti daftar kosong atau
     VLAN tersembunyi: vonis hidden dan kosong hanya dari
     daftar yang benar-benar termuat tanpa galat, pola
     optionsLoaded modal Lokasi (putaran 313). Tanpa ini
     modal ini satu-satunya modal pilihan tanpa nota galat
     dan vonis "No service VLANs to select yet" tampil dari
     daftar yang gagal dimuat. */
  const optionsLoaded = options !== undefined && !pending && !optionsState?.error;
  /* Daftar terpotong plafon: VLAN terpasang di luar baris
     termuat belum tentu management/belum terdaftar, bisa
     saja di luar plafon (putaran 321, pola modal port).
     Ia tetap dipertahankan dan dikirim utuh seperti VLAN
     tersembunyi lain; yang berubah hanya vonis sebabnya. */
  const vlansTruncated = options?.vlans_truncated === true;
  const hidden = optionsLoaded ? vlans.filter((v) => !shown.some((o) => o.number === v)) : [];
  /* Gerbang egress penambahan (putaran 280): VLAN baru tanpa
     jalan keluar uplink ditolak backend, jadi opsinya mati
     beralasan di sini. VLAN yang sudah terpasang (`current`)
     dipertahankan backend tanpa syarat egress dan tetap bisa
     dilepas/dipilih ulang. */
  const shownOptions = shown.map((v) => ({ ...v, blockedReason: vlanNoEgressReason(v, baseline) }));
  const anyNoEgress = shownOptions.some((v) => v.blockedReason !== undefined);
  /* Opsi bisa berubah sesudah refetch selagi modal terbuka:
     VLAN yang tercentang saat egress-nya true lalu menjadi
     false tetap ditolak backend, jadi Save ikut tertahan. */
  const addedNoEgress = !optionsLoaded ? [] : vlans.filter((n) => !baseline.includes(n)
    && shown.some((v) => v.number === n && !v.has_egress));
  /* Gerbang pengurangan (putaran 280): backend menolak daftar
     yang jumlahnya lebih kecil dari terpasang bila indeks
     service-port belum tercatat (`index_recorded` false).
     Tukar satu-satu (jumlah sama) tetap diizinkan backend,
     jadi cerminannya persis perbandingan jumlah ini. */
  const removalBlocked = indexRecorded === false && vlans.length < baseline.length;
  // Backend menolak daftar kosong ("Daftar VLAN tidak boleh kosong"): cegah di
  // sini dengan galat per isian, bukan Simpan aktif yang gagal sesudah dikirim.
  // Galat tampil selama ada pilihan yang bisa dicentang: ONU tanpa VLAN
  // awal pun tidak boleh menghadapi Simpan mati tanpa sebab.
  const empty = vlans.length === 0;
  /* validate_vlans backend: maksimum 32, termasuk VLAN
     tersembunyi yang dipertahankan (putaran 273). */
  const tooMany = vlans.length > 32;
  return (
    <ModalShell title="Update attached VLANs" icon={icon} subtitle={subtitle} action="Save" supported={supported} note={note} dirty={!sameSet}
                disabled={empty || tooMany || removalBlocked || addedNoEgress.length > 0 || sameSet || !optionsLoaded}
                /* Sebab kaki hanya yang belum tampil (putaran 591,
                   pola drawer putaran 590): memuat dan gagal
                   tampil sebagai nota isian, pengurangan, egress,
                   batas 32, dan kosong sebagai galat isian, dan
                   daftar kosong tanpa centang sebagai teks kosong
                   VlanMulti. Yang tinggal di kaki: pilihan belum
                   terverifikasi tanpa nota (daftar belum tiba
                   tanpa keadaan memuat atau galat) dan tidak ada
                   VLAN layanan selagi centang tersimpan tetap
                   tampil sebagai baris basi. Penahan Save tetap
                   rantai penuh. */
                disabledReason={!optionsLoaded && !pending && !optionsState?.error ? "VLAN options could not be verified yet. Try again to reload them."
                  : shown.length === 0 && vlans.length > 0 ? vlansTruncated ? "No service VLANs among the loaded options." : "No service VLANs to select yet."
                  : undefined}
                busy={busy} error={error} onClose={onClose} supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy} blockedReason={blockedReason} onSubmit={() => onSubmit(vlans)}>
      {conflict && (
        <NoticeBanner tone="warn" role="status" className="mb-4">
          This ONU changed on the server while you were editing. Saving will overwrite that change with the values below.
        </NoticeBanner>
      )}
      <Row label="VLAN" error={removalBlocked ? "VLANs cannot be removed yet: this ONU's service-port index is not recorded from the device. Sync the OLT first, then remove VLANs." : addedNoEgress.length > 0 ? `VLAN ${addedNoEgress.join(", ")} has no uplink port on this OLT yet. Uncheck it before saving.` : tooMany ? "Select at most 32 VLANs in total, including VLANs kept from the device." : empty && shown.length > 0 ? "Select at least one VLAN." : undefined}>
        <VlanMulti label="VLAN" options={shownOptions} value={vlans} onChange={setVlans} autoFocus loading={pending} unverified={!optionsLoaded} truncated={vlansTruncated || (options?.vlans ?? []).some((v) => v.is_management)} />
        {/* Nota keadaan pilihan seperti modal Eth/Wifi: galat
            muatan disebut dengan jalan coba lagi, bukan daftar
            kosong tanpa sebab (putaran 313). */}
        <FilterStateNote id="onu-attached-vlan-note" loading={pending} error={optionsState?.error} onRetry={optionsState?.onRetry} retryBusy={optionsState?.isFetching} label="VLAN" truncated={vlansTruncated} />
      </Row>
      {/* Acuan: catatan di panel penuh lebar di bawah multiselect, bukan hint kecil. */}
      <HelpPanel>
        <Help>Select all VLANs to be used on this ONU.</Help>
        {anyNoEgress && (
          <Help>VLANs marked "no uplink port on this OLT yet" cannot be added until their uplink port is set in the OLT Detail VLAN tab.</Help>
        )}
        {indexRecorded === false && (
          <Help>Removing VLANs is unavailable until the next OLT sync records this ONU's service-port index. Adding VLANs still works.</Help>
        )}
        {hidden.length > 0 && (
          <Help>
            {vlansTruncated
              ? <>{pluralUnit("VLAN", hidden.length)} {hidden.join(", ")} {hidden.length === 1 ? "is" : "are"} not among the loaded options, so {hidden.length === 1 ? "it" : "they"} cannot be changed here; {hidden.length === 1 ? "it remains" : "they remain"} attached to the ONU and will be kept.</>
              : <>{pluralUnit("VLAN", hidden.length)} {hidden.join(", ")} {hidden.length === 1 ? "remains" : "remain"} attached to the ONU and will be kept
            ({hidden.length === 1 ? "it" : "they"} cannot be changed here).</>}
          </Help>
        )}
      </HelpPanel>
    </ModalShell>
  );
}
