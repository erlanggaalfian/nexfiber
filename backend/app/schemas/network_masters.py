"""Skema master network: pool IP, ACL remote, profil VoIP (prototipe 2026-12-02)."""

import ipaddress
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.base import IdInt, PatchModel, RequestModel, StrictBool, StrictBoolOpt, StrictInt
from app.schemas.master_data import clean_name, clean_optional_text


def _cidr(value):
    if value is None:
        return value
    # Spasi tepi bukan bagian CIDR (putaran 502): token jaringan
    # lain di payload yang sama (gateway, name, note) dan definisi
    # bersama normalize_ipv4_network semuanya men-strip, jadi
    # CIDR hasil tempel ber-spasi tepi dikanonisasi, bukan ditolak
    # seolah tidak sah. Kosong sesudah strip tetap ditolak
    # ip_network di bawah.
    if isinstance(value, str):
        value = value.strip()
    try:
        # strict=True: CIDR ber-host-bits (192.168.1.5/24) ditolak 422,
        # bukan dinormalisasi diam-diam menjadi 192.168.1.0/24.
        network = ipaddress.ip_network(value, strict=True)
    except ValueError as exc:
        raise ValueError(
            "CIDR is invalid or contains host bits; enter the network address, "
            "for example 192.168.1.0/24") from exc
    # Pool dihitung sebagai IPv4 (_pool_out/_next_free_ip meng-cast ke
    # IPv4Address): CIDR IPv6 yang tersimpan meracuni daftar pool menjadi
    # 500 persisten sesudah commit. Tolak di skema, jangan simpan.
    if not isinstance(network, ipaddress.IPv4Network):
        raise ValueError("CIDR must be IPv4; IPv6 pools are not supported yet")
    return str(network)


def _pool_cidr(value):
    """CIDR pool alokasi: bentuk _cidr plus network unicast utuh.

    Pool 224.0.0.0/24 menawarkan 224.0.0.1 sebagai next_free_ip
    dan pool 0.0.0.0/0 menawarkan 0.0.0.1: alamat yang tidak
    pernah bisa dipasang ke ONU dan baru ditolak trio statis di
    hilir dengan sebab yang tidak menunjuk pool-nya (putaran
    178). ACL remote tetap memakai _cidr: 0.0.0.0/0 di sana
    berarti semua sumber, pilihan operator yang sah. Satu
    definisi network unicast di core.ipv4."""
    value = _cidr(value)
    if value is None:
        return value
    from app.core.ipv4 import StaticIpv4Error, normalize_ipv4_network

    try:
        return normalize_ipv4_network(value, "CIDR pool", strict=True)
    except StaticIpv4Error as exc:
        raise ValueError(str(exc)) from exc


def check_gateway_in_cidr(cidr: str, gateway: str | None) -> None:
    """Gateway pool harus alamat host di dalam CIDR pool-nya (dipakai
    skema create dan validasi keadaan akhir PATCH).

    Alamat network dan broadcast bukan gateway yang bisa dipakai:
    keduanya lolos cek "di dalam network" sebelumnya, lalu perhitungan
    pool mengabaikannya diam-diam (di luar rentang host) sehingga
    operator mengira gateway terpasang padahal tidak pernah
    menempati alamat. Pada /31 dan /32 tidak ada alamat
    network/broadcast terpisah (RFC 3021), jadi semua alamat di
    dalam network adalah host."""
    if not gateway:
        return
    network = ipaddress.ip_network(cidr, strict=False)
    address = ipaddress.ip_address(gateway)
    if address not in network:
        raise ValueError("Gateway must be within the pool CIDR")
    if network.prefixlen < 31 and address in (
            network.network_address, network.broadcast_address):
        raise ValueError(
            "Gateway must not be the pool network or broadcast address")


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
        raise ValueError("Gateway must be a valid IP address") from exc
    if not isinstance(address, ipaddress.IPv4Address):
        raise ValueError("Gateway must be an IPv4 address; IPv6 pools are not supported yet")
    return str(address)


