"""Putaran 78 (E kinerja + F tes).

E1: subquery halaman attention_onus only membawa (id, peringkat, rx)
supaya pemindaian himpunan perhatian bisa index-only; kolom tampilan
dibaca lewat join PK for baris halaman saja. Urutan, total, dan
jenis perhatian is not berubah (paritas DB di bawah + tes lama
test_dashboard_sql).

E2: Dashboard menggabungkan dua pemindaian onus (agregat global
count_status_signal_attention + GROUP BY per OLT list_rows) menjadi
satu GROUP BY (olt_id, status, bucket); agregat global diturunkan
dari baris ber-OLT aktif dan hitungan per OLT diteruskan ke
list_rows. Paritas terhadap kedua fungsi lama dibuktikan di DB
nyata, termasuk OLT nonaktif yang menyumbang baris OLT tetapi
not agregat global.

E3: cache derive WAN TR-069 is not menyimpan password PPPoE dan
menyapu entri kedaluwarsa saat membesar, pola cache graph_data.

F: batas paginasi service for pending/jobs is rejected 422 sebelum
DB disentuh (celah tes area E: batas LIMIT daftar panas).
"""

import time
import uuid

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.rbac import scope_olt_ids
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import olt_repo, onu_repo
from app.services import job_service, onu_service, tr069_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- E2: turunan murni ----------------------------------------------------

_ROWS = [
    # (olt_id, status, bucket, n)
    (1, "online", "good", 10),
    (1, "online", "weak", 2),
    (1, "online", "critical", 1),
    (1, "los", "los", 3),
    (1, "offline", "los", 4),
    (1, "dying_gasp", "los", 1),
    (1, "unknown", "good", 5),
    (2, "online", "good", 7),   # OLT nonaktif: baris OLT saja
    (2, "los", "los", 6),
]


def test_per_olt_counts_from_grouped_rows():
    per_olt = onu_repo.per_olt_onu_counts(_ROWS)
    assert per_olt[1] == (26, 13, 3)
    assert per_olt[2] == (13, 7, 6)
    assert onu_repo.per_olt_onu_counts([]) == {}


def test_active_counts_exclude_inactive_olt_and_derive_kinds():
    by_status, by_signal, by_kind = onu_repo.active_dashboard_counts(
        _ROWS, {1})
    assert by_status == {"online": 13, "los": 3, "offline": 4,
                         "dying_gasp": 1, "unknown": 5}
    assert by_signal["good"] == 15
    assert by_signal["weak"] == 2
    assert by_signal["critical"] == 1
    assert by_signal["los"] == 8
    # los menang atas bucket; offline=down; dying_gasp=powerdown;
    # online critical/weak dari bucket; unknown+good bukan perhatian.
    assert by_kind == {"los": 3, "down": 4, "powerdown": 1,
                       "critical": 1, "weak": 2}
    # Tanpa OLT aktif: agregat global kosong, bukan hitungan semua.
    empty_status, empty_signal, empty_kind = \
        onu_repo.active_dashboard_counts(_ROWS, set())
    assert empty_status == {} and empty_kind == {}
    assert all(v == 0 for v in empty_signal.values())


# --- E3: cache derive -------------------------------------------------------

def test_derive_cache_strips_password_and_keeps_fields():
    tr069_service.clear_derive_cache()
    derived = {"onu_mode": "routing", "wan_mode": "pppoe",
               "pppoe_username": "pelanggan", "pppoe_password": "rahasia",
               "wan_ip_address": "192.0.2.10"}
    tr069_service._store_derive_cache(42, "dev-1", derived)
    stored = tr069_service._DERIVE_CACHE[42][2]
    assert "pppoe_password" not in stored
    assert stored["pppoe_username"] == "pelanggan"
    assert stored["wan_mode"] == "pppoe"
    # Dict pemanggil tidak diubah: adopsi pertama tetap membawa password.
    assert derived["pppoe_password"] == "rahasia"
    tr069_service.clear_derive_cache()


def test_derive_cache_sweeps_expired_when_large():
    tr069_service.clear_derive_cache()
    now = time.monotonic()
    old = now - tr069_service._DERIVE_TTL_S - 5
    for i in range(300):
        tr069_service._DERIVE_CACHE[i] = (old, "dev", {"wan_mode": "dhcp"})
    tr069_service._DERIVE_CACHE[9999] = (now, "dev", {"wan_mode": "pppoe"})
    tr069_service._store_derive_cache(10000, "dev", {"wan_mode": "dhcp"})
    assert 9999 in tr069_service._DERIVE_CACHE  # segar tidak tersapu
    assert 0 not in tr069_service._DERIVE_CACHE  # kedaluwarsa tersapu
    assert 10000 in tr069_service._DERIVE_CACHE
    tr069_service.clear_derive_cache()


# --- F: batas paginasi service sebelum DB -----------------------------------

