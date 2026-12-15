"""Putaran 46 area A (API) dan B (lapisan data).

- E-12/F14: Detail OLT membaca OLT+owner dan baris PON+hitungan status
  dalam dua query gabungan (olt_repo.get_active_with_owner,
  pon_ports_with_status). Tes lipatan murni menjaga semantik
  _fold_pon_status_rows tanpa DB; tes DB nyata menjaga paritasnya
  dengan bentuk lama (list_pon_ports + onu_count_by_status).
- F11: ekspor CSV — injeksi formula berawalan spasi is not lolos,
  datetime ditulis ISO WIB seperti jam di UI, isi sel paritas dengan
  OnuRow (bucket signal dari rx_bucket, PON slot/port).
- F16/E-17: proyeksi jalur panas is not boleh kehilangan kolom yang
  dibaca skema respons (insiden MissingGreenlet 2026-12-04):
  _LIST_ONU_COLUMNS menutupi field entitas OnuRow, dan statement
  list_rows memilih semua kolom OltOut + cpu/ram/temperature.
- F10: angka dashboard ter-scope konsisten — jumlah status = jumlah
  bucket signal = ONU OLT aktif ter-scope, total perhatian = jumlah
  per jenis, dan ONU OLT nonaktif is not masuk KPI walau baris OLT-nya
  tetap tampil di tabel dashboard.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.core.rbac import scope_olt_ids
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import olt_repo, onu_repo
from app.schemas.olt import OltOut
from app.schemas.onu import OnuRow
from app.services import dashboard_service, onu_service


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- E-12: lipatan baris PON/status ------------------------------------

def _pon(pid, slot=1, port=1):
    return SimpleNamespace(id=pid, slot=slot, port=port)


def test_fold_pon_status_rows_semantics():
    p1, p2, p3 = _pon(1), _pon(2, port=2), _pon(3, port=3)
    rows = [
        # PON 1: 3 online (2 bacaan sah -20 dan -30, 1 tanpa bacaan),
        # 1 los tanpa bacaan sah.
        (p1, "online", 3, -50.0, 2, 3),
        (p1, "los", 1, None, 0, 1),
        # PON 2: kosong (baris LEFT JOIN status None).
        (p2, None, 0, None, 0, 0),
        # PON 3: 2 offline, satu bacaan sah -28.5 (Decimal dari Numeric).
        (p3, "offline", 2, -28.5, 1, 2),
    ]
    pon_rows, by_status = olt_repo._fold_pon_status_rows(rows)
    assert [(r[0].id, r[1], r[2], r[3], r[4]) for r in pon_rows] == [
        (1, 4, 3, -25.0, 4), (2, 0, 0, None, 0), (3, 2, 0, -28.5, 2)]
    assert by_status == {"online": 3, "los": 1, "offline": 2}
    # Total baris PON dan total status adalah himpunan yang sama.
    assert sum(r[1] for r in pon_rows) == sum(by_status.values())


def test_fold_pon_status_rows_empty():
    assert olt_repo._fold_pon_status_rows([]) == ([], {})


# --- F11: CSV -----------------------------------------------------------

def test_csv_safe_blocks_leading_whitespace_formula():
    # Excel/Sheets membuang spasi/tab/CR awal sebelum menilai formula:
    # deteksi lama hanya melewati tab/CR sehingga " =..." lolos.
    for cell in (" =2+2", "  @SUM(A1:A9)", "\t=cmd", " -2+2", " +2+2",
                 "=2+2", "@2+2", "-2+2"):
        assert onu_service._csv_safe(cell) == "'" + cell, cell
    # Angka polos (termasuk Rx negatif dan koma desimal) bukan formula.
    for cell in ("-22.8", "-22,8", "+5", "  -22.8", "Pelanggan A", ""):
        assert onu_service._csv_safe(cell) == cell, cell


def _onu_row(**over):
    base = dict(
        id=1, serial_number="ZTEGC0000001", name=None,
        customer_name=" =2+2", customer_id="C-1", olt_id=1,
        olt_name="OLT A", slot=1, port=3, onu_index=7, onu_type="F609",
        status="online", config_state="success", admin_state="enabled",
        rx_power_dbm=-27.5, olt_rx_power_dbm=None,
        download_profile_name="10M", upload_profile_name="10M",
        vlan_number=100, zone_name=None, splitter_name=None,
        last_seen_at=datetime(2026, 12, 5, 0, 7, 18, 123456, tzinfo=UTC),
        last_down_at=None, last_down_reason=None)
    base.update(over)
    return OnuRow(**base)


def test_csv_rows_parity_with_onu_row():
    rows = list(onu_service.csv_rows([_onu_row()]))
    header, cells = rows[0], rows[1]
    assert header == [label for _, label in onu_service.CSV_COLUMNS]
    by_key = dict(zip((k for k, _ in onu_service.CSV_COLUMNS), cells))
    # Isi sel = nilai OnuRow yang sama; Signal dari rx_bucket satu sumber.
    assert by_key["serial_number"] == "ZTEGC0000001"
    assert by_key["pon"] == "1/3"
    assert by_key["signal"] == "weak"  # -27.5: -28 < rx < -27
    assert by_key["rx_power_dbm"] == "-27.5"
    assert by_key["olt_rx_power_dbm"] == ""
    assert by_key["zone_name"] == ""
    # Nama pelanggan berawalan spasi+formula: spasi tepi dibuang
    # kanonisasi OnuRow (putaran 545), formulanya dinetralkan.
    assert by_key["customer_name"] == "'=2+2"
    # Datetime: ISO 8601 jam WIB (UTC+7) tanpa mikrodetik, sama dengan UI.
    assert by_key["last_seen_at"] == "2026-12-05T07:07:18+07:00"


def test_csv_bytes_roundtrip_header_and_bom():
    raw = onu_service.csv_bytes([_onu_row()])
    assert raw.startswith(b"\xef\xbb\xbf")  # BOM UTF-8 untuk Excel Windows
    text_out = raw.decode("utf-8-sig")
    assert text_out.splitlines()[0].startswith("Serial Number,Name,Customer ID")
    assert "'=2+2" in text_out


# --- F16/E-17: proyeksi jalur panas -------------------------------------

# Field OnuRow yang dibaca dari entitas Onu (sisanya join tampilan atau
# turunan _row: olt_name, slot, port, *_profile_name/kbps, vlan_number,
# zone/splitter_name). Jalur daftar memuat entitas load_only, jadi
# setiap field ini wajib ada di _LIST_ONU_COLUMNS; yang hilang memicu
# lazy-load sinkron (MissingGreenlet) pada sesi async.
_ONU_ROW_ENTITY_FIELDS = {
    "id", "serial_number", "name", "customer_name", "customer_id",
    "olt_id", "onu_index", "onu_type", "status", "config_state",
    "admin_state", "rx_power_dbm", "olt_rx_power_dbm", "last_seen_at",
    "last_down_at", "last_down_reason",
}


def test_list_onu_projection_covers_onu_row_entity_fields():
    loaded = {c.key for c in onu_repo._LIST_ONU_COLUMNS}
    missing = _ONU_ROW_ENTITY_FIELDS - loaded
    assert not missing, f"kolom OnuRow hilang dari proyeksi daftar: {missing}"
    # description wajib ikut: fallback nama zone/splitter di _row.
    assert "description" in loaded
    # Dan daftar field entitas di atas memang bagian dari OnuRow.
    assert _ONU_ROW_ENTITY_FIELDS <= set(OnuRow.model_fields)


class _CaptureDb:
    """Sesi palsu yang only menangkap statement list_rows."""

    def __init__(self):
        self.stmt = None

    async def execute(self, stmt):
        self.stmt = stmt
        return []


async def test_olt_list_rows_statement_selects_oltout_columns():
    db = _CaptureDb()
    await olt_repo.list_rows(db, None)
    sql = str(db.stmt.compile(dialect=postgresql.dialect()))
    # load_only membatasi kolom SELECT entitas: setiap field OltOut
    # (dibaca OltOut.model_validate di service) plus cpu/ram/temperature
    # OltRow wajib muncul sebagai kolom terpilih.
    needed = set(OltOut.model_fields) | {"cpu_pct", "ram_pct", "temperature_c"}
    missing = {f for f in needed if f"olts.{f}" not in sql}
    assert not missing, f"kolom OltOut hilang dari proyeksi list_rows: {missing}"


# --- DB nyata: paritas PON (F14) dan angka dashboard (F10) ---------------

async def _seed_two_olts(tag: str):
    """Satu OLT aktif + satu nonaktif, masing-masing 2 PON dan ONU campuran."""
    async with SessionLocal() as db:
        admin = User(username=f"r46_{tag}", full_name=f"Pemilik {tag}",
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        made = {}
        for label, active in (("aktif", True), ("inactive", False)):
            olt = Olt(name=f"r46_{tag}_{label}", host="192.0.2.46", vendor="zte",
                      model="C320", cli_username="x", cli_password_enc=b"x",
                      snmp_community_enc=b"x", owner_id=admin.id,
                      pon_port_count=16, is_active=active,
                      cli_port=41000 + int(tag, 16) % 9000 + (0 if active else 1))
            db.add(olt)
            await db.flush()
            pons = []
            for port in (1, 2):
                pon = PonPort(olt_id=olt.id, slot=1, port=port)
                db.add(pon)
                pons.append(pon)
            await db.flush()
            specs = [("online", -20.0), ("online", -30.0), ("los", None),
                     ("offline", -27.5)]
            onus = []
            for i, (status, rx) in enumerate(specs, start=1):
                onu = Onu(olt_id=olt.id, pon_port_id=pons[i % 2].id,
                          onu_index=i, serial_number=f"R46{tag}{label[:3]}{i}",
                          status=status, rx_power_dbm=rx)
                db.add(onu)
                onus.append(onu)
            # Satu ONU ter-soft-delete: tidak boleh ikut hitungan mana pun.
            dead = Onu(olt_id=olt.id, pon_port_id=pons[0].id, onu_index=99,
                       serial_number=f"R46{tag}{label[:3]}X", status="online",
                       rx_power_dbm=-10.0,
                       deleted_at=datetime.now(UTC))
            db.add(dead)
            onus.append(dead)
            await db.flush()
            made[label] = (olt, pons, onus)
        await db.commit()
    return admin, made


async def _cleanup(admin, made):
    async with SessionLocal() as db:
        for olt, pons, onus in made.values():
            await db.execute(delete(Onu).where(Onu.id.in_([o.id for o in onus])))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_([p.id for p in pons])))
            await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


async def test_pon_ports_with_status_parity_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, made = await _seed_two_olts(tag)
    try:
        olt, _pons, _onus = made["aktif"]
        async with SessionLocal() as db:
            pon_rows, by_status = await olt_repo.pon_ports_with_status(db, olt.id)
            old_rows = await olt_repo.list_pon_ports(db, olt.id)
            old_status = await olt_repo.onu_count_by_status(db, olt.id)
            found = await olt_repo.get_active_with_owner(
                db, olt.id, scope_olt_ids(admin))
            missing = await olt_repo.get_active_with_owner(
                db, olt.id, scope_olt_ids(User(id=999999, role="user",
                                               admin_id=None)))
        assert by_status == old_status == {"online": 2, "los": 1, "offline": 1}
        assert [(r[0].id, r[1], r[2], r[4]) for r in pon_rows] == \
               [(r[0].id, r[1], r[2], r[4]) for r in old_rows]
        for new, old in zip(pon_rows, old_rows):
            if old[3] is None:
                assert new[3] is None
            else:
                assert new[3] == pytest.approx(old[3])
        assert found is not None and found[0].id == olt.id
        assert found[1] == f"Pemilik {tag}"
        assert missing is None  # di luar scope = not found
    finally:
        await _cleanup(admin, made)


async def test_dashboard_scope_numbers_real_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, made = await _seed_two_olts(tag)
    try:
        async with SessionLocal() as db:
            out = await dashboard_service.summary(db, admin)
        # KPI hanya OLT aktif: 4 ONU (2 online, 1 los, 1 offline);
        # ONU OLT nonaktif dan yang ter-soft-delete tidak ikut.
        assert out["onu_by_status"] == {"online": 2, "los": 1, "offline": 1}
        assert sum(out["onu_by_status"].values()) == \
            sum(out["onu_by_signal"].values()) == 4
        assert out["attention_total"] == sum(out["attention_by_kind"].values())
        assert out["attention_total"] == len(out["attention"]) or \
            out["attention_total"] > len(out["attention"])
        # Perhatian: los 1, down 1, critical 1 (online -30), weak 1
        # (offline -27.5 kalah oleh status down).
        assert out["attention_by_kind"] == {
            "los": 1, "down": 1, "critical": 1}
        # Tabel OLT tetap menampilkan OLT nonaktif dengan hitungannya.
        rows = {r.name: r for r in out["olts"]}
        assert rows[f"r46_{tag}_aktif"].onu_count == 4
        assert rows[f"r46_{tag}_inactive"].onu_count == 4
        assert out["olt_by_status"] and \
            sum(out["olt_by_status"].values()) == 1  # hanya OLT aktif
    finally:
        await _cleanup(admin, made)
