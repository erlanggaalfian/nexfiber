"""Item 14 antrean test ONU (2026-12-12): authorize Routing Static
sukses dan Detail menyajikan trio statis lengkap dari DB, tetapi
rantai tr069_set_params section wan_mode gagal terminal (task antre
di ACS, ONU belum inform, 3 attempts habis) dan mask/gateway/DNS/
VLAN tidak terbaca balik di ACS. config_state tetap success penuh
sehingga operator mengira WAN static terpasang utuh.

Akar terbukti dari kode: kiriman setParameterValues static sudah
lengkap (IP_FIELDS + fallback VLANID native) dan parser wan_entries
sudah membaca SubnetMask/DefaultGateway/DNSServers/X_HW_VLAN/
VLANID; yang hilang adalah kejujuran keadaan: kegagalan terminal
rantai WAN tidak menandai config_state, keberhasilan WAN berikutnya
tidak menyembuhkannya, dan tulis balik authorize tidak mengisi
wan_vlan dari VLAN internet templat yang terbukti terkirim
(service-port 1) sehingga Detail wan_vlan kosong selagi rantai
belum menulisnya.

Semua fixture sintetis, DB palsu, tidak menyentuh perangkat.
"""
import contextlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.core.exceptions import DriverError
from app.drivers.types import DriverResult
from app.services import onu_action_service, onu_service, tr069_service


def _onu(**kw):
    base = dict(id=7374, deleted_at=None, config_method="tr069",
                serial_number="TEST00000395",
                genieacs_device_id="DEV395", config_state="success")
    base.update(kw)
    return SimpleNamespace(**base)


class _Db:
    def __init__(self, onu):
        self._onu = onu

    async def get(self, _model, _id):
        return self._onu

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def execute(self, _stmt):
        # fenced_log_commit: klaim job masih dimiliki eksekusi ini.
        return SimpleNamespace(rowcount=1)


def _job(*, section="wan_mode", attempts=3, max_attempts=3):
    return SimpleNamespace(
        id=235467, onu_id=7374, started_at=datetime.now(UTC),
        payload={"section": section,
                 "fields": {"onu_mode": "routing", "wan_mode": "static",
                            "wan_ip": "192.0.2.17",
                            "subnet_mask": "255.255.255.0",
                            "gateway": "192.0.2.1", "dns": "8.8.8.8",
                            "wan_vlan": 68}},
        job_type="tr069_set_params",
        attempts=attempts, max_attempts=max_attempts)


class _QueuedClient:
    async def refresh(self, _device_id, _path, timeout=None):
        return True

    async def get_device(self, _device_id, **_kw):
        old = datetime.now(UTC) - timedelta(minutes=11)
        return {"_id": "DEV395", "_lastInform": old.isoformat()}

    async def pending_tasks(self, _device_id):
        old = datetime.now(UTC) - timedelta(minutes=1)
        return [{"_id": "t1", "device": "DEV395",
                 "name": "setParameterValues",
                 "timestamp": old.isoformat()}]


def _wire(monkeypatch, *, result):
    records = []

    async def fake_resolve(_db, _onu, **_kw):
        return _QueuedClient(), "DEV395"

    async def fake_run_wan_mode(_db, _onu, _client, _device_id,
                                _fields, job=None):
        return result

    async def fake_record(_db, _job, _onu, _action, ok, message):
        records.append((ok, message))

    monkeypatch.setattr(tr069_service, "_resolve_device", fake_resolve)
    monkeypatch.setattr(tr069_service, "_run_wan_mode",
                        fake_run_wan_mode)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    monkeypatch.setattr(tr069_service, "ACS_QUEUED_WAIT_S", 0.05)
    monkeypatch.setattr(tr069_service, "ACS_QUEUED_POLL_S", 0.01)
    return records


_QUEUED = {"sent": [], "failed": [], "failed_transient": [],
           "queued": ["enable", "connection_type", "addressing_type",
                      "vlan", "external_ip", "subnet_mask", "gateway",
                      "dns"]}
_SENT = {"sent": ["enable", "external_ip", "subnet_mask", "gateway",
                  "dns", "vlan"],
         "failed": [], "failed_transient": [], "queued": []}


@pytest.mark.asyncio
async def test_item14_wan_mode_gagal_terminal_tandai_config_failed(
        monkeypatch):
    onu = _onu()
    _wire(monkeypatch, result=dict(_QUEUED))
    with pytest.raises(DriverError):
        await tr069_service.run_acs_action(_Db(onu), _job())
    # WAN belum terkonfirmasi perangkat: bukan success penuh.
    assert onu.config_state == "failed"


@pytest.mark.asyncio
async def test_item14_wan_mode_masih_retry_tidak_tandai_failed(
        monkeypatch):
    onu = _onu()
    _wire(monkeypatch, result=dict(_QUEUED))
    with pytest.raises(DriverError):
        await tr069_service.run_acs_action(
            _Db(onu), _job(attempts=1, max_attempts=3))
    # Percobaan berikutnya masih mungkin memasangnya.
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item14_wan_mode_sukses_sembuhkan_config_failed(
        monkeypatch):
    onu = _onu(config_state="failed")
    _wire(monkeypatch, result=dict(_SENT))
    result = await tr069_service.run_acs_action(_Db(onu), _job())
    assert result["queued"] is False
    assert onu.config_state == "success"


