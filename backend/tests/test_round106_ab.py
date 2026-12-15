"""Putaran 106 (A API + B lapisan data).

B1 Balapan ubah tipe VLAN vs pengikatan VLAN ke ONU: update_vlan
   membaca baris tanpa kunci, _ensure_unused meValue keadaan sebelum
   penugasan bersamaan commit, lalu tipe berpindah menjadi management
   di bawah ONU yang baru terikat (authorize/set VLAN/attached/port
   membaca master tanpa kunci). update_vlan kini mengunci baris FOR
   UPDATE sejak baca tulis; jalur pengikatan membaca master dengan
   FOR SHARE sampai commit (onu_repo.lock_vlan_share), dan aksi
   langsung mengecek ulang master terikat di dalam kunci tulis
   sebelum CLI. Kunci yang sama menutup balapan hapus push_delete
   yang sebelumnya bisa meledak StaleDataError 500.
B2 Penggantian primer attached-vlans menunjuk master management:
   primer lama keluar dari daftar, nomor tersisa pertama bisa VLAN
   management yang dipertahankan dari device (nomor manajemen IP
   Manajemen ikut di service_vlan_ids), dan bentuk lama menjadikannya
   primer. _replacement_primary_vlan_id kini memilih nomor tersisa
   pertama yang punya master non-management, dikunci FOR SHARE.
B3 StaleDataError (UPDATE/DELETE ORM mengenai 0 baris karena baris
   dihapus/diubah bersamaan) jatuh ke handler 500 generik. Itu
   konflik keadaan klien: handler khusus menjawab 409 jujur.
A1 PUT settings TR-069 dan VPN menerima null eksplisit diam-diam
   lalu menjawab 200 dengan Value lama. Kedua skema kini PatchModel
   (null eksplisit 422) dan service TR-069 menjaga gerbang yang sama
   for pemanggil non-router.
A2 pon_change_zone menghitung rowcount UPDATE polos: ONU yang zone
   nya sudah sama ikut terhitung affected dan log mengklaim
   perpindahan yang is not terjadi. UPDATE kini only menyentuh
   baris yang zone-nya benar-benar berbeda.
A3 port_config_entry menyimpan allowed_vlans mentah (duplikat/urutan
   kiriman) sedangkan builder mengirim bentuk kanonis dedup+urut,
   sehingga modal menampilkan konfigurasi yang is not sama dengan
   device. Entri kini menyimpan hasil validate_vlans yang sama.
Temuan auditor A/B putaran 106 yang ikut ditutup:
A1 Decimal NaN on kolom Numeric membuat valid_rx_dbm melempar
   InvalidOperation: histori signal dan ekspor CSV 500 permanen.
   Value non-finite kini tanpa bacaan di satu definisi valid_rx_dbm.
A2 Endpoint aksi ONU membuang active_job_id dan header galat saat
   menerjemahkan AppError menjadi ActionResult: konflik enqueue
   409 kini membawa active_job_id dan Retry-After diteruskan.
A3 Password VPN berkarakter kontrol diterima lalu skrip MikroTik
   permanen 422: is rejected di skema dan service dengan definisi
   _rsc_quote yang sama; item route dibatasi 43 characters dan gema
   route di detail galat dipotong.
A4 Preset menyimpan bridging + wan_mode layanan yang ditolak
   authorize: _validate_preset_refs kini menolak pasangan itu dari
   keadaan akhir (frontend PresetDrawer perlu mengirim webpage
   for bridging, dicatat di laporan for induk).
A5 Lockout login 429 tanpa Retry-After dan pesan 15-minute time limit tetap:
   kini sisa jendela geser yang jujur on pesan dan header.
A6 uint() ACS dan port NBI mentah memakai int() tanpa batas digit:
   string digit raksasa dari pohon device membuat ringkasan 500.
   Keduanya kini lewat strict_int.
P1 Hapus profil TR-069/speed balapan job push/apply yang sedang
   CLI: profil dikunci FOR SHARE di handler dan FOR UPDATE di
   hapus/edit TR-069 (speed profile sudah FOR UPDATE), sehingga
   hapus menunggu lalu menjawab 409 dari keadaan segar.
P3 Management IP statis jalur aksi langsung only dicek di prepare:
   kini dicek ulang di dalam kunci tulis dengan kunci advisory
   per (olt, vlan, ip), pola IP WAN putaran 91.
P4 update_olt_settings menulis dict settings utuh dari potret
   tanpa kunci: kini lock_olt sejak baca tulis.
P5 Lantai kapasitas default PON balapan klaim index authorize:
   cek lantai mengunci semua PON OLT berurutan id, authorize
   eksplisit mengunci PON dan membaca ulang OLT di bawahnya, dan
   worker membaca ulang OLT after kunci PON.
P7 Laju LIVE _bps only menolak delta di atas 2^42 sehingga reset
   counter 32-bit tampil sebagai laju masuk akal: kini penjaga
   separuh modulus yang sama dengan sampler histori.
P8 Cap health_cli_at/health_snmp_at memakai waktu fase health,
   not waktu pra-baca: kini fetched_at pra-baca.
Paku tiga bug 2026-12-02: status perhatian Value enum sah,
   rx_power_dbm angka, interval date_bin timedelta.

Tes DB nyata skip bila Postgres mati (pola putaran sebelumnya).
"""

