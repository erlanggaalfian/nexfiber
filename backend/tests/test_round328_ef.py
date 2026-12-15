"""Putaran 328 backend E/F: snapshot pengayaan halaman master,
idempotensi logout dan pemicu job manual, urutan kanonis
akses OLT, dan pin wiring rute pemicu job.

Temuan:
- E328-1: halaman master berpengayaan (VLAN push_state/
  has_egress, pemakaian pool IP, preset_count tipe ONU,
  access_user_ids baris OLT) membaca pengayaan pada
  snapshot READ COMMITTED berikutnya sesudah statement
  halaman, jadi perubahan yang commit di antaranya membuat
  respons menilai dua saat berbeda. Kini satu snapshot
  REPEATABLE READ (core.db.begin_read_snapshot, satu
  definisi menggantikan salinan dashboard/pending/pratinjau
  Graph Data).
- F328-1: logout kedua menjawab 401 padahal docstring
  menjanjikan 204 idempoten; gerbang revokasi menolak token
  yang baru dicabut logout pertama sebelum handler berjalan.
  Kini get_logout_user menerima token tercabut khusus
  endpoint logout.
- F328-2: klik kedua pemicu manual single-active tidak
  konsisten: sinkron memakai ulang job aktif (202),
  backup/test/save-config/sync profil menjawab 409 galat.
  Kini semua memakai ulang job aktif.
- F328-12: respons PUT olt-access mengikuti urutan masukan
  sedangkan GET terurut; kini kanonis terurut.
- F328-9 (pin wiring): rute pemicu job meneruskan literal
  tipe job ke enqueue; salah ketik hanya muncul sebagai 422
  produksi. Dipin lewat HTTP.
- F328-3: tes authorize lama menerima 400/404/422 gabungan
  untuk OLT hantu, jadi pertukaran urutan validasi/scope
  tidak tertangkap; di sini dua kasus dipisah dengan kode
  tepat.
- E328-2: daftar ONU tak tercakup rollup yang basi sesudah
  refresh worker membuat sampel ONU yang sama dihitung dari
  rollup dan mentah sekaligus; bagian rollup/kasar kini
  mengecualikan daftar itu di statement yang sama.
- E328-3: seri PON membaca cakupan, penyumbang, baris, dan
  armada pada snapshot READ COMMITTED berbeda; kini satu
  snapshot REPEATABLE READ.
- E328-4: invalidasi cache graph proses lain tidak terlihat
  generasi in-process, dan kurung seri lama menerima penanda
  hidup di kedua ujung; epoch DB + snapshot hitung ulang
  menutupnya.
- E328-5: rencana generik batch hapus ber-scope ANY memindai
  ulang sisa rentang; batch kini memaksa rencana kustom.
- E328-6: preset_count halaman tipe ONU mengagregat seluruh
  katalog pemilik; kini terbatas id tipe halaman.
- F328-4: rantai daftar mati list_*/count_* yang sudah tidak
  dipakai produksi dihapus; halaman ber-total dipin paritas
  irisan + ekor kosongnya.
"""

import uuid
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, select, text, update

