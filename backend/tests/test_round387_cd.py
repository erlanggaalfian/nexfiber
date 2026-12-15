"""Tes putaran 387 (item 8 antrean test ONU).

C387-1: job tr069_set_params yang task-nya hanya terantre di ACS
(HTTP 202, ONU tidak inform) tidak boleh berakhir success seolah
perubahan terpasang: job menunggu inform secara terbatas, lalu
gagal sesaat (DriverError) supaya worker me-retry, dan pada
percobaan habis gagal jujur.
C387-2: bila inform datang dan antrean task lama terkuras selama
penantian, job sukses dengan queued False.
C387-3: set_params tidak mengantrekan task identik kedua selagi
task yang sama masih pending di ACS (retry job tidak menumpuk
duplikat di antrean, pola reboot/addObject putaran 38/74).
C387-4: GET Detail ONU TR-069 tidak 500 MissingGreenlet sesudah
_persist_derived_wan me-rollback (rollback mengedaluarsakan semua
objek sesi termasuk user; membaca user.role sesudahnya memicu
lazy-load sinkron di sesi async).
"""
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import DriverError
from app.services import genieacs_service as acs
from app.services import onu_service, tr069_service


def _onu387():
    return SimpleNamespace(
        id=5, deleted_at=None, config_method="tr069",
        serial_number="TEST00000387", genieacs_device_id="DEV1")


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


def _job387():
    return SimpleNamespace(
        id=387, onu_id=5, started_at=datetime.now(UTC),
        payload={"section": "wlan", "fields": {"ssid": "Baru"},
                 "wlan_index": 1},
        job_type="tr069_set_params")


def _wire_queued(monkeypatch, client, records):
    async def fake_resolve(_db, _onu, **_kw):
        return client, "DEV1"

    async def fake_edit_wlan(_client, _device_id, _fields, _index):
        return {"sent": [], "failed": [], "failed_transient": [],
                "queued": ["ssid"]}

    async def fake_record(_db, _job, _onu, _action, ok, message):
        records.append((ok, message))

    monkeypatch.setattr(tr069_service, "_resolve_device", fake_resolve)
    monkeypatch.setattr(acs, "edit_wlan_params", fake_edit_wlan)
    monkeypatch.setattr(tr069_service, "_record_acs", fake_record)
    # Penantian inform dipersingkat untuk tes; raising=False supaya
    # tes tetap jalan (dan gagal) di kode lama yang belum punya
    # konstanta penantian ini.
    monkeypatch.setattr(
        tr069_service, "ACS_QUEUED_WAIT_S", 0.05, raising=False)
    monkeypatch.setattr(
        tr069_service, "ACS_QUEUED_POLL_S", 0.01, raising=False)


@pytest.mark.asyncio
async def test_c387_1_terantre_tanpa_inform_bukan_sukses(monkeypatch):
    onu = _onu387()
    records = []

    class _Client:
        async def refresh(self, _device_id, _path, timeout=None):
            return True

        async def get_device(self, _device_id, **_kw):
            old = datetime.now(UTC) - timedelta(minutes=11)
            return {"_id": "DEV1", "_lastInform": old.isoformat()}

        async def pending_tasks(self, _device_id):
            old = datetime.now(UTC) - timedelta(minutes=1)
            return [{"_id": "t1", "device": "DEV1",
                     "name": "setParameterValues",
                     "timestamp": old.isoformat()}]

    _wire_queued(monkeypatch, _Client(), records)
    with pytest.raises(DriverError) as excinfo:
        await tr069_service.run_acs_action(_Db(onu), _job387())
    message = str(excinfo.value)
    assert "queued" in message
    assert "not" in message and "inform" in message
    assert records and records[-1][0] is False


@pytest.mark.asyncio
async def test_c387_2_inform_dan_antrean_terkuras_sukses(monkeypatch):
    onu = _onu387()
    records = []
    polls = {"n": 0}

    class _Client:
        async def refresh(self, _device_id, _path, timeout=None):
            return True

        async def get_device(self, _device_id, **_kw):
            return {"_id": "DEV1",
                    "_lastInform": datetime.now(UTC).isoformat()}

        async def pending_tasks(self, _device_id):
            polls["n"] += 1
            if polls["n"] == 1:
                old = datetime.now(UTC) - timedelta(seconds=5)
                return [{"_id": "t1", "device": "DEV1",
                         "name": "setParameterValues",
                         "timestamp": old.isoformat()}]
            return []

    _wire_queued(monkeypatch, _Client(), records)
    monkeypatch.setattr(tr069_service, "ACS_QUEUED_WAIT_S", 5.0,
                        raising=False)
    result = await tr069_service.run_acs_action(_Db(onu), _job387())
    assert result["queued"] is False
    assert "ssid" in result["message"]
    assert records and records[-1][0] is True


@pytest.mark.asyncio
async def test_c387_3_set_params_identik_pending_tidak_diduplikat():
    posts = []
    path = "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID"
    pending = [{
        "_id": "t1", "device": "dev1", "name": "setParameterValues",
        "parameterValues": [[path, "Baru", "xsd:string"]],
        "timestamp": datetime.now(UTC).isoformat(),
    }]

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=pending)
        posts.append(request)
        return httpx.Response(202, json={"_id": "task2"})

    client = acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))
    queued = await client.set_params(
        "dev1", {path: ("Baru", "xsd:string")})
    assert queued is True
    assert posts == []


@pytest.mark.asyncio
async def test_c387_4_detail_sesudah_rollback_persist_tidak_500(
        monkeypatch):
    from app.models.onu import Onu

    class _ExpiringUser:
        """user sesi async sesudah rollback: atribut kedaluarsa,
        membacanya memicu lazy-load sinkron (MissingGreenlet)."""

        def __init__(self):
            self.expired = False

        @property
        def role(self):
            if self.expired:
                raise RuntimeError(
                    "greenlet_spawn has not been called")
            return "admin"

    user = _ExpiringUser()

    class _DetailDb:
        async def execute(self, _stmt):
            return iter([(100, "Internet", "internet")])

        async def commit(self):
            pass

    async def fake_derive(_db, _onu):
        return {"onu_mode": "routing"}, False

    async def fake_persist(_db, _onu, _derived):
        # Jalur write-hit/tidak-ada-perubahan _persist_derived_wan
        # me-rollback sesi request: semua objek kedaluarsa.
        user.expired = True
        return "enc-tampil"

    monkeypatch.setattr(
        tr069_service, "derive_wan_modes_bounded", fake_derive)
    monkeypatch.setattr(
        onu_service, "_persist_derived_wan", fake_persist)

    onu = Onu()
    onu.id = 387
    onu.serial_number = "TEST00000387"
    onu.olt_id = 3
    onu.pon_port_id = 9
    onu.auth_type = "sn"
    onu.status = "online"
    onu.config_state = "success"
    onu.service_vlan_ids = [100]
    onu.description = None
    onu.pppoe_password_enc = "enc-tampil"
    onu.onu_mode = None
    onu.wan_mode = None
    onu.config_method = "tr069"
    onu.wan_remote_access = False
    row = (onu, "WNG", 1, 2, None, None, 100, None, None, None, None,
           None, None, "online", None)

    detail = await onu_service._detail_from_row(_DetailDb(), row, user)
    assert detail is not None
    assert detail.onu_mode == "routing"
