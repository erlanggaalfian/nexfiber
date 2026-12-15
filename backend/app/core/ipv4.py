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
# Label numerik inet_aton: desimal (termasuk oktal berawalan 0)
# atau heksadesimal 0x... Host yang SEMUA labelnya begini bukan
# nama host: resolver menafsirkannya sebagai alamat IP
# (127.1, 2130706433, 0x7f000001 semuanya 127.0.0.1; 1.2.3
# adalah 1.2.0.3), jadi ia menembus cek loopback di bawah dan
# menunjuk alamat lain dari yang dibaca operator (putaran 341,
# sisa tercatat putaran 332). TLD nama host tidak pernah
# semua-angka, jadi penolakan ini tidak membuang nama sah.
_INET_ATON_LABEL_RE = re.compile(r"^(0[xX][0-9a-fA-F]+|[0-9]+)$")


def normalize_host_token(value: object, label: str, *,
                         allow_loopback: bool = True) -> str:
    """Token host (nama host atau IPv4) ke bentuk kanonis.

    Dipakai host yang dihubungi device lain: host publik VPN
    (MikroTik), server SIP (ONU), server NTP (OLT), dan host URL
    layanan TR-069. Bentuk yang menyerupai IPv4 (empat kelompok
    angka) wajib IPv4 unicast sah: 999.999.999.999, 224.0.0.5,
    dan 0.0.0.0 sebelumnya lolos sebagai "nama host" di server
    SIP/NTP dan host URL ACS, lalu tersimpan sebagai master yang
    tidak pernah menjawab. Bentuk inet_aton semua-label-numerik
    bukan empat kelompok (127.1, 2130706433, 0x7f000001) juga
    ditolak: resolver menafsirkannya sebagai alamat IP
    (ketiganya 127.0.0.1), menembus cek loopback di bawah.
    Nama host dinilai per label (huruf/
    angka, tanda hubung tidak di tepi label): a;b, -bad-, dan
    a..b bukan nama yang bisa diresolusi resolver mana pun.
    allow_loopback=False untuk host yang dijangkau device
    lain: loopback menunjuk device itu sendiri."""
    if not isinstance(value, str) or not value.strip():
        raise StaticIpv4Error(f"{label} must be a valid hostname or IPv4 address")
    host = value.strip()
    # Titik akar FQDN (sip.example.id.) adalah bentuk nama host
    # sah dari salin-tempel DNS; bentuk kanonisnya tanpa titik
    # akar (putaran 332). Kanonisasi mendahului penilaian IPv4
    # dan loopback di bawah: localhost. dan 127.0.0.1. dinilai
    # sebagai loopback yang sama, bukan celah allow_loopback.
    # Titik ganda tetap ditolak regex label sesudah satu titik
    # akar dilepas.
    if host.endswith("."):
        host = host[:-1]
    if _IPV4_SHAPED_RE.fullmatch(host):
        return normalize_ipv4(host, label, allow_loopback=allow_loopback)
    if all(_INET_ATON_LABEL_RE.fullmatch(part)
           for part in host.split(".")):
        # Bentuk inet_aton bukan empat kelompok (127.1, 1.2.3,
        # 2130706433, 0x7f000001): wajib ditulis IPv4 kanonis,
        # bukan disimpan sebagai "nama host" yang resolver
        # device tafsirkan ke alamat lain/loopback.
        raise StaticIpv4Error(
            f"{label} must be a valid hostname or IPv4 address")
    if not _HOSTNAME_RE.fullmatch(host):
        raise StaticIpv4Error(f"{label} must be a valid hostname or IPv4 address")
    if not allow_loopback and (
            host.lower() == "localhost"
            or host.lower().endswith(".localhost")):
        # Nama localhost selalu menunjuk mesin pemanggilnya
        # sendiri (RFC 6761), sama seperti 127.0.0.1: dari
        # MikroTik/ONU/OLT ia tidak pernah menjangkau server.
        raise StaticIpv4Error(f"{label} must not be a loopback address")
    return host


