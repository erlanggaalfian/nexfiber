"""Tes putaran 320 (rotasi C job/worker + D integrasi perangkat +
permukaan A tertunda 319).

C320-1: requeue shutdown job tulis yang handlernya sudah mulai
sebelumnya jeda nol tanpa bukti zombie, membuka sesi config
kedua selagi thread transport eksekusi pertama mungkin masih
mengirim. Kini lantai TIMEOUT_THREAD_WINDOW + error_code
WorkerDied + cap zombie, cermin stale-release.

C320-2: wait_for scheduler menelan TimeoutError badan sebagai
tenggat tercapai; kini pola _run_bounded membedakannya.

D320-1: varbind SNMP numerik/bool menjadi teks karangan lewat
str(); kini tidak terbaca (None).
D320-2: ketiga perintah SNMP %Error mengembalikan konfigurasi
kosong sukses palsu; kini galat CLI terakhir dilempar.
D320-3: _discover_uplinks menerima daftar kartu parsial; kini
baris kartu tak ter-resolve menggagalkan penemuan.
D320-4: cli_protocol asing jatuh ke Telnet (password plaintext);
kini NotSupportedError sebelum sesi dibuka.

A320-1: recheck terkunci preset tidak menilai keanggotaan
OLT/scope; preset terdampar lolos balapan pindah profil.
A320-2: baca live Interfaces menjawab+menulis sesudah akses
dicabut di tengah CLI; kini scope dinilai ulang sesudah CLI.
A320-3: verify/hash argon2 sinkron memblokir event loop; kini
di thread terpisah berbatas.
A320-4: inversi urutan kunci ganti nama profil vs PATCH preset
= deadlock 409 semu; kini urutan global profil -> preset.
A320-5: pon_change_zone membaca zone tanpa kunci; balapan
hapus zone menabrak FK 409 generik. Kini FOR SHARE.
A320-6: tukar default VoIP antar-scope bersamaan = deadlock;
kini kunci advisory tunggal sebelum kunci baris.
"""

import asyncio
import logging
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError,
    DriverError,
    NotFoundError,
    NotSupportedError,
    UnauthorizedError,
    ValidationAppError,
)
from app.drivers import zte_c320 as zc
from app.drivers.zte_c320 import ZteC320Driver, _snmp_text, encode_pon_ifindex
from app.models.activity_log import ActivityLog
from app.models.network_masters import VoipProfile
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.zone import Zone
from app.repositories import job_repo, olt_repo
from app.schemas.master_data import OnuPresetCreate, OnuPresetPatch
from app.schemas.network_masters import VoipProfileIn, VoipProfilePatch
from app.schemas.olt import PonZoneChange
from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.services import (
    auth_service,
    master_data_service,
    network_master_service,
    olt_service,
    speed_profile_service,
)
from app.worker import main as worker
from app.worker import schedules


async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres tidak terjangkau")


def _tag():
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t320{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, seed):
    return Olt(name=f"t320{suffix}_{tag}", host="192.0.2.64",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id,
               cli_port=29000 + (seed + sum(map(ord, suffix)) * 977) % 6000,
               pon_port_count=2, max_onu_per_port=128)


async def _cleanup(user_ids=(), olt_ids=(), type_ids=(), zone_ids=()):
    async with SessionLocal() as db:
        if olt_ids:
            await db.execute(delete(VoipProfile).where(
                VoipProfile.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Onu).where(
                Onu.olt_id.in_(list(olt_ids))))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(list(olt_ids))))
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.olt_id.in_(list(olt_ids))))
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id.in_(list(olt_ids))))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id.in_(list(olt_ids))))
            await db.execute(delete(Olt).where(
                Olt.id.in_(list(olt_ids))))
        if zone_ids:
            await db.execute(delete(Zone).where(
                Zone.id.in_(list(zone_ids))))
        if user_ids:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.owner_id.in_(list(user_ids))))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_(list(user_ids))))
            await db.execute(delete(OltAccess).where(
                OltAccess.user_id.in_(list(user_ids))))
            await db.execute(delete(User).where(
                User.id.in_(list(user_ids))))
        if type_ids:
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(list(type_ids))))
        await db.commit()


def _driver(protocol="ssh"):
    return ZteC320Driver(
        host="192.0.2.1", cli_username="u", cli_password="p",
        cli_protocol=protocol, cli_port=22, snmp_community="c",
        snmp_port=161)


