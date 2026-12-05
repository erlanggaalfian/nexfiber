"""Isolasi database tes: tes DB tidak pernah menyentuh database produksi.

Latar (2026-12-03): suite tes yang dijalankan di server dengan
NEXFIBER_CONFIG menunjuk config.ini produksi, sehingga tes DB menulis
seed (OLT r3_*, pengguna uji, job) langsung ke database produksi dan
cleanup yang kalah balapan dengan worker menyisakan polusi di dashboard.

Aturan di sini, dieksekusi sebelum modul tes mengimpor app:
- URL tes berasal dari NEXFIBER_TEST_DATABASE_URL bila di-set, selain itu
  diturunkan dari URL konfigurasi dengan akhiran "_test" pada nama DB.
- Nama DB tes wajib berakhiran "_test"; selain itu ditolak dan diturunkan.
- NEXFIBER_CONFIG dilepas supaya config.ini produksi tidak menimpa
  DATABASE_URL tes (init kwargs ini menang atas env di pydantic-settings).
- Database tes dibuat bila belum ada (bila pengguna DB berhak) dan
  dimigrasi `alembic upgrade head` sekali per proses. Bila Postgres tidak
  terjangkau, DATABASE_URL diarahkan ke DB yang tidak ada sehingga penjaga
  _db_up() di tes DB melewati tesnya dengan jujur, bukan menyentuh DB
  lain. Bila Postgres terjangkau tetapi migrasi gagal, itu cacat nyata
  (migrasi rusak): koleksi dihentikan keras dengan ekor keluaran alembic,
  bukan disamarkan jadi ratusan skip.
- Pool engine dibuang sebelum dan sesudah tiap tes (fixture di bawah):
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
    """Buat database tes bila belum ada; diam bila tidak berhak/sudah ada."""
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
            "alembic upgrade head gagal untuk database tes "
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
    "coroutine Connection._cancel was never awaited". Engine dibuat
    malas, jadi dispose pada tes non-DB tidak berbiaya berarti.
    """
    from app.core.db import engine

    await engine.dispose()
    yield
    await engine.dispose()


def reset_module_caches() -> None:
    """Kosongkan semua cache/keadaan modul service (putaran 57).

    Cache TTL di modul service (daftar device/faults ACS, hitungan
    stats dan probe rollup Graph Data, armada seri, derive TR-069,
    antarmuka OLT, sampel trafik LIVE, cooldown refresh IP, dan
    penghitung gagal login) hidup lintas tes dalam satu proses
    pytest. Tanpa reset terpusat, tes yang berjalan sesudah tes
    lain dalam jendela TTL yang sama bisa membaca keadaan tes
    sebelumnya: hitungan stats basi, probe rollup dari DB tes lain,
    atau login yang terkunci oleh kegagalan tes auth sebelumnya.
    Gejalanya kegagalan yang hanya muncul pada urutan suite penuh
    (flaky urutan suite putaran 56). Kunci per-transport/per-id
    mengurangi, tetapi tidak menghilangkan, tumpang tindih itu
    (kunci armada None dan probe per-kind dipakai bersama semua
    tes). Lock ikut dikosongkan: lock asyncio terikat event loop
    tes sebelumnya dan loop baru per tes membuatnya tidak sah.
    """
    from app.core import db as core_db
    from app.drivers import zte_c320
    from app.services import (
        auth_service,
        genieacs_service,
        graph_data_service,
        olt_service,
        onu_action_service,
        onu_traffic_service,
        tr069_service,
    )
    from app.worker import main as worker_main

    auth_service._fails.clear()
    genieacs_service._devices_cache.clear()
    genieacs_service._devices_locks.clear()
    genieacs_service._faults_cache.clear()
    genieacs_service._faults_locks.clear()
    graph_data_service._stats_count_cache.clear()
    graph_data_service._rollup_probe_cache.clear()
    graph_data_service._fleet_cache.clear()
    olt_service._interfaces_cache.clear()
    olt_service._interfaces_locks.clear()
    olt_service._uplink_parse_cache.clear()
    olt_service._probe_locks.clear()
    olt_service._probe_failure_at.clear()
    onu_action_service._refresh_ip_state.clear()
    onu_action_service._refresh_ip_locks.clear()
    onu_traffic_service._sample_cache.clear()
    onu_traffic_service._sample_locks.clear()
    onu_traffic_service._leaf_unsupported.clear()
    onu_traffic_service._live_cache.clear()
    onu_traffic_service._live_locks.clear()
    onu_traffic_service._live_prev.clear()
    tr069_service.clear_derive_cache()
    tr069_service._DERIVE_TASKS.clear()
    # Keadaan modul di luar service (putaran 60): kunci SNMP per
    # perangkat dan hitungan sesi CLI worker hidup lintas tes
    # (lock terikat loop tes sebelumnya, hitungan sesi bocor
    # membuat _other_cli_activity menjawab True palsu), dan cache
    # nama uplink driver berkunci host:port dengan TTL 600 detik
    # menyajikan nama port tes sebelumnya ke fake berhost sama.
    core_db._snmp_locks.clear()
    worker_main._cli_sessions.clear()
    zte_c320._UPLINK_NAMES_CACHE.clear()


@pytest.fixture(autouse=True)
def _fresh_module_caches():
    """Reset cache modul di sekitar tiap tes (lihat reset_module_caches)."""
    reset_module_caches()
    yield
    reset_module_caches()