import uuid
from datetime import timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import delete, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm.exc import StaleDataError

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import onu_repo
from app.schemas.olt import PonZoneChange
from app.schemas.tr069 import Tr069SettingsUpdate
from app.schemas.vlan import VlanUpdate
from app.schemas.vpn import VpnSettingsUpdate
from app.services import graph_data_service, olt_service, tr069_service, vlan_service
from app.services.onu_action_service import (
    _replacement_primary_vlan_id,
    port_config_entry,
)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _superadmin() -> User:
    return User(id=1, username="r106", full_name="R106",
                password_hash="x", role="superadmin")


# --- A1: null eksplisit pada settings ----------------------------------------


@pytest.mark.parametrize("field", ["enabled", "nbi_url", "cwmp_url"])
def test_tr069_settings_null_eksplisit_ditolak(field):
    with pytest.raises(PydanticValidationError):
        Tr069SettingsUpdate(**{field: None})


@pytest.mark.parametrize("field", ["enabled", "server_host", "port", "subnet"])
def test_vpn_settings_null_eksplisit_ditolak(field):
    with pytest.raises(PydanticValidationError):
        VpnSettingsUpdate(**{field: None})


def test_settings_parsial_tetap_sah():
    assert Tr069SettingsUpdate(cwmp_url="http://10.0.0.1:7547").model_dump(
        exclude_unset=True) == {"cwmp_url": "http://10.0.0.1:7547"}
    assert VpnSettingsUpdate(server_host="vpn.example").model_dump(
        exclude_unset=True) == {"server_host": "vpn.example"}
    assert Tr069SettingsUpdate().model_dump(exclude_unset=True) == {}


class _SettingsDb:
    """DB palsu settings: get selalu None (Value bawaan), commit dicatat."""

    def __init__(self):
        self.commits = 0
        self.added = []

    async def get(self, _model, _key):
        return None

    async def scalar(self, _stmt):
        # get_settings membaca kolom value saja (putaran 276 E).
        return None

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1


async def test_tr069_update_settings_null_service_ditolak():
    db = _SettingsDb()
    with pytest.raises(ValidationAppError):
        await tr069_service.update_settings(db, {"cwmp_url": None}, _superadmin())
    assert db.commits == 0
    assert db.added == []


async def test_tr069_update_settings_sah_tetap_jalan():
    db = _SettingsDb()
    out = await tr069_service.update_settings(
        db, {"cwmp_url": "http://10.0.0.2:7547"}, _superadmin())
    assert out["cwmp_url"] == "http://10.0.0.2:7547"
    assert db.commits == 1


# --- A3: port_config_entry kanonis -------------------------------------------


def test_port_config_entry_allowed_kanonis():
    _section, _key, value = port_config_entry("eth-port", {
        "port": 1, "enabled": True, "mode": "trunk",
        "allowed_vlans": [300, 100, 100, 200]})
    assert value["allowed_vlans"] == [100, 200, 300]