# ---------------------------------------------------------------- D320-1

def test_d320_1_snmp_text_numerik_bukan_teks():
    from pysnmp.proto.rfc1902 import (
        Counter64,
        Gauge32,
        Integer32,
        OctetString,
    )

    assert _snmp_text(Integer32(123)) is None
    assert _snmp_text(Integer32(0)) is None
    assert _snmp_text(Gauge32(7)) is None
    assert _snmp_text(Counter64(9)) is None
    assert _snmp_text(True) is None
    assert _snmp_text(None) is None
    assert _snmp_text(OctetString(b"Budi")) == "Budi"
    # Klaim kosong sah tetap "", dibedakan dari tidak terbaca.
    assert _snmp_text(OctetString(b"")) == ""
    assert _snmp_text("teks polos") == "teks polos"


async def test_d320_1_metadata_numerik_tidak_terbaca(monkeypatch):
    from pysnmp.proto.rfc1902 import Integer32, OctetString

    driver = _driver()
    good_ifx = encode_pon_ifindex(6, 1)

    async def fake_bulkwalk(base_oid):
        if base_oid == zc.OID_ONU_NAME:
            return [
                (f"{zc.OID_ONU_NAME}.{good_ifx}.40", Integer32(123)),
                (f"{zc.OID_ONU_NAME}.{good_ifx}.41",
                 OctetString(b"Pelanggan Sah")),
            ]
        if base_oid == zc.OID_ONU_DESCRIPTION:
            return [(f"{zc.OID_ONU_DESCRIPTION}.{good_ifx}.40",
                     Integer32(0))]
        if base_oid == zc.OID_ONU_TYPE:
            return [(f"{zc.OID_ONU_TYPE}.{good_ifx}.40", Integer32(7))]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_onu_metadata()
    by_id = {s.onu_id: s for s in samples}
    # Nama "123"/deskripsi "0"/tipe "7" karangan tidak diadopsi:
    # ketiganya tidak terbaca.
    assert by_id[40].name is None
    assert by_id[40].description is None
    assert by_id[40].onu_type is None
    assert by_id[41].name == "Pelanggan Sah"


async def test_d320_1_katalog_profil_numerik_baris_tidak_sah(monkeypatch):
    from pysnmp.proto.rfc1902 import Integer32, OctetString

    driver = _driver()
    name_oid = "1.3.6.1.4.1.3902.1012.3.28.9.1.1"
    kbps_oid = "1.3.6.1.4.1.3902.1012.3.28.9.1.2"

    async def fake_bulkwalk(base_oid):
        if base_oid == name_oid:
            return [
                (f"{name_oid}.7", Integer32(7)),
                (f"{name_oid}.8", OctetString(b"PAKET20_DN")),
            ]
        return [(f"{kbps_oid}.8", 20000)]

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    names, profiles, invalid = await driver._snmp_profile_catalog(
        name_oid, kbps_oid, "download")
    assert invalid == 1
    assert "7" not in names
    assert names.get("8") == "PAKET20_DN"
    assert [p.name for p in profiles] == ["PAKET20_DN"]


# ---------------------------------------------------------------- D320-2

class _SnmpCfgCli:
    def __init__(self, outputs):
        self.outputs = outputs

    async def send_command(self, command):
        return self.outputs.get(
            command, "%Error 20202: Invalid input detected")


async def test_d320_2_semua_perintah_error_bukan_kosong_sah():
    driver = _driver()
    cli = _SnmpCfgCli({})
    with pytest.raises(DriverError):
        await driver._read_snmp_config(cli)


async def test_d320_2_error_lalu_include_layak_kosong_tetap_sah():
    driver = _driver()
    cli = _SnmpCfgCli({
        "show running-config | include snmp-server community": "",
        "show running-config": "hostname ZXAN\nend\n",
    })
    text_out, read_c, write_c = await driver._read_snmp_config(cli)
    assert (read_c, write_c) == (None, None)
    assert isinstance(text_out, str)


# ---------------------------------------------------------------- D320-3

_CARD_BERSIH = (
    "Rack Shelf Slot CfgType RealType Port HardVer SoftVer Status\n"
    "1 1 0 SCXN SCXN 2 V1.0 V5.10.50 online\n"
    "1 1 19 HUVQ HUVQ 2 V1.0 V2.0 INSERVICE\n")


