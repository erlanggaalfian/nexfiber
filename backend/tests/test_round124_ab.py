"""Putaran 124 (A API + B lapisan data).

A124-1 Id ketat di jalur akses bersama OLT dan titik pusat
queue job: _manager/_access_wanted/set_user_access di
olt_service dan enqueue/enqueue_many_onu di job_service
meneruskan id apa adanya ke query kunci/IN. Bool True menyamar
baris 1 lewat kesetaraan hash, daftar campuran teks/int
meledak TypeError di sorted(), id raksasa meledak galat tipe
bigint — semuanya 500 bagi pemanggil non-router, kelas yang
sama dengan yang ditutup putaran 115/118/121 di pintu service
lain. Kini payload_id di semua pintu itu, id sah diteruskan
kanonis sebagai int.

A124-2 Redaksi rahasia bentuk beralgoritme: Value sesudah
token algoritme (`auth sha <nilai>`, `priv aes <nilai>` pada
snmp-server user v3, `ntp authentication-key 1 md5 <nilai>`,
`key-string 7 <nilai>`) lolos dari pola kata kunci polos.
Pola baru menutupnya dengan token algoritme dipertahankan.
last_error OLT kini diredaksi di titik tulis (worker) dan di
jalur baca OltOut for baris warisan.

B124-1 Dua indeks onus mati dibuang (migrasi e2130a000028):
ix_onus_customer_name_active dan ix_onus_olt_config_state_
active. Konsumennya (sortir customer, filter
state=not_configured) is not pernah dikirim frontend, idx_scan
produksi 0 sejak dibangun ulang 2026-12-04; tanpa indeks
keduanya dijawab scan + sortir/saringan atas himpunan
terfilter. Tes DB membuktikan sortir dan filter tetap benar.

B124-2 Ekspor CSV mengambil semua partisi sebelum respons
dibuka: bentuk lama menahan koneksi pool + snapshot transaksi
sepanjang download klien (horizon vacuum tertahan, kegagalan
DB di tengah stream menghasilkan berkas terpotong yang tampak
selesai). Kini kegagalan ambil menjawab galat sebelum satu
byte terkirim, dan aliran bytes is not menahan koneksi.
"""
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ValidationAppError
from app.core.security import hash_password
from app.drivers.errors import redact_secrets
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.schemas.olt import OltOut
from app.services import job_service, olt_service, onu_service

BIG = 2**63


def _superadmin(**kw):
    base = dict(id=1, username="root", role="superadmin",
                is_active=True, deleted_at=None, admin_id=None)
    base.update(kw)
    return SimpleNamespace(**base)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- A124-1: gerbang id jalur akses bersama -------------------------------

class _ExplodingDb:
    """Sesi yang meledak bila disentuh: gerbang id wajib menolak
    sebelum query apa pun."""

    def __getattr__(self, name):
        raise AssertionError(f"db.{name} disentuh sebelum gerbang id")


@pytest.mark.parametrize("bad", [True, 1.5, "x", BIG, None, [1]])
async def test_manager_menolak_id_tidak_sah_sebelum_query(bad):
    with pytest.raises(ValidationAppError):
        await olt_service._manager(_ExplodingDb(), bad)


async def test_manager_meneruskan_id_kanonis(monkeypatch):
    seen = {}

    async def fake_lock(db, user_id):
        seen["user_id"] = user_id
        return SimpleNamespace(id=user_id, deleted_at=None,
                               is_active=True, role="admin")

    monkeypatch.setattr(olt_service.user_repo, "lock_user", fake_lock)
    out = await olt_service._manager(object(), "5")
    assert seen["user_id"] == 5
    assert out.id == 5


@pytest.mark.parametrize("bad_ids", [
    "5", [True], ["x"], [1.5], [BIG], [None], [5, "x"],
])
async def test_access_wanted_menolak_daftar_tidak_sah(bad_ids):
    with pytest.raises(ValidationAppError):
        await olt_service._access_wanted(
            _ExplodingDb(), 9, bad_ids, _superadmin())


