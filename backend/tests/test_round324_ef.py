"""Putaran 324 rotasi E (kinerja) + F (tes).

E324-1: opsi tipe ONU (list_onu_type_options) menaruh
LIMIT/OFFSET di statement luar sesudah LEFT JOIN CTE total,
jadi ekor paginasi kosong membuang baris pembawa total dan
menjawab total 0 padahal opsi ada. Potongan halaman kini di
dalam CTE halaman, pola daftar lain putaran 319/321.

E324-2: daftar tunnel VPN membaca agregat
(total/connected/disconnected) dan halaman pada dua
statement terpisah (sisa B319-1): tunnel yang dibuat atau
dihapus di antaranya membuat hitungan tidak menjumlah ke
baris yang disajikan. Kini satu statement CTE agregat +
halaman.

E324-3: unduhan daftar device GenieACS satu respons utuh:
puncak memori sebesar badan + JSON terurai + daftar dict,
dan armada di atas plafon badan 32 MiB gagal total.
Paginasi skip pola faults (halaman pendek berhenti,
duplikat _id dibuang, halaman penuh tanpa _id baru dan
plafon total gagal transien jujur).
"""

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from sqlalchemy import delete, event, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import (
    ConflictError, ForbiddenError, NotFoundError, ValidationAppError)
from app.core.rbac import scope_olt_ids
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.tr069 import Tr069Profile
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.models.vlan import Vlan
from app.models.vpn import VpnTunnel
from app.repositories import activity_log_repo, user_repo
from app.schemas.graph_data import GraphDeleteRequest
from app.schemas.user import UserUpdate
from app.services import dashboard_service, job_service, olt_service
from app.services import genieacs_service as acs
from app.services import graph_data_service as graph_svc
from app.services import onu_service, tr069_service, user_service
from app.services import vpn_service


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


class _StatementCounter:
    """Hitung statement yang menyentuh penanda teks tertentu."""

    def __init__(self, marker: str):
        self.marker = marker
        self.count = 0

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            if self.marker in _statement:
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


# ---------------------------------------------------------------- E324-1

@pytest.mark.asyncio
async def test_e324_1_type_options_tail_keeps_total():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = User(username=f"t324a_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t324_{tag}", host="192.0.2.124", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=27000 + seed % 6000, pon_port_count=1,
                  max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        types = [f"TA324-{tag}", f"TB324-{tag}", f"TC324-{tag}",
                 f"ta324-{tag}", "  ", None]
        onus = [Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i + 1,
                    serial_number=f"T324{tag}{i}", status="online",
                    config_state="success", auth_type="sn",
                    config_method="omci", wan_remote_access=False,
                    onu_type=t)
                for i, t in enumerate(types)]
        db.add_all(onus)
        await db.commit()
        ids = SimpleNamespace(
            adm=adm.id, olt=olt.id, pon=pon.id,
            onus=[o.id for o in onus])
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            rows, total = await onu_service.list_onu_type_options(
                db, adm, limit=2, offset=0)
            # Varian huruf TA/ta menyatu satu opsi; kosong dan
            # NULL bukan opsi: total 3.
            assert total == 3 and len(rows) == 2
            rows, total = await onu_service.list_onu_type_options(
                db, adm, limit=2, offset=2)
            assert total == 3 and len(rows) == 1
            # Ekor paginasi: halaman kosong tetap membawa
            # total snapshot yang sama, bukan 0.
            rows, total = await onu_service.list_onu_type_options(
                db, adm, limit=2, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids.onus)))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E324-2

@pytest.mark.asyncio
async def test_e324_2_vpn_list_one_statement(monkeypatch):
    await _require_db()
    tag = _tag()
    names = [f"t324a{tag}", f"t324b{tag}", f"t324c{tag}"]

    async def fake_live():
        return {names[0]: {"client_ip": "198.51.100.9",
                           "tunnel_ip": "10.198.198.9",
                           "bytes_in": 10, "bytes_out": 20}}

    monkeypatch.setattr(vpn_service, "_read_live_status", fake_live)
    async with SessionLocal() as db:
        adm = User(username=f"t324v_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        tunnels = [VpnTunnel(username=n, password_enc=b"x",
                             routes=[], status="disconnected")
                   for n in names]
        db.add_all(tunnels)
        await db.commit()
        ids = SimpleNamespace(
            adm=adm.id, tunnels=[t.id for t in tunnels])
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            with _StatementCounter("vpn_tunnels") as counter:
                out = await vpn_service.list_tunnels(
                    db, adm, limit=5000, offset=0)
            # Agregat dan halaman satu statement: tidak ada
            # jendela snapshot kedua di antara hitungan dan
            # baris yang disajikan.
            assert counter.count == 1
            seeded = {t["username"]: t for t in out["tunnels"]
                      if t["username"] in names}
            assert set(seeded) == set(names)
            assert seeded[names[0]]["status"] == "connected"
            assert seeded[names[1]]["status"] == "disconnected"
            assert out["total"] >= 3
            assert out["connected"] >= 1
            assert out["unknown"] == (out["total"] - out["connected"]
                                      - out["disconnected"])
            total = out["total"]
            # Ekor paginasi kosong tetap membawa hitungan.
            out = await vpn_service.list_tunnels(
                db, adm, limit=2, offset=100000)
            assert out["tunnels"] == [] and out["total"] == total
    finally:
        async with SessionLocal() as db:
            await db.execute(
                delete(VpnTunnel).where(VpnTunnel.id.in_(ids.tunnels)))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E324-3

