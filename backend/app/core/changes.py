"""Perbandingan perubahan efektif PATCH: satu definisi untuk semua service.

PATCH yang mengirim nilai yang sama dengan keadaan tersimpan (atau body
kosong) sebelumnya tetap menulis log aktivitas "update" dan commit,
sehingga halaman Log mengklaim ada perubahan padahal tidak ada yang
berubah. Service memakai helper ini untuk melewati tulis + log bila
tidak ada field yang benar-benar berubah, dan log `after` hanya memuat
field yang berubah.
"""

from decimal import Decimal
from ipaddress import IPv4Address, IPv4Network, IPv6Address, IPv6Network

_IP_TYPES = (IPv4Address, IPv6Address, IPv4Network, IPv6Network)


def same_value(current, value) -> bool:
    """Kesamaan nilai tersimpan vs nilai PATCH, lintas tipe kolom.

    Kolom Numeric kembali sebagai Decimal sedangkan skema mengirim
    float: Decimal("-6.200000") == -6.2 adalah False di Python karena
    float tidak eksak, jadi keduanya dibandingkan lewat Decimal(str()).
    Kolom CIDR/INET kembali sebagai objek ipaddress dan host OLT
    tersimpan sebagai string: keduanya dibandingkan sebagai string.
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
        return str(current) == str(value)
    return current == value


def effective_changes(obj, values: dict) -> dict:
    """Subset `values` yang berbeda dari keadaan `obj` saat ini."""
    return {field: value for field, value in values.items()
            if not same_value(getattr(obj, field, None), value)}


def changed_after(body_dump_json: dict, changed: dict) -> dict:
    """Payload log `after`: hanya field yang berubah, bentuk JSON skema."""
    return {field: value for field, value in body_dump_json.items()
            if field in changed}
