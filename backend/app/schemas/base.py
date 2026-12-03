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

from typing import ClassVar

from pydantic import BaseModel, ConfigDict, model_validator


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
