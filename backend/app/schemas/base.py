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

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Literal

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
    strict_int payload (putaran 85).

    String wajib digit ASCII polos (putaran 310): koersi int
    Pydantic atas string menerima "1_0" menjadi 10, "1.0"
    menjadi 1, "+5"/" 5" menjadi 5, jadi id body menunjuk baris
    lain dari yang ditulis klien — celah yang sama dengan yang
    ditutup DigitInt pada query/path (putaran 308), kini ditutup
    juga pada body. Tanda minus tetap lolos bentuk ini; batas
    ge/le field yang menolaknya."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("must be an integer")
    if isinstance(value, str):
        import re
        if not re.fullmatch(r"-?[0-9]+", value):
            raise ValueError("must be an integer")
    return value


def reject_bool(value):
    """Tolak bool sebelum koersi float Pydantic yang longgar (True
    menjadi 1.0): koordinat dan ambang dBm true tidak boleh menjadi
    angka 1.0 diam-diam. Int sejati dan string angka tetap sah
    (putaran 85).

    String wajib desimal kanonis (putaran 310): "1_0" menjadi
    10.0 dan " 5 " menjadi 5.0 lewat koersi float Pydantic,
    jadi koordinat/ambang string asing berubah nilai diam-diam,
    cermin aturan digit polos reject_bool_float di atas."""
    if isinstance(value, bool):
        raise ValueError("must be a number")
    if isinstance(value, str):
        import re
        if not re.fullmatch(r"-?[0-9]+(\.[0-9]+)?([eE][+-]?[0-9]+)?",
                            value):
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


def parse_bool_query(value):
    """Nilai bool query Literal menjadi bool (putaran 304 A5).

    Koersi bool Pydantic menerima 1, "yes", "on", "t", "y"
    sebagai True; untuk query gerbang konfirmasi destruktif
    (confirm hapus ONU) itu berarti nilai asing lolos sebagai
    konfirmasi, bertentangan dengan kontrak StrictBool body.
    BeforeValidator tidak bisa dipakai di sini: FastAPI
    membuangnya saat membangun field bool query (terbukti
    probe putaran 304), jadi batas router memakai Literal
    "true"/"false" yang ditolak 422 untuk nilai lain, dan
    helper ini mengubahnya menjadi bool untuk service."""
    if value is None:
        return None
    return value == "true"


# Bool query: hanya teks true/false, dikonversi parse_bool_query.
StrictBoolQuery = Literal["true", "false"]
StrictBoolQueryOpt = Literal["true", "false"] | None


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


def percent_or_none(value):
    """Persen beban respons 0..100, di luar itu tanpa bacaan.

    Kolom persen OLT dibatasi check constraint dan titik tulis
    health, tetapi beban per kartu hidup di JSONB tanpa
    constraint isi: nilai mustahil warisan atau suntingan manual
    (999, -5) sebelumnya tampil sebagai beban nyata di Detail
    OLT. Domain yang sama dengan parser processor dan gerbang
    tulis health: di luar 0..100 bukan pengukuran, jadi None
    seperti nilai non-finite FiniteFloat, bukan angka karangan
    dan bukan penolakan seluruh baris atau kartunya.
    """
    number = finite_or_none(value)
    return number if number is not None and 0 <= number <= 100 else None


# Persen beban respons yang boleh kosong (cpu_pct/ram_pct OLT
# dan kartunya): satu definisi domain untuk semua permukaan.
PercentFloat = Annotated[float | None, BeforeValidator(percent_or_none)]