def validate_url_host(host: str, label: str, *,
                      allow_loopback: bool = True) -> None:
    """Host URL layanan sah, atau StaticIpv4Error.

    Satu definisi untuk validator simpan URL TR-069 dan builder
    CLI TR-069 (putaran 372): host IPv6 dinilai ipaddress
    (unspecified/multicast ditolak, bentuk v4-mapped dinilai
    dari IPv4 tertanamnya putaran 350), host lain lewat
    normalize_host_token, dan link-local IPv4 ikut ditolak
    saat loopback tidak diizinkan karena URL yang dikirim ke
    ONU tidak boleh menunjuk segmen ONU itu sendiri.

    Host IPv6 reserved ikut ditolak (putaran 612), paritas
    penolakan reserved pada host IPv4 dan IPv4 tertanam
    mapped: 100::1 discard-only, ::127.0.0.1 IPv4-compatible
    usang, 64:ff9b::/96 NAT64, dan 5f00::/16 SRv6 SID tidak
    pernah menjawab sebagai server, jadi URL ACS berhost itu
    terkirim ke ONU dan job sukses tanpa ONU pernah inform.
    Satu-satunya reserved yang sah adalah ::1 saat loopback
    diizinkan (NBI server-side). Bentuk 6to4 dinilai dari
    IPv4 tertanamnya seperti mapped: 2002:7f00:1::1 menanam
    127.0.0.1 dan menembus cek loopback yang sama.
    """
    if ":" in host:
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            raise StaticIpv4Error(
                f"URL {label} is invalid: invalid IPv6 host") from None
        embedded = getattr(addr, "ipv4_mapped", None) \
            or getattr(addr, "sixtofour", None)
        if embedded is not None:
            if embedded.is_unspecified or embedded.is_multicast \
                    or embedded.is_reserved or (
                        not allow_loopback and (
                            embedded.is_loopback
                            or embedded.is_link_local)):
                raise StaticIpv4Error(
                    f"URL {label} is invalid: host must be a "
                    "valid unicast address")
        elif addr.is_unspecified or addr.is_multicast or (
                addr.is_reserved
                and not (allow_loopback and addr.is_loopback)) or (
                not allow_loopback
                and (addr.is_loopback or addr.is_link_local)):
            raise StaticIpv4Error(
                f"URL {label} is invalid: host must be a "
                "valid unicast address")
        return
    canonical = normalize_host_token(
        host, f"Host URL {label}", allow_loopback=allow_loopback)
    if not allow_loopback:
        try:
            addr4 = ipaddress.IPv4Address(canonical)
        except ValueError:
            addr4 = None
        if addr4 is not None and addr4.is_link_local:
            raise StaticIpv4Error(
                f"URL {label} is invalid: host must be a "
                "valid unicast address")


# Path URI RFC 3986 (path-abempty): segmen pchar saja, yaitu
# unreserved, sub-delims, ":", "@", dan percent-encoding utuh.
_URL_PATH_RE = re.compile(
    r"(?:/(?:[A-Za-z0-9\-._~!$&'()*+,;=:@]|%[0-9A-Fa-f]{2})*)*")


def validate_url_path(path: str, label: str) -> None:
    """Path URL layanan sah, atau StaticIpv4Error (putaran 656).

    Satu definisi untuk validator simpan URL TR-069, builder CLI
    TR-069, dan jalur baca acs_url: ketiganya sebelumnya hanya
    menilai skema/host/port/kredensial/query/fragment/spasi/
    kontrol, jadi path berbackslash, pipa, kurung, non-ASCII,
    atau percent-encoding rusak (%zz) tersimpan lalu terkirim
    apa adanya ke ONU. Karakter itu bukan URI sah: klien HTTP
    ONU membacanya berbeda (backslash sebagai pemisah) atau
    menolaknya, sementara job push mengaku sukses dan ONU
    tidak pernah inform. Path kosong dan "/" tetap sah.
    """
    if not _URL_PATH_RE.fullmatch(path):
        raise StaticIpv4Error(
            f"URL {label} is invalid: path contains characters "
            "that are not valid in a URL")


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


def parse_netmask(value: object) -> str | None:
    """Mask titik yang dilaporkan device -> kanonis, atau None.

    Pasangan parse_host_ipv4 untuk mask: render perangkat
    (CLI ip-host, pohon ACS SubnetMask) selalu mask titik,
    jadi token prefix polos "24" adalah keluaran
    bergeser/rusak, bukan mask /24. ip_network(
    f"0.0.0.0/{token}") menafsirkan token itu sebagai prefix
    dan mengarang 255.255.255.0 (putaran 497 D1); penilaian
    lewat normalize_netmask yang sama dengan jalur tulis
    menolaknya sebagai tidak terbaca. Mask 0.0.0.0 dan tidak
    kontigu juga None, sama seperti parser mask sebelumnya.
    """
    try:
        return normalize_netmask(value)
    except StaticIpv4Error:
        return None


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