def _acs_client(handler):
    return acs.GenieAcsClient(
        "http://nbi.test", transport=httpx.MockTransport(handler))


def _paged_handler(dataset, requests, *, ignore_skip=False):
    def handler(req):
        params = parse_qs(urlparse(str(req.url)).query)
        requests.append(params)
        limit = int(params.get("limit", [len(dataset)])[0])
        skip = 0 if ignore_skip else int(params.get("skip", [0])[0])
        return httpx.Response(200, json=dataset[skip:skip + limit])

    return handler


@pytest.mark.asyncio
async def test_e324_3_devices_paginated_download(monkeypatch):
    monkeypatch.setattr(acs, "DEVICES_PAGE_SIZE", 2)
    dataset = [{"_id": f"d{i}"} for i in range(5)]
    requests = []
    client = _acs_client(_paged_handler(dataset, requests))
    devices = await client.list_devices()
    assert [d["_id"] for d in devices] == ["d0", "d1", "d2", "d3", "d4"]
    # Tiga halaman terbatas, bukan satu respons utuh.
    assert len(requests) == 3
    assert all(r.get("limit") == ["2"] for r in requests)
    assert [r.get("skip") for r in requests] == [["0"], ["2"], ["4"]]
    # Cache tetap melayani panggilan berikutnya tanpa unduh ulang.
    again = await client.list_devices()
    assert again is devices and len(requests) == 3


@pytest.mark.asyncio
async def test_e324_3_devices_duplicate_ids_deduped(monkeypatch):
    monkeypatch.setattr(acs, "DEVICES_PAGE_SIZE", 2)
    # Device berubah di tengah paginasi: d1 muncul lagi di
    # halaman kedua dan tidak boleh terhitung dua kali.
    pages = [[{"_id": "d0"}, {"_id": "d1"}],
             [{"_id": "d1"}, {"_id": "d2"}],
             [{"_id": "d3"}]]
    calls = {"n": 0}

    def handler(_req):
        page = pages[min(calls["n"], len(pages) - 1)]
        calls["n"] += 1
        return httpx.Response(200, json=page)

    devices = await _acs_client(handler).list_devices()
    assert [d["_id"] for d in devices] == ["d0", "d1", "d2", "d3"]


@pytest.mark.asyncio
async def test_e324_3_devices_no_advance_fails_honestly(monkeypatch):
    monkeypatch.setattr(acs, "DEVICES_PAGE_SIZE", 2)
    dataset = [{"_id": f"d{i}"} for i in range(4)]
    requests = []
    client = _acs_client(
        _paged_handler(dataset, requests, ignore_skip=True))
    with pytest.raises(acs.AcsError) as exc:
        await client.list_devices()
    assert exc.value.transient is True


@pytest.mark.asyncio
async def test_e324_3_devices_total_cap_fails_honestly(monkeypatch):
    monkeypatch.setattr(acs, "DEVICES_PAGE_SIZE", 2)
    monkeypatch.setattr(acs, "MAX_DEVICES_TOTAL", 3)
    dataset = [{"_id": f"d{i}"} for i in range(10)]
    requests = []
    client = _acs_client(_paged_handler(dataset, requests))
    with pytest.raises(acs.AcsError) as exc:
        await client.list_devices()
    assert exc.value.transient is True


# ---------------------------------------------------------------- E324-4
# (D1 auditor: gerbang permintaan tugas latar Graph Data)