def bounded_int_or_none(low: int, high: int):
    """Int respons berbingkai domain parser, di luar itu None.

    Field angka yang hidup di JSONB tanpa constraint isi (potret
    uplink) sebelumnya int polos: nilai mustahil warisan atau
    suntingan manual tampil sebagai fakta, bool true menjadi 1,
    dan pecahan menggagalkan validasi sehingga seluruh potret
    dibuang. Di luar bingkai bukan pengukuran, jadi tanpa
    bacaan seperti PercentFloat, dan barisnya tetap tampil.
    String digit polos tetap diterima, sama seperti StrictInt.
    """

    def validate(value):
        if isinstance(value, bool):
            return None
        if isinstance(value, str):
            import re
            if not re.fullmatch(r"-?[0-9]+", value):
                return None
            try:
                value = int(value)
            except ValueError:
                # String digit di atas batas konversi int Python
                # (4300 digit) di luar domain mana pun: tanpa
                # bacaan, bukan ValidationError yang membuang
                # seluruh potret uplink (putaran 406, pola yang
                # sama dengan strict_int di core/payload_int.py).
                return None
        if not isinstance(value, int):
            return None
        return value if low <= value <= high else None

    return Annotated[int | None, BeforeValidator(validate)]


def bounded_text_or_none(max_len: int):
    """Teks respons berbingkai domain parser, di luar itu None.

    Pasangan bounded_int_or_none untuk field teks yang hidup
    di JSONB tanpa constraint isi (kartu OLT): parser driver
    membatasi tokennya (tipe/status 32, versi 50), tetapi
    baris warisan atau suntingan manual berteks raksasa
    sebelumnya lolos apa adanya ke respons, dan nilai
    bukan-teks menggagalkan validasi sehingga seluruh baris
    dibuang padahal identitasnya sah. Di luar bingkai bukan
    bacaan, jadi tanpa bacaan seperti PercentFloat, dan
    barisnya tetap tampil. Spasi tepi dibuang (token parser
    tidak pernah ber-spasi tepi); hasil kosong dan karakter
    kontrol bukan bacaan (putaran 448)."""

    def validate(value):
        if not isinstance(value, str):
            return None
        cleaned = value.strip()
        if not cleaned or len(cleaned) > max_len or any(
                ord(c) < 32 or ord(c) == 127 for c in cleaned):
            return None
        return cleaned

    return Annotated[str | None, BeforeValidator(validate)]


# Batas id bigint Postgres (temuan T7): id di atas nilai ini meledak
# DataError 22003 saat dibandingkan ke kolom bigint dan dulu menjawab
# 500. Semua parameter id (path, query, body) dibatasi ke rentang ini
# supaya jawabannya 422/404 yang jujur.
BIGINT_MAX = 9223372036854775807

# Id positif dalam rentang bigint, untuk field body. Field opsional
# ditulis `IdInt | None = None`; batasnya tetap berlaku untuk nilai yang
# dikirim.
IdInt = Annotated[StrictInt, Field(ge=1, le=BIGINT_MAX)]


class DigitInt(int):
    """Int query/path: hanya digit ASCII polos (putaran 308 A1).

    Koersi int Pydantic atas string query menerima "1.0" menjadi 1,
    "1_0" menjadi 10, "+5" dan " 5" menjadi 5: id/path dan paginasi
    diam-diam menunjuk baris/halaman lain dari yang ditulis klien
    (GET /api/olts/1_0 menjawab OLT 10). BeforeValidator tidak bisa
    dipakai di sini — FastAPI membuangnya saat membangun field
    query/path (terbukti probe putaran 304 dan 308) — jadi aturan
    digitnya hidup di core schema kelas ini: string harus cocok
    pola digit dulu, baru menjadi int; batas ge/le Field tetap
    dinilai sesudahnya dengan bentuk 422 yang sama. Hanya untuk
    parameter query/path (selalu string dari kawat); field body
    JSON tetap StrictInt/IdInt karena angkanya tiba sebagai int.
    """

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        from pydantic_core import core_schema

        def _digit_polus(value):
            # Int sejati hanya dari default kode (FastAPI
            # memvalidasi default query: Query(0) tiba sebagai
            # int, bukan string kawat); string kawat wajib
            # digit ASCII polos sebelum int_schema mengoersinya.
            if isinstance(value, str):
                import re
                if not re.fullmatch(r"[0-9]{1,19}", value):
                    raise ValueError("bukan digit polos")
            return value

        # int_schema dari handler(source) supaya batas Field
        # (ge/le) terlipat ke skema int seperti int biasa dan
        # OpenAPI tetap menyatakan minimum/maximum.
        return core_schema.no_info_before_validator_function(
            _digit_polus, handler(int))

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema_, handler):
        schema = handler(core_schema_)
        schema["type"] = "integer"
        return schema