def test_port_config_entry_wifi_allowed_kanonis_dan_mode_lan_kosong():
    _s, _k, wifi = port_config_entry("wifi-port", {
        "port": 1, "enabled": True, "mode": "hybrid", "vlan_id": 100,
        "allowed_vlans": [200, 100, 200], "ssid": "X"})
    assert wifi["allowed_vlans"] == [100, 200]
    _s, _k, lan = port_config_entry("eth-port", {
        "port": 1, "enabled": True, "mode": "lan", "vlan_id": 100,
        "allowed_vlans": [300, 100]})
    assert lan["allowed_vlans"] == []
    assert lan["vlan_id"] == 100


# --- B3: StaleDataError 409 ---------------------------------------------------


async def test_stale_data_error_handler_409():
    from app.main import app, stale_data_error_handler

    assert app.exception_handlers[StaleDataError] is stale_data_error_handler
    request = SimpleNamespace(method="PATCH", url=SimpleNamespace(path="/api/zones/1"))
    response = await stale_data_error_handler(
        request, StaleDataError("UPDATE expected 1 row, 0 matched"))
    assert response.status_code == 409
    assert b"changed concurrently" in response.body


# --- B1: bentuk kunci ----------------------------------------------------------


class _CaptureDb:
    """DB palsu penangkap statement scalar/execute."""

    def __init__(self, scalar_result=None, rows=None):
        self.statements = []
        self._scalar_result = scalar_result
        self._rows = rows or []

    async def scalar(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        return self._scalar_result

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        rows = self._rows
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: rows))


def _pg_sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


async def test_lock_vlan_share_memakai_for_share():
    db = _CaptureDb(scalar_result=SimpleNamespace(id=7))
    row = await onu_repo.lock_vlan_share(db, 7)
    assert row.id == 7
    assert "FOR SHARE" in _pg_sql(db.statements[0])


async def test_lock_vlans_share_urut_dan_dedup():
    db = _CaptureDb(rows=[])
    assert await onu_repo.lock_vlans_share(db, []) == {}
    assert db.statements == []
    await onu_repo.lock_vlans_share(db, [9, 3, 9, 5])
    sql = _pg_sql(db.statements[0])
    assert "FOR SHARE" in sql
    assert "ORDER BY vlans.id" in sql
    params = db.statements[0].compile(dialect=postgresql.dialect()).params
    assert sorted(params.values())[0] == [3, 5, 9] or [3, 5, 9] in params.values()


async def test_update_vlan_bacaan_terkunci_hilang_404():
    vlan = SimpleNamespace(id=11, olt_id=None, type="internet")

    class _Db(_CaptureDb):
        async def get(self, _model, _id):
            return vlan

    db = _Db(scalar_result=None)
    with pytest.raises(NotFoundError):
        await vlan_service.update_vlan(
            db, 11, VlanUpdate(type="management"), _superadmin())
    assert "FOR UPDATE" in _pg_sql(db.statements[0])
    assert "FOR SHARE" not in _pg_sql(db.statements[0])


# --- B2: primer pengganti bukan management ------------------------------------


class _PrimaryDb:
    """DB palsu kontrak dua statement putaran 108: execute menjawab
    kandidat (id, vlan_id, olt_id) non-management for nomor yang
    diminta, dan baris terkunci FOR SHARE sebagai (type,
    is_active) sejak putaran 205."""

    def __init__(self, masters):
        # masters: {(vlan_id, olt_id|None): SimpleNamespace(id, type)}
        self.masters = masters
        self.sqls = []

    async def execute(self, stmt, *args, **kwargs):
        compiled = stmt.compile(dialect=postgresql.dialect())
        self.sqls.append(str(compiled))
        if "FOR SHARE" in str(compiled):
            candidate_id = next(iter(compiled.params.values()))
            locked = None
            for row in self.masters.values():
                if row.id == candidate_id:
                    locked = (row.type, getattr(row, "is_active", True))
                    break

            class _LockResult:
                def first(self):
                    return locked

            return _LockResult()
        numbers = next((v for v in compiled.params.values()
                        if isinstance(v, (list, tuple))), [])
        # Putaran 232: query kandidat membaca semua baris master
        # nomor yang diminta (id, vlan_id, olt_id, type,
        # is_active); presedensi tipe dinilai service, bukan
        # saringan SQL fake ini.
        rows = [(row.id, number, olt_id, row.type,
                 getattr(row, "is_active", True))
                for (number, olt_id), row in self.masters.items()
                if number in numbers]

        class _Result:
            def all(self):
                return list(rows)

        return _Result()