async def test_access_wanted_kanonis_dan_pemilik_dikecualikan(monkeypatch):
    seen = {}

    async def fake_lock_users(db, user_ids):
        seen["ids"] = list(user_ids)
        return {uid: SimpleNamespace(id=uid, deleted_at=None,
                                     is_active=True, role="admin")
                for uid in user_ids}

    monkeypatch.setattr(olt_service.user_repo, "lock_users",
                        fake_lock_users)
    out = await olt_service._access_wanted(
        object(), 9, ["5", 5, 9, "7"], _superadmin())
    # String digit kanonis menjadi int, duplikat dan pemilik
    # utama (9) gugur, urutan masukan dipertahankan.
    assert out == [5, 7]
    assert seen["ids"] == [5, 7]


@pytest.mark.parametrize("bad_ids", [
    "5", [True], ["x"], [1.5], [BIG], [None],
])
async def test_set_user_access_menolak_olt_ids_tidak_sah(bad_ids):
    with pytest.raises(ValidationAppError):
        await olt_service.set_user_access(
            _ExplodingDb(), 5, bad_ids, _superadmin())


async def test_set_user_access_kanonis_ke_query_pemilik(monkeypatch):
    seen = {}

    async def fake_manager(db, user_id):
        return SimpleNamespace(id=user_id)

    async def fake_owners(db, olt_ids):
        seen["olt_ids"] = list(olt_ids)
        return {5: 99, 7: 5}

    async def fake_access_ids(db, user_id, scope=None):
        return [5]

    monkeypatch.setattr(olt_service, "_manager", fake_manager)
    monkeypatch.setattr(olt_service.olt_repo, "active_owners",
                        fake_owners)
    monkeypatch.setattr(olt_service.olt_repo, "access_olt_ids",
                        fake_access_ids)
    monkeypatch.setattr(olt_service, "_refresh_actor", _noop)
    db = SimpleNamespace(rollback=_noop, refresh=_noop)
    out = await olt_service.set_user_access(
        db, 5, ["5", "7"], _superadmin())
    # "7" milik target sendiri (owner 5) dikecualikan; "5"
    # kanonis int dan sudah terpasang -> tanpa tulis.
    assert seen["olt_ids"] == [5, 7]
    assert out == [5]


async def _noop(*args, **kwargs):
    return None


@pytest.mark.parametrize("kw", [
    dict(olt_id=True), dict(olt_id="x"), dict(olt_id=BIG),
    dict(olt_id=5, onu_id="x"), dict(olt_id=5, onu_id=True),
    dict(olt_id=5, created_by=1.5), dict(olt_id=5, created_by=BIG),
])
async def test_enqueue_menolak_id_tidak_sah_sebelum_kunci(kw):
    with pytest.raises(ValidationAppError):
        await job_service.enqueue(
            _ExplodingDb(), "reboot_onu", **kw)


@pytest.mark.parametrize("onu_ids", ["5", [True], ["x"], [BIG], [None]])
async def test_enqueue_many_menolak_onu_ids_tidak_sah(onu_ids):
    with pytest.raises(ValidationAppError):
        await job_service.enqueue_many_onu(
            _ExplodingDb(), "reboot_onu", olt_id=5, onu_ids=onu_ids)


# --- A124-2: redaksi bentuk beralgoritme + last_error ----------------------

@pytest.mark.parametrize("raw,secret", [
    ("snmp-server user noc grp v3 auth sha S3cretAuth priv aes S3cretPriv",
     "S3cretAuth"),
    ("snmp-server user noc grp v3 auth sha S3cretAuth priv aes S3cretPriv",
     "S3cretPriv"),
    ("ntp authentication-key 1 md5 NtpSecret123", "NtpSecret123"),
    ("ntp authentication-key NtpSecret123", "NtpSecret123"),
    ("key-string 7 ChainSecret", "ChainSecret"),
    ("key-string ChainSecret", "ChainSecret"),
    ('snmp-server user noc grp v3 auth sha256 "frasa rahasia"',
     "frasa rahasia"),
])
def test_redact_bentuk_beralgoritme(raw, secret):
    out = redact_secrets(raw)
    assert secret not in out
    assert "<REDACTED>" in out


