"""Skema master jaringan: pool IP, ACL remote, profil VoIP (prototipe 2026-12-02)."""

import ipaddress
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.base import IdInt, PatchModel, RequestModel
from app.schemas.master_data import clean_name


def _cidr(value):
    if value is None:
        return value
    try:
        # strict=True: CIDR ber-host-bits (192.168.1.5/24) ditolak 422,
        # bukan dinormalisasi diam-diam menjadi 192.168.1.0/24.
        network = ipaddress.ip_network(value, strict=True)
    except ValueError as exc:
        raise ValueError(
            "CIDR tidak valid atau memuat host bits; tulis alamat jaringan, "
            "misalnya 192.168.1.0/24") from exc
    # Pool dihitung sebagai IPv4 (_pool_out/_next_free_ip meng-cast ke
    # IPv4Address): CIDR IPv6 yang tersimpan meracuni daftar pool menjadi
    # 500 persisten sesudah commit. Tolak di skema, jangan simpan.
    if not isinstance(network, ipaddress.IPv4Network):
        raise ValueError("CIDR harus IPv4; pool IPv6 belum didukung")
    return str(network)


def check_gateway_in_cidr(cidr: str, gateway: str | None) -> None:
    """Gateway pool harus berada di dalam CIDR pool-nya (dipakai skema
    create dan validasi keadaan akhir PATCH)."""
    if not gateway:
        return
    network = ipaddress.ip_network(cidr, strict=False)
    if ipaddress.ip_address(gateway) not in network:
        raise ValueError("Gateway harus berada di dalam CIDR pool")


def _gateway(value: str | None) -> str | None:
    """Gateway pool harus alamat IP sah: nilai bebas sebelumnya tersimpan
    apa adanya lalu diam-diam diabaikan perhitungan next_free_ip, sehingga
    pool bisa menawarkan alamat gateway-nya sendiri."""
    if value is None:
        return value
    value = value.strip()
    if not value:
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise ValueError("Gateway harus alamat IP yang sah") from exc
    if not isinstance(address, ipaddress.IPv4Address):
        raise ValueError("Gateway harus alamat IPv4; pool IPv6 belum didukung")
    return str(address)


def _sip_server(value):
    """Server SIP satu token host/IP: spasi dan karakter kontrol ditolak
    sejak skema, bukan menunggu pembangun perintah CLI."""
    if value is None:
        return value
    value = clean_name(value)
    if any(c.isspace() for c in value):
        raise ValueError("Server SIP tidak boleh memuat spasi")
    return value


def _codecs(values):
    """Codec tanpa duplikat, urutan pilihan operator dipertahankan."""
    if values is None:
        return values
    return list(dict.fromkeys(values))


class IpPoolIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    cidr: str = Field(min_length=1, max_length=64)
    kind: Literal["wan", "management"] = "wan"
    olt_id: IdInt | None = None
    gateway: str | None = Field(None, max_length=45)
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_cidr = field_validator("cidr")(_cidr)
    _v_gateway = field_validator("gateway")(_gateway)

    @model_validator(mode="after")
    def _gateway_in_cidr(self):
        check_gateway_in_cidr(self.cidr, self.gateway)
        return self


class IpPoolPatch(PatchModel):
    """PATCH parsial pool IP: hanya field terkirim yang berubah."""

    CLEARABLE = frozenset({"olt_id", "gateway", "note"})

    name: str | None = Field(None, min_length=1, max_length=100)
    cidr: str | None = Field(None, min_length=1, max_length=64)
    kind: Literal["wan", "management"] | None = None
    olt_id: IdInt | None = None
    gateway: str | None = Field(None, max_length=45)
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_cidr = field_validator("cidr")(_cidr)
    _v_gateway = field_validator("gateway")(_gateway)


class IpPoolOut(IpPoolIn):
    id: int
    total_addresses: int
    used_addresses: int
    free_addresses: int
    next_free_ip: str | None


class RemoteAclIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    cidr: str = Field(min_length=1, max_length=64)
    purpose: Literal["wan", "management"] = "wan"
    olt_id: IdInt | None = None
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_cidr = field_validator("cidr")(_cidr)


class RemoteAclPatch(PatchModel):
    """PATCH parsial ACL remote: hanya field terkirim yang berubah."""

    CLEARABLE = frozenset({"olt_id", "note"})

    name: str | None = Field(None, min_length=1, max_length=100)
    cidr: str | None = Field(None, min_length=1, max_length=64)
    purpose: Literal["wan", "management"] | None = None
    olt_id: IdInt | None = None
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_cidr = field_validator("cidr")(_cidr)


class RemoteAclOut(RemoteAclIn):
    id: int


class VoipProfileIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    sip_server: str = Field(min_length=1, max_length=255)
    sip_port: int = Field(5060, ge=1, le=65535)
    codecs: list[Literal["G.711", "G.729", "G.722"]] = Field([], max_length=3)
    olt_id: IdInt | None = None
    is_default: bool = False
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_sip = field_validator("sip_server")(_sip_server)
    _v_codecs = field_validator("codecs")(_codecs)


class VoipProfilePatch(PatchModel):
    """PATCH parsial profil VoIP: hanya field terkirim yang berubah."""

    CLEARABLE = frozenset({"olt_id", "note"})

    name: str | None = Field(None, min_length=1, max_length=100)
    sip_server: str | None = Field(None, min_length=1, max_length=255)
    sip_port: int | None = Field(None, ge=1, le=65535)
    codecs: list[Literal["G.711", "G.729", "G.722"]] | None = Field(None, max_length=3)
    olt_id: IdInt | None = None
    is_default: bool | None = None
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_sip = field_validator("sip_server")(_sip_server)
    _v_codecs = field_validator("codecs")(_codecs)


class VoipProfileOut(VoipProfileIn):
    id: int
    # Tanpa onu_count: tidak ada relasi ONU ke profil VoIP yang bisa
    # dihitung (aksi voip-enable hanya perintah perangkat), jadi field
    # itu selalu 0 dan mengklaim hitungan yang tidak pernah dihitung.
