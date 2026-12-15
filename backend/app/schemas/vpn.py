"""Payload VPN Tunnels."""

import re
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


_VPN_USERNAME_CANONICAL = re.compile(r"[A-Za-z0-9_-]{1,64}")


def vpn_username_out(value):
    """Username tunnel tersimpan -> bentuk kanonis jalur tulis
    (strip, pola vpn_service._validate_username, huruf besar
    dipertahankan) untuk nilai yang sah; di luar domain tampil
    apa adanya: identitas wajib tidak dikarang dan barisnya
    tidak hilang dari daftar (putaran 566, pola username_out
    putaran 551)."""
    if not isinstance(value, str):
        return value
    cleaned = value.strip()
    return cleaned if _VPN_USERNAME_CANONICAL.fullmatch(cleaned) else value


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

    _v_username_out = field_validator("username", mode="before")(
        vpn_username_out)


class VpnListOut(BaseModel):
    subnet: str
    server_host: str
    port: int
    enabled: bool
    total: int
    connected: int
    disconnected: int
    # Status di luar kosakata connected/disconnected (putaran
    # 316): tidak lagi diklaim disconnected. Domain DB terikat
    # constraint dua nilai, jadi normalnya 0.
    unknown: int = 0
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
    unknown: int = 0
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
