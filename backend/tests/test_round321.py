"""Putaran 321 rotasi E (kinerja) + F (tes) + D paruh akhir.

E321-1..4 (sisa B319-1): halaman + total daftar master_data
beragregat (zone, tipe ONU, splitter, preset), users, OLT
(list_active + list_rows), dan VLAN dibaca dari dua snapshot
berbeda. Keduanya kini satu statement CTE halaman+total (pola
319 B319-1), termasuk ekor paginasi kosong yang tetap membawa
total.

Kontrak frontend 320: AttentionRow membawa olt_id dan
OnuDetail membawa olt_host (field aditif, tidak merusak).

D321-1: kata kunci berbentuk ip-host yang tidak tertangkap
pola persis parse_ip_host_value ("dhcp-enable enable
ip-address abc") sebelumnya terbaca dhcp murni sehingga
sinkron menyimpan mode dhcp dan mengosongkan IP statis
tersimpan dari baris yang tidak terbaca. Kini unknown.
D321-2: primary-dns pada bentuk ip-address sebelumnya tidak
tertangkap sama sekali (DNS terbaca hilang); kini dinilai
sama seperti bentuk ip.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, text

from app.core.db import SessionLocal, engine
from app.drivers.onu_report import parse_ip_host_value, parse_management_ip
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.splitter import Splitter
from app.models.user import User
from app.models.vlan import Vlan
from app.models.zone import Zone
from app.repositories import master_data_repo as md_repo
from app.repositories import olt_repo, onu_repo, user_repo
from app.schemas.onu import OnuDetail
from app.services import onu_service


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


class _QueryCounter:
    def __init__(self):
        self.count = 0

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            head = _statement.strip().upper()
            if head.startswith(("BEGIN", "COMMIT", "ROLLBACK",
                                "SAVEPOINT", "RELEASE", "SET ")):
                return
            self.count += 1

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute",
                     self._fn)
        return False


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _user(tag, suffix, role="admin", admin_id=None):
    return User(username=f"t321{suffix}_{tag}", full_name=tag,
                password_hash="x", role=role, admin_id=admin_id)


def _olt(tag, suffix, owner_id, seed):
    return Olt(name=f"t321{suffix}_{tag}", host="192.0.2.121",
               vendor="zte", model="C320", cli_username="x",
               cli_password_enc=b"x", snmp_community_enc=b"x",
               owner_id=owner_id, cli_port=27000 + seed % 6000,
               pon_port_count=2, max_onu_per_port=128)


# ---------------------------------------------------------------- D321

def test_d321_1_shaped_ip_host_garbage_is_unknown():
    # Kata kunci ip-host berbentuk tetapi tidak terparse:
    # bukan dhcp murni dan bukan ketiadaan klaim.
    assert parse_ip_host_value(
        "dhcp-enable enable ip-address abc") == {"mode": "unknown"}
    assert parse_ip_host_value(
        "dhcp-enable enable ip 10.0.0.5 mask") == {"mode": "unknown"}
    assert parse_ip_host_value(
        "dhcp-enable enable primary-dns 8.8.8.8") == {"mode": "unknown"}
    # Bentuk sah tetap terbaca seperti sebelumnya.
    assert parse_ip_host_value(
        "dhcp-enable enable ping-response enable "
        "traceroute-response enable") == {"mode": "dhcp"}
    assert parse_ip_host_value(
        "dhcp-enable disable ip 10.0.0.5 mask 255.255.255.0 "
        "gateway 10.0.0.1")["mode"] == "static"
    # Baris rusak pada host berpasangan: seluruh kandidat
    # tidak ter-resolve, bukan kandidat dhcp karangan.
    assert parse_management_ip(
        "ip-host 1 dhcp-enable enable ip-address abc\n"
        "gemport 1 flow 1\nflow 1 pri 0 vlan 100") is None


def test_d321_2_ip_address_form_primary_dns():
    parsed = parse_ip_host_value(
        "ip-address 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1 "
        "primary-dns 8.8.8.8")
    assert parsed == {"mode": "static", "ip": "10.0.0.5",
                      "mask": "255.255.255.0", "gateway": "10.0.0.1",
                      "dns": "8.8.8.8"}
    # DNS rusak pada bentuk ip-address: tidak terbaca, sama
    # seperti bentuk ip.
    assert parse_ip_host_value(
        "ip-address 10.0.0.5 mask 255.255.255.0 gateway 10.0.0.1 "
        "primary-dns 999.1.1.1") == {"mode": "unknown"}


# ------------------------------------------------------------- kontrak

def test_contract_onu_detail_olt_host():
    onu = Onu(id=7, olt_id=3, pon_port_id=9, onu_index=1,
              serial_number="T321SN", status="online",
              config_state="success", auth_type="sn",
              config_method="omci", wan_remote_access=False)
    # Kolom host INET kembali sebagai IPv4Address dari
    # SQLAlchemy; _row menormalkannya ke teks.
    from ipaddress import IPv4Address

    detail = OnuDetail(**onu_service._row(
        onu, "OLT-A", 1, 2, None, olt_host=IPv4Address("192.0.2.121")))
    assert detail.olt_host == "192.0.2.121"
    # Tuple baris lama tanpa host: default None jujur.
    detail2 = OnuDetail(**onu_service._row(onu, "OLT-A", 1, 2, None))
    assert detail2.olt_host is None


# ---------------------------------------------------------------- E321

@pytest.mark.asyncio
async def test_e321_1_zones_types_splitters_presets_one_statement():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        zones = [Zone(name=f"Z321-{i}-{tag}", owner_id=adm.id)
                 for i in range(3)]
        types = [OnuType(name=f"T321-{i}-{tag}", pon_type="gpon")
                 for i in range(3)]
        db.add_all([*zones, *types])
        await db.flush()
        splitters = [Splitter(name=f"S321-{i}-{tag}",
                              zone_id=zones[0].id, type="odp")
                     for i in range(3)]
        presets = [OnuPreset(name=f"P321-{i}-{tag}", owner_id=adm.id,
                             onu_type_id=types[0].id)
                   for i in range(3)]
        db.add_all([*splitters, *presets])
        await db.commit()
        ids = SimpleNamespace(
            a=adm.id, zones=[z.id for z in zones],
            types=[t.id for t in types],
            splitters=[s.id for s in splitters],
            presets=[p.id for p in presets])
    try:
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await md_repo.list_zones_with_total(
                    db, ids.a, tag, limit=2, offset=0)
            assert counter.count == 1
            assert total == 3 and len(rows) == 2
            # Ekor kosong tetap membawa total snapshot sama.
            rows, total = await md_repo.list_zones_with_total(
                db, ids.a, tag, limit=2, offset=10)
            assert rows == [] and total == 3
            rows, total = await md_repo.list_zones_with_total(
                db, ids.a, "tidak-ada-321", limit=2, offset=0)
            assert rows == [] and total == 0

            with _QueryCounter() as counter:
                rows, total = await md_repo.list_onu_types_with_total(
                    db, tag, False, None, None, limit=2, offset=0)
            assert counter.count == 1
            assert total == 3 and len(rows) == 2
            rows, total = await md_repo.list_onu_types_with_total(
                db, tag, False, None, None, limit=2, offset=10)
            assert rows == [] and total == 3

            with _QueryCounter() as counter:
                rows, total = await md_repo.list_splitters_with_total(
                    db, ids.a, tag, None, None, limit=2, offset=0)
            assert counter.count == 1
            assert total == 3 and len(rows) == 2
            assert rows[0][1] == f"Z321-0-{tag}"  # zone_name ikut
            rows, total = await md_repo.list_splitters_with_total(
                db, ids.a, tag, None, None, limit=2, offset=10)
            assert rows == [] and total == 3

            with _QueryCounter() as counter:
                rows, total = await md_repo.list_presets_with_total(
                    db, ids.a, tag, limit=2, offset=0)
            assert counter.count == 1
            assert total == 3 and len(rows) == 2
            rows, total = await md_repo.list_presets_with_total(
                db, ids.a, tag, limit=2, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuPreset).where(
                OnuPreset.id.in_(ids.presets)))
            await db.execute(delete(Splitter).where(
                Splitter.id.in_(ids.splitters)))
            await db.execute(delete(OnuType).where(
                OnuType.id.in_(ids.types)))
            await db.execute(delete(Zone).where(
                Zone.id.in_(ids.zones)))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


@pytest.mark.asyncio
async def test_e321_2_users_one_statement():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        kids = [_user(tag, f"k{i}", role="user", admin_id=adm.id)
                for i in range(3)]
        db.add_all(kids)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, kids=[k.id for k in kids])
        viewer = SimpleNamespace(id=adm.id, role="admin")
    try:
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await user_repo.list_visible_with_total(
                    db, viewer, None, tag, limit=2, offset=0)
            assert counter.count == 1
            assert total == 3 and len(rows) == 2
            assert rows[0][1] == f"t321a_{tag}"  # admin_username
            rows, total = await user_repo.list_visible_with_total(
                db, viewer, None, tag, limit=2, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(User).where(
                User.id.in_(ids.kids)))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


@pytest.mark.asyncio
async def test_e321_3_olts_one_statement():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olts = [_olt(tag, str(i), adm.id, seed + i) for i in range(3)]
        db.add_all(olts)
        await db.flush()
        pon = PonPort(olt_id=olts[0].id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olts[0].id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T321{tag}", status="online",
                  config_state="success")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olts=[o.id for o in olts],
                              onu=onu.id, pon=pon.id)
    try:
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await olt_repo.list_active_with_total(
                    db, None, limit=2, offset=0)
            assert counter.count == 1
            assert total >= 3 and len(rows) == 2
            rows, total = await olt_repo.list_rows_with_total(
                db, None, tag, limit=2, offset=0)
            assert total == 3 and len(rows) == 2
            # Hitungan ONU halaman pertama memuat ONU online.
            first = next(r for r in rows if r[0].id == ids.olts[0])
            assert first[2] == 1 and first[3] == 1 and first[4] == 0
            rows, total = await olt_repo.list_rows_with_total(
                db, None, tag, limit=2, offset=10)
            assert rows == [] and total == 3
            # Baris perhatian dashboard membawa olt_id.
            attention, _t, _k = await onu_repo.attention_onus(
                db, None, limit=50)
            mine = [a for a in attention if a["onu_id"] == ids.onu]
            # ONU online tanpa Rx buruk bukan perhatian; pakai
            # status los pada sesi terpisah di bawah.
            assert mine == []
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(
                PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(
                Olt.id.in_(ids.olts)))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


@pytest.mark.asyncio
async def test_contract_attention_row_olt_id():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "1", adm.id, seed)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T321{tag}", status="los",
                  config_state="success")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id, onu=onu.id,
                              pon=pon.id)
    try:
        async with SessionLocal() as db:
            attention, _t, _k = await onu_repo.attention_onus(
                db, None, limit=500)
            mine = [a for a in attention if a["onu_id"] == ids.onu]
            assert len(mine) == 1
            assert mine[0]["olt_id"] == ids.olt
            assert mine[0]["olt_name"] == f"t3211_{tag}"
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(
                PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()


@pytest.mark.asyncio
async def test_e321_4_vlans_one_statement():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    base = 3000 + seed % 500
    async with SessionLocal() as db:
        adm = _user(tag, "a")
        db.add(adm)
        await db.flush()
        olt = _olt(tag, "1", adm.id, seed)
        db.add(olt)
        await db.flush()
        vlans = [Vlan(vlan_id=base + i, name=f"V321-{i}-{tag}",
                      type="internet", olt_id=olt.id, is_active=True)
                 for i in range(3)]
        db.add_all(vlans)
        await db.commit()
        ids = SimpleNamespace(a=adm.id, olt=olt.id,
                              vlans=[v.id for v in vlans])
    try:
        async with SessionLocal() as db:
            with _QueryCounter() as counter:
                rows, total = await onu_repo.list_vlans_with_total(
                    db, ids.olt, None, limit=2, offset=0)
            assert counter.count == 1
            assert total >= 3 and len(rows) == 2
            assert rows[0].vlan_id == base
            rows, total = await onu_repo.list_vlans_with_total(
                db, ids.olt, None, limit=2, offset=100000)
            assert rows == [] and total >= 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Vlan).where(
                Vlan.id.in_(ids.vlans)))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.a))
            await db.commit()
