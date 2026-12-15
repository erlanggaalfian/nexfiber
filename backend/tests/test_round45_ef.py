"""Tes putaran 45 area E/F: batch histori traffic (E-16) + F15.

E-16: `POST /api/onus/traffic/history/batch` supaya Graph Data tidak
menembak 12 request histori per halaman. Yang dipaku:
- titik batch per serial identik dengan endpoint satuan, mentah (24h)
  maupun terkeranjang (30d), karena keduanya lewat _points_by_onu;
- serial Admin lain, serial is not ada, dan serial ambigu menjawab
  titik kosong tanpa 404 dan tanpa membocorkan keberadaan;
- validasi badan: 1..12 serial, format serial sama dengan SerialPath
  satuan, range only empat Value sah -> 422;
- duplikat (termasuk varian huruf yang kanonisnya sama) satu entri,
  urutan mengikuti kemunculan pertama;
- jumlah statement konstan: 12 serial is not menambah statement
  dibanding 2 serial (satu resolusi + satu query histori).

F15 (test-only): `_bps` jalur LIVE parametrik for wrap, reset, dan
dt is not sah; arah laju dingin read_live eksak (download 125000 octet,
upload 62500 octet dalam tepat 1 seconds -> 1.000.000 vs 500.000 bps,
rasio 2:1), not sekadar > 0.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, event, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError, ValidationAppError
from app.main import app
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.user import User
from app.services import onu_traffic_history_service as hsvc
from app.services import onu_traffic_service as svc


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


class _QueryCounter:
    """Hitung statement SQL yang benar-benar dikirim ke Postgres
    (pola test_round5_perf)."""

    def __init__(self):
        self.count = 0
        self.statements: list[str] = []

    def __enter__(self):
        def _count(_conn, _cursor, _statement, _params, _ctx, _many):
            if _statement.strip().upper().startswith(
                    ("BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT", "RELEASE")):
                return
            self.count += 1
            self.statements.append(_statement)

        self._fn = _count
        event.listen(engine.sync_engine, "before_cursor_execute", _count)
        return self

    def __exit__(self, *_exc):
        event.remove(engine.sync_engine, "before_cursor_execute", self._fn)
        return False


def _serial(tag: str, suffix: str) -> str:
    return f"R45{tag.upper()}{suffix}"


async def _seed(tag: str) -> SimpleNamespace:
    """Dua Admin, tiga OLT (dua milik Admin A supaya serial ambigu
    antar-OLT dalam satu scope bisa created), 12 ONU Admin A + 1 ONU
    ambigu kedua + 1 ONU huruf-kecil tersimpan + 1 ONU Admin B."""
    base_port = 20000 + int(tag, 16) % 20000
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        admin_a = User(username=f"r45a_{tag}", full_name=tag,
                       password_hash="x", role="admin")
        admin_b = User(username=f"r45b_{tag}", full_name=tag,
                       password_hash="x", role="admin")
        db.add_all([admin_a, admin_b])
        await db.flush()

        def _olt(name: str, owner_id: int, port: int) -> Olt:
            return Olt(name=name, host="192.0.2.45", vendor="zte", model="C320",
                       cli_username="x", cli_password_enc=b"x",
                       snmp_community_enc=b"x", owner_id=owner_id,
                       pon_port_count=16, cli_port=port)

        olt_a = _olt(f"r45a_{tag}", admin_a.id, base_port)
        olt_a2 = _olt(f"r45a2_{tag}", admin_a.id, base_port + 1)
        olt_b = _olt(f"r45b_{tag}", admin_b.id, base_port + 2)
        db.add_all([olt_a, olt_a2, olt_b])
        await db.flush()
        pon_a = PonPort(olt_id=olt_a.id, slot=1, port=1)
        pon_a2 = PonPort(olt_id=olt_a2.id, slot=1, port=1)
        pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
        db.add_all([pon_a, pon_a2, pon_b])
        await db.flush()

        def _onu(olt_id: int, pon_id: int, index: int, serial: str) -> Onu:
            return Onu(olt_id=olt_id, pon_port_id=pon_id, onu_index=index,
                       serial_number=serial, name=serial)

        onus_a = [_onu(olt_a.id, pon_a.id, i + 1, _serial(tag, f"A{i + 1:02d}"))
                  for i in range(12)]
        amb_serial = _serial(tag, "AMB")
        amb1 = _onu(olt_a.id, pon_a.id, 20, amb_serial)
        amb2 = _onu(olt_a2.id, pon_a2.id, 1, amb_serial)
        low = _onu(olt_a.id, pon_a.id, 21, f"r45{tag}low")
        b1 = _onu(olt_b.id, pon_b.id, 1, _serial(tag, "B01"))
        db.add_all([*onus_a, amb1, amb2, low, b1])
        await db.flush()

        def _hist(onu_id: int, at: datetime, in_bps, out_bps, n: int = 1):
            return OnuTrafficHistory(
                onu_id=onu_id, sampled_at=at,
                in_octets=1000 * n, out_octets=2000 * n,
                in_bps=in_bps, out_bps=out_bps)

        # A01: tiga sampel mentah 24 jam (termasuk laju null per arah)
        # + keranjang 2 jam berumur 2 hari untuk rentang 30d.
        a1 = onus_a[0]
        db.add_all([
            _hist(a1.id, now - timedelta(minutes=15), 100, 200, 1),
            _hist(a1.id, now - timedelta(minutes=10), None, 300, 2),
            _hist(a1.id, now - timedelta(minutes=5), 400, None, 3),
        ])
        bucket_base = (now - timedelta(days=2)).replace(
            minute=0, second=0, microsecond=0)
        for i, v in enumerate([1000, 2000, 3000, 4000]):
            db.add(_hist(a1.id, bucket_base + timedelta(minutes=5 * i),
                         v, v * 2, 10 + i))
        db.add(_hist(a1.id, bucket_base + timedelta(hours=2), None, None, 20))
        # A02..A12: sampel segar berbeda supaya urutan/pengelompokan
        # per ONU benar-benar teruji, bukan daftar kosong semua.
        db.add_all([
            _hist(onus_a[1].id, now - timedelta(minutes=10), 500, 600, 1),
            _hist(onus_a[1].id, now - timedelta(minutes=5), 700, 800, 2),
        ])
        for i, onu in enumerate(onus_a[2:], start=3):
            db.add(_hist(onu.id, now - timedelta(minutes=5), 100 + i, 200 + i, i))
        db.add_all([
            _hist(amb1.id, now - timedelta(minutes=5), 111, 222, 1),
            _hist(amb2.id, now - timedelta(minutes=5), 333, 444, 1),
            _hist(low.id, now - timedelta(minutes=5), 555, 666, 1),
            _hist(b1.id, now - timedelta(minutes=5), 777, 888, 1),
        ])
        await db.commit()
    return SimpleNamespace(
        admin_a=admin_a, admin_b=admin_b,
        olt_ids=[olt_a.id, olt_a2.id, olt_b.id],
        pon_ids=[pon_a.id, pon_a2.id, pon_b.id],
        onu_ids=[o.id for o in [*onus_a, amb1, amb2, low, b1]],
        serials_a=[o.serial_number for o in onus_a],
        amb_serial=amb_serial, low_serial=f"r45{tag}low",
        low_canonical=_serial(tag, "LOW"), b_serial=b1.serial_number)


async def _cleanup(seed: SimpleNamespace) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(seed.onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(seed.onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.id.in_(seed.pon_ids)))
        await db.execute(delete(Olt).where(Olt.id.in_(seed.olt_ids)))
        await db.execute(delete(User).where(
            User.id.in_([seed.admin_a.id, seed.admin_b.id])))
        await db.commit()


def _points(item) -> list[dict]:
    return [p.model_dump() for p in item.points]


# ------------------------------------------------------------- paritas

async def test_batch_identik_satuan_mentah_dan_keranjang():
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            for range_ in ("24h", "30d"):
                batch = await hsvc.history_batch(
                    db, seed.serials_a[:2], range_, seed.admin_a)
                assert [i.serial_number for i in batch] == seed.serials_a[:2]
                for item in batch:
                    satuan = await hsvc.history(
                        db, item.serial_number, range_, seed.admin_a)
                    assert _points(item) == [p.model_dump() for p in satuan]
            # Isi konkretnya, bukan hanya kesamaan dua jalur kosong:
            raw = await hsvc.history_batch(
                db, seed.serials_a[:2], "24h", seed.admin_a)
            assert [(p.in_bps, p.out_bps) for p in raw[0].points] == [
                (100, 200), (None, 300), (400, None)]
            assert [(p.in_bps, p.out_bps) for p in raw[1].points] == [
                (500, 600), (700, 800)]
            bucketed = await hsvc.history_batch(
                db, seed.serials_a[:1], "30d", seed.admin_a)
            assert bucketed[0].points[0].in_bps == 2500  # rata-rata 1000..4000
            assert bucketed[0].points[0].out_bps == 5000
            assert bucketed[0].points[1].in_bps is None  # keranjang tanpa laju
            # Urutan respons mengikuti urutan permintaan, bukan urutan DB.
            reversed_batch = await hsvc.history_batch(
                db, [seed.serials_a[1], seed.serials_a[0]], "24h", seed.admin_a)
            assert [i.serial_number for i in reversed_batch] == [
                seed.serials_a[1], seed.serials_a[0]]
    finally:
        await _cleanup(seed)


async def test_batch_scope_dan_tidak_ditemukan_kosong_tanpa_404():
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        missing = _serial("deadbeef", "ZZZ")
        async with SessionLocal() as db:
            batch = await hsvc.history_batch(
                db, [seed.b_serial, missing, seed.serials_a[0]],
                "24h", seed.admin_a)
            assert [i.serial_number for i in batch] == [
                seed.b_serial, missing, seed.serials_a[0]]
            # Milik Admin lain dan not found tidak bisa dibedakan:
            # keduanya titik kosong, batch tidak gagal.
            assert batch[0].points == [] and batch[1].points == []
            assert len(batch[2].points) == 3
            # Jalur satuan untuk serial yang sama tetap 404 (semantik
            # scope tidak berubah, hanya bentuk jawaban batch yang beda).
            with pytest.raises(NotFoundError):
                await hsvc.history(db, seed.b_serial, "24h", seed.admin_a)
            with pytest.raises(NotFoundError):
                await hsvc.history(db, missing, "24h", seed.admin_a)
            # Pemiliknya sendiri tetap melihat titiknya lewat batch.
            own = await hsvc.history_batch(
                db, [seed.b_serial], "24h", seed.admin_b)
            assert [(p.in_bps, p.out_bps) for p in own[0].points] == [(777, 888)]
    finally:
        await _cleanup(seed)


async def test_batch_ambigu_kosong_satuan_menolak():
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            batch = await hsvc.history_batch(
                db, [seed.amb_serial, seed.serials_a[1]], "24h", seed.admin_a)
            # Ambigu antar dua OLT dalam scope: kosong, bukan memilih
            # salah satu ONU dan bukan menggagalkan batch.
            assert batch[0].points == []
            assert len(batch[1].points) == 2
            with pytest.raises(ValidationAppError):
                await hsvc.history(db, seed.amb_serial, "24h", seed.admin_a)
    finally:
        await _cleanup(seed)


async def test_batch_duplikat_satu_entri_urutan_pertama():
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        a1, a2 = seed.serials_a[0], seed.serials_a[1]
        async with SessionLocal() as db:
            batch = await hsvc.history_batch(
                db, [a1, a1, a2, a1], "24h", seed.admin_a)
            assert [i.serial_number for i in batch] == [a1, a2]
            # Varian huruf kanonisnya serial yang sama (semantik satuan
            # menormalisasi): satu entri, ejaan kemunculan pertama.
            variant = await hsvc.history_batch(
                db, [a1.lower(), a1], "24h", seed.admin_a)
            assert [i.serial_number for i in variant] == [a1.lower()]
            satuan = await hsvc.history(db, a1, "24h", seed.admin_a)
            assert _points(variant[0]) == [p.model_dump() for p in satuan]
    finally:
        await _cleanup(seed)


async def test_batch_fallback_huruf_kecil_tersimpan():
    """Baris lama berhuruf kecil: satuan men-resolusi lewat fallback
    upper(), batch must be menemukan ONU yang sama."""
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            batch = await hsvc.history_batch(
                db, [seed.low_canonical], "24h", seed.admin_a)
            satuan = await hsvc.history(
                db, seed.low_canonical, "24h", seed.admin_a)
            assert _points(batch[0]) == [p.model_dump() for p in satuan]
            assert [(p.in_bps, p.out_bps) for p in batch[0].points] == [(555, 666)]
    finally:
        await _cleanup(seed)


async def test_batch_statement_konstan_2_vs_12():
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        async with SessionLocal() as db:
            # Pemanasan: koneksi pool dan cache rencana tidak ikut terukur.
            await hsvc.history_batch(db, seed.serials_a[:2], "24h", seed.admin_a)
            with _QueryCounter() as two:
                batch2 = await hsvc.history_batch(
                    db, seed.serials_a[:2], "24h", seed.admin_a)
            with _QueryCounter() as twelve:
                batch12 = await hsvc.history_batch(
                    db, seed.serials_a, "24h", seed.admin_a)
            # Pemanasan bucket per cakupan (putaran 180 E): jalur
            # rollup membaca penanda kotor + probe + cakupan
            # ter-cache Graph Data, jadi hitungan terukur diambil
            # sesudah cache kedua cakupan hangat.
            await hsvc.history_batch(db, seed.serials_a[:2], "30d", seed.admin_a)
            await hsvc.history_batch(db, seed.serials_a, "30d", seed.admin_a)
            with _QueryCounter() as two_bucketed:
                await hsvc.history_batch(db, seed.serials_a[:2], "30d", seed.admin_a)
            with _QueryCounter() as twelve_bucketed:
                await hsvc.history_batch(db, seed.serials_a, "30d", seed.admin_a)
        assert len(batch2) == 2 and len(batch12) == 12
        assert all(item.points for item in batch12)
        # Mentah tepat dua statement (satu resolusi + satu histori)
        # berapa pun serialnya.
        assert two.count == 2, two.statements
        assert twelve.count == two.count, twelve.statements
        # Terkeranjang: hitungan sama untuk 2 dan 12 serial (tidak
        # ada query per serial) dan terbatas kecil: resolusi +
        # penanda kotor rollup + satu pembacaan histori (probe dan
        # cakupan ter-cache), atau resolusi + penanda + agregasi
        # mentah bila gerbang rollup menolak.
        assert twelve_bucketed.count == two_bucketed.count, \
            twelve_bucketed.statements
        assert twelve_bucketed.count <= 3, twelve_bucketed.statements
    finally:
        await _cleanup(seed)


# ---------------------------------------------------------------- HTTP

def _override_user(user: User) -> None:
    from app.core.deps import get_current_user

    app.dependency_overrides[get_current_user] = lambda: user


def _clear_user_override() -> None:
    from app.core.deps import get_current_user

    app.dependency_overrides.pop(get_current_user, None)


async def test_batch_http_200_scope_kosong_dan_range_default():
    await _require_db()
    seed = await _seed(uuid.uuid4().hex[:8])
    try:
        _override_user(seed.admin_a)
        try:
            async with AsyncClient(transport=ASGITransport(app=app),
                                   base_url="http://t") as client:
                # Tanpa range: default 24h, titik mentah A01.
                ok = await client.post(
                    "/api/onus/traffic/history/batch",
                    json={"serials": [seed.serials_a[0], seed.b_serial]})
                ranged = await client.post(
                    "/api/onus/traffic/history/batch",
                    json={"serials": [seed.serials_a[0]], "range": "30d"})
        finally:
            _clear_user_override()
        assert ok.status_code == 200
        body = ok.json()
        assert [i["serial_number"] for i in body] == [
            seed.serials_a[0], seed.b_serial]
        assert [(p["in_bps"], p["out_bps"]) for p in body[0]["points"]] == [
            (100, 200), (None, 300), (400, None)]
        assert body[1]["points"] == []  # Admin lain: 200 kosong, bukan 404
        assert ranged.status_code == 200
        assert ranged.json()[0]["points"][0]["in_bps"] == 2500
    finally:
        await _cleanup(seed)


async def test_batch_http_validasi_422():
    user = User(username="r45_val", full_name="v", password_hash="x", role="admin")
    user.id = 424245
    _override_user(user)
    try:
        async with AsyncClient(transport=ASGITransport(app=app),
                               base_url="http://t") as client:
            cases = [
                {"serials": [f"SERIAL{i:04d}" for i in range(13)]},  # > 12
                {"serials": []},  # kosong
                {"serials": ["ZTEG12345678"], "range": "1h"},  # range rusak
                {"serials": ["X" * 51]},  # melebihi SerialPath (50)
                {"serials": [""]},  # serial kosong
                {"serials": ["ZTEG12345678"], "extra": 1},  # field asing
                {"range": "24h"},  # serials hilang
            ]
            for payload in cases:
                resp = await client.post(
                    "/api/onus/traffic/history/batch", json=payload)
                assert resp.status_code == 422, (payload, resp.text)
    finally:
        _clear_user_override()


# ------------------------------------------------------------- F15 _bps

C32 = 1 << 32
C64 = 1 << 64


@pytest.mark.parametrize(("prev", "cur", "bits", "dt", "expected"), [
    (0, 125_000, 64, 1.0, 1_000_000),          # dasar: 125000 octet/detik
    (5_000_000, 5_000_000, 64, 10.0, 0),       # tidak bergerak = 0 nyata
    (C32 - 10, 15, 32, 1.0, 200),              # wrap 32: delta 25 octet
    (C64 - 10, 15, 64, 1.0, 200),              # wrap 64: delta 25 octet
    (C32 - 1_000, 0, 32, 10.0, 800),           # wrap wajar ke nol
    (C64 // 2, 100, 64, 1.0, None),            # reset: delta modulo raksasa
    (5_000_000_000_000, 0, 64, 1.0, None),     # reset ke nol dari nilai tinggi
    (1_000_000, 0, 32, 1.0, None),             # reset 32: laju mustahil > cap
    (0, 2_000_000_000, 64, 1.0, None),         # di atas cap fisik 10 Gbps
    (0, 100, 64, 0.0, None),                   # dt nol tidak pernah dibagi
    (0, 100, 64, -5.0, None),                  # dt negatif
    (0, 100, 64, 121.0, None),                 # jeda terlalu lama
])
def test_bps_parametrik(prev, cur, bits, dt, expected):
    assert svc._bps(prev, cur, bits, dt) == expected


# --------------------------------------------- F15 arah laju dingin LIVE

class Counter64(int):
    """Berperan sebagai tipe pysnmp Counter64 (deteksi lebar dari nama kelas)."""


class _FakeDb:
    async def commit(self):
        pass


async def test_read_live_arah_dingin_eksak(monkeypatch):
    """Jalur dingin read_live: download +125000 octet, upload +62500 octet
    dalam tepat 1,000 seconds terukur -> 1.000.000 vs 500.000 bps.
    Rasio dan direction is eksak, not sekadar keduanya > 0 (tertular
    tertukar download/upload akan gagal di sini)."""
    rx, tx = svc.OID_OLT_RX_OCTETS, svc.OID_OLT_TX_OCTETS
    ifindex = svc.encode_perf_ifindex(1, 6)
    onu_index = 11

    def rows(up: int, down: int) -> dict:
        # Baris serial posisi (putaran 103): LIVE memverifikasi
        # serial device pada posisi sebelum menjawab counter.
        serial_prefix = (
            f"{svc.OID_ONU_SERIAL}.{svc.encode_pon_ifindex(1, 6)}")
        return {
            f"{rx}.{ifindex}": [(f"{rx}.{ifindex}.{onu_index}", Counter64(up))],
            f"{tx}.{ifindex}": [(f"{tx}.{ifindex}.{onu_index}", Counter64(down))],
            serial_prefix: [(f"{serial_prefix}.{onu_index}", "TEST0001")],
        }

    state = {"t": 1000.0, "reads": 0}

    async def fake_walk(_self, base_oid, stop_oid=None):
        if base_oid.startswith(svc.OID_ONU_SERIAL):
            return rows(2_000, 8_000_000).get(base_oid, [])
        state["reads"] += 1
        if state["reads"] <= 2:  # bacaan pertama
            return rows(2_000, 8_000_000).get(base_oid, [])
        state["t"] = 1001.0  # bacaan kedua tepat 1 detik sesudahnya
        return rows(64_500, 8_125_000).get(base_oid, [])

    async def fake_get(_self, _oid):
        return None  # daun tidak didukung -> jalur walk yang dipaku

    async def get_traffic_target(_db, _serial, _scope):
        return (42, "TEST0001", onu_index, 1, 1, 6, "192.0.2.10", 161,
                b"enc", True, None, "2c")

    monkeypatch.setattr("app.repositories.onu_repo.get_traffic_target",
                        get_traffic_target)
    monkeypatch.setattr(svc, "decrypt_credential", lambda _b, _label=None: "public")
    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.bulkwalk",
                        fake_walk)
    monkeypatch.setattr("app.drivers.transport.snmp.SnmpTransport.get", fake_get)
    # Jam monotonik palsu hanya untuk modul service: cap waktu bacaan
    # pertama 1000.0, kedua 1001.0, jadi dt laju tepat 1 detik.
    monkeypatch.setattr(svc, "time", SimpleNamespace(
        monotonic=lambda: state["t"]))
    monkeypatch.setattr(svc, "LIVE_COLD_READ_GAP_S", 0.01)
    svc._live_cache.clear()
    svc._live_locks.clear()
    svc._live_prev.clear()
    svc._leaf_unsupported.clear()

    user = User(username="r45_live", full_name="l", password_hash="x", role="admin")
    user.id = 7
    sample = await svc.read_live(_FakeDb(), "TEST0001", user)
    assert sample.in_octets == "8125000"   # masuk ke ONU = download
    assert sample.out_octets == "64500"    # keluar dari ONU = upload
    assert sample.download_bps == 1_000_000
    assert sample.upload_bps == 500_000
    assert sample.download_bps == 2 * sample.upload_bps
