"""Isolasi database tes: tes DB is not pernah menyentuh database produksi.

Latar (2026-12-03): suite tes yang dijalankan di server dengan
NEXFIBER_CONFIG menunjuk config.ini produksi, sehingga tes DB menulis
seed (OLT r3_*, pengguna uji, job) langsung ke database produksi dan
cleanup yang kalah balapan dengan worker menyisakan polusi di dashboard.

Aturan di sini, dieksekusi sebelum modul tes mengimpor app:
- URL tes berasal dari NEXFIBER_TEST_DATABASE_URL bila di-set, selain itu
  diturunkan dari URL konfigurasi dengan akhiran "_test" on nama DB.
- Nama DB tes wajib berakhiran "_test"; selain itu is rejected dan diturunkan.
- NEXFIBER_CONFIG dilepas supaya config.ini produksi is not menimpa
  DATABASE_URL tes (init kwargs ini menang atas env di pydantic-settings).
- Database tes created bila belum ada (bila pengguna DB berhak) dan
  dimigrasi `alembic upgrade head` sekali per proses. Bila Postgres tidak
  terjangkau, DATABASE_URL diarahkan ke DB yang is not ada sehingga penjaga
  _db_up() di tes DB melewati tesnya dengan jujur, not menyentuh DB
  lain. Bila Postgres terjangkau tetapi migrasi gagal, itu cacat nyata
  (migrasi rusak): koleksi dihentikan keras dengan ekor keluaran alembic,
  not disamarkan jadi ratusan skip.
- Pool engine dibuang sebelum dan after tiap tes (fixture di bawah):
  pytest-asyncio membuat event loop baru per tes, dan koneksi pool yang
  terikat loop tes sebelumnya membuat _db_up() menjawab False palsu
  (skip "Postgres unreachable" padahal Postgres hidup) bergantung urutan
  tes. Satu fixture terpusat di sini menggantikan salinan _fresh_pool
  per berkas.
"""

import configparser
import os
import socket
import subprocess
import sys
from urllib.parse import urlsplit, urlunsplit

import pytest


def _base_url() -> str:
    ini_path = os.environ.get("NEXFIBER_CONFIG")
    if ini_path:
        ini = configparser.ConfigParser()
        if ini.read(ini_path):
            return ini.get("database", "url")
    return os.environ.get(
        "DATABASE_URL",
        "postgresql+asyncpg://nexfiber:nexfiber@localhost:5432/nexfiber",
    )


def _with_dbname(url: str, dbname: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path="/" + dbname))


def _dbname(url: str) -> str:
    return urlsplit(url).path.lstrip("/")


def _test_url() -> str:
    explicit = os.environ.get("NEXFIBER_TEST_DATABASE_URL")
    if explicit and _dbname(explicit).endswith("_test"):
        return explicit
    base = _base_url()
    name = _dbname(base)
    if name.endswith("_test"):
        return base
    return _with_dbname(base, name + "_test")


def _reachable(url: str) -> bool:
    parts = urlsplit(url)
    host = parts.hostname or "localhost"
    port = parts.port or 5432
    try:
        with socket.create_connection((host, port), timeout=2):
            return True
    except OSError:
        return False


def _ensure_database(url: str) -> None:
    """Buat database tes bila belum ada; diam bila is not berhak/sudah ada."""
    import asyncio

    import asyncpg

    parts = urlsplit(url)
    name = _dbname(url)

    async def _create() -> None:
        conn = await asyncpg.connect(
            host=parts.hostname or "localhost",
            port=parts.port or 5432,
            user=parts.username,
            password=parts.password,
            database="postgres",
            timeout=5,
        )
        try:
            exists = await conn.fetchval(
                "SELECT 1 FROM pg_database WHERE datname = $1", name)
            if not exists:
                await conn.execute(f'CREATE DATABASE "{name}"')
        finally:
            await conn.close()

    try:
        asyncio.run(_create())
    except Exception:
        pass  # DB mungkin sudah dibuat admin; migrasi yang membuktikan.


