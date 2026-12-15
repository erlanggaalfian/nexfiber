"""Putaran 157 (rotasi A API + B lapisan data).

Yang dikunci di sini:
- aksi per-id berbasis job is not buntu 422 on serial kembar
  antar-OLT dalam satu scope (enqueue berkunci id), sedangkan
  jalur per-serial tetap menolak ambigu;
- skalar JSONB korup (int raksasa, float non-finite) di payload
  dan result job dinormalkan for semua peran, not hanya
  payload non-manager;
- bool body request ketat: 1/"yes"/1.0 is rejected 422, true/false
  JSON tetap lulus;
- string set-params TR-069 menolak characters kontrol/NUL dan
  password WLAN dihitung byte ASCII tercetak.
"""

import math
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core.exceptions import ValidationAppError
from app.models.user import User
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.onu import StateBody
from app.services import job_service, onu_service
from app.services import tr069_service as tr069

_NOW = datetime(2026, 12, 8, 5, 0, tzinfo=UTC)
_USER = User(id=1, username="uji", full_name="Uji", role="admin")


# --- A157-2: enqueue berkunci id melewati serial kembar ------------------

async def test_enqueue_by_id_mengantre_baris_yang_ditunjuk(monkeypatch):
    onu_b = SimpleNamespace(id=22, olt_id=2, serial_number="SAMA123",
                            config_state="success", onu_index=5)
    captured = {}

    async def fake_scoped(db, onu_id, scope):
        assert onu_id == 22
        return onu_b, SimpleNamespace(id=9)

    async def fake_states(db, olt_ids):
        return {2: (True, None)}

    async def fake_gate(db, onu, job_type):
        captured["gate_onu"] = onu.id

    async def fake_validate(db, onu, job_type, payload, **kw):
        captured["validate_onu"] = onu.id

    async def fake_enqueue(db, job_type, olt_id, onu_id, payload, created_by):
        captured.update(job_type=job_type, olt_id=olt_id, onu_id=onu_id)
        return SimpleNamespace(id=77)

    class _Db:
        async def commit(self):
            pass

    monkeypatch.setattr(onu_service.onu_repo, "get_scoped_onu_with_pon",
                        fake_scoped)
    monkeypatch.setattr(onu_service, "_olt_states", fake_states)
    monkeypatch.setattr(onu_service, "_check_onu_job_gate", fake_gate)
    monkeypatch.setattr(onu_service, "_validate_job_payload", fake_validate)
    monkeypatch.setattr(onu_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(onu_service.job_service, "enqueue", fake_enqueue)

    # Putaran 294: reboot satuan wajib confirm=true di
    # gerbang _enqueue_for_onu.
    job_id = await onu_service.enqueue_onu_job_by_id(
        _Db(), 22, "reboot_onu", _USER, {"confirm": True})
    assert job_id == 77
    assert captured == {"gate_onu": 22, "validate_onu": 22,
                        "job_type": "reboot_onu", "olt_id": 2, "onu_id": 22}


async def test_enqueue_per_serial_tetap_422_ambigu(monkeypatch):
    async def fake_resolve(db, serials, user):
        return {}, {"SAMA123"}

    monkeypatch.setattr(onu_service, "_resolve_enqueue_targets", fake_resolve)
    with pytest.raises(ValidationAppError):
        await onu_service.enqueue_onu_job(object(), "SAMA123", "reboot_onu",
                                          _USER, {})


# --- A157-4: sanitasi skalar universal payload/result --------------------

def _job(payload, result):
    return SimpleNamespace(
        id=9, job_type="reboot_onu", status="success", priority=100,
        payload=payload, result=result, olt_id=1, onu_id=2,
        created_by=3, attempts=1, max_attempts=3, created_at=_NOW,
        started_at=_NOW, finished_at=_NOW, duration_ms=5,
        error_message=None, error_code=None)


def test_redact_job_skalar_korup_dinormalkan_semua_peran():
    huge = 10 ** 5000
    job = _job({"n": huge, "f": math.inf}, {"n": huge, "f": math.nan, "ok": 3})
    for viewer in (_USER, None):
        out = job_service.redact_job(job, viewer)
        assert out.payload == {"n": None, "f": None}
        assert out.result == {"n": None, "f": None, "ok": 3}
        # Serialisasi JSON harus sah (tanpa token NaN/Infinity).
        dumped = out.model_dump_json()
        assert "NaN" not in dumped and "Infinity" not in dumped


# --- A157-6: bool request ketat ------------------------------------------

@pytest.mark.parametrize("value", [1, 0, "yes", "on", 1.0, "true"])
def test_bool_request_non_bool_ditolak(value):
    with pytest.raises(ValidationError):
        StateBody(enabled=value)
    with pytest.raises(ValidationError):
        GraphDeleteRequest(kinds=["traffic"], date_from=date(2026, 12, 1),
                           date_to=date(2026, 12, 2), confirm=value)


def test_bool_request_true_false_lulus():
    assert StateBody(enabled=True).enabled is True
    assert StateBody(enabled=False).enabled is False
    req = GraphDeleteRequest(kinds=["traffic"], date_from=date(2026, 12, 1),
                             date_to=date(2026, 12, 2), confirm=True)
    assert req.confirm is True


# --- A157-8: karakter kontrol dan byte password TR-069 -------------------

def _payload(section, fields=None, **kw):
    base = {"section": section, "fields": fields or {}, "items": [],
            "wlan_index": 1, "index": 1, "base_path": None}
    base.update(kw)
    return base


def test_tr069_password_wlan_karakter_kontrol_ditolak():
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_payload("wlan", {"password": "abc\ndefgh"}))


def test_tr069_password_wlan_multibyte_dihitung_byte():
    # 40 karakter é = 80 byte: di luar frasa WPA 8-63 byte.
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(_payload("wlan", {"password": "é" * 40}))
    tr069._validate_set_params(_payload("wlan", {"password": "kata-sandi-123"}))
    tr069._validate_set_params(_payload("wlan", {"password": "a" * 64}))


def test_tr069_generic_string_nul_ditolak():
    payload = _payload("generic", items=[{
        "path": "InternetGatewayDevice.DeviceInfo.Description",
        "type": "xsd:string", "value": "a\x00b"}])
    with pytest.raises(ValidationAppError):
        tr069._validate_set_params(payload)
    payload["items"][0]["value"] = "deskripsi sah"
    tr069._validate_set_params(payload)
