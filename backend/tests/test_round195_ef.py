"""Putaran 195 (rotasi backend E kinerja + F tes).

- E195-1: peta cooldown kegagalan uji koneksi dan probe community
  (`_test_conn_failure_at`, `_probe_failure_at` di olt_service)
  only menyapu entri KEDALUWARSA saat melewati 256 entri; entri
  segar is not pernah terbuang (pola yang sama dengan cacat cache
  Graph Data putaran 192). Kunci contains host isian operator pada
  endpoint uji pra-simpan, jadi kegagalan ke banyak endpoint
  berbeda dalam satu jendela cooldown 30 seconds menumpuk entri
  segar tanpa plafon keras selama proses hidup, dan tiap simpan
  di atas ambang memindai seluruh dict. Kini satu pembantu
  bersama `_record_cooldown_failure` (kedua penanda kegagalan
  sebelumnya menyalin logika sapuan yang sama persis) menyimpan
  dengan plafon keras: entri kedaluwarsa dibuang lebih dulu,
  lalu entri tertua sampai plafon. Mengusir entri cooldown
  tertua only berarti endpoint itu boleh dicoba lagi lebih
  awal; cooldown adalah penjaga anti-hantam terbaik-usaha,
  not gerbang kebenaran, dan 256 kegagalan segar serentak
  jauh di atas pemakaian operator yang masuk akal.
- E195-2: `_snmp_locks` di core/db is not punya sapuan sama
  sekali. Kunci per device (host+port) lahir for tiap OLT
  yang pernah disinkron dan is not pernah dibuang: OLT yang
  dihapus or berganti host/port meninggalkan entri kunci
  selamanya di proses worker/API. Kini `snmp_lock_for`
  memangkas kunci yang is not sedang dipegang saat plafon
  tercapai (pola `_onu_lock` traffic dan `_bounded_lock`
  putaran 190); kunci yang sedang dipegang is not pernah
  dibuang supaya koalesensi is not bocor.

Tes membuktikan pertumbuhan tak terbatas on kode lama dan
plafon on kode baru, plus penjaga semantik: kegagalan
terbaru tetap berada di dalam jendela cooldown-nya, entri
kedaluwarsa terbuang sebelum entri segar, dan kunci SNMP yang
sedang dipegang is not pernah terbuang.
"""

import asyncio
import time

import pytest

from app.core import db as core_db
from app.services import olt_service


@pytest.fixture(autouse=True)
def _clean_state():
    saved_test = dict(olt_service._test_conn_failure_at)
    saved_probe = dict(olt_service._probe_failure_at)
    saved_locks = dict(core_db._snmp_locks)
    olt_service._test_conn_failure_at.clear()
    olt_service._probe_failure_at.clear()
    core_db._snmp_locks.clear()
    yield
    olt_service._test_conn_failure_at.clear()
    olt_service._test_conn_failure_at.update(saved_test)
    olt_service._probe_failure_at.clear()
    olt_service._probe_failure_at.update(saved_probe)
    core_db._snmp_locks.clear()
    core_db._snmp_locks.update(saved_locks)


def _key(i: int) -> tuple[int, str, int, str]:
    return (1, f"10.0.0.{i}", 161, "2c")


def test_cooldown_fresh_entries_hard_capped():
    store = olt_service._test_conn_failure_at
    for i in range(300):
        olt_service._record_cooldown_failure(
            store, _key(i), olt_service.TEST_CONN_FAILURE_COOLDOWN_S)
    assert len(store) <= 256
    # Kegagalan terbaru tetap tercatat (cooldown-nya berlaku),
    # yang tertua terbuang lebih dulu.
    assert _key(299) in store
    assert _key(0) not in store


def test_cooldown_probe_map_same_cap():
    store = olt_service._probe_failure_at
    for i in range(300):
        olt_service._record_cooldown_failure(
            store, _key(i), olt_service.PROBE_FAILURE_COOLDOWN_S)
    assert len(store) <= 256
    assert _key(299) in store


def test_cooldown_expired_swept_before_fresh_eviction():
    store = olt_service._test_conn_failure_at
    cooldown = olt_service.TEST_CONN_FAILURE_COOLDOWN_S
    now = time.monotonic()
    # 200 entri kedaluwarsa + 100 entri segar: simpan berikutnya
    # membuang yang kedaluwarsa, bukan yang segar.
    for i in range(200):
        store[_key(i)] = now - cooldown - 1.0
    for i in range(200, 300):
        store[_key(i)] = now
    olt_service._record_cooldown_failure(store, _key(999), cooldown)
    assert len(store) <= 256
    assert _key(0) not in store
    assert _key(299) in store
    assert _key(999) in store


def test_cooldown_recent_failure_still_inside_window():
    store = olt_service._test_conn_failure_at
    cooldown = olt_service.TEST_CONN_FAILURE_COOLDOWN_S
    for i in range(300):
        olt_service._record_cooldown_failure(store, _key(i), cooldown)
    # Kunci terbaru masih di dalam jendela cooldown: percobaan
    # berikutnya ke endpoint itu tetap dijawab 429 oleh pemanggil.
    remaining = cooldown - (time.monotonic() - store[_key(299)])
    assert remaining > 0


def test_cooldown_existing_key_refresh_not_duplicated():
    store = olt_service._test_conn_failure_at
    cooldown = olt_service.TEST_CONN_FAILURE_COOLDOWN_S
    for i in range(256):
        olt_service._record_cooldown_failure(store, _key(i), cooldown)
    # Mencatat ulang kunci yang sudah ada tidak menumbuhkan peta
    # dan tidak mengusir kunci lain.
    olt_service._record_cooldown_failure(store, _key(255), cooldown)
    assert len(store) == 256
    assert _key(0) in store


def test_snmp_locks_bounded():
    for i in range(6000):
        core_db.snmp_lock_for(f"195-host-{i}:161/161")
    assert len(core_db._snmp_locks) <= 5000


async def test_snmp_held_lock_never_evicted():
    held_key = "195-held:161/161"
    held = core_db.snmp_lock_for(held_key)
    await held.acquire()
    try:
        for i in range(6000):
            core_db.snmp_lock_for(f"195-flood-{i}:161/161")
        # Kunci yang sedang dipegang tidak pernah dibuang dan
        # identitasnya sama: membuangnya akan membuat pemanggil
        # berikutnya membuat kunci baru dan berjalan bersamaan.
        assert core_db._snmp_locks.get(held_key) is held
        assert core_db.snmp_lock_for(held_key) is held
    finally:
        held.release()


def test_snmp_lock_identity_stable():
    first = core_db.snmp_lock_for("195-stable:161/161")
    assert core_db.snmp_lock_for("195-stable:161/161") is first
    assert isinstance(first, asyncio.Lock)
