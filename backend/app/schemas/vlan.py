"""VLAN payloads (DECISIONS: fase ini backend-only; UI CRUD penuh nanti di Detail OLT).

`VlanOut` sengaja TIDAK didefinisikan di sini: shape list VLAN sudah ada di
`app.schemas.onu.VlanOut` dan dipakai GET /api/vlans (dropdown Speed Profile + Form
Otorisasi Fase C). Satu shape saja, jangan dua.
"""

from typing import Literal

from pydantic import Field, field_validator, model_validator

from app.core.exceptions import short_repr
from app.schemas.base import IdInt, PatchModel, RequestModel, StrictInt
from app.schemas.master_data import clean_optional_text


def _no_control_chars(value):
    """Deskripsi VLAN masuk perintah config; newline di dalamnya adalah
    perintah tambahan di device (injeksi CLI)."""
    if isinstance(value, str) and any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("must not contain control characters or newlines")
    return value


def _clean_vlan_name(value):
    """Nama VLAN: tanpa karakter kontrol, spasi tepi dibuang, kosong
    sesudah strip ditolak (min_length=1 meloloskan nama spasi saja)."""
    value = _no_control_chars(value)
    if value is None:
        return value
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("must not be empty")
    return cleaned


VLAN_TYPES = "^(internet|management|voip|iptv|other)$"
TAG_ACTIONS = "^(transparent|translate|tag)$"


class VlanCreate(RequestModel):
    olt_id: IdInt | None = None  # NULL = VLAN global (semua OLT), tanpa push ke device
    vlan_id: StrictInt = Field(ge=1, le=4094)
    name: str = Field(min_length=1, max_length=100)
    type: str = Field("internet", pattern=VLAN_TYPES)
    description: str | None = Field(None, max_length=255)
    gemport: StrictInt | None = Field(None, ge=1, le=2147483647)
    tag_action: str = Field("tag", pattern=TAG_ACTIONS)
    user_vlan: StrictInt | None = Field(None, ge=1, le=4094)

    @field_validator("name", mode="after")
    @classmethod
    def _v_name(cls, v):
        return _clean_vlan_name(v)

    @field_validator("description", mode="after")
    @classmethod
    def _cli_safe_text(cls, v):
        # Kanonis seperti teks opsional master lain (putaran
        # 359): spasi tepi dibuang, kosong menjadi None.
        # Description spasi saja sebelumnya truthy sehingga
        # cadangan nama VLAN pada push_create tidak pernah
        # dipakai dan perintah description kosong terkirim.
        return clean_optional_text(v)

    @model_validator(mode="after")
    def _tag_pair(self):
        # Pasangan tag_action/user_vlan satu kesatuan (putaran 187):
        # user_vlan adalah target translate, jadi translate tanpa
        # target (atau target = nomor sendiri, yang berarti tanpa
        # translasi) adalah master yang berbohong, dan user_vlan
        # pada tag/transparent adalah rujukan hantu yang menghalangi
        # hapus VLAN targetnya lewat _ensure_unused padahal tidak
        # ada translasi yang memakainya. Definisi pasangan yang
        # sama ditegakkan service (keadaan akhir PATCH) dan check
        # constraint DB ck_vlans_tag_action_user_vlan.
        if self.tag_action == "translate":
            if self.user_vlan is None or self.user_vlan == self.vlan_id:
                raise ValueError(
                    "Tag action translate requires a target user VLAN "
                    "different from this VLAN")
        elif self.user_vlan is not None:
            raise ValueError(
                "User VLAN only applies to tag action translate; "
                "clear the user VLAN or choose translate")
        return self


class VlanUpdate(PatchModel):
    """Edit VLAN dari tab VLANs Detail OLT. vlan_id dan olt_id tidak bisa diubah: itu
    identitas objek di device — ganti berarti hapus lalu buat lagi.
    """

    # name/type/tag_action kolom NOT NULL; sisanya boleh dikosongkan.
    CLEARABLE = frozenset({"description", "gemport", "user_vlan"})

    name: str | None = Field(None, min_length=1, max_length=100)
    type: str | None = Field(None, pattern=VLAN_TYPES)
    description: str | None = Field(None, max_length=255)
    gemport: StrictInt | None = Field(None, ge=1, le=2147483647)
    tag_action: str | None = Field(None, pattern=TAG_ACTIONS)
    user_vlan: StrictInt | None = Field(None, ge=1, le=4094)

    @field_validator("name", mode="after")
    @classmethod
    def _v_name(cls, v):
        return _clean_vlan_name(v)

    @field_validator("description", mode="after")
    @classmethod
    def _cli_safe_text(cls, v):
        # Kanonis seperti teks opsional master lain (putaran
        # 359): spasi tepi dibuang, kosong menjadi None.
        # Description spasi saja sebelumnya truthy sehingga
        # cadangan nama VLAN pada push_create tidak pernah
        # dipakai dan perintah description kosong terkirim.
        return clean_optional_text(v)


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
        # dinilai validator uplink driver yang sama dengan jalur
        # service/worker (satu definisi: bentuk gei/xgei, digit
        # ASCII, komponen dalam batas kewajaran). Regex lokal lama
        # memakai \d yang menerima digit Unicode dan tanpa batas
        # komponen, sehingga nama mustahil lolos gerbang API dan
        # baru gagal di lapisan berikutnya (putaran 146 D3). Kunci
        # TIDAK dinormalisasi di sini: dua ejaan port yang sama
        # dengan mode bertentangan wajib ditolak service, bukan
        # tertimpa diam-diam oleh normalisasi skema.
        from app.drivers.zte_c320 import validate_uplink_name

        for name in v:
            try:
                validate_uplink_name(name)
            except ValueError as exc:
                raise ValueError(
                    f"Invalid port name: {short_repr(name)}") from exc
        return v