class _WarmDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
async def test_e324_4_warmer_idle_without_demand(monkeypatch):
    calls = []

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        calls.append((kind, range_key_of(bucket_min)))
        return ["titik"]

    def range_key_of(bucket_min):
        return bucket_min

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    graph_svc._series_cache.clear()
    # Tanpa permintaan: tidak ada agregasi latar sama sekali.
    await graph_svc._warm_series_once(session_factory=lambda: _WarmDb())
    assert calls == []
    assert graph_svc._series_cache == {}
    # Satu kombinasi diminta: hanya kombinasi itu dihangatkan.
    graph_svc._note_series_demand("signal", "1d")
    await graph_svc._warm_series_once(session_factory=lambda: _WarmDb())
    assert len(calls) == 1
    assert {k[:2] for k in graph_svc._series_cache} == {("signal", "1d")}
    # Permintaan kedaluwarsa: gerbang menutup lagi.
    graph_svc._series_demand[("signal", "1d")] = (
        time.monotonic() - graph_svc._DEMAND_WINDOW_S - 1)
    graph_svc._series_cache.clear()
    await graph_svc._warm_series_once(session_factory=lambda: _WarmDb())
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_e324_4_stats_refresher_idle_without_demand(monkeypatch):
    sessions = []

    def factory():
        sessions.append(1)
        return _WarmDb()

    await graph_svc._refresh_stats_once(session_factory=factory)
    assert sessions == []
    # Sesudah permintaan stats: penyegar bekerja lagi.
    async def fake_by_olt(db):
        return ({"traffic": {}, "signal": {}},
                {"traffic": {}, "signal": {}})

    monkeypatch.setattr(graph_svc, "_compute_stats_by_olt", fake_by_olt)
    graph_svc._note_stats_demand()
    await graph_svc._refresh_stats_once(session_factory=factory)
    assert sessions == [1]


# ---------------------------------------------------------------- E324-5
# (D3 auditor: query attention dilewati saat armada sehat)

@pytest.mark.asyncio
async def test_e324_5_dashboard_skips_attention_when_healthy(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = User(username=f"t324d_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t324d_{tag}", host="192.0.2.125", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=27000 + seed % 6000, pon_port_count=1,
                  max_onu_per_port=128, is_active=True)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        healthy = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"T324D{tag}1", status="online",
                      config_state="success", auth_type="sn",
                      config_method="omci", wan_remote_access=False,
                      rx_power_dbm=-20.0)
        db.add(healthy)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id,
                              onus=[healthy.id])
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            with _StatementCounter("attention") as _unused:
                pass
            statements = []

            def _collect(_c, _cur, stmt, _p, _x, _m):
                statements.append(stmt)

            event.listen(engine.sync_engine, "before_cursor_execute",
                         _collect)
            try:
                out = await dashboard_service.summary(db, adm)
            finally:
                event.remove(engine.sync_engine,
                             "before_cursor_execute", _collect)
            assert out["attention"] == []
            assert out["attention_total"] == 0
            # Query halaman attention (subquery peringkat atas
            # onus) tidak ditembak: tidak ada statement yang
            # memilih peringkat perhatian.
            assert not any("rank" in s and "onus" in s
                           for s in statements)
        # ONU los muncul: attention kembali dibaca dan berisi.
        async with SessionLocal() as db:
            los = Onu(olt_id=ids.olt, pon_port_id=ids.pon, onu_index=2,
                      serial_number=f"T324D{tag}2", status="los",
                      config_state="success", auth_type="sn",
                      config_method="omci", wan_remote_access=False)
            db.add(los)
            await db.commit()
            ids.onus.append(los.id)
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            out = await dashboard_service.summary(db, adm)
            assert out["attention_total"] == 1
            assert [a["serial_number"] for a in out["attention"]] == [
                f"T324D{tag}2"]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids.onus)))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E324-6
# (D5 auditor: pratinjau hapus satu snapshot)

@pytest.mark.asyncio
async def test_e324_6_preview_delete_one_snapshot(monkeypatch):
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        adm = User(username=f"t324p_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t324p_{tag}", host="192.0.2.126", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=27000 + seed % 6000, pon_port_count=1,
                  max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T324P{tag}", status="online",
                  config_state="success", auth_type="sn",
                  config_method="omci", wan_remote_access=False)
        db.add(onu)
        await db.flush()
        db.add(OnuSignalHistory(onu_id=onu.id, rx_power_dbm=-20.0,
                                status="online", sampled_at=now))
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id,
                              onu=onu.id)
    try:
        statements = []

        def _collect(_c, _cur, stmt, _p, _x, _m):
            statements.append(stmt)

        wib_today = (now + timedelta(hours=7)).date()
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            event.listen(engine.sync_engine, "before_cursor_execute",
                         _collect)
            try:
                out = await graph_svc.preview_delete(
                    db, GraphDeleteRequest(
                        date_from=wib_today - timedelta(days=1),
                        date_to=wib_today, kinds=["signal", "traffic"],
                        olt_id=ids.olt), adm)
            finally:
                event.remove(engine.sync_engine,
                             "before_cursor_execute", _collect)
        assert out.deleted == {"signal": 1, "traffic": 0}
        assert out.total == 1
        # Karakteristik transaksi snapshot ditetapkan sebelum
        # hitungan per jenis mana pun.
        snap_idx = [i for i, s in enumerate(statements)
                    if "REPEATABLE READ" in s]
        count_idx = [i for i, s in enumerate(statements)
                     if "onu_signal_history" in s
                     or "onu_traffic_history" in s]
        assert snap_idx and count_idx
        assert min(snap_idx) < min(count_idx)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id == ids.onu))
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E324-7
# (D2 auditor: halaman log ter-scope probe lateral per OLT)

