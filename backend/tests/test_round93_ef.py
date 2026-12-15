"""Putaran 93 area E (kinerja) + F (tes).

E1: _egress_provers bulk set_onu_vlan membayar satu query per OLT
tujuan; kini satu pernyataan window for semua OLT.
E2: cadangan Management IP _match_devices membandingkan
CAST(ip_address AS VARCHAR) sehingga cabang OR-nya is not bisa
memakai indeks (BitmapOr mustahil, pemindaian penuh onus) dan host
hostname dari ConnectionRequestURL ikut menjadi parameter teks;
kini host dikanonikkan sebagai IP (hostname dibuang, bentuk IPv6
expanded menyatu ke bentuk kanonis) dan dibandingkan langsung ke
kolom INET, ditopang indeks parsial baru.
E3: pencarian profil tcont manajemen menembak sampai tiga scalar
berurutan (voipmng/mgmt/mng); kini satu scalar berurutan peringkat
pola yang sama persis.
F: anggaran statement jalur panas Dashboard dan Configured dipaku
supaya regresi N+1 is not lolos diam-diam.
"""

import uuid
from datetime import UTC, datetime
from ipaddress import IPv6Address
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.speed_profile import SpeedProfile
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.services import dashboard_service, onu_service, tr069_service
from app.services.onu_action_service import _mgmt_tcont_profile_name


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _sql(stmt) -> str:
    # Tanpa literal_binds: nilai JSONB/INET tidak punya renderer
    # literal; nilai bind diperiksa terpisah lewat _params.
    return str(stmt.compile(dialect=postgresql.dialect()))


def _params(stmt) -> list:
    compiled = stmt.compile(dialect=postgresql.dialect())
    flat: list = []
    for value in compiled.params.values():
        if isinstance(value, list | tuple):
            flat.extend(value)
        else:
            flat.append(value)
    return flat


# ---------------------------------------------------------------- E1


class _EgressDb:
    """DB palsu _egress_provers: mencatat execute, mengembalikan
    baris (olt_id, onu_id) apa adanya seperti hasil SQL window."""

    def __init__(self, rows):
        self._rows = rows
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        return list(self._rows)


@pytest.mark.asyncio
async def test_egress_provers_satu_statement_untuk_semua_olt():
    db = _EgressDb([(1, 11), (1, 12), (3, 31)])
    vlan = SimpleNamespace(id=7, vlan_id=200)
    provers = await onu_service._egress_provers(db, vlan, [3, 1, 2, 1])
    assert len(db.stmts) == 1
    assert provers == {1: {11, 12}, 3: {31}}


@pytest.mark.asyncio
async def test_egress_provers_tanpa_olt_tanpa_query():
    db = _EgressDb([])
    provers = await onu_service._egress_provers(
        db, SimpleNamespace(id=7, vlan_id=200), [])
    assert provers == {}
    assert db.stmts == []


@pytest.mark.asyncio
async def test_egress_provers_sql_window_berbatas_dua_per_olt():
    db = _EgressDb([])
    await onu_service._egress_provers(
        db, SimpleNamespace(id=7, vlan_id=200), [1, 2])
    sql = _sql(db.stmts[0])
    assert "row_number()" in sql
    assert "PARTITION BY onus.olt_id" in sql
    assert "deleted_at IS NULL" in sql
    # Dua bukti egress yang sama dengan require_vlan_egress:
    # vlan_id utama dan daftar service VLAN.
    assert "onus.vlan_id =" in sql
    assert "@>" in sql
    assert "rn <=" in sql
    params = _params(db.stmts[0])
    assert 7 in params and 200 in params and 2 in params


