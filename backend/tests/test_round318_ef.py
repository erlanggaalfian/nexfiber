"""Putaran 318 area E (kinerja) + F (tes).

E318-1: GET /api/onus/pending membayar probe cap pindai dua
kali per muat (OLT halaman lalu seluruh OLT aktif agregat
header) dan gerbang filter OLT dua kali. list_pending_page
menilai gerbang sekali dan probe LATERAL sekali atas OLT
aktif ter-scope; cap per baris dan agregat header diturunkan
dari peta yang sama.

E318-2: filter Logs olt_id+user_id dinilai dua probe
berurutan (require_olt_filter lalu probe pengguna). Satu
statement UNION ALL berlabel (pola _validate_job_filters
putaran 117), urutan galat 404 yang sama.

E318-3: penanda has_raw memakai length(text) yang
mendetoast datum raw penuh per baris halaman, mengalahkan
batas substr kepala raw. Irisan substr(col, 1, 1) mengambil
satu karakter dari TOAST; semantik kosong/terisi sama.

E318-4: Configured tanpa q dengan sortir tanpa indeks
urutan (customer/olt_rx/status/last_seen) menilai
_apply_filters dua kali (CTE halaman + CTE total) padahal
halamannya memang memindai + mengurutkan seluruh himpunan
terfilter. Himpunan termaterialisasi seperti jalur q;
sortir serial/rx mempertahankan berhenti-di-LIMIT.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import NotFoundError
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.repositories import activity_log_repo, onu_repo
from app.services import (activity_log_service, olt_service,
                          onu_service, onu_traffic_history_service)

NOW = datetime(2026, 12, 11, 21, 0, tzinfo=UTC)


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.fixture(autouse=True)
async def _require_db():
    if not await _db_up():
        pytest.skip("Postgres unreachable")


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


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _seed_admin(db, tag: str) -> User:
    # Admin (bukan Superadmin): scope-nya hanya OLT miliknya,
    # jadi hitungan tidak tercemar baris tes lain di DB bersama.
    admin = User(username=f"r318_{tag}", full_name=tag,
                 password_hash="x", role="admin", is_active=True)
    db.add(admin)
    await db.flush()
    return admin


async def _seed_olt(db, tag: str, suffix: str, owner_id: int,
                    *, is_active: bool = True):
    olt = Olt(name=f"r318_{tag}{suffix}", host="192.0.2.118",
              vendor="zte", model="C320", cli_username="x",
              cli_password_enc=b"x", snmp_community_enc=b"x",
              owner_id=owner_id, pon_port_count=16, is_active=is_active,
              cli_port=34000 + int(tag, 16) % 8000 + ord(suffix[0]))
    db.add(olt)
    await db.flush()
    pon = PonPort(olt_id=olt.id, slot=1, port=1)
    db.add(pon)
    await db.flush()
    return olt, pon


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = list((await db.execute(
            select(Olt.id).where(
                Olt.name.like(f"r318_{tag}%")))).scalars())
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Job).where(
            Job.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Olt).where(
            Olt.id.in_(olt_ids or [0])))
        await db.execute(delete(User).where(
            User.username.like(f"r318_{tag}%")))
        await db.commit()


def _scan_job(olt_id: int, at: datetime) -> Job:
    return Job(job_type="sync_unconfigured", status="success",
               olt_id=olt_id, created_at=at, finished_at=at,
               result={"seen": 1})


# --- E318-1: halaman pending + agregat cap satu probe -----------------------

async def test_pending_page_satu_probe_cap_semantik_utuh():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt_a, pon_a = await _seed_olt(db, tag, "a", admin.id)
            olt_b, _pon_b = await _seed_olt(db, tag, "b", admin.id)
            olt_c, _pon_c = await _seed_olt(
                db, tag, "c", admin.id, is_active=False)
            t_a = NOW - timedelta(hours=2)
            t_b = NOW - timedelta(minutes=10)
            t_c = NOW - timedelta(minutes=1)
            db.add_all([
                _scan_job(olt_a.id, t_a),
                _scan_job(olt_b.id, t_b),
                # OLT nonaktif: cap-nya membeku, bukan agregat.
                _scan_job(olt_c.id, t_c),
                UnconfiguredOnu(
                    olt_id=olt_a.id, pon_port_id=pon_a.id,
                    serial_number=f"ZTEG{tag.upper()}",
                    first_seen_at=NOW - timedelta(hours=3),
                    last_seen_at=NOW - timedelta(hours=2)),
            ])
            await db.commit()
            # Id ditangkap sebagai int seperti parameter path
            # router: snapshot pending (putaran 324) me-rollback
            # sesi sehingga atribut entitas kedaluwarsa.
            olt_a_id = olt_a.id
            # Prasyarat jalur produksi: user termuat jalur auth
            # dalam sesi yang sama (snapshot pending putaran
            # 324 menyalin viewer darinya tanpa statement
            # tambahan selama atributnya termuat).
            await db.refresh(admin)
            with _QueryCounter() as counter:
                rows, total, last_scan_at = \
                    await onu_service.list_pending_page(
                        db, None, admin, limit=1000, offset=0)
            assert total == 1 and len(rows) == 1
            # Cap per baris dari OLT halamannya; agregat header
            # dari OLT aktif termuda (B), bukan OLT nonaktif C.
            assert rows[0].last_scan_at == t_a
            assert last_scan_at == t_b
            lateral = [s for s in counter.statements
                       if "LATERAL" in s.upper()]
            assert len(lateral) == 1, counter.statements
            # CTE daftar dan probe cap atas subquery OLT aktif
            # dalam satu statement (putaran 574: probe cap
            # menumpang baris pembawa total sebagai peta jsonb).
            assert counter.count == 1, counter.statements
            # Antrean kosong (offset ekor): agregat tetap terbawa.
            rows, total, last_scan_at = \
                await onu_service.list_pending_page(
                    db, None, admin, limit=1000, offset=50)
            assert rows == [] and total == 1
            assert last_scan_at == t_b
            # Filter OLT eksplisit: agregat menyempit ke OLT itu
            # dan gerbang filter hanya dinilai sekali (probe
            # OLT satu statement, bukan dua rangkaian lama).
            # Snapshot pending melepaskan objek admin asal dari
            # sesi (putaran 328 E328-1), jadi muat ulang lewat
            # get, bukan refresh objek lepas.
            admin = await db.get(User, admin.id)
            with _QueryCounter() as filtered:
                rows, total, last_scan_at = \
                    await onu_service.list_pending_page(
                        db, olt_a_id, admin, limit=1000, offset=0)
            assert last_scan_at == t_a
            assert rows[0].last_scan_at == t_a
            # Gerbang, CTE, dan probe cap satu statement
            # (putaran 574); rangkaian lama membayar 6 (gerbang
            # dan probe cap masing-masing dua kali).
            assert filtered.count == 1, filtered.statements
    finally:
        await _cleanup(tag)


# --- E318-2: probe filter Logs satu statement --------------------------------

async def test_logs_filter_ganda_satu_statement_urutan_galat():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, _pon = await _seed_olt(db, tag, "a", admin.id)
            actor = User(username=f"r318_{tag}u", full_name="aktor",
                         password_hash="x", role="user",
                         admin_id=admin.id, is_active=True)
            db.add(actor)
            await db.flush()
            db.add(ActivityLog(
                created_at=NOW, user_id=actor.id, olt_id=olt.id,
                action=f"onu.r318_{tag}", entity_type="onu",
                entity_id="1", success=True))
            await db.commit()
            with _QueryCounter() as counter:
                page = await activity_log_service.search_logs(
                    db, admin, q=None, olt_id=olt.id,
                    user_id=actor.id, category=None, since=None,
                    until=None, page=1, size=10)
            assert page.total == 1
            # Probe gerbang filter = statement UNION ALL
            # berkolom label; statement pencarian sendiri kini
            # juga UNION ALL cabang probe lateral per OLT
            # (putaran 324 E) dan bukan probe gerbang.
            probes = [s for s in counter.statements
                      if "UNION ALL" in s.upper()
                      and "AS label" in s]
            assert len(probes) == 1, counter.statements
            # Gerbang gabungan + set_config penalaan paralel +
            # statement pencarian (bentuk lama: 4, dua probe).
            assert counter.count == 3, counter.statements
            # OLT hantu menang atas pengguna hantu (urutan lama).
            with pytest.raises(NotFoundError, match="OLT not found"):
                await activity_log_service.search_logs(
                    db, admin, q=None, olt_id=olt.id + 999999,
                    user_id=actor.id + 999999, category=None,
                    since=None, until=None, page=1, size=10)
            with pytest.raises(NotFoundError, match="User .* not found"):
                await activity_log_service.search_logs(
                    db, admin, q=None, olt_id=olt.id,
                    user_id=actor.id + 999999, category=None,
                    since=None, until=None, page=1, size=10)
    finally:
        await _cleanup(tag)


# --- E318-3: has_raw irisan substr, semantik sama -----------------------------

async def test_has_raw_irisan_substr_semantik_sama():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, tag, "a", admin.id)
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                      serial_number=f"ZTEG{tag.upper()}",
                      status="online", config_state="success")
            db.add(onu)
            await db.flush()
            cases = [
                ("r318-null", None, None, False),
                ("r318-kosong", "", "", False),
                ("r318-cmd", "show run", None, True),
                ("r318-out", None, "x" * 9000, True),
            ]
            for i, (action, cmd, out, _exp) in enumerate(cases):
                db.add(ActivityLog(
                    created_at=NOW - timedelta(hours=4 - i),
                    user_id=admin.id, olt_id=olt.id, onu_id=onu.id,
                    action=action, entity_type="onu",
                    entity_id=str(onu.id), success=True,
                    raw_command=cmd, raw_output=out))
            await db.commit()
            with _QueryCounter() as counter:
                rows, total = await onu_repo.logs_with_total(
                    db, onu.id, limit=10)
            assert total == 4
            by_action = {r[0].action: r[2] for r in rows}
            assert by_action == {c[0]: c[3] for c in cases}
            sql = " ".join(counter.statements)
            assert "substr(activity_logs.raw_command" in sql
            assert "length(activity_logs.raw_command)" not in sql
            assert "length(activity_logs.raw_output)" not in sql
            # Daftar Logs global memakai definisi yang sama.
            with _QueryCounter() as global_counter:
                grows, gtotal = await activity_log_repo.search(
                    db, None, q=None, olt_id=olt.id, user_id=None,
                    page=1, size=10, viewer_id=admin.id)
            assert gtotal == 4
            g_by_action = {r[0].action: r[6] for r in grows}
            assert g_by_action == {c[0]: c[3] for c in cases}
            gsql = " ".join(global_counter.statements)
            assert "length(activity_logs.raw_command)" not in gsql
    finally:
        await _cleanup(tag)


# --- E318-4: sortir tanpa indeks urutan termaterialisasi ---------------------

async def test_configured_sortir_tanpa_indeks_materialized():
    tag = _tag()
    try:
        async with SessionLocal() as db:
            admin = await _seed_admin(db, tag)
            olt, pon = await _seed_olt(db, tag, "a", admin.id)
            seed = [
                ("online", "Budi", NOW - timedelta(hours=5)),
                ("los", None, NOW - timedelta(hours=1)),
                ("online", "Andi", NOW - timedelta(hours=3)),
                ("offline", None, NOW - timedelta(hours=2)),
                ("online", "Budi", NOW - timedelta(hours=4)),
            ]
            onus = []
            for i, (status, customer, seen) in enumerate(seed, 1):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                          onu_index=i,
                          serial_number=f"ZTEG{tag.upper()}{i}",
                          status=status, config_state="success",
                          customer_name=customer, last_seen_at=seen)
                db.add(onu)
                onus.append(onu)
            await db.commit()
            ids = [o.id for o in onus]

            async def _search(sort, page, size=2, **kw):
                return await onu_repo.search(
                    db, None, q=None, olt_id=olt.id, pon_port_id=None,
                    state=None, download_speed_profile_id=None,
                    upload_speed_profile_id=None, sort=sort,
                    page=page, size=size, **kw)

            # Sortir status: materialisasi + urutan (status, id)
            # utuh lintas halaman, tanpa duplikat/hilang.
            with _QueryCounter() as counter:
                page1, total = await _search("status", 1)
            assert total == 5
            sql = " ".join(counter.statements)
            assert "MATERIALIZED" in sql.upper(), sql
            page2, _ = await _search("status", 2)
            page3, _ = await _search("status", 3)
            got = [r[0].id for r in page1 + page2 + page3]
            # Urutan enum Postgres mengikuti urutan deklarasi
            # onu_status, bukan alfabet.
            rank = {"online": 0, "offline": 1, "los": 2,
                    "dying_gasp": 3, "power_off": 4, "unknown": 5}
            expected = [o.id for o in sorted(
                onus, key=lambda o: (rank[o.status], o.id))]
            assert got == expected
            assert sorted(got) == sorted(ids)
            # Sortir customer: NULL terakhir, seri nama dipecah
            # id, lintas halaman sama persis.
            with _QueryCounter() as cust_counter:
                cpage1, ctotal = await _search("customer", 1)
            assert ctotal == 5
            assert "MATERIALIZED" in " ".join(
                cust_counter.statements).upper()
            cpage2, _ = await _search("customer", 2)
            cpage3, _ = await _search("customer", 3)
            cgot = [r[0].id for r in cpage1 + cpage2 + cpage3]
            cexpected = [o.id for o in sorted(
                onus,
                key=lambda o: (o.customer_name is None,
                               o.customer_name or "", o.id))]
            assert cgot == cexpected
            # Filter status pada sortir tanpa indeks: saringan
            # dinilai sekali (satu kemunculan predikat status
            # IN pada statement), total tetap jujur.
            with _QueryCounter() as fcounter:
                fpage, ftotal = await _search(
                    "-last_seen", 1, size=10, status=["online"])
            assert ftotal == 3
            assert [r[0].id for r in fpage] == [
                o.id for o in sorted(
                    (o for o in onus if o.status == "online"),
                    key=lambda o: o.last_seen_at, reverse=True)]
            fsql = " ".join(fcounter.statements)
            assert "MATERIALIZED" in fsql.upper()
            # Sortir serial (berindeks urutan) tanpa q: jalur
            # berhenti-di-LIMIT lama utuh, tanpa materialisasi.
            with _QueryCounter() as scounter:
                spage, stotal = await _search("serial", 1)
            assert stotal == 5 and len(spage) == 2
            assert "MATERIALIZED" not in " ".join(
                scounter.statements).upper()
    finally:
        await _cleanup(tag)


# --- E318-5: sampler tidak membaca pengaturan yang dibuang -------------------

async def test_sampler_boot_interval_tanpa_baca_pengaturan(monkeypatch):
    svc = onu_traffic_history_service
    calls = []

    async def _settings(db):
        calls.append("read")
        return {"traffic_sample_minutes": 30}

    monkeypatch.setattr(olt_service, "get_advanced_settings", _settings)
    # Potret boot terpasang (keadaan worker produksi): batas
    # delta dari potret, DB pengaturan tidak disentuh.
    monkeypatch.setattr(svc, "_boot_interval_minutes", 7)
    got = await svc._sample_max_delta_s(db=None)
    assert got == svc.max_delta_s_for(7)
    assert calls == []
    # Tanpa potret boot (jalur tes/panggilan langsung):
    # pengaturan segar tetap dibaca seperti sebelumnya.
    monkeypatch.setattr(svc, "_boot_interval_minutes", None)
    got = await svc._sample_max_delta_s(db=None)
    assert got == svc.max_delta_s_for(30)
    assert calls == ["read"]
