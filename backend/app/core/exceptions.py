def integrity_sqlstate(exc: Exception) -> str | None:
    """SQLSTATE Postgres dari IntegrityError (23505 unik, 23503 FK,
    23502 NOT NULL, 23514 CHECK), None bila driver tidak menyediakannya.

    Satu definisi untuk handler global dan pemetaan konflik di service:
    hanya pelanggaran unik yang boleh menjadi pesan "sudah dipakai",
    sisanya adalah galat server atau konflik FK yang harus tercatat,
    bukan disamarkan jadi duplikat."""
    orig = getattr(exc, "orig", exc)
    code = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return str(code) if code else None


def integrity_constraint(exc: Exception) -> str | None:
    """Nama constraint yang dilanggar, untuk log (tidak pernah ke klien)."""
    orig = getattr(exc, "orig", exc)
    diag = getattr(orig, "diag", None)
    name = getattr(diag, "constraint_name", None)
    return str(name) if name else None


def is_unique_violation(exc: Exception) -> bool:
    if integrity_sqlstate(exc) == "23505":
        return True
    # Fallback teks untuk driver/sesi tanpa sqlstate (mis. fake di tes):
    # pesan unik Postgres/SQLite selalu memuat kata unique.
    return "unique" in str(getattr(exc, "orig", exc)).lower()


def is_fk_violation(exc: Exception) -> bool:
    if integrity_sqlstate(exc) == "23503":
        return True
    return "foreign key" in str(getattr(exc, "orig", exc)).lower()


def format_validation_errors(errors) -> str:
    """Ringkasan galat validasi Pydantic tanpa menggemakan nilai input.

    str(ValidationError) memuat input_value tiap galat — untuk field
    rahasia (password PPPoE/WiFi, kredensial OLT) itu membocorkan nilai
    terkirim ke badan respons 422. Satu definisi untuk handler
    RequestValidationError, handler ValidationError Pydantic, dan
    pembungkus validasi di service: hanya lokasi field + pesan.
    """
    parts = []
    for err in errors:
        loc = ".".join(str(x) for x in err.get("loc", ()) if x != "body")
        parts.append(f"{loc}: {err.get('msg', 'tidak valid')}" if loc
                     else str(err.get("msg", "tidak valid")))
    return "; ".join(parts) or "Input tidak valid"


class AppError(Exception):
    """Base for all domain errors; mapped to HTTP status in main.py exception handler."""

    status_code = 400

    def __init__(self, message: str, headers: dict[str, str] | None = None,
                 extra: dict | None = None):
        self.message = message
        # Header HTTP tambahan (mis. Retry-After pada 429); handler global
        # meneruskannya apa adanya ke respons.
        self.headers = headers or {}
        # Field JSON tambahan di badan respons (mis. active_job_id pada
        # konflik job yang masih berjalan, supaya UI bisa menonton job
        # itu alih-alih menampilkan galat mentah).
        self.extra = extra or {}
        super().__init__(message)


class NotFoundError(AppError):
    status_code = 404


class ConflictError(AppError):
    status_code = 409


class UnauthorizedError(AppError):
    """Kredensial salah/gagal login: 401, bukan 422 (422 berarti bentuk
    permintaan tidak valid, bukan identitas ditolak)."""

    status_code = 401


class ForbiddenError(AppError):
    status_code = 403


class ValidationAppError(AppError):
    status_code = 422


class TooManyRequestsError(AppError):
    """Permintaan yang sama baru saja dijalankan (cooldown): 429, bukan
    kegagalan perangkat. Selalu disertai header Retry-After."""

    status_code = 429


class NotSupportedError(AppError):
    """Kemampuan yang perintah perangkatnya belum terverifikasi (PRD 4.3):
    dijawab 501, bukan perintah karangan ke OLT."""

    status_code = 501


class DriverError(AppError):
    """OLT returned an error or operation could not be verified from output (PRD 4.3)."""

    status_code = 502

