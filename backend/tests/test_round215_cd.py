"""Putaran 215 backend (rotasi C job/worker + D integrasi device).

C215-1: run_after pending masa depan jauh (suntingan manual, baris
        warisan, jam proses yang sempat melompat) is not pernah
        diklaim, is not pernah diValue _defer_expired, dan tidak
        terhitung macet: job berkala yang tertimpa baris seperti
        itu berhenti selamanya karena indeks anti-tumpuk
        menganggapnya masih pending. Sapuan klaim menarik
        run_after melewati plafon sah (1 hari, plafon jepitan
        requeue_unpenalized) kembali ke now.
C215-2: bukti sesi baca live proses API only terlihat worker
        selagi kuncinya terpegang (pg_locks). Sesi baca yang
        berakhir di tengah jendela klaim job peValue bisa menjadi
        penyebab penolakan sesinya, tetapi on saat penilaian
        buktinya sudah hilang dan probe job-selesai is not mencakup
        sesi API: penolakan dihitung kegagalan sungguhan. Cap
        berakhir per device di settings menutup jendela itu.
C215-3: penutupan sesi eksekusi run_job berjalan di luar tenggat
        fase dan batas keras handler tanpa batas apa pun: close
        koneksi yang stall menahan slot worker after jobnya
        terminal. Penutupan sesi, penutupan koneksi kunci
        advisory, dan invalidate kini berbatas.
D215-1: validate_cli_text (name/description ONU, deskripsi VLAN)
        menerima tanda kutip ganda yang is rejected validator token
        CLI dan SSID/WPA sejak putaran 104 D4: kutip membuka
        string terkuotasi di parser device sehingga teks
        installed berbeda dari Value tercatat.
D215-2: derive TR-069 is not pernah mengosongkan wan_ip_address /
        ip_address: koneksi yang terbukti terputus (atau bridging
        terbukti) tanpa IP terbaca membiarkan IP lama tampil
        sebagai tautan ke alamat yang bisa sudah milik pelanggan
        lain. Bukti device (status akhir terputus, bridging)
        kini mengosongkannya; pohon sebagian tetap tidak
        mengarang ketiadaan.
"""

import asyncio
import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects import postgresql

from app.core import db as db_module
from app.core.db import SessionLocal, engine
from app.drivers import zte_onu_actions as za
from app.drivers.errors import CommandValidationError
from app.models.job import Job
from app.models.olt import Olt
from app.models.user import User
from app.repositories import job_repo
from app.services import tr069_service
from app.worker import main as worker


def _compiled(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True}))


# --- C215-1: run_after masa depan jauh ditarik ke now ---------------

@pytest.mark.asyncio
async def test_clamp_run_after_hanya_melewati_plafon():
    captured = {}

    class _Result:
        rowcount = 3

    class _Db:
        async def execute(self, stmt):
            captured["sql"] = _compiled(stmt)
            return _Result()

    now = datetime(2026, 12, 9, 6, 0, tzinfo=UTC)
    count = await job_repo.clamp_far_future_run_after(_Db(), now)
    assert count == 3
    sql = captured["sql"]
    assert "UPDATE jobs" in sql
    assert "jobs.status = 'pending'" in sql
    # Ambang persis plafon sah: run_after di dalam 1 hari
    # (backoff/penundaan sah) tidak disentuh.
    assert "2026-12-10 06:00:00" in sql
    assert job_repo.MAX_RUN_AFTER_AHEAD == timedelta(days=1)


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


