def db_safe_text(value: str) -> str:
    """Teks yang pasti bisa disimpan Postgres dan dikirim respons JSON.

    Dua bentuk lolos json.dumps tetapi ditolak Postgres:
    karakter NUL (escape \\u0000 ditolak parser JSONB dan kolom
    text tidak menerima NUL) dan surogat tunggal U+D800-U+DFFF
    (escape surogat tak berpasangan ditolak JSONB; pengkodean
    UTF-8 respons juga meledak padanya). Keduanya datang dari
    teks perangkat yang rusak (keluaran CLI ber-NUL, string ACS
    ber-escape surogat): tanpa pembersihan ini penanda akhir
    job yang sudah sukses di perangkat gagal flush dan job
    di-retry seolah handlernya gagal (putaran 287 C1/D1).
    Pasangan surogat sah digabung menjadi karakternya; NUL dan
    surogat tunggal menjadi U+FFFD supaya kerusakan tetap
    terlihat, bukan hilang diam-diam. Teks bersih dikembalikan
    apa adanya (objek yang sama)."""
    if "\x00" not in value:
        try:
            value.encode("utf-8")
            return value
        except UnicodeEncodeError:
            pass
    out: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        code = ord(value[i])
        if code == 0:
            out.append("\ufffd")
        elif 0xD800 <= code <= 0xDBFF and i + 1 < n \
                and 0xDC00 <= ord(value[i + 1]) <= 0xDFFF:
            out.append(chr(0x10000 + ((code - 0xD800) << 10)
                           + (ord(value[i + 1]) - 0xDC00)))
            i += 1
        elif 0xD800 <= code <= 0xDFFF:
            out.append("\ufffd")
        else:
            out.append(value[i])
        i += 1
    return "".join(out)


def short_repr(value, limit: int = 80) -> str:
    """repr nilai untuk pesan galat, dipotong pada batas karakter.

    Pesan validasi yang menggemakan nilai klien/device apa adanya
    ({v!r}) bisa membengkak sampai ukuran body (2 MB) pada badan
    422 dan log: satu string/list raksasa terkirim kembali utuh.
    Gema tetap berguna untuk nilai wajar, jadi potong sesudah
    `limit` karakter dan sebut panjang aslinya (pola gema route VPN
    putaran 106, kini satu definisi untuk semua validator)."""
    text = repr(value)
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…({len(text)} characters)"


def short_names(names, limit: int = 8) -> str:
    """Daftar nama field untuk pesan galat, dipotong jumlah dan panjangnya.

    Kunci asing body bebas bisa berjumlah ribuan dengan nama
    raksasa; menggabungkannya apa adanya menggemakan seluruh kunci
    itu ke badan 422. Tampilkan beberapa nama pertama (masing-masing
    dipotong) dan hitungan sisanya."""
    names = list(names)
    # db_safe_text (putaran 620): kunci JSON ber-escape surogat
    # tunggal ("\ud800") lolos parser sebagai surogat mentah;
    # digemakan apa adanya, JSONResponse handler galat meledak
    # UnicodeEncodeError saat encode UTF-8 dan 422 berubah 500.
    shown = [db_safe_text(name) if len(name) <= 40
             else f"{db_safe_text(name[:40])}…"
             for name in names[:limit]]
    text = ", ".join(shown)
    if len(names) > limit:
        text += f", …(+{len(names) - limit} more)"
    return text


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
    code = integrity_sqlstate(exc)
    if code is not None:
        # SQLSTATE yang sudah diketahui adalah putusan akhir
        # (putaran 639): fallback teks di bawah tidak boleh
        # mengalahkannya, karena pesan/detail pelanggaran lain
        # bisa memuat kata unique dari nama kolom atau teks
        # operator pada baris gagal (CHECK 23514 atas zona
        # "Unique Residence" sebelumnya dinilai duplikat 409,
        # menyamarkan bug skema/server sebagai konflik klien).
        return code == "23505"
    # Fallback teks hanya untuk driver/sesi tanpa sqlstate
    # (mis. SQLite/fake di tes): pesan uniknya memuat kata unique.
    return "unique" in str(getattr(exc, "orig", exc)).lower()


