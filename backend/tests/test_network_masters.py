"""Unit test master jaringan: validasi CIDR dan hitungan pemakaian pool."""

import ipaddress

import pytest
from pydantic import ValidationError

from sqlalchemy.exc import IntegrityError

from app.models.network_masters import IpPool
from app.schemas.network_masters import IpPoolIn, VoipProfileIn
from app.services.network_master_service import _is_unique_violation, _pool_out


def test_cidr_normalized_and_validated():
    # S14: CIDR ber-host-bits ditolak 422, bukan dinormalisasi diam-diam.
    assert IpPoolIn(name="WAN", cidr="172.29.64.0/22").cidr == "172.29.64.0/22"
    with pytest.raises(ValidationError):
        IpPoolIn(name="WAN", cidr="172.29.64.9/22")
    with pytest.raises(ValidationError):
        IpPoolIn(name="WAN", cidr="bukan-cidr")


def test_pool_usage_and_next_free_skips_gateway_and_used():
    pool = IpPool(id=1, name="WAN-POOL-1", cidr="172.29.64.0/30", kind="wan",
                  olt_id=None, gateway="172.29.64.1", note=None)
    used = {ipaddress.ip_address("172.29.64.1")}
    out = _pool_out(pool, used)
    assert out.total_addresses == 2
    assert out.used_addresses == 1
    assert out.free_addresses == 1
    assert out.next_free_ip == "172.29.64.2"


def test_pool_full_has_no_next_free():
    pool = IpPool(id=1, name="P", cidr="10.0.0.0/30", kind="management",
                  olt_id=None, gateway=None, note=None)
    used = {ipaddress.ip_address("10.0.0.1"), ipaddress.ip_address("10.0.0.2")}
    assert _pool_out(pool, used).next_free_ip is None


class _PgError(Exception):
    def __init__(self, sqlstate):
        super().__init__(sqlstate)
        self.sqlstate = sqlstate


def test_only_unique_violation_becomes_name_conflict():
    # Nama dobel (23505) menjadi 409; NOT NULL (23502, skema tertinggal)
    # tidak boleh disamarkan jadi "nama sudah dipakai".
    assert _is_unique_violation(IntegrityError("x", None, _PgError("23505")))
    assert not _is_unique_violation(IntegrityError("x", None, _PgError("23502")))


def test_voip_codecs_restricted():
    with pytest.raises(ValidationError):
        VoipProfileIn(name="SIP", sip_server="10.0.0.50", codecs=["Opus"])
    ok = VoipProfileIn(name="SIP", sip_server="10.0.0.50", codecs=["G.711", "G.729"])
    assert ok.sip_port == 5060
