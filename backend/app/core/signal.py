"""Satu-satunya definisi bucket signal di sisi backend (DECISIONS.md "Signal / RX").

4 bucket + LOS, dipakai filter tabel Configured dan export CSV. Batasnya WAJIB sama persis
dengan `rxBucket()` di frontend/src/components/data.tsx — kalau salah satu diubah, ubah
keduanya. Jangan tulis ulang perbandingan dBm di repository/service/router manapun; panggil
`rx_bucket()` atau `bucket_filter()` dari sini.

  Good     : -25 .. -8 dBm
  Fair     : -27 .. -25
  Weak     : -28 .. -27
  Critical : <= -28, ATAU > -8 (kelewat kuat)
  LOS      : tanpa nilai
"""

import re
from datetime import UTC, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import ColumnElement, case, func, literal_column

from app.core.payload_int import safe_float

# Lantai fisik bacaan Rx GPON: decoder SNMP dan parser CLI sama-sama
# menolak di bawah -40 sebagai sentinel "belum terukur" (ada ONU
# working nyata di -30,46 dBm, jadi lantai -30 terlalu tinggi).
RX_MIN_DBM = -40.0
STRONG_DBM = -8.0
FAIR_DBM = -25.0
WEAK_DBM = -27.0
CRITICAL_DBM = -28.0

BUCKETS = ("good", "fair", "weak", "critical", "los")

# Peringkat keparahan status ONU untuk titik histori sinyal: status
# titik bucket adalah status TERBURUK bucket itu. Satu definisi di
# sini dipakai agregasi Python (onu_service) dan CASE SQL
# (onu_repo); sebelumnya keduanya menulis peringkat yang sama dua
# kali dan bisa berpisah diam-diam (putaran 97). Status di luar
# peta (baris lama/rusak) berperingkat seperti "unknown".
SIGNAL_STATUS_RANK = {
    "online": 1, "unknown": 2, "offline": 3,
    "power_off": 4, "dying_gasp": 5, "los": 6,
}
SIGNAL_RANK_STATUS = {rank: status
                      for status, rank in SIGNAL_STATUS_RANK.items()}


def signal_status_rank_case(status_col: ColumnElement) -> ColumnElement:
    """CASE SQL peringkat status: bayangan SIGNAL_STATUS_RANK di atas."""
    return case(
        *((status_col == status, rank)
          for status, rank in SIGNAL_STATUS_RANK.items()
          if status != "unknown"),
        else_=SIGNAL_STATUS_RANK["unknown"],
    )

# Ambang peringatan per OLT (settings OLT): bucket di atas tetap global
# dan terkunci, tetapi filter perhatian rx_warn memakai ambang OLT
# masing-masing. Nilai ini adalah fallback bila settings OLT kosong
# atau rusak; sama dengan default yang ditampilkan halaman settings.
SIGNAL_WARN_DEFAULT_DBM = -30.0
SIGNAL_CRITICAL_DEFAULT_DBM = -32.0


# Bentuk teks angka kanonis yang sama dengan regex _olt_warn_expr
# (onu_repo): jalur SQL dan jalur Python menilai ambang yang sama,
# jadi teks yang diterima keduanya harus himpunan yang sama persis.
# Jangkar \A..\Z, bukan ^..$: $ Python (dan ARE Postgres) cocok
# sebelum newline penutup, sehingga "-25\n" lolos di satu sisi
# sebagai angka sah.
_CANONICAL_DBM_TEXT = re.compile(r"\A-?[0-9]+(\.[0-9]+)?\Z")


def _coerce_dbm(value, default: float) -> float:
    """Koersi defensif nilai dBm dari JSON settings: tipe rusak (edit DB
    manual) jatuh ke default, bukan meledak 500. Nilai di luar domain Rx
    sah (-40 <= dBm < 0) juga jatuh ke default: ambang >= 0 yang
    tersimpan dari jalur lama membuat semua ONU masuk perhatian dan
    reject_below >= 0 memperingatkan setiap authorize, padahal tidak
    ada Rx sah yang mencapai ambang itu sebagai "di bawah ambang"
    secara bermakna."""
    # Teks hanya diterima dalam bentuk kanonis regex SQL
    # _olt_warn_expr (putaran 262): float() Python menerima
    # " -25 ", "-2.5e1", "-25.", "-.5", dan "-2_5" yang regex
    # SQL menolak, sehingga ambang jalur Python (daftar utama
    # berambang terhitung + tampilan settings) menyimpang dari
    # ambang jalur SQL cadangan untuk settings string hasil
    # edit manual yang sama. Angka JSON sejati tidak berubah:
    # astext-nya selalu bentuk kanonis ini.
    if isinstance(value, str) and not _CANONICAL_DBM_TEXT.match(value):
        return default
    # safe_float, bukan float() polos: int JSONB raksasa melempar
    # OverflowError (bukan inf), dan bool bukan ambang 1.0
    # (putaran 148).
    out = safe_float(value)
    if out is None:
        return default
    return out if RX_MIN_DBM <= out < 0 else default