def _uplink_driver(card_out):
    driver = _driver()

    class FakeCli:
        async def send_command(self, command):
            if command == "show card":
                return card_out
            return "%Error 20202: Invalid input detected at '^' marker."

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    driver._open_cli = lambda: FakeCli()

    async def fake_names():
        return []

    driver._list_uplink_ports = fake_names
    return driver


async def test_d320_3_baris_kartu_rusak_menggagalkan_penemuan():
    card_out = _CARD_BERSIH + "1 1 3 GTGH GTGH 99999 V1.0 V2.0 INSERVICE\n"
    with pytest.raises(DriverError, match="could not resolve"):
        await _uplink_driver(card_out)._discover_uplinks()


async def test_d320_3_kartu_bersih_penemuan_jalan():
    # Kartu bersih: probe port menjawab tidak-ada untuk semua
    # kandidat, penemuan selesai tanpa galat resolusi kartu.
    names, _groups, _found = await _uplink_driver(
        _CARD_BERSIH)._discover_uplinks()
    assert names == []


# ---------------------------------------------------------------- D320-4

def test_d320_4_protokol_asing_bukan_telnet():
    from app.drivers.transport.ssh import SshTransport
    from app.drivers.transport.telnet import TelnetTransport

    assert isinstance(_driver("ssh")._open_cli(), SshTransport)
    assert isinstance(_driver("telnet")._open_cli(), TelnetTransport)
    with pytest.raises(NotSupportedError):
        _driver("ssh2")._open_cli()
    with pytest.raises(NotSupportedError):
        _driver("")._open_cli()


# ---------------------------------------------------------------- C320-1

def _requeue_job(job_type, olt_id=7):
    return SimpleNamespace(
        id=5, status="running", started_at="tok", job_type=job_type,
        olt_id=olt_id, attempts=2, max_attempts=3,
        handler_started_at=datetime.now(UTC))


async def _run_requeue(monkeypatch, job, handler_started=True):
    requeue = AsyncMock(return_value=True)
    stamp = AsyncMock()

    class FakeDb:
        async def get(self, model, ident, **_kw):
            if model.__name__ == "Olt":
                return SimpleNamespace(
                    id=ident, host="192.0.2.9", cli_port=22,
                    snmp_port=161)
            return job

        async def execute(self, _stmt):
            # Cap zombie membaca tiga kolom identitas saja (586).
            return SimpleNamespace(
                first=lambda: ("192.0.2.9", 22, 161))

    @asynccontextmanager
    async def fake_session():
        yield FakeDb()

    monkeypatch.setattr(worker, "_control_session", fake_session)
    monkeypatch.setattr(job_repo, "requeue_unpenalized", requeue)
    monkeypatch.setattr(worker, "stamp_cli_write_zombie", stamp)
    await worker._requeue_on_shutdown(
        5, "tok", handler_started=handler_started,
        job_type=job.job_type)
    return requeue, stamp


async def test_c320_1_tulis_handler_mulai_lantai_dan_bukti_zombie(monkeypatch):
    job = _requeue_job("set_onu_vlan")
    requeue, stamp = await _run_requeue(monkeypatch, job)
    requeue.assert_awaited_once()
    _db, _job, delay, _reason = requeue.await_args.args[:4]
    assert delay == job_repo.TIMEOUT_THREAD_WINDOW
    assert requeue.await_args.kwargs["error_code"] == "WorkerDied"
    assert requeue.await_args.kwargs["device_may_be_touched"] is True
    stamp.assert_awaited_once()


async def test_c320_1_baca_handler_mulai_tetap_jeda_nol(monkeypatch):
    job = _requeue_job("sync_onu_status")
    requeue, stamp = await _run_requeue(monkeypatch, job)
    _db, _job, delay, _reason = requeue.await_args.args[:4]
    assert delay == timedelta(0)
    assert requeue.await_args.kwargs["error_code"] is None
    stamp.assert_not_called()


async def test_c320_1_tulis_belum_mulai_tetap_jeda_nol(monkeypatch):
    job = _requeue_job("set_onu_vlan")
    job.handler_started_at = None
    requeue, stamp = await _run_requeue(
        monkeypatch, job, handler_started=False)
    _db, _job, delay, _reason = requeue.await_args.args[:4]
    assert delay == timedelta(0)
    assert requeue.await_args.kwargs["error_code"] is None
    assert requeue.await_args.kwargs["device_may_be_touched"] is False
    stamp.assert_not_called()