def _migrate(url: str) -> tuple[bool, str]:
    env = dict(os.environ)
    env["DATABASE_URL"] = url
    env.pop("NEXFIBER_CONFIG", None)
    # alembic tidak punya __main__; pakai skrip konsol di samping interpreter.
    alembic_bin = os.path.join(os.path.dirname(sys.executable), "alembic")
    cmd = [alembic_bin, "upgrade", "head"] if os.path.exists(alembic_bin) else [
        sys.executable, "-c",
        "from alembic.config import main; main()", "upgrade", "head",
    ]
    proc = subprocess.run(cmd, env=env, capture_output=True, text=True,
                          timeout=300)
    tail = (proc.stdout + proc.stderr)[-2000:]
    # Keluaran alembic tidak boleh membawa kredensial URL ke log tes.
    parts = urlsplit(url)
    if parts.password:
        tail = tail.replace(parts.password, "<REDACTED>")
    return proc.returncode == 0, tail


_TEST_URL = _test_url()
os.environ["DATABASE_URL"] = _TEST_URL
os.environ.pop("NEXFIBER_CONFIG", None)
os.environ.setdefault("APP_SECRET_KEY", "test-only-secret-key-nexfiber-suite")
os.environ.setdefault("JWT_SECRET_KEY", "test-only-jwt-secret-nexfiber-suite")

if _reachable(_TEST_URL):
    _ensure_database(_TEST_URL)
    _migrated, _migrate_tail = _migrate(_TEST_URL)
    if not _migrated:
        # Postgres hidup tetapi skema tidak bisa dibangun: migrasi rusak
        # adalah cacat yang harus terlihat, bukan 100+ skip diam-diam.
        raise RuntimeError(
            "alembic upgrade head gagal for database tes "
            f"{_dbname(_TEST_URL)!r}; ekor keluaran:\n{_migrate_tail}")
else:
    # Postgres tidak terjangkau: arahkan ke DB yang tidak ada agar tes DB
    # skip dengan jujur, bukan menyentuh DB lain.
    os.environ["DATABASE_URL"] = _with_dbname(
        _TEST_URL, _dbname(_TEST_URL) + "_unavailable")


@pytest.fixture(autouse=True)
async def _fresh_engine_pool():
    """Buang pool engine di sekitar tiap tes (lihat docstring modul).

    Tanpa ini, koneksi asyncpg dari loop tes sebelumnya tertinggal di
    pool: _db_up() tes berikutnya gagal dengan galat loop dan tes DB
    ter-skip palsu bergantung urutan, plus peringatan
    "coroutine Connection._cancel was never awaited". Engine created
    malas, jadi dispose on tes non-DB is not berbiaya berarti.
    """
    from app.core.db import engine

    await engine.dispose()
    yield
    await engine.dispose()


