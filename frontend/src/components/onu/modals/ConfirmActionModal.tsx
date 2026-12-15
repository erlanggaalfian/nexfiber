/** Modal konfirmasi aksi device: Reboot, Disable/Enable ONU, Recreate OLT config,
 *  Restore to factory defaults, Delete.
 *
 *  Peringatan satu baris (selera pemilik: tanpa paragraf panjang) + Batal/Ya. Dua aksi tak
 *  bisa dibatalkan — Delete dan Restore to factory defaults — WAJIB mengetik serial number
 *  lebih dulu; tombolnya mati sampai teksnya cocok persis. */
import { Warning } from "@phosphor-icons/react";
import { useState, type ReactNode } from "react";
import type { ActionKind } from "../../../lib/onuActions";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { NoticeBanner } from "../../data";
import { ModalShell, Row, field, monoField, type SupportErrProps } from "./ModalShell";

export type ConfirmKind = "reboot" | "disable" | "enable" | "resync-config" | "restore-factory" | "delete";

const TEXT: Record<ConfirmKind, { title: string; body: string; action: string; danger?: boolean; warn?: boolean }> = {
  reboot: {
    title: "Reboot ONU", action: "Reboot", warn: true,
    body: "The ONU will go down for about one minute, then come back up.",
  },
  disable: {
    title: "Disable ONU", action: "Disable", warn: true,
    body: "All services for this ONU will be turned off on the OLT.",
  },
  enable: {
    title: "Enable ONU", action: "Enable",
    body: "Services for this ONU will be turned back on.",
  },
  "resync-config": {
    title: "Resync Configuration", action: "Resync Configuration", warn: true,
    body: "The ONU configuration on the OLT will be recreated from the Nexfiber database (about 30 seconds).",
  },
  "restore-factory": {
    title: "Restore to factory defaults", action: "Restore to factory defaults", danger: true,
    body: "All customer settings on the device will be lost, including the SSID and WiFi password.",
  },
  delete: {
    title: "Delete ONU", action: "Delete", danger: true,
    body: "The ONU will be deleted from the OLT and from the Nexfiber list. Signal History will be kept.",
  },
};

/** Hanya dua aksi ini yang butuh ketik ulang serial number. */
const NEEDS_TYPED: ConfirmKind[] = ["delete", "restore-factory"];

