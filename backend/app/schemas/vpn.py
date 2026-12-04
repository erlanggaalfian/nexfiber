"""Payload VPN Tunnels."""

from datetime import datetime

from pydantic import BaseModel, Field

from app.schemas.base import PatchModel, RequestModel


class VpnTunnelCreate(RequestModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=6, max_length=128)
    routes: list[str] = Field(default_factory=list, max_length=32)


class VpnTunnelUpdate(PatchModel):
    password: str | None = Field(None, min_length=6, max_length=128)
    routes: list[str] | None = Field(None, max_length=32)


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


class VpnSettingsUpdate(RequestModel):
    enabled: bool | None = None
    server_host: str | None = Field(None, max_length=255)
    port: int | None = Field(None, ge=1, le=65535)
    subnet: str | None = Field(None, max_length=43)
