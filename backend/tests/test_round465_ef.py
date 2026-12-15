"""Putaran 465 E/F: redact_job satu lintasan sanitasi+redaksi.

Jalur baca job (detail, frame SSE) sebelumnya melintasi payload
dan result tiga kali: _json_safe_value menyalin+mengenkode semua
string, JobOut memvalidasi salinan itu, lalu scrub/redaksi
melintasi lagi dan membandingkan hasilnya secara mendalam.
Sanitasi skalar/kunci kini menyatu ke scrub payload dan redaksi
result itu sendiri, jadi redact_job cukup satu lintasan per
struktur sebelum validasi. Perilaku jujurnya tidak berubah:
kunci rahasia tetap None, skalar korup tetap dinormalkan, kunci
bukan-teks tetap menjadi teks, dan output config utuh manager
tetap dipertahankan (tetapi tetap aman JSON).
"""

import json
import math
from datetime import UTC, datetime
from types import SimpleNamespace

from app.repositories import job_repo
from app.services import job_service


def _job(payload, result, job_type="authorize_onu"):
    return SimpleNamespace(
        id=1, job_type=job_type, status="success", priority=0,
        payload=payload, result=result, olt_id=1, onu_id=2,
        created_by=1, attempts=1, max_attempts=3,
        created_at=datetime(2026, 12, 13, tzinfo=UTC),
        started_at=None, finished_at=None, duration_ms=10,
        error_message=None, error_code=None)


_VIEWER = SimpleNamespace(role="superadmin")


def test_redact_job_tanpa_lintasan_sanitasi_penuh_terpisah(monkeypatch):
    """_json_safe_value tidak lagi melintasi seluruh payload/result.

    Daun string/skalar sah boleh dinilai satu per satu oleh
    scrub/redaksi, tetapi wadah dict/list bersih tidak boleh
    disalin ulang oleh lintasan sanitasi terpisah sebelum
    lintasan scrub/redaksi yang memang wajib berjalan.
    """
    calls = []
    original = job_repo._json_safe_value

    def counting(value, _depth=0):
        calls.append(value)
        return original(value, _depth)

    monkeypatch.setattr(job_repo, "_json_safe_value", counting)
    payload = {"fields": {"mode": "pppoe", "vlan": 100},
               "items": [{"path": "a.b", "value": "1"}]}
    result = {"steps": [{"command": "show pon", "ok": True}],
              "count": 5}
    out = job_service.redact_job(_job(payload, result), _VIEWER)
    assert out.payload == payload
    assert out.result == result
    containers = [v for v in calls if isinstance(v, (dict, list))]
    assert containers == []


def test_redact_job_sanitasi_dan_redaksi_tetap_utuh():
    payload = {
        "password": "rahasia",
        "fields": {"username": "u1", "big": 10 ** 5000,
                   "nan": math.nan, 7: "kunci angka"},
        "note": "password=hunter2",
    }
    result = {
        "nested": {"token": "abc", "ratio": math.inf,
                   "when": datetime(2026, 12, 13, tzinfo=UTC)},
        "steps": [{"command": "pppoe 1 password hunter2"}],
    }
    out = job_service.redact_job(_job(payload, result), _VIEWER)
    assert out.payload["password"] is None
    assert out.payload["fields"]["big"] is None
    assert out.payload["fields"]["nan"] is None
    assert out.payload["fields"]["7"] == "kunci angka"
    assert "hunter2" not in out.payload["note"]
    assert out.result["nested"]["token"] is None
    assert out.result["nested"]["ratio"] is None
    assert out.result["nested"]["when"] == "2026-12-13T00:00:00+00:00"
    assert "hunter2" not in out.result["steps"][0]["command"]
    json.dumps(out.model_dump(mode="json"), allow_nan=False)


def test_redact_job_output_utuh_manager_tetap_aman_json():
    """Kunci output job sensitif dipertahankan, teks korup dibersihkan."""
    result = {"output": "config\x00baris\ud800akhir"}
    out = job_service.redact_job(
        _job({}, result, job_type="read_onu_running_config"), _VIEWER)
    assert "\x00" not in out.result["output"]
    assert "\ud800" not in out.result["output"]
    json.dumps(out.model_dump(mode="json"), allow_nan=False)
    # Non-manager tetap tidak menerima output utuh itu.
    plain = job_service.redact_job(
        _job({}, dict(result), job_type="read_onu_running_config"),
        SimpleNamespace(role="user"))
    assert plain.result["output"] is None
