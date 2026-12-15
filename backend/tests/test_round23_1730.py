"""Putaran 23 (rotasi C/D): lima perbaikan cacat pasti.

1. Aksi langsung ONU menolak kirim bila posisi/serial berubah sesudah
   perintah dibangun (tulis ke device salah).
2. Resolusi device ACS memverifikasi serial penuh; id tersimpan milik
   ONU lama after replace is not dipercaya.
3. Password payload tr069_set_params disensor for non-manager.
6. Kegagalan ACS is not menandai OLT unreachable.
(Temuan 5 WiFi open diuji di test_onu_actions.py.)
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.exceptions import ConflictError
from app.models.job import Job
from app.models.user import User
from app.services import genieacs_service as acs
from app.services import tr069_service
from app.services.job_service import redact_job, scrub_payload_secrets
from app.services.onu_action_service import _assert_built_identity
from app.worker import main as worker


# --------------------------------------------------------------- temuan 1

def _onu(pon=10, idx=5, serial="ZTEG12345678"):
    return SimpleNamespace(pon_port_id=pon, onu_index=idx, serial_number=serial)


def test_identitas_sama_lolos():
    _assert_built_identity(_onu(), (10, 5, "ZTEG12345678"))


@pytest.mark.parametrize("onu", [
    _onu(pon=11),                 # pindah PON
    _onu(idx=6),                  # indeks berubah
    _onu(serial="ZTEG99999999"),  # replace serial
])
def test_identitas_berubah_ditolak(onu):
    with pytest.raises(ConflictError):
        _assert_built_identity(onu, (10, 5, "ZTEG12345678"))


# --------------------------------------------------------------- temuan 2

def _raw(serial, device_id="dev-1"):
    return {
        "_id": device_id,
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": {"_value": serial}},
        },
    }


def _client():
    return acs.GenieAcsClient("http://nbi.test")


def test_serial_matches_serial_sama():
    assert _client().serial_matches("FHTTC19C67EA", _raw("FHTTC19C67EA"))


def test_serial_matches_serial_beda_ditolak():
    assert not _client().serial_matches("FHTTC19C67EA", _raw("FHTTC0000001"))


def test_serial_matches_hex_huawei():
    assert _client().serial_matches("HWTCAB12", _raw("48575443AB12"))


def test_serial_matches_cadangan_id():
    raw = {"_id": "000AC2-HG6045F3-FHTTC19C67EA"}
    assert _client().serial_matches("FHTTC19C67EA", raw)
    assert not _client().serial_matches("FHTTC0000001", raw)


@pytest.mark.asyncio
async def test_verified_device_menolak_id_lama_sesudah_replace():
    """Id tersimpan menunjuk device serial lama: resolusi must be jatuh
    ke pencarian serial baru, not memakai device lama."""
    client = _client()
    devices = {
        "dev-lama": _raw("FHTTC0000001", "dev-lama"),
        "dev-baru": _raw("FHTTC19C67EA", "dev-baru"),
    }

    async def get_device(device_id, **_kw):
        return devices.get(device_id)

    async def find_device_id(serial, mgmt_ip=None, pppoe_username=None, **_kw):
        assert serial == "FHTTC19C67EA"
        return "dev-baru"

    client.get_device = get_device
    client.find_device_id = find_device_id
    onu = SimpleNamespace(serial_number="FHTTC19C67EA",
                          genieacs_device_id="dev-lama")
    device_id, raw = await tr069_service._verified_device(client, onu)
    assert device_id == "dev-baru"
    assert raw is devices["dev-baru"]


@pytest.mark.asyncio
async def test_verified_device_id_cocok_dipakai():
    client = _client()
    raw = _raw("FHTTC19C67EA", "dev-1")

    async def get_device(device_id, **_kw):
        return raw if device_id == "dev-1" else None

    # Putaran 291 D3: id cocok-serial tetap dibandingkan dengan
    # pencarian serial (record terdaftar ulang bisa lebih baru);
    # pencarian yang menunjuk device yang sama mempertahankan id.
    async def find_device_id(serial, mgmt_ip=None, **_kw):
        return "dev-1"

    client.get_device = get_device
    client.find_device_id = find_device_id
    onu = SimpleNamespace(serial_number="FHTTC19C67EA",
                          genieacs_device_id="dev-1")
    device_id, got = await tr069_service._verified_device(client, onu)
    assert device_id == "dev-1"
    assert got is raw


# --------------------------------------------------------------- temuan 3

def test_scrub_payload_secrets_fields_dan_items():
    payload = {
        "section": "ppp",
        "fields": {"username": "pelanggan1", "password": "rahasia"},
        "items": [
            {"path": "InternetGatewayDevice.WANDevice.1.WANPPPConnection.1.Password",
             "value": "rahasia2", "type": "xsd:string"},
            {"path": "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1.SSID",
             "value": "RumahKu", "type": "xsd:string"},
        ],
    }
    out = scrub_payload_secrets(payload)
    assert out["fields"]["password"] is None
    assert out["fields"]["username"] == "pelanggan1"
    assert out["items"][0]["value"] is None
    assert out["items"][1]["value"] == "RumahKu"
    # Payload asli tidak ikut berubah (salinan).
    assert payload["fields"]["password"] == "rahasia"


def _job_tr069():
    now = datetime.now(UTC)
    job = Job(job_type="tr069_set_params", status="success",
              payload={"section": "ppp",
                       "fields": {"username": "u", "password": "rahasia"}},
              result={"message": "ok"}, olt_id=1, onu_id=2, created_by=1,
              attempts=1, max_attempts=3, run_after=now, created_at=now,
              updated_at=now)
    job.id = 99
    job.priority = 100
    return job


def test_redact_job_payload_tr069_untuk_user_biasa():
    viewer = User(id=9, username="u", full_name="u", password_hash="x", role="user")
    out = redact_job(_job_tr069(), viewer)
    assert out.payload["fields"]["password"] is None
    assert out.payload["fields"]["username"] == "u"


def test_redact_job_payload_tr069_manager_tersensor():
    # Putaran 291 D1 membalik semantik lama tes ini: payload
    # disensor untuk semua pembaca termasuk manager, sejajar
    # redaksi result putaran 278 D1 (kata sandi SIP/web/CLI
    # write-only di panel tidak boleh keluar lewat JobOut).
    viewer = User(id=9, username="u", full_name="u", password_hash="x", role="admin")
    out = redact_job(_job_tr069(), viewer)
    assert out.payload["fields"]["password"] is None


# --------------------------------------------------------------- temuan 6

TOKEN = datetime(2026, 12, 4, tzinfo=UTC)


class _FailDb:
    def __init__(self, job, olt):
        self._job = job
        self._olt = olt

    async def rollback(self):
        pass

    async def commit(self):
        pass

    async def get(self, model, _ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def execute(self, _stmt, *_a, **_kw):
        return SimpleNamespace(rowcount=1)


@pytest.mark.asyncio
async def test_gagal_acs_tidak_menandai_olt_unreachable():
    job = SimpleNamespace(
        id=5, job_type="tr069_reboot", olt_id=1, attempts=1, max_attempts=1,
        status="running", started_at=TOKEN, error_message=None,
        error_code=None, run_after=None, finished_at=None, duration_ms=None,
        locked_at=TOKEN, locked_by="w", result=None)
    olt = SimpleNamespace(id=1, status="online", last_error="galat lama")
    await worker._fail(
        _FailDb(job, olt), 5,
        acs.AcsError("GenieACS NBI unreachable: ConnectTimeout"), TOKEN)
    assert olt.status == "online"
    assert olt.last_error == "galat lama"