@pytest.mark.asyncio
async def test_e324_7_scoped_log_page_lateral_probe():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    base = datetime(2026, 11, 1, tzinfo=UTC)
    async with SessionLocal() as db:
        adm_a = User(username=f"t324la_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        adm_b = User(username=f"t324lb_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add_all([adm_a, adm_b])
        await db.flush()
        olt_a = Olt(name=f"t324la_{tag}", host="192.0.2.127",
                    vendor="zte", model="C320", cli_username="x",
                    cli_password_enc=b"x", snmp_community_enc=b"x",
                    owner_id=adm_a.id, cli_port=27000 + seed % 6000,
                    pon_port_count=1, max_onu_per_port=128)
        olt_b = Olt(name=f"t324lb_{tag}", host="192.0.2.128",
                    vendor="zte", model="C320", cli_username="x",
                    cli_password_enc=b"x", snmp_community_enc=b"x",
                    owner_id=adm_b.id, cli_port=27001 + seed % 6000,
                    pon_port_count=1, max_onu_per_port=128)
        db.add_all([olt_a, olt_b])
        await db.flush()
        logs = []
        # Log A lama (3 baris) + satu log tanpa OLT aktor A.
        for i in range(3):
            logs.append(ActivityLog(
                created_at=base + timedelta(minutes=i),
                user_id=adm_a.id, olt_id=olt_a.id,
                action="olt.update", entity_type="olt",
                entity_id=f"a{i}-{tag}", success=True))
        logs.append(ActivityLog(
            created_at=base + timedelta(minutes=10),
            user_id=adm_a.id, olt_id=None,
            action="zone.create", entity_type="zone",
            entity_id=f"own-{tag}", success=True))
        # Log B jauh lebih baru dan banyak: cakupan A jarang
        # di dekat ujung indeks global.
        for i in range(30):
            logs.append(ActivityLog(
                created_at=base + timedelta(days=20, minutes=i),
                user_id=adm_b.id, olt_id=olt_b.id,
                action="olt.update", entity_type="olt",
                entity_id=f"b{i}-{tag}", success=True))
        db.add_all(logs)
        await db.commit()
        ids = SimpleNamespace(a=adm_a.id, b=adm_b.id,
                              olt_a=olt_a.id, olt_b=olt_b.id,
                              logs=[l.id for l in logs])
    try:
        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            statements = []

            def _collect(_c, _cur, stmt, _p, _x, _m):
                statements.append(stmt)

            event.listen(engine.sync_engine, "before_cursor_execute",
                         _collect)
            try:
                rows, total = await activity_log_repo.search(
                    db, scope_olt_ids(adm_a), q=None, olt_id=None,
                    user_id=None, page=1, size=2, viewer_id=ids.a)
            finally:
                event.remove(engine.sync_engine,
                             "before_cursor_execute", _collect)
            # Halaman = dua log A terbaru (termasuk cabang
            # viewer tanpa OLT), total 4, tanpa log B.
            assert total == 4
            entity_ids = [r[0].entity_id for r in rows]
            assert entity_ids == [f"own-{tag}", f"a2-{tag}"]
            # Bentuk halaman adalah probe lateral per OLT,
            # bukan sapuan urut global berfilter scope.
            assert any("LATERAL" in s.upper() for s in statements)
            # Halaman kedua dan ekor tetap jujur.
            rows, total = await activity_log_repo.search(
                db, scope_olt_ids(adm_a), q=None, olt_id=None,
                user_id=None, page=2, size=2, viewer_id=ids.a)
            assert total == 4
            assert [r[0].entity_id for r in rows] == [
                f"a1-{tag}", f"a0-{tag}"]
            rows, total = await activity_log_repo.search(
                db, scope_olt_ids(adm_a), q=None, olt_id=None,
                user_id=None, page=9, size=2, viewer_id=ids.a)
            assert rows == [] and total == 4
            # Saringan kategori menilai cabang yang sama:
            # log zona A tidak masuk kategori olt.
            rows, total = await activity_log_repo.search(
                db, scope_olt_ids(adm_a), q=None, olt_id=None,
                user_id=None, category="olt", page=1, size=10,
                viewer_id=ids.a)
            assert total == 3
            assert all(r[0].olt_id == ids.olt_a for r in rows)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.id.in_(ids.logs)))
            await db.execute(delete(Olt).where(
                Olt.id.in_([ids.olt_a, ids.olt_b])))
            await db.execute(delete(User).where(
                User.id.in_([ids.a, ids.b])))
            await db.commit()