from app.core.config import settings
from app.core.db import SessionLocal, engine
from app.core.security import create_access_token
from app.main import app
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.network_masters import IpPool
from app.models.olt import Olt, OltAccess, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import master_data_repo, olt_repo, onu_repo, user_repo
from app.services import graph_data_service as graph_svc
from app.services import job_service, master_data_service
from app.services import network_master_service, onu_service, tr069_service
from app.services import olt_service, speed_profile_service, user_service
from app.services import vlan_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def _require_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin"):
    return User(username=f"t328{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role)


def _olt(tag, suffix, owner_id, seed):
    return Olt(name=f"t328{suffix}_{tag}", host="192.0.2.201",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=28000 + seed % 5000,
               pon_port_count=1, max_onu_per_port=128)


async def _cleanup_jobs(db, olt_id):
    # activity_logs.job_id FK ke jobs: log dibuang dulu.
    await db.execute(delete(ActivityLog).where(
        ActivityLog.olt_id == olt_id))
    await db.execute(delete(Job).where(Job.olt_id == olt_id))


# ---------------------------------------------------------------- F328-1

@pytest.mark.asyncio
async def test_f328_1_logout_idempotent_http():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        user = _user(tag, "lo")
        db.add(user)
        await db.commit()
        uid = user.id
    try:
        token = create_access_token(uid, "admin", "x")
        other = create_access_token(uid, "admin", "x")
        headers = {"Authorization": f"Bearer {token}"}
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            r = await c.get("/api/auth/me", headers=headers)
            assert r.status_code == 200
            r = await c.post("/api/auth/logout", headers=headers)
            assert r.status_code == 204
            r = await c.get("/api/auth/me", headers=headers)
            assert r.status_code == 401
            # Epoch: token sesi lain yang terbit sebelum logout
            # ikut mati.
            r = await c.get("/api/auth/me",
                            headers={"Authorization": f"Bearer {other}"})
            assert r.status_code == 401
            # Logout kedua dengan token yang sama: idempoten
            # 204, bukan 401 (kode lama menolak di gerbang
            # revokasi sebelum handler berjalan).
            r = await c.post("/api/auth/logout", headers=headers)
            assert r.status_code == 204
            r = await c.post(
                "/api/auth/logout",
                headers={"Authorization": f"Bearer {other}"})
            assert r.status_code == 204
            # Tanpa token dan token rusak tetap 401.
            r = await c.post("/api/auth/logout")
            assert r.status_code == 401
            r = await c.post(
                "/api/auth/logout",
                headers={"Authorization": "Bearer bukan-token"})
            assert r.status_code == 401
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(User.id == uid))
            await db.commit()


# ---------------------------------------------------------------- F328-2

@pytest.mark.asyncio
async def test_f328_2_reuse_active_manual_jobs(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    monkeypatch.setattr(settings, "allow_write_commands", True)
    async with SessionLocal() as db:
        adm = _user(tag, "rj")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "rj", adm.id, seed)
        db.add(olt)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            for job_type in ("backup_olt_config", "test_connection",
                             "save_olt_config"):
                first = await olt_service.enqueue_olt_job(
                    db, ids.olt, job_type, adm)
                # Klik kedua: job aktif yang sama dikembalikan,
                # bukan ConflictError (kode lama 409).
                second = await olt_service.enqueue_olt_job(
                    db, ids.olt, job_type, adm)
                assert second == first
            # Sinkron profil kecepatan: pola pakai-ulang yang
            # sama (kode lama ConflictError -> toast galat UI).
            first = await speed_profile_service.enqueue_sync(
                db, ids.olt, adm)
            second = await speed_profile_service.enqueue_sync(
                db, ids.olt, adm)
            assert second == first
            jobs = (await db.execute(
                select(Job).where(Job.olt_id == ids.olt))).scalars().all()
            by_type = {}
            for j in jobs:
                by_type.setdefault(j.job_type, []).append(j.id)
            assert by_type["backup_olt_config"] and \
                len(by_type["backup_olt_config"]) == 1
            assert len(by_type["sync_speed_profiles"]) == 1
    finally:
        async with SessionLocal() as db:
            await _cleanup_jobs(db, ids.olt)
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- F328-9

