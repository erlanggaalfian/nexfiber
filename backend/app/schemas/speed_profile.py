"""Speed Profile payloads (PRD 3.4.12). Shape list = `app.schemas.onu.SpeedProfileOut`,
dipakai GET /api/speed-profiles; di sini hanya create/update + detail halaman Settings.

Opsi A (TODO Speed Profile pisah Download/Upload): satu baris = satu arah lewat
`direction`, `speed_kbps` menggantikan pasangan download_kbps/upload_kbps lama.
"""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from app.core.serial import CLI_TOKEN_PATTERN
from app.schemas.base import IdInt, PatchModel, RequestModel, StrictBoolOpt, StrictInt
from app.schemas.master_data import (
    clean_name,
    clean_optional_text,
    required_text_out,
)

# Nama profil masuk perintah perangkat sebagai token (`profile tcont
# <nama>_UP`): tanpa spasi/titik-koma, dan maks 61 supaya nama+suffix
# _UP/_DN tetap di bawah batas builder 64. Nama ber-spasi menggeser
# argumen perintah; nama 65+ gagal di builder authorize sesudah entry
# ONU terbuat.
PROFILE_NAME = Field(min_length=1, max_length=61, pattern=CLI_TOKEN_PATTERN)

KBPS = Field(ge=64, le=10_000_000)
Direction = Literal["download", "upload"]


class SpeedProfileCreate(RequestModel):
    name: str = PROFILE_NAME
    direction: Direction
    speed_kbps: StrictInt = KBPS
    olt_id: IdInt | None = None  # NULL = berlaku semua OLT
    vlan_db_id: IdInt | None = None  # id baris tabel vlans (dropdown, read-only di halaman ini)
    description: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_description = field_validator("description")(clean_optional_text)


class SpeedProfileUpdate(PatchModel):
    # olt_id/vlan_db_id null = berlaku semua OLT / tanpa VLAN;
    # name, speed_kbps, is_active kolom NOT NULL.
    CLEARABLE = frozenset({"olt_id", "vlan_db_id", "description"})

    name: str | None = Field(None, min_length=1, max_length=61, pattern=CLI_TOKEN_PATTERN)
    speed_kbps: StrictInt | None = Field(None, ge=64, le=10_000_000)
    olt_id: IdInt | None = None
    vlan_db_id: IdInt | None = None
    description: str | None = Field(None, max_length=255)
    is_active: StrictBoolOpt = None

    _v_name = field_validator("name")(clean_name)
    _v_description = field_validator("description")(clean_optional_text)


class SpeedProfileRow(BaseModel):
    """Baris tabel Settings → Speed Profile: data profile + VLAN terpilih + jumlah ONU."""

    id: int
    name: str
    # str toleran, bukan Literal (putaran 304 B3): kolom
    # direction memakai TolerantEnum, dan nilai asing dari
    # skenario rollback kode tidak boleh menjatuhkan seluruh
    # daftar menjadi 500. Literal tetap pada skema Create.
    direction: str
    speed_kbps: int
    olt_id: int | None
    olt_name: str | None
    vlan_db_id: int | None
    vlan_id: int | None
    vlan_name: str | None
    device_profile_id: str | None
    description: str | None
    is_active: bool
    onu_count: int

    # Nama join OLT/VLAN kanonis domain tulisnya (putaran 554,
    # pola required_text_out 541): keduanya maks 100 di jalur
    # tulis; warisan ber-spasi tepi tidak tampil mentah di
    # tabel Settings, di luar domain tampil apa adanya.
    _v_joined_names = field_validator(
        "olt_name", "vlan_name", mode="before")(required_text_out(100))