@pytest.mark.parametrize("raw", [
    "privilege 15",
    "auth-type wpa2-psk",
    "snmp-server community public ro",
    "show version-running",
    "ntp server 192.0.2.1",
])
def test_redact_tidak_menyensor_teks_sah(raw):
    out = redact_secrets(raw)
    if "community" in raw:
        # Bentuk kata kunci lama tetap teredaksi.
        assert "public" not in out
    else:
        assert out == raw


def test_redact_algoritme_dipertahankan():
    out = redact_secrets("auth sha S3cretAuth")
    assert out == "auth sha <REDACTED>"


def _olt_out(**kw):
    base = dict(id=1, name="WNG", host="192.0.2.1", vendor="zte",
                model="C320", firmware_version=None, cli_protocol="ssh",
                cli_port=22, cli_username="admin", snmp_port=161,
                pon_port_count=16, max_onu_per_port=128, location=None,
                status="unreachable", last_sync_at=None, last_error=None,
                is_active=True, owner_id=1)
    base.update(kw)
    return OltOut.model_validate(SimpleNamespace(**base))


def test_olt_out_last_error_warisan_diredaksi():
    out = _olt_out(last_error="CLI failed: password hunter2 ditolak")
    assert "hunter2" not in out.last_error
    assert "<REDACTED>" in out.last_error


def test_olt_out_last_error_bersih_tidak_berubah():
    out = _olt_out(last_error="CLI failed: ConnectionTimeout")
    assert out.last_error == "CLI failed: ConnectionTimeout"
    assert _olt_out().last_error is None


async def test_handler_test_connection_last_error_diredaksi():
    from app.worker.handlers import test_connection

    check = SimpleNamespace(
        cli_ok=False, snmp_ok=False,
        cli_message="CLI failed: auth sha S3cretAuth",
        snmp_message="SNMP failed: community S3cretComm",
        raw_output="")
    driver = SimpleNamespace(
        test_connection=lambda: _async_value(check))
    olt = SimpleNamespace(status="online", last_error=None,
                          last_sync_at=None)
    with pytest.raises(Exception) as exc:
        await test_connection(object(), SimpleNamespace(created_by=1),
                              olt, driver)
    assert "S3cretAuth" not in olt.last_error
    assert "S3cretComm" not in olt.last_error
    assert "S3cretAuth" not in str(exc.value)


async def _async_value(value):
    return value


# --- B124-1: indeks mati dibuang, sortir/filter tetap benar ---------------

def test_indeks_putaran124_tidak_dinyatakan_model():
    idx = {i.name for i in Onu.__table__.indexes}
    assert "ix_onus_customer_name_active" not in idx
    assert "ix_onus_olt_config_state_active" not in idx


def test_migrasi_028_satu_head_dan_membuang_kedua_indeks():
    import pathlib
    import re

    versions = pathlib.Path("alembic/versions")
    body = (versions
            / "e2130a000028_drop_dead_onu_indexes_2.py").read_text()
    assert 'revision: str = "e2130a000028"' in body
    assert 'down_revision: Union[str, None] = "e2130a000027"' in body
    assert 'op.drop_index("ix_onus_customer_name_active"' in body
    assert 'op.drop_index("ix_onus_olt_config_state_active"' in body
    # Downgrade membuat ulang persis definisi lama.
    assert 'postgresql_include=["id"]' in body
    assert "config_state <> 'success'" in body
    revisions, downs = set(), set()
    for path in versions.glob("e2130a0000*.py"):
        text_ = path.read_text()
        rev = re.search(r'^revision(?:: str)? = "([^"]+)"', text_, re.M)
        down = re.search(
            r'^down_revision(?:: Union\[str, None\])? = "([^"]+)"',
            text_, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    assert "e2130a000029" in downs
    assert "e2130a000040" in revisions - downs  # head indeks penutup sampler
    assert "e2130a000028" in downs


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r124_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"),
                     role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r124_{tag}", host="192.0.2.64", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=32000 + int(tag, 16) % 14000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        specs = [
            ("Citra", "success"), ("Andi", "failed"), ("Budi", "success"),
        ]
        onu_ids = []
        for i, (name, state) in enumerate(specs, start=1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                      serial_number=f"R124{tag}{i}",
                      customer_name=name, status="online",
                      config_state=state, rx_power_dbm=-21.0)
            db.add(onu)
            await db.flush()
            onu_ids.append(onu.id)
        await db.commit()
        return SimpleNamespace(admin_id=admin.id, olt_id=olt.id,
                               onu_ids=onu_ids)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt_id))
        await db.execute(delete(Onu).where(Onu.id.in_(ids.onu_ids)))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id == ids.olt_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