def _master(mid, mtype):
    return SimpleNamespace(id=mid, type=mtype)


async def test_primer_pengganti_melewati_management():
    onu = SimpleNamespace(olt_id=9001)
    db = _PrimaryDb({
        (200, 9001): _master(20, "management"),
        (300, 9001): _master(30, "internet"),
    })
    assert await _replacement_primary_vlan_id(db, onu, [200, 300]) == 30
    # Bacaan kandidat membaca tipe semua baris master nomor
    # yang diminta (presedensi dinilai service, putaran 232),
    # dan baris terpilih dikunci FOR SHARE (kontrak dua
    # statement putaran 108).
    assert "vlans.type" in db.sqls[0]
    assert "FOR SHARE" in db.sqls[-1]
    assert len(db.sqls) == 2


async def test_primer_pengganti_hanya_management_kosong():
    onu = SimpleNamespace(olt_id=9001)
    db = _PrimaryDb({(200, None): _master(20, "management")})
    assert await _replacement_primary_vlan_id(db, onu, [200]) is None


async def test_primer_pengganti_global_cadangan():
    onu = SimpleNamespace(olt_id=9001)
    db = _PrimaryDb({(100, None): _master(10, "internet")})
    assert await _replacement_primary_vlan_id(db, onu, [100]) == 10


# --- DB nyata -------------------------------------------------------------------


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r106_{tag}", full_name=tag,
                     password_hash="x", role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r106_{tag}", host="192.0.2.106", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=32000 + int(tag, 16) % 14000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
    return SimpleNamespace(admin=admin, olt=olt, pon=pon)


async def _cleanup(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            (ActivityLog.user_id == ids.admin.id)
            | (ActivityLog.olt_id == ids.olt.id)))
        await db.execute(delete(Onu).where(Onu.olt_id == ids.olt.id))
        await db.execute(delete(Vlan).where(Vlan.olt_id == ids.olt.id))
        await db.execute(delete(Zone).where(Zone.owner_id == ids.admin.id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt.id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt.id))
        await db.execute(delete(User).where(User.id == ids.admin.id))
        await db.commit()


async def _add_vlan(db, ids, vlan_id: int, *, type="internet"):
    vlan = Vlan(olt_id=ids.olt.id, vlan_id=vlan_id,
                name=f"r106-{ids.admin.id}-{vlan_id}", type=type,
                is_active=True)
    db.add(vlan)
    await db.flush()
    return vlan


async def test_db_ubah_tipe_vlan_terikat_onu_boleh_primer_dihitung_ulang():
    # Keputusan pemilik 2026-12-09: tipe adalah klasifikasi aplikasi,
    # jadi mengoreksi VLAN manajemen device yang master-nya
    # bertipe internet boleh walau terpasang sebagai service VLAN;
    # primer ONU dihitung ulang dalam transaksi yang sama.
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    ids = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            mgmt = await _add_vlan(db, ids, 1061)
            svc = await _add_vlan(db, ids, 1063)
            onu = Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id, onu_index=1,
                      serial_number=f"R106{ids.admin.id}A", status="online",
                      config_state="success", vlan_id=mgmt.id,
                      service_vlan_ids=[1061, 1063], wan_vlan=1063)
            db.add(onu)
            await db.commit()
            mgmt_id, svc_id, onu_id = mgmt.id, svc.id, onu.id
        async with SessionLocal() as db:
            updated = await vlan_service.update_vlan(
                db, mgmt_id, VlanUpdate(type="management"), ids.admin)
            assert updated.type == "management"
        async with SessionLocal() as db:
            onu = await db.get(Onu, onu_id)
            # Primer berpindah ke VLAN layanan berikutnya; daftar
            # layanan device tidak disentuh.
            assert onu.vlan_id == svc_id
            assert onu.service_vlan_ids == [1061, 1063]
    finally:
        await _cleanup(ids)


