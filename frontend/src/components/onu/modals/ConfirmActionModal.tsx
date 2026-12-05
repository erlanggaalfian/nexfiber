/** Modal konfirmasi aksi perangkat: Reboot, Disable/Enable ONU, Recreate OLT config,
 *  Restore to factory defaults, Delete.
 *
 *  Peringatan satu baris (selera pemilik: tanpa paragraf panjang) + Batal/Ya. Dua aksi tak
 *  bisa dibatalkan — Delete dan Restore to factory defaults — WAJIB mengetik serial number
 *  lebih dulu; tombolnya mati sampai teksnya cocok persis. */
import { Warning } from "@phosphor-icons/react";
import { useState, type ReactNode } from "react";
import type { ActionKind } from "../../../lib/onuActions";
import { shouldAutoFocus } from "../../../lib/desktopFocus";
import { ModalShell, Row, field } from "./ModalShell";

export type ConfirmKind = "reboot" | "disable" | "enable" | "resync-config" | "restore-factory" | "delete";

const TEXT: Record<ConfirmKind, { title: string; body: string; action: string; danger?: boolean; warn?: boolean }> = {
  reboot: {
    title: "Reboot ONU", action: "Reboot", warn: true,
    body: "ONU mati sekitar satu menit lalu hidup kembali.",
  },
  disable: {
    title: "Nonaktifkan ONU", action: "Nonaktifkan", warn: true,
    body: "Semua layanan ONU ini dimatikan di OLT.",
  },
  enable: {
    title: "Aktifkan ONU", action: "Aktifkan",
    body: "Layanan ONU ini dihidupkan kembali.",
  },
  "resync-config": {
    title: "Sinkron ulang konfigurasi", action: "Sinkron ulang konfigurasi", warn: true,
    body: "Konfigurasi ONU di OLT dibuat ulang dari database Nexfiber (sekitar 30 detik).",
  },
  "restore-factory": {
    title: "Kembalikan ke setelan pabrik", action: "Kembalikan ke setelan pabrik", danger: true,
    body: "Semua setelan pelanggan di perangkat hilang, termasuk SSID dan sandi WiFi.",
  },
  delete: {
    title: "Hapus ONU", action: "Hapus", danger: true,
    body: "ONU dihapus dari OLT dan dari daftar Nexfiber. Riwayat sinyal tetap tersimpan.",
  },
};

/** Hanya dua aksi ini yang butuh ketik ulang serial number. */
const NEEDS_TYPED: ConfirmKind[] = ["delete", "restore-factory"];

export function ConfirmActionModal(
  { kind, serial, supported, note, busy, error, onClose, onConfirm, icon }:
  {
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
                busy={busy} error={error} disabled={!ok} onClose={onClose}
                disabledReason={!ok
                  ? needsTyped && typed !== serial ? "Ketik nomor seri ONU persis untuk mengonfirmasi."
                    : !reasonOk ? "Isi keterangan untuk alasan lainnya." : undefined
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
          <Row label="Alasan hapus">
            <select className={field} value={reason} aria-label="Alasan hapus"
                    onChange={(e) => setReason(e.target.value)}>
              <option value="pelanggan_berhenti">Pelanggan berhenti</option>
              <option value="perangkat_rusak">Perangkat rusak</option>
              <option value="pindah_layanan">Pindah layanan</option>
              <option value="duplikat">Duplikat</option>
              <option value="other">Lainnya</option>
            </select>
          </Row>
          {reason === "other" && (
            <Row label="Rincian alasan (wajib)"
                 error={details.trim() === "" ? "Alasan Lainnya wajib diisi rinciannya." : undefined}>
              <input className={field} value={details} autoComplete="off"
                     aria-label="Rincian alasan hapus"
                     onChange={(e) => setDetails(e.target.value)} />
            </Row>
          )}
        </div>
      )}
      {needsTyped && (
        <div className="mt-4">
          <Row label="Ketik nomor seri untuk konfirmasi"
               hint={`Nomor seri ONU ini: ${serial}`}
               error={typed !== "" && typed !== serial ? "Nomor seri belum cocok." : undefined}>
            <input className={`${field} font-mono-num`} value={typed} autoComplete="off" placeholder="Ketik nomor seri" autoFocus={shouldAutoFocus()}
                   aria-label="Konfirmasi nomor seri"
                   onChange={(e) => setTyped(e.target.value.trim())} />
          </Row>
        </div>
      )}
    </ModalShell>
  );
}
