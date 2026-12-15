"""Putaran 105 area E (kinerja) + F (tes).

E1: get_zone_row mengagregat seluruh tabel splitter/ONU lewat
    tabel turunan GROUP BY tanpa saringan for menjawab satu
    zone; kini saringan zone_id didorong masuk ke kedua turunan.
E2: list_tunnels dan sync_status membaca + mem-parse status log
    OpenVPN secara sinkron di event loop on tiap panggilan;
    kini bacaan berjalan di thread pool dengan cache
    (path, mtime_ns, ukuran), berkas berubah selalu terbaca
    ulang dan berkas hilang tetap OSError jujur tanpa cache.
F: cache baru ikut reset terpusat conftest; keadaan suite lama
    (galat koleksi test_optical_clear_on_refresh dan 7 kegagalan
    lama) sudah is not ada, dibuktikan suite penuh hijau.
"""

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.splitter import Splitter
from app.models.user import User
from app.models.zone import Zone
from app.repositories import master_data_repo as repo
from app.services import vpn_service


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect(),
                             compile_kwargs={"literal_binds": True}))


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


# ---------------------------------------------------------------- E1


def test_zone_rows_satu_id_menyaring_turunan():
    sql = _sql(repo._zone_rows(7))
    # Saringan masuk ke kedua turunan hitungan, bukan hanya join
    # luar: tanpa ini agregasi memindai seluruh armada per baris.
    assert "splitters.zone_id = 7" in sql
    assert "onus.zone_id = 7" in sql
    assert "zones.id = 7" in sql
    # Semantik hitungan tidak berubah: ONU terhapus tetap di luar
    # hitungan dan zone kosong tetap coalesce 0.
    assert "onus.deleted_at IS NULL" in sql
    assert "coalesce" in sql


def test_zone_rows_daftar_tanpa_saringan_id():
    sql = _sql(repo._zone_rows())
    assert "zones.id =" not in sql
    assert "splitters.zone_id =" not in sql
    assert "onus.zone_id =" not in sql


class _CaptureDb:
    def __init__(self, row):
        self.stmts = []
        self._row = row

    async def execute(self, stmt):
        self.stmts.append(stmt)
        row = self._row
        return SimpleNamespace(first=lambda: row)


@pytest.mark.asyncio
async def test_get_zone_row_memakai_bentuk_satu_id_dan_scope():
    db = _CaptureDb(("zone", 2, 3))
    row = await repo.get_zone_row(db, 7, owner_id=3)
    assert row == ("zone", 2, 3)
    sql = _sql(db.stmts[0])
    assert "splitters.zone_id = 7" in sql
    assert "onus.zone_id = 7" in sql
    # Scope pemilik tetap menempel sesudah bentuk satu-id.
    assert "zones.owner_id = 3" in sql


@pytest.mark.asyncio
async def test_get_zone_row_hitungan_db():
    await _require_db()
    tag = uuid.uuid4().hex[:8]
    ids = SimpleNamespace(user_ids=[], olt_ids=[], pon_ids=[],
                          onu_ids=[], zone_ids=[], splitter_ids=[])
    try:
        async with SessionLocal() as db:
            owner = User(username=f"r105_{tag}", full_name=tag,
                         password_hash="x", role="superadmin")
            db.add(owner)
            await db.flush()
            ids.user_ids.append(owner.id)
            olt = Olt(name=f"r105{tag}", host="192.0.2.105",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=owner.id, pon_port_count=16,
                      cli_port=20000 + uuid.uuid4().int % 40000)
            db.add(olt)
            await db.flush()
            ids.olt_ids.append(olt.id)
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            ids.pon_ids.append(pon.id)
            zone_a = Zone(owner_id=owner.id, name=f"za-{tag}")
            zone_b = Zone(owner_id=owner.id, name=f"zb-{tag}")
            zone_kosong = Zone(owner_id=owner.id, name=f"zk-{tag}")
            db.add_all([zone_a, zone_b, zone_kosong])
            await db.flush()
            ids.zone_ids = [zone_a.id, zone_b.id, zone_kosong.id]
            splitters = [
                Splitter(name=f"sp-a1-{tag}", zone_id=zone_a.id,
                         type="odp"),
                Splitter(name=f"sp-a2-{tag}", zone_id=zone_a.id,
                         type="odp"),
                Splitter(name=f"sp-b1-{tag}", zone_id=zone_b.id,
                         type="odp"),
            ]
            db.add_all(splitters)
            await db.flush()
            ids.splitter_ids = [s.id for s in splitters]
            onus = [
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                    serial_number=f"R105{tag}A1", status="online",
                    config_state="success", zone_id=zone_a.id),
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=2,
                    serial_number=f"R105{tag}A2", status="online",
                    config_state="success", zone_id=zone_a.id),
                # Terhapus: tidak ikut hitungan zone_a.
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=3,
                    serial_number=f"R105{tag}A3", status="online",
                    config_state="success", zone_id=zone_a.id,
                    deleted_at=datetime.now(UTC)),
                Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=4,
                    serial_number=f"R105{tag}B1", status="online",
                    config_state="success", zone_id=zone_b.id),
            ]
            db.add_all(onus)
            await db.flush()
            ids.onu_ids = [o.id for o in onus]
            await db.commit()
            zone_a_id, zone_b_id, zone_kosong_id = ids.zone_ids
        async with SessionLocal() as db:
            row_a = await repo.get_zone_row(db, zone_a_id, None)
            row_b = await repo.get_zone_row(db, zone_b_id, None)
            row_k = await repo.get_zone_row(db, zone_kosong_id, None)
            row_hantu = await repo.get_zone_row(db, zone_a_id,
                                                owner_id=999999999)
        assert row_a[0].id == zone_a_id
        assert (int(row_a[1]), int(row_a[2])) == (2, 2)
        assert (int(row_b[1]), int(row_b[2])) == (1, 1)
        assert (int(row_k[1]), int(row_k[2])) == (0, 0)
        # Di luar scope pemilik tetap not found.
        assert row_hantu is None
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(
                Onu.id.in_(ids.onu_ids or [0])))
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