def _sip_server(value):
    """Server SIP satu token host/IP yang dihubungi ONU.

    Dinilai definisi bersama core.ipv4.normalize_host_token
    (putaran 184): bentuk IPv4 wajib unicast sah dan nama host
    dinilai per label. Bentuk lama hanya menolak spasi/kontrol,
    jadi 999.999.999.999, sip;evil, dan a/b tersimpan sebagai
    master yang tidak pernah menjawab. Loopback ditolak: dari
    ONU, 127.0.0.1 menunjuk ONU itu sendiri."""
    if value is None:
        return value
    value = clean_name(value)
    from app.core.ipv4 import StaticIpv4Error, normalize_host_token

    try:
        return normalize_host_token(value, "Server SIP",
                                    allow_loopback=False)
    except StaticIpv4Error as exc:
        raise ValueError(str(exc)) from exc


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
    _v_note = field_validator("note")(clean_optional_text)
    _v_cidr = field_validator("cidr")(_pool_cidr)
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
    _v_note = field_validator("note")(clean_optional_text)
    _v_cidr = field_validator("cidr")(_pool_cidr)
    _v_gateway = field_validator("gateway")(_gateway)


class IpPoolOut(BaseModel):
    """Bentuk respons pool: TIDAK mewarisi validator tulis IpPoolIn.

    Kolom DB (PG CIDR) menerima IPv6 dan baris warisan/manual bisa
    memuatnya; mewarisi _cidr IPv4 membuat satu baris warisan
    menggagalkan seluruh daftar pool (putaran 115). Jalur tulis
    tetap menolak IPv6 lewat IpPoolIn/IpPoolPatch dan gerbang
    service; respons hanya menampilkan apa yang tersimpan.
    """

    id: StrictInt
    name: str
    cidr: str
    kind: str
    olt_id: StrictInt | None
    gateway: str | None
    note: str | None
    total_addresses: StrictInt
    used_addresses: StrictInt
    free_addresses: StrictInt
    next_free_ip: str | None


class RemoteAclIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    cidr: str = Field(min_length=1, max_length=64)
    purpose: Literal["wan", "management"] = "wan"
    olt_id: IdInt | None = None
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_note = field_validator("note")(clean_optional_text)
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
    _v_note = field_validator("note")(clean_optional_text)
    _v_cidr = field_validator("cidr")(_cidr)


class RemoteAclOut(BaseModel):
    """Bentuk respons ACL: toleran baris warisan seperti IpPoolOut
    (putaran 115); validator tulis tetap di RemoteAclIn/Patch."""

    id: StrictInt
    name: str
    cidr: str
    purpose: str
    olt_id: StrictInt | None
    note: str | None


class VoipProfileIn(RequestModel):
    name: str = Field(min_length=1, max_length=100)
    sip_server: str = Field(min_length=1, max_length=255)
    sip_port: StrictInt = Field(5060, ge=1, le=65535)
    codecs: list[Literal["G.711", "G.729", "G.722"]] = Field([], max_length=3)
    olt_id: IdInt | None = None
    is_default: StrictBool = False
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_note = field_validator("note")(clean_optional_text)
    _v_sip = field_validator("sip_server")(_sip_server)
    _v_codecs = field_validator("codecs")(_codecs)


class VoipProfilePatch(PatchModel):
    """PATCH parsial profil VoIP: hanya field terkirim yang berubah."""

    CLEARABLE = frozenset({"olt_id", "note"})

    name: str | None = Field(None, min_length=1, max_length=100)
    sip_server: str | None = Field(None, min_length=1, max_length=255)
    sip_port: StrictInt | None = Field(None, ge=1, le=65535)
    codecs: list[Literal["G.711", "G.729", "G.722"]] | None = Field(None, max_length=3)
    olt_id: IdInt | None = None
    is_default: StrictBoolOpt = None
    note: str | None = Field(None, max_length=255)

    _v_name = field_validator("name")(clean_name)
    _v_note = field_validator("note")(clean_optional_text)
    _v_sip = field_validator("sip_server")(_sip_server)
    _v_codecs = field_validator("codecs")(_codecs)


class VoipProfileOut(BaseModel):
    """Bentuk respons VoIP: toleran baris warisan seperti IpPoolOut
    (putaran 115); validator tulis tetap di VoipProfileIn/Patch."""

    id: StrictInt
    name: str
    sip_server: str
    sip_port: StrictInt
    codecs: list[str]
    olt_id: StrictInt | None
    is_default: bool
    note: str | None
    # Tanpa onu_count: tidak ada relasi ONU ke profil VoIP yang bisa
    # dihitung (aksi voip-enable hanya perintah perangkat), jadi field
    # itu selalu 0 dan mengklaim hitungan yang tidak pernah dihitung.