def reset_module_caches() -> None:
    """Kosongkan semua cache/keadaan modul service (putaran 57).

    Cache TTL di modul service (daftar device/faults ACS, hitungan
    stats dan probe rollup Graph Data, armada seri, derive TR-069,
    interface OLT, sampel traffic LIVE, cooldown refresh IP, dan
    penghitung gagal login) hidup lintas tes dalam satu proses
    pytest. Tanpa reset terpusat, tes yang berjalan after tes
    lain dalam jendela TTL yang sama bisa membaca keadaan tes
    sebelumnya: hitungan stats basi, probe rollup dari DB tes lain,
    or login yang terkunci oleh kegagalan tes auth sebelumnya.
    Gejalanya kegagalan yang only muncul on urutan suite penuh
    (flaky urutan suite putaran 56). Kunci per-transport/per-id
    mengurangi, tetapi is not menghilangkan, tumpang tindih itu
    (kunci armada None dan probe per-kind dipakai bersama semua
    tes). Lock ikut dikosongkan: lock asyncio terikat event loop
    tes sebelumnya dan loop baru per tes membuatnya is not sah.
    """
    from app.core import db as core_db
    from app.drivers import zte_c320
    from app.services import (
        auth_service,
        genieacs_service,
        graph_data_service,
        job_service,
        olt_service,
        onu_action_service,
        onu_traffic_history_service,
        onu_traffic_service,
        tr069_service,
        vpn_service,
    )
    from app.worker import main as worker_main

    auth_service._fails.clear()
    # Cap sapuan penuh penghitung gagal login (putaran 225 F):
    # _fails dikosongkan tetapi cap monotonnya tertinggal, jadi
    # sapuan kedaluwarsa tes berikutnya tertunda mengikuti
    # jadwal tes sebelumnya, bukan keadaan segar.
    auth_service._last_full_prune = 0.0
    genieacs_service._devices_cache.clear()
    genieacs_service._devices_locks.clear()
    genieacs_service._faults_cache.clear()
    genieacs_service._faults_locks.clear()
    # Klien HTTP bersama GenieACS (putaran 225 F): entri memuat
    # loop pembuatnya dan pool koneksi terikat loop itu, jadi
    # entri tes sebelumnya tidak boleh bertahan ke tes
    # berikutnya (tes 168/198 selama ini mengosongkannya
    # sendiri-sendiri). Loop pemilik entri tes sebelumnya sudah
    # tertutup saat reset ini berjalan, jadi cukup buang
    # entrinya seperti kedua tes itu; tugas penutup yang masih
    # tercatat ikut dibuang supaya tidak ada rujukan tugas
    # loop mati yang tertinggal.
    genieacs_service._shared_clients.clear()
    genieacs_service._closing_clients.clear()
    # Penanda shutdown stream SSE (putaran 228 F): event modul
    # job_service disetel request_shutdown (tes shutdown SSE dan
    # handler signal lifespan) dan hanya dibersihkan manual oleh
    # lima berkas tes (round4/6/101/104/107 + finally round2).
    # Tes yang menyetelnya tanpa membersihkan — atau yang gagal
    # sebelum finally-nya — membuat stream_job_events tes
    # berikutnya langsung berakhir pada tick pertama, kegagalan
    # urutan suite yang sama seperti cache per-berkas putaran
    # 225. Reset terpusat menutupnya untuk semua tes.
    job_service._shutdown_requested.clear()
    # Tugas latar Graph Data (putaran 231 F): _stats_refresher_task
    # dan _series_warmer_task adalah tugas asyncio terikat loop
    # pembuatnya. Tes 162/174 menghentikannya sendiri, tetapi tes
    # yang gagal sebelum stop (atau loop-nya tertutup di tengah)
    # meninggalkan rujukan tugas loop mati: start_stats_refresher
    # tes berikutnya melihat tugas itu belum done dan tidak
    # membuat penyegar baru, sehingga penghangatan cache diam
    # selamanya tanpa galat. Loop pemiliknya sudah tertutup saat
    # reset ini berjalan, jadi cukup buang rujukannya seperti
    # _closing_clients GenieACS di atas.
    graph_data_service._stats_refresher_task = None
    graph_data_service._series_warmer_task = None
    graph_data_service._stats_count_cache.clear()
    # Ujung tertua stats dan titik seri (putaran 162/156) ikut
    # dikosongkan (putaran 186 F): keduanya memang berpenjaga
    # generasi, tetapi generasi tidak berubah antar tes, dan
    # kunci cakupan superadmin (None) sama persis lintas tes —
    # tes yang memanggil stats/series sesudah tes lain dalam TTL
    # yang sama bisa membaca ujung/titik tes sebelumnya.
    graph_data_service._stats_oldest_cache.clear()
    graph_data_service._series_cache.clear()
    # Dict epoch samping ketiga cache itu (putaran 328/331)
    # ikut dikosongkan (putaran 343 F): cache-nya kosong tetapi
    # epoch basi tertinggal, jadi entri yang disisipkan tes
    # berikutnya tanpa epoch dinilai terhadap epoch tes
    # sebelumnya dan hit sah ditolak bergantung urutan suite.
    graph_data_service._stats_count_epoch.clear()
    graph_data_service._stats_oldest_epoch.clear()
    graph_data_service._series_cache_epoch.clear()
    graph_data_service._rollup_probe_cache.clear()
    graph_data_service._coarse_probe_cache.clear()
    graph_data_service._coverage_cache.clear()
    graph_data_service._fleet_cache.clear()
    # Cap permintaan gerbang tugas latar (putaran 324 E):
    # permintaan tes sebelumnya tidak boleh membuka gerbang
    # penghangat/penyegar tes berikutnya.
    _demand = getattr(graph_data_service, "_series_demand", None)
    if _demand is not None:
        _demand.clear()
    if hasattr(graph_data_service, "_stats_demand_at"):
        graph_data_service._stats_demand_at = None
    # Cache tick bersama SSE (putaran 324 E): kunci job tes
    # sebelumnya tidak boleh melayani tick tes berikutnya.
    _changed = getattr(job_service, "_changed_cache", None)
    if _changed is not None:
        _changed.clear()
    # Cache kunci scope hasil kompilasi (putaran 352 E): entri
    # memegang rujukan statement scope tes sebelumnya, jadi
    # dikosongkan bersama cache tick-nya.
    _scope_keys = getattr(job_service, "_scope_key_cache", None)
    if _scope_keys is not None:
        _scope_keys.clear()
    # Primitif sinkronisasi asyncio tingkat modul (putaran 349 F):
    # kunci cache tick SSE bersama dan semaphore slot job worker
    # terikat event loop pertama yang membuatnya menunggu, jadi
    # tes yang membuatnya tercontended mengikatnya ke loop tes
    # itu dan tes berikutnya yang ikut tercontended meledak
    # "bound to a different event loop"; slot yang tidak dilepas
    # juga mengurangi konkurensi tes berikutnya. Keduanya diganti
    # objek segar, bukan dikosongkan seperti dict lock per-kunci.
    import asyncio

    job_service._changed_cache_lock = asyncio.Lock()
    worker_main._slots = asyncio.Semaphore(worker_main.MAX_PARALLEL_JOBS)
    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    # Penanda penyegaran uplink berjalan + tugasnya (putaran
    # 225 F): _refresh_interfaces_bg membuang penandanya di
    # finally, tetapi loop tes yang tertutup di tengah
    # penyegaran tidak menjalankan finally itu, sehingga OLT
    # yang sama pada tes berikutnya terbaca refreshing
    # selamanya dan penyegaran barunya tidak pernah
    # dijadwalkan. Tugasnya terikat loop tes sebelumnya.
    olt_service._interfaces_refreshing.clear()
    olt_service._interfaces_tasks.clear()
    olt_service._probe_locks.clear()
    olt_service._probe_failure_at.clear()
    # Cooldown uji koneksi OLT (putaran 225 F): pasangan
    # kunci/kegagalan yang sama dengan probe community di
    # atas, tetapi selama ini hanya dibersihkan fixture
    # per-berkas (133/158/190/195). Kegagalan uji koneksi pada
    # satu tes membuat tes berikutnya yang memakai kunci
    # (pengguna, host, port, versi) yang sama dijawab 429
    # selama sisa jendela 30 detiknya, dan kuncinya terikat
    # loop tes sebelumnya saat pernah tercontended.
    olt_service._test_conn_locks.clear()
    olt_service._test_conn_failure_at.clear()
    onu_action_service._refresh_ip_state.clear()
    onu_action_service._refresh_ip_locks.clear()
    onu_traffic_service._sample_cache.clear()
    onu_traffic_service._sample_locks.clear()
    onu_traffic_service._leaf_unsupported.clear()
    onu_traffic_service._live_cache.clear()
    onu_traffic_service._live_locks.clear()
    onu_traffic_service._live_prev.clear()
    # Potret interval boot sampler traffic (putaran 346 F):
    # start_scheduler memasangnya pada tiap tes scheduler dan
    # tidak ada yang mengosongkannya, jadi tes sampler
    # berikutnya menilai jendela delta dari interval tes
    # scheduler sebelumnya, bukan dari pengaturan yang
    # diberikannya sendiri.
    onu_traffic_history_service._boot_interval_minutes = None
    tr069_service.clear_derive_cache()
    tr069_service._DERIVE_TASKS.clear()
    tr069_service._DERIVE_INFLIGHT.clear()
    # Cache status log VPN berkunci (path, mtime, ukuran) putaran
    # 105: tes yang menulis ulang berkas tmp yang sama dalam satu
    # proses tidak boleh membaca parse tes sebelumnya.
    vpn_service._status_log_cache.clear()
    # Ingatan penulisan berkas helper VPN (putaran 234 E): hash
    # isi CCD/chap terakhir yang sukses per kunci berkas hidup
    # lintas tes, jadi tes yang menulis CCD/chap berisi sama
    # dengan tes sebelumnya akan melewati _run-nya diam-diam
    # dan asersi panggilan helper-nya bergantung urutan suite.
    vpn_service._file_write_state.clear()
    # Keadaan modul di luar service (putaran 60): kunci SNMP per
    # device dan hitungan sesi CLI worker hidup lintas tes
    # (lock terikat loop tes sebelumnya, hitungan sesi bocor
    # membuat _other_cli_activity menjawab True palsu), dan cache
    # nama uplink driver berkunci host:port dengan TTL 600 detik
    # menyajikan nama port tes sebelumnya ke fake berhost sama.
    core_db._snmp_locks.clear()
    worker_main._cli_sessions.clear()
    zte_c320._UPLINK_NAMES_CACHE.clear()
    zte_c320._UPLINK_STANZA_CACHE.clear()
    # Cache pencocokan rute middleware (putaran 340) ikut
    # dikosongkan (putaran 343 F): kunci rute cocok memuat path
    # dan dua cache lain berkunci id objek rute, jadi rute
    # palsu/berubah pada satu tes bisa menjawab pencocokan,
    # parameter query, atau kebutuhan auth tes berikutnya.
    from app import main as app_main

    for _route_cache in ("_MATCHED_ROUTE_CACHE",
                         "_ROUTE_QUERY_PARAMS_CACHE",
                         "_ROUTE_REQUIRES_AUTH_CACHE"):
        _cache = getattr(app_main, _route_cache, None)
        if _cache is not None:
            _cache.clear()