# ---------------------------------------------------------------- E324-8
# (D4 auditor: fallback mentah sesudah gerbang rollup kosong)

@pytest.mark.asyncio
async def test_e324_8_empty_rollup_fallback_reads_only_edge(monkeypatch):
    async def gates_ok(*_a, **_k):
        return True

    async def uncovered_empty(*_a, **_k):
        return []

    async def rollup_empty(*_a, **_k):
        return []

    raw_calls = []

    async def fake_raw(db, kind, start, end, onu_ids, bucket_min,
                       pon=None):
        raw_calls.append((start, end))
        return [("edge-row",)]

    monkeypatch.setattr(graph_svc, "_rollup_gates", gates_ok)
    monkeypatch.setattr(graph_svc, "_uncovered_onu_ids", uncovered_empty)
    monkeypatch.setattr(graph_svc, "_series_rows_rollup", rollup_empty)
    monkeypatch.setattr(graph_svc, "_series_rows_raw", fake_raw)
    start = datetime(2026, 12, 8, 4, 10, tzinfo=UTC)
    end = start + timedelta(days=30)
    rows, source = await graph_svc._series_rows_with_source(
        SimpleNamespace(), "signal", start, end, [1], 30)
    assert source == "raw" and rows == [("edge-row",)]
    # Mentah hanya membaca tepi parsial [start, ceil(start)),
    # bukan rentang 30 hari penuh kedua kalinya.
    assert raw_calls == [(start, graph_svc._ceil_bucket(start))]
    # Start selaras bucket: tidak ada tepi, tidak ada query.
    raw_calls.clear()
    aligned = graph_svc._ceil_bucket(start)
    rows, source = await graph_svc._series_rows_with_source(
        SimpleNamespace(), "signal", aligned, end, [1], 30)
    assert rows == [] and raw_calls == []
    # Gerbang gagal: fallback penuh seperti sebelumnya.
    async def gates_no(*_a, **_k):
        return False

    monkeypatch.setattr(graph_svc, "_rollup_gates", gates_no)
    rows, _source = await graph_svc._series_rows_with_source(
        SimpleNamespace(), "signal", start, end, [1], 30)
    assert raw_calls == [(start, end)]


# ---------------------------------------------------------------- F324
# Pin perilaku benar area lemah (bukan cacat): isolasi scope
# opsi tipe dan gerbang limit-nya.

@pytest.mark.asyncio
async def test_f324_type_options_scope_isolation_and_limit_gate():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm_a = User(username=f"t324fa_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        adm_b = User(username=f"t324fb_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add_all([adm_a, adm_b])
        await db.flush()
        olt_b = Olt(name=f"t324fb_{tag}", host="192.0.2.129",
                    vendor="zte", model="C320", cli_username="x",
                    cli_password_enc=b"x", snmp_community_enc=b"x",
                    owner_id=adm_b.id, cli_port=27000 + seed % 6000,
                    pon_port_count=1, max_onu_per_port=128)
        db.add(olt_b)
        await db.flush()
        pon = PonPort(olt_id=olt_b.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt_b.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"T324F{tag}", status="online",
                  config_state="success", auth_type="sn",
                  config_method="omci", wan_remote_access=False,
                  onu_type=f"ONLYB-{tag}")
        db.add(onu)
        await db.commit()
        ids = SimpleNamespace(a=adm_a.id, b=adm_b.id, olt=olt_b.id,
                              pon=pon.id, onu=onu.id)
    try:
        from app.core.exceptions import ValidationAppError

        async with SessionLocal() as db:
            adm_a = await db.get(User, ids.a)
            adm_b = await db.get(User, ids.b)
            rows_b, total_b = await onu_service.list_onu_type_options(
                db, adm_b, limit=10, offset=0)
            assert rows_b == [f"ONLYB-{tag}"] and total_b == 1
            # Tipe tenant lain tidak bocor ke opsi Admin A.
            rows_a, total_a = await onu_service.list_onu_type_options(
                db, adm_a, limit=10, offset=0)
            assert f"ONLYB-{tag}" not in rows_a
            assert total_a == len(rows_a)
            # Gerbang limit service: 0 dan di atas plafon 422,
            # bukan potongan diam-diam.
            with pytest.raises(ValidationAppError):
                await onu_service.list_onu_type_options(
                    db, adm_b, limit=0, offset=0)
            with pytest.raises(ValidationAppError):
                await onu_service.list_onu_type_options(
                    db, adm_b, limit=1001, offset=0)
            with pytest.raises(ValidationAppError):
                await onu_service.list_onu_type_options(
                    db, adm_b, limit=10, offset=-1)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id == ids.onu))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(
                User.id.in_([ids.a, ids.b])))
            await db.commit()