@pytest.mark.asyncio
async def test_egress_provers_semantik_db():
    """Batas dua pembukti per OLT, isolasi antar-OLT, baris
    ter-soft-delete is not membuktikan, bukti lewat service_vlan_ids
    saja ikut terhitung."""
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        admin = User(username=f"r93_{tag}", full_name=tag,
                     password_hash="x", role="superadmin")
        db.add(admin)
        await db.flush()
        olts = []
        for i in range(3):
            olt = Olt(name=f"r93{tag}_{i}", host="192.0.2.93",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=admin.id, pon_port_count=16,
                      cli_port=23000 + int(tag, 16) % 1000 + i)
            db.add(olt)
            olts.append(olt)
        await db.flush()
        vlan = Vlan(olt_id=olts[0].id, vlan_id=200, name=f"r93_{tag}",
                    type="internet", is_active=True)
        db.add(vlan)
        await db.flush()
        pons = []
        for olt in olts:
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            pons.append(pon)
        await db.flush()

        def _onu(olt, pon, index, **kw):
            return Onu(olt_id=olt.id, pon_port_id=pon.id,
                       onu_index=index,
                       serial_number=f"R93{tag}{index:02d}{olt.id % 10}",
                       name="x", status="online",
                       config_state="success", **kw)

        now = datetime.now(UTC)
        rows = [
            # OLT 0: tiga pembukti vlan utama -> dibatasi dua.
            _onu(olts[0], pons[0], 1, vlan_id=vlan.id),
            _onu(olts[0], pons[0], 2, vlan_id=vlan.id),
            _onu(olts[0], pons[0], 3, vlan_id=vlan.id),
            # Pembukti ter-soft-delete tidak ikut.
            _onu(olts[0], pons[0], 4, vlan_id=vlan.id, deleted_at=now),
            # OLT 1: satu pembukti lewat service_vlan_ids saja.
            _onu(olts[1], pons[1], 1, service_vlan_ids=[100, 200]),
            # OLT 2: tanpa pembukti.
            _onu(olts[2], pons[2], 1, service_vlan_ids=[100]),
        ]
        db.add_all(rows)
        await db.commit()
        # Id ditangkap sebagai int polos: rollback di finally
        # meng-expire semua objek, akses atribut sesudahnya memicu
        # lazy refresh sinkron (MissingGreenlet) di sesi async.
        olt_ids = [o.id for o in olts]
        row_ids = [r.id for r in rows]
        vlan_pk = vlan.id
        admin_pk = admin.id
        try:
            provers = await onu_service._egress_provers(
                db, vlan, olt_ids)
            assert len(provers[olt_ids[0]]) == 2
            assert provers[olt_ids[0]] <= {row_ids[0], row_ids[1],
                                            row_ids[2]}
            assert provers[olt_ids[1]] == {row_ids[4]}
            assert olt_ids[2] not in provers
        finally:
            await db.rollback()
            await db.execute(delete(Onu).where(
                Onu.serial_number.like(f"R93{tag}%")))
            await db.execute(delete(Vlan).where(Vlan.id == vlan_pk))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id.in_(olt_ids)))
            await db.execute(delete(Olt).where(
                Olt.id.in_(olt_ids)))
            await db.execute(delete(User).where(User.id == admin_pk))
            await db.commit()


# ---------------------------------------------------------------- E2


class _MatchDb:
    def __init__(self, rows):
        self._rows = rows
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        rows = self._rows

        class _R:
            def scalars(self):
                class _S:
                    def all(self):
                        return rows

                return _S()

        return _R()


def _device(serial, cr_url=None):
    mgmt = {}
    if cr_url:
        mgmt = {"ManagementServer": {
            "ConnectionRequestURL": {"_value": cr_url}}}
    return {"_id": f"dev-{serial}",
            "InternetGatewayDevice": {
                "DeviceInfo": {"SerialNumber": {"_value": serial}},
                **mgmt}}


def _superadmin():
    return User(id=1, username="admin", role="superadmin")


@pytest.mark.asyncio
async def test_match_devices_ip_tanpa_cast_teks_dan_hostname_dibuang():
    onu = Onu(id=12, serial_number="ZTEGC18DB646", olt_id=1,
              ip_address="10.111.199.172")
    db = _MatchDb([onu])
    matched = await tr069_service._match_devices(db, _superadmin(), [
        _device("ZTENQCPG2G19054", "http://10.111.199.172:7547/"),
        _device("ZTENQCPG2G19055", "http://acs.example.local:7547/"),
    ])
    assert matched.get("ZTENQCPG2G19054") is onu
    sql = _sql(db.stmts[0])
    assert "CAST(onus.ip_address AS VARCHAR)" not in sql
    # Host INET (putaran 661): pemegang ber-netmask ikut termuat,
    # tetap probe indeks ekspresi, bukan CAST teks pemindaian penuh.
    assert "host(onus.ip_address) IN" in sql
    params = _params(db.stmts[0])
    assert "10.111.199.172" in params
    assert "acs.example.local" not in params