@pytest.mark.asyncio
async def test_f328_9_job_trigger_routes_http():
    """Pin wiring: literal tipe job di router benar-benar
    mengantre job bertipe itu; rescan/sync menerima peran
    user ter-scope dan menolak di luar scope 404."""
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "jw")
        other = _user(tag, "jx")
        db.add_all([adm, other])
        await db.flush()
        olt = _olt(tag, "jw", adm.id, seed)
        db.add(olt)
        await db.flush()
        usr = User(username=f"t328ju_{tag}", full_name=tag,
                   password_hash="x", role="user", admin_id=adm.id)
        db.add(usr)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, other=other.id, olt=olt.id,
                              usr=usr.id)
    try:
        adm_h = {"Authorization":
                 f"Bearer {create_access_token(ids.adm, 'admin', 'x')}"}
        usr_h = {"Authorization":
                 f"Bearer {create_access_token(ids.usr, 'user', 'x')}"}
        other_h = {"Authorization":
                   f"Bearer {create_access_token(ids.other, 'admin', 'x')}"}
        cases = [
            (f"/api/olts/{ids.olt}/test", adm_h, "test_connection"),
            (f"/api/olts/{ids.olt}/refresh-metrics", adm_h,
             "sync_olt_metrics"),
            (f"/api/olts/{ids.olt}/backup", adm_h, "backup_olt_config"),
            (f"/api/onus/pending/rescan?olt_id={ids.olt}", usr_h,
             "sync_unconfigured"),
            (f"/api/onus/sync?olt_id={ids.olt}", usr_h,
             "sync_onu_status"),
        ]
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            for path, headers, job_type in cases:
                r = await c.post(path, headers=headers)
                assert r.status_code == 202, (path, r.text)
                job_id = r.json()["job_id"]
                async with SessionLocal() as db:
                    job = await db.get(Job, job_id)
                    assert job is not None and job.job_type == job_type
                    assert job.olt_id == ids.olt
            # Klik kedua backup: 202 job yang sama (F328-2).
            r1 = await c.post(f"/api/olts/{ids.olt}/backup", headers=adm_h)
            assert r1.status_code == 202
            async with SessionLocal() as db:
                rows = (await db.execute(select(Job).where(
                    Job.olt_id == ids.olt,
                    Job.job_type == "backup_olt_config"))).scalars().all()
                assert len(rows) == 1
                assert r1.json()["job_id"] == rows[0].id
            # Rescan tanpa olt_id: 422; di luar scope: 404.
            r = await c.post("/api/onus/pending/rescan", headers=usr_h)
            assert r.status_code == 422
            r = await c.post(
                f"/api/onus/pending/rescan?olt_id={ids.olt}",
                headers=other_h)
            assert r.status_code == 404
            # Peran user tidak boleh backup (manager): 403.
            r = await c.post(f"/api/olts/{ids.olt}/backup", headers=usr_h)
            assert r.status_code == 403
    finally:
        async with SessionLocal() as db:
            await _cleanup_jobs(db, ids.olt)
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(
                User.id.in_([ids.adm, ids.other, ids.usr])))
            await db.commit()


# ---------------------------------------------------------------- E328-1

@pytest.mark.asyncio
async def test_e328_1_vlan_push_state_one_snapshot(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "vs")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "vs", adm.id, seed)
        db.add(olt)
        await db.flush()
        vlan = Vlan(olt_id=olt.id, vlan_id=328, name=f"t328v{tag}",
                    uplink_ports={}, is_active=False)
        db.add(vlan)
        await db.flush()
        job = Job(job_type="create_vlan", status="pending",
                  olt_id=olt.id, payload={"vlan_db_id": vlan.id})
        db.add(job)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id, vlan=vlan.id,
                              job=job.id)
    original = vlan_service._pending_push_ids

    async def interfering(db, vlan_ids):
        # Push selesai dan commit di antara statement halaman
        # dan pengayaan: job hilang, VLAN aktif.
        async with SessionLocal() as other:
            await other.execute(delete(Job).where(Job.id == ids.job))
            await other.execute(update(Vlan).where(
                Vlan.id == ids.vlan).values(is_active=True))
            await other.commit()
        return await original(db, vlan_ids)

    monkeypatch.setattr(vlan_service, "_pending_push_ids", interfering)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            rows, _total = await vlan_service.list_vlans_page(
                db, ids.olt, adm, include_inactive=True)
            mine = [r for r in rows if r["id"] == ids.vlan]
            assert len(mine) == 1
            # Satu snapshot: baris terbaca is_active=False
            # bersama job pending-nya -> "pending". Kode lama
            # membaca job sesudah commit pengganggu -> set
            # pending kosong -> "failed" untuk push yang
            # sebenarnya baru berhasil.
            assert mine[0]["push_state"] == "pending"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id == ids.job))
            await db.execute(delete(Vlan).where(Vlan.id == ids.vlan))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


