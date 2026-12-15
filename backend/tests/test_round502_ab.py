"""Putaran 502 (backend A/B): CIDR pool IP dan ACL remote wajib
kanonis seperti token jaringan lain (gateway pool, route VPN,
subnet VPN, normalize_ipv4_network): spasi tepi hasil tempel
dibuang, bukan ditolak seolah CIDR-nya tidak sah.

_cidr sebelumnya meneruskan nilai mentah ke ip_network yang
menolak spasi tepi, padahal field tetangganya di payload yang
sama (name, gateway, note) semuanya di-strip, dan definisi
bersama normalize_ipv4_network yang dipanggil _pool_cidr
sesudahnya juga men-strip. Akibatnya pool/ACL yang ditempel
dari dokumen dengan spasi tepi menjawab 422 "CIDR is invalid"
untuk CIDR yang sebenarnya sah, sementara gateway ber-spasi
tepi pada permintaan yang sama diterima.
"""

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.schemas.network_masters import (
    IpPoolIn, IpPoolPatch, RemoteAclIn, RemoteAclPatch)
from app.services.network_master_service import _validate_pool_values


def test_pool_cidr_spasi_tepi_dikanonisasi():
    body = IpPoolIn(name="Pool A", cidr="  192.168.10.0/24  ",
                    gateway=" 192.168.10.1 ")
    assert body.cidr == "192.168.10.0/24"
    assert body.gateway == "192.168.10.1"


def test_acl_cidr_spasi_tepi_dikanonisasi():
    body = RemoteAclIn(name="ACL A", cidr="\t10.0.0.0/8 ")
    assert body.cidr == "10.0.0.0/8"
    # 0.0.0.0/0 tetap sah untuk ACL (semua sumber), juga ber-spasi.
    body = RemoteAclIn(name="ACL B", cidr=" 0.0.0.0/0 ")
    assert body.cidr == "0.0.0.0/0"


def test_patch_cidr_spasi_tepi_dikanonisasi():
    assert IpPoolPatch(cidr=" 172.16.0.0/16").cidr == "172.16.0.0/16"
    assert RemoteAclPatch(cidr="172.16.0.0/16 ").cidr == "172.16.0.0/16"


def test_service_cidr_spasi_tepi_dikanonisasi():
    # Gerbang terakhir service memakai definisi _cidr/_pool_cidr
    # yang sama: pemanggil non-router mendapat bentuk kanonis
    # yang sama, bukan penolakan berbeda dari router.
    values = {"cidr": " 192.168.20.0/24 "}
    _validate_pool_values(values, allocation=True)
    assert values["cidr"] == "192.168.20.0/24"
    values = {"cidr": " 10.1.0.0/16 "}
    _validate_pool_values(values, allocation=False)
    assert values["cidr"] == "10.1.0.0/16"


def test_cidr_spasi_saja_dan_host_bits_tetap_ditolak():
    # Strip bukan pelonggaran: kosong sesudah strip dan CIDR
    # ber-host-bits tetap 422 seperti sebelumnya.
    with pytest.raises(ValidationError):
        IpPoolIn(name="Pool A", cidr="   ")
    with pytest.raises(ValidationError):
        RemoteAclIn(name="ACL A", cidr=" 192.168.10.5/24 ")
    with pytest.raises(ValidationAppError):
        _validate_pool_values({"cidr": "   "}, allocation=True)