@pytest.mark.asyncio
async def test_f324_devices_empty_first_page():
    requests = []
    client = _acs_client(_paged_handler([], requests))
    assert await client.list_devices() == []
    assert len(requests) == 1


# ---------------------------------------------------------------- E324-9
# (C4 auditor: bukti egress VLAN batch lintas OLT)

@pytest.mark.asyncio
async def test_e324_9_egress_batch_two_statements_across_olts():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = User(username=f"t324e_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olts = {}
        pons = {}
        for suffix in ("a", "b"):
            olt = Olt(name=f"t324e_{tag}{suffix}", host="192.0.2.130",
                      vendor="zte", model="C320", cli_username="x",
                      cli_password_enc=b"x", snmp_community_enc=b"x",
                      owner_id=adm.id,
                      cli_port=27000 + seed % 6000 + ord(suffix),
                      pon_port_count=1, max_onu_per_port=128)
            db.add(olt)
            await db.flush()
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            olts[suffix] = olt
            pons[suffix] = pon
        vlans = {}
        for key, suffix, number in (("a100", "a", 100), ("a200", "a", 200),
                                    ("b300", "b", 300), ("b400", "b", 400)):
            vlan = Vlan(olt_id=olts[suffix].id, vlan_id=number,
                        name=f"t324e{tag}{key}", uplink_ports={})
            db.add(vlan)
            await db.flush()
            vlans[key] = vlan
        onus = [Onu(olt_id=olts["a"].id, pon_port_id=pons["a"].id,
                    onu_index=1, serial_number=f"T324E{tag}A1",
                    status="online", config_state="success",
                    auth_type="sn", config_method="omci",
                    wan_remote_access=False,
                    vlan_id=vlans["a100"].id, service_vlan_ids=None)]
        # Lima ONU berbagi service VLAN 200: bukti service
        # cukup satu nomor DISTINCT, bukan lima baris JSONB.
        for i in range(2, 7):
            onus.append(Onu(
                olt_id=olts["a"].id, pon_port_id=pons["a"].id,
                onu_index=i, serial_number=f"T324E{tag}A{i}",
                status="online", config_state="success",
                auth_type="sn", config_method="omci",
                wan_remote_access=False, service_vlan_ids=[200, 999]))
        onus.append(Onu(
            olt_id=olts["b"].id, pon_port_id=pons["b"].id, onu_index=1,
            serial_number=f"T324E{tag}B1", status="online",
            config_state="success", auth_type="sn",
            config_method="omci", wan_remote_access=False,
            service_vlan_ids=[300]))
        db.add_all(onus)
        await db.commit()
        ids = SimpleNamespace(
            adm=adm.id, olts=[o.id for o in olts.values()],
            pons=[p.id for p in pons.values()],
            vlans=[v.id for v in vlans.values()],
            onus=[o.id for o in onus])
    try:
        async with SessionLocal() as db:
            rows = [(await db.get(Vlan, vid)) for vid in ids.vlans]
            statements = []

            def _collect(_c, _cur, stmt, _p, _x, _m):
                statements.append(stmt)

            event.listen(engine.sync_engine, "before_cursor_execute",
                         _collect)
            try:
                verdict = await onu_service.vlan_egress_map(db, rows)
            finally:
                event.remove(engine.sync_engine,
                             "before_cursor_execute", _collect)
            by_number = {row.vlan_id: verdict[row.id] for row in rows}
            assert by_number == {100: True, 200: True,
                                 300: True, 400: False}
            egress_stmts = [s for s in statements if "onus" in s]
            # Dua statement total untuk dua OLT, bukan 2K.
            assert len(egress_stmts) == 2, egress_stmts
            # Bukti service dinilai dari nomor DISTINCT hasil
            # ledakan JSONB di SQL, bukan daftar utuh per ONU.
            assert any("jsonb_array_elements_text" in s
                       for s in egress_stmts)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Onu).where(Onu.id.in_(ids.onus)))
            await db.execute(delete(Vlan).where(Vlan.id.in_(ids.vlans)))
            await db.execute(delete(PonPort).where(
                PonPort.id.in_(ids.pons)))
            await db.execute(delete(Olt).where(Olt.id.in_(ids.olts)))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E324-10
# (C6 auditor: antrean pending dan cap pindai satu snapshot)