@pytest.mark.asyncio
async def test_klaim_menarik_run_after_masa_depan_jauh_db():
    await _require_db()
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    user_id = None
    olt_ids: list[int] = []
    job_ids: list[int] = []
    deferred: list[tuple[int, datetime]] = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r215_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            user_id = user.id
            base_port = 20000 + (int(tag[:4], 16) % 20000)
            olt = Olt(
                name=f"r215{tag}", host="192.0.2.215", vendor="zte",
                model="C320", cli_username="x", cli_password_enc=b"x",
                snmp_community_enc=b"x", owner_id=user_id,
                pon_port_count=16, cli_port=base_port, snmp_port=None,
                is_active=True)
            db.add(olt)
            await db.flush()
            olt_ids = [olt.id]
            job = Job(
                job_type="sync_unconfigured", status="pending",
                olt_id=olt.id, payload={}, attempts=0, max_attempts=3,
                run_after=now + timedelta(days=30))
            db.add(job)
            await db.commit()
            job_ids = [job.id]
            job_id = job.id

        # Isolasi klaim global (pola r143): tunda job asing siap
        # klaim ke dalam plafon (12 jam) supaya sapuan tidak
        # menariknya dan klaim tidak memilihnya.
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(Job.id, Job.run_after).where(
                    Job.status == "pending",
                    Job.run_after <= now,
                    Job.id.notin_(job_ids)))).all()
            deferred = [(r.id, r.run_after) for r in rows]
            if deferred:
                await db.execute(
                    update(Job)
                    .where(Job.id.in_([d[0] for d in deferred]))
                    .values(run_after=now + timedelta(hours=12)))
                await db.commit()

        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "r215-test")
            await db.commit()
            assert claimed is not None
            assert claimed.id == job_id
            assert claimed.status == "running"
            assert claimed.run_after <= datetime.now(UTC)
    finally:
        async with SessionLocal() as db:
            for jid, run_after in deferred:
                await db.execute(
                    update(Job).where(Job.id == jid)
                    .values(run_after=run_after))
            if job_ids:
                await db.execute(
                    delete(Job).where(Job.id.in_(job_ids)))
            if olt_ids:
                await db.execute(
                    delete(Olt).where(Olt.id.in_(olt_ids)))
            if user_id:
                await db.execute(
                    delete(User).where(User.id == user_id))
            await db.commit()


# --- C215-2: cap berakhir sesi baca live ----------------------------

class _ScalarDb:
    def __init__(self, value):
        self._value = value
        self.params = None

    async def scalar(self, _stmt, params=None):
        self.params = params
        return self._value


@pytest.mark.asyncio
async def test_cap_sesi_baca_berakhir_dalam_jendela():
    since = datetime.now(UTC) - timedelta(minutes=5)
    db = _ScalarDb({"ended_epoch": time.time() - 60})
    assert await db_module.cli_read_ended_since(db, "dkey-215", since) is True
    assert db.params["k"].startswith("cli_read_ended:")
    assert len(db.params["k"]) <= 100


@pytest.mark.asyncio
async def test_cap_sesi_baca_di_luar_jendela_dan_rusak():
    since = datetime.now(UTC) - timedelta(minutes=5)
    # Berakhir sebelum klaim penilai mulai: bukan penyebab.
    assert await db_module.cli_read_ended_since(
        _ScalarDb({"ended_epoch": time.time() - 3600}),
        "dkey-215", since) is False
    # Cap masa depan jauh (korup): bukan bukti.
    assert await db_module.cli_read_ended_since(
        _ScalarDb({"ended_epoch": time.time() + 86400}),
        "dkey-215", since) is False
    # Bentuk rusak/absen: bukan bukti.
    for value in (None, {}, {"ended_epoch": "kemarin"},
                  {"ended_epoch": True}, "teks"):
        assert await db_module.cli_read_ended_since(
            _ScalarDb(value), "dkey-215", since) is False
    assert await db_module.cli_read_ended_since(
        _ScalarDb({"ended_epoch": time.time()}),
        "dkey-215", None) is False


@pytest.mark.asyncio
async def test_cli_read_session_mencatat_cap_saat_berakhir(monkeypatch):
    stamped = []

    class _Conn:
        async def exec_driver_sql(self, _sql):
            return None

        async def close(self):
            return None

    class _Engine:
        async def connect(self):
            return _Conn()

    async def _stamp(dkey):
        stamped.append(dkey)

    monkeypatch.setattr(db_module, "engine", _Engine())
    monkeypatch.setattr(db_module, "_stamp_cli_read_ended", _stamp)
    async with db_module.cli_read_session("dkey-215"):
        pass
    assert stamped == ["dkey-215"]


