"""Putaran 481 (rotasi A/B): agregat online_24h status TR-069.

Cap _lastInform masa depan (jam ACS melompat, record basi/manual)
sebelumnya lolos saringan `ts > cutoff` selamanya sampai cap itu
lewat, jadi panel mengklaim device online dalam 24 jam padahal
capnya belum terjadi. Pola yang sama dengan heartbeat worker
putaran 426: umur dinilai dua sisi.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.services import tr069_service as svc


class _Db:
    async def commit(self):
        return None

    async def scalar(self, _stmt):
        return 3


async def test_online_24h_tidak_menghitung_last_inform_masa_depan(
        monkeypatch):
    now = datetime.now(UTC)
    devices = [
        {"_id": "future",
         "_lastInform": (now + timedelta(days=1)).isoformat()},
        {"_id": "recent",
         "_lastInform": (now - timedelta(hours=1)).isoformat()},
        {"_id": "old",
         "_lastInform": (now - timedelta(hours=25)).isoformat()},
        {"_id": "broken", "_lastInform": "bukan-tanggal"},
    ]

    async def fake_settings(_db):
        return {"enabled": True, "nbi_url": "http://acs:7559",
                "cwmp_url": "http://acs:7547"}

    class FakeClient:
        def __init__(self, _url):
            pass

        async def health(self):
            return {"nbi_ok": True, "services": {},
                    "device_count": len(devices), "devices": devices}

        async def faults(self, _arg, device_ids=None):
            return []

    monkeypatch.setattr(svc, "get_settings", fake_settings)
    monkeypatch.setattr(svc.acs, "GenieAcsClient", FakeClient)

    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    result = await svc.status(_Db(), user)

    assert result["device_count"] == 4
    assert result["online_24h"] == 1
