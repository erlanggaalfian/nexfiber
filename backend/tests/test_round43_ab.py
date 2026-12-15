"""Putaran 43 rotasi A (API) + B (lapisan data).

- B1: halaman pending Unconfigured dipilih sebagai subquery id-saja
  (id + first_seen_at + total window); join tampilan PonPort/nama OLT
  only menyentuh baris halaman. Paginasi, total, anti-join serial
  terdaftar, saringan OLT nonaktif, dan scope is not berubah.
- B2: kategori Logs adalah kolom generated dari action (migrasi
  e2130a000016); paritasnya dengan category_of dikunci di Postgres
  nyata, dan filter kategori repo mengembalikan tepat himpunannya.
- F1/A: scope TR-069 dua Admin di DB nyata: Admin lain menjawab 404
  on detail dan aksi TR-069 ONU di luar cakupannya, User biasa
  403, pemilik 200/202.
- A: limit faults TR-069 divalidasi Query (422), not clamp diam.
- Regresi 2026-12-02: rx_power_dbm Decimal terserialisasi sebagai
  angka JSON, not string.
"""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.rbac import scope_olt_ids
from app.core.security import create_access_token
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.repositories import activity_log_repo, onu_repo
from app.schemas.activity_log import category_of
from app.schemas.onu import OnuRow


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True})).lower()


def _user(tag: str, role: str, admin_id: int | None = None) -> User:
    return User(username=f"r43_{tag}_{role}", full_name=tag,
                password_hash="x", role=role, admin_id=admin_id)


def _olt(tag: str, owner_id: int, n: int, active: bool = True) -> Olt:
    return Olt(name=f"r43_{tag}_{n}", host="192.0.2.43", vendor="zte",
               model="C320", cli_username="x", cli_password_enc=b"x",
               snmp_community_enc=b"x", owner_id=owner_id,
               pon_port_count=16, is_active=active,
               cli_port=20000 + int(tag, 16) % 20000 + n)


def _auth(u: User) -> dict:
    return {"Authorization": f"Bearer {create_access_token(u.id, u.role)}"}


# ------------------------------------------------------------- B1 pending

def test_pending_page_subquery_is_id_only():
    # Putaran 159: halaman+total menjadi CTE atas himpunan terfilter
    # termaterialisasi (anti-join dinilai sekali); sifat halaman
    # id-saja putaran 43 dipertahankan.
    filtered_cte = onu_repo._pending_filtered_cte(None, None)
    page_cte = onu_repo._pending_page_cte(filtered_cte, 10, 0)
    total_cte = onu_repo._pending_total_cte(filtered_cte)
    page_sql = _sql(select(page_cte))
    # CTE halaman hanya membaca unconfigured_onus + saringan Olt:
    # tanpa join tampilan PonPort dan tanpa kolom tampilan pending.
    assert "pon_ports" not in page_sql
    assert "exists" in page_sql  # anti-join serial terdaftar
    assert "is_active" in page_sql
    assert "materialized" in page_sql  # saringan dinilai sekali
    assert "over" not in page_sql  # bukan total window lagi
    filtered_select = page_sql.split("filtered as materialized")[1]
    select_list = filtered_select.split("from")[0]
    assert "serial_number" not in select_list
    assert "onu_type" not in select_list
    rows_sql = _sql(onu_repo._pending_rows_stmt(page_cte, total_cte))
    assert "pon_ports" in rows_sql  # slot/port hanya untuk baris halaman
    count_sql = _sql(onu_repo._pending_count_stmt(None, None))
    assert "pon_ports" not in count_sql


