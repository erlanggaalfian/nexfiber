"""Putaran 92 (C job/worker + D integrasi device).

C1: tahap metrik rantai onboarding only boleh terikat on job
metrik berpayload penuh. Bentuk lama mengadopsi job metrik ringan
yang sedang aktif; penjaga satu kali full_retried menutup adopsi
pertama, tetapi antre ulang sesudahnya bisa kembali mengadopsi job
ringan lain yang baru diantre scheduler on celah tick yang sama,
lalu tahap "Inventaris" ditandai success padahal inventaris CLI
tidak pernah dibaca. Indeks unik parsial melarang job metrik kedua
selagi job ringan aktif, jadi tahap menunggu job ringan selesai
lalu mengantre job penuhnya sendiri.

D1: penantian registrasi after push TR-069 mencari device ACS
tanpa meneruskan username PPPoE ONU, sehingga penjaga
pppoe_conflicts on cadangan Management IP is not pernah berlaku di
jalur ini: device basi pelanggan lain yang masih memegang IP
manajemen sewa yang sama bisa terikat ke ONU ini, tersimpan sebagai
genieacs_device_id, dan membuka akses WAN FiberHome on device
yang salah. Jalur resolusi lain (_verified_device) sudah
meneruskan username itu; jalur push kini sama.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.exceptions import ConflictError
from app.drivers.types import DriverResult
from app.services import job_service, olt_onboarding, tr069_service


def _metrics_stage() -> dict:
    return {"key": "olt_metrics", "label": "Inventory, optics & health",
            "job_type": "sync_olt_metrics", "status": "pending",
            "job_id": None, "started_at": None, "finished_at": None,
            "error": None, "count": None}


class _Db:
    """Sesi palsu: get(Job, id) membaca peta job uji."""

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


def _job(payload) -> SimpleNamespace:
    return SimpleNamespace(id=55, payload=payload, status="running",
                           result=None, error_message=None, finished_at=None)


# --- C1: tahap metrik hanya terikat job penuh -------------------------------

async def test_tahap_metrik_menunggu_job_ringan_aktif(monkeypatch):
    """Job metrik ringan aktif not pemenuh tahap inventaris:
    tahap tetap pending tanpa job, dan is not mengantre job kedua
    yang pasti is rejected indeks unik parsial."""
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=55))
    enqueue = AsyncMock()
    monkeypatch.setattr(job_service, "enqueue", enqueue)
    stage = _metrics_stage()
    bound = await olt_onboarding._enqueue_stage(
        _Db({55: _job({})}), 7, stage, None)
    assert bound is False
    assert stage["job_id"] is None
    assert stage["status"] == "pending"
    enqueue.assert_not_awaited()


async def test_tahap_metrik_mengadopsi_job_penuh_aktif(monkeypatch):
    """Kontrol sehat: job metrik aktif berpayload penuh memang
    membaca inventaris, jadi adopsi tetap sah."""
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=55))
    stage = _metrics_stage()
    bound = await olt_onboarding._enqueue_stage(
        _Db({55: _job({"full": True})}), 7, stage, None)
    assert bound is True
    assert stage["job_id"] == 55
    assert stage["status"] == "running"


async def test_tahap_metrik_antre_penuh_sesudah_job_ringan_selesai(monkeypatch):
    """Sesudah job ringan is not lagi aktif, tahap mengantre job
    barunya sendiri berpayload penuh."""
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=None))
    enqueue = AsyncMock(return_value=SimpleNamespace(id=77))
    monkeypatch.setattr(job_service, "enqueue", enqueue)
    stage = _metrics_stage()
    bound = await olt_onboarding._enqueue_stage(_Db(), 7, stage, None)
    assert bound is True
    assert stage["job_id"] == 77
    assert stage["status"] == "running"
    assert enqueue.await_args.kwargs["payload"] == {"full": True}


async def test_tahap_metrik_konflik_job_ringan_menunggu(monkeypatch):
    """Balapan scheduler: job ringan muncul di antara cek dan
    enqueue sehingga enqueue konflik. Tahap menunggu job ringan
    itu, not mengadopsinya sebagai pemenuh inventaris."""
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(side_effect=[None, 55]))
    monkeypatch.setattr(job_service, "enqueue",
                        AsyncMock(side_effect=ConflictError("job aktif")))
    stage = _metrics_stage()
    bound = await olt_onboarding._enqueue_stage(
        _Db({55: _job({})}), 7, stage, None)
    assert bound is False
    assert stage["job_id"] is None
    assert stage["status"] == "pending"


async def test_tahap_metrik_konflik_job_penuh_mengadopsi(monkeypatch):
    """Balapan yang sama tetapi job aktifnya penuh: adopsi sah."""
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(side_effect=[None, 55]))
    monkeypatch.setattr(job_service, "enqueue",
                        AsyncMock(side_effect=ConflictError("job aktif")))
    stage = _metrics_stage()
    bound = await olt_onboarding._enqueue_stage(
        _Db({55: _job({"full": True})}), 7, stage, None)
    assert bound is True
    assert stage["job_id"] == 55
    assert stage["status"] == "running"


async def test_tahap_lain_tetap_mengadopsi_job_aktif(monkeypatch):
    """Tahap non-metrik is not berubah: job sejenis aktif tetap
    diadopsi apa adanya."""
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=42))
    stage = {"key": "test_connection", "label": "Connection check",
             "job_type": "test_connection", "status": "pending",
             "job_id": None, "started_at": None, "finished_at": None,
             "error": None, "count": None}
    bound = await olt_onboarding._enqueue_stage(_Db(), 7, stage, None)
    assert bound is True
    assert stage["job_id"] == 42
    assert stage["status"] == "running"


async def test_advance_menunggu_tidak_kehilangan_tahap_sukses(monkeypatch):
    """Satu pemajuan yang menandai tahap sebelumnya success lalu
    menunggu job ringan di tahap metrik tetap melaporkan perubahan
    (supaya record tersimpan), dan pemajuan berikutnya tanpa
    perubahan baru menjawab False supaya tick is not berputar."""
    from datetime import UTC, datetime

    record = olt_onboarding._blank(datetime.now(UTC), "uji", None)
    record["state"] = "running"
    record["stages"][0]["status"] = "running"
    record["stages"][0]["job_id"] = 7
    done = SimpleNamespace(status="success", result={}, error_message=None,
                           finished_at=datetime.now(UTC))
    db = _Db({7: done, 55: _job({})})
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=55))

    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is True
    assert record["stages"][0]["status"] == "success"
    metrics = record["stages"][1]
    assert metrics["status"] == "pending"
    assert metrics["job_id"] is None
    assert record["state"] == "running"

    changed = await olt_onboarding._advance_one(db, 7, record)
    assert changed is False
    assert metrics["status"] == "pending"
    assert metrics["job_id"] is None


async def test_advance_mengantre_penuh_begitu_job_ringan_hilang(monkeypatch):
    """Begitu is not ada lagi job metrik aktif, pemajuan berikutnya
    mengantre job penuh dan mengikat tahap padanya: celah adopsi
    ringan kedua tertutup."""
    from datetime import UTC, datetime

    record = olt_onboarding._blank(datetime.now(UTC), "uji", None)
    record["state"] = "running"
    record["stages"][0]["status"] = "success"
    record["stages"][1]["full_retried"] = True
    monkeypatch.setattr(olt_onboarding, "_existing_job_id",
                        AsyncMock(return_value=None))
    enqueue = AsyncMock(return_value=SimpleNamespace(id=88))
    monkeypatch.setattr(job_service, "enqueue", enqueue)

    changed = await olt_onboarding._advance_one(_Db(), 7, record)
    assert changed is True
    metrics = record["stages"][1]
    assert metrics["job_id"] == 88
    assert metrics["status"] == "running"
    assert enqueue.await_args.kwargs["payload"] == {"full": True}


# --- D1: penantian registrasi push memakai penjaga PPPoE --------------------

async def test_await_registration_meneruskan_pppoe_username():
    client = SimpleNamespace(find_device_id=AsyncMock(return_value="DEV-1"))
    device_id = await tr069_service._await_registration(
        client, "HWTC1", "10.0.0.1", pppoe_username="pelanggan@isp")
    assert device_id == "DEV-1"
    assert client.find_device_id.await_args.kwargs["pppoe_username"] == \
        "pelanggan@isp"


async def test_push_tr069_mencari_device_dengan_pppoe_username(monkeypatch):
    """Jalur push utuh: pencarian device after CLI menerima nama
    pengguna PPPoE ONU, jadi device basi ber-Management IP sama
    milik pelanggan lain is rejected penjaga konflik, not terikat
    dan dibuka akses WAN-nya."""
    onu = SimpleNamespace(
        id=1, olt_id=9, onu_index=1, vlan_id=None, serial_number="ZTEG12345678",
        pppoe_username="pelanggan@isp", config_method="omci",
        tr069_profile_id=None, genieacs_device_id=None)
    pon = SimpleNamespace(slot=1, port=1)
    profile = SimpleNamespace(
        id=5, is_active=True, password_enc=None, vlan_mode="management",
        mgmt_vlan=100, acs_url="http://acs", username="u", name="P",
        mgmt_priority=2)
    job = SimpleNamespace(id=3, created_by=None, payload={"profile_id": 5})

    class _PushDb:
        async def get(self, _model, _id):
            return profile

        async def scalar(self, _stmt):
            # Cek pemegang aktif device (putaran 274) membaca
            # onus.genieacs_device_id: device bebas. Bacaan
            # lain adalah profil terkunci FOR SHARE (106).
            if "genieacs_device_id" in str(_stmt):
                return None
            return profile

        async def commit(self):
            return None

    client = SimpleNamespace(
        find_device_id=AsyncMock(return_value="DEV-1"),
        refresh=AsyncMock(),
        get_device=AsyncMock(return_value={}),
    )
    driver = SimpleNamespace(set_tr069_profile=AsyncMock(return_value=DriverResult(
        success=True, raw_command="acs", raw_output="ok")))
    monkeypatch.setattr(tr069_service, "_load_onu_pon",
                        AsyncMock(return_value=(onu, pon)))
    monkeypatch.setattr(tr069_service, "_resolve_mgmt_vlan",
                        AsyncMock(return_value=100))
    # Gerbang jalur inform putaran 169: Management IP VLAN 100
    # terpasang, jadi push lolos ke CLI seperti sebelumnya.
    monkeypatch.setattr(tr069_service, "_installed_mgmt_vlan",
                        AsyncMock(return_value=100))
    monkeypatch.setattr(tr069_service, "_client",
                        AsyncMock(return_value=client))
    monkeypatch.setattr(tr069_service, "_onu_mgmt_ip",
                        AsyncMock(return_value="10.0.0.1"))
    monkeypatch.setattr(tr069_service, "log_activity", AsyncMock())

    out = await tr069_service.run_tr069_push(_PushDb(), job, driver)
    assert client.find_device_id.await_args.kwargs["pppoe_username"] == \
        "pelanggan@isp"
    assert onu.genieacs_device_id == "DEV-1"
    assert onu.config_method == "tr069"
    assert "registered in GenieACS" in out["message"]
