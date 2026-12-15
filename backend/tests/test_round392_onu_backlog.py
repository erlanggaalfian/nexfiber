"""Item 12 antrean test ONU (2026-12-12): management inactive lalu
DHCP sukses tetapi IP kosong, profil TR-069 hilang, config_method
berubah omci.

Akar: tulis balik mgmt-ip inactive menghapus niat TR-069 operator
(tr069_profile_id dikosongkan bersama config_method dan
genieacs_device_id), dan builder DHCP hanya membangun ulang
ip-host 2 tanpa memasang ulang tr069-mgmt. Sesudahnya
config_method omci membuat derive ACS Detail tidak berjalan,
jadi IP lease DHCP yang sebenarnya hidup (inform ACS bergerak)
tidak pernah terbaca ke ip_address.

Perbaikan: inactive tetap mengunci TR-069 di perangkat
(config_method omci, device dikosongkan supaya push berikutnya
pendaftaran pertama), tetapi profil operator dipertahankan
sebagai niat. Aktif lagi DHCP/static dengan profil tersimpan
dan config_method bukan tr069 mengantrekan rantai tr069_push
profil itu; push yang sukses mengembalikan config_method tr069
dan ikatan device, lalu derive ACS membaca IP lease. IP tidak
pernah dikarang di tulis balik mgmt-ip.
"""
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.services import job_service
from app.services import onu_action_service as oas


def _onu(**kw):
    base = dict(
        mgmt_ip_mode="dhcp", ip_address="10.111.192.148",
        mgmt_subnet_mask=None, mgmt_gateway=None,
        service_vlan_ids=[68, 100], config_method="tr069",
        tr069_profile_id=1, genieacs_device_id="dev-392",
        wan_remote_access=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_item12_inactive_mempertahankan_profil_operator():
    onu = _onu()
    oas._apply_mgmt_ip_writeback(
        onu, {"mode": "inactive"}, mgmt_numbers={100})
    assert onu.mgmt_ip_mode == "inactive"
    assert onu.ip_address is None
    assert onu.service_vlan_ids == [68]
    # Perangkat memang terkunci: metode jujur omci dan device
    # dikosongkan, tetapi niat operator tidak ikut terhapus.
    assert onu.config_method == "omci"
    assert onu.genieacs_device_id is None
    assert onu.tr069_profile_id == 1


def test_item12_inactive_ulang_tidak_menghapus_niat_tersimpan():
    onu = _onu(mgmt_ip_mode="inactive", ip_address=None,
               service_vlan_ids=[68], config_method="omci",
               genieacs_device_id=None)
    oas._apply_mgmt_ip_writeback(
        onu, {"mode": "inactive"}, mgmt_numbers={100})
    assert onu.tr069_profile_id == 1
    assert onu.config_method == "omci"


def test_item12_dhcp_dengan_niat_tersimpan_meminta_pulih_tr069():
    onu = _onu(mgmt_ip_mode="inactive", ip_address=None,
               service_vlan_ids=[68], config_method="omci",
               genieacs_device_id=None)
    body = {"mode": "dhcp", "_mgmt_vlan_number": 100,
            "wan_remote": False}
    oas._apply_mgmt_ip_writeback(onu, body, mgmt_numbers=set())
    assert onu.mgmt_ip_mode == "dhcp"
    assert onu.service_vlan_ids == [68, 100]
    # Tulis balik tidak mengklaim TR-069 sebelum push terbukti,
    # dan tidak mengarang IP lease.
    assert onu.config_method == "omci"
    assert onu.ip_address is None
    assert oas._tr069_restore_profile_id(onu, body) == 1


def test_item12_tanpa_niat_atau_sudah_tr069_tidak_meminta_pulih():
    dhcp = {"mode": "dhcp", "_mgmt_vlan_number": 100,
            "wan_remote": False}
    # ONU OMCI murni: DHCP tidak mengarang profil TR-069.
    assert oas._tr069_restore_profile_id(
        _onu(config_method="omci", tr069_profile_id=None), dhcp) is None
    # Sudah tr069 aktif: tidak ada push pemulihan ganda.
    assert oas._tr069_restore_profile_id(_onu(), dhcp) is None
    # Inactive tidak pernah meminta pulih.
    assert oas._tr069_restore_profile_id(
        _onu(config_method="omci"), {"mode": "inactive"}) is None
    # Static aktif lagi juga memulihkan niat yang sama.
    assert oas._tr069_restore_profile_id(
        _onu(config_method="omci"),
        {"mode": "static", "_mgmt_vlan_number": 100}) == 1


async def test_item12_rantai_push_profil_tersimpan(monkeypatch):
    calls = []

    async def fake_enqueue(db, job_type, **kw):
        calls.append((job_type, kw))
        return SimpleNamespace(id=39201)

    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    commits = []

    class FakeDb:
        async def commit(self):
            commits.append(True)

        async def rollback(self):
            commits.append(False)

    job_id = await oas._enqueue_tr069_restore(
        FakeDb(), onu_id=7372, olt_id=9, profile_id=1,
        user_id=3, job=None)
    assert job_id == 39201
    assert calls == [("tr069_push", {
        "olt_id": 9, "onu_id": 7372,
        "payload": {"profile_id": 1, "vlan_mode": None},
        "created_by": 3})]
    assert commits == [True]


async def test_item12_rantai_push_terfencing_klaim(monkeypatch):
    async def fake_enqueue(db, job_type, **kw):  # pragma: no cover
        raise AssertionError("zombie tidak boleh mengantrekan push")

    async def claim_lost(db, job_id, started_at):
        return False

    monkeypatch.setattr(job_service, "enqueue", fake_enqueue)
    monkeypatch.setattr(oas.job_repo, "claim_owned", claim_lost)

    class FakeDb:
        async def commit(self):  # pragma: no cover
            raise AssertionError("tidak ada commit zombie")

        async def rollback(self):
            pass

    with pytest.raises(DriverError):
        await oas._enqueue_tr069_restore(
            FakeDb(), onu_id=7372, olt_id=9, profile_id=1,
            user_id=3,
            job=SimpleNamespace(id=235143, started_at=None))