# ---------------------------------------------------------------- E2

# Terminator END wajib ada: log status version 2 nyata selalu
# diakhiri END, dan bacaan tanpa terminator itu adalah bacaan
# terpotong yang ditolak _read_live_status_sync (putaran 209 D3).
_STATUS_V1 = (
    "TITLE,OpenVPN 2.6\n"
    "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,10.198.198.2,,1000,2000\n"
    "ROUTING_TABLE,10.198.198.2,mikrotik-1\n"
    "END\n"
)
_STATUS_V2 = (
    "TITLE,OpenVPN 2.6\n"
    "CLIENT_LIST,mikrotik-1,203.0.113.5:1194,10.198.198.2,,3000,4000\n"
    "CLIENT_LIST,mikrotik-2,203.0.113.6:1194,10.198.198.3,,5000,6000\n"
    "ROUTING_TABLE,10.198.198.2,mikrotik-1\n"
    "ROUTING_TABLE,10.198.198.3,mikrotik-2\n"
    "END\n"
)


@pytest.mark.asyncio
async def test_status_log_cache_parse_sekali_per_isi(monkeypatch,
                                                    tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text(_STATUS_V1)
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)
    parses = []
    real_parse = vpn_service.parse_status_log

    def counting_parse(text):
        parses.append(text)
        return real_parse(text)

    monkeypatch.setattr(vpn_service, "parse_status_log",
                        counting_parse)
    first = await vpn_service._read_live_status()
    second = await vpn_service._read_live_status()
    assert first == second
    assert first["mikrotik-1"]["bytes_in"] == 1000
    # Isi sama: parse hanya sekali, bacaan kedua dari cache.
    assert len(parses) == 1
    # Berkas ditulis ulang OpenVPN: isi baru wajib terbaca.
    log.write_text(_STATUS_V2)
    third = await vpn_service._read_live_status()
    assert len(parses) == 2
    assert third["mikrotik-1"]["bytes_in"] == 3000
    assert third["mikrotik-2"]["tunnel_ip"] == "10.198.198.3"


@pytest.mark.asyncio
async def test_status_log_hilang_jujur_tidak_tercache(monkeypatch,
                                                     tmp_path):
    log = tmp_path / "belum-ada.log"
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)
    with pytest.raises(OSError):
        await vpn_service._read_live_status()
    assert vpn_service._status_log_cache == {}
    # Berkas muncul sesudahnya: terbaca normal, kegagalan lama
    # tidak menempel sebagai keadaan kosong.
    log.write_text(_STATUS_V1)
    live = await vpn_service._read_live_status()
    assert live["mikrotik-1"]["client_ip"] == "203.0.113.5"


@pytest.mark.asyncio
async def test_list_tunnels_overlay_dari_cache(monkeypatch, tmp_path):
    log = tmp_path / "openvpn-status.log"
    log.write_text(_STATUS_V1)
    monkeypatch.setattr(vpn_service, "STATUS_LOG", log)

    async def fake_get_settings(_db):
        return dict(vpn_service.DEFAULTS)

    monkeypatch.setattr(vpn_service, "get_settings", fake_get_settings)
    tunnel = SimpleNamespace(
        id=1, username="mikrotik-1", routes=["10.10.0.0/24"],
        status="disconnected", client_ip=None, tunnel_ip=None,
        last_seen_at=None, cert_issued_at=None,
        created_at=None, updated_at=None)

    class _Result:
        def __iter__(self):
            # Agregat + halaman satu statement (putaran 324 E):
            # baris (tunnel, total, connected, disconnected);
            # satu tunnel, dan ia terhubung di log.
            return iter([(tunnel, 1, 1, 0)])

    class _Db:
        async def execute(self, _stmt):
            return _Result()

    out = await vpn_service.list_tunnels(_Db(), SimpleNamespace(role="admin"))
    assert out["status_log_readable"] is True
    assert out["connected"] == 1
    row = out["tunnels"][0]
    assert row["status"] == "connected"
    assert row["bytes_in"] == 1000
    assert row["bytes_out"] == 2000
    # Daftar tetap murni baca: keadaan DB tunnel tidak ditulis.
    assert tunnel.status == "disconnected"


# ---------------------------------------------------------------- F


def test_reset_module_caches_mengosongkan_cache_status_log():
    from conftest import reset_module_caches

    vpn_service._status_log_cache[("x", 1, 2)] = {}
    reset_module_caches()
    assert vpn_service._status_log_cache == {}