@pytest.mark.asyncio
async def test_e328_1_pool_usage_one_snapshot(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "ps")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "ps", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        pool = IpPool(name=f"T328P-{tag}", cidr="10.77.0.0/24",
                      kind="wan", olt_id=olt.id)
        db.add(pool)
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T328P{tag}", status="online",
                  config_state="success", auth_type="sn",
                  config_method="omci", wan_remote_access=False,
                  wan_ip_address="10.77.0.10")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id,
                              pool=pool.id, onu=onu.id)
    original = network_master_service._onu_ip_rows

    async def interfering(db, kind, user, *, fleet_wide=False, pools=None):
        # ONU pindah IP keluar pool di antara statement
        # halaman dan pembacaan indeks pemakaian.
        async with SessionLocal() as other:
            await other.execute(update(Onu).where(
                Onu.id == ids.onu).values(wan_ip_address="10.78.0.10"))
            await other.commit()
        return await original(db, kind, user, fleet_wide=fleet_wide,
                              pools=pools)

    monkeypatch.setattr(network_master_service, "_onu_ip_rows",
                        interfering)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            rows, _total = await network_master_service.list_ip_pools_page(
                db, adm, ids.olt)
            mine = [r for r in rows if r.id == ids.pool]
            assert len(mine) == 1
            # Snapshot halaman masih melihat 10.77.0.10 terpakai.
            assert mine[0].used_addresses == 1
            assert mine[0].next_free_ip == "10.77.0.1"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(IpPool).where(IpPool.id == ids.pool))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


@pytest.mark.asyncio
async def test_e328_1_onu_type_preset_count_one_snapshot(monkeypatch):
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        adm = _user(tag, "ts")
        db.add(adm)
        await db.flush()
        otype = OnuType(name=f"T328-{tag}", eth_ports=4, wifi_ssids=4,
                        voip_ports=0)
        db.add(otype)
        await db.flush()
        preset = OnuPreset(owner_id=adm.id, name=f"t328p-{tag}",
                           onu_type_id=otype.id)
        db.add(preset)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, type=otype.id, preset=preset.id)
    # Putaran 556 E: preset_count ikut statement halaman, jadi
    # tidak ada statement kedua yang bisa disela penghapusan
    # preset di antaranya; hitungan menilai snapshot yang sama
    # dengan barisnya secara konstruksi.
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            rows, _total = await master_data_service.list_onu_types_page(
                db, f"T328-{tag}", False, adm)
            mine = [r for r in rows if r.id == ids.type]
            assert len(mine) == 1
            assert mine[0].preset_count == 1
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id == ids.preset))
            await db.execute(delete(OnuType).where(OnuType.id == ids.type))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


@pytest.mark.asyncio
async def test_e328_1_olt_rows_access_one_snapshot(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "rs", role="superadmin")
        adm = _user(tag, "ra")
        db.add_all([root, adm])
        await db.flush()
        olt = _olt(tag, "rs", root.id, seed)
        db.add(olt)
        await db.flush()
        db.add(OltAccess(olt_id=olt.id, user_id=adm.id))
        await db.commit()
        ids = SimpleNamespace(root=root.id, adm=adm.id, olt=olt.id)
    original = olt_repo.access_map

    async def interfering(db, olt_ids):
        # Akses dicabut di antara statement halaman dan
        # access_map.
        async with SessionLocal() as other:
            await other.execute(delete(OltAccess).where(
                OltAccess.olt_id == ids.olt,
                OltAccess.user_id == ids.adm))
            await other.commit()
        return await original(db, olt_ids)

    monkeypatch.setattr(olt_repo, "access_map", interfering)
    try:
        async with SessionLocal() as db:
            root = await db.get(User, ids.root)
            rows, _total = await olt_service.list_rows_page(
                db, root, search=f"t328rs_{tag}")
            mine = [r for r in rows if r.id == ids.olt]
            assert len(mine) == 1
            assert mine[0].access_user_ids == [ids.adm]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id == ids.olt))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(
                User.id.in_([ids.root, ids.adm])))
            await db.commit()


# ---------------------------------------------------------------- F328-12