async def test_db_ubah_tipe_ke_management_ditolak_vlan_wan():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    ids = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 1064)
            db.add(Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id, onu_index=1,
                       serial_number=f"R106{ids.admin.id}W", status="online",
                       config_state="success", wan_vlan=1064,
                       service_vlan_ids=[1064]))
            await db.commit()
            vlan_id = vlan.id
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="WAN VLAN"):
                await vlan_service.update_vlan(
                    db, vlan_id, VlanUpdate(type="management"), ids.admin)
    finally:
        await _cleanup(ids)


async def test_db_ubah_tipe_ke_management_ditolak_preset_dan_profil():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    from app.models.onu_preset import OnuPreset
    from app.models.onu_type import OnuType
    from app.models.speed_profile import SpeedProfile

    ids = await _seed(uuid.uuid4().hex[:8])
    preset_id = profile_id = otype_id = None
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 1065)
            otype = OnuType(name=f"R106T{ids.admin.id}")
            db.add(otype)
            await db.flush()
            preset = OnuPreset(owner_id=ids.admin.id,
                               name=f"r106-{ids.admin.id}-preset",
                               onu_type_id=otype.id, vlan=1065)
            db.add(preset)
            await db.commit()
            vlan_id, preset_id, otype_id = vlan.id, preset.id, otype.id
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="preset"):
                await vlan_service.update_vlan(
                    db, vlan_id, VlanUpdate(type="management"), ids.admin)
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id == preset_id))
            preset_id = None
            profile = SpeedProfile(name=f"r106-{ids.admin.id}-sp",
                                   direction="download", speed_kbps=1000,
                                   olt_id=ids.olt.id, vlan_db_id=vlan_id)
            db.add(profile)
            await db.commit()
            profile_id = profile.id
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="speed profile"):
                await vlan_service.update_vlan(
                    db, vlan_id, VlanUpdate(type="management"), ids.admin)
    finally:
        async with SessionLocal() as db:
            if preset_id is not None:
                await db.execute(delete(OnuPreset).where(
                    OnuPreset.id == preset_id))
            if profile_id is not None:
                await db.execute(delete(SpeedProfile).where(
                    SpeedProfile.id == profile_id))
            if otype_id is not None:
                await db.execute(delete(OnuType).where(
                    OnuType.id == otype_id))
            await db.commit()
        await _cleanup(ids)


async def test_db_ubah_tipe_dari_management_ditolak_profil_tr069():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    from app.models.tr069 import Tr069Profile

    ids = await _seed(uuid.uuid4().hex[:8])
    profile_id = None
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 1066, type="management")
            profile = Tr069Profile(
                name=f"r106-{ids.admin.id}-mgmt",
                acs_url="http://10.0.0.1:7547", is_active=True,
                mgmt_vlan=1066)
            db.add(profile)
            await db.commit()
            vlan_id, profile_id = vlan.id, profile.id
        async with SessionLocal() as db:
            with pytest.raises(ConflictError, match="TR-069"):
                await vlan_service.update_vlan(
                    db, vlan_id, VlanUpdate(type="internet"), ids.admin)
    finally:
        async with SessionLocal() as db:
            if profile_id is not None:
                await db.execute(delete(Tr069Profile).where(
                    Tr069Profile.id == profile_id))
            await db.commit()
        await _cleanup(ids)