@pytest.mark.asyncio
async def test_match_devices_ipv6_expanded_menyatu_kanonis():
    onu = Onu(id=13, serial_number="ZTEGC18DB647", olt_id=1,
              ip_address=IPv6Address("2001:db8::1"))
    matched = await tr069_service._match_devices(
        _MatchDb([onu]), _superadmin(),
        [_device("ZTENQCPG2G19056",
                 "http://[2001:0db8:0000:0000:0000:0000:0000:0001]:7547/")])
    assert matched.get("ZTENQCPG2G19056") is onu


@pytest.mark.asyncio
async def test_match_devices_hostname_saja_tidak_mencocokkan():
    onu = Onu(id=14, serial_number="ZTEGC18DB648", olt_id=1,
              ip_address="10.111.199.173")
    db = _MatchDb([onu])
    matched = await tr069_service._match_devices(
        db, _superadmin(),
        [_device("ZTENQCPG2G19057", "http://acs.example.local:7547/")])
    # Serial pabrik tidak berhubungan dengan serial GPON dan host
    # bukan IP: tidak ada bukti kecocokan.
    assert matched == {}
    sql = _sql(db.stmts[0])
    assert "ip_address IN" not in sql


@pytest.mark.asyncio
async def test_ip_matches_ipv6_dan_hostname():
    """Bukti identitas cadangan IP (ip_matches) memakai ekstraksi
    host kanonis yang sama dengan _match_devices: IPv6 berkurung
    siku cocok, hostname dan IP lain tidak."""
    from app.services.genieacs_service import GenieAcsClient

    client = GenieAcsClient("http://127.0.0.1:7559")
    raw6 = _device("ZTENQCPG2G19058",
                   "http://[2001:0db8::1]:7547/")
    assert client.ip_matches("2001:db8::1", raw6) is True
    assert client.ip_matches("2001:db8::2", raw6) is False
    raw_host = _device("ZTENQCPG2G19059",
                       "http://acs.example.local:7547/")
    assert client.ip_matches("10.111.199.172", raw_host) is False
    raw4 = _device("ZTENQCPG2G19060", "http://10.111.199.172:7547/")
    assert client.ip_matches("10.111.199.172", raw4) is True
    assert client.ip_matches("bukan-ip", raw4) is False
    assert client.ip_matches(None, raw4) is False


def test_cr_url_host_kanonis():
    from app.services import genieacs_service as acs

    assert acs.cr_url_host("http://10.111.199.172:7547/") == \
        "10.111.199.172"
    assert acs.cr_url_host("http://[2001:0DB8::1]:7547/") == \
        "2001:db8::1"
    assert acs.cr_url_host("http://acs.example.local:7547/") is None
    assert acs.cr_url_host("10.111.199.172:7547/") == "10.111.199.172"
    assert acs.canonical_ip("010.1.2.3") is None


# ---------------------------------------------------------------- E3


class _ScalarDb:
    """Fake sesi picker profil manajemen: satu execute
    mengembalikan baris (name, device_profile_id)."""

    def __init__(self, name, device_profile_id=None):
        self._row = SimpleNamespace(
            name=name, device_profile_id=device_profile_id)
        self.stmts = []

    async def execute(self, stmt):
        self.stmts.append(stmt)
        row = self._row
        return SimpleNamespace(first=lambda: row)


