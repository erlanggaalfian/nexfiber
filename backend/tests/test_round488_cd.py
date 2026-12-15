"""Putaran 488 rotasi C/D.

Payload job JSONB bukan objek (list/string/angka korup, kelas
yang dinormalkan housekeeping putaran 104/107) dibaca getter
penanda worker sebagai {} tetapi setter penandanya meledak
TypeError/ValueError: _set_recheck_timeouts dan
_mark_session_refused di worker, serta _store_fh_acl_snapshot
di tr069_service. Di _defer_requeue ledakan itu terjadi
sebelum try requeue, jadi keputusan tunda tanpa penalti yang
sudah benar berubah kegagalan terhitung (job sekali-percobaan
bisa tertutup terminal) padahal perintah belum terkirim.
"""

from types import SimpleNamespace

import pytest

from app.repositories import job_repo
from app.services import tr069_service
from app.worker import main as worker_main

RUSAK = (["x"], "teks", 7, True)


def test_set_recheck_timeouts_payload_bukan_objek():
    for rusak in RUSAK:
        job = SimpleNamespace(payload=rusak)
        worker_main._set_recheck_timeouts(job, 1)
        assert job.payload == {"_recheck_timeouts": 1}
        job = SimpleNamespace(payload=rusak)
        worker_main._set_recheck_timeouts(job, 0)
        assert job.payload == {}


def test_mark_session_refused_payload_bukan_objek():
    for rusak in RUSAK:
        job = SimpleNamespace(payload=rusak)
        worker_main._mark_session_refused(job)
        assert set(job.payload) == {worker_main.SESSION_REFUSED_AT_KEY}
        assert worker_main._session_refused_at(job) is not None


def test_penanda_payload_objek_tetap_utuh():
    job = SimpleNamespace(payload={"section": "wan_mode"})
    worker_main._set_recheck_timeouts(job, 2)
    assert job.payload == {"section": "wan_mode",
                           "_recheck_timeouts": 2}
    worker_main._mark_session_refused(job)
    assert job.payload["section"] == "wan_mode"
    assert job.payload["_recheck_timeouts"] == 2


@pytest.mark.asyncio
async def test_store_fh_acl_snapshot_payload_bukan_objek(monkeypatch):
    async def owned(_db, _job_id, _token):
        return True

    monkeypatch.setattr(job_repo, "claim_owned", owned)

    class _Db:
        commits = 0

        async def commit(self):
            self.commits += 1

        async def rollback(self):
            pass

    for rusak in RUSAK:
        db = _Db()
        job = SimpleNamespace(id=9, started_at=None, payload=rusak)
        await tr069_service._store_fh_acl_snapshot(
            db, job, [(2, {"new": True})])
        assert db.commits == 1
        assert job.payload == {"fh_acl_snapshot": [[2, {"new": True}]]}