# Id pada path/query router: digit polos + batas bigint yang sama.
PathId = Annotated[DigitInt, Field(ge=1, le=BIGINT_MAX)]

# Id opsional pada query router (filter): bentuk digit yang sama
# dengan PathId; IdInt body tidak dipakai di query lagi.
QueryIdInt = Annotated[DigitInt, Field(ge=1, le=BIGINT_MAX)]

# Nomor seri pada path: kolomnya String(50), jadi nilai lebih panjang
# tidak mungkin cocok dan dijawab 422 di pintu masuk, bukan diteruskan
# ke query perbandingan yang pasti kosong.
SerialPath = Annotated[str, Field(max_length=50)]


def _strict_date(value):
    """Tanggal body hanya YYYY-MM-DD atau date sejati (putaran 347).

    Koersi date Pydantic menerima epoch Unix int/float
    (1767225600 menjadi 2026-01-01 UTC) dan datetime tengah
    malam yang terpotong diam-diam: pada endpoint hapus histori
    Graph Data nilai salah kirim itu menghapus rentang hari
    lain dari tanggal WIB yang dibaca operator. Kontrak kawat
    adalah string input type=date; date sejati tetap sah untuk
    pemanggil Python, datetime bukan (subkelas date, dinilai
    lebih dulu)."""
    if isinstance(value, datetime):
        raise ValueError("must be a date YYYY-MM-DD")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        import re
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            return value
    raise ValueError("must be a date YYYY-MM-DD")


# Tanggal request: bentuk di atas, bukan epoch/datetime terpotong.
StrictDate = Annotated[date, BeforeValidator(_strict_date)]


class IsoDateTime(datetime):
    """Datetime query hanya bentuk ISO (putaran 347).

    Koersi datetime Pydantic menerima epoch polos query
    ("1767225600") sebagai UTC, padahal datetime naive ISO
    pada filter Logs dibaca WIB: dua tafsir zona untuk bentuk
    tanpa offset yang sama. BeforeValidator tidak bisa dipakai
    di query (FastAPI membuangnya, pola DigitInt), jadi aturan
    bentuknya hidup di core schema kelas ini; penguraian ISO
    dan penolakan tanggal mustahil tetap milik skema datetime
    Pydantic sesudahnya."""

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        from pydantic_core import core_schema

        def _iso(value):
            if isinstance(value, str):
                import re
                if not re.fullmatch(
                        r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
                        r"([Tt ][0-9]{2}:[0-9]{2}"
                        r"(:[0-9]{2}(\.[0-9]+)?)?"
                        r"([Zz]|[+-][0-9]{2}:?[0-9]{2})?)?",
                        value):
                    raise ValueError("must be an ISO date-time")
            return value

        return core_schema.no_info_before_validator_function(
            _iso, handler(datetime))

    @classmethod
    def __get_pydantic_json_schema__(cls, core_schema_, handler):
        schema = handler(core_schema_)
        schema["type"] = "string"
        schema["format"] = "date-time"
        return schema

# Slot/port PON dibandingkan ke kolom Integer (int4), bukan bigint:
# batasnya rentang int4 supaya nilai raksasa menjawab 422, bukan galat
# encoding parameter di driver database.
SlotPort = Annotated[DigitInt, Field(ge=0, le=2147483647)]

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