@pytest.mark.asyncio
async def test_e324_10_pending_page_one_snapshot():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    now = datetime.now(UTC)
    scan_at = now - timedelta(minutes=5)
    async with SessionLocal() as db:
        adm = User(username=f"t324u_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t324u_{tag}", host="192.0.2.131", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=27000 + seed % 6000, pon_port_count=1,
                  max_onu_per_port=128, is_active=True)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        pending = UnconfiguredOnu(
            olt_id=olt.id, pon_port_id=pon.id,
            serial_number=f"T324U{tag}",
            first_seen_at=now - timedelta(hours=1),
            last_seen_at=scan_at)
        job = Job(job_type="sync_unconfigured", status="success",
                  olt_id=olt.id, created_at=scan_at,
                  finished_at=scan_at, result={"seen": 1})
        db.add_all([pending, job])
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id, pon=pon.id,
                              pending=pending.id, job=job.id)
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            statements = []

            def _collect(_c, _cur, stmt, _p, _x, _m):
                statements.append(stmt)

            event.listen(engine.sync_engine, "before_cursor_execute",
                         _collect)
            try:
                rows, total, last_scan_at = \
                    await onu_service.list_pending_page(
                        db, None, adm, limit=1000, offset=0)
            finally:
                event.remove(engine.sync_engine,
                             "before_cursor_execute", _collect)
            assert total == 1 and len(rows) == 1
            assert rows[0].serial_number == f"T324U{tag}"
            assert rows[0].last_scan_at == scan_at
            assert last_scan_at == scan_at
            # Snapshot ditetapkan sebelum bacaan antrean mana
            # pun, jadi cap tidak bisa berasal dari pindai
            # yang commit sesudah antrean dibaca.
            snap_idx = [i for i, s in enumerate(statements)
                        if "REPEATABLE READ" in s]
            queue_idx = [i for i, s in enumerate(statements)
                         if "unconfigured_onus" in s]
            assert snap_idx and queue_idx
            assert min(snap_idx) < min(queue_idx)
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(UnconfiguredOnu).where(
                UnconfiguredOnu.id == ids.pending))
            await db.execute(delete(Job).where(Job.id == ids.job))
            await db.execute(delete(PonPort).where(PonPort.id == ids.pon))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


# ---------------------------------------------------------------- E324-11
# (C5 auditor: tick SSE bersama per scope)

@pytest.mark.asyncio
async def test_e324_11_sse_changed_keys_shared_tick():
    await _require_db()
    cache = getattr(job_service, "_changed_cache", None)
    if cache is not None:
        cache.clear()
    since = datetime.now(UTC) - timedelta(minutes=35)
    statements = []

    def _collect(_c, _cur, stmt, _p, _x, _m):
        if "FROM jobs" in stmt:
            statements.append(stmt)

    event.listen(engine.sync_engine, "before_cursor_execute", _collect)
    try:
        first = await job_service._changed_keys(since, None)
        after_first = len(statements)
        second = await job_service._changed_keys(since, None)
        after_second = len(statements)
        # Tick kedua dalam interval yang sama dilayani
        # pindaian bersama: nol statement jobs tambahan.
        assert after_first >= 1
        assert after_second == after_first
        assert second == first
        # Jendela lebih awal dari entri bersama melebarkan
        # pindaian berikutnya, bukan menyajikan subset.
        await job_service._changed_keys(
            since - timedelta(minutes=10), None)
        assert len(statements) > after_second
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute",
                     _collect)
        if cache is not None:
            cache.clear()


# ---------------------------------------------------------------- F324-2
# (auditor F: gerbang tulis save-config sesudah scope)

@pytest.mark.asyncio
async def test_f324_2_save_config_out_of_scope_404_when_writes_off(
        monkeypatch):
    monkeypatch.setattr(
        olt_service.settings, "allow_write_commands", False)
    admin = SimpleNamespace(id=1, role="admin", admin_id=None)

    async def missing(_db, _olt_id, _user):
        raise NotFoundError("OLT not found")

    monkeypatch.setattr(olt_service, "get_olt_for_action", missing)
    # OLT hantu/tenant lain: 404 kontrak scope, bukan 403
    # berisi keadaan konfigurasi global.
    with pytest.raises(NotFoundError):
        await olt_service.enqueue_olt_job(
            object(), 999999, "save_olt_config", admin)

    async def found(_db, olt_id, _user):
        return SimpleNamespace(id=olt_id)

    monkeypatch.setattr(olt_service, "get_olt_for_action", found)
    # Kontrol dalam scope: gerbang tulis tetap 403.
    with pytest.raises(ForbiddenError):
        await olt_service.enqueue_olt_job(
            object(), 7, "save_olt_config", admin)


# ---------------------------------------------------------------- F324-5
# Pin plafon cache Graph Data dan batas hapus 366 hari.

def test_f324_5_bounded_cache_store_fresh_eviction():
    cache = {}
    base = time.monotonic()
    for i in range(300):
        graph_svc._bounded_cache_store(
            cache, i, (base + i, "titik"), ttl_s=3600.0)
    assert len(cache) == graph_svc._CACHE_MAX_ENTRIES == 256
    assert 299 in cache and 0 not in cache


