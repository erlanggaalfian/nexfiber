"""Perbandingan perubahan efektif PATCH: satu definisi untuk semua service.

PATCH yang mengirim nilai yang sama dengan keadaan tersimpan (atau body
kosong) sebelumnya tetap menulis log aktivitas "update" dan commit,
sehingga halaman Log mengklaim ada perubahan padahal tidak ada yang
berubah. Service memakai helper ini untuk melewati tulis + log bila
tidak ada field yang benar-benar berubah, dan log `after` hanya memuat
field yang berubah.
"""

import ipaddress
from decimal import Decimal
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)

_IP_TYPES = (IPv4Address, IPv6Address, IPv4Network, IPv6Network)
_NETWORK_TYPES = (IPv4Network, IPv6Network)
_INTERFACE_TYPES = (IPv4Interface, IPv6Interface)


def _ip_key(value, *, as_network: bool):
    """Kunci semantik satu nilai IP, atau None bila tidak terbaca.

    Bentuk network dinilai sebagai (versi, alamat network, prefix):
    notasi netmask "192.168.1.0/255.255.255.0" sama dengan "/24",
    tetapi string ber-host-bits dan alamat polos tanpa prefix bukan
    network yang sama (strict, tanpa normalisasi diam-diam).
    Bentuk alamat dinilai sebagai (versi, alamat host): kolom INET
    ber-netmask terbaca IPv4Interface "192.168.1.5/24" sedangkan
    form mengirim host polosnya, dan IPv6 ter-expand adalah alamat
    yang sama dengan bentuk kanonisnya. Interface yang alamatnya
    persis alamat network-nya boleh dinilai sebagai network itu
    (bentuk lama str(interface) == str(network) dipertahankan)."""
    if as_network:
        if isinstance(value, _NETWORK_TYPES):
            network = value
        elif isinstance(value, _INTERFACE_TYPES) \
                and value.ip == value.network.network_address:
            network = value.network
        elif isinstance(value, str) and "/" in value.strip():
            try:
                network = ipaddress.ip_network(value.strip(), strict=True)
            except ValueError:
                return None
        else:
            return None
        return (network.version, int(network.network_address),
                network.prefixlen)
    if isinstance(value, _NETWORK_TYPES):
        return None
    if isinstance(value, _IP_TYPES):
        address = value.ip if isinstance(value, _INTERFACE_TYPES) else value
    elif isinstance(value, str):
        try:
            address = ipaddress.ip_interface(value.strip()).ip
        except ValueError:
            return None
    else:
        return None
    return (address.version, int(address))


def _same_ip(current, value) -> bool:
    """Kesamaan semantik dua nilai yang salah satunya objek IP."""
    as_network = isinstance(current, _NETWORK_TYPES) \
        or isinstance(value, _NETWORK_TYPES)
    current_key = _ip_key(current, as_network=as_network)
    value_key = _ip_key(value, as_network=as_network)
    return current_key is not None and current_key == value_key


def same_value(current, value) -> bool:
    """Kesamaan nilai tersimpan vs nilai PATCH, lintas tipe kolom.

    Kolom Numeric kembali sebagai Decimal sedangkan skema mengirim
    float: Decimal("-6.200000") == -6.2 adalah False di Python karena
    float tidak eksak, jadi keduanya dibandingkan lewat Decimal(str()).
    Kolom CIDR/INET kembali sebagai objek ipaddress sedangkan
    skema mengirim string: keduanya dibandingkan semantik IP,
    bukan string (putaran 622). Perbandingan string menilai
    notasi lain dari nilai yang sama sebagai berubah: INET
    ber-netmask terbaca IPv4Interface "192.168.1.5/24" vs host
    polos form, IPv6 ter-expand vs kanonis, dan CIDR notasi
    netmask vs prefix. PATCH nilai sama seperti itu sebelumnya
    menulis log "update" palsu dan di update_olt memulai rantai
    sinkron + membatalkan job pending tanpa perubahan nyata.
    """
    if current is None or value is None:
        return current is None and value is None
    if isinstance(current, bool) or isinstance(value, bool):
        return current is value
    if isinstance(current, Decimal) and isinstance(value, (int, float)):
        return current == Decimal(str(value))
    if isinstance(value, Decimal) and isinstance(current, (int, float)):
        return Decimal(str(current)) == value
    if isinstance(current, _IP_TYPES) or isinstance(value, _IP_TYPES):
        return _same_ip(current, value)
    return current == value


def effective_changes(obj, values: dict) -> dict:
    """Subset `values` yang berbeda dari keadaan `obj` saat ini."""
    return {field: value for field, value in values.items()
            if not same_value(getattr(obj, field, None), value)}


def changed_after(body_dump_json: dict, changed: dict) -> dict:
    """Payload log `after`: hanya field yang berubah, bentuk JSON skema."""
    return {field: value for field, value in body_dump_json.items()
            if field in changed}