# ---------------------------------------------------------------- C320-2

async def test_c320_2_timeout_badan_kepala_enqueue_tercatat_galat(
        monkeypatch, caplog):
    async def boom(_job_type):
        raise TimeoutError("timeout perintah DB")

    monkeypatch.setattr(schedules, "_enqueue_targets", boom)
    with caplog.at_level(logging.WARNING, logger="app.worker.schedules"):
        await schedules.enqueue_for_active_olts("sync_onu_status")
    messages = [r.getMessage() for r in caplog.records]
    assert any("bacaan kepala enqueue gagal" in m for m in messages)
    assert not any("melewati batas" in m for m in messages)


async def test_c320_2_kepala_menggantung_tetap_dilewati(monkeypatch, caplog):
    async def hang(_job_type):
        await asyncio.sleep(10)
        return ([], set())

    monkeypatch.setattr(schedules, "_enqueue_targets", hang)
    monkeypatch.setattr(schedules, "ENQUEUE_HEAD_TIMEOUT_S", 0.05)
    with caplog.at_level(logging.WARNING, logger="app.worker.schedules"):
        await schedules.enqueue_for_active_olts("sync_onu_status")
    messages = [r.getMessage() for r in caplog.records]
    assert any("melewati batas" in m for m in messages)


async def test_c320_2_timeout_badan_partisi_bukan_tenggat(
        monkeypatch, caplog):
    from datetime import date

    async def boom(*_args):
        raise TimeoutError("timeout DDL")

    monkeypatch.setattr(schedules, "_create_partition_attempt", boom)
    with caplog.at_level(logging.WARNING, logger="app.worker.schedules"):
        await schedules._create_activity_log_partition(date(2026, 12, 1))
    messages = [r.getMessage() for r in caplog.records]
    assert any("create activity_logs partition gagal" in m
               for m in messages)
    assert not any("melewati batas" in m for m in messages)


# ---------------------------------------------------------------- A320-3

async def test_a320_3_verify_login_di_thread_lain(monkeypatch):
    await _require_db()
    tag = _tag()
    seen_threads = []
    main_thread = threading.get_ident()

    def fake_verify(raw, hashed):
        seen_threads.append(threading.get_ident())
        return False

    monkeypatch.setattr(
        "app.core.security.verify_password", fake_verify)
    async with SessionLocal() as db:
        user = _user(tag, "l")
        db.add(user)
        await db.commit()
        user_id = user.id
    try:
        async with SessionLocal() as db:
            with pytest.raises(UnauthorizedError):
                await auth_service.login(
                    db, f"t320l_{tag}", "sandi-salah", "192.0.2.1")
        assert seen_threads
        assert all(t != main_thread for t in seen_threads)
    finally:
        await _cleanup(user_ids=(user_id,))


async def test_a320_3_verify_async_semantik_sama():
    from app.core.security import (
        hash_password_async,
        verify_password_async,
    )

    hashed = await hash_password_async("sandi-uji-320")
    assert await verify_password_async("sandi-uji-320", hashed) is True
    assert await verify_password_async("salah", hashed) is False
    assert await verify_password_async(None, hashed) is False


# ---------------------------------------------------------------- A320-1