def signal_warn_dbm_value(value) -> float:
    """Ambang peringatan dari satu nilai mentah `signal_warn_dbm`.

    Definisi tunggal koersi ambang: olt_signal_warn_dbm membaca nilai
    dari dict settings, sedangkan jalur ambang per OLT di onu_repo
    membaca nilai yang sama sebagai teks JSONB (`->>` astext) supaya
    JSONB settings utuh tidak ikut menyeberang per OLT. Keduanya lewat
    fungsi ini sehingga bentuk teks dan bentuk dict tidak menyimpang:
    angka JSON menjadi teks angkanya (float() sama), string angka
    tetap string angka, bool/objek/null menjadi teks yang float()-nya
    gagal atau di luar domain dan jatuh ke default yang sama."""
    return _coerce_dbm(value, SIGNAL_WARN_DEFAULT_DBM)


def olt_signal_warn_dbm(settings) -> float:
    if not isinstance(settings, dict):
        return SIGNAL_WARN_DEFAULT_DBM
    return signal_warn_dbm_value(settings.get("signal_warn_dbm"))


def olt_signal_critical_dbm(settings) -> float:
    if not isinstance(settings, dict):
        return SIGNAL_CRITICAL_DEFAULT_DBM
    return _coerce_dbm(settings.get("signal_critical_dbm"),
                       SIGNAL_CRITICAL_DEFAULT_DBM)


def olt_reject_below_dbm(settings) -> float | None:
    if not isinstance(settings, dict):
        return None
    value = settings.get("reject_below_dbm")
    if value is None:
        return None
    out = _coerce_dbm(value, float("nan"))
    return None if out != out else out


# Kolom optik baris ONU (models/onu.py): satu definisi untuk semua
# jalur yang mengosongkan optik saat ONU mati (sinkron status,
# absent, eviksi posisi, reboot/reset ACS). ONU mati tidak punya
# nilai optik; angka terakhir hanya boleh hidup di riwayat
# (onu_signal_history), dibiarkan di baris ONU membuat UI
# menampilkan Rx/Tx lama seolah bacaan kini.
OPTICAL_COLUMNS = ("rx_power_dbm", "tx_power_dbm", "olt_rx_power_dbm",
                   "temperature_c", "voltage_v", "bias_current_ma")


def clear_optical(onu) -> None:
    """Kosongkan seluruh kolom optik satu baris ONU (tanpa commit)."""
    for column in OPTICAL_COLUMNS:
        setattr(onu, column, None)


def same_numeric_2dp(current, new) -> bool:
    """Kesamaan nilai kolom Numeric(.,2) sesudah kuantisasi 2 desimal.

    Sampel driver datang sebagai float, nilai tersimpan Decimal:
    perbandingan == polos menilai -22.44 float tidak sama dengan
    Decimal('-22.44'), sehingga SQLAlchemy menandai baris kotor dan
    UPDATE tetap terkirim walau nilai yang akan tersimpan tidak
    berubah. Kuantisasi HALF_UP meniru pembulatan Numeric Postgres
    (setengah menjauhi nol), jadi nilai yang lolos perbandingan ini
    memang menghasilkan nilai tersimpan yang sama persis."""
    if current is None or new is None:
        return current is None and new is None
    quant = Decimal("0.01")
    try:
        return (Decimal(str(current)).quantize(quant, rounding=ROUND_HALF_UP)
                == Decimal(str(new)).quantize(quant, rounding=ROUND_HALF_UP))
    except (ArithmeticError, ValueError):
        return False