@pytest.mark.asyncio
async def test_probe_penolakan_memakai_cap_sesi_baca(monkeypatch):
    async def _false(*_a, **_kw):
        return False

    async def _true(*_a, **_kw):
        return True

    monkeypatch.setattr(worker, "_active_cli_sessions", lambda _d: 0)
    monkeypatch.setattr(job_repo, "exists_other_running_job", _false)
    monkeypatch.setattr(worker, "olt_write_lock_held", _false)
    monkeypatch.setattr(worker, "cli_read_lock_held", _false)
    monkeypatch.setattr(job_repo, "exists_cli_job_finished_since", _false)
    monkeypatch.setattr(job_repo, "zombie_cli_session_active", _false)
    monkeypatch.setattr(worker, "cli_read_ended_since", _true)
    assert await worker._other_cli_activity(
        object(), 1, 99, "dkey-215",
        since=datetime.now(UTC)) is True
    monkeypatch.setattr(worker, "cli_read_ended_since", _false)
    assert await worker._other_cli_activity(
        object(), 1, 99, "dkey-215",
        since=datetime.now(UTC)) is False


# --- C215-3: penutupan sesi/koneksi berbatas ------------------------

@pytest.mark.asyncio
async def test_penutupan_sesi_job_berbatas(monkeypatch):
    monkeypatch.setattr(worker, "SESSION_CLOSE_TIMEOUT_S", 0.05)

    class _HangingDb:
        async def close(self):
            await asyncio.sleep(30)

    started = time.monotonic()
    await worker._close_session_bounded(_HangingDb(), 215)
    assert time.monotonic() - started < 2.0


@pytest.mark.asyncio
async def test_penutupan_sesi_job_galat_ditelan(monkeypatch):
    class _BrokenDb:
        async def close(self):
            raise RuntimeError("koneksi putus")

    # Galat tutup tidak menimpa hasil job: fungsi kembali normal.
    await worker._close_session_bounded(_BrokenDb(), 215)


@pytest.mark.asyncio
async def test_kunci_advisory_penutupan_koneksi_berbatas(monkeypatch):
    monkeypatch.setattr(db_module, "ADVISORY_SQL_TIMEOUT_S", 0.05)
    closed = []

    class _Conn:
        async def scalar(self, *_a, **_kw):
            return True

        async def exec_driver_sql(self, _sql):
            return None

        async def close(self):
            closed.append(True)
            await asyncio.sleep(30)

        async def invalidate(self):
            closed.append("invalidate")

    class _Engine:
        async def connect(self):
            return _Conn()

    monkeypatch.setattr(db_module, "engine", _Engine())
    started = time.monotonic()
    async with db_module.olt_cli_lock("dkey-215") as got:
        assert got is True
    assert time.monotonic() - started < 2.0
    assert closed == [True, "invalidate"]


# --- D215-1: tanda kutip teks CLI bebas -----------------------------

def test_teks_cli_bebas_menolak_kutip_ganda():
    with pytest.raises(CommandValidationError):
        za.validate_cli_text('Pelanggan "Satu"', "ONU Name")
    with pytest.raises(CommandValidationError):
        za.validate_cli_text('deskripsi "VLAN 100"', "VLAN description")


def test_teks_cli_bebas_menerima_kutip_tunggal_dan_spasi():
    assert za.validate_cli_text("Ma'ruf Ahmad", "ONU Name") == "Ma'ruf Ahmad"
    assert za.validate_cli_text("Pelanggan Satu", "ONU Name") == "Pelanggan Satu"


def test_authorize_nama_berkutip_ditolak_builder():
    from app.drivers.zte_c320 import build_authorize_apply_commands
    from app.drivers.types import AuthorizeRequest

    req = AuthorizeRequest(
        slot=1, port=1, onu_id=1, onu_type="ALL-ONT", auth_type="sn",
        serial_number="HWTC21500001", name='Pelanggan "Satu"')
    with pytest.raises(CommandValidationError):
        build_authorize_apply_commands(req)


# --- D215-2: IP basi derive TR-069 dikosongkan ----------------------

def _v(value):
    return {"_value": value}