export function ConfirmActionModal(
  { kind, serial, supported, note, busy, error, onClose, onConfirm, icon, supportError, onRetrySupport, supportRetryBusy, blockedReason }:
  SupportErrProps & {
    kind: ConfirmKind;
    serial: string;
    supported: boolean | null;
    note?: string | null;
    busy?: boolean;
    error?: string | null;
    icon?: ReactNode;
    onClose: () => void;
    onConfirm: (kind: ActionKind, body?: Record<string, unknown>) => void;
  },
) {
  const t = TEXT[kind];
  const needsTyped = NEEDS_TYPED.includes(kind);
  /* Serial Number saat dialog dibuka dibekukan (putaran 291):
     prop serial mengikuti data hidup, jadi penggantian ONU
     oleh operator lain selagi dialog terbuka lama membuat
     ketikan serial lama tidak pernah cocok tanpa sebab
     terlihat, dan aksi tanpa ketikan (Reboot/Disable) tetap
     bisa jalan ke perangkat pengganti yang belum ditinjau. */
  const [baseSerial] = useState(() => serial);
  const serialChanged = serial !== baseSerial;
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("pelanggan_berhenti");
  const [details, setDetails] = useState("");
  /* Galat rincian Other menunggu isian disentuh (putaran
     285): memilih Other lama langsung menuduh galat isian
     yang belum disentuh, tidak sejalan pola sentuh-dulu
     isian serial di bawahnya. Tombol tetap mati selama
     rincian kosong. */
  const [detailsTouched, setDetailsTouched] = useState(false);
  /* Rincian dinilai batas backend 500 karakter per code
     point di isiannya, dan hanya terkirim untuk alasan
     Other: rincian yang diketik untuk Other lalu alasan
     diganti lama tetap terkirim dan tercatat di audit
     untuk alasan yang salah (putaran 281). */
  const detailsTooLong = [...details.trim()].length > 500;
  /* Karakter kontrol pada rincian ditolak backend 288 sebagai
     422 umum di akhir aksi destruktif: nilai di isiannya
     (putaran 289, pola External ID). */
  const detailsControl = /[\u0000-\u001f\u007f]/.test(details);
  const reasonOk = kind !== "delete" || reason !== "other" || (details.trim() !== "" && !detailsTooLong && !detailsControl);
  const ok = !serialChanged && (!needsTyped || typed === serial) && reasonOk;
  /** Ikon peringatan audit §4.3: merah untuk aksi destruktif (Delete/Factory
   *  Reset), amber untuk Reboot — supaya operator tidak salah klik. Ikon
   *  Phosphor `Warning` yang sama dipakai ModalShell; tanpa dependency baru.
   *  Kind lain (Enable/Disable/Resync) tanpa ikon: isyarat bahayanya tetap
   *  dibawa tombol aksi (warn/danger) seperti sebelumnya. */
  const alertTone = t.danger ? "down" : kind === "reboot" ? "warn" : null;
  /* Sebab kaki hanya yang belum tampil (putaran 591, pola
     drawer putaran 590): serial berubah sudah banner,
     ketikan serial yang tidak cocok sudah galat isian, dan
     rincian Other yang kepanjangan, berkarakter kontrol,
     atau kosong sesudah disentuh sudah galat isiannya. Yang
     tinggal di kaki ketikan serial yang masih kosong dan
     rincian Other kosong yang belum disentuh. Penahan aksi
     tetap !ok penuh. */
  const footerBlock = serialChanged ? undefined
    : needsTyped && typed === "" ? "Type the ONU Serial Number exactly to confirm."
    : kind === "delete" && reason === "other" && details.trim() === "" && !detailsTouched
      ? "Enter details for the Other reason."
      : undefined;
  return (
    /* Tanpa guard buang-perubahan: dialog konfirmasi tidak menyimpan
       apa pun sebelum tombol aksi ditekan, jadi Batal harus langsung
       menutup, bukan menanyakan buang perubahan. */
    <ModalShell title={t.title} icon={icon} action={t.action} danger={t.danger} warn={t.warn}
                supported={supported} note={note}
                supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy} blockedReason={blockedReason}
                busy={busy} error={error} disabled={!ok} onClose={onClose}
                disabledReason={footerBlock}
                onSubmit={() => ok && onConfirm(kind,
                  kind === "delete" ? { reason, details: reason === "other" ? details.trim() : null } : undefined)}>
      {/* Acuan: teks konfirmasi satu paragraf di badan modal, tanpa baris label.
          Isyarat bahaya dibawa tombol aksinya saja, bukan warna teks badan. */}
      <div className="flex items-start gap-3">
        {alertTone && (
          <span aria-hidden
                className={`flex size-10 shrink-0 items-center justify-center rounded-full border ${
                  alertTone === "down"
                    ? "border-down/20 bg-down/10 text-down"
                    : "border-warn/20 bg-warn/10 text-warn"
                }`}>
            <Warning size={20} />
          </span>
        )}
        <p className="min-w-0 flex-1 text-sm text-ink">{t.body}</p>
      </div>
      {serialChanged && (
        <NoticeBanner tone="warn" role="status" className="mt-4">
          The ONU Serial Number changed on the server while this dialog was open, so this action is blocked. Close and reopen it to review the current device.
        </NoticeBanner>
      )}
      {kind === "delete" && (
        <div className="mt-4">
          <Row label="Deletion reason">
            <select className={field} value={reason} aria-label="Deletion reason"
                    onChange={(e) => setReason(e.target.value)}>
              <option value="pelanggan_berhenti">Customer discontinued</option>
              <option value="perangkat_rusak">Damaged device</option>
              <option value="pindah_layanan">Service moved</option>
              <option value="duplikat">Duplicate</option>
              <option value="other">Other</option>
            </select>
          </Row>
          {reason === "other" && (
            <Row label="Reason details (required)"
                 error={!detailsTouched ? undefined : details.trim() === "" ? "Details are required for the Other reason." : detailsTooLong ? "Details must be at most 500 characters." : detailsControl ? "Details must not contain control characters or line breaks." : undefined}>
              <input className={field} value={details} autoComplete="off"
                     aria-label="Deletion reason details"
                     onBlur={() => setDetailsTouched(true)}
                     onChange={(e) => { setDetails(e.target.value); if (e.target.value !== "") setDetailsTouched(true); }} />
            </Row>
          )}
        </div>
      )}
      {needsTyped && (
        <div className="mt-4">
          <Row label="Type the Serial Number to confirm"
               hint={`This ONU's Serial Number: ${serial}`}
               error={typed !== "" && typed !== serial && !serialChanged ? "Serial Number does not match yet." : undefined}>
            <input className={monoField} value={typed} spellCheck={false} autoComplete="off" autoCapitalize="none" autoCorrect="off" placeholder="Type the Serial Number" autoFocus={shouldAutoFocus()}
                   aria-label="Confirm Serial Number"
                   onChange={(e) => setTyped(e.target.value.trim())} />
          </Row>
        </div>
      )}
    </ModalShell>
  );
}