class _ExplodingDb:
    """Sesi palsu yang meledak bila disentuh: gerbang paginasi wajib
    menolak sebelum query apa pun dieksekusi."""

    def __getattr__(self, name):
        raise AssertionError(f"DB disentuh lewat {name}")


async def test_pending_limit_gate_rejects_before_db():
    user = User(id=1, username="u", full_name="u", role="superadmin")
    with pytest.raises(ValidationAppError):
        await onu_service.list_pending_with_total(
            _ExplodingDb(), None, user, limit=1001)
    with pytest.raises(ValidationAppError):
        await onu_service.list_pending_with_total(
            _ExplodingDb(), None, user, limit=10, offset=-1)


async def test_jobs_limit_gate_rejects_before_db():
    with pytest.raises(ValidationAppError):
        await job_service.list_jobs_with_total(
            _ExplodingDb(), None, limit=201)
    with pytest.raises(ValidationAppError):
        (await job_service.list_jobs_with_total(
            _ExplodingDb(), None, limit=50, offset=1_000_001))[0]


# --- E1+E2: paritas DB nyata -------------------------------------------------

async def _seed_two_olts(tag: str):
    """Admin + OLT aktif + OLT nonaktif, ONU campuran status/rx."""
    async with SessionLocal() as db:
        admin = User(username=f"r78_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olts = []
        for suffix, active in (("a", True), ("b", False)):
            olt = Olt(name=f"r78_{tag}{suffix}", host="192.0.2.31",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      is_active=active,
                      cli_port=41000 + int(tag, 16) % 9000
                      + (0 if active else 1))
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            olts.append((olt, pon))
        specs = [("online", -20.0), ("online", -27.5), ("online", -30.0),
                 ("los", None), ("offline", None), ("dying_gasp", None),
                 ("power_off", None), ("unknown", -20.0)]
        onus = []
        for olt, pon in olts:
            for i, (status, rx) in enumerate(specs, start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=f"R78{tag}{olt.id}{i}",
                          status=status, rx_power_dbm=rx)
                db.add(onu)
                onus.append(onu)
        await db.flush()
        await db.commit()
    return admin, olts, onus


async def _cleanup(admin, olts, onus):
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id.in_([o.id for o in onus])))
        for olt, pon in olts:
            await db.execute(delete(PonPort).where(PonPort.id == pon.id))
            await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


async def test_dashboard_merged_counts_match_legacy_scans():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olts, onus = await _seed_two_olts(tag)
    try:
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            rows = await onu_repo.dashboard_counts_by_olt(db, scope)
            per_olt = onu_repo.per_olt_onu_counts(rows)
            active_ids = {olt.id for olt, _pon in olts if olt.is_active}
            merged = onu_repo.active_dashboard_counts(rows, active_ids)
            # Jalur lama: agregat atas cakupan aktif saja.
            from app.services.dashboard_service import _active_scope
            legacy = await onu_repo.count_status_signal_attention(
                db, _active_scope(admin))
            # Jalur lama list_rows (join+GROUP BY) vs hitungan pasokan.
            legacy_rows = await olt_repo.list_rows(db, scope)
            merged_rows = await olt_repo.list_rows(
                db, scope, onu_counts=per_olt)
        assert merged == legacy
        assert [(r[0].id, r[2], r[3], r[4]) for r in merged_rows] == \
            [(r[0].id, r[2], r[3], r[4]) for r in legacy_rows]
        # OLT nonaktif tetap tampil di baris OLT dengan hitungannya,
        # tetapi tidak menyumbang agregat global.
        inactive_id = next(olt.id for olt, _p in olts if not olt.is_active)
        assert per_olt[inactive_id] == (8, 3, 1)
        assert merged[0]["los"] == 1  # hanya OLT aktif
    finally:
        await _cleanup(admin, olts, onus)


async def test_attention_page_narrow_keeps_order_and_kinds():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olts, onus = await _seed_two_olts(tag)
    try:
        async with SessionLocal() as db:
            rows, total, by_kind = await onu_repo.attention_onus(
                db, scope_olt_ids(admin), limit=3)
            all_rows, total_all, _ = await onu_repo.attention_onus(
                db, scope_olt_ids(admin), limit=50)
        # Per OLT 6 perhatian (online sehat + unknown sehat gugur) x 2 OLT.
        assert total == total_all == 12
        assert by_kind == {"los": 2, "down": 2, "powerdown": 4,
                           "critical": 2, "weak": 2}
        assert [r["kind"] for r in rows] == ["los", "los", "down"]
        assert all(isinstance(r["rx_power_dbm"], float)
                   or r["rx_power_dbm"] is None for r in all_rows)
        assert all(r["status"] in
                   {"online", "offline", "los", "dying_gasp",
                    "power_off", "unknown"} for r in all_rows)
        # Halaman 3 adalah awalan halaman penuh (urutan deterministik).
        assert [r["onu_id"] for r in rows] == \
            [r["onu_id"] for r in all_rows[:3]]
    finally:
        await _cleanup(admin, olts, onus)