def _device(ppp_status="Connected", ppp_ip="172.29.1.10",
            ppp_type="IP_Routed", mgmt_status="Connected",
            mgmt_ip="10.111.1.10"):
    return {
        "_id": "000AC2-TEST-215",
        "InternetGatewayDevice": {
            "ManagementServer": {
                "ConnectionRequestURL": _v("http://10.111.1.10:7547/"),
            },
            "WANDevice": {"1": {"WANConnectionDevice": {
                "1": {"WANIPConnection": {"1": {
                    "Name": _v("1_TR069_R_VID_100"),
                    "Enable": _v(True),
                    "ConnectionStatus": _v(mgmt_status),
                    "ConnectionType": _v("IP_Routed"),
                    "AddressingType": _v("DHCP"),
                    "ExternalIPAddress": _v(mgmt_ip),
                    "VLANID": _v(100),
                }}},
                "2": {"WANPPPConnection": {"1": {
                    "Name": _v("2_INTERNET_R_VID_15"),
                    "Enable": _v(True),
                    "ConnectionStatus": _v(ppp_status),
                    "ConnectionType": _v(ppp_type),
                    "ExternalIPAddress": _v(ppp_ip),
                    "Username": _v("pel215@example.net"),
                    "VLANID": _v(15),
                }}},
            }}},
        },
    }


def _onu():
    return SimpleNamespace(
        onu_mode="routing", wan_mode="pppoe",
        pppoe_username="pel215@example.net",
        pppoe_password_enc="cipher", wan_ip_address="172.29.1.10",
        wan_vlan=15, ip_address="10.111.1.10", mgmt_ip_mode="dhcp")


def test_derive_ppp_terputus_mengosongkan_ip_wan():
    # Semantik baru perintah pemilik 2026-12-14: IP terakhir
    # diketahui gabungan CLI/ACS tetap tampil berpenanda basi,
    # tidak dikosongkan oleh ketiadaan di satu sumber.
    derived = tr069_service._derive_from_device(
        _device(ppp_status="Disconnected", ppp_ip="0.0.0.0"))
    onu = _onu()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == "172.29.1.10"
    # Mode PPPoE tetap terbaca: kredensial tidak ikut dibersihkan.
    assert onu.pppoe_username == "pel215@example.net"


def test_derive_ppp_status_absen_ip_lama_bertahan():
    derived = tr069_service._derive_from_device(
        _device(ppp_status=None, ppp_ip=None))
    assert derived.get("_wan_ip_proven_absent") is not True
    onu = _onu()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == "172.29.1.10"


def test_derive_ppp_transisi_ip_lama_bertahan():
    derived = tr069_service._derive_from_device(
        _device(ppp_status="Connecting", ppp_ip="0.0.0.0"))
    assert derived.get("_wan_ip_proven_absent") is not True
    onu = _onu()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == "172.29.1.10"


def test_derive_bridging_mengosongkan_ip_wan():
    derived = tr069_service._derive_from_device(
        _device(ppp_type="PPPoE_Bridged", ppp_ip="172.29.1.10"))
    assert derived["wan_mode"] == "bridging"
    assert derived["_wan_ip_stale"] is True
    onu = _onu()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.wan_ip_address == "172.29.1.10"


def test_derive_mgmt_terputus_mengosongkan_ip_manajemen():
    derived = tr069_service._derive_from_device(
        _device(mgmt_status="Disconnected", mgmt_ip="0.0.0.0"))
    assert derived["_mgmt_ip_proven_absent"] is True
    onu = _onu()
    tr069_service.apply_derived_wan(onu, derived)
    assert onu.ip_address == "10.111.1.10"
    # IP WAN yang sehat tidak ikut dikosongkan.
    assert onu.wan_ip_address == "172.29.1.10"


def test_derive_mgmt_tanpa_koneksi_cadangan_url_tetap_jalan():
    device = _device()
    del device["InternetGatewayDevice"]["WANDevice"]["1"][
        "WANConnectionDevice"]["1"]
    derived = tr069_service._derive_from_device(device)
    assert derived["ip_address"] == "10.111.1.10"
    assert "_mgmt_ip_proven_absent" not in derived