async def test_a320_1_preset_kalah_balapan_pindah_profil(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm_a = _user(tag, "a")
        adm_b = _user(tag, "b")
        db.add_all([root, adm_a, adm_b])
        await db.flush()
        olt1 = _olt(tag, "1", adm_a.id, seed)
        olt2 = _olt(tag, "2", adm_b.id, seed + 1)
        otype = OnuType(name=f"T320-{tag}")
        db.add_all([olt1, olt2, otype])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id, b=adm_b.id,
                              olt1=olt1.id, olt2=olt2.id, otype=otype.id)
    try:
        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            profile = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P320DL-{tag}", direction="download",
                    speed_kbps=10000, olt_id=ids.olt1), adm_a)
            profile_id = profile.id

        # Sesi pindah menahan kunci FOR UPDATE baris profil
        # dengan olt_id baru ter-flush tetapi belum commit:
        # pencocokan awal preset membaca keadaan ter-commit
        # lama (profil masih di OLT1, cocok), lalu kueri
        # terkunci FOR SHARE-nya menunggu sesi ini. Sesudah
        # pindah commit, penilaian ulang dari baris terkunci
        # wajib melihat profil di luar scope pemilik preset
        # (422), bukan menyimpan preset terdampar.
        move_db = SessionLocal()
        locked = await move_db.scalar(
            select(SpeedProfile).where(SpeedProfile.id == profile_id)
            .with_for_update()
            .execution_options(populate_existing=True))
        locked.olt_id = ids.olt2
        await move_db.flush()

        async def create_preset():
            async with SessionLocal() as db:
                adm_a = await db.get(User, ids.a)
                return await master_data_service.create_preset(
                    db, OnuPresetCreate(
                        name=f"preset-{tag}", onu_type_id=ids.otype,
                        download_profile=f"P320DL-{tag}"), adm_a)

        preset_task = asyncio.create_task(create_preset())
        await asyncio.sleep(0.7)
        assert not preset_task.done()
        await move_db.commit()
        await move_db.close()
        with pytest.raises(ValidationAppError):
            await preset_task
        async with SessionLocal() as db:
            assert await db.scalar(select(OnuPreset).where(
                OnuPreset.owner_id == ids.a)) is None
            row = await db.get(SpeedProfile, profile_id)
            assert row.olt_id == ids.olt2
    finally:
        await _cleanup(user_ids=(ids.root, ids.a, ids.b),
                       olt_ids=(ids.olt1, ids.olt2),
                       type_ids=(ids.otype,))


# ---------------------------------------------------------------- A320-4

async def test_a320_4_ganti_nama_vs_patch_preset_tanpa_deadlock(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "r", role="superadmin")
        adm_a = _user(tag, "a")
        db.add_all([root, adm_a])
        await db.flush()
        olt1 = _olt(tag, "1", adm_a.id, seed)
        otype = OnuType(name=f"T320-{tag}")
        db.add_all([olt1, otype])
        await db.commit()
        ids = SimpleNamespace(root=root.id, a=adm_a.id,
                              olt1=olt1.id, otype=otype.id)
    try:
        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            profile = await speed_profile_service.create_profile(
                db, SpeedProfileCreate(
                    name=f"P320DL-{tag}", direction="download",
                    speed_kbps=10000, olt_id=ids.olt1), adm_a)
            preset = await master_data_service.create_preset(
                db, OnuPresetCreate(
                    name=f"preset-{tag}", onu_type_id=ids.otype,
                    download_profile=f"P320DL-{tag}"), adm_a)
            profile_id, preset_id = profile.id, preset.id

        # Ganti nama menahan kunci profil lalu berhenti sebelum
        # menulis preset: PATCH preset yang datang di jendela
        # itu sebelumnya mengunci preset lalu menunggu profil
        # (siklus). Kini PATCH mengunci profil lebih dulu dan
        # menunggu ganti nama selesai tanpa deadlock.
        entered = asyncio.Event()
        release = asyncio.Event()
        real_refs = speed_profile_service._preset_refs
        paused = False

        async def paused_refs(db, profile, name):
            nonlocal paused
            refs = await real_refs(db, profile, name)
            if not paused:
                paused = True
                entered.set()
                await release.wait()
            return refs

        monkeypatch.setattr(
            speed_profile_service, "_preset_refs", paused_refs)

        async def rename():
            async with SessionLocal() as db:
                root = await db.get(User, ids.root)
                return await speed_profile_service.update_profile(
                    db, profile_id,
                    SpeedProfileUpdate(name=f"P320DLX-{tag}"), root)

        async def patch_preset():
            async with SessionLocal() as db:
                adm_a = await db.get(User, ids.a)
                return await master_data_service.update_preset(
                    db, preset_id,
                    OnuPresetPatch(name=f"preset-baru-{tag}"), adm_a)

        rename_task = asyncio.create_task(rename())
        await asyncio.wait_for(entered.wait(), 5)
        patch_task = asyncio.create_task(patch_preset())
        await asyncio.sleep(0.7)
        release.set()
        rename_out, patch_out = await asyncio.gather(
            rename_task, patch_task, return_exceptions=True)
        assert not isinstance(rename_out, Exception), rename_out
        assert not isinstance(patch_out, Exception), patch_out
        async with SessionLocal() as db:
            row = await db.get(OnuPreset, preset_id)
            assert row.name == f"preset-baru-{tag}"
            assert row.download_profile == f"P320DLX-{tag}"
    finally:
        await _cleanup(user_ids=(ids.root, ids.a),
                       olt_ids=(ids.olt1,), type_ids=(ids.otype,))


