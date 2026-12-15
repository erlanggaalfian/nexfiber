"""Putaran 112 area A (API) + B (lapisan data).

A1: klaim `sub` token dibaca ketat (token_user_id): bool/float tidak
lagi menyamar jadi user 1 lewat int() polos di deps, gerbang SSE,
dan validasi ulang stream.
A2: auth_service.login/setup menormalisasi username di service
(gerbang terakhir): ejaan huruf berbeda menemukan akun yang sama
dan berbagi kunci lockout yang sama; password/username not teks
dijawab 401/422, not 500.
B1: get_or_create_zone/get_or_create_splitter idempoten for nama
di atas 100 characters (kunci pencarian dari bentuk terpotong yang
sama seperti yang disimpan, pola get_or_create_onu_type), dan
identitas nama of splitter tanpa kode menyamakan strip dengan spasi
seperti ekspresi indeks uniknya.
B2: detail of splitter menyaring daftar ONU dengan scope_olt_ids
(pemilik or akses bersama), not Olt.owner_id saja; onu_count
tetap hitungan fisik global for bar kapasitas/tombol hapus.

Tes berlabel DB nyata butuh PostgreSQL dan dilewati lokal bila tidak
terjangkau; induk menjalankannya di server saat deploy.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import jwt
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, text

from app.core.config import settings
from app.core.db import SessionLocal, engine
from app.core.exceptions import UnauthorizedError, ValidationAppError
from app.core.payload_int import BIGINT_MAX
from app.core.security import hash_password, token_user_id
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.services import auth_service, master_data_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _require_db() -> None:
    if not await _db_up():
        pytest.skip("Postgres unreachable")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


# --- A1: token_user_id -------------------------------------------------------


def test_token_user_id_bentuk_sah():
    assert token_user_id({"sub": "5"}) == 5
    assert token_user_id({"sub": 5}) == 5
    assert token_user_id({"sub": str(BIGINT_MAX)}) == BIGINT_MAX


def test_token_user_id_menolak_bool_float_dan_raksasa():
    # int(True) == 1 dan int(1.9) == 1 pada bentuk lama: klaim bukan
    # id sah tidak boleh menyamar jadi pengguna 1.
    assert token_user_id({"sub": True}) is None
    assert token_user_id({"sub": 1.9}) is None
    assert token_user_id({"sub": "1.9"}) is None
    assert token_user_id({"sub": "9" * 5000}) is None
    assert token_user_id({"sub": str(BIGINT_MAX + 1)}) is None
    assert token_user_id({"sub": 0}) is None
    assert token_user_id({"sub": -3}) is None
    assert token_user_id({"sub": "bukan-angka"}) is None
    assert token_user_id({}) is None
    assert token_user_id({"sub": None}) is None


async def test_deps_menolak_token_sub_bool_401():
    from app.core.deps import _user_from_token

    forged = jwt.encode(
        {"sub": True, "exp": datetime.now(UTC) + timedelta(minutes=5)},
        settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    with pytest.raises(HTTPException) as exc:
        await _user_from_token(SimpleNamespace(), forged)
    assert exc.value.status_code == 401


# --- A2: login/setup normalisasi di service ----------------------------------


async def test_setup_menormalisasi_username_dan_menolak_bukan_teks(monkeypatch):
    captured = {}

    async def fake_flush():
        captured["user"].id = 777

    db = SimpleNamespace(
        execute=AsyncMock(),
        add=lambda user: captured.__setitem__("user", user),
        flush=fake_flush,
        commit=AsyncMock(),
    )
    monkeypatch.setattr(auth_service, "needs_setup", AsyncMock(return_value=True))
    monkeypatch.setattr(auth_service, "log_activity", AsyncMock())
    token = await auth_service.setup(db, "  Budi.Santoso ", "Budi Santoso",
                                     "sandi-uji-112")
    assert isinstance(token, str) and token
    assert captured["user"].username == "budi.santoso"
    assert captured["user"].full_name == "Budi Santoso"

    # Nilai tak sah ditolak 422 di service sebelum menyentuh DB.
    for username, full_name, password in (
            ("ab", "Name", "sandi-uji-112"),
            ("budi!", "Name", "sandi-uji-112"),
            (None, "Name", "sandi-uji-112"),
            ("budi", "   ", "sandi-uji-112"),
            ("budi", "Name", 12345),
            ("budi", "Name", "")):
        with pytest.raises(ValidationAppError):
            await auth_service.setup(db, username, full_name, password)


async def test_login_normalisasi_dan_lockout_berbagi_kunci_db():
    await _require_db()
    tag = _tag()
    username = f"r112{tag}"
    ip = "203.0.113.112"
    user_id = None
    try:
        async with SessionLocal() as db:
            user = User(username=username, full_name=tag,
                        password_hash=hash_password("sandi-uji-112"),
                        role="admin", is_active=True)
            db.add(user)
            await db.flush()
            user_id = user.id
            await db.commit()
        async with SessionLocal() as db:
            # Ejaan huruf + spasi tepi berbeda menemukan akun yang sama.
            token = await auth_service.login(
                db, f"  {username.upper()} ", "sandi-uji-112", ip)
            assert isinstance(token, str) and token
        async with SessionLocal() as db:
            # Password bukan teks: 401 generik, bukan TypeError 500.
            with pytest.raises(UnauthorizedError):
                await auth_service.login(db, username, 12345, ip)
            with pytest.raises(UnauthorizedError):
                await auth_service.login(db, None, "sandi-uji-112", ip)
        # Kegagalan dengan ejaan berbeda menumpuk pada kunci lockout
        # yang sama: 1 gagal di atas + 4 di sini = 5 = terkunci.
        for variant in (username, username.upper(), f" {username} ",
                        username.capitalize()):
            async with SessionLocal() as db:
                with pytest.raises(UnauthorizedError):
                    await auth_service.login(db, variant, "sandi-salah", ip)
        async with SessionLocal() as db:
            with pytest.raises(auth_service.TooManyAttempts):
                await auth_service.login(db, username, "sandi-uji-112", ip)
    finally:
        auth_service._fails.pop((ip, username), None)
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                (ActivityLog.user_id == user_id)
                | (ActivityLog.entity_id == username)
                | ((ActivityLog.entity_id == "")
                   & (ActivityLog.action == "user.login"))))
            await db.execute(delete(User).where(User.id == user_id))
            await db.commit()


# --- B1: get_or_create idempoten nama panjang ---------------------------------


def test_splitter_name_key_strip_sama_dengan_spasi():
    key = master_data_service._splitter_name_key
    assert key("ODC-Utara") == key("ODC Utara") == key("odc_utara")
    assert master_data_service.splitter_key("ODC-Utara", 3) == \
        master_data_service.splitter_key("ODC Utara", 3)


async def test_get_or_create_zone_nama_panjang_idempoten_db():
    await _require_db()
    tag = _tag()
    long_name = ("Kecamatan Selogiri " * 10).strip() + f" {tag}"
    assert len(long_name) > 100
    owner_id = None
    zone_id = None
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r112{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(owner)
            await db.flush()
            owner_id = owner.id
            first = await master_data_service.get_or_create_zone(
                db, owner_id, long_name)
            assert first is not None and len(first.name) <= 100
            zone_id = first.id
            # Panggilan kedua (varian garis bawah) menemukan baris
            # yang sama, bukan menabrak indeks unik lalu raise.
            second = await master_data_service.get_or_create_zone(
                db, owner_id, long_name.replace(" ", "_"))
            assert second is not None and second.id == zone_id
            found = await master_data_service.get_or_create_zone(
                db, owner_id, long_name, create=False)
            assert found is not None and found.id == zone_id
            await db.commit()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Zone).where(Zone.id == zone_id))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()


async def test_get_or_create_splitter_nama_panjang_dan_strip_db():
    await _require_db()
    tag = _tag()
    long_name = "ODC Utara " + ("Wonogiri " * 15) + tag
    assert len(long_name) > 100
    owner_id = None
    zone_id = None
    splitter_id = None
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r112{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(owner)
            await db.flush()
            owner_id = owner.id
            zone = Zone(owner_id=owner_id, name=f"z112-{tag}")
            db.add(zone)
            await db.flush()
            zone_id = zone.id
            first = await master_data_service.get_or_create_splitter(
                db, long_name, zone_id=zone_id, olt_id=None)
            assert first is not None and len(first.name) <= 100
            splitter_id = first.id
            second = await master_data_service.get_or_create_splitter(
                db, long_name, zone_id=zone_id, olt_id=None)
            assert second is not None and second.id == splitter_id
            # Varian strip adalah splitter yang sama menurut indeks
            # unik: ditemukan, bukan insert kedua yang ditolak indeks.
            dash = await master_data_service.get_or_create_splitter(
                db, long_name.replace("ODC Utara", "ODC-Utara"),
                zone_id=zone_id, olt_id=None)
            assert dash is not None and dash.id == splitter_id
            await db.commit()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Splitter).where(Splitter.id == splitter_id))
            await db.execute(delete(Zone).where(Zone.id == zone_id))
            await db.execute(delete(User).where(User.id == owner_id))
            await db.commit()


# --- B2: detail splitter memakai scope bersama ---------------------------------


async def test_detail_splitter_onu_olt_bersama_tampil_db():
    await _require_db()
    tag = _tag()
    ids = SimpleNamespace(user_ids=[], olt_ids=[], pon_ids=[], onu_ids=[],
                          zone_ids=[], splitter_ids=[])
    try:
        async with SessionLocal() as db:
            admin_a = User(username=f"r112a{tag}", full_name=tag,
                           password_hash="x", role="admin", is_active=True)
            admin_c = User(username=f"r112c{tag}", full_name=tag,
                           password_hash="x", role="admin", is_active=True)
            superadmin = User(username=f"r112s{tag}", full_name=tag,
                              password_hash="x", role="superadmin",
                              is_active=True)
            db.add_all([admin_a, admin_c, superadmin])
            await db.flush()
            ids.user_ids = [admin_a.id, admin_c.id, superadmin.id]
            zone = Zone(owner_id=admin_a.id, name=f"z112-{tag}")
            db.add(zone)
            await db.flush()
            ids.zone_ids = [zone.id]
            splitter = Splitter(name=f"sp112-{tag}", zone_id=zone.id,
                                type="odp", ratio="1:16", capacity=16)
            db.add(splitter)
            await db.flush()
            ids.splitter_ids = [splitter.id]
            olts = []
            for suffix in ("b", "x"):
                olt = Olt(name=f"r112{suffix}{tag}", host="192.0.2.112",
                          vendor="zte", model="C320", cli_username="x",
                          cli_password_enc=b"x", snmp_community_enc=b"x",
                          owner_id=admin_c.id, pon_port_count=16,
                          cli_port=20000 + uuid.uuid4().int % 40000)
                db.add(olt)
                await db.flush()
                pon = PonPort(olt_id=olt.id, slot=1, port=1)
                db.add(pon)
                await db.flush()
                ids.olt_ids.append(olt.id)
                ids.pon_ids.append(pon.id)
                olts.append((olt, pon))
            # OLT pertama dibagikan ke Admin A; kedua tidak.
            db.add(OltAccess(user_id=admin_a.id, olt_id=olts[0][0].id))
            onus = [
                Onu(olt_id=olts[0][0].id, pon_port_id=olts[0][1].id,
                    onu_index=1, serial_number=f"R112{tag}B1",
                    status="online", config_state="success",
                    splitter_id=splitter.id, splitter_port=1),
                Onu(olt_id=olts[1][0].id, pon_port_id=olts[1][1].id,
                    onu_index=1, serial_number=f"R112{tag}X1",
                    status="online", config_state="success",
                    splitter_id=splitter.id, splitter_port=2),
            ]
            db.add_all(onus)
            await db.flush()
            ids.onu_ids = [o.id for o in onus]
            splitter_id = splitter.id
            admin_a_ns = SimpleNamespace(id=admin_a.id, role="admin",
                                         admin_id=None)
            superadmin_ns = SimpleNamespace(id=superadmin.id,
                                            role="superadmin", admin_id=None)
            await db.commit()
        async with SessionLocal() as db:
            detail = await master_data_service.get_splitter(
                db, splitter_id, admin_a_ns)
            serials = {o.serial_number for o in detail.onus}
            # ONU pada OLT bersama tampil; ONU tenant lain tidak.
            assert serials == {f"R112{tag}B1"}
            # Hitungan fisik global tetap 2 (bar kapasitas/tombol hapus).
            assert detail.onu_count == 2
        async with SessionLocal() as db:
            detail = await master_data_service.get_splitter(
                db, splitter_id, superadmin_ns)
            assert {o.serial_number for o in detail.onus} == {
                f"R112{tag}B1", f"R112{tag}X1"}
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids or [0])))
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id.in_(ids.olt_ids or [0])))
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(ids.splitter_ids or [0])))
            await db.execute(delete(Zone).where(
                Zone.id.in_(ids.zone_ids or [0])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pon_ids or [0])))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olt_ids or [0])))
            await db.execute(delete(User).where(
                User.id.in_(ids.user_ids or [0])))
            await db.commit()