@pytest.mark.asyncio
async def test_mgmt_tcont_profile_satu_scalar():
    db = _ScalarDb("MGMT-10M")
    name = await _mgmt_tcont_profile_name(db, 5)
    assert name == "MGMT-10M"
    assert len(db.stmts) == 1
    # Nama perangkat diturunkan dari device_profile_id:
    # baris warisan VOIPMNG-10M menunjuk profil perangkat
    # SMARTOLT-VOIPMNG-10M (akhiran arah _UP dibuang).
    db2 = _ScalarDb("VOIPMNG-10M", "SMARTOLT-VOIPMNG-10M_UP")
    assert await _mgmt_tcont_profile_name(db2, 5) == "SMARTOLT-VOIPMNG-10M"
    sql = _sql(db.stmts[0])
    # Peringkat pola mendahului arah dan kepemilikan OLT: CASE
    # peringkat adalah kunci urut pertama, dan di dalam CASE itu
    # voipmng dinilai sebelum mgmt.
    order = sql.split("ORDER BY", 1)[1]
    assert order.lstrip().startswith("CASE")
    params = [str(p) for p in _params(db.stmts[0])]
    assert params.index("%voipmng%") < params.index("%mgmt%")
    assert "is_active" in sql


@pytest.mark.asyncio
async def test_mgmt_tcont_profile_prioritas_db():
    """Peringkat pola menang atas arah: profil voipmng arah download
    mengalahkan profil mgmt arah upload; tanpa voipmng, mgmt upload
    belongs to OLT mengalahkan mgmt download global; profil nonaktif tidak
    pernah dipilih."""
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        admin = User(username=f"r93p_{tag}", full_name=tag,
                     password_hash="x", role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r93p_{tag}", host="192.0.2.93", vendor="zte",
                  model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=24000 + int(tag, 16) % 1000)
        db.add(olt)
        await db.flush()

        def _profile(name, direction, olt_id, active=True):
            return SpeedProfile(
                name=f"{name}_{tag}", direction=direction,
                speed_kbps=10240, olt_id=olt_id, is_active=active)

        profiles = [
            _profile("mgmt-up", "upload", olt.id),
            _profile("mgmt-down", "download", None),
            _profile("mng-up", "upload", olt.id),
            _profile("voipmng-down", "download", None),
            _profile("voipmng-off", "upload", olt.id, active=False),
        ]
        db.add_all(profiles)
        await db.commit()
        # Id int polos: rollback di finally meng-expire objek ORM.
        olt_pk = olt.id
        admin_pk = admin.id
        profile_ids = [p.id for p in profiles]
        try:
            # voipmng aktif (download, global) menang atas mgmt upload.
            assert await _mgmt_tcont_profile_name(db, olt_pk) == \
                f"voipmng-down_{tag}"
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id == profile_ids[3]))
            await db.commit()
            # Tanpa voipmng aktif: mgmt upload OLT menang.
            assert await _mgmt_tcont_profile_name(db, olt_pk) == \
                f"mgmt-up_{tag}"
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id.in_([profile_ids[0], profile_ids[1]])))
            await db.commit()
            # Sisa mng upload.
            assert await _mgmt_tcont_profile_name(db, olt_pk) == \
                f"mng-up_{tag}"
        finally:
            await db.rollback()
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.name.like(f"%_{tag}")))
            await db.execute(delete(Olt).where(Olt.id == olt_pk))
            await db.execute(delete(User).where(User.id == admin_pk))
            await db.commit()


# ---------------------------------------------------------------- F


class _QueryCounter:
    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            head = _statement.strip().upper()
            if head.startswith(("BEGIN", "COMMIT", "ROLLBACK",
                                "SAVEPOINT", "RELEASE", "SET ")):
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute",
                     self._fn)
        return False


async def _seed_hot(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r93h_{tag}", full_name=tag,
                     password_hash="x", role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r93h_{tag}", host="192.0.2.93", vendor="zte",
                  model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=25000 + int(tag, 16) % 1000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        zone = Zone(name=f"r93h_{tag}", owner_id=admin.id)
        db.add_all([pon, zone])
        await db.flush()
        vlan = Vlan(olt_id=olt.id, vlan_id=300, name=f"r93h_{tag}",
                    type="internet", is_active=True)
        db.add(vlan)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R93H{tag}01", name="x",
                  status="online", config_state="success",
                  zone_id=zone.id, vlan_id=vlan.id)
        db.add(onu)
        await db.commit()
        # Nilai polos, bukan objek ORM: sesi seed ditutup sesudah
        # commit dan objek terlepas tidak boleh diakses lagi.
        return SimpleNamespace(admin_id=admin.id, olt_id=olt.id,
                               pon_id=pon.id, zone_id=zone.id,
                               vlan_id=vlan.id, onu_id=onu.id,
                               serial=onu.serial_number)


