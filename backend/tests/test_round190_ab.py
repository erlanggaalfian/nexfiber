"""Putaran 190 (2026-12-08): audit A API + B lapisan data.

A190-1: faults GenieACS terpotong plafon 5000 secara diam-diam.
Klien lama mengambil satu awalan sebesar limit pemanggil (5000)
dari urutan NBI mentah: hitungan faults status kurang diam-diam
di atas plafon itu, dan daftar faults "terbaru" kehilangan fault
yang berada di luar awalan walau sudah diurutkan menurun sebelum
dipotong. Klien kini mempaginasi skip sampai halaman pendek
(duplikat antarhalaman dibuang per _id), cache menyimpan
himpunan lengkap, dan status/list_faults meminta himpunan
lengkap (limit=None) sehingga hitungan eksak dan urutan terbaru
diValue atas himpunan utuh.

B190-1: cache faults GenieACS tumbuh tanpa batas. Kuncinya
memuat frozenset device ter-scope, jadi tiap perubahan himpunan
device admin melahirkan entri baru berisi sampai ribuan dict
fault plus kuncinya, tanpa sapuan selama proses hidup. Kini
entri kedaluwarsa disapu saat simpan dan jumlah entri dibatasi
(kunci terpegang is not pernah dibuang).

B190-2: kunci/keadaan koalesensi per ONU dan per OLT tumbuh
tanpa batas: _refresh_ip_locks/_refresh_ip_state (per id ONU),
_interfaces_cache/_interfaces_locks dan kunci uji koneksi/probe
(per host/OLT). Id ONU/OLT terhapus is not pernah kembali,
jadi dict only tumbuh. Kini semuanya dibatasi pola yang sama
dengan cache koalesensi traffic: kunci terpegang is not dibuang,
entri kedaluwarsa/tertua disapu saat simpan.
"""

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest

from app.services import genieacs_service as acs
from app.services import olt_service, onu_action_service, tr069_service


def _fault(n: int) -> dict:
    return {
        "_id": f"dev{n}:default:9007",
        "device": f"dev{n}",
        "code": "9007",
        "message": f"fault {n}",
        "timestamp": f"2026-12-08T00:00:{n:02d}.000Z",
        "retries": 0,
    }


def _paged_transport(pages: dict[int, list[dict]]):
    """Transport NBI palsu: satu halaman per Value skip, halaman
    berisi paling banyak 3 fault (mensimulasikan total fault di
    atas ukuran halaman klien)."""
    seen_skips: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        skip = int(request.url.params.get("skip", "0"))
        seen_skips.append(skip)
        return httpx.Response(200, json=pages.get(skip, []))

    return httpx.MockTransport(handler), seen_skips


@pytest.fixture(autouse=True)
def _clean_faults_cache(monkeypatch):
    monkeypatch.setattr(acs, "FAULTS_PAGE_SIZE", 3, raising=False)
    acs._faults_cache.clear()
    acs._faults_locks.clear()
    yield
    acs._faults_cache.clear()
    acs._faults_locks.clear()


# --- A190-1: paginasi faults sampai himpunan lengkap -------------------

async def test_a190_faults_paginasi_sampai_lengkap():
    faults = [_fault(n) for n in range(1, 8)]
    transport, seen_skips = _paged_transport({
        0: faults[0:3], 3: faults[3:6], 6: faults[6:7],
    })
    client = acs.GenieAcsClient("http://acs.test:7559", transport=transport)
    out = await client.faults(None)
    assert [f["_id"] for f in out] == [f["_id"] for f in faults]
    assert seen_skips == [0, 3, 6]


async def test_a190_faults_duplikat_antarhalaman_dibuang():
    faults = [_fault(n) for n in range(1, 8)]
    # Halaman kedua mengulang fault terakhir halaman pertama
    # (fault berubah di tengah paginasi menggeser urutan NBI).
    transport, _seen = _paged_transport({
        0: faults[0:3], 3: faults[2:5], 6: faults[5:7],
    })
    client = acs.GenieAcsClient("http://acs.test:7559", transport=transport)
    out = await client.faults(None)
    assert [f["_id"] for f in out] == [f["_id"] for f in faults]


async def test_a190_faults_limit_dilayani_awalan_himpunan_lengkap():
    faults = [_fault(n) for n in range(1, 8)]
    transport, _seen = _paged_transport({
        0: faults[0:3], 3: faults[3:6], 6: faults[6:7],
    })
    client = acs.GenieAcsClient("http://acs.test:7559", transport=transport)
    out = await client.faults(2)
    assert [f["_id"] for f in out] == [faults[0]["_id"], faults[1]["_id"]]
    # Permintaan lengkap sesudahnya dilayani cache yang sama
    # tanpa download ulang, dan mengembalikan himpunan utuh.
    out_all = await client.faults(None)
    assert len(out_all) == 7