async def test_db_kunci_for_share_menahan_ubah_tipe():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    import asyncio

    ids = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            vlan = await _add_vlan(db, ids, 1062)
            await db.commit()
            vlan_id = vlan.id
        # Sesi pengikat memegang FOR SHARE + sisipan ONU belum commit:
        # ubah tipe harus menunggu kunci, lalu sesudah pengikat commit
        # ia berjalan atas keadaan segar: tipe berpindah dan primer
        # ONU yang baru terikat dihitung ulang (bukan menunjuk master
        # management, bukan pula ditolak mentah).
        async with SessionLocal() as binder:
            locked = await onu_repo.lock_vlan_share(binder, vlan_id)
            assert locked is not None and locked.type == "internet"
            binder.add(Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id,
                           onu_index=2,
                           serial_number=f"R106{ids.admin.id}B",
                           status="online", config_state="success",
                           vlan_id=vlan_id))
            await binder.flush()

            async def _try_update():
                async with SessionLocal() as db:
                    return await vlan_service.update_vlan(
                        db, vlan_id, VlanUpdate(type="management"), ids.admin)

            task = asyncio.create_task(_try_update())
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
            await binder.commit()
            updated = await asyncio.wait_for(task, timeout=10)
            assert updated.type == "management"
        async with SessionLocal() as db:
            onu = await db.scalar(select(Onu).where(
                Onu.serial_number == f"R106{ids.admin.id}B"))
            assert onu is not None and onu.vlan_id is None
    finally:
        await _cleanup(ids)


async def test_db_primer_pengganti_nyata():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    ids = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            mgmt = await _add_vlan(db, ids, 1063, type="management")
            inet = await _add_vlan(db, ids, 1064)
            await db.commit()
            onu = SimpleNamespace(olt_id=ids.olt.id)
            assert await _replacement_primary_vlan_id(
                db, onu, [1063, 1064]) == inet.id
            assert await _replacement_primary_vlan_id(
                db, onu, [1063]) is None
            assert mgmt.id != inet.id
    finally:
        await _cleanup(ids)


async def test_db_hapus_profil_tr069_menunggu_kunci_push():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    import asyncio

    from app.models.tr069 import Tr069Profile
    from app.services import tr069_service

    ids = await _seed(uuid.uuid4().hex[:8])
    profile_id = None
    try:
        async with SessionLocal() as db:
            profile = Tr069Profile(
                name=f"r106-{ids.admin.id}-p",
                acs_url="http://10.0.0.1:7547", is_active=True)
            db.add(profile)
            await db.commit()
            profile_id = profile.id
        async with SessionLocal() as pusher:
            locked = await pusher.scalar(
                select(Tr069Profile).where(Tr069Profile.id == profile_id)
                .with_for_update(read=True))
            assert locked is not None
            pusher.add(Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id,
                           onu_index=3,
                           serial_number=f"R106{ids.admin.id}T",
                           status="online", config_state="success",
                           tr069_profile_id=profile_id))
            await pusher.flush()

            async def _try_delete():
                async with SessionLocal() as db:
                    return await tr069_service.delete_profile(
                        db, profile_id, ids.admin)

            task = asyncio.create_task(_try_delete())
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
            await pusher.commit()
            with pytest.raises(ConflictError):
                await asyncio.wait_for(task, timeout=10)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.olt_id == ids.olt.id))
            if profile_id is not None:
                await db.execute(delete(Tr069Profile).where(
                    Tr069Profile.id == profile_id))
            await db.commit()
        await _cleanup(ids)


async def test_db_pon_change_zone_hanya_yang_berubah():
    if not await _db_up():
        pytest.skip("Postgres is not terjangkau")
    ids = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            za = Zone(owner_id=ids.admin.id, name=f"r106-{ids.admin.id}-a")
            zb = Zone(owner_id=ids.admin.id, name=f"r106-{ids.admin.id}-b")
            db.add_all([za, zb])
            await db.flush()
            for idx, zone_id in ((1, za.id), (2, za.id), (3, zb.id), (4, None)):
                db.add(Onu(olt_id=ids.olt.id, pon_port_id=ids.pon.id,
                           onu_index=idx,
                           serial_number=f"R106{ids.admin.id}Z{idx}",
                           status="online", config_state="success",
                           zone_id=zone_id))
            await db.commit()
            za_id = za.id
        async with SessionLocal() as db:
            result = await olt_service.pon_change_zone(
                db, ids.olt.id, 1, 1, PonZoneChange(zone_id=za_id), ids.admin)
            # Hanya ONU zone B dan tanpa zone yang benar-benar berpindah.
            assert result.affected == 2
            assert result.updated_onus == 2
        async with SessionLocal() as db:
            result = await olt_service.pon_change_zone(
                db, ids.olt.id, 1, 1, PonZoneChange(zone_id=za_id), ids.admin)
            assert result.affected == 0
        async with SessionLocal() as db:
            result = await olt_service.pon_change_zone(
                db, ids.olt.id, 1, 1, PonZoneChange(zone_id=None), ids.admin)
            assert result.affected == 4
    finally:
        await _cleanup(ids)