@pytest.mark.asyncio
async def test_item14_section_lain_gagal_terminal_tidak_sentuh_config(
        monkeypatch):
    # Edit kartu lain (mis. WLAN) yang gagal terminal bukan bukti
    # provisioning/WAN ONU rusak.
    onu = _onu()

    async def fake_edit_wlan(_client, _device_id, _fields, _index):
        return {"sent": [], "failed": [], "failed_transient": [],
                "queued": ["ssid"]}

    _wire(monkeypatch, result=dict(_QUEUED))
    monkeypatch.setattr(tr069_service.acs, "edit_wlan_params",
                        fake_edit_wlan)
    job = _job(section="wlan")
    job.payload = {"section": "wlan", "fields": {"ssid": "Baru"},
                   "wlan_index": 1}
    with pytest.raises(DriverError):
        await tr069_service.run_acs_action(_Db(onu), job)
    assert onu.config_state == "success"


# --- tulis balik authorize mengisi wan_vlan templat ------------------

class _WorkerDb:
    def __init__(self):
        self.user = SimpleNamespace(id=1, role="admin")
        self.no_autoflush = contextlib.nullcontext()

    async def get(self, model, pk):
        if model.__name__ == "User":
            return self.user
        return SimpleNamespace(id=pk, max_onu_per_port=128)

    async def scalar(self, stmt):
        return SimpleNamespace(
            id=1, is_active=True, acs_url="http://acs.example:7547/",
            username="acs", password_enc=None, mgmt_priority=2)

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
        return SimpleNamespace(first=lambda: (9, 128))

    async def begin_nested(self):
        return SimpleNamespace(rollback=self._noop)

    async def _noop(self):
        pass


class _Driver:
    async def authorize(self, req):
        return DriverResult(success=True, raw_command="onu 106 ...",
                            raw_output="", message="ok")


@pytest.mark.asyncio
async def test_item14_authorize_static_isi_wan_vlan_templat(monkeypatch):
    onu = SimpleNamespace(
        id=7374, olt_id=31, pon_port_id=9, onu_index=106,
        serial_number="TEST00000395", auth_type="sn",
        onu_type="ALL-ONT", name="test", description="test",
        loid=None, vlan_id=70,
        download_speed_profile_id=None, upload_speed_profile_id=None,
        line_profile_id=None, srv_profile_id=None,
        config_state="configuring", wan_mode="static",
        onu_mode="routing", wan_vlan=None, pppoe_username=None,
        pppoe_password_enc=None, wan_ip_address="192.0.2.17",
        wan_subnet_mask="255.255.255.0", wan_gateway="192.0.2.1",
        wan_dns="8.8.8.8",
        wan_remote_access=False, mgmt_ip_mode="dhcp",
        mgmt_subnet_mask=None, mgmt_gateway=None,
        tr069_profile_id=None, config_method="omci",
        registered_at=None, registered_by=None,
        device_name=None, device_description=None,
        service_vlan_ids=None)
    pon = SimpleNamespace(id=9, slot=2, port=6, max_onus=128)
    vlan = SimpleNamespace(id=70, vlan_id=68, is_active=True,
                           olt_id=31, type="internet")

    async def fake_load(db, job):
        return onu, pon

    async def fake_false(*args, **kwargs):
        return False

    async def fake_none(*args, **kwargs):
        return None

    async def fake_lock_vlan(db, vlan_id):
        return vlan

    async def fake_lock_profiles(db, ids):
        return {}

    async def fake_mgmt_numbers(db, olt_id):
        return {100}

    async def fake_mgmt_profile(db, olt_id):
        return "VOIPMNG-10M"

    async def fake_claim_owned(db, job_id, started_at):
        return True

    async def fake_enqueue(db, onu_id, job_type, user, payload):
        return 235466

    monkeypatch.setattr(onu_service, "_load", fake_load)
    monkeypatch.setattr(onu_service, "_serial_taken", fake_false)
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
    monkeypatch.setattr(onu_service.job_repo, "claim_owned",
                        fake_claim_owned)
    monkeypatch.setattr(onu_service, "enqueue_onu_job_by_id", fake_enqueue)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)

    job = SimpleNamespace(
        id=235393, job_type="authorize_onu",
        payload={"mgmt_ip": None, "tr069_enabled": True},
        created_by=1, started_at=None)
    await onu_service.authorize_onu(_WorkerDb(), job, _Driver())
    assert onu.config_state == "success"
    assert onu.service_vlan_ids == [68, 100]
    # VLAN WAN templat terbukti terkirim: Detail wan_vlan tidak
    # menunggu rantai TR-069 yang bisa gagal antre.
    assert onu.wan_vlan == 68