@pytest.fixture(autouse=True)
def _fresh_module_caches():
    """Reset cache modul di sekitar tiap tes (lihat reset_module_caches)."""
    reset_module_caches()
    yield
    reset_module_caches()


async def purge_test_graph(olt_ids=(), user_ids=(), type_ids=(),
                           profile_ids=()) -> None:
    """Hapus graf tes DB dalam urutan aman FK (putaran 240 F).

    Cleanup per berkas berulang kali menabrak FK-nya sendiri
    begitu jalur produksi menambah baris turunan baru (log
    adopsi per ONU, job cleanup ACS ber-onu_id NULL, preset
    yang berpindah pemilik): 8 kegagalan DB lama putaran 238
    semuanya kelas ini. Satu helper terpusat menghapus anak
    sebelum induk mengikuti graf FK model saat ini: log dan
    histori per ONU/job, job per OLT/ONU/pembuat, ONU dan
    unconfigured, preset per pemilik/splitter/zone/tipe,
    of splitter (induk dilepas dulu), speed profile, VLAN,
    port PON, akses OLT, OLT, zone, tipe, setting per
    pengubah, tunnel VPN per pembuat, lalu user anak-dulu.
    Id kosong berarti is not ada yang dihapus for lapis itu.
    """
    from sqlalchemy import delete, select, update

    from app.core.db import SessionLocal
    from app.models.activity_log import ActivityLog
    from app.models.job import Job
    from app.models.network_masters import IpPool, RemoteAcl, VoipProfile
    from app.models.olt import Olt, OltAccess, PonPort
    from app.models.onu import (
        Onu,
        OnuGraphRollup,
        OnuGraphRollupCoarse,
        OnuSignalHistory,
        OnuTrafficHistory,
    )
    from app.models.onu_preset import OnuPreset
    from app.models.onu_type import OnuType
    from app.models.setting import Setting
    from app.models.speed_profile import SpeedProfile
    from app.models.splitter import Splitter
    from app.models.unconfigured_onu import UnconfiguredOnu
    from app.models.user import User
    from app.models.vlan import Vlan
    from app.models.vpn import VpnTunnel
    from app.models.zone import Zone

    olt_ids = [int(i) for i in olt_ids if i]
    user_ids = [int(i) for i in user_ids if i]
    type_ids = [int(i) for i in type_ids if i]
    profile_ids = [int(i) for i in profile_ids if i]
    async with SessionLocal() as db:
        onu_ids: list[int] = []
        if olt_ids:
            onu_ids = list((await db.execute(select(Onu.id).where(
                Onu.olt_id.in_(olt_ids)))).scalars())
        job_ids: list[int] = []
        if olt_ids or onu_ids or user_ids:
            job_conds = []
            if olt_ids:
                job_conds.append(Job.olt_id.in_(olt_ids))
            if onu_ids:
                job_conds.append(Job.onu_id.in_(onu_ids))
            if user_ids:
                job_conds.append(Job.created_by.in_(user_ids))
            from sqlalchemy import or_

            job_ids = list((await db.execute(select(Job.id).where(
                or_(*job_conds)))).scalars())
        log_conds = []
        if onu_ids:
            log_conds.append(ActivityLog.onu_id.in_(onu_ids))
        if job_ids:
            log_conds.append(ActivityLog.job_id.in_(job_ids))
        if olt_ids:
            log_conds.append(ActivityLog.olt_id.in_(olt_ids))
        if user_ids:
            log_conds.append(ActivityLog.user_id.in_(user_ids))
        if log_conds:
            from sqlalchemy import or_

            await db.execute(delete(ActivityLog).where(or_(*log_conds)))
        if onu_ids:
            for model in (OnuSignalHistory, OnuTrafficHistory,
                          OnuGraphRollup, OnuGraphRollupCoarse):
                await db.execute(delete(model).where(
                    model.onu_id.in_(onu_ids)))
        if job_ids:
            await db.execute(delete(Job).where(Job.id.in_(job_ids)))
        if olt_ids:
            await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids)))
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.olt_id.in_(olt_ids)))
        splitter_ids: list[int] = []
        zone_ids: list[int] = []
        if olt_ids:
            splitter_ids = list((await db.execute(select(Splitter.id).where(
                Splitter.olt_id.in_(olt_ids)))).scalars())
        if user_ids:
            zone_ids = list((await db.execute(select(Zone.id).where(
                Zone.owner_id.in_(user_ids)))).scalars())
            splitter_ids += list((await db.execute(select(Splitter.id).where(
                Splitter.zone_id.in_(zone_ids or [0])))).scalars())
        preset_conds = []
        if user_ids:
            preset_conds.append(OnuPreset.owner_id.in_(user_ids))
        if splitter_ids:
            preset_conds.append(OnuPreset.splitter_id.in_(splitter_ids))
        if zone_ids:
            preset_conds.append(OnuPreset.zone_id.in_(zone_ids))
        if type_ids:
            preset_conds.append(OnuPreset.onu_type_id.in_(type_ids))
        if preset_conds:
            from sqlalchemy import or_

            await db.execute(delete(OnuPreset).where(or_(*preset_conds)))
        if splitter_ids:
            await db.execute(update(Splitter).where(
                Splitter.parent_id.in_(splitter_ids)
            ).values(parent_id=None))
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(splitter_ids)))
        if olt_ids or profile_ids:
            from sqlalchemy import or_

            conds = []
            if olt_ids:
                conds.append(SpeedProfile.olt_id.in_(olt_ids))
            if profile_ids:
                conds.append(SpeedProfile.id.in_(profile_ids))
            await db.execute(delete(SpeedProfile).where(or_(*conds)))
        if olt_ids:
            await db.execute(delete(Vlan).where(Vlan.olt_id.in_(olt_ids)))
            await db.execute(delete(IpPool).where(IpPool.olt_id.in_(olt_ids)))
            await db.execute(delete(RemoteAcl).where(
                RemoteAcl.olt_id.in_(olt_ids)))
            await db.execute(delete(VoipProfile).where(
                VoipProfile.olt_id.in_(olt_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(olt_ids)))
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id.in_(olt_ids)))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        if zone_ids:
            await db.execute(delete(Zone).where(Zone.id.in_(zone_ids)))
        if type_ids:
            await db.execute(delete(OnuType).where(OnuType.id.in_(type_ids)))
        if user_ids:
            await db.execute(delete(Setting).where(
                Setting.updated_by.in_(user_ids)))
            await db.execute(delete(VpnTunnel).where(
                VpnTunnel.created_by.in_(user_ids)))
            await db.execute(delete(OltAccess).where(
                OltAccess.user_id.in_(user_ids)))
            await db.execute(delete(User).where(
                User.id.in_(user_ids), User.admin_id.is_not(None)))
            await db.execute(delete(User).where(User.id.in_(user_ids)))
        await db.commit()


