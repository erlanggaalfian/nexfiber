"""Validasi trio IPv4 statis (IP, mask, gateway) satu definisi.

IP Manajemen, Mode ONU OMCI, dan Mode ONU TR-069 sebelumnya hanya
memeriksa tiap field adalah IPv4 sah secara terpisah. Trio yang
mustahil (gateway di luar subnet, mask tidak kontigu, IP sama dengan
gateway, IP adalah alamat network/broadcast) lolos enqueue lalu
gagal di device, atau terpasang tetapi ONU tidak terjangkau
sementara job melaporkan sukses. Helper ini menilai trio sebagai
satu kesatuan dan mengembalikan bentuk kanonisnya (tanpa spasi tepi,
tanpa nol di depan yang bisa ditafsir oktal oleh device).
"""

from __future__ import annotations

import ipaddress
import re


class StaticIpv4Error(ValueError):
    """Trio IPv4 statis tidak sah; pesan aman ditampilkan ke operator."""


def _address(value: object, label: str) -> ipaddress.IPv4Address:
    if not isinstance(value, str) or not value.strip():
        raise StaticIpv4Error(f"{label} must be a valid IPv4 address")
    try:
        return ipaddress.IPv4Address(value.strip())
    except ValueError:
        raise StaticIpv4Error(f"{label} must be a valid IPv4 address") from None


def _host_address(value: object, label: str, *, allow_loopback: bool) -> ipaddress.IPv4Address:
    """Alamat IPv4 yang sah dipakai sebagai alamat host/gateway.

    Alamat unspecified (0.0.0.0), limited broadcast
    (255.255.255.255), multicast (224.0.0.0/4), dan reserved
    (240.0.0.0/4) tidak pernah menjawab sebagai host unicast:
    trio yang memuatnya lolos pemeriksaan subnet biasa (mis.
    224.0.0.5/24 dengan gateway 224.0.0.1, atau 0.0.0.0/32)
    lalu terpasang tetapi ONU tidak terjangkau sementara job
    sukses, atau ditolak device dengan sebab yang tidak
    menunjuk field-nya. Loopback hanya ditolak untuk alamat
    interface/gateway trio statis; sebagai server DNS loopback
    dibiarkan (resolver lokal adalah pilihan operator yang sah).
    """
    addr = _address(value, label)
    if addr.is_unspecified or addr.is_multicast or addr.is_reserved:
        raise StaticIpv4Error(
            f"{label} must be a valid unicast IPv4 host address")
    if not allow_loopback and addr.is_loopback:
        raise StaticIpv4Error(
            f"{label} must not be a loopback address")
    return addr


def normalize_ipv4(value: object, label: str, *,
                   allow_loopback: bool = True) -> str:
    """Satu alamat IPv4 ke bentuk kanonis, atau StaticIpv4Error.

    Loopback sah untuk host pilihan operator yang menunjuk mesin
    lokal (host OLT lab, DNS lokal); pemanggil yang alamatnya
    dipakai device lain untuk menjangkau server ini (host
    publik VPN di skrip MikroTik) menolaknya lewat
    allow_loopback=False: connect-to=127.0.0.1 dari MikroTik
    menunjuk MikroTik itu sendiri."""
    return str(_host_address(value, label, allow_loopback=allow_loopback))


_HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)"
    r"([a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)"
    r"(\.[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?)*$")
_IPV4_SHAPED_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$")


def normalize_host_token(value: object, label: str, *,
                         allow_loopback: bool = True) -> str:
    """Token host (nama host atau IPv4) ke bentuk kanonis.

    Dipakai host yang dihubungi device lain: host publik VPN
    (MikroTik), server SIP (ONU), server NTP (OLT), dan host URL
    layanan TR-069. Bentuk yang menyerupai IPv4 (empat kelompok
    angka) wajib IPv4 unicast sah: 999.999.999.999, 224.0.0.5,
    dan 0.0.0.0 sebelumnya lolos sebagai "nama host" di server
    SIP/NTP dan host URL ACS, lalu tersimpan sebagai master yang
    tidak pernah menjawab. Nama host dinilai per label (huruf/
    angka, tanda hubung tidak di tepi label): a;b, -bad-, dan
    a..b bukan nama yang bisa diresolusi resolver mana pun.
    allow_loopback=False untuk host yang dijangkau device
    lain: loopback menunjuk device itu sendiri."""
    if not isinstance(value, str) or not value.strip():
        raise StaticIpv4Error(f"{label} must be a valid hostname or IPv4 address")
    host = value.strip()
    if _IPV4_SHAPED_RE.match(host):
        return normalize_ipv4(host, label, allow_loopback=allow_loopback)
    if not _HOSTNAME_RE.match(host):
        raise StaticIpv4Error(f"{label} must be a valid hostname or IPv4 address")
    if not allow_loopback and (
            host.lower() == "localhost"
            or host.lower().endswith(".localhost")):
        # Nama localhost selalu menunjuk mesin pemanggilnya
        # sendiri (RFC 6761), sama seperti 127.0.0.1: dari
        # MikroTik/ONU/OLT ia tidak pernah menjangkau server.
        raise StaticIpv4Error(f"{label} must not be a loopback address")
    return host


