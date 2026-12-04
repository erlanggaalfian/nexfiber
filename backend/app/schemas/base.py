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

from typing import Annotated, ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

# Batas id bigint Postgres (temuan T7): id di atas nilai ini meledak
# DataError 22003 saat dibandingkan ke kolom bigint dan dulu menjawab
# 500. Semua parameter id (path, query, body) dibatasi ke rentang ini
# supaya jawabannya 422/404 yang jujur.
BIGINT_MAX = 9223372036854775807

# Id positif dalam rentang bigint, untuk field body/query. Field opsional
# ditulis `IdInt | None = None`; batasnya tetap berlaku untuk nilai yang
# dikirim.
IdInt = Annotated[int, Field(ge=1, le=BIGINT_MAX)]

# Id pada path/query wajib router: batas yang sama, tanpa default.
PathId = Annotated[int, Field(ge=1, le=BIGINT_MAX)]

# Nomor seri pada path: kolomnya String(50), jadi nilai lebih panjang
# tidak mungkin cocok dan dijawab 422 di pintu masuk, bukan diteruskan
# ke query perbandingan yang pasti kosong.
SerialPath = Annotated[str, Field(max_length=50)]

# Slot/port PON dibandingkan ke kolom Integer (int4), bukan bigint:
# batasnya rentang int4 supaya nilai raksasa menjawab 422, bukan galat
# encoding parameter di driver database.
SlotPort = Annotated[int, Field(ge=0, le=2147483647)]

# Port splitter juga kolom Integer (onus.splitter_port): batas int4
# yang sama, mulai dari 1. Batas BIGINT lama meloloskan nilai di atas
# int4 sampai flush meledak DataError 500.
SplitterPort = Annotated[int, Field(ge=1, le=2147483647)]


def check_coordinate_pair(latitude, longitude) -> None:
    """Pasangan koordinat wajib utuh: keduanya terisi atau keduanya kosong.

    Lintang tanpa bujur (atau sebaliknya) bukan lokasi: tautan peta
    tidak bisa dibentuk dan nilai separuhnya menyesatkan. Frontend
    sudah menjaganya di modal lokasi; aturan yang sama wajib ada di
    server (validasi lengkap di server, bukan hanya di frontend).
    Satu definisi untuk validator skema badan penuh dan cek keadaan
    akhir PATCH di service."""
    if (latitude is None) != (longitude is None):
        raise ValueError(
            "Lintang dan bujur wajib diisi berpasangan atau dikosongkan keduanya")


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
                if value is None and key in cls.model_fields \
                        and key not in cls.CLEARABLE:
                    raise ValueError(
                        f"Field '{key}' tidak boleh null; "
                        "hilangkan field itu bila tidak ingin mengubahnya")
        return data
