"""Putaran 119 area C (job/worker) + D (integrasi device).

Fokus pengunci:
- C119-1: pembatalan shutdown/batas keras yang berubah bentuk
  menjadi PendingRollbackError di tengah flush handler tidak
  lagi tercatat sebagai kegagalan internal job: _run
  mengembalikannya menjadi CancelledError (wait_for lalu
  menjawab JobTimeoutError, run_job menjawab requeue shutdown),
  dan finally _execute_with_heartbeat memakai job_id polos
  yang ditangkap saat sesi sehat. Bukti live: journal worker
  2026-12-06 08:53 job 136055 (sync_onu_optical) ter-cancel
  saat restart deploy tetapi tercatat gagal "kesalahan
  internal" karena _stop_heartbeat membaca job.id kedaluwarsa.
- D119-1: health probe GenieACS menuntut jawaban khas layanan
  (CWMP 405, NBI header GenieACS-Version dan not 5xx, FS
  404), not kode HTTP apa pun. Jawaban khas terverifikasi
  live di server 2026-12-07 (GenieACS 1.2.13).
- D119-2: tulis balik mgmt-ip inactive mengosongkan
  genieacs_device_id (sisa D1 putaran 106), supaya push
  berikutnya membaca pendaftaran pertama dan membuka akses
  WAN bawaan FiberHome. Sejak item 12 antrean test ONU
  (putaran 392) tr069_profile_id dipertahankan sebagai niat
  operator, bukan ikut dihapus seperti lepas profil.
"""

import asyncio
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy.exc import PendingRollbackError

from app.core.exceptions import JobTimeoutError
from app.services import genieacs_service as acs
from app.services import onu_action_service as oas
from app.worker import main as worker_main


# ------------------------------------------------------------ C119-1

def _job_stub(**kw):
    base = {"id": 119, "job_type": "sync_onu_optical"}
    base.update(kw)
    return SimpleNamespace(**base)


async def test_batal_di_tengah_flush_menjadi_timeout_jujur(monkeypatch):
    """Handler yang di-cancel lalu melempar PendingRollbackError
    (sesi menolak query after flush ter-cancel) must be dibaca
    batas keras sebagai JobTimeoutError, not galat sesi."""

    async def fake_execute(_db, _job, _olt, _token=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise PendingRollbackError(
                "This Session's transaction has been rolled back")

    monkeypatch.setattr(worker_main, "_execute", fake_execute)
    monkeypatch.setattr(worker_main, "JOB_TIMEOUT_S", 0.05)
    with pytest.raises(JobTimeoutError):
        await worker_main._execute_with_heartbeat(
            None, _job_stub(), None, None, heartbeat=False)


async def test_batal_luar_tetap_cancelled_bukan_galat_sesi(monkeypatch):
    """Shutdown membatalkan task dari luar: handler mengubah
    CancelledError menjadi PendingRollbackError, pemanggil
    tetap menerima CancelledError (jalur requeue shutdown)."""

    async def fake_execute(_db, _job, _olt, _token=None):
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            raise PendingRollbackError(
                "This Session's transaction has been rolled back")

    monkeypatch.setattr(worker_main, "_execute", fake_execute)
    task = asyncio.create_task(worker_main._execute_with_heartbeat(
        None, _job_stub(), None, None, heartbeat=False))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_galat_handler_biasa_tidak_berubah_bentuk(monkeypatch):
    """Tanpa pembatalan berjalan, PendingRollbackError handler
    adalah kegagalan handler sungguhan dan diteruskan apa
    adanya (penjaga cancelling is not menelan galat biasa)."""

    async def fake_execute(_db, _job, _olt, _token=None):
        raise PendingRollbackError("flush gagal tanpa pembatalan")

    monkeypatch.setattr(worker_main, "_execute", fake_execute)
    with pytest.raises(PendingRollbackError):
        await worker_main._execute_with_heartbeat(
            None, _job_stub(), None, None, heartbeat=False)


async def test_finally_heartbeat_memakai_id_polos(monkeypatch):
    """job.id yang meledak after handler berjalan (sesi
    flush-gagal) is not boleh menggantikan hasil job di finally
    _execute_with_heartbeat."""

    class _JobMeledak:
        job_type = "sync_onu_optical"

        def __init__(self):
            self._meledak = False

        @property
        def id(self):
            if self._meledak:
                raise PendingRollbackError("atribut kedaluwarsa")
            return 119

    job = _JobMeledak()

    async def fake_heartbeat(_job_id, stop, _token=None):
        await stop.wait()

    async def fake_execute(_db, _job, _olt, _token=None):
        job._meledak = True

    monkeypatch.setattr(worker_main, "_heartbeat_loop", fake_heartbeat)
    monkeypatch.setattr(worker_main, "_execute", fake_execute)
    # Pin keadaan akhir (putaran 334 F): handler benar-benar
    # berjalan sampai meledakkan id dan hasilnya tidak diganti
    # galat finally.
    result = await asyncio.wait_for(
        worker_main._execute_with_heartbeat(None, job, None, None),
        timeout=2)
    assert result is None
    assert job._meledak is True


# ------------------------------------------------------------ D119-1

def _acs_client(handler):
    return acs.GenieAcsClient(
        "http://nbi.test", transport=httpx.MockTransport(handler))


def _khas_genieacs(req):
    if req.method == "GET":
        return httpx.Response(200, json=[])
    if req.url.port == 7547:
        return httpx.Response(405, headers={"Allow": "POST"})
    if req.url.port == 7567:
        return httpx.Response(404)
    return httpx.Response(404, headers={"GenieACS-Version": "1.2.13"})


async def test_health_jawaban_khas_genieacs_running():
    out = await _acs_client(_khas_genieacs).health()
    assert out["services"]["cwmp"]["status"] == "running"
    assert out["services"]["nbi"]["status"] == "running"
    assert out["services"]["fs"]["status"] == "running"
    assert out["nbi_ok"] is True


async def test_health_layanan_asing_di_port_cwmp_fs_down():
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=[])
        if req.url.port in (7547, 7567):
            # Server web asing menjawab 200 di port CWMP/FS.
            return httpx.Response(200, text="<html>halo</html>")
        return httpx.Response(404, headers={"GenieACS-Version": "1.2.13"})

    out = await _acs_client(handler).health()
    assert out["services"]["cwmp"]["status"] == "down"
    assert out["services"]["cwmp"]["http_code"] == 200
    assert out["services"]["fs"]["status"] == "down"
    assert out["services"]["nbi"]["status"] == "running"


