"""Validasi trio IPv4 statis (IP, mask, gateway) satu definisi.

IP Manajemen, Mode ONU OMCI, dan Mode ONU TR-069 sebelumnya hanya
memeriksa tiap field adalah IPv4 sah secara terpisah. Trio yang
mustahil (gateway di luar subnet, mask tidak kontigu, IP sama dengan
gateway, IP adalah alamat jaringan/broadcast) lolos enqueue lalu
gagal di perangkat, atau terpasang tetapi ONU tidak terjangkau
sementara job melaporkan sukses. Helper ini menilai trio sebagai
satu kesatuan dan mengembalikan bentuk kanonisnya (tanpa spasi tepi,
tanpa nol di depan yang bisa ditafsir oktal oleh perangkat).
"""

from __future__ import annotations

import ipaddress


class StaticIpv4Error(ValueError):
    """Trio IPv4 statis tidak sah; pesan aman ditampilkan ke operator."""


def _address(value: object, label: str) -> ipaddress.IPv4Address:
    if not isinstance(value, str) or not value.strip():
        raise StaticIpv4Error(f"{label} harus alamat IPv4 sah")
    try:
        return ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise StaticIpv4Error(f"{label} harus alamat IPv4 sah") from None


def _host_address(value: object, label: str, *, allow_loopback: bool) -> ipaddress.IPv4Address:
    """Alamat IPv4 yang sah dipakai sebagai alamat host/gateway.

    Alamat unspecified (0.0.0.0), limited broadcast
    (255.255.255.255), multicast (224.0.0.0/4), dan reserved
    (240.0.0.0/4) tidak pernah menjawab sebagai host unicast:
    trio yang memuatnya lolos pemeriksaan subnet biasa (mis.
    224.0.0.5/24 dengan gateway 224.0.0.1, atau 0.0.0.0/32)
    lalu terpasang tetapi ONU tidak terjangkau sementara job
    sukses, atau ditolak perangkat dengan sebab yang tidak
    menunjuk field-nya. Loopback hanya ditolak untuk alamat
    antarmuka/gateway trio statis; sebagai server DNS loopback
    dibiarkan (resolver lokal adalah pilihan operator yang sah).
    """
    addr = _address(value, label)
    if addr.is_unspecified or addr.is_multicast or addr.is_reserved:
        raise StaticIpv4Error(
            f"{label} harus alamat host IPv4 unicast yang sah")
    if not allow_loopback and addr.is_loopback:
        raise StaticIpv4Error(
            f"{label} tidak boleh alamat loopback")
    return addr


def normalize_ipv4(value: object, label: str) -> str:
    """Satu alamat IPv4 ke bentuk kanonis, atau StaticIpv4Error."""
    return str(_host_address(value, label, allow_loopback=True))


def normalize_netmask(value: object) -> str:
    """Netmask titik ke bentuk kanonis; mask tidak kontigu ditolak."""
    mask_addr = _address(value, "Subnet mask")
    try:
        network = ipaddress.IPv4Network(f"0.0.0.0/{mask_addr}", strict=False)
    except ValueError:
        raise StaticIpv4Error(
            "Subnet mask tidak sah: harus kontigu (mis. 255.255.255.0)") from None
    if network.prefixlen == 0:
        # Mask /0 membuat semua alamat terasa on-link: gateway
        # tidak pernah dipakai dan ONU tidak terjangkau dari luar
        # subnetnya. Tidak ada konfigurasi antarmuka statis sah
        # yang memakai mask ini.
        raise StaticIpv4Error(
            "Subnet mask tidak sah: 0.0.0.0 bukan mask antarmuka")
    return str(network.netmask)


def normalize_static_ipv4(
    ip: object,
    mask: object,
    gateway: object,
    *,
    ip_label: str = "Alamat IP",
    gateway_required: bool = True,
) -> tuple[str, str, str | None]:
    """(ip, mask, gateway) kanonis untuk konfigurasi statis.

    Mask harus kontigu. Gateway (bila ada) tidak boleh sama dengan IP
    dan harus berada di subnet IP/mask, kecuali /32 (gateway on-link
    di luar subnet adalah bentuk sah untuk host /32). IP dan gateway
    tidak boleh alamat jaringan/broadcast kecuali /31 (kedua alamat
    adalah host sah, RFC 3021) dan /32: gateway yang menunjuk alamat
    jaringan/broadcast tidak pernah menjawab ARP sebagai host, jadi
    trio itu terpasang tetapi ONU tidak terjangkau. Gateway
    kosong/"0.0.0.0" berarti tanpa gateway hanya bila
    gateway_required=False (IP Manajemen).
    """
    ip_addr = _host_address(ip, ip_label, allow_loopback=False)
    mask_addr = _address(mask, "Subnet mask")
    try:
        network = ipaddress.IPv4Network(f"{ip_addr}/{mask_addr}", strict=False)
    except ValueError:
        raise StaticIpv4Error(
            "Subnet mask tidak sah: harus kontigu (mis. 255.255.255.0)") from None
    if network.prefixlen == 0:
        raise StaticIpv4Error(
            "Subnet mask tidak sah: 0.0.0.0 bukan mask antarmuka")
    if gateway is None or (
            isinstance(gateway, str) and gateway.strip() in ("", "0.0.0.0")):
        if gateway_required:
            raise StaticIpv4Error("Gateway wajib diisi untuk mode static")
        return str(ip_addr), str(network.netmask), None
    gw_addr = _host_address(gateway, "Gateway", allow_loopback=False)
    if gw_addr == ip_addr:
        raise StaticIpv4Error("Gateway tidak boleh sama dengan alamat IP")
    if network.prefixlen < 32 and gw_addr not in network:
        raise StaticIpv4Error(
            "Gateway harus berada di subnet yang sama dengan alamat IP")
    if network.prefixlen < 31:
        if ip_addr == network.network_address:
            raise StaticIpv4Error(
                "Alamat IP tidak boleh alamat jaringan subnetnya")
        if ip_addr == network.broadcast_address:
            raise StaticIpv4Error(
                "Alamat IP tidak boleh alamat broadcast subnetnya")
        if gw_addr == network.network_address:
            raise StaticIpv4Error(
                "Gateway tidak boleh alamat jaringan subnetnya")
        if gw_addr == network.broadcast_address:
            raise StaticIpv4Error(
                "Gateway tidak boleh alamat broadcast subnetnya")
    return str(ip_addr), str(network.netmask), str(gw_addr)