# ---------------------------------------------------------------- A320-2

async def test_a320_2_cabut_akses_di_tengah_cli_404(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm_a = _user(tag, "a")
        adm_b = _user(tag, "b")
        db.add_all([adm_a, adm_b])
        await db.flush()
        olt = _olt(tag, "1", adm_b.id, seed)
        db.add(olt)
        await db.flush()
        await olt_repo.set_access(db, olt.id, [adm_a.id])
        await db.commit()
        ids = SimpleNamespace(a=adm_a.id, b=adm_b.id, olt=olt.id)
    try:
        entered = asyncio.Event()
        release = asyncio.Event()

        class SlowDriver:
            async def fetch_interfaces(self, force=False):
                entered.set()
                await release.wait()
                from app.drivers.types import InterfaceStatus

                return [InterfaceStatus(name="xgei_1/19/1", link="up")]

        olt_service._interfaces_cache.clear()
        olt_service._interfaces_locks.clear()
        monkeypatch.setattr(
            olt_service, "build_driver", lambda _olt: SlowDriver())

        async def read():
            async with SessionLocal() as db:
                adm_a = await db.get(User, ids.a)
                return await olt_service.list_interfaces(
                    db, ids.olt, adm_a, force=True)

        read_task = asyncio.create_task(read())
        await asyncio.wait_for(entered.wait(), 5)
        # Cabut akses selagi CLI berjalan.
        async with SessionLocal() as db:
            await olt_repo.set_access(db, ids.olt, [])
            await db.commit()
        release.set()
        with pytest.raises(NotFoundError):
            await read_task
        async with SessionLocal() as db:
            row = await db.get(Olt, ids.olt)
            assert row.uplink_snapshot is None
            assert row.uplink_snapshot_at is None
        assert ids.olt not in olt_service._interfaces_cache
    finally:
        olt_service._interfaces_cache.clear()
        olt_service._interfaces_locks.clear()
        await _cleanup(user_ids=(ids.a, ids.b), olt_ids=(ids.olt,))


# ---------------------------------------------------------------- A320-5

async def test_a320_5_hapus_zone_vs_pon_change_zone(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm_a = _user(tag, "a")
        db.add(adm_a)
        await db.flush()
        olt = _olt(tag, "1", adm_a.id, seed)
        zone = Zone(name=f"Z320-{tag}", owner_id=adm_a.id)
        db.add_all([olt, zone])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T320{tag}", status="unknown",
                  config_state="success")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(a=adm_a.id, olt=olt.id, zone=zone.id,
                              onu=onu.id)
    try:
        # Hapus zone menahan FOR UPDATE lalu berhenti sebelum
        # probe pemakaian: pon_change_zone yang datang di
        # jendela itu sebelumnya membaca zone tanpa kunci dan
        # UPDATE-nya menabrak FK (409 generik). Kini ia
        # menunggu kunci SHARE dan menilai ulang sesudah hapus
        # commit (404), atau hapus melihat ONU terpasang (409
        # pemakaian) bila pon_change_zone menang lebih dulu.
        entered = asyncio.Event()
        release = asyncio.Event()
        real_usage = master_data_service.repo.usage_hits
        paused = False

        async def paused_usage(db, probes):
            nonlocal paused
            if not paused:
                paused = True
                entered.set()
                await release.wait()
            return await real_usage(db, probes)

        monkeypatch.setattr(
            master_data_service.repo, "usage_hits", paused_usage)

        async def delete_zone():
            async with SessionLocal() as db:
                adm_a = await db.get(User, ids.a)
                return await master_data_service.delete_zone(
                    db, ids.zone, adm_a)

        async def change_zone():
            async with SessionLocal() as db:
                adm_a = await db.get(User, ids.a)
                return await olt_service.pon_change_zone(
                    db, ids.olt, 1, 1,
                    PonZoneChange(zone_id=ids.zone), adm_a)

        delete_task = asyncio.create_task(delete_zone())
        await asyncio.wait_for(entered.wait(), 5)
        change_task = asyncio.create_task(change_zone())
        await asyncio.sleep(0.7)
        release.set()
        delete_out, change_out = await asyncio.gather(
            delete_task, change_task, return_exceptions=True)
        # Hasil sah tepat satu: hapus menang -> change 404;
        # change menang -> hapus 409 pemakaian. 409 FK generik
        # dari change adalah cacatnya.
        if isinstance(change_out, Exception):
            assert isinstance(change_out, NotFoundError), change_out
            assert not isinstance(delete_out, Exception), delete_out
            async with SessionLocal() as db:
                onu = await db.get(Onu, ids.onu)
                assert onu.zone_id is None
        else:
            assert isinstance(delete_out, ConflictError), delete_out
            async with SessionLocal() as db:
                onu = await db.get(Onu, ids.onu)
                assert onu.zone_id == ids.zone
    finally:
        await _cleanup(user_ids=(ids.a,), olt_ids=(ids.olt,),
                       zone_ids=(ids.zone,))


# ---------------------------------------------------------------- A320-6

async def test_a320_6_tukar_default_voip_tanpa_deadlock(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm_a = _user(tag, "a")
        db.add(adm_a)
        await db.flush()
        olt1 = _olt(tag, "1", adm_a.id, seed)
        olt2 = _olt(tag, "2", adm_a.id, seed + 1)
        db.add_all([olt1, olt2])
        await db.commit()
        ids = SimpleNamespace(a=adm_a.id, olt1=olt1.id, olt2=olt2.id)
    try:
        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            p1 = await network_master_service.create_voip_profile(
                db, VoipProfileIn(
                    name=f"VoIP1 {tag}", sip_server="sip1.example.test",
                    codecs=["G.711"], olt_id=ids.olt1,
                    is_default=True), adm_a)
            p2 = await network_master_service.create_voip_profile(
                db, VoipProfileIn(
                    name=f"VoIP2 {tag}", sip_server="sip2.example.test",
                    codecs=["G.711"], olt_id=ids.olt2,
                    is_default=True), adm_a)
            p1_id, p2_id = p1.id, p2.id

        # Jeda di pintu clear: penukar pertama menahan kunci
        # barisnya (kode lama) / kunci advisory + baris (kode
        # baru) selagi penukar kedua datang. Kode lama: kedua
        # penukar masuk clear dan UPDATE clear masing-masing
        # menunggu baris lawan -> deadlock 40P01. Kode baru:
        # penukar kedua menunggu kunci advisory sebelum kunci
        # baris, jadi tidak pernah masuk clear bersamaan.
        entered = asyncio.Event()
        release = asyncio.Event()
        real_clear = network_master_service._clear_other_voip_defaults

        async def paused_clear(db, olt_id, keep_id):
            entered.set()
            await release.wait()
            return await real_clear(db, olt_id, keep_id)

        monkeypatch.setattr(
            network_master_service, "_clear_other_voip_defaults",
            paused_clear)

        async def swap(profile_id, dest_olt):
            async with SessionLocal() as db:
                adm_a = await db.get(User, ids.a)
                return await network_master_service.update_voip_profile(
                    db, profile_id,
                    VoipProfilePatch(olt_id=dest_olt, is_default=True),
                    adm_a)

        task1 = asyncio.create_task(swap(p1_id, ids.olt2))
        await asyncio.wait_for(entered.wait(), 5)
        task2 = asyncio.create_task(swap(p2_id, ids.olt1))
        await asyncio.sleep(0.7)
        release.set()
        out1, out2 = await asyncio.gather(
            task1, task2, return_exceptions=True)
        assert not isinstance(out1, Exception), out1
        assert not isinstance(out2, Exception), out2
        async with SessionLocal() as db:
            rows = list((await db.execute(select(VoipProfile).where(
                VoipProfile.id.in_([p1_id, p2_id])))).scalars())
            by_id = {r.id: r for r in rows}
            assert by_id[p1_id].olt_id == ids.olt2
            assert by_id[p2_id].olt_id == ids.olt1
            # Tepat satu default per scope sesudah tukar.
            for olt_id in (ids.olt1, ids.olt2):
                defaults = [r for r in rows
                            if r.olt_id == olt_id and r.is_default]
                assert len(defaults) == 1
    finally:
        await _cleanup(user_ids=(ids.a,), olt_ids=(ids.olt1, ids.olt2))
