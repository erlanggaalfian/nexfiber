"""Base skema request: satu definisi untuk seluruh API.

`RequestModel` menolak field asing (`extra="forbid"`): sebelumnya Pydantic
mengabaikan kunci tak dikenal, sehingga PATCH dengan typo field menjawab
200 tanpa mengubah apa pun — API berbohong sukses dan kesalahan klien
tidak pernah terlihat.

`PatchModel` menambah aturan null eksplisit untuk skema PATCH parsial:
field yang tidak boleh dikosongkan (`CLEARABLE` adalah pengecualiannya)
ditolak 422 bila dikirim `null`, bukan diteruskan ke kolom NOT NULL yang
meledak IntegrityError 500 atau mengosongkan kolom secara diam-diam
menjadi tak konsisten. Field yang tidak dikirim tetap tidak berubah
(`model_dump(exclude_unset=True)` di service tidak berubah). String
kosong "" tidak ditolak di sini: validator mode="before" melihat input
mentah, dan "" tetap menjadi None lewat `clean_optional_text` untuk
field opsional seperti sebelumnya.
"""

from decimal import Decimal
from typing import Annotated, ClassVar

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    model_validator,
)

from app.core.payload_int import safe_float


def reject_bool_float(value):
    """Tolak bool/float sebelum koersi int Pydantic yang longgar
    (True menjadi 1, 5.0 menjadi 5): id true menyamar sebagai baris
    1 dan angka pecahan terpotong diam-diam. String angka bulat
    tetap diterima koersi biasa, sama seperti query string dan
    strict_int payload (putaran 85)."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("must be an integer")
    return value


def reject_bool(value):
    """Tolak bool sebelum koersi float Pydantic yang longgar (True
    menjadi 1.0): koordinat dan ambang dBm true tidak boleh menjadi
    angka 1.0 diam-diam. Int sejati dan string angka tetap sah
    (putaran 85)."""
    if isinstance(value, bool):
        raise ValueError("must be a number")
    return value


# Angka bulat request: int sejati atau string angka bulat, bukan
# bool/float. Dipakai semua field int skema request menggantikan
# int polos yang koersinya longgar.
StrictInt = Annotated[int, BeforeValidator(reject_bool_float)]

# Angka desimal request: bukan bool.
StrictFloat = Annotated[float, BeforeValidator(reject_bool)]


def reject_non_bool(value):
    """Tolak non-bool sebelum koersi bool Pydantic yang longgar
    (1, "yes", "on", 1.0 semuanya menjadi True): field bool
    request menulis state device, menghapus kredensial
    tersimpan, dan melewati gerbang konfirmasi eksplisit, jadi
    hanya true/false JSON sejati yang sah (putaran 157)."""
    if not isinstance(value, bool):
        raise ValueError("must be true/false")
    return value


def reject_non_bool_or_none(value):
    if value is None:
        return value
    return reject_non_bool(value)


# Bool request: hanya true/false JSON.
StrictBool = Annotated[bool, BeforeValidator(reject_non_bool)]
StrictBoolOpt = Annotated[bool | None, BeforeValidator(reject_non_bool_or_none)]


def finite_or_none(value):
    """Nilai respons float non-finite menjadi None (tanpa bacaan).

    Kolom Numeric bisa menyimpan NaN/Infinity dari baris warisan atau
    suntingan manual; jalur tulis kini menolaknya, tetapi baris lama
    tidak ikut bersih. Float NaN yang lolos ke respons diserialisasi
    json.dumps sebagai token NaN (bukan JSON sah), sehingga satu
    baris rusak membuat seluruh respons tidak bisa di-parse klien.
    Nilai non-finite bukan pengukuran: sajikan sebagai tanpa bacaan,
    pola yang sama dengan valid_rx_dbm untuk domain Rx.

    Satu definisi koersi safe_float (putaran 148): bentuk lama
    mengembalikan inf untuk Decimal raksasa berhingga
    (1E+999 float()-nya inf, lolos cek is_finite Decimal) dan
    meneruskan int raksasa apa adanya sampai validasi float
    Pydantic meledak menjadi 500 respons; bool True menjadi
    pengukuran 1.0 diam-diam. Ketiganya kini tanpa bacaan
    (putaran 151)."""
    return safe_float(value)


# Angka desimal respons yang boleh kosong: Decimal/float
# non-finite menjadi None. Validator membungkus union-nya utuh:
# BeforeValidator pada cabang float saja tidak jatuh ke cabang
# None sesudah mengubah NaN menjadi None (union cerdas memilih
# cabang float untuk input Decimal, lalu validasi float atas None
# gagal), jadi bentuk `FiniteFloat | None` tidak dipakai.
FiniteFloat = Annotated[float | None, BeforeValidator(finite_or_none)]

# Batas id bigint Postgres (temuan T7): id di atas nilai ini meledak
# DataError 22003 saat dibandingkan ke kolom bigint dan dulu menjawab
# 500. Semua parameter id (path, query, body) dibatasi ke rentang ini
# supaya jawabannya 422/404 yang jujur.
BIGINT_MAX = 9223372036854775807

# Id positif dalam rentang bigint, untuk field body/query. Field opsional
# ditulis `IdInt | None = None`; batasnya tetap berlaku untuk nilai yang
# dikirim.
IdInt = Annotated[StrictInt, Field(ge=1, le=BIGINT_MAX)]

# Id pada path/query wajib router: batas yang sama, tanpa default.
PathId = Annotated[StrictInt, Field(ge=1, le=BIGINT_MAX)]

# Nomor seri pada path: kolomnya String(50), jadi nilai lebih panjang
# tidak mungkin cocok dan dijawab 422 di pintu masuk, bukan diteruskan
# ke query perbandingan yang pasti kosong.
SerialPath = Annotated[str, Field(max_length=50)]

# Slot/port PON dibandingkan ke kolom Integer (int4), bukan bigint:
# batasnya rentang int4 supaya nilai raksasa menjawab 422, bukan galat
# encoding parameter di driver database.
SlotPort = Annotated[StrictInt, Field(ge=0, le=2147483647)]

# Port splitter juga kolom Integer (onus.splitter_port): batas int4
# yang sama, mulai dari 1. Batas BIGINT lama meloloskan nilai di atas
# int4 sampai flush meledak DataError 500.
SplitterPort = Annotated[StrictInt, Field(ge=1, le=2147483647)]


def check_coordinate_pair(latitude, longitude) -> None:
    """Pasangan koordinat wajib utuh: keduanya terisi atau keduanya kosong.

    Lintang tanpa bujur (atau sebaliknya) bukan lokasi: tautan peta
    tidak bisa dibentuk dan nilai separuhnya menyesatkan. Frontend
    sudah menjaganya di modal lokasi; aturan yang sama wajib ada di
    server (validasi lengkap di server, bukan hanya di frontend).
    Satu definisi untuk validator skema badan penuh dan cek keadaan
    akhir PATCH di service.

    Nilai yang terisi juga wajib angka finite dalam rentang bumi
    (putaran 115): gerbang service non-router sebelumnya hanya
    menilai pasangan, jadi latitude 999 atau NaN tersimpan lalu
    tampil sebagai pasangan pincang (NaN dibaca None oleh
    FiniteFloat) di respons."""
    if (latitude is None) != (longitude is None):
        raise ValueError(
            "Latitude and longitude must be provided together or both left empty")
    for label, value, lo, hi in (
            ("Latitude", latitude, -90, 90), ("Longitude", longitude, -180, 180)):
        if value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
            raise ValueError(f"{label} must be a number {lo}..{hi}")
        # safe_float, bukan float() polos: int raksasa melempar
        # OverflowError yang lolos dari pembungkus ValueError
        # pemanggil menjadi 500, bukan 422 (putaran 151).
        number = safe_float(value)
        if number is None or not lo <= number <= hi:
            raise ValueError(f"{label} must be a number {lo}..{hi}")
        # Kolom koordinat Numeric(9,6) di semua model: desimal
        # ketujuh dan seterusnya dibulatkan Postgres diam-diam
        # (-7.1234567 tersimpan -7.123457) sehingga nilai yang
        # dijawab sukses bukan nilai yang dikirim operator.
        # Frontend sudah menahan 6 desimal (F273-1); server
        # menegakkan batas yang sama (putaran 274). repr float
        # adalah bentuk desimal terpendek yang kembali ke float
        # yang sama, jadi hitungan desimalnya mengikuti angka
        # yang benar-benar dikirim, bukan artefak biner.
        if Decimal(repr(number)).as_tuple().exponent < -6:
            raise ValueError(
                f"{label} must have at most 6 decimal places")


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PatchModel(RequestModel):
    # Field yang boleh dikosongkan eksplisit dengan null pada PATCH.
    # Turunan wajib mengisi daftarnya mengikuti nullability kolom dan
    # semantik service yang sudah ada; field di luar daftar ini menolak
    # null eksplisit.
    CLEARABLE: ClassVar[frozenset[str]] = frozenset()

    @model_validator(mode="before")
    @classmethod
    def _reject_explicit_nulls(cls, data):
        if isinstance(data, dict):
            for key, value in data.items():
                if value is None and key in cls.model_fields\
                        and key not in cls.CLEARABLE:
                    raise ValueError(
                        f"Field '{key}' must not be null; "
                        "omit this field if you do not want to change it")
        return data
