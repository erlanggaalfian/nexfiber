/** Pemetaan pesan error mentah job/backend ke ringkasan yang bisa ditindaklanjuti.
 *
 *  Dipakai bersama (DRY) oleh `components/OltSyncProgress.tsx` (error tahap
 *  sinkron) dan `components/ui/Toast.tsx` (error job). Satu-satunya sumber
 *  pemetaan di frontend; jangan tulis ulang pola ini di komponen.
 *
 *  Bentuk error yang dipetakan (diselidiki dari backend, tanpa mengubah
 *  kontraknya):
 *  - `OltSyncStage.error` = `job.error_message` dipotong 300 karakter
 *    (`services/olt_onboarding.py`), atau `job.status`, atau `"job tidak
 *    ditemukan"`, atau alasan pembatalan rantai (`"OLT dihapus/dinonaktifkan"`,
 *    `"Rantai sinkron macet (melebihi 2 jam)"`). `job.error_code`
 *    (`type(exc).__name__`, ditulis worker `main.py` via `mark_failed`)
 *    TIDAK ikut ke jawaban sync-status, jadi tidak ada pembeda kode yang
 *    bisa dipakai frontend.
 *  - Isi `error_message` sendiri adalah `str(exc)` exception worker:
 *    `ValidationAppError` (pesan Indonesia, mis. "VLAN ... tidak terdaftar",
 *    "harus angka ...", "wajib diisi"), `CommandRejectedError` (pesan
 *    `ConnectionCheck` test_connection `"CLI: ... | SNMP: ..."` atau
 *    `"OLT menolak perintah"`), `DriverError` (mis. `"show gpon onu uncfg
 *    ditolak device: ..."`), `TimeoutError`/`ConnectionError`/`OSError`
 *    (netmiko/SSH/SNMP, mis. `"Timed out ..."`), dan `"Worker mati saat job
 *    berjalan"`.
 *  - Pola sintaks device mengikuti `drivers/errors.py`
 *    (`ZTE_ERROR_PATTERNS`: "invalid input", "incomplete command",
 *    "unrecognized command", "%error", "%code", ...).
 *
 *  Karena pembedanya hanya teks bebas, klasifikasi di sini HEURISTIK dan
 *  berurutan (device dulu, baru validasi: "Invalid input" ZTE adalah
 *  error sintaks device, bukan error validasi input operator). Pesan yang
 *  tidak cocok dengan pola apa pun dikembalikan apa adanya (kind `unknown`)
 *  supaya tidak ada informasi yang hilang atau ditebak.
 */

export type JobErrorKind = "validation" | "timeout" | "device" | "cancelled" | "unknown";

export type JobErrorSummary = {
  kind: JobErrorKind;
  /** Satu kalimat judul, mis. "Timeout koneksi ke OLT." (pesan mentah bila unknown). */
  title: string;
  /** Satu kalimat tindakan, mis. "Periksa jalur manajemen, lalu coba lagi." Kosong bila tak terpetakan. */
  action: string;
  /** Pesan mentah yang sudah dirapikan (spasi digabung), atau null bila kosong. */
  raw: string | null;
};

/** Gabungkan spasi/baris baru supaya pesan mentah tampil rapi di satu baris. */
function clean(raw: string | null | undefined): string | null {
  if (!raw) return null;
  const text = raw.replace(/\s+/g, " ").trim();
  return text === "" ? null : text;
}

/* Urutan cek di describeJobError penting: device -> timeout -> validasi. */
const CANCELLED_RE = /dibatalkan|dihapus\/dinonaktifkan|macet \(melebihi 2 jam\)|job tidak ditemukan|cancelled|deleted\/disabled|stalled \(over 2 hours\)|job not found/i;
const DEVICE_RE =
  /%error|%code|invalid input|incomplete command|unrecognized command|unknown command|ambiguous command|command rejected|operation failed|already exist|ditolak device|menolak perintah|rejected by device|rejected command|does not exist|no related information|there is no/i;
const TIMEOUT_RE =
  /time[- ]?out|timed out|tidak terjangkau|tidak dapat terhubung|tidak bisa terhubung|gagal terhubung|unreachable|connection (refused|reset|aborted)|connection refused|failed to connect|reset by peer|network is unreachable|host unreachable|no route to host|tidak ada rute|broken pipe|eof occurred|did not respond|no response/i;
const AUTH_RE = /authentication failed|autentikasi gagal|username atau password salah|password salah|incorrect username or password|wrong password/i;
const VALIDATION_RE =
  /wajib diisi|harus angka|harus boolean|tidak dikenal|tidak terdaftar|tidak ditemukan|tidak valid|tidak boleh|validation|valueerror|sudah terdaftar|sama dengan yang sekarang|butuh confirm|is required|must be a number|must be a boolean|unknown|not registered|not found|invalid|not allowed|already registered|same as the current|confirmation required/i;
const WORKER_DIED_RE = /worker mati|worker stopped|worker died/i;

export function describeJobError(raw: string | null | undefined): JobErrorSummary {
  const text = clean(raw);
  if (text === null) {
    return { kind: "unknown", title: "Failed with no message.", action: "Try again.", raw: null };
  }
  if (CANCELLED_RE.test(text)) {
    if (/dihapus\/dinonaktifkan/i.test(text)) {
      return { kind: "cancelled", title: "Sync stopped.", action: "Enable the OLT again, then try again.", raw: text };
    }
    if (/job tidak ditemukan/i.test(text)) {
      return { kind: "cancelled", title: "Job data is missing.", action: "Try again to start a new sync.", raw: text };
    }
    return { kind: "cancelled", title: "Sync stopped.", action: "Try again to start a new sync.", raw: text };
  }
  if (DEVICE_RE.test(text)) {
    return {
      kind: "device",
      title: "Command rejected by the device.",
      action: "Check the command syntax and OLT version, then try again.",
      raw: text,
    };
  }
  if (TIMEOUT_RE.test(text)) {
    return {
      kind: "timeout",
      title: "OLT connection timed out.",
      action: "Check the management path, then try again.",
      raw: text,
    };
  }
  if (AUTH_RE.test(text) || VALIDATION_RE.test(text)) {
    return {
      kind: "validation",
      title: "Invalid data.",
      action: "Fix the requested OLT data, then try again.",
      raw: text,
    };
  }
  if (WORKER_DIED_RE.test(text)) {
    return {
      kind: "unknown",
      title: "Worker stopped while the job was running.",
      action: "Try again; if it keeps happening, check the worker.",
      raw: text,
    };
  }
  return { kind: "unknown", title: text, action: "", raw: text };
}

/** Satu string siap tampil: "Judul. Tindakan." bila terpetakan, pesan mentah
 *  (dirapikan) bila tidak, "Gagal tanpa pesan. Coba lagi." bila kosong. */
export function formatJobError(raw: string | null | undefined): string {
  const summary = describeJobError(raw);
  if (summary.action) return `${summary.title} ${summary.action}`;
  return summary.raw ?? "Failed with no message.";
}
