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
  { kind, serial, supported, note, busy, error, onClose, onConfirm, icon, supportError, onRetrySupport, supportRetryBusy }:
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
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("pelanggan_berhenti");
  const [details, setDetails] = useState("");
  const reasonOk = kind !== "delete" || reason !== "other" || details.trim() !== "";
  const ok = (!needsTyped || typed === serial) && reasonOk;
  /** Ikon peringatan audit §4.3: merah untuk aksi destruktif (Delete/Factory
   *  Reset), amber untuk Reboot — supaya operator tidak salah klik. Ikon
   *  Phosphor `Warning` yang sama dipakai ModalShell; tanpa dependency baru.
   *  Kind lain (Enable/Disable/Resync) tanpa ikon: isyarat bahayanya tetap
   *  dibawa tombol aksi (warn/danger) seperti sebelumnya. */
  const alertTone = t.danger ? "down" : kind === "reboot" ? "warn" : null;
  return (
    /* Tanpa guard buang-perubahan: dialog konfirmasi tidak menyimpan
       apa pun sebelum tombol aksi ditekan, jadi Batal harus langsung
       menutup, bukan menanyakan buang perubahan. */
    <ModalShell title={t.title} icon={icon} action={t.action} danger={t.danger} warn={t.warn}
                supported={supported} note={note}
                supportError={supportError} onRetrySupport={onRetrySupport} supportRetryBusy={supportRetryBusy}
                busy={busy} error={error} disabled={!ok} onClose={onClose}
                disabledReason={!ok
                  ? needsTyped && typed !== serial ? "Type the ONU Serial Number exactly to confirm."
                    : !reasonOk ? "Enter details for the Other reason." : undefined
                  : undefined}
                onSubmit={() => ok && onConfirm(kind,
                  kind === "delete" ? { reason, details: details.trim() || null } : undefined)}>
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
                 error={details.trim() === "" ? "Details are required for the Other reason." : undefined}>
              <input className={field} value={details} autoComplete="off"
                     aria-label="Deletion reason details"
                     onChange={(e) => setDetails(e.target.value)} />
            </Row>
          )}
        </div>
      )}
      {needsTyped && (
        <div className="mt-4">
          <Row label="Type the Serial Number to confirm"
               hint={`This ONU's Serial Number: ${serial}`}
               error={typed !== "" && typed !== serial ? "Serial Number does not match yet." : undefined}>
            <input className={monoField} value={typed} spellCheck={false} autoComplete="off" placeholder="Type the Serial Number" autoFocus={shouldAutoFocus()}
                   aria-label="Confirm Serial Number"
                   onChange={(e) => setTyped(e.target.value.trim())} />
          </Row>
        </div>
      )}
    </ModalShell>
  );
}