async def test_health_nbi_tanpa_header_versi_down():
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=[])
        if req.url.port == 7547:
            return httpx.Response(405)
        # 404 tanpa GenieACS-Version: layanan lain, bukan NBI.
        return httpx.Response(404)

    out = await _acs_client(handler).health()
    assert out["services"]["nbi"]["status"] == "down"
    assert out["nbi_ok"] is False
    assert out["device_count"] == 0


async def test_health_nbi_5xx_down_walau_berheader():
    def handler(req):
        if req.method == "GET":
            return httpx.Response(200, json=[])
        if req.url.port == 7547:
            return httpx.Response(405)
        if req.url.port == 7567:
            return httpx.Response(404)
        return httpx.Response(
            500, headers={"GenieACS-Version": "1.2.13"})

    out = await _acs_client(handler).health()
    assert out["services"]["nbi"]["status"] == "down"
    assert out["services"]["nbi"]["http_code"] == 500
    assert out["nbi_ok"] is False


# ------------------------------------------------------------ D119-2

def _onu_tr069():
    return SimpleNamespace(
        mgmt_ip_mode="dhcp", ip_address="10.111.199.172",
        service_vlan_ids=[100, 200], config_method="tr069",
        tr069_profile_id=7, genieacs_device_id="dev-119",
        wan_remote_access=True)


def test_mgmt_ip_inactive_mengosongkan_device_id():
    onu = _onu_tr069()
    oas._apply_mgmt_ip_writeback(
        onu, {"mode": "inactive"}, mgmt_numbers={100})
    assert onu.mgmt_ip_mode == "inactive"
    assert onu.ip_address is None
    assert onu.service_vlan_ids == [200]
    assert onu.config_method == "omci"
    # Niat operator dipertahankan (item 12): profil dipasang
    # ulang saat management aktif lagi. Device tetap
    # dikosongkan supaya push itu pendaftaran pertama lagi.
    assert onu.tr069_profile_id == 7
    assert onu.genieacs_device_id is None


def test_mgmt_ip_dhcp_static_tidak_menyentuh_device_id():
    onu = _onu_tr069()
    oas._apply_mgmt_ip_writeback(
        onu, {"mode": "dhcp", "_mgmt_vlan_number": 100,
              "wan_remote": False}, mgmt_numbers=set())
    assert onu.genieacs_device_id == "dev-119"
    assert onu.config_method == "tr069"
    assert onu.service_vlan_ids == [100, 200]

    onu = _onu_tr069()
    oas._apply_mgmt_ip_writeback(
        onu, {"mode": "static", "ip": " 10.111.199.9 ",
              "_mgmt_vlan_number": 300, "wan_remote": True},
        mgmt_numbers=set())
    assert onu.genieacs_device_id == "dev-119"
    assert onu.ip_address == "10.111.199.9"
    assert onu.service_vlan_ids == [100, 200, 300]
    assert onu.wan_remote_access is True


def test_mgmt_ip_inactive_omci_tidak_mengarang_deregistrasi():
    onu = _onu_tr069()
    onu.config_method = "omci"
    onu.tr069_profile_id = None
    onu.genieacs_device_id = None
    oas._apply_mgmt_ip_writeback(
        onu, {"mode": "inactive"}, mgmt_numbers={100})
    assert onu.config_method == "omci"
    assert onu.genieacs_device_id is None
    assert onu.service_vlan_ids == [200]