@pytest.mark.asyncio
async def test_f328_12_put_olt_access_canonical_order():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        root = _user(tag, "ac", role="superadmin")
        adm = _user(tag, "at")
        db.add_all([root, adm])
        await db.flush()
        olt_a = _olt(tag, "aa", root.id, seed)
        olt_b = _olt(tag, "ab", root.id, seed + 1)
        db.add_all([olt_a, olt_b])
        await db.commit()
        ids = SimpleNamespace(root=root.id, adm=adm.id,
                              a=olt_a.id, b=olt_b.id)
    try:
        root_h = {"Authorization": "Bearer " + create_access_token(
            ids.root, "superadmin", "x")}
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            # Masukan terbalik + duplikat: respons kanonis
            # terurut dan sama dengan GET sesudahnya.
            r = await c.put(f"/api/users/{ids.adm}/olt-access",
                            json={"olt_ids": [ids.b, ids.a, ids.b]},
                            headers=root_h)
            assert r.status_code == 200, r.text
            assert r.json()["olt_ids"] == sorted([ids.a, ids.b])
            r = await c.get(f"/api/users/{ids.adm}/olt-access",
                            headers=root_h)
            assert r.status_code == 200
            assert r.json()["olt_ids"] == sorted([ids.a, ids.b])
            # PUT kedua body sama: respons identik dan tepat
            # satu baris log (idempoten tanpa jejak ganda).
            r = await c.put(f"/api/users/{ids.adm}/olt-access",
                            json={"olt_ids": [ids.a, ids.b]},
                            headers=root_h)
            assert r.status_code == 200
            assert r.json()["olt_ids"] == sorted([ids.a, ids.b])
            async with SessionLocal() as db:
                logs = (await db.execute(select(ActivityLog).where(
                    ActivityLog.action == "olt.set_user_access",
                    ActivityLog.entity_id == str(ids.adm)))).scalars().all()
                assert len(logs) == 1
            # OLT hantu di tengah daftar: 404 dan tidak ada
            # perubahan parsial.
            r = await c.put(f"/api/users/{ids.adm}/olt-access",
                            json={"olt_ids": [ids.a, 10 ** 12]},
                            headers=root_h)
            assert r.status_code == 404
            r = await c.get(f"/api/users/{ids.adm}/olt-access",
                            headers=root_h)
            assert r.json()["olt_ids"] == sorted([ids.a, ids.b])
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.action == "olt.set_user_access",
                ActivityLog.entity_id == str(ids.adm)))
            await db.execute(delete(OltAccess).where(
                OltAccess.olt_id.in_([ids.a, ids.b])))
            await db.execute(delete(Olt).where(
                Olt.id.in_([ids.a, ids.b])))
            await db.execute(delete(User).where(
                User.id.in_([ids.root, ids.adm])))
            await db.commit()


# ---------------------------------------------------------------- F328-3

@pytest.mark.asyncio
async def test_f328_3_authorize_validation_before_scope():
    """Dua kasus terpisah dengan kode tepat: validasi payload
    PPPoE pada OLT nyata ter-scope = 422; OLT hantu dengan
    payload sah = 404. Tes lama menggabungkan keduanya
    (400/404/422) sehingga pertukaran urutan gerbang lulus
    palsu."""
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    from app.models.unconfigured_onu import UnconfiguredOnu

    serial = f"T328AZ{tag}"
    async with SessionLocal() as db:
        adm = _user(tag, "az")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "az", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        db.add(UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                               serial_number=serial,
                               first_seen_at=now, last_seen_at=now))
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id)
    try:
        adm_h = {"Authorization":
                 f"Bearer {create_access_token(ids.adm, 'admin', 'x')}"}
        base = {
            "olt_id": ids.olt, "serial_number": serial,
            "customer_name": "t328",
        }
        async with AsyncClient(
                transport=ASGITransport(app=app, raise_app_exceptions=False),
                base_url="http://t") as c:
            # PPPoE tanpa username pada OLT nyata + pending
            # nyata: tepat 422 validasi kredensial.
            body = {**base, "wan_mode": "pppoe"}
            r = await c.post("/api/onus/authorize", json=body,
                             headers=adm_h)
            assert r.status_code == 422, r.text
            # OLT hantu dengan payload sah: tepat 404 scope.
            body = {**base, "olt_id": 10 ** 12}
            r = await c.post("/api/onus/authorize", json=body,
                             headers=adm_h)
            assert r.status_code == 404, r.text
            # OLT hantu + PPPoE tidak sah: scope tetap dinilai
            # sebelum validasi kredensial (kontrak A325),
            # tepat 404 — pertukaran urutan tertangkap di sini.
            body = {**base, "olt_id": 10 ** 12, "wan_mode": "pppoe"}
            r = await c.post("/api/onus/authorize", json=body,
                             headers=adm_h)
            assert r.status_code == 404, r.text
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(
                Onu.serial_number == serial))
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.serial_number == serial))
            await db.execute(delete(Job).where(Job.olt_id == ids.olt))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- F328-4

