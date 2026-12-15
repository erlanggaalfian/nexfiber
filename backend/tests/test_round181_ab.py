"""Putaran 181 (rotasi A/B) — tes unit.

A181-1: PON penuh baru ketahuan di worker after enqueue
menjawab 202; gerbang enqueue kini menolak 409 lebih dulu
(tes DB di test_round181_db.py).
A181-2: create_olt meValue registry dari body.vendor mentah
sehingga vendor "ZTE" pemanggil non-router dijawab 501 palsu,
dan uji koneksi pra-simpan is not meValue pasangan vendor/model
sehingga vendor/model tanpa driver diuji terhadap subtree ZTE
lalu dijawab menyesatkan. Tes create_olt ada di berkas DB.
A181-3: profil TR-069 bawaan boleh nonaktif padahal push
menolak profil nonaktif (tes DB di test_round181_db.py).
A181-4: PATCH profil TR-069 ber-perubahan nyata menjawab 500
MissingGreenlet after commit karena updated_at kedaluwarsa
(tes DB di test_round181_db.py).
B181-1: check constraint DB for himpunan nilai/rentang
(tes DB di test_round181_db.py).
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import (
    ConflictError,
    NotSupportedError,
    ValidationAppError,
)
from app.schemas.olt import OltTestRequest
from app.services import olt_service, onu_service


# --- A181-2: uji koneksi menilai pasangan vendor/model ---------------------

class _FakeSnmp181:
    """SNMP yang selalu menjawab sysDescr + subtree ZTE."""

    def __init__(self, *_args, **_kwargs):
        pass

    async def bulkwalk(self, oid):
        return [(oid, "ZTE ZXAN C320 V2.1.0")]


def _test_body181(**overrides):
    values = {
        "host": "192.0.2.10", "snmp_community": "public",
        "snmp_port": 161, "snmp_version": "2c",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _user181():
    return SimpleNamespace(id=181, role="admin", admin_id=None)


async def test_a181_uji_koneksi_vendor_cdata_501_sebelum_snmp(monkeypatch):
    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmp181)
    with pytest.raises(NotSupportedError, match="cdata"):
        await olt_service.test_connection(
            None, _test_body181(vendor="cdata", model="FD1608"),
            _user181())


async def test_a181_uji_koneksi_model_tanpa_driver_501(monkeypatch):
    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmp181)
    with pytest.raises(NotSupportedError, match="C600"):
        await olt_service.test_connection(
            None, _test_body181(vendor="zte", model="C600"),
            _user181())


async def test_a181_uji_koneksi_vendor_tanpa_model_422(monkeypatch):
    monkeypatch.setattr(olt_service, "SnmpTransport", _FakeSnmp181)
    with pytest.raises(ValidationAppError, match="model"):
        await olt_service.test_connection(
            None, _test_body181(vendor="zte"), _user181())


def test_a181_skema_uji_vendor_model_opsional():
    plain = OltTestRequest(host="192.0.2.10", snmp_community="public")
    assert plain.vendor is None and plain.model is None
    with_pair = OltTestRequest(
        host="192.0.2.10", snmp_community="public",
        vendor="zte", model="C320")
    assert with_pair.vendor == "zte" and with_pair.model == "C320"


# --- A181-1: bentuk galat PON penuh ----------------------------------------

def test_a181_galat_pon_penuh_409_berlabel_pon():
    pon = SimpleNamespace(slot=1, port=3)
    err = onu_service._pon_full_error(pon, 128)
    assert isinstance(err, ConflictError)
    assert err.status_code == 409
    assert "1/3" in err.message and "128" in err.message