# --- Temuan auditor A/B putaran 106 ---------------------------------------------


def test_valid_rx_dbm_decimal_nonfinite_tanpa_bacaan():
    from decimal import Decimal

    from app.core.signal import rx_bucket, valid_rx_dbm
    from app.schemas.onu import SignalPoint

    for bad in (Decimal("NaN"), Decimal("Infinity"), Decimal("-Infinity")):
        assert valid_rx_dbm(bad) is None
        assert rx_bucket(bad) == "los"
    assert valid_rx_dbm(Decimal("-24.70")) == Decimal("-24.70")
    point = SignalPoint(
        sampled_at="2026-12-06T00:00:00Z", rx_power_dbm=Decimal("NaN"),
        tx_power_dbm=None,
        olt_rx_power_dbm=Decimal("Infinity"), status="online")
    dumped = point.model_dump(mode="json")
    assert dumped["rx_power_dbm"] is None
    assert dumped["olt_rx_power_dbm"] is None


async def test_action_result_meneruskan_active_job_id_dan_header(monkeypatch):
    from app.core.exceptions import ConflictError, TooManyRequestsError
    from app.routers import onu_actions
    from app.services import onu_action_service

    async def conflict(*_a, **_kw):
        raise ConflictError("Job still running", extra={"active_job_id": 555})

    monkeypatch.setattr(onu_action_service, "run_action", conflict)
    response = SimpleNamespace(status_code=200, headers={})
    out = await onu_actions.run_action(
        1, "mgmt-ip", {}, response, db=None, user=_superadmin())
    assert response.status_code == 409
    assert out.active_job_id == 555
    assert out.ok is False

    async def cooldown(*_a, **_kw):
        raise TooManyRequestsError("Cooldown", headers={"Retry-After": "7"})

    monkeypatch.setattr(onu_action_service, "run_action", cooldown)
    response = SimpleNamespace(status_code=200, headers={})
    await onu_actions.run_action(
        1, "reboot", {}, response, db=None, user=_superadmin())
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "7"


def test_vpn_password_karakter_kontrol_ditolak():
    from app.schemas.vpn import VpnTunnelCreate, VpnTunnelUpdate

    for bad in ("abc\x01def", "abc\x00def", "abc\x1bdef", "abc\x7fdef"):
        with pytest.raises(PydanticValidationError):
            VpnTunnelCreate(username="mikrotik-9", password=bad)
        with pytest.raises(PydanticValidationError):
            VpnTunnelUpdate(password=bad)
    ok = VpnTunnelCreate(username="mikrotik-9", password="sandi-bagus_9")
    assert ok.username == "mikrotik-9"
    with pytest.raises(PydanticValidationError):
        VpnTunnelCreate(username="mikrotik-9", password="sandi-bagus",
                        routes=["10.0.0.0/" + "1" * 100])


async def test_preset_bridging_wan_layanan_ditolak():
    from app.schemas.master_data import OnuPresetCreate
    from app.services import master_data_service

    class _Db:
        async def get(self, *_a):
            raise AssertionError("gerbang mode must be menolak sebelum query")

    with pytest.raises(ValidationAppError):
        await master_data_service._validate_preset_refs(
            _Db(), OnuPresetCreate(name="P", onu_type_id=1,
                                   onu_mode="bridging"),
            _superadmin())
    with pytest.raises(ValidationAppError):
        await master_data_service._validate_preset_refs(
            _Db(), OnuPresetCreate(name="P", onu_type_id=1,
                                   onu_mode="bridging", wan_mode="pppoe"),
            _superadmin())


def test_lockout_429_retry_after_jujur():
    from app.services import auth_service

    key = ("192.0.2.1", "r106lock")
    auth_service._fails.pop(key, None)
    try:
        for _ in range(auth_service.MAX_FAILS):
            auth_service._record_fail(key)
        exc = auth_service._lockout_error(key)
        assert exc.status_code == 429
        sisa = int(exc.headers["Retry-After"])
        assert 1 <= sisa <= auth_service.WINDOW_S
        assert str(sisa) in exc.message
    finally:
        auth_service._fails.pop(key, None)


