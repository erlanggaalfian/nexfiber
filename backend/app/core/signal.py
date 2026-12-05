"""Satu-satunya definisi bucket sinyal di sisi backend (DECISIONS.md "Sinyal / RX").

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

from sqlalchemy import ColumnElement

# Lantai fisik bacaan Rx GPON: decoder SNMP dan parser CLI sama-sama
# menolak di bawah -40 sebagai sentinel "belum terukur" (ada ONU
# working nyata di -30,46 dBm, jadi lantai -30 terlalu tinggi).
RX_MIN_DBM = -40.0
STRONG_DBM = -8.0
FAIR_DBM = -25.0
WEAK_DBM = -27.0
CRITICAL_DBM = -28.0

BUCKETS = ("good", "fair", "weak", "critical", "los")

# Ambang peringatan per OLT (settings OLT): bucket di atas tetap global
# dan terkunci, tetapi filter perhatian rx_warn memakai ambang OLT
# masing-masing. Nilai ini adalah fallback bila settings OLT kosong
# atau rusak; sama dengan default yang ditampilkan halaman settings.
SIGNAL_WARN_DEFAULT_DBM = -30.0
SIGNAL_CRITICAL_DEFAULT_DBM = -32.0


def _coerce_dbm(value, default: float) -> float:
    """Koersi defensif nilai dBm dari JSON settings: tipe rusak (edit DB
    manual) jatuh ke default, bukan meledak 500. Nilai di luar domain Rx
    sah (-40 <= dBm < 0) juga jatuh ke default: ambang >= 0 yang
    tersimpan dari jalur lama membuat semua ONU masuk perhatian dan
    reject_below >= 0 memperingatkan setiap authorize, padahal tidak
    ada Rx sah yang mencapai ambang itu sebagai "di bawah ambang"
    secara bermakna."""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    if out != out or abs(out) == float("inf"):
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


def valid_rx_dbm(dbm: float | None) -> float | None:
    """Rx sah hanya -40 <= dBm < 0: daya terima GPON sesudah rugi
    splitter selalu di bawah 0 dBm, dan di bawah -40 adalah sentinel
    perangkat (batas yang sama dipakai decoder SNMP dan parser CLI).
    Nilai di luar rentang adalah artefak "belum terukur", bukan
    pengukuran, jadi diperlakukan sebagai tanpa bacaan di histori,
    agregat, dan bucket — satu definisi untuk semua lapisan."""
    return dbm if dbm is not None and RX_MIN_DBM <= dbm < 0 else None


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
    raise ValueError(f"Unknown rx bucket '{bucket}'")