# Umur maksimum cap kesegaran baris ONU sebelum cap ditulis ulang
# walau tidak ada nilai lain yang berubah. Cap last_sync_at berarti
# "terkonfirmasi di perangkat" (terisi = pernah terkonfirmasi,
# penjaga auto-hapus inventaris) dan last_seen_at berarti "terakhir
# terlihat online"; keduanya dibaca tampilan/sortir, bukan logika
# kesegaran. Bentuk lama menulis cap baru pada SETIAP siklus sinkron
# untuk seluruh armada (status tiap menit, optik tiap 15 menit):
# terukur produksi 2026-12-07 tabel onus 5,69 juta UPDATE dengan
# hanya 34 persen HOT, heap 144 MB + indeks 235 MB untuk 2.305
# baris aktif, dan 73,1 persen sampel optik berurutan identik.
# Cap yang menua melewati ambang ini tetap disegarkan, jadi cap
# tidak pernah berbohong lebih dari ambang ini.
SYNC_STAMP_MAX_AGE = timedelta(hours=1)
# 29 menit (putaran 213 E, dari 9 menit putaran 141 dan 4 menit
# putaran 120): laju sentuh last_seen terukur produksi
# 2026-12-09 ~261 UPDATE/menit untuk 2.610 ONU online (siklus
# sentuh = ambang + poll status 1 menit) dari total 1.063
# UPDATE/menit onus (704 HOT, 359 non-HOT dari transisi status
# dan perubahan Rx yang memang nyata). Ambang 29 menit
# memotong sentuh cap itu menjadi ~87/menit (~250 ribu versi
# baris + WAL per hari lebih sedikit) sementara kesegaran
# operasional tetap dijaga status hasil poll 1 menit;
# last_seen hanya dibaca tampilan/sortir/ekspor dan cap-nya
# tidak pernah berbohong lebih dari ambang ini.
SEEN_STAMP_MAX_AGE = timedelta(minutes=29)


def sync_stamp_stale(stamp, now, max_age) -> bool:
    """Cap kesegaran perlu ditulis ulang: belum ada, atau lebih tua
    dari max_age. Cap naive (objek uji) dibaca sebagai UTC."""
    if stamp is None:
        return True
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp < now - max_age


def valid_rx_dbm(dbm: float | None) -> float | None:
    """Rx sah hanya -40 <= dBm < 0: daya terima GPON sesudah rugi
    splitter selalu di bawah 0 dBm, dan di bawah -40 adalah sentinel
    device (batas yang sama dipakai decoder SNMP dan parser CLI).
    Nilai di luar rentang adalah artefak "belum terukur", bukan
    pengukuran, jadi diperlakukan sebagai tanpa bacaan di histori,
    agregat, dan bucket — satu definisi untuk semua lapisan."""
    if dbm is None:
        return None
    # Kolom Numeric mengembalikan Decimal: perbandingan urutan
    # Decimal NaN melempar InvalidOperation (bukan False seperti
    # float), jadi baris warisan/suntingan manual bernilai NaN
    # membuat histori sinyal dan ekspor CSV 500 permanen. Nilai
    # non-finite adalah tanpa bacaan, sama seperti float NaN/inf
    # yang sudah jatuh ke None lewat perbandingan rentang.
    if isinstance(dbm, Decimal) and not dbm.is_finite():
        return None
    return dbm if RX_MIN_DBM <= dbm < 0 else None


def finite_case(col: ColumnElement) -> ColumnElement:
    """CASE SQL: nilai kolom bila finite, selain itu NULL.

    Bayangan SQL dari penjaga non-finite valid_rx_dbm untuk kolom
    optik di luar domain Rx (Tx): avg() Postgres atas satu NaN
    menghasilkan NaN, jadi satu baris warisan/suntingan manual
    bernilai NaN meracuni rata-rata seluruh bucket dan token NaN
    hasil serialisasinya membuat JSON respons tidak sah. Di
    Postgres NaN dianggap lebih besar dari semua nilai lain
    (termasuk Infinity), jadi abs(col) < Infinity menyaring NaN
    dan kedua Infinity sekaligus."""
    return case((func.abs(col) < literal_column("'Infinity'::numeric"), col))


def rx_bucket(dbm: float | None) -> str:
    dbm = valid_rx_dbm(dbm)
    if dbm is None:
        return "los"
    if dbm > STRONG_DBM or dbm <= CRITICAL_DBM:
        return "critical"
    if dbm < WEAK_DBM:
        return "weak"
    if dbm < FAIR_DBM:
        return "fair"
    return "good"


def bucket_filter(col: ColumnElement, bucket: str) -> ColumnElement:
    """Predikat SQL untuk satu bucket — bayangan `rx_bucket()` di atas."""
    if bucket == "los":
        return col.is_(None) | (col >= 0) | (col < RX_MIN_DBM)
    if bucket == "critical":
        return ((col > STRONG_DBM) & (col < 0)) | ((col <= CRITICAL_DBM) & (col >= RX_MIN_DBM))
    if bucket == "weak":
        return (col > CRITICAL_DBM) & (col < WEAK_DBM)
    if bucket == "fair":
        return (col >= WEAK_DBM) & (col < FAIR_DBM)
    if bucket == "good":
        return (col >= FAIR_DBM) & (col <= STRONG_DBM)
    raise ValueError(f"Unknown Rx bucket '{bucket}'")