def test_fh_rule_digit_raksasa_tidak_meledak():
    from app.services import genieacs_service as acs

    node = {"WanPort": {"_value": "9" * 5000},
            "Direction": {"_value": "8" * 5000}}
    rule = acs._fh_rule_from_node(node)
    assert rule["wan_port"] is None
    assert rule["direction"] is None
    ok = acs._fh_rule_from_node({"WanPort": {"_value": "8080"}})
    assert ok["wan_port"] == 8080


def test_bps_live_reset_counter_32bit_none():
    from app.services.onu_traffic_service import _bps

    assert _bps(2**31, 0, 32, 120) is None
    # Wrap sah kecil tetap menghasilkan laju.
    assert _bps(2**32 - 1000, 500, 32, 1) == 1500 * 8
    assert _bps(1000, 2000, 64, 1) == 8000


async def test_update_olt_settings_mengunci_baris(monkeypatch):
    from app.schemas.olt_settings import OltSettingsUpdate
    from app.services import olt_service

    def _olt(settings):
        return Olt(id=3, name="R106", host="192.0.2.3", vendor="zte",
                   model="C320", cli_protocol="ssh", cli_port=22,
                   cli_username="x", cli_password_enc=b"x",
                   snmp_version="2c", snmp_port=161,
                   snmp_community_enc=b"x", max_onu_per_port=128,
                   settings=settings)

    olt = _olt({})
    locked = _olt({"signal_warn_dbm": -25.0})
    seen = {}

    async def fake_get_olt(_db, _id, _user):
        return olt

    async def fake_lock_olt(_db, _id):
        seen["locked"] = True
        # populate_existing menyegarkan instance identity-map yang
        # sama: tiru dengan menyalin nilai terkunci ke olt awal.
        olt.settings = locked.settings
        return olt

    monkeypatch.setattr(olt_service, "get_olt", fake_get_olt)
    monkeypatch.setattr(olt_service.olt_repo, "lock_olt", fake_lock_olt)

    class _Db:
        async def rollback(self):
            pass

        async def refresh(self, _obj):
            pass

    monkeypatch.setattr(olt_service, "_refresh_actor", lambda *_a: _noop())
    out = await olt_service.update_olt_settings(
        _Db(), 3, OltSettingsUpdate(), _superadmin())
    assert seen.get("locked") is True
    assert out.signal_warn_dbm == -25.0


async def _noop():
    return None


def test_pon_capacity_floor_mengunci_pon():
    import inspect

    from app.services import olt_service

    src = inspect.getsource(olt_service._check_pon_capacity_floor)
    assert "with_for_update()" in src
    assert "order_by(_PonPort.id)" in src


def test_lock_static_mgmt_ip_bentuk_advisory():
    import inspect

    src = inspect.getsource(onu_repo.lock_static_mgmt_ip)
    assert "pg_advisory_xact_lock" in src
    assert "static-mgmt-ip" in src


# --- Paku tiga bug 2026-12-02 ---------------------------------------------------


def test_status_perhatian_nilai_enum_sah():
    from app.models.onu import OnuStatus

    assert set(onu_repo.ATTENTION_DOWN_STATUSES) <= set(OnuStatus.enums)


def test_rx_power_dbm_respons_angka():
    from decimal import Decimal

    from app.schemas.onu import OnuRow

    base = {name: None for name in OnuRow.model_fields}
    base.update({
        "id": 1, "serial_number": "HWTC00000001", "olt_id": 1,
        "olt_name": "OLT", "slot": 1, "port": 1, "status": "online",
        "config_state": "configured",
        "rx_power_dbm": Decimal("-24.70"),
    })
    dumped = OnuRow.model_validate(base).model_dump(mode="json")
    assert dumped["rx_power_dbm"] == -24.7
    assert isinstance(dumped["rx_power_dbm"], float)


def test_interval_date_bin_timedelta():
    assert isinstance(graph_data_service.ROLLUP_BUCKET, timedelta)