def is_fk_violation(exc: Exception) -> bool:
    code = integrity_sqlstate(exc)
    if code is not None:
        # Pasangan is_unique_violation (putaran 639): nilai teks
        # "foreign key ..." pada pelanggaran unik 23505 bukan
        # pelanggaran FK, dan FK 23503 tetap FK walau detailnya
        # memuat kata unique.
        return code == "23503"
    return "foreign key" in str(getattr(exc, "orig", exc)).lower()


_DEADLOCK_SQLSTATES = frozenset({"40P01", "40001"})


def is_deadlock_or_serialization(exc: BaseException) -> bool:
    """Galat ini deadlock/serialization failure Postgres?

    Satu definisi untuk worker (pesan job + retry, putaran 116)
    dan handler API (409 jujur, putaran 117): konflik kunci
    sesaat bukan bug pemrograman, transaksi korbannya sudah
    di-rollback utuh Postgres sehingga pengulangan aman.
    SQLAlchemy membungkus galat asyncpg sebagai DBAPIError dengan
    `orig` ber-sqlstate; jalur yang melempar galat asyncpg mentah
    membawa sqlstate/pgcode langsung. Nama kelas diperiksa juga
    supaya fake tes tanpa sqlstate tetap dikenali bentuknya."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for attr in ("sqlstate", "pgcode"):
            if str(getattr(current, attr, "") or "") in _DEADLOCK_SQLSTATES:
                return True
        if type(current).__name__ in (
                "DeadlockDetectedError", "SerializationFailureError"):
            return True
        current = getattr(current, "orig", None) or current.__cause__
    return False


def _validation_message(err) -> str:
    """Pesan galat validasi berbahasa Indonesia untuk satu galat Pydantic.

    Pesan bawaan Pydantic berbahasa Inggris ("String should have at
    least 3 characters") tampil apa adanya ke operator UI berbahasa
    Indonesia, berdampingan dengan pesan kustom validator yang sudah
    Indonesia. Tipe galat dipetakan ke templat Indonesia memakai
    konteksnya (batas/pola/nilai sah) tanpa pernah menggemakan nilai
    input. Pesan kustom validator (value_error/assertion_error)
    diteruskan apa adanya; tipe tak dikenal jatuh ke pesan bawaan
    supaya informasi tidak hilang.
    """
    msg = str(err.get("msg") or "invalid")
    ctx = err.get("ctx") or {}
    kind = err.get("type")
    if kind == "missing":
        return "is required"
    if kind == "string_too_short" and ctx.get("min_length") is not None:
        return f"at least {ctx['min_length']} characters"
    if kind == "string_too_long" and ctx.get("max_length") is not None:
        return f"at most {ctx['max_length']} characters"
    if kind == "string_pattern_mismatch":
        return "format does not match the required pattern"
    if kind in ("string_type", "string_unicode"):
        return "must be text"
    if kind in ("int_parsing", "int_type", "int_from_float"):
        return "must be an integer"
    if kind in ("float_parsing", "float_type"):
        return "must be a number"
    if kind in ("bool_parsing", "bool_type"):
        return "must be true or false"
    if kind == "greater_than_equal" and ctx.get("ge") is not None:
        return f"must be at least {ctx['ge']}"
    if kind == "less_than_equal" and ctx.get("le") is not None:
        return f"must be at most {ctx['le']}"
    if kind == "greater_than" and ctx.get("gt") is not None:
        return f"must be greater than {ctx['gt']}"
    if kind == "less_than" and ctx.get("lt") is not None:
        return f"must be less than {ctx['lt']}"
    if kind == "multiple_of" and ctx.get("multiple_of") is not None:
        return f"must be a multiple of {ctx['multiple_of']}"
    if kind == "literal_error":
        expected = ctx.get("expected")
        return (f"must be one of {expected}" if expected
                else "unknown value")
    if kind == "enum":
        return "unknown value"
    if kind == "extra_forbidden":
        return "unknown field"
    if kind == "too_short" and ctx.get("min_length") is not None:
        return f"at least {ctx['min_length']} item"
    if kind == "too_long" and ctx.get("max_length") is not None:
        return f"at most {ctx['max_length']} item"
    if kind == "list_type":
        return "must be a list"
    if kind in ("dict_type", "model_type", "model_attributes_type"):
        return "must be an object"
    if kind in ("datetime_parsing", "datetime_type",
                "datetime_from_date_parsing"):
        return "must be an ISO 8601 date-time"
    if kind in ("date_parsing", "date_type"):
        return "must be a date"
    if kind in ("time_parsing", "time_type"):
        return "must be a time"
    if kind in ("value_error", "assertion_error"):
        # Pydantic mengawali pesan kustom validator dengan
        # "Value error, "/"Assertion failed, ": awalan Inggris itu
        # dibuang, pesan kustomnya (sudah Indonesia) diteruskan utuh.
        for prefix in ("Value error, ", "Assertion failed, "):
            if msg.startswith(prefix):
                return msg[len(prefix):]
    return msg


# Plafon ringkasan 422 (putaran 262): body 2 MB berisi puluhan
# ribu kunci asing menghasilkan galat sebanyak kuncinya, dan
# ringkasan tanpa plafon membalas daftar sebesar masukan
# (amplifikasi respons + beban format). Nama kunci asing dari
# klien juga bisa sangat panjang, jadi tiap bagian dipotong.
_MAX_VALIDATION_PARTS = 20
_MAX_VALIDATION_PART_CHARS = 160


def format_validation_errors(errors) -> str:
    """Ringkasan galat validasi Pydantic tanpa menggemakan nilai input.

    str(ValidationError) memuat input_value tiap galat — untuk field
    rahasia (password PPPoE/WiFi, kredensial OLT) itu membocorkan nilai
    terkirim ke badan respons 422. Satu definisi untuk handler
    RequestValidationError, handler ValidationError Pydantic, dan
    pembungkus validasi di service: hanya lokasi field + pesan.
    Jumlah bagian dibatasi _MAX_VALIDATION_PARTS dengan penanda
    sisa; galat di luar plafon tidak mengubah status 422-nya.
    """
    parts = []
    total = 0
    for err in errors:
        total += 1
        if len(parts) >= _MAX_VALIDATION_PARTS:
            continue
        loc = ".".join(str(x) for x in err.get("loc", ()) if x != "body")
        message = _validation_message(err)
        # db_safe_text (putaran 620): lokasi extra_forbidden
        # memuat kunci asing klien apa adanya dan pesan kustom
        # validator bisa menggemakan nilai; surogat tunggal di
        # salah satunya meledakkan encode UTF-8 JSONResponse
        # handler dan 422 berubah 500, pola short_names.
        part = db_safe_text(f"{loc}: {message}" if loc else message)
        if len(part) > _MAX_VALIDATION_PART_CHARS:
            part = part[:_MAX_VALIDATION_PART_CHARS - 1] + "…"
        parts.append(part)
    summary = "; ".join(parts) or "Invalid input"
    if total > len(parts):
        summary += f"; and {total - len(parts)} more errors"
    return summary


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
    kegagalan device. Selalu disertai header Retry-After."""

    status_code = 429


def seconds_phrase(n: int) -> str:
    """Frasa detik Inggris untuk pesan 429: "1 second", "5 seconds".

    Satu sumber untuk semua pesan cooldown supaya bentuk tunggal tidak
    pernah tertulis "1 seconds" (putaran 253)."""
    return f"{n} second{'s' if n != 1 else ''}"


class NotSupportedError(AppError):
    """Kemampuan yang perintah device-nya belum terverifikasi (PRD 4.3):
    dijawab 501, bukan perintah karangan ke OLT."""

    status_code = 501


class DriverError(AppError):
    """OLT returned an error or operation could not be verified from output (PRD 4.3).

    `session_poisoned` menandai kegagalan tengah perintah yang
    meracuni sesi CLI (timeout/putus transport, putaran 242):
    sesi tidak boleh dipakai perintah berikutnya. Galat yang
    membuktikan sesi menjawab utuh (penolakan perintah, parse,
    penolakan sesi baru) tetap False.

    `disconnect_incomplete` adalah finalisasi sinyal itu
    (putaran 245): True berarti thread transport belum terbukti
    berakhir sesudah disconnect berbatas transport, sehingga
    kegagalan job tulis ber-signal ini mendapat lantai retry dan
    cap zombie yang sama dengan JobTimeoutError. Nilainya
    ditetapkan True saat galat dibungkus (belum terbukti tuntas)
    dan difinalisasi transport di akhir disconnect(): disconnect
    yang tuntas beserta thread perintah yang berakhir di dalam
    batas membuktikan tidak ada zombie, jadi nilainya False dan
    penulis berikutnya tidak ditahan. Hanya bermakna bila
    session_poisoned True.
    """

    status_code = 502
    session_poisoned = False
    disconnect_incomplete = True

class DeferExpiredError(AppError):
    """Penundaan tanpa penalti (sesi sibuk/penolakan sesi) melewati
    batasnya: job ditutup jujur sebagai gagal, tetapi kegagalan ini
    BUKAN bukti device tidak terjangkau — penyebabnya queue yang
    tidak bergerak, bukan jawaban device. Sengaja bukan subclass
    DriverError supaya _apply_failure_outcome tidak menghitungnya
    bukti konektivitas dan tidak menandai OLT sehat unreachable."""

    status_code = 409


class JobTimeoutError(AppError):
    """Batas keras eksekusi job worker tercapai (handler macet di luar
    transport: loop parser, query DB yang tidak pernah kembali).

    Sengaja BUKAN TimeoutError polos dan bukan DriverError: TimeoutError
    polos dihitung bukti konektivitas oleh _apply_failure_outcome,
    sehingga job yang macet di DB/parser menandai OLT sehat
    unreachable. Timeout transport sungguhan tidak pernah sampai ke
    worker sebagai TimeoutError polos (transport membungkusnya
    DriverError), jadi tipe khusus ini membuat batas worker jujur
    sebagai kegagalan internal yang di-retry dengan lantai delay
    khusus (thread transport zombie bisa hidup sesudah pembatalan).

    `disconnect_incomplete` (putaran 248) memfinalisasi bukti
    zombie batas keras ini dari registrasi transport eksekusi:
    True (bawaan) berarti thread transport masih mungkin hidup
    atau tidak ada bukti transport, sehingga lantai retry dan
    error_code JobTimeoutError sebagai bukti jendela klaim
    berlaku; False berarti semua transport eksekusi disconnect
    tuntas dan thread-nya terbukti berakhir, sehingga penulis
    berikutnya tidak ditahan dan error_code dicatat
    JobTimeoutCleanError oleh worker.
    """

    status_code = 504
    disconnect_incomplete = True


class LockLostError(JobTimeoutError):
    """Kunci advisory sesi tulis hilang di tengah pegangan.

    Kunci level sesi lepas diam-diam bila koneksi kuncinya mati
    (restart DB, jaringan putus): tanpa verifikasi berkala,
    pemegang lama terus mengirim perintah CLI selagi penulis
    berikutnya yang melihat kunci bebas membuka sesi config
    kedua (putaran 269 C4). Watcher kunci membatalkan pemegang
    dan galat ini menggantikan pembatalannya.

    Subclass JobTimeoutError disengaja: akibatnya sama persis
    batas keras — thread transport bisa masih mengirim perintah
    sesudah pembatalan, jadi cap zombie + lantai retry berlaku,
    dan kegagalannya bukan bukti OLT tidak terjangkau.
    """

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
    sungguhan (tanpa sesi lain aktif) tetap menandai OLT unreachable.

    `auth_refused` membedakan penolakan LOGIN (device menjawab dan
    menolak autentikasi) dari kegagalan membuka koneksi (ditolak/
    timeout/reset): hanya penolakan login yang bisa dibantah bukti
    kredensial baru diterima, sedangkan koneksi yang gagal dibuka
    tetap bukti device tidak terjangkau (putaran 122)."""

    def __init__(self, message: str, *, auth_refused: bool = False):
        super().__init__(message)
        self.auth_refused = auth_refused


# Nama exception netmiko/paramiko untuk sesi yang ditolak/ditutup perangkat
# saat login. Dicek lewat nama supaya pemanggil tidak terikat tipe
# transport tertentu.
SESSION_REFUSAL_EXCEPTION_NAMES = frozenset({
    "NetmikoAuthenticationException", "NetmikoTimeoutException",
    "AuthenticationException", "NoValidConnectionsError", "SSHException",
})


def is_session_refusal(exc: Exception) -> bool:
    """True bila kegagalan adalah penolakan sesi BARU oleh device,
    bukan kegagalan di tengah perintah dan bukan penolakan perintah.

    OSError/EOFError/TimeoutError polos SENGAJA tidak lagi termasuk:
    ketiganya juga muncul di tengah perintah (koneksi reset saat
    send_command, timeout pembacaan), dan memperlakukannya sebagai
    penolakan sesi membuat job tulis yang gagal sebagian ditunda tanpa
    menghitung gagal selamanya selama ada sesi lain aktif. Fase connect
    membungkus kegagalannya menjadi SessionRefusedError (lihat
    wrap_connect_error), jadi penolakan sesi sungguhan tetap terdeteksi.
    Satu definisi untuk worker (tunda job paralel) dan endpoint baca
    live (jawab 409 yang jelas). Keluarga SSH/netmiko mentah TIDAK
    ditambahkan di sini: yang sampai ke worker tanpa bungkus
    transport adalah kegagalan di tengah perintah, dan menundanya
    sebagai penolakan sesi baru mengulang penerapan sebagian tanpa
    penalti — pembungkus transport yang membedakan fase connect
    dari tengah perintah (putaran 134 D1)."""
    return isinstance(exc, SessionRefusedError)\
        or type(exc).__name__ in SESSION_REFUSAL_EXCEPTION_NAMES


def _mro_names(exc: BaseException) -> set[str]:
    """Nama kelas sepanjang MRO exception.

    Klasifikasi transport berbasis nama tipe persis melewatkan
    subclass: paramiko ChannelException/BadHostKeyException/
    PasswordRequiredException adalah SSHException/
    AuthenticationException lewat pewarisan, bukan lewat nama
    tipenya sendiri, dan netmiko ReadException/WriteException
    adalah NetmikoBaseException dengan cara yang sama. Nama MRO
    menangkap keluarga itu tanpa mengimpor paramiko/netmiko ke
    core (putaran 134 D1)."""
    return {cls.__name__ for cls in type(exc).__mro__}


# Keluarga galat transport CLI yang dikenal lewat MRO: paramiko
# (SSHException dan subclassnya) dan netmiko (NetmikoBaseException
# dan subclassnya: ReadException, WriteException,
# NetmikoParsingException, ConfigInvalidException,
# ConnectionException).
_TRANSPORT_FAMILY_NAMES = frozenset({"SSHException", "NetmikoBaseException"})


def is_auth_refusal(exc: Exception) -> bool:
    """True bila penolakan sesi adalah penolakan LOGIN device.

    Device menjawab dan menolak autentikasi (Netmiko/paramiko
    AuthenticationException, dibungkus wrap_connect_error menjadi
    SessionRefusedError ber-auth_refused). Koneksi ditolak/timeout/
    reset bukan penolakan login: device-nya tidak menjawab, jadi
    bukti kredensial yang baru diterima tidak membantah apa pun
    untuk kegagalan itu (putaran 122)."""
    # MRO menangkap subclass paramiko/netmiko; substring nama
    # dipertahankan untuk exception autentikasi transport yang
    # tidak mewarisi AuthenticationException paramiko.
    return bool(getattr(exc, "auth_refused", False))\
        or "AuthenticationException" in _mro_names(exc)\
        or "Authentication" in type(exc).__name__


# Nama exception timeout pembacaan netmiko di tengah perintah.
COMMAND_TIMEOUT_EXCEPTION_NAMES = frozenset({
    "ReadTimeout", "NetmikoTimeoutException", "NetmikoTimeoutError",
})


def is_session_breaking_error(exc: BaseException) -> bool:
    """True bila kegagalan di tengah perintah membuat sesi CLI tidak
    bisa dipercaya lagi: timeout wait_for luar, timeout pembacaan
    netmiko dari dalam thread (ReadTimeout dsb.), koneksi putus
    (OSError/EOFError), atau channel SSH mati di tengah perintah
    (SSHException paramiko, mis. "Socket is closed"/"Channel
    closed": channel itu tidak bisa dipakai perintah berikutnya,
    tetapi namanya sebelumnya tidak masuk daftar mana pun sehingga
    sesi tidak diracuni dan perintah berikutnya berjalan di channel
    mati — putaran 98). Sesi seperti itu wajib diracuni transport:
    thread lama bisa masih membaca/menulis di koneksi yang sama dan
    keluaran perintah berikutnya tercampur (putaran 44 D-P4).
    Keluarga SSH/netmiko dinilai lewat MRO (putaran 134 D1):
    ChannelException adalah SSHException lewat pewarisan dan
    ReadException/WriteException adalah NetmikoBaseException —
    nama tipe persis melewatkan keduanya sehingga sesi channel mati
    tidak diracuni dan perintah berikutnya berjalan di channel yang
    sama."""
    return isinstance(exc, (TimeoutError, OSError, EOFError))\
        or type(exc).__name__ in COMMAND_TIMEOUT_EXCEPTION_NAMES\
        or bool(_mro_names(exc) & _TRANSPORT_FAMILY_NAMES)


def wrap_command_error(exc: Exception) -> Exception:
    """Bungkus kegagalan di TENGAH perintah menjadi DriverError.

    Timeout pembacaan (asyncio wait_for -> TimeoutError, netmiko
    ReadTimeout) dan koneksi putus di tengah perintah (OSError/EOFError)
    adalah kegagalan device yang harus tercatat sebagai DriverError
    supaya isolasi fase job (except DriverError) benar-benar menahan
    kegagalan satu fase tanpa membatalkan fase lain. Pembatalan job
    (CancelledError dari batas keras worker) diteruskan apa adanya:
    itu bukan kegagalan device dan tidak boleh disamarkan.
    DriverError yang sudah benar (termasuk SessionRefusedError dari
    fase connect) diteruskan apa adanya. Pesan dibuat generik tanpa
    str(exc) supaya tidak ada kredensial/host yang ikut terbawa.
    """
    if isinstance(exc, DriverError):
        return exc
    if isinstance(exc, TimeoutError)\
            or type(exc).__name__ in COMMAND_TIMEOUT_EXCEPTION_NAMES:
        wrapped = DriverError("Timeout reading OLT output")
        wrapped.session_poisoned = True
        wrapped.disconnect_incomplete = True
        return wrapped
    if isinstance(exc, (OSError, EOFError)):
        wrapped = DriverError(
            "CLI connection to the OLT dropped mid-command")
        wrapped.session_poisoned = True
        wrapped.disconnect_incomplete = True
        return wrapped
    if type(exc).__name__ in SESSION_REFUSAL_EXCEPTION_NAMES\
            or _mro_names(exc) & _TRANSPORT_FAMILY_NAMES:
        # Nama penolakan sesi yang muncul DI TENGAH perintah
        # (SSHException kanal mati, AuthenticationException
        # re-auth paramiko): bukan penolakan sesi baru, perintah
        # bisa sudah teraplikasi sebagian. Diteruskan mentah,
        # is_session_refusal mengenalinya dari nama dan worker
        # menunda job tulis tanpa menghitung gagal seolah sesi
        # baru ditolak — persis yang dilarang docstring
        # SessionRefusedError. Bungkus sebagai putus di tengah
        # perintah: kegagalan sungguhan dengan retry biasa, dan
        # sesi diracuni is_session_breaking_error. Keluarga
        # SSH/netmiko lewat MRO (putaran 134 D1): ChannelException
        # dan ReadException/WriteException sebelumnya lolos
        # mentah menembus isolasi fase `except DriverError`
        # pemanggil dan tercatat "kesalahan internal".
        wrapped = DriverError(
            "CLI connection to the OLT dropped mid-command")
        wrapped.session_poisoned = True
        wrapped.disconnect_incomplete = True
        return wrapped
    return exc


def wrap_connect_error(exc: Exception) -> Exception:
    """Bungkus kegagalan fase connect menjadi SessionRefusedError.

    Dipakai transport CLI (SSH/Telnet) tepat di titik ConnectHandler:
    hanya kegagalan membuka sesi yang boleh menjadi penolakan sesi.
    Kegagalan bentuk lain (mis. bug pemrograman) diteruskan apa adanya
    supaya tidak tersamar sebagai masalah device.

    Pesan dibuat generik berkategori, TANPA str(exc) mentah: pesan
    exception netmiko/paramiko memuat rincian pengaturan device
    (host, username, device_type) dan pesan SessionRefusedError ini
    mengalir ke error_message job serta olt.last_error yang tampil
    ke pengguna dalam cakupan — kredensial tidak pernah dikembalikan
    (AGENTS.md), sama seperti wrap_command_error. Kategori sebab
    (login ditolak vs timeout vs koneksi gagal) tetap dibedakan
    supaya operator tahu tindakan berikutnya."""
    if isinstance(exc, SessionRefusedError):
        return exc
    if isinstance(exc, (OSError, EOFError))\
            or type(exc).__name__ in SESSION_REFUSAL_EXCEPTION_NAMES\
            or _mro_names(exc) & _TRANSPORT_FAMILY_NAMES:
        # Keluarga SSH/netmiko lewat MRO (putaran 134 D1):
        # BadHostKeyException/ProxyCommandFailure (SSHException)
        # dan ConnectionException (NetmikoBaseException) pada fase
        # connect sebelumnya lolos mentah dan tercatat "kesalahan
        # internal" yang di-retry, padahal sebabnya sesi gagal
        # dibuka. Kategori login dinilai dari MRO juga:
        # PasswordRequiredException adalah AuthenticationException
        # lewat pewarisan.
        names = _mro_names(exc)
        auth = "AuthenticationException" in names\
            or "Authentication" in type(exc).__name__
        if auth:
            message = "CLI login rejected by the device; check the OLT CLI credentials"
        elif isinstance(exc, TimeoutError)\
                or any("Timeout" in n for n in names):
            message = "CLI connection to the OLT timed out while opening the session"
        elif isinstance(exc, ConnectionRefusedError):
            message = "CLI connection to the OLT was refused by the device"
        else:
            message = "Failed to open a CLI session to the OLT"
        return SessionRefusedError(message, auth_refused=auth)
    return exc