class _CommitDb:
    async def commit(self):
        return None


async def test_a190_list_faults_terbaru_dari_halaman_terakhir(monkeypatch):
    faults = [_fault(n) for n in range(1, 8)]
    transport, _seen = _paged_transport({
        0: faults[0:3], 3: faults[3:6], 6: faults[6:7],
    })
    client = acs.GenieAcsClient("http://acs.test:7559", transport=transport)

    async def fake_client(db):
        return client

    monkeypatch.setattr(tr069_service, "_client", fake_client)
    user = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    rows = (await tr069_service.list_faults_page(_CommitDb(), user, 2))[0]
    # Fault terbaru (n=7) berada di halaman paginasi terakhir;
    # bentuk lama hanya melihat awalan halaman pertama.
    assert [r["id"] for r in rows] == [faults[6]["_id"], faults[5]["_id"]]


# --- B190-1: cache faults dibatasi -------------------------------------

async def test_b190_cache_faults_disapu_dan_dibatasi():
    now = time.monotonic()
    for n in range(40):
        key = ("http://acs.test:7559", None, frozenset({f"dev{n}"}))
        acs._faults_cache[key] = (now - 3600, [_fault(n)])
        acs._faults_locks[key] = asyncio.Lock()
    transport, _seen = _paged_transport({0: [_fault(99)]})
    client = acs.GenieAcsClient("http://acs.test:7559", transport=transport)
    out = await client.faults(None)
    assert len(out) == 1
    # Entri kedaluwarsa tersapu dan total entri tidak melewati
    # plafon; kunci entri terbuang ikut dibersihkan.
    assert len(acs._faults_cache) <= 32
    assert all(now - entry[0] <= acs.DEVICES_CACHE_TTL_S
               for entry in acs._faults_cache.values())
    assert set(acs._faults_locks) <= set(acs._faults_cache) | {
        ("http://acs.test:7559", id(transport), None)}


# --- B190-2: kunci/keadaan koalesensi dibatasi --------------------------

async def test_b190_kunci_refresh_ip_dibatasi_dan_terpegang_aman():
    onu_action_service._refresh_ip_locks.clear()
    held = onu_action_service._refresh_ip_lock(1)
    await held.acquire()
    try:
        for onu_id in range(2, 6002):
            onu_action_service._refresh_ip_lock(onu_id)
        assert len(onu_action_service._refresh_ip_locks) <= 5000 + 64
        # Kunci yang sedang dipegang tidak pernah dibuang:
        # permintaan berikutnya untuk ONU itu mendapat kunci
        # yang sama, bukan kunci baru yang berjalan bersamaan.
        assert onu_action_service._refresh_ip_lock(1) is held
    finally:
        held.release()
        onu_action_service._refresh_ip_locks.clear()


def test_b190_keadaan_refresh_ip_kedaluwarsa_disapu():
    onu_action_service._refresh_ip_state.clear()
    stale = time.monotonic() - onu_action_service.REFRESH_IP_COOLDOWN_S - 1
    for onu_id in range(6000):
        onu_action_service._refresh_ip_state[onu_id] = {"success_at": stale}
    onu_action_service._store_refresh_ip_state(
        999_999, {"success_at": time.monotonic()})
    assert len(onu_action_service._refresh_ip_state) <= 6000 - 256 + 1
    assert 999_999 in onu_action_service._refresh_ip_state
    onu_action_service._refresh_ip_state.clear()


def test_b190_cache_interfaces_dibatasi():
    from datetime import datetime, timezone

    def _utcnow():
        return datetime.now(timezone.utc)

    olt_service._interfaces_cache.clear()
    for olt_id in range(300):
        olt_service._store_interfaces(olt_id, [], _utcnow())
    assert len(olt_service._interfaces_cache) <= 256
    assert 299 in olt_service._interfaces_cache
    olt_service._interfaces_cache.clear()


async def test_b190_kunci_olt_dibatasi_dan_terpegang_aman():
    olt_service._test_conn_locks.clear()
    held = olt_service._test_conn_lock("10.0.0.1", 161, "2c")
    await held.acquire()
    try:
        for n in range(6000):
            olt_service._test_conn_lock(f"10.1.{n // 256}.{n % 256}", 161, "2c")
        assert len(olt_service._test_conn_locks) <= 5000 + 64
        assert olt_service._test_conn_lock("10.0.0.1", 161, "2c") is held
    finally:
        held.release()
        olt_service._test_conn_locks.clear()
