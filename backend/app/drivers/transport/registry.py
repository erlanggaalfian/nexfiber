"""Registrasi transport CLI per eksekusi (putaran 248).

Sinyal zombie putaran 245 hidup di objek galat/hasil yang
didaftarkan ke transport-nya, tetapi batas keras worker
mengganti CancelledError terfinalisasi itu menjadi
JobTimeoutError baru sehingga bukti disconnect tuntas hilang di
tengah jalan. Registrasi ini menyimpan transport-nya sendiri:
transport mendaftar saat connect() dimulai ke daftar milik
konteks eksekusi saat ini (satu job worker atau satu aksi
sinkron API), dan disconnect() memfinalisasi
disconnect_incomplete-nya seperti putaran 245. Sesudah
eksekusi berakhir, pemanggil membaca daftar itu: semua
transport tuntas berarti setiap thread perintah terbukti
berakhir; satu saja tidak tuntas berarti zombie masih mungkin;
daftar kosong berarti tidak ada bukti transport (konservatif).

Daftar disimpan di ContextVar: task anak (gather sesi sejajar)
mewarisi konteks pemanggilnya sehingga transport yang dibuat di
task anak mendaftar ke daftar yang sama.
"""

import contextvars

_transports: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "nexfiber_cli_transports", default=None)


def begin_transport_tracking() -> contextvars.Token:
    """Mulai daftar registrasi baru untuk eksekusi ini.

    Kembalikan token untuk reset_transport_tracking sesudah
    eksekusi berakhir. Worker memanggil ini per job supaya bukti
    job sebelumnya tidak ikut dinilai.
    """
    return _transports.set([])


def reset_transport_tracking(token: contextvars.Token) -> None:
    _transports.reset(token)


def ensure_transport_tracking() -> list:
    """Daftar registrasi eksekusi ini; buat bila belum ada.

    Jalur sinkron API (run_action, probe community) memakai ini:
    di dalam job worker daftar worker yang sudah aktif dipakai
    apa adanya (transport job tidak boleh hilang dari penilaian
    batas keras worker), di request API daftar baru dimulai.
    Daftar hidup di konteks task request/job itu sendiri,
    jadi tidak bocor ke eksekusi lain.
    """
    transports = _transports.get()
    if transports is None:
        transports = []
        _transports.set(transports)
    return transports


def track_transport(transport: object) -> None:
    """Daftarkan transport yang mulai connect ke eksekusi ini.

    Tanpa daftar aktif (pemanggil lama/tes langsung) pendaftaran
    dilewati diam-diam: penilaian zombie jalur itu tetap memakai
    sinyal per-galat putaran 245.
    """
    transports = _transports.get()
    if transports is not None:
        transports.append(transport)


def transports_disconnect_incomplete() -> bool | None:
    """Penilaian zombie dari registrasi eksekusi ini.

    None: tidak ada transport terdaftar, tidak ada bukti.
    True: sekurang-kurangnya satu transport disconnect-nya
    tidak tuntas (thread-nya masih mungkin hidup).
    False: semua transport terdaftar disconnect tuntas dan
    thread-nya terbukti berakhir.
    """
    transports = _transports.get()
    if not transports:
        return None
    return any(
        bool(getattr(t, "disconnect_incomplete", True))
        for t in transports)


def zombie_proven_clean(exc: BaseException | None = None) -> bool:
    """True hanya bila tidak ada thread transport yang mungkin hidup.

    Bukti registrasi menang atas atribut satu galat: satu
    transport zombie membatalkan bukti bersih galat lain,
    karena sesi sejajar bisa meninggalkan thread yang tidak
    terwakili galat ini. Tanpa registrasi transport, atribut
    disconnect_incomplete False pada galat (finalisasi
    putaran 245) adalah buktinya. Selain itu belum terbukti
    bersih dan pemanggil tetap konservatif.
    """
    verdict = transports_disconnect_incomplete()
    if verdict is not None:
        return verdict is False
    return getattr(exc, "disconnect_incomplete", True) is False