def test_f328_4_dead_list_chain_removed():
    """Rantai daftar mati tidak hidup lagi: produksi hanya
    memakai bentuk _page/_with_total, jadi list_*/count_*
    lama adalah permukaan tak teruji yang bisa menyimpang
    diam-diam dari jalur produksi."""
    dead_service = {
        master_data_service: ["list_zones", "list_onu_types",
                              "list_splitters", "list_presets"],
        network_master_service: ["list_ip_pools", "list_acls"],
        olt_service: ["list_olts"],
        user_service: ["list_users"],
        speed_profile_service: ["list_profiles"],
        job_service: ["list_jobs", "count_jobs"],
        tr069_service: ["list_profiles", "list_devices",
                        "list_faults"],
        onu_service: ["list_pending"],
        vlan_service: ["list_vlans"],
    }
    dead_repo = {
        master_data_repo: ["list_zones", "count_zones",
                           "list_onu_types", "list_splitters",
                           "list_presets"],
        user_repo: ["list_visible", "count_visible"],
        olt_repo: ["list_active"],
        onu_repo: ["list_pending"],
    }
    for module, names in {**dead_service, **dead_repo}.items():
        for name in names:
            assert not hasattr(module, name), (
                f"{module.__name__}.{name} hidup lagi")


@pytest.mark.asyncio
async def test_f328_4_page_slice_and_empty_tail_parity():
    """Halaman ber-total: potongan limit/offset adalah irisan
    halaman penuh dan ekor offset raksasa menjawab rows=[]
    dengan total tetap benar (pola total_cte LEFT JOIN page)."""
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        adm = _user(tag, "pg")
        db.add(adm)
        await db.flush()
        zones = [Zone(owner_id=adm.id, name=f"T328Z-{tag}-{c}")
                 for c in "ABC"]
        db.add_all(zones)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id,
                              zones=[z.id for z in zones])
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            full, total = await master_data_service.list_zones_page(
                db, adm, f"T328Z-{tag}")
            assert total == 3
            assert [r.id for r in full] == ids.zones
            page, page_total = \
                await master_data_service.list_zones_page(
                    db, adm, f"T328Z-{tag}", limit=1, offset=1)
            assert page_total == 3
            assert [r.id for r in page] == [full[1].id]
            tail, tail_total = \
                await master_data_service.list_zones_page(
                    db, adm, f"T328Z-{tag}", limit=10,
                    offset=1_000_000)
            assert tail == []
            assert tail_total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Zone).where(
                Zone.id.in_(ids.zones)))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E328-6

@pytest.mark.asyncio
async def test_e328_6_preset_count_limited_to_page(monkeypatch):
    """preset_count halaman hanya mengagregat id tipe halaman,
    bukan seluruh katalog pemilik."""
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        adm = _user(tag, "pc")
        db.add(adm)
        await db.flush()
        shown = OnuType(name=f"T328PC-{tag}-A", eth_ports=4,
                        wifi_ssids=4, voip_ports=0)
        hidden = OnuType(name=f"T328PC-{tag}-B", eth_ports=4,
                         wifi_ssids=4, voip_ports=0)
        db.add_all([shown, hidden])
        await db.flush()
        db.add_all([
            OnuPreset(owner_id=adm.id, name=f"t328pc-{tag}-a",
                      onu_type_id=shown.id),
            OnuPreset(owner_id=adm.id, name=f"t328pc-{tag}-b",
                      onu_type_id=hidden.id),
        ])
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, shown=shown.id,
                              hidden=hidden.id)
    # Putaran 556 E: agregat preset di statement halaman
    # di-join ke CTE page, jadi hanya id halaman yang diagregat
    # (bentuk SQL-nya dikunci test_round556_ef).
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            rows, total = await master_data_service.list_onu_types_page(
                db, f"T328PC-{tag}-A", False, adm)
            assert total == 1
            assert [r.id for r in rows] == [ids.shown]
            assert rows[0].preset_count == 1
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.owner_id == ids.adm))
            await db.execute(delete(OnuType).where(
                OnuType.id.in_([ids.shown, ids.hidden])))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- graph