async def _cleanup_hot(ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(Vlan).where(Vlan.id == ids.vlan_id))
        await db.execute(delete(Zone).where(Zone.id == ids.zone_id))
        await db.execute(delete(PonPort).where(PonPort.id == ids.pon_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


@pytest.mark.asyncio
async def test_dashboard_summary_anggaran_statement():
    """Dashboard adalah jalur paling panas: enam statement data
    (aktivitas, hitungan per OLT, baris OLT, peta akses,
    perhatian, pending) after SET TRANSACTION; status OLT dan
    sinkron terakhir diturunkan dari baris OLT itu sendiri
    (putaran 111 E). Anggaran 6 is not memberi ruang N+1 per
    OLT/ONU masuk."""
    await _require_db()
    ids = await _seed_hot(_tag())
    try:
        async with SessionLocal() as db:
            viewer = await db.get(User, ids.admin_id)
            with _QueryCounter() as counter:
                out = await dashboard_service.summary(db, viewer)
        assert out["onu_by_status"].get("online", 0) >= 1
        assert counter.count <= 6, counter.statements
    finally:
        await _cleanup_hot(ids)


@pytest.mark.asyncio
async def test_search_onus_anggaran_statement():
    """Configured tanpa filter master: satu statement halaman.
    Dengan filter VLAN+zone: validasi master satu UNION ALL +
    satu statement halaman. Pencarian q=serial baris uji: basis
    data produksi punya ribuan ONU, jadi halaman pertama tanpa q
    is not menjamin baris uji tampil."""
    await _require_db()
    ids = await _seed_hot(_tag())
    try:
        async with SessionLocal() as db:
            viewer = await db.get(User, ids.admin_id)
            with _QueryCounter() as counter:
                rows, _total = await onu_service.search_onus(
                    db, viewer, q=ids.serial, sort="serial", page=1,
                    size=50)
            assert any(r.serial_number == ids.serial for r in rows)
            assert counter.count <= 2, counter.statements
            with _QueryCounter() as counter2:
                rows2, _ = await onu_service.search_onus(
                    db, viewer, q=ids.serial, sort="serial", page=1,
                    size=50, vlan_ids=[str(ids.vlan_id)],
                    zone_ids=[str(ids.zone_id)])
            assert any(r.serial_number == ids.serial for r in rows2)
            assert counter2.count <= 3, counter2.statements
    finally:
        await _cleanup_hot(ids)


def test_indeks_ip_dan_tr069_terdaftar_di_model():
    names = {idx.name for idx in Onu.__table__.indexes}
    assert "ix_onus_ip_active" in names
    assert "ix_onus_tr069_method_active" in names


def test_migrasi_023_satu_head():
    # Direktori alembic lokal membayangi paket alembic saat tes
    # berjalan dari root backend, jadi rantai dibaca per berkas
    # (pola test_round81_ef); `alembic heads` CLI adalah bukti
    # otoritatif satu head saat verifikasi manual.
    import pathlib
    import re

    versions = pathlib.Path(__file__).parent.parent / "alembic" / "versions"
    revisions, downs = set(), set()
    for path in versions.glob("*.py"):
        body = path.read_text()
        rev = re.search(
            r"""^revision(?:: str)? = ["']([^"']+)["']""", body, re.M)
        down = re.search(
            r"""^down_revision(?:: Union\[str, None\])? = ["']([^"']+)["']""",
            body, re.M)
        if rev:
            revisions.add(rev.group(1))
        if down:
            downs.add(down.group(1))
    assert "e2130a000023" in downs
    assert "e2130a000024" in downs
    assert "e2130a000026" in downs
    assert "e2130a000028" in downs
    assert "e2130a000029" in downs
    assert "e2130a000040" in revisions - downs  # head indeks penutup sampler
