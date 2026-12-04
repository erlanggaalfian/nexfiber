"""VLAN payloads (DECISIONS: fase ini backend-only; UI CRUD penuh nanti di Detail OLT).

`VlanOut` sengaja TIDAK didefinisikan di sini: shape list VLAN sudah ada di
`app.schemas.onu.VlanOut` dan dipakai GET /api/vlans (dropdown Speed Profile + Form
Otorisasi Fase C). Satu shape saja, jangan dua.
"""

from typing import Literal

from pydantic import Field, field_validator

from app.schemas.base import IdInt, PatchModel, RequestModel

def _no_control_chars(value):
    """Deskripsi VLAN masuk perintah config; newline di dalamnya adalah
    perintah tambahan di perangkat (injeksi CLI)."""
    if isinstance(value, str) and any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("tidak boleh memuat karakter kontrol atau baris baru")
    return value


def _clean_vlan_name(value):
    """Nama VLAN: tanpa karakter kontrol, spasi tepi dibuang, kosong
    sesudah strip ditolak (min_length=1 meloloskan nama spasi saja)."""
    value = _no_control_chars(value)
    if value is None:
        return value
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("tidak boleh kosong")
    return cleaned


VLAN_TYPES = "^(internet|management|voip|iptv|other)$"
TAG_ACTIONS = "^(transparent|translate|tag)$"


class VlanCreate(RequestModel):
    olt_id: IdInt | None = None  # NULL = VLAN global (semua OLT), tanpa push ke device
    vlan_id: int = Field(ge=1, le=4094)
    name: str = Field(min_length=1, max_length=100)
    type: str = Field("internet", pattern=VLAN_TYPES)
    description: str | None = Field(None, max_length=255)
    gemport: int | None = Field(None, ge=1, le=2147483647)
    tag_action: str = Field("tag", pattern=TAG_ACTIONS)
    user_vlan: int | None = Field(None, ge=1, le=4094)

    @field_validator("name", mode="after")
    @classmethod
    def _v_name(cls, v):
        return _clean_vlan_name(v)

    @field_validator("description", mode="after")
    @classmethod
    def _cli_safe_text(cls, v):
        return _no_control_chars(v)


class VlanUpdate(PatchModel):
    """Edit VLAN dari tab VLANs Detail OLT. vlan_id dan olt_id tidak bisa diubah: itu
    identitas objek di perangkat — ganti berarti hapus lalu buat lagi.
    """

    # name/type/tag_action kolom NOT NULL; sisanya boleh dikosongkan.
    CLEARABLE = frozenset({"description", "gemport", "user_vlan"})

    name: str | None = Field(None, min_length=1, max_length=100)
    type: str | None = Field(None, pattern=VLAN_TYPES)
    description: str | None = Field(None, max_length=255)
    gemport: int | None = Field(None, ge=1, le=2147483647)
    tag_action: str | None = Field(None, pattern=TAG_ACTIONS)
    user_vlan: int | None = Field(None, ge=1, le=4094)

    @field_validator("name", mode="after")
    @classmethod
    def _v_name(cls, v):
        return _clean_vlan_name(v)

    @field_validator("description", mode="after")
    @classmethod
    def _cli_safe_text(cls, v):
        return _no_control_chars(v)


class VlanPorts(RequestModel):
    """{nama_port_uplink: "tagged"|"untagged"}; port yang hilang dari map = tidak disentuh."""

    # Map kosong = cabut semua port uplink VLAN ini. Service
    # menerimanya hanya bila memang ada port terpasang
    # (allow_empty=bool(old)) dan driver punya perintah cabut
    # (`no switchport vlan`); tanpa port terpasang service menjawab
    # 422 jujur. min_length=1 lama membuat pencabutan port terakhir
    # mustahil lewat API (putaran 25).
    ports: dict[str, Literal["tagged", "untagged"]] = Field(min_length=0, max_length=64)

    @field_validator("ports", mode="after")
    @classmethod
    def _port_names(cls, v):
        # Nama port masuk perintah `interface <port>` apa adanya:
        # hanya bentuk uplink ZTE yang sah (gei/xgei + rack/slot/port,
        # pemisah _ atau -), maksimal 32 karakter. Bentuk longgar lama
        # menerima ".." dan nama karangan yang baru gagal di perangkat.
        import re

        for name in v:
            if len(name) > 32 or not re.fullmatch(r"(?i)(x?gei)[_-]\d+/\d+/\d+", name):
                raise ValueError(f"Nama port tidak valid: {name!r}")
        return v