class DeferExpiredError(AppError):
    """Penundaan tanpa penalti (sesi sibuk/penolakan sesi) melewati
    batasnya: job ditutup jujur sebagai gagal, tetapi kegagalan ini
    BUKAN bukti perangkat tidak terjangkau — penyebabnya antrean yang
    tidak bergerak, bukan jawaban perangkat. Sengaja bukan subclass
    DriverError supaya _apply_failure_outcome tidak menghitungnya
    bukti konektivitas dan tidak menandai OLT sehat unreachable."""

    status_code = 409


class OltDeletedDuringJob(AppError):
    """OLT terhapus selagi job baca berjalan (putaran 59).

    delete_olt membatalkan job baca yang running, tetapi handlernya
    tetap berjalan sampai selesai: fase tulis handler wajib berhenti
    di titik kunci fase begitu OLT terbukti terhapus, supaya commit
    fase tidak menghidupkan lagi baris ONU di bawah OLT yang sudah
    terhapus. Bukan DriverError: kegagalan fase parsial tidak boleh
    menelannya sebagai hasil parsial jujur. Worker menangkapnya
    khusus dan berhenti diam (job sudah berstatus cancelled)."""

    status_code = 409


class CommandRejectedError(DriverError):
    """OLT answered with an error pattern — deterministic, so the worker does not retry it."""


class SnmpUnreachableError(DriverError):
    """Agen SNMP tidak menjawab sama sekali (error_indication timeout
    sesudah semua retry transport). Dibedakan dari DriverError biasa
    karena agen yang tidak menjawab GET tidak akan menjawab walk
    berikutnya ke target yang sama: jalur cadangan yang mengulang
    pembacaan ke agen mati hanya menggandakan waktu tunggu (putaran
    21). Galat error_status berarti agen MENJAWAB dengan galat, jadi
    tetap DriverError biasa dan jalur cadangan masih masuk akal."""


class SessionRefusedError(DriverError):
    """Sesi CLI BARU gagal dibuka (koneksi ditolak/reset, login gagal,
    timeout koneksi). Hanya dibangkitkan transport pada fase connect,
    tidak pernah di tengah perintah: kegagalan di tengah perintah bisa
    berarti perintah sebagian sudah teraplikasi, dan menundanya tanpa
    menghitung gagal (perlakuan penolakan sesi) akan mengulang penerapan
    sebagian itu tanpa batas. Subclass DriverError supaya kegagalan
    sungguhan (tanpa sesi lain aktif) tetap menandai OLT unreachable."""


# Nama exception netmiko/paramiko untuk sesi yang ditolak/ditutup perangkat
# saat login. Dicek lewat nama supaya pemanggil tidak terikat tipe
# transport tertentu.
SESSION_REFUSAL_EXCEPTION_NAMES = frozenset({
    "NetmikoAuthenticationException", "NetmikoTimeoutException",
    "AuthenticationException", "NoValidConnectionsError", "SSHException",
})


def is_session_refusal(exc: Exception) -> bool:
    """True bila kegagalan adalah penolakan sesi BARU oleh perangkat,
    bukan kegagalan di tengah perintah dan bukan penolakan perintah.

    OSError/EOFError/TimeoutError polos SENGAJA tidak lagi termasuk:
    ketiganya juga muncul di tengah perintah (koneksi reset saat
    send_command, timeout pembacaan), dan memperlakukannya sebagai
    penolakan sesi membuat job tulis yang gagal sebagian ditunda tanpa
    menghitung gagal selamanya selama ada sesi lain aktif. Fase connect
    membungkus kegagalannya menjadi SessionRefusedError (lihat
    wrap_connect_error), jadi penolakan sesi sungguhan tetap terdeteksi.
    Satu definisi untuk worker (tunda job paralel) dan endpoint baca
    live (jawab 409 yang jelas)."""
    return isinstance(exc, SessionRefusedError) \
        or type(exc).__name__ in SESSION_REFUSAL_EXCEPTION_NAMES