async def test_pending_pagination_walks_all_rows_once():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        admin = _user(tag + "a", "admin")
        other = _user(tag + "b", "admin")
        db.add_all([admin, other])
        await db.flush()
        olt = _olt(tag, admin.id, 1)
        olt_off = _olt(tag, admin.id, 2, active=False)
        olt_other = _olt(tag, other.id, 3)
        db.add_all([olt, olt_off, olt_other])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        pon_off = PonPort(olt_id=olt_off.id, slot=1, port=1)
        pon_other = PonPort(olt_id=olt_other.id, slot=1, port=1)
        db.add_all([pon, pon_off, pon_other])
        await db.flush()
        # Serial terdaftar: pending-nya tidak ditawarkan (anti-join).
        db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                   serial_number=f"R43{tag}REG", config_state="success"))
        # Lima pending sah; tiga berbagi first_seen_at yang sama
        # (tiebreaker id menentukan urutan halaman).
        serials = [f"R43{tag}P{i}" for i in range(5)]
        for i, serial in enumerate(serials):
            seen = now if i < 3 else now + timedelta(minutes=i)
            db.add(UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                                   serial_number=serial,
                                   first_seen_at=seen, last_seen_at=seen))
        db.add(UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                               serial_number=f"R43{tag}REG",
                               first_seen_at=now, last_seen_at=now))
        # Pending OLT nonaktif dan OLT Admin lain: tidak tampil.
        db.add(UnconfiguredOnu(olt_id=olt_off.id, pon_port_id=pon_off.id,
                               serial_number=f"R43{tag}OFF",
                               first_seen_at=now, last_seen_at=now))
        db.add(UnconfiguredOnu(olt_id=olt_other.id, pon_port_id=pon_other.id,
                               serial_number=f"R43{tag}OTH",
                               first_seen_at=now, last_seen_at=now))
        await db.commit()
        ids = (admin.id, other.id, olt.id, olt_off.id, olt_other.id)
    try:
        scope = scope_olt_ids(admin)
        async with SessionLocal() as db:
            walked: list[str] = []
            offset = 0
            while True:
                rows, total = await onu_repo.list_pending_with_total(
                    db, None, scope, limit=2, offset=offset)
                assert total == 5
                if not rows:
                    break
                walked.extend(r[0].serial_number for r in rows)
                offset += 2
            # Setiap baris tepat sekali, urutan first_seen_at lalu id.
            assert walked == serials
            # Halaman kosong di offset jauh: total tetap jujur (baris
            # ber-pending NULL dari LEFT JOIN CTE total, putaran 159).
            rows, total = await onu_repo.list_pending_with_total(
                db, None, scope, limit=2, offset=100)
            assert rows == [] and total == 5
            # Filter per OLT dan count-only sepakat dengan daftar.
            rows, total = await onu_repo.list_pending_with_total(
                db, olt.id, scope, limit=100)
            assert total == 5 and len(rows) == 5
            assert await onu_repo.count_pending_filtered(db, None, scope) == 5
            # Baris halaman membawa nama OLT + slot/port tampilan.
            assert rows[0][1] == olt.name and rows[0][2:] == (1, 1)
    finally:
        async with SessionLocal() as db:
            olt_ids = [ids[2], ids[3], ids[4]]
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.olt_id.in_(olt_ids)))
            await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(olt_ids)))
            await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
            await db.execute(delete(User).where(User.id.in_([ids[0], ids[1]])))
            await db.commit()


# ---------------------------------------------------- B2 kategori generated

_CATEGORY_ACTIONS = [
    "onu.authorize", "onu.reboot", "onu.delete", "onu.restore_factory",
    "onu.action.speed-profile", "onu.read_ip_host", "onu.update_info",
    "olt.create", "olt.delete", "olt.sync_all", "user.create",
    "user.delete", "user.login", "graph_data.delete", "vlan.create",
    "speed_profile.push", "olt", "user", "onu.deletex",
]


async def test_generated_category_parity_and_filter_pg():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        for action in _CATEGORY_ACTIONS:
            db.add(ActivityLog(created_at=now, action=action,
                               entity_type="test", entity_id=tag,
                               success=True))
        await db.commit()
    try:
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(ActivityLog.action, ActivityLog.category)
                .where(ActivityLog.entity_id == tag))).all()
            assert {a: c for a, c in rows} == {
                a: category_of(a) for a in _CATEGORY_ACTIONS}
            # Indeks kategori ada (migrasi e2130a000016).
            idx = await db.scalar(text(
                "SELECT indexname FROM pg_indexes WHERE "
                "indexname = 'ix_activity_logs_category_created'"))
            assert idx == "ix_activity_logs_category_created"
            # Filter kategori repo mengembalikan tepat himpunan category_of.
            for category in ("authorize", "reboot", "delete", "olt",
                             "user", "login", "service"):
                found, total = await activity_log_repo.search(
                    db, None, q=tag, olt_id=None, user_id=None,
                    category=category, since=None, until=None,
                    page=1, size=100)
                got = {r[0].action for r in found}
                expected = {a for a in _CATEGORY_ACTIONS
                            if category_of(a) == category}
                assert got == expected, f"{category}: {got} != {expected}"
                assert total == len(expected)
                # Kategori respons datang dari kolom generated.
                assert all(r[0].category == category for r in found)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.entity_id == tag))
            await db.commit()


# ------------------------------------------------- F1 scope TR-069 dua Admin