async def park_foreign_pending_jobs(exclude_ids) -> list[tuple[int, object]]:
    """Parkir job pending milik tes lain selama tes klaim (240 F).

    claim_next memilih job pending global tertua/terprioritas:
    sisa pending tes lain (cleanup yang kalah, job yang memang
    ditinggal pending) membuat tes klaim mengklaim job asing
    dan gagal bergantung urutan suite (kelas kegagalan
    round227). Parkir menggeser run_after job pending asing
    ke 2 jam ke depan (di dalam plafon clamp 1 hari, jadi
    sapuan klaim is not menariknya kembali) dan mengembalikan
    pasangan (id, run_after lama) for unpark after tes.
    Sapuan klaim lain (OLT nonaktif, anggaran habis) tetap
    meValue job asing seperti klaim mana pun; parkir hanya
    mengeluarkan mereka dari pilihan klaim tes ini.
    """
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import select, update

    from app.core.db import SessionLocal
    from app.models.job import Job

    exclude = [int(i) for i in exclude_ids if i]
    async with SessionLocal() as db:
        rows = list((await db.execute(select(Job.id, Job.run_after).where(
            Job.status == "pending",
            Job.id.not_in(exclude or [0])))).all())
        if rows:
            await db.execute(update(Job).where(
                Job.id.in_([r[0] for r in rows])).values(
                    run_after=datetime.now(UTC) + timedelta(hours=2)))
            await db.commit()
        return [(int(r[0]), r[1]) for r in rows]


async def unpark_pending_jobs(parked) -> None:
    """Kembalikan run_after job yang diparkir park_foreign_pending_jobs."""
    from sqlalchemy import update

    from app.core.db import SessionLocal
    from app.models.job import Job

    if not parked:
        return
    async with SessionLocal() as db:
        for job_id, run_after in parked:
            await db.execute(update(Job).where(Job.id == job_id).values(
                run_after=run_after))
        await db.commit()