def test_f324_5_delete_window_366_days():
    from zoneinfo import ZoneInfo

    today = datetime.now(ZoneInfo("Asia/Jakarta")).date()
    start, end = graph_svc._window(today - timedelta(days=365), today)
    assert (end - start).days == 366
    with pytest.raises(ValidationAppError):
        graph_svc._window(today - timedelta(days=366), today)


# ---------------------------------------------------------------- F324-4
# Pin penjaga Superadmin terakhir.

@pytest.mark.asyncio
async def test_f324_4_last_superadmin_guard():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        sa_a = User(username=f"t324sa_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        sa_b = User(username=f"t324sb_{tag}", full_name=tag,
                    password_hash="x", role="superadmin")
        db.add_all([sa_a, sa_b])
        await db.commit()
        ids = SimpleNamespace(a=sa_a.id, b=sa_b.id)
    try:
        # Dua Superadmin aktif: demote B lolos.
        async with SessionLocal() as db:
            actor = await db.get(User, ids.a)
            out = await user_service.update_user(
                db, ids.b, UserUpdate(role="admin"), actor)
            assert out.role == "admin"
        async with SessionLocal() as db:
            active = await user_repo.count_active_superadmins(db)
        if active != 1:
            pytest.skip(
                "DB bersama memuat Superadmin aktif lain; "
                "prasyarat pin tidak terpenuhi")
        # A kini Superadmin aktif terakhir: demote ditolak.
        async with SessionLocal() as db:
            actor = await db.get(User, ids.a)
            with pytest.raises(ConflictError):
                await user_service.update_user(
                    db, ids.a, UserUpdate(role="admin"), actor)
            await db.rollback()
        # Sesi Superadmin kedua (B sebelum demote-nya commit
        # terbaca sesi lain) menonaktifkan/menghapus A:
        # penjaga yang sama menolak keduanya.
        actor_b = User(id=ids.b, username=f"t324sb_{tag}",
                       full_name=tag, password_hash="x",
                       role="superadmin", admin_id=None)
        async with SessionLocal() as db:
            with pytest.raises(ConflictError):
                await user_service.update_user(
                    db, ids.a, UserUpdate(is_active=False), actor_b)
            await db.rollback()
        async with SessionLocal() as db:
            with pytest.raises(ConflictError):
                await user_service.delete_user(db, ids.a, actor_b)
            await db.rollback()
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(ActivityLog).where(
                ActivityLog.user_id.in_([ids.a, ids.b])))
            await db.execute(delete(User).where(
                User.id.in_([ids.a, ids.b])))
            await db.commit()


# ---------------------------------------------------------------- F324-3
# Pin ekor kosong daftar ber-total (jobs + profil TR-069).

@pytest.mark.asyncio
async def test_f324_3_jobs_tail_keeps_total():
    await _require_db()
    tag = _tag()
    seed = int(tag, 16)
    async with SessionLocal() as db:
        adm = User(username=f"t324j_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        await db.flush()
        olt = Olt(name=f"t324j_{tag}", host="192.0.2.132", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=adm.id,
                  cli_port=27000 + seed % 6000, pon_port_count=1,
                  max_onu_per_port=128)
        db.add(olt)
        await db.flush()
        jobs = [Job(job_type="sync_unconfigured", status="success",
                    olt_id=olt.id) for _ in range(3)]
        db.add_all(jobs)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id, olt=olt.id,
                              jobs=[j.id for j in jobs])
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            scope = scope_olt_ids(adm)
            rows, total = await job_service.list_jobs_with_total(
                db, scope, limit=2, offset=10)
            assert rows == [] and total == 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(ids.jobs)))
            await db.execute(delete(Olt).where(Olt.id == ids.olt))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()


@pytest.mark.asyncio
async def test_f324_3_tr069_profiles_tail_keeps_total():
    await _require_db()
    tag = _tag()
    async with SessionLocal() as db:
        adm = User(username=f"t324t_{tag}", full_name=tag,
                   password_hash="x", role="admin")
        db.add(adm)
        profiles = [Tr069Profile(
            name=f"t324t{tag}-{i}", acs_url="http://acs.test")
            for i in range(3)]
        db.add_all(profiles)
        await db.commit()
        ids = SimpleNamespace(adm=adm.id,
                              profiles=[p.id for p in profiles])
    try:
        async with SessionLocal() as db:
            adm = await db.get(User, ids.adm)
            _rows, total = await tr069_service.list_profiles_page(
                db, adm, limit=2, offset=0)
            rows, tail_total = await tr069_service.list_profiles_page(
                db, adm, limit=2, offset=total + 10)
            assert rows == [] and tail_total == total >= 3
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Tr069Profile).where(
                Tr069Profile.id.in_(ids.profiles)))
            await db.execute(delete(User).where(User.id == ids.adm))
            await db.commit()
