"""Putaran 411 item 26 antrean test ONU.

Dua cacat: (1) replace-sn menerima serial non-GPON FHTTTEST0042
(suffix bukan heksadesimal), job menghapus entry lama dulu lalu
OLT menolak pembuatan pengganti; (2) replace ke dummy valid
merantai onu_mode pemulihan WAN, tetapi replace kembali ke serial
asli tidak, karena replace pertama mengosongkan niat WAN tersimpan
(wan_mode/PPPoE) sesudah rantai diantrekan, sehingga replace kedua
tidak punya niat WAN untuk dirantai.

Semua fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
import contextlib
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import ValidationAppError
from app.core.security import encrypt_secret
from app.drivers.types import DriverResult
from app.schemas.onu import AuthorizeBody, ReplaceOnuBody
from app.services import onu_action_service, onu_service


def test_skema_replace_dan_authorize_menolak_serial_non_gpon():
    with pytest.raises(PydanticValidationError):
        ReplaceOnuBody(serial_number="FHTTTEST0042", confirm=True)
    with pytest.raises(PydanticValidationError):
        AuthorizeBody(olt_id=1, serial_number="FHTTTEST0042",
                      customer_name="test")
    # Bentuk sah produksi: vendor 4 alfanumerik (termasuk berdigit
    # TF2G) + 8 heksadesimal; huruf kecil diterima lalu
    # dinormalisasi service.
    for serial in ("FHTTC19C689D", "ZTEGC18DB646", "HWTC15FEC6B1",
                   "TF2G0123ABCD", "fhttc19c689d"):
        assert ReplaceOnuBody(serial_number=serial, confirm=True)


async def test_gerbang_enqueue_replace_menolak_serial_non_gpon():
    onu = SimpleNamespace(id=1, olt_id=31, serial_number="FHTTC19C689D",
                          onu_index=106)
    with pytest.raises(ValidationAppError):
        await onu_service._validate_job_payload(
            None, onu, "replace_onu", {"serial_number": "FHTTTEST0042"})


class _Result:
    def first(self):
        return (9, 128)

    def scalars(self):
        return self

    def all(self):
        return []


class _Db:
    def __init__(self):
        self.user = SimpleNamespace(id=1, role="admin")
        self.no_autoflush = contextlib.nullcontext()

    async def get(self, model, pk, **kwargs):
        if model.__name__ == "User":
            return self.user
        return SimpleNamespace(id=pk, max_onu_per_port=128,
                               is_active=True, is_default=True,
                               acs_url="http://acs.example:7547/",
                               username="acs", password_enc=None,
                               mgmt_priority=2)

    async def scalar(self, stmt):
        return SimpleNamespace(
            id=1, is_active=True, acs_url="http://acs.example:7547/",
            username="acs", password_enc=None, mgmt_priority=2,
            max_onus=128, max_onu_per_port=128, slot=2, port=6,
            olt_id=31, oper_state="up")

    async def flush(self):
        pass

    async def commit(self):
        pass

    async def rollback(self):
        pass

    def add(self, _obj):
        pass

    async def execute(self, stmt):
        if "users" in str(stmt):
            # Aktor lima kolom load_actor (putaran 593).
            row = (self.user.id, self.user.role, None, None, True)
            return SimpleNamespace(first=lambda: row)
        return _Result()

    async def begin_nested(self):
        return SimpleNamespace(rollback=self._noop)

    async def _noop(self):
        pass


class _Driver:
    def __init__(self):
        self.authorize_calls = []

    async def authorize(self, req):
        self.authorize_calls.append(req)
        return DriverResult(success=True, raw_command="onu 106 ...",
                            raw_output="", message="ok")

    async def list_onu_ids(self, slot, port):
        return {1, 2}


def _onu():
    return SimpleNamespace(
        id=7373, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="FHTTC19C689D", auth_type="sn",
        onu_type="ALL-ONT", name="test", description="test",
        loid=None, vlan_id=70,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        config_state="success", wan_mode="pppoe",
        onu_mode="routing", wan_vlan=68, pppoe_username="pelanggan",
        pppoe_password_enc=encrypt_secret("rahasia-test"),
        wan_ip_address="172.29.68.10", wan_subnet_mask=None,
        wan_gateway=None, wan_dns=None, wan_dns_secondary=None,
        wan_remote_access=False, mgmt_ip_mode="dhcp",
        ip_address="10.111.192.148", mgmt_subnet_mask=None,
        mgmt_gateway=None, tr069_profile_id=None,
        config_method="omci", genieacs_device_id=None,
        mac_address=None, software_version=None,
        hardware_version=None, port_configs={"eth": {}},
        service_port_indices=[1, 2, 3], registered_at=None,
        registered_by=None, device_name=None,
        device_description=None, service_vlan_ids=[68, 100])


def _patch(monkeypatch, onu, chains, deletes):
    pon = SimpleNamespace(id=9, slot=2, port=6, max_onus=128,
                          olt_id=31, oper_state="up")
    vlan = SimpleNamespace(id=70, vlan_id=68, is_active=True,
                           olt_id=31, type="internet")

    async def fake_load(db, job):
        return onu, pon

    async def fake_false(*args, **kwargs):
        return False

    async def fake_none(*args, **kwargs):
        return None

    async def fake_true(*args, **kwargs):
        return True

    async def fake_delete(*args, **kwargs):
        deletes.append(args)
        return DriverResult(success=True, raw_command="no onu",
                            raw_output="", message="ok")

    async def fake_lock_vlan(db, vlan_id):
        return vlan

    async def fake_lock_profiles(db, ids):
        return {}

    async def fake_mgmt_numbers(db, olt_id):
        return {100}

    async def fake_mgmt_profile(db, olt_id):
        return "VOIPMNG-10M"

    async def fake_enqueue(db, onu_id, job_type, user, payload):
        chains.append((job_type, payload))
        return 237822 + len(chains)

    async def fake_prereqs(*args, **kwargs):
        return set()

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
    monkeypatch.setattr(onu_service, "_validate_reauthorize_prereqs",
                        fake_prereqs)
    monkeypatch.setattr(onu_service, "_delete_for_reauthorize",
                        fake_delete)
    monkeypatch.setattr(onu_service, "_record", fake_none)
    monkeypatch.setattr(onu_service, "_require_claim_owned", fake_none)
    monkeypatch.setattr(onu_service, "log_activity", fake_none)
    monkeypatch.setattr(onu_service.onu_repo, "exists_index", fake_false)
    monkeypatch.setattr(onu_service.onu_repo, "lock_vlan_share",
                        fake_lock_vlan)
    monkeypatch.setattr(onu_service.onu_repo, "lock_speed_profiles_share",
                        fake_lock_profiles)
    monkeypatch.setattr(onu_service.onu_repo, "management_vlan_numbers",
                        fake_mgmt_numbers)
    monkeypatch.setattr(onu_service, "_reject_effective_management_vlan",
                        fake_none)
    monkeypatch.setattr(onu_service, "require_vlan_egress", fake_none)
    monkeypatch.setattr(onu_action_service, "_mgmt_tcont_profile_name",
                        fake_mgmt_profile)
    monkeypatch.setattr(onu_service.job_repo, "claim_owned", fake_true)
    monkeypatch.setattr(onu_service, "enqueue_onu_job_by_id", fake_enqueue)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)


def _job(serial):
    return SimpleNamespace(
        id=237793, job_type="replace_onu",
        payload={"serial_number": serial}, created_by=1,
        started_at=None)


async def test_replace_worker_serial_non_gpon_tanpa_delete(monkeypatch):
    onu = _onu()
    chains, deletes = [], []
    _patch(monkeypatch, onu, chains, deletes)
    with pytest.raises(ValidationAppError):
        await onu_service.replace_onu(
            _Db(), _job("FHTTTEST0042"), _Driver())
    assert deletes == []
    assert onu.serial_number == "FHTTC19C689D"


async def test_replace_dummy_lalu_kembali_sama_sama_merantai_wan(monkeypatch):
    onu = _onu()
    chains, deletes = [], []
    _patch(monkeypatch, onu, chains, deletes)
    driver = _Driver()
    await onu_service.replace_onu(_Db(), _job("FHTT00000042"), driver)
    assert onu.serial_number == "FHTT00000042"
    # Niat WAN operator bertahan melewati replace: rantai pertama
    # bisa gagal (dummy belum di ACS) dan replace berikutnya wajib
    # tetap bisa memulihkannya.
    assert onu.wan_mode == "pppoe"
    assert onu.pppoe_username == "pelanggan"
    assert onu.pppoe_password_enc
    # Turunan perangkat lama tetap dikosongkan jujur.
    assert onu.port_configs is None
    assert onu.ip_address is None
    assert onu.service_port_indices is None

    await onu_service.replace_onu(_Db(), _job("FHTTC19C689D"), driver)
    assert onu.serial_number == "FHTTC19C689D"
    assert [kind for kind, _ in chains] == ["onu_mode", "onu_mode"]
    for _kind, payload in chains:
        assert payload["wan_mode"] == "pppoe"
        assert payload["pppoe_username"] == "pelanggan"
        assert payload["wan_vlan"] == 68