def normalize_ipv4_network(value: object, label: str, *,
                           strict: bool = False,
                           max_prefixlen: int = 32) -> str:
    """CIDR IPv4 ke bentuk kanonis, atau StaticIpv4Error.

    Network wajib unicast utuh: kedua ujungnya (alamat network
    dan broadcast) bukan unspecified/multicast/reserved/loopback.
    Network 0.0.0.0/0, 224.0.0.0/4, 127.0.0.0/24 dan sejenisnya
    tidak pernah bisa dialokasikan ke host: pool IP yang
    memuatnya menawarkan alamat multicast/loopback sebagai
    next_free_ip, dan subnet VPN /0 menelan semua route tunnel
    lewat cek overlap. max_prefixlen membatasi network yang
    terlalu sempit untuk pemakainya (subnet VPN butuh alamat
    server plus minimal satu klien, jadi /31 dan /32 ditolak
    pemanggilnya; pool alokasi menerima keduanya)."""
    if not isinstance(value, str) or not value.strip():
        raise StaticIpv4Error(f"{label} must be a valid IPv4 CIDR")
    try:
        network = ipaddress.IPv4Network(value.strip(), strict=strict)
    except ValueError:
        raise StaticIpv4Error(f"{label} must be a valid IPv4 CIDR") from None
    for addr in (network.network_address, network.broadcast_address):
        if addr.is_unspecified or addr.is_multicast or addr.is_reserved\
                or addr.is_loopback:
            raise StaticIpv4Error(
                f"{label} must be a valid unicast IPv4 network")
    if network.prefixlen > max_prefixlen:
        raise StaticIpv4Error(
            f"{label} is too narrow: maximum prefix /{max_prefixlen}")
    return str(network)


def parse_host_ipv4(value: object) -> str | None:
    """IP host yang dilaporkan device -> IPv4 unicast kanonis.

    Nilai mentah device (pohon ACS, laporan/baris ip-host
    CLI) bisa IPv6, multicast, reserved, loopback, atau
    sentinel 0.0.0.0/255.255.255.255: semuanya bukan alamat
    host yang bisa disimpan sebagai IP manajemen/WAN dan
    ditautkan http://<ip> (IPv6 tanpa kurung siku menunjuk
    host lain, multicast/reserved tidak pernah menjawab,
    loopback menunjuk mesin operator sendiri). Beda dengan
    normalize_ipv4 (host OLT/DNS pilihan operator, loopback
    sah untuk lab): IP interface device tidak pernah
    loopback. Link-local tetap sah (unicast terpasang).
    Bukan IPv4 unicast -> None (tidak terbaca)."""
    if not isinstance(value, str):
        return None
    try:
        addr = ipaddress.IPv4Address(value.strip())
    except ValueError:
        return None
    if addr.is_unspecified or addr.is_multicast or addr.is_reserved\
            or addr.is_loopback:
        return None
    return str(addr)


def normalize_netmask(value: object) -> str:
    """Netmask titik ke bentuk kanonis; mask tidak kontigu ditolak."""
    mask_addr = _address(value, "Subnet mask")
    try:
        network = ipaddress.IPv4Network(f"0.0.0.0/{mask_addr}", strict=False)
    except ValueError:
        raise StaticIpv4Error(
            "Invalid subnet mask: must be contiguous (e.g. 255.255.255.0)") from None
    if network.prefixlen == 0:
        # Mask /0 membuat semua alamat terasa on-link: gateway
        # tidak pernah dipakai dan ONU tidak terjangkau dari luar
        # subnetnya. Tidak ada konfigurasi antarmuka statis sah
        # yang memakai mask ini.
        raise StaticIpv4Error(
            "Invalid subnet mask: 0.0.0.0 is not an interface mask")
    return str(network.netmask)


def normalize_static_ipv4(
    ip: object,
    mask: object,
    gateway: object,
    *,
    ip_label: str = "IP Address",
    gateway_required: bool = True,
) -> tuple[str, str, str | None]:
    """(ip, mask, gateway) kanonis untuk konfigurasi statis.

    Mask harus kontigu. Gateway (bila ada) tidak boleh sama dengan IP
    dan harus berada di subnet IP/mask, kecuali /32 (gateway on-link
    di luar subnet adalah bentuk sah untuk host /32). IP dan gateway
    tidak boleh alamat network/broadcast kecuali /31 (kedua alamat
    adalah host sah, RFC 3021) dan /32: gateway yang menunjuk alamat
    network/broadcast tidak pernah menjawab ARP sebagai host, jadi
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
            "Invalid subnet mask: must be contiguous (e.g. 255.255.255.0)") from None
    if network.prefixlen == 0:
        raise StaticIpv4Error(
            "Invalid subnet mask: 0.0.0.0 is not an interface mask")
    # IP jaringan/broadcast dinilai sebelum jalur tanpa gateway
    # (putaran 178): pengembalian awal gateway kosong dulu
    # melewati cek ini, jadi IP broadcast lolos sebagai IP
    # manajemen/statis tanpa gateway.
    if network.prefixlen < 31:
        if ip_addr == network.network_address:
            raise StaticIpv4Error(
                "IP address must not be the subnet network address")
        if ip_addr == network.broadcast_address:
            raise StaticIpv4Error(
                "IP address must not be the subnet broadcast address")
    if gateway is None or (
            isinstance(gateway, str) and gateway.strip() in ("", "0.0.0.0")):
        if gateway_required:
            raise StaticIpv4Error("Gateway is required for static mode")
        return str(ip_addr), str(network.netmask), None
    gw_addr = _host_address(gateway, "Gateway", allow_loopback=False)
    if gw_addr == ip_addr:
        raise StaticIpv4Error("Gateway must not be the same as the IP address")
    if network.prefixlen < 32 and gw_addr not in network:
        raise StaticIpv4Error(
            "Gateway must be in the same subnet as the IP address")
    if network.prefixlen < 31:
        if gw_addr == network.network_address:
            raise StaticIpv4Error(
                "Gateway must not be the subnet network address")
        if gw_addr == network.broadcast_address:
            raise StaticIpv4Error(
                "Gateway must not be the subnet broadcast address")
    return str(ip_addr), str(network.netmask), str(gw_addr)