# Nama exception timeout pembacaan netmiko di tengah perintah.
COMMAND_TIMEOUT_EXCEPTION_NAMES = frozenset({
    "ReadTimeout", "NetmikoTimeoutException", "NetmikoTimeoutError",
})


def is_session_breaking_error(exc: BaseException) -> bool:
    """True bila kegagalan di tengah perintah membuat sesi CLI tidak
    bisa dipercaya lagi: timeout wait_for luar, timeout pembacaan
    netmiko dari dalam thread (ReadTimeout dsb.), atau koneksi
    putus (OSError/EOFError). Sesi seperti itu wajib diracuni
    transport: thread lama bisa masih membaca/menulis di koneksi
    yang sama dan keluaran perintah berikutnya tercampur
    (putaran 44 D-P4)."""
    return isinstance(exc, (TimeoutError, OSError, EOFError)) \
        or type(exc).__name__ in COMMAND_TIMEOUT_EXCEPTION_NAMES


def wrap_command_error(exc: Exception) -> Exception:
    """Bungkus kegagalan di TENGAH perintah menjadi DriverError.

    Timeout pembacaan (asyncio wait_for -> TimeoutError, netmiko
    ReadTimeout) dan koneksi putus di tengah perintah (OSError/EOFError)
    adalah kegagalan perangkat yang harus tercatat sebagai DriverError
    supaya isolasi fase job (except DriverError) benar-benar menahan
    kegagalan satu fase tanpa membatalkan fase lain. Pembatalan job
    (CancelledError dari batas keras worker) diteruskan apa adanya:
    itu bukan kegagalan perangkat dan tidak boleh disamarkan.
    DriverError yang sudah benar (termasuk SessionRefusedError dari
    fase connect) diteruskan apa adanya. Pesan dibuat generik tanpa
    str(exc) supaya tidak ada kredensial/host yang ikut terbawa.
    """
    if isinstance(exc, DriverError):
        return exc
    if isinstance(exc, TimeoutError) \
            or type(exc).__name__ in COMMAND_TIMEOUT_EXCEPTION_NAMES:
        return DriverError("Timeout membaca keluaran OLT")
    if isinstance(exc, (OSError, EOFError)):
        return DriverError("Koneksi CLI ke OLT terputus di tengah perintah")
    return exc


def wrap_connect_error(exc: Exception) -> Exception:
    """Bungkus kegagalan fase connect menjadi SessionRefusedError.

    Dipakai transport CLI (SSH/Telnet) tepat di titik ConnectHandler:
    hanya kegagalan membuka sesi yang boleh menjadi penolakan sesi.
    Kegagalan bentuk lain (mis. bug pemrograman) diteruskan apa adanya
    supaya tidak tersamar sebagai masalah perangkat.

    Pesan dibuat generik berkategori, TANPA str(exc) mentah: pesan
    exception netmiko/paramiko memuat rincian pengaturan perangkat
    (host, username, device_type) dan pesan SessionRefusedError ini
    mengalir ke error_message job serta olt.last_error yang tampil
    ke pengguna dalam cakupan — kredensial tidak pernah dikembalikan
    (AGENTS.md), sama seperti wrap_command_error. Kategori sebab
    (login ditolak vs timeout vs koneksi gagal) tetap dibedakan
    supaya operator tahu tindakan berikutnya."""
    if isinstance(exc, SessionRefusedError):
        return exc
    if isinstance(exc, (OSError, EOFError)) \
            or type(exc).__name__ in SESSION_REFUSAL_EXCEPTION_NAMES:
        name = type(exc).__name__
        if "Authentication" in name:
            message = "Login CLI ditolak perangkat; periksa kredensial CLI OLT"
        elif isinstance(exc, TimeoutError) or "Timeout" in name:
            message = "Koneksi CLI ke OLT timeout saat membuka sesi"
        elif isinstance(exc, ConnectionRefusedError):
            message = "Koneksi CLI ke OLT ditolak perangkat"
        else:
            message = "Sesi CLI ke OLT gagal dibuka"
        return SessionRefusedError(message)
    return exc
