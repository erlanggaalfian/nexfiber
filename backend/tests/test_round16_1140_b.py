"""Putaran 16 area B: validasi enum inventaris, cermin VLAN global,
lebar bucket armada, dan deklarasi indeks GIN di model.
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app.drivers.types import OltInventory, OnuSnapshot
from app.services import sync_service
from app.services.onboarding_sync import _primary_vlan


# --- B1: status inventaris tak sah dilewati, bukan menggagalkan siklus ------


def _insert_rows(stmt):
    """Baris INSERT massal dari parameter terkompilasi (berindeks _m0.._mN)."""
    params = stmt.compile().params
    if "serial_number_m0" not in params:
        return [params]
    rows, idx = [], 0
    while f"serial_number_m{idx}" in params:
        suffix = f"_m{idx}"
        rows.append({k[: -len(suffix)]: v for k, v in params.items()
                     if k.endswith(suffix)})
        idx += 1
    return rows


class _Result:
    rowcount = 1

    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalars(self):
        return iter(())

    def all(self):
        return list(self._rows)

    def __iter__(self):
        return iter(())


class _Db:
    def __init__(self, pon_rows=((6, 1, 9),)):
        self.pon_rows = pon_rows
        self.added: list = []

    async def execute(self, stmt):
        text = str(stmt)
        if "pon_ports" in text and text.strip().lower().startswith("select"):
            return iter(self.pon_rows)
        if "INSERT INTO onus" in text:
            rows = _insert_rows(stmt)
            self.added.extend(SimpleNamespace(**row) for row in rows)
            result = _Result([(900 + i, row.get("serial_number"))
                               for i, row in enumerate(rows)])
            result.rowcount = len(rows)
            return result
        return _Result()

    def add(self, obj):
        self.added.append(obj)

    async def scalar(self, stmt):
        return None

    async def flush(self):
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                obj.id = 500 + len([o for o in self.added if getattr(o, "id", None) is not None])

    def begin_nested(self):
        @asynccontextmanager
        async def _savepoint():
            yield

        return _savepoint()


class _Olt:
    id = 31
    status = None
    last_sync_at = None
    last_error = None


class _InventoryDriver:
    def __init__(self, inv):
        self.inv = inv

    async def fetch_inventory(self):
        return self.inv


async def test_adopt_inventory_skips_invalid_status_without_failing_cycle():
    inv = OltInventory(
        onus=[
            OnuSnapshot(slot=6, port=1, onu_id=1, serial_number="TEST00000001",
                        status="online", onu_type="ALL-ONT", admin_state="enabled"),
            OnuSnapshot(slot=6, port=1, onu_id=2, serial_number="TEST00000002",
                        status="status-aneh-driver", onu_type="ALL-ONT",
                        admin_state="admin-aneh"),
            OnuSnapshot(slot=6, port=1, onu_id=3, serial_number="TEST00000003",
                        status="los", onu_type="ALL-ONT", admin_state="admin-aneh"),
        ],
        vlan_ids=[1], state_total=3, state_unresolved=0,
    )
    db = _Db()
    out = await sync_service._adopt_inventory(
        db, _Olt(), _InventoryDriver(inv), datetime.now(UTC))
    assert out["onus_skipped_invalid_status"] == 1
    assert out["onus_added"] == 2
    rows = {o.serial_number: o for o in db.added if hasattr(o, "serial_number")}
    assert set(rows) == {"TEST00000001", "TEST00000003"}
    # admin_state tak sah diperlakukan tidak terbaca, bukan ditulis.
    assert rows["TEST00000003"].admin_state is None
    assert rows["TEST00000001"].admin_state == "enabled"


# --- B2: VLAN utama melewati management dan nonaktif --------------------------

def _vlan(vid, vtype="internet", active=True, row_id=None):
    return SimpleNamespace(id=row_id or vid, vlan_id=vid, type=vtype, is_active=active)


def test_primary_vlan_skips_management_and_inactive():
    master = {100: _vlan(100, "management"), 15: _vlan(15), 20: _vlan(20, active=False)}
    assert _primary_vlan([100, 15], master).vlan_id == 15
    assert _primary_vlan([20, 15], master).vlan_id == 15
    assert _primary_vlan([20], master) is None
    assert _primary_vlan([100], master) is None
    assert _primary_vlan([999], master) is None
    assert _primary_vlan([], master) is None


# --- B3: deaktivasi Admin balapan dengan pembuatan anak / transfer OLT --------

async def test_deactivate_admin_race_never_leaves_active_child_or_olt():
    """Dua sesi bersamaan: nonaktifkan Admin vs buat User di bawahnya,
    dan nonaktifkan Admin vs buat OLT miliknya. Kunci baris user
    membuat tepat satu menang; invarian akhirnya is not boleh ada anak
    aktif di bawah Admin nonaktif dan is not boleh ada Admin nonaktif
    yang memiliki OLT hasil balapan.

    Determinisme (putaran 51): kedua korutin membuka sesi dan
    contains aktor dulu, lalu dilepas bersamaan oleh Barrier supaya
    perebutan kunci baris benar-benar tumpang tindih, bukan
    bergantung jadwal event loop. Hasil diValue dari keadaan akhir
    DB (tepat satu efek ter-commit, XOR), not dari Value balik
    korutin: jalur pemenang yang meledak after commit (mis.
    refresh pasca-commit di bawah beban suite) is not lagi membuat
    tes flaky, sedangkan pihak yang kalah wajib gagal dengan galat
    domain (ValidationAppError/ConflictError), not galat acak."""
    import asyncio
    import uuid

    import pytest
    from sqlalchemy import delete, select, text

    from app.core.db import SessionLocal, engine
    from app.core.exceptions import ConflictError, ValidationAppError
    from app.models.olt import Olt
    from app.models.user import User
    from app.schemas.olt import OltCreate
    from app.schemas.user import UserCreate, UserUpdate
    from app.services import olt_service, user_service

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres unreachable")

    def assert_race_outcome(results, committed):
        """committed[i] = efek korutin i terbukti ter-commit di DB."""
        assert committed[0] != committed[1], (results, committed)
        for result, effect_committed in zip(results, committed):
            if isinstance(result, Exception) and not effect_committed:
                assert isinstance(result, (ValidationAppError, ConflictError)), result
            if not isinstance(result, Exception):
                assert effect_committed, (results, committed)

    tag = uuid.uuid4().hex[:6]
    async with SessionLocal() as db:
        root = User(username=f"r16root_{tag}", full_name="root", password_hash="x",
                    role="superadmin")
        admin = User(username=f"r16adm_{tag}", full_name="adm", password_hash="x",
                     role="admin")
        db.add_all([root, admin])
        await db.commit()
        root_id, admin_id = root.id, admin.id
    try:
        barrier = asyncio.Barrier(2)

        # Body dibangun SEBELUM barrier: galat skema tidak boleh
        # menyamar sebagai pihak kalah balapan. (Password lama
        # "rahasia-123" cuma 11 karakter padahal skema menuntut
        # minimal 12, jadi jalur buat-anak selalu gagal validasi
        # sebelum balapan dimulai dan race tidak pernah teruji;
        # itu akar flaky putaran 51.)
        deactivate_body = UserUpdate(is_active=False)
        child_body = UserCreate(username=f"r16kid_{tag}", full_name="kid",
                                password="rahasia-1234", role="user",
                                admin_id=admin_id)

        async def deactivate():
            async with SessionLocal() as db:
                actor = await db.get(User, root_id)
                await barrier.wait()
                await user_service.update_user(
                    db, admin_id, deactivate_body, actor)
                return "inactive"

        async def create_child():
            async with SessionLocal() as db:
                actor = await db.get(User, root_id)
                await barrier.wait()
                await user_service.create_user(db, child_body, actor)
                return "anak"

        results = await asyncio.gather(deactivate(), create_child(),
                                       return_exceptions=True)
        async with SessionLocal() as db:
            adm = await db.get(User, admin_id)
            kids = (await db.execute(select(User).where(
                User.admin_id == admin_id, User.deleted_at.is_(None)))).scalars().all()
        assert_race_outcome(results, (not adm.is_active, len(kids) == 1))
        if not adm.is_active:
            assert kids == []
        else:
            assert len(kids) == 1

        # Balapan kedua: aktifkan kembali lalu nonaktifkan vs buat OLT.
        async with SessionLocal() as db:
            actor = await db.get(User, root_id)
            adm = await db.get(User, admin_id)
            if not adm.is_active:
                await user_service.update_user(
                    db, admin_id, UserUpdate(is_active=True), actor)
            # Hapus anak hasil balapan pertama supaya deaktivasi sah.
            for kid in (await db.execute(select(User).where(
                    User.admin_id == admin_id, User.deleted_at.is_(None)))).scalars():
                await user_service.delete_user(db, kid.id, actor)

        barrier = asyncio.Barrier(2)
        olt_body = OltCreate(name=f"r16olt_{tag}", host="192.0.2.23",
                             cli_username="x", cli_password="x",
                             snmp_community="x", owner_id=admin_id)

        async def create_olt():
            async with SessionLocal() as db:
                actor = await db.get(User, root_id)
                await barrier.wait()
                await olt_service.create_olt(db, olt_body, actor)
                return "olt"

        results = await asyncio.gather(deactivate(), create_olt(),
                                       return_exceptions=True)
        async with SessionLocal() as db:
            adm = await db.get(User, admin_id)
            owned = (await db.execute(select(Olt).where(
                Olt.owner_id == admin_id, Olt.deleted_at.is_(None)))).scalars().all()
        assert_race_outcome(results, (not adm.is_active, len(owned) == 1))
        if not adm.is_active:
            assert owned == []
        else:
            assert len(owned) == 1
    finally:
        async with SessionLocal() as db:
            # log_activity selama tes merujuk user/OLT seed lewat FK:
            # bersihkan log dulu supaya delete user tidak menabrak FK.
            from app.models.activity_log import ActivityLog

            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_([root_id, admin_id])))
            await db.execute(delete(ActivityLog).where(
                ActivityLog.olt_id.in_(
                    select(Olt.id).where(Olt.owner_id == admin_id))))
            # create_olt pemenang balapan mengantre job onboarding/sync
            # yang merujuk OLT-nya (FK jobs_olt_id_fkey): tanpa hapus
            # job ini cleanup meledak IntegrityError persis saat pihak
            # buat-OLT menang (flaky bergantung pemenang balapan).
            from app.models.job import Job
            from app.models.olt import PonPort

            owned_olts = select(Olt.id).where(Olt.owner_id == admin_id)
            await db.execute(delete(Job).where(
                Job.olt_id.in_(owned_olts)
                | Job.created_by.in_([root_id, admin_id])))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(owned_olts)))
            await db.execute(delete(Olt).where(Olt.owner_id == admin_id))
            await db.execute(delete(User).where(User.admin_id == admin_id))
            await db.execute(delete(User).where(User.id.in_([root_id, admin_id])))
            await db.commit()


# --- B6: indeks GIN service_vlan_ids dibuang (putaran 123 E) -----------------
# Indeks itu dinyatakan di model pada putaran 16, tetapi bukti
# produksi putaran 123 (idx_scan 0 sepanjang umur statistik; kedua
# penjaga @> selalu berpredikat olt_id/ip_address terindeks dan
# ber-LIMIT 1) membuatnya biaya tulis murni pada UPDATE non-HOT
# onus. Migrasi e2130a000027 membuangnya; model tidak boleh
# menyatakannya lagi supaya autogenerate tidak menghidupkannya.

def test_service_vlan_ids_gin_index_dropped_from_model():
    from app.models.onu import Onu

    idx = {i.name: i for i in Onu.__table__.indexes}
    assert "ix_onus_service_vlan_ids_gin" not in idx
    assert "ix_onus_olt_rx_active" not in idx


# --- B5: lebar bucket eksplisit, bucket pertama terjepit ----------------------

async def test_fleet_by_bucket_explicit_width_with_clamped_first_bucket():
    """Bucket pertama berlabel start (terjepit dari awal bucket sejati):
    lebar tebakan dari selisih pertama (40-minute time limit) menyusutkan jendela
    bucket berikutnya; lebar eksplisit 1 jam menghitung ONU yang lahir
    di ekor bucket kedua."""
    import uuid

    import pytest
    from sqlalchemy import delete, select, text

    from app.core.db import SessionLocal, engine
    from app.models.olt import Olt, PonPort
    from app.models.onu import Onu
    from app.models.user import User
    from app.services import graph_data_service as svc

    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres unreachable")

    tag = uuid.uuid4().hex[:6]
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) - timedelta(days=2)
    async with SessionLocal() as db:
        admin = User(username=f"r16_{tag}", full_name=tag, password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r16_{tag}", host="192.0.2.22", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=30000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        spans = [
            (base - timedelta(hours=2), None),                     # selalu ikut
            (base + timedelta(hours=1, minutes=50), None),         # ekor bucket kedua
        ]
        for idx, (created, deleted) in enumerate(spans, start=1):
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                       serial_number=f"R16{tag}{idx}", status="online",
                       created_at=created, deleted_at=deleted))
        await db.commit()
    try:
        # Label pertama terjepit: start = base+20m, bucket sejati [base, base+1j).
        starts = [base + timedelta(minutes=20), base + timedelta(hours=1),
                  base + timedelta(hours=2)]
        rows = [(ts, 1.0, 2.0, 1, 1) for ts in starts]
        async with SessionLocal() as db:
            onu_ids = select(Onu.id).where(Onu.olt_id == olt.id)
            fleet, total = await svc._fleet_by_bucket(
                db, onu_ids, rows, timedelta(hours=1))
        assert fleet == {
            starts[0]: 1,   # ONU kedua belum lahir sebelum akhir bucket pertama
            starts[1]: 2,   # lahir 1j50m: ekor bucket kedua tetap terhitung
            starts[2]: 2,
        }
        assert total == 2  # putaran 37: total dari pemindaian yang sama
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.olt_id == olt.id))
            await db.execute(delete(PonPort).where(PonPort.olt_id == olt.id))
            await db.execute(delete(Olt).where(Olt.id == olt.id))
            await db.execute(delete(User).where(User.id == admin.id))
            await db.commit()