async def _seed_graph_onu(tag, suffix):
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, suffix)
        db.add(adm)
        await db.flush()
        olt = _olt(tag, suffix, adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        serial = f"T328{suffix.upper()}{tag}"
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=serial, status="online",
                  config_state="success", auth_type="sn",
                  config_method="omci", wan_remote_access=False)
        db.add(onu)
        await db.commit()
        return SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id,
                               onu=onu.id, serial=serial)


async def _cleanup_graph_onu(ids):
    async with SessionLocal() as db:
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id == ids.onu))
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id == ids.onu))
        await db.execute(delete(Onu).where(Onu.id == ids.onu))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
        await db.execute(delete(Olt).where(Olt.id == ids.olt))
        await db.execute(delete(User).where(User.id == ids.adm))
        await db.commit()


def _floor30(moment):
    return moment.replace(minute=30 if moment.minute >= 30 else 0,
                          second=0, microsecond=0)


def _traffic(onu_id, serial, sampled_at, in_bps, out_bps):
    return OnuTrafficHistory(
        onu_id=onu_id, in_octets=0, out_octets=0,
        in_bps=in_bps, out_bps=out_bps, sampled_at=sampled_at,
        serial_number=serial, slot=1, port=1, onu_index=1)


@pytest.mark.asyncio
async def test_e328_2_hybrid_stale_uncovered_not_double_counted(
        monkeypatch):
    """Daftar tak tercakup basi: ONU sudah punya baris rollup
    bucket ini, jadi bagian rollup wajib mengecualikannya;
    hasil adalah rata-rata mentah saja, terukur tepat 1."""
    await _require_db()
    from datetime import UTC, datetime, timedelta

    tag = _tag()
    ids = await _seed_graph_onu(tag, "hy")
    base = _floor30(datetime.now(UTC) - timedelta(hours=2))
    end = base + timedelta(minutes=30)
    async with SessionLocal() as db:
        db.add_all([
            _traffic(ids.onu, ids.serial,
                     base + timedelta(minutes=1), 100, 50),
            _traffic(ids.onu, ids.serial,
                     base + timedelta(minutes=2), 300, 150),
            OnuGraphRollup(onu_id=ids.onu, kind="traffic",
                           hour_start=base, slot=1, port=1,
                           sum_a=10000, n_a=1, sum_b=5000, n_b=1),
        ])
        await db.commit()

    async def no_tail(db, kind, start, stop):
        return stop, None

    monkeypatch.setattr(graph_svc, "_rollup_tail_bounds", no_tail)
    try:
        async with SessionLocal() as db:
            rows = await graph_svc._series_rows_hybrid(
                db, "traffic", base, end, [ids.onu], 30, [ids.onu])
            assert len(rows) == 1
            _bucket, avg_a, avg_b, measured, total = rows[0]
            assert float(avg_a) == 200
            assert float(avg_b) == 100
            assert measured == 1
            assert total == 1
    finally:
        await _cleanup_graph_onu(ids)


@pytest.mark.asyncio
async def test_e328_3_pon_series_one_snapshot(monkeypatch):
    """Sampel yang commit sesudah penyumbang PON dihitung tidak
    masuk seri yang sama: satu snapshot untuk seluruh bacaan."""
    await _require_db()
    from datetime import UTC, datetime, timedelta

    tag = _tag()
    ids = await _seed_graph_onu(tag, "pn")
    sampled = _floor30(datetime.now(UTC) - timedelta(hours=1)) \
        + timedelta(minutes=5)
    async with SessionLocal() as db:
        db.add(_traffic(ids.onu, ids.serial, sampled, 1000, 500))
        await db.commit()
    original = graph_svc._pon_contributors_pair

    async def interfering(db, model, ts_col, start, end, pon,
                          scope_ids, extra_where=None):
        found = await original(db, model, ts_col, start, end, pon,
                               scope_ids, extra_where)
        async with SessionLocal() as other:
            other.add(_traffic(ids.onu, ids.serial,
                               sampled + timedelta(minutes=1),
                               3000, 1500))
            await other.commit()
        return found

    monkeypatch.setattr(graph_svc, "_pon_contributors_pair", interfering)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            series = await graph_svc.pon_traffic_series(
                db, adm, ids.olt, 1, 1, "1d")
            points = [p for p in series.points
                      if p.download_bps is not None]
            assert len(points) == 1
            assert points[0].download_bps == 1000
            assert points[0].upload_bps == 500
    finally:
        await _cleanup_graph_onu(ids)