async def test_sortir_customer_dan_not_configured_tanpa_indeks():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            rows, total = await onu_service.search_onus(
                db, admin, q=None, sort="customer", page=1, size=50,
                olt_ids=[ids.olt_id])
            assert total == 3
            assert [r.customer_name for r in rows] == [
                "Andi", "Budi", "Citra"]
            rows, total = await onu_service.search_onus(
                db, admin, q=None, sort="-customer", page=1, size=50,
                olt_ids=[ids.olt_id])
            assert [r.customer_name for r in rows] == [
                "Citra", "Budi", "Andi"]
            rows, total = await onu_service.search_onus(
                db, admin, q=None, sort="serial", page=1, size=50,
                state="not_configured", olt_ids=[ids.olt_id])
            assert total == 1
            assert rows[0].customer_name == "Andi"
            assert rows[0].config_state == "failed"
            # Penjaga bug Decimal 2026-12-02: rx tetap angka.
            assert isinstance(rows[0].rx_power_dbm, float)
    finally:
        await _cleanup(ids)


# --- B124-2: ekspor CSV ambil-dulu -----------------------------------------

def _export_row(serial: str):
    return (serial, "Name", "CUST1", "Customer", "WNG", 1, 2, 3,
            "F609", "online", "enabled", -21.5, -24.0, "10M", "5M",
            100, "Zone", "ODP", datetime.now(UTC), None, None)


def _fake_export_env(monkeypatch, stream_factory):
    async def fake_existence(db, user, filters, **kw):
        return None

    monkeypatch.setattr(onu_service, "_validate_filter_existence",
                        fake_existence)
    monkeypatch.setattr(onu_service.onu_repo, "search_export",
                        stream_factory)


async def test_ekspor_menghabiskan_stream_sebelum_respons(monkeypatch):
    state = {"consumed": 0, "closed": False}

    async def fake_stream(db, scope, **kw):
        try:
            state["consumed"] += 1
            yield [_export_row("ZTEG1")], 2
            state["consumed"] += 1
            yield [_export_row("ZTEG2")], 2
        finally:
            state["closed"] = True

    _fake_export_env(monkeypatch, fake_stream)
    export = await onu_service.open_csv_export(
        object(), _superadmin(), q=None, pon_port_id=None,
        state=None, sort="serial")
    # Stream sudah habis dan tertutup SEBELUM respons dibuka:
    # koneksi/snapshot tidak tertahan download klien.
    assert state == {"consumed": 2, "closed": True}
    assert export.total == 2
    body = b"".join([part async for part in export.chunks])
    assert body.startswith(b"\xef\xbb\xbf")
    assert b"ZTEG1" in body and b"ZTEG2" in body


async def test_ekspor_gagal_di_tengah_tidak_menghasilkan_berkas(monkeypatch):
    async def fake_stream(db, scope, **kw):
        yield [_export_row("ZTEG1")], 5
        raise RuntimeError("koneksi DB putus")

    _fake_export_env(monkeypatch, fake_stream)
    # Kegagalan ambil meledak di open_csv_export (sebelum header
    # respons), bukan berkas terpotong yang tampak selesai.
    with pytest.raises(RuntimeError):
        await onu_service.open_csv_export(
            object(), _superadmin(), q=None, pon_port_id=None,
            state=None, sort="serial")


async def test_ekspor_kosong_header_saja(monkeypatch):
    async def fake_stream(db, scope, **kw):
        yield [], 0

    _fake_export_env(monkeypatch, fake_stream)
    export = await onu_service.open_csv_export(
        object(), _superadmin(), q=None, pon_port_id=None,
        state=None, sort="serial")
    assert export.total == 0
    body = b"".join([part async for part in export.chunks])
    assert body.startswith(b"\xef\xbb\xbf")
    assert body.count(b"\r\n") == 1
