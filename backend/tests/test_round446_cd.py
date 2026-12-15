"""Putaran 446 C/D: sampler trafik tidak memakai driver.

Handler sample_onu_traffic membangun SnmpTransport sendiri dari
community tersimpan dan secara eksplisit tidak memakai driver,
tetapi _execute tetap memanggil build_driver sebelum handler:
dekripsi kredensial CLI/enable dan resolusi vendor/model yang
gagal (ciphertext korup, vendor tanpa driver) menggagalkan
sampler SNMP sehat tiap siklus, persis alasan job ACS
dikecualikan dari pembangunan driver. Job yang handlernya
memakai driver tetap dibangun seperti semula.
"""

from types import SimpleNamespace

from app.core.exceptions import ValidationAppError
from app.worker import main as worker


def _job(job_type):
    return SimpleNamespace(
        id=446, job_type=job_type, payload={}, started_at=None)


def _patch_execute(monkeypatch, handler, build_driver):
    monkeypatch.setitem(worker.HANDLERS, "sample_onu_traffic", handler)
    monkeypatch.setitem(worker.HANDLERS, "sync_unconfigured", handler)
    monkeypatch.setattr(worker, "build_driver", build_driver)

    async def mark_started(_db, _job_id, _token):
        return True

    async def mark_success(_db, _job, _result, started_at=None):
        return True

    monkeypatch.setattr(
        worker.job_repo, "mark_handler_started", mark_started)
    monkeypatch.setattr(worker.job_repo, "mark_success", mark_success)


async def test_sampler_trafik_tidak_membangun_driver(monkeypatch):
    seen = {}

    async def handler(_db, _job, _olt, driver):
        seen["driver"] = driver
        return {"sampled": 1}

    def build_driver(_olt):
        raise ValidationAppError(
            "Password CLI OLT could not be decrypted")

    _patch_execute(monkeypatch, handler, build_driver)
    await worker._execute(
        SimpleNamespace(), _job("sample_onu_traffic"),
        SimpleNamespace(), claim_token=None)
    assert seen["driver"] is None


async def test_job_cli_tetap_membangun_driver(monkeypatch):
    seen = {}
    sentinel = object()

    async def handler(_db, _job, _olt, driver):
        seen["driver"] = driver
        return {}

    _patch_execute(monkeypatch, handler, lambda _olt: sentinel)
    await worker._execute(
        SimpleNamespace(), _job("sync_unconfigured"),
        SimpleNamespace(), claim_token=None)
    assert seen["driver"] is sentinel


def test_sampler_masuk_kelas_tanpa_driver():
    assert "sample_onu_traffic" in worker.NO_DRIVER_JOBS
    assert worker.ACS_JOBS <= worker.NO_DRIVER_JOBS
    assert "sync_unconfigured" not in worker.NO_DRIVER_JOBS
