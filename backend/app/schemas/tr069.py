"""Payload TR-069: profil ACS, pengaturan, aksi per ONU."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from app.schemas.base import IdInt, PatchModel, RequestModel


def _strict_int_before(value):
    """Tolak bool/float sebelum koersi int Pydantic yang longgar
    (True menjadi 1, 2.0 menjadi 2): prioritas VLAN adalah angka
    bulat 0..7 yang masuk perintah CLI `tag pri N`, jadi nilai
    bukan-int harus 422 di pintu masuk, bukan dipotong diam-diam
    (putaran 51). String angka bulat tetap diterima koersi biasa."""
    if isinstance(value, bool) or isinstance(value, float):
        raise ValueError("harus angka bulat")
    return value


class Tr069SettingsOut(BaseModel):
    enabled: bool
    nbi_url: str
    cwmp_url: str


class Tr069SettingsUpdate(RequestModel):
    enabled: bool | None = None
    nbi_url: str | None = Field(None, max_length=255)
    cwmp_url: str | None = Field(None, max_length=255)


class Tr069ProfileCreate(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    acs_url: str = Field(min_length=1, max_length=255)
    username: str | None = Field(None, max_length=100)
    password: str | None = Field(None, max_length=255)
    periodic_inform_interval: int = Field(300, ge=30, le=86400)
    mgmt_vlan: int | None = Field(None, ge=1, le=4094)
    mgmt_priority: int = Field(2, ge=0, le=7)
    vlan_mode: Literal["management", "internet"] = "management"
    is_default: bool = False
    is_active: bool = True
    description: str | None = Field(None, max_length=255)

    _v_mgmt_priority = field_validator("mgmt_priority", mode="before")(
        _strict_int_before)


class Tr069ProfileUpdate(PatchModel):
    name: str | None = Field(None, min_length=1, max_length=100)
    acs_url: str | None = Field(None, min_length=1, max_length=255)
    username: str | None = Field(None, max_length=100)
    password: str | None = Field(None, max_length=255)
    periodic_inform_interval: int | None = Field(None, ge=30, le=86400)
    mgmt_vlan: int | None = Field(None, ge=1, le=4094)
    mgmt_priority: int | None = Field(None, ge=0, le=7)
    vlan_mode: Literal["management", "internet"] | None = None
    is_default: bool | None = None
    is_active: bool | None = None
    description: str | None = Field(None, max_length=255)

    # password null eksplisit mengosongkan kata sandi tersimpan
    # (jalan keluar pasangan kredensial); password kosong/absen
    # tetap berarti pertahankan, sama seperti form.
    CLEARABLE = {"username", "password", "mgmt_vlan", "description"}

    _v_mgmt_priority = field_validator("mgmt_priority", mode="before")(
        _strict_int_before)


class Tr069ProfileOut(BaseModel):
    id: int
    name: str
    acs_url: str
    username: str | None
    has_password: bool
    periodic_inform_interval: int
    mgmt_vlan: int | None
    mgmt_priority: int
    vlan_mode: str
    is_default: bool
    is_active: bool
    description: str | None
    created_at: datetime
    updated_at: datetime


class Tr069ServiceOut(BaseModel):
    name: str
    port: int
    status: str
    http_code: int


class Tr069StatusOut(BaseModel):
    enabled: bool
    cwmp_url: str
    nbi_url: str
    services: dict[str, Tr069ServiceOut]
    nbi_ok: bool
    device_count: int
    online_24h: int
    faults_count: int
    tr069_onu_count: int


class Tr069DeviceRow(BaseModel):
    device_id: str
    serial_number: str | None
    manufacturer: str | None
    model: str | None
    software_version: str | None
    last_inform: str | None
    optical_power: object | None
    onu_id: int | None
    onu_name: str | None
    config_method: str | None


class Tr069FaultRow(BaseModel):
    id: str | None
    device_id: str | None
    code: str | None
    message: str | None
    detail: object | None
    timestamp: str | None
    retries: int | None


class Tr069GenericItem(RequestModel):
    path: str = Field(min_length=1, max_length=300)
    value: object = ""
    type: str = Field("xsd:string", max_length=30)


class Tr069ActionBody(RequestModel):
    profile_id: IdInt | None = None
    # Override mode VLAN untuk push ini (popup pemilih profil).
    # Tanpa field ini RequestModel extra=forbid menolak setiap push
    # dari UI dengan 422 (putaran 25).
    vlan_mode: Literal["management", "internet"] | None = None
    section: Literal["ppp", "wlan", "ip", "generic", "security",
                     "security_fh",
                     "lan_dhcp", "lan_port", "voice", "general",
                     "port_forward", "wan_mode"] | None = None
    # Batas sama dengan validator service (index 1-64, refresh maks
    # 8 path, generic maks 64 parameter): OpenAPI mengiklankan
    # kontrak yang sama dengan yang ditegakkan service, dan nilai
    # raksasa ditolak 422 di pintu masuk.
    index: int | None = Field(None, ge=1, le=64)
    paths: list[Annotated[str, Field(max_length=300)]] | None = Field(
        None, max_length=8)
    path: str | None = Field(None, max_length=300)
    fields: dict | None = None
    items: list[Tr069GenericItem] | None = Field(None, max_length=64)
    wlan_index: int = Field(1, ge=1, le=32)
    base_path: str | None = Field(None, max_length=300)
