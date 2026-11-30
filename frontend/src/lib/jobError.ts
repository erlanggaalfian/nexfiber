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
 *    ditolak perangkat: ..."`), `TimeoutError`/`ConnectionError`/`OSError`
 *    (netmiko/SSH/SNMP, mis. `"Timed out ..."`), dan `"Worker mati saat job
 *    berjalan"`.
 *  - Pola sintaks perangkat mengikuti `drivers/errors.py`
 *    (`ZTE_ERROR_PATTERNS`: "invalid input", "incomplete command",
 *    "unrecognized command", "%error", "%code", ...).
 *
 *  Karena pembedanya hanya teks bebas, klasifikasi di sini HEURISTIK dan
 *  berurutan (perangkat dulu, baru validasi: "Invalid input" ZTE adalah
 *  error sintaks perangkat, bukan error validasi input operator). Pesan yang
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

/* Urutan cek di describeJobError penting: perangkat -> timeout -> validasi. */
const CANCELLED_RE = /dibatalkan|dihapus\/dinonaktifkan|macet \(melebihi 2 jam\)|job tidak ditemukan/i;
const DEVICE_RE =
  /%error|%code|invalid input|incomplete command|unrecognized command|unknown command|ambiguous command|command rejected|operation failed|already exist|ditolak perangkat|menolak perintah|rejected command|does not exist|no related information|there is no/i;
const TIMEOUT_RE =
  /time[- ]?out|timed out|tidak terjangkau|tidak dapat terhubung|tidak bisa terhubung|gagal terhubung|unreachable|connection (refused|reset|aborted)|connection refused|failed to connect|reset by peer|network is unreachable|host unreachable|no route to host|tidak ada rute|broken pipe|eof occurred/i;
const AUTH_RE = /authentication failed|autentikasi gagal|username atau password salah|password salah|kata sandi salah/i;
const VALIDATION_RE =
  /wajib diisi|harus angka|harus boolean|tidak dikenal|tidak terdaftar|tidak ditemukan|tidak valid|tidak boleh|validation|valueerror|sudah terdaftar|sama dengan yang sekarang|butuh confirm/i;
const WORKER_DIED_RE = /worker mati/i;

export function describeJobError(raw: string | null | undefined): JobErrorSummary {
  const text = clean(raw);
  if (text === null) {
    return { kind: "unknown", title: "Gagal tanpa pesan.", action: "Coba lagi.", raw: null };
  }
  if (CANCELLED_RE.test(text)) {
    if (/dihapus\/dinonaktifkan/i.test(text)) {
      return { kind: "cancelled", title: "Sinkron dihentikan.", action: "Aktifkan lagi OLT-nya, lalu coba lagi.", raw: text };
    }
    if (/job tidak ditemukan/i.test(text)) {
      return { kind: "cancelled", title: "Data job hilang.", action: "Coba lagi untuk memulai sinkron baru.", raw: text };
    }
    return { kind: "cancelled", title: "Sinkron dihentikan.", action: "Coba lagi untuk memulai sinkron baru.", raw: text };
  }
  if (DEVICE_RE.test(text)) {
    return {
      kind: "device",
      title: "Perintah ditolak perangkat.",
      action: "Periksa sintaks perintah dan versi OLT, lalu coba lagi.",
      raw: text,
    };
  }
  if (TIMEOUT_RE.test(text)) {
    return {
      kind: "timeout",
      title: "Timeout koneksi ke OLT.",
      action: "Periksa jalur manajemen, lalu coba lagi.",
      raw: text,
    };
  }
  if (AUTH_RE.test(text) || VALIDATION_RE.test(text)) {
    return {
      kind: "validation",
      title: "Data tidak valid.",
      action: "Perbaiki data OLT yang diminta, lalu coba lagi.",
      raw: text,
    };
  }
  if (WORKER_DIED_RE.test(text)) {
    return {
      kind: "unknown",
      title: "Worker berhenti saat job berjalan.",
      action: "Coba lagi; bila berulang, periksa worker.",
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
  return summary.raw ?? "Gagal tanpa pesan.";
}
