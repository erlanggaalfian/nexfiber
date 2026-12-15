"""Putaran 567 (C job/worker): tahap metrik rantai onboarding
yang job-nya menjawab inventory_skipped untuk kedua kalinya
(full_retried sudah terpakai) jatuh ke success, padahal
inventaris CLI tidak pernah terbaca pada kedua percobaan.
Cabang kembarnya inventory_failed (putaran 95) berakhir
failed jujur pada kegagalan kedua; cabang skipped harus
sama: satu kali antre ulang, lalu failed, bukan onboarding
tuntas karangan."""

from datetime import UTC, datetime
from types import SimpleNamespace

from app.services import olt_onboarding


class _Db:
    def __init__(self, jobs: dict | None = None):
        self.jobs = jobs or {}

    async def get(self, _model, job_id):
        return self.jobs.get(job_id)

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self.jobs.get(stmt.compile().params.get("id_1"))
        return SimpleNamespace(first=lambda: job)

    async def scalar(self, stmt, *_a, **_kw):
        # _adoptable membaca payload saja (putaran 597).
        job = self.jobs.get(stmt.compile().params.get("id_1"))
        return getattr(job, "payload", None)


def _chain_at_metrics(job_id: int) -> dict:
    record = olt_onboarding._blank(datetime.now(UTC), "uji", None)
    record["state"] = "running"
    record["stages"][0]["status"] = "success"
    record["stages"][1]["status"] = "running"
    record["stages"][1]["job_id"] = job_id
    for stage in record["stages"][2:]:
        stage["status"] = "success"
    return record


def _metrics_job(result: dict) -> SimpleNamespace:
    return SimpleNamespace(status="success", result=result,
                           error_message=None,
                           finished_at=datetime.now(UTC))


async def test_inventory_skipped_pertama_antre_ulang_sekali():
    record = _chain_at_metrics(5671)
    db = _Db({5671: _metrics_job({"inventory_skipped": True})})
    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    stage = record["stages"][1]
    assert stage["status"] == "pending"
    assert stage["job_id"] is None
    assert stage["full_retried"] is True
    assert record["state"] == "running"


async def test_inventory_skipped_kedua_gagal_jujur_bukan_success():
    record = _chain_at_metrics(5672)
    record["stages"][1]["full_retried"] = True
    db = _Db({5672: _metrics_job({"inventory_skipped": True})})
    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    stage = record["stages"][1]
    assert stage["status"] == "failed"
    assert stage["error"]
    assert record["state"] == "failed"


async def test_metrik_penuh_sukses_tetap_success():
    record = _chain_at_metrics(5673)
    record["stages"][1]["full_retried"] = True
    db = _Db({5673: _metrics_job({"onus_added": 2, "onus_updated": 1})})
    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    stage = record["stages"][1]
    assert stage["status"] == "success"
    assert stage["count"] == 3
    assert record["state"] == "success"