async def test_tr069_scope_two_admins_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        admin_a = _user(tag + "a", "admin")
        admin_b = _user(tag + "b", "admin")
        db.add_all([admin_a, admin_b])
        await db.flush()
        user_b = _user(tag + "u", "user", admin_b.id)
        olt = _olt(tag, admin_a.id, 1)
        db.add_all([user_b, olt])
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R43{tag}T69", config_state="success",
                  status="online", config_method="tr069")
        db.add(onu)
        await db.commit()
        onu_id, olt_id = onu.id, olt.id
        user_ids = [admin_a.id, admin_b.id, user_b.id]
    try:
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            # Admin lain: detail dan aksi TR-069 di luar cakupan = 404.
            detail_b = await c.get(f"/api/onus/{onu_id}/tr069",
                                   headers=_auth(admin_b))
            reboot_b = await c.post(
                f"/api/onus/{onu_id}/tr069/actions/reboot",
                headers=_auth(admin_b), json={})
            push_b = await c.post(
                f"/api/onus/{onu_id}/tr069/actions/push-profile",
                headers=_auth(admin_b), json={"profile_id": None})
            # User biasa di bawah Admin lain: gate manager = 403.
            detail_u = await c.get(f"/api/onus/{onu_id}/tr069",
                                   headers=_auth(user_b))
            # Pemilik: detail terbaca (ACS mati = acs_error jujur, tetap 200).
            detail_a = await c.get(f"/api/onus/{onu_id}/tr069",
                                   headers=_auth(admin_a))
            reboot_a = await c.post(
                f"/api/onus/{onu_id}/tr069/actions/reboot",
                headers=_auth(admin_a), json={"confirm": True})
            # Id tidak ada untuk pemilik: 404 yang sama bentuknya.
            missing_a = await c.get("/api/onus/999999999/tr069",
                                    headers=_auth(admin_a))

        assert detail_b.status_code == 404
        assert reboot_b.status_code == 404
        assert push_b.status_code == 404
        assert detail_u.status_code == 403
        assert detail_a.status_code == 200
        assert detail_a.json()["onu_id"] == onu_id
        assert detail_a.json()["serial_number"] == f"R43{tag}T69"
        assert reboot_a.status_code == 202
        assert reboot_a.json()["job_id"] > 0
        assert missing_a.status_code == 404
        assert set(missing_a.json()) == set(detail_b.json())
    finally:
        async with SessionLocal() as db:
            await db.execute(text("DELETE FROM jobs WHERE onu_id = :i"),
                             {"i": onu_id})
            await db.execute(delete(ActivityLog).where(
                ActivityLog.onu_id == onu_id))
            await db.execute(delete(Onu).where(Onu.id == onu_id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
            await db.execute(delete(Olt).where(Olt.id == olt_id))
            await db.execute(delete(User).where(User.id.in_(user_ids)))
            await db.commit()


# ------------------------------------------------------ A validasi faults

async def test_tr069_faults_limit_validated(monkeypatch):
    from app.core.deps import get_current_user
    from app.services import tr069_service as svc

    async def fake_faults(db, user, limit=50, offset=0):
        return [], 0

    monkeypatch.setattr(svc, "list_faults_page", fake_faults)
    admin = _user("f43", "admin")
    admin.id = 424242
    app.dependency_overrides[get_current_user] = lambda: admin
    try:
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as c:
            ok = await c.get("/api/settings/tr069/faults?limit=50")
            zero = await c.get("/api/settings/tr069/faults?limit=0")
            negative = await c.get("/api/settings/tr069/faults?limit=-5")
            huge = await c.get("/api/settings/tr069/faults?limit=201")
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    assert ok.status_code == 200 and ok.json() == []
    assert zero.status_code == 422
    assert negative.status_code == 422
    assert huge.status_code == 422


# --------------------------------- ketahanan URL NBI (temuan putaran 43)

async def test_acs_client_malformed_url_is_honest_error():
    from app.services.genieacs_service import AcsError, GenieAcsClient

    client = GenieAcsClient("http://127.0.0.1:99999")
    with pytest.raises(AcsError):
        await client.list_devices()
    health = await GenieAcsClient("http://127.0.0.1:99999").health()
    assert health["nbi_ok"] is False
    assert health["services"]["nbi"]["status"] == "down"


async def test_tr069_settings_reject_unusable_urls():
    from app.core.exceptions import ValidationAppError
    from app.services import tr069_service as svc

    class _Db:
        def __init__(self):
            self.added = []

        async def get(self, model, key):
            return None

        async def scalar(self, _stmt):
            # Putaran 276: get_settings membaca kolom value saja.
            return self.added[0].value if self.added else None

        def add(self, row):
            self.added.append(row)

        async def commit(self):
            pass

    user = _user("u43", "superadmin")
    user.id = 1
    for bad in ("http://127.0.0.1:99999", "http://", "ftp://acs:7559",
                "http://user:secret@127.0.0.1:7559", "127.0.0.1:7559"):
        with pytest.raises(ValidationAppError):
            await svc.update_settings(_Db(), {"nbi_url": bad}, user)
    ok = await svc.update_settings(
        _Db(), {"nbi_url": "http://127.0.0.1:7559"}, user)
    assert ok["nbi_url"] == "http://127.0.0.1:7559"


# ------------------------------------------- regresi Decimal sebagai string

def test_rx_decimal_serializes_as_json_number():
    row = OnuRow(id=1, serial_number="R43DEC", name=None, customer_name=None,
                 customer_id=None, olt_id=1, olt_name="O",
                 slot=1, port=1, onu_index=1, onu_type=None, status="online",
                 config_state="success", admin_state="enabled",
                 rx_power_dbm=Decimal("-23.50"),
                 olt_rx_power_dbm=Decimal("-24.00"),
                 download_profile_name=None, upload_profile_name=None,
                 vlan_number=None, zone_name=None, splitter_name=None,
                 last_seen_at=None, last_down_at=None, last_down_reason=None)
    payload = json.loads(row.model_dump_json())
    assert payload["rx_power_dbm"] == -23.5
    assert isinstance(payload["rx_power_dbm"], float)
    assert isinstance(payload["olt_rx_power_dbm"], float)