@pytest.mark.asyncio
async def test_e328_4_epoch_invalidates_stats_and_bracket():
    """Purge proses lain (penanda + hapus + bersihkan penanda,
    tanpa invalidasi in-process) tidak menyajikan hitungan
    pra-purge lagi, dan kurung seri membawa epoch DB baru."""
    await _require_db()
    from datetime import UTC, datetime, timedelta

    tag = _tag()
    ids = await _seed_graph_onu(tag, "ep")
    now = datetime.now(UTC)
    start, end = now - timedelta(days=1), now + timedelta(hours=1)
    async with SessionLocal() as db:
        db.add(_traffic(ids.onu, ids.serial,
                        now - timedelta(minutes=5), 1000, 500))
        await db.commit()
    graph_svc._stats_count_cache.clear()
    epoch_cache = getattr(graph_svc, "_stats_count_epoch", None)
    if epoch_cache is not None:
        epoch_cache.clear()
    scope = (ids.olt,)
    try:
        async with SessionLocal() as db:
            first = await graph_svc._stats_counts(db, scope)
            assert first["traffic"] == 1
            bracket1 = await graph_svc._series_bracket(
                db, "traffic", start, end, [ids.onu])
            assert len(bracket1) == 3
            assert bracket1[2] == frozenset()
        # Proses worker: penanda commit, baris terhapus, penanda
        # dibersihkan; generasi proses ini tidak berubah.
        async with SessionLocal() as other:
            key = await graph_svc._write_dirty_marker(
                other, start, end, ["traffic"], [ids.onu])
            await other.commit()
            await other.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id == ids.onu))
            await other.commit()
            await graph_svc._clear_dirty_marker(other, key)
            await other.commit()
        async with SessionLocal() as db:
            second = await graph_svc._stats_counts(db, scope)
            assert second["traffic"] == 0
            bracket2 = await graph_svc._series_bracket(
                db, "traffic", start, end, [ids.onu])
            assert bracket2[1] > bracket1[1]
            assert bracket2[2] == frozenset()
    finally:
        graph_svc._stats_count_cache.clear()
        if epoch_cache is not None:
            epoch_cache.clear()
        await _cleanup_graph_onu(ids)


@pytest.mark.asyncio
async def test_e328_5_batch_keys_force_custom_plan():
    """Statement pertama batch hapus adalah set_config
    force_custom_plan transaksi-lokal, sebelum statement kunci."""
    await _require_db()
    from sqlalchemy import event

    tag = _tag()
    ids = await _seed_graph_onu(tag, "bk")
    from datetime import UTC, datetime

    async with SessionLocal() as db:
        db.add(_traffic(ids.onu, ids.serial, datetime.now(UTC),
                        1000, 500))
        await db.commit()
    statements = []

    def capture(conn, cursor, statement, parameters, context,
                executemany):
        statements.append(statement)

    sync_engine = engine.sync_engine
    event.listen(sync_engine, "before_cursor_execute", capture)
    try:
        async with SessionLocal() as db:
            keys = await graph_svc._batch_keys(
                db, OnuTrafficHistory,
                [OnuTrafficHistory.onu_id == ids.onu], None)
            assert len(keys) == 1
    finally:
        event.remove(sync_engine, "before_cursor_execute", capture)
        await _cleanup_graph_onu(ids)
    assert statements
    assert "plan_cache_mode" in statements[0]
    assert "force_custom_plan" in statements[0]
