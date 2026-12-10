"""Payload VPN Tunnels."""

from datetime import datetime

from typing import Annotated

from pydantic import BaseModel, Field, field_validator

from app.schemas.base import PatchModel, RequestModel, StrictBoolOpt, StrictInt

# Route CIDR sah terpanjang 43 karakter (IPv6 /0): item tanpa batas
# membuat detail galat validasi menggemakan string raksasa apa adanya.
RouteItem = Annotated[str, Field(max_length=43)]


def _password_tanpa_kontrol(value: str | None) -> str | None:
    # Karakter kontrol tidak punya bentuk aman di skrip .rsc MikroTik
    # dan baris chap-secrets: password yang memuatnya lahir sebagai
    # jalan buntu (tunnel terbuat, skrip selalu 422). Tolak di pintu
    # dengan definisi yang sama seperti _rsc_quote di service.
    if value is not None and any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("VPN Password must not contain control characters")
    return value


class VpnTunnelCreate(RequestModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    routes: list[RouteItem] = Field(default_factory=list, max_length=32)

    _cek_password = field_validator("password")(_password_tanpa_kontrol)


class VpnTunnelUpdate(PatchModel):
    password: str | None = Field(None, min_length=6, max_length=128)
    routes: list[RouteItem] | None = Field(None, max_length=32)

    _cek_password = field_validator("password")(_password_tanpa_kontrol)


class VpnTunnelOut(BaseModel):
    id: int
    username: str
    routes: list[str]
    status: str
    client_ip: str | None
    tunnel_ip: str | None
    last_seen_at: datetime | None
    cert_issued_at: datetime | None
    bytes_in: int | None
    bytes_out: int | None
    created_at: datetime
    updated_at: datetime


class VpnListOut(BaseModel):
    subnet: str
    server_host: str
    port: int
    enabled: bool
    total: int
    connected: int
    disconnected: int
    # False = status log OpenVPN tidak terbaca siklus ini: status
    # tunnel adalah keadaan terakhir yang diketahui, bukan bacaan kini.
    status_log_readable: bool = True
    tunnels: list[VpnTunnelOut]


class VpnSyncOut(BaseModel):
    """Hasil POST /settings/vpn-tunnels/sync (putaran 256):
    bentuk persis sync_status, termasuk route_failures yang
    hanya ada pada jalur log terbaca."""

    total: int
    connected: int
    disconnected: int
    status_log_readable: bool
    # None hanya pada jalur log tidak terbaca; route memakai
    # exclude_none supaya kunci itu tetap tidak terkirim di
    # jalur tersebut, persis bentuk lama.
    route_failures: list[str] | None = None


class VpnSettingsUpdate(PatchModel):
    # PatchModel: null eksplisit ditolak 422, bukan diabaikan diam-diam
    # sambil menjawab 200 dengan nilai lama (sukses palsu). Tidak ada
    # field yang boleh dikosongkan: semua pengaturan selalu punya nilai.
    enabled: StrictBoolOpt = None
    server_host: str | None = Field(None, max_length=255)
    port: StrictInt | None = Field(None, ge=1, le=65535)
    subnet: str | None = Field(None, max_length=43)
