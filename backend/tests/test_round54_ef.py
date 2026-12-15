"""Tes putaran 54 area E/F: enqueue bulk ramping + racun bulk, kunci OLT
satu pernyataan, cek pasangan ramping, Detail ONU ramping, ujung stats
satu pernyataan, ambang rx_warn astext.

Cacat utama yang dipaku (terbukti probe Postgres putaran 54):
enqueue_bulk membaca baris detail sembilan join + entitas Olt penuh
per item, dan satu item konflik (job aktif sudah ada) memicu
rollback+expunge_all yang mengedaluarsakan objek User sehingga item
berikutnya gagal DetachedInstanceError sebagai "Gagal tak terduga"
alih-alih antre. Perbaikan: semua bacaan gerbang diselesaikan
sebelum loop sebagai Value polos (resolusi serial satu query,
keadaan OLT satu query, himpunan job authorize aktif satu query,
pembukti egress per OLT, potret profile/VLAN), loop only menilai
Value polos itu lalu menembak enqueue pusat.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.core.rbac import scope_olt_ids
from app.core.signal import olt_signal_warn_dbm
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.speed_profile import SpeedProfile
from app.models.tr069 import Tr069Profile
from app.models.user import User
from app.models.vlan import Vlan
from app.repositories import job_repo, olt_repo, onu_repo
from app.services import graph_data_service, job_service, onu_service


async def _require_db() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


class _QueryCounter:
    """Hitung statement SQL yang benar-benar dikirim ke Postgres
    (pola test_round5_perf / test_round45_ef)."""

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


def _tag() -> str:
    return uuid.uuid4().hex[:8]


async def _seed(tag: str) -> SimpleNamespace:
    """Superadmin + dua OLT + PON + ONU success/configuring/ambigu/huruf-kecil."""
    base_port = 21000 + int(tag, 16) % 15000
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        admin = User(username=f"r54_{tag}", full_name=tag, password_hash="x",
                     role="superadmin")
        db.add(admin)
        await db.flush()

        def _olt(name: str, port: int) -> Olt:
            return Olt(name=name, host="192.0.2.54", vendor="zte", model="C320",
                       cli_username="x", cli_password_enc=b"x",
                       snmp_community_enc=b"x", owner_id=admin.id,
                       pon_port_count=16, cli_port=port)

        olt_a = _olt(f"r54a_{tag}", base_port)
        olt_b = _olt(f"r54b_{tag}", base_port + 1)
        db.add_all([olt_a, olt_b])
        await db.flush()
        pon_a = PonPort(olt_id=olt_a.id, slot=1, port=1)
        pon_b = PonPort(olt_id=olt_b.id, slot=1, port=1)
        db.add_all([pon_a, pon_b])
        await db.flush()

        def _onu(olt_id, pon_id, index, serial, state="success", **kw):
            return Onu(olt_id=olt_id, pon_port_id=pon_id, onu_index=index,
                       serial_number=serial, name=serial, status="online",
                       config_state=state, **kw)

        onus = [_onu(olt_a.id, pon_a.id, i + 1, f"R54{tag}OK{i:02d}")
                for i in range(12)]
        conf = _onu(olt_a.id, pon_a.id, 30, f"R54{tag}CONF", state="configuring")
        conf_free = _onu(olt_a.id, pon_a.id, 31, f"R54{tag}CNF2",
                         state="configuring")
        amb_a = _onu(olt_a.id, pon_a.id, 32, f"R54{tag}AMB")
        amb_b = _onu(olt_b.id, pon_b.id, 1, f"R54{tag}AMB")
        low = _onu(olt_a.id, pon_a.id, 33, f"r54{tag}low")
        # MIX: satu baris persis kanonis (huruf besar penuh), satu
        # huruf kecil, untuk membuktikan eksak menang atas fallback
        mix_a = _onu(olt_a.id, pon_a.id, 34, f"R54{tag.upper()}MIX")
        mix_b = _onu(olt_b.id, pon_b.id, 2, f"r54{tag}mix")
        empty_vlans = _onu(olt_a.id, pon_a.id, 35, f"R54{tag}EVL",
                           service_vlan_ids=[])
        db.add_all([*onus, conf, conf_free, amb_a, amb_b, low, mix_a, mix_b,
                    empty_vlans])
        await db.flush()
        # histori traffic untuk stats: dua sampel berjarak jelas
        db.add_all([
            OnuTrafficHistory(onu_id=onus[0].id, sampled_at=now - timedelta(days=3),
                              in_octets=1, out_octets=2, in_bps=100, out_bps=50),
            OnuTrafficHistory(onu_id=onus[0].id, sampled_at=now - timedelta(hours=1),
                              in_octets=3, out_octets=4, in_bps=200, out_bps=60),
        ])
        await db.commit()
    return SimpleNamespace(
        admin_id=admin.id, olt_a=olt_a.id, olt_b=olt_b.id,
        pon_a=pon_a.id, pon_b=pon_b.id,
        ok_ids=[o.id for o in onus],
        ok_serials=[o.serial_number for o in onus],
        conf_id=conf.id, conf_serial=conf.serial_number,
        conf_free_id=conf_free.id, conf_free_serial=conf_free.serial_number,
        amb_serial=amb_a.serial_number, low_serial=low.serial_number,
        mix_serial=mix_a.serial_number, mix_a_id=mix_a.id,
        empty_vlan_id=empty_vlans.id, empty_vlan_serial=empty_vlans.serial_number,
        now=now)


async def _cleanup(seed: SimpleNamespace) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(Job).where(
            Job.olt_id.in_([seed.olt_a, seed.olt_b])))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(seed.ok_ids)))
        await db.execute(delete(Onu).where(
            Onu.olt_id.in_([seed.olt_a, seed.olt_b])))
        await db.execute(delete(PonPort).where(
            PonPort.olt_id.in_([seed.olt_a, seed.olt_b])))
        await db.execute(delete(Olt).where(Olt.id.in_([seed.olt_a, seed.olt_b])))
        await db.execute(delete(User).where(User.id == seed.admin_id))
        await db.commit()


@pytest.fixture
async def seeded():
    await _require_db()
    seed = await _seed(_tag())
    yield seed
    await _cleanup(seed)


async def _user(db, seed) -> User:
    return await db.get(User, seed.admin_id)


# --- E-54-1: racun bulk + resolusi massal ------------------------------------


async def test_bulk_conflict_does_not_poison_following_items(seeded):
    """Regresi racun bulk: item konflik di tengah is not boleh membuat
    item sah sesudahnya gagal "tak terduga"."""
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        conflict_serial = seeded.ok_serials[1]
        # job reboot pending untuk item tengah: enqueue bulk-nya konflik
        await job_service.enqueue(
            db, "reboot_onu", olt_id=seeded.olt_a,
            onu_id=seeded.ok_ids[1], created_by=user.id)
        await db.commit()
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        out = await onu_service.enqueue_bulk(
            db, [seeded.ok_serials[0], conflict_serial, seeded.ok_serials[2],
                 seeded.ok_serials[3]], "reboot_onu", user)
    assert out[0]["job_id"] is not None and out[0]["error"] is None
    assert out[1]["job_id"] is None and "pending/running" in out[1]["error"]
    assert out[2]["job_id"] is not None and out[2]["error"] is None
    assert out[3]["job_id"] is not None and out[3]["error"] is None


async def test_bulk_statement_count_and_no_full_entity_loads(seeded):
    """Bulk 10 reboot: resolusi satu query, tanpa muatan entitas Onu
    is full (auth_password_enc) di statement mana pun."""
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        with _QueryCounter() as counter:
            out = await onu_service.enqueue_bulk(
                db, seeded.ok_serials[:10], "reboot_onu", user)
    assert all(i["job_id"] is not None for i in out)
    assert not any("auth_password_enc" in s for s in counter.statements), \
        counter.statements
    assert not any("pppoe_password_enc" in s for s in counter.statements)
    # resolusi (1) + keadaan OLT (1) + per item kunci 3 + pasangan 1
    # + INSERT 1 = 52; bentuk lama 7 per item = 70.
    assert counter.count <= 52, counter.statements


async def test_resolve_enqueue_targets_semantics(seeded):
    from app.core.serial import normalize_serial

    amb = normalize_serial(seeded.amb_serial)
    ok0 = normalize_serial(seeded.ok_serials[0])
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        scope = scope_olt_ids(user)
        targets, ambiguous = await onu_repo.resolve_enqueue_targets(
            db, [seeded.low_serial, seeded.amb_serial, seeded.mix_serial,
                 seeded.ok_serials[0], "R54TIDAKADA"], scope)
    # huruf kecil tersimpan ter-resolusi lewat fallback upper
    assert targets[normalize_serial(seeded.low_serial)].serial_number == \
        seeded.low_serial
    # serial kembar antar-OLT ambigu, bukan memilih sembarang
    assert amb in ambiguous
    assert amb not in targets
    # eksak menang atas fallback: R54..MIX eksak di OLT A, r54..mix di B
    assert targets[seeded.mix_serial].id == seeded.mix_a_id
    assert targets[ok0].olt_id == seeded.olt_a
    assert "R54TIDAKADA" not in targets and "R54TIDAKADA" not in ambiguous


async def test_bulk_delete_gate_uses_authorize_active_set(seeded):
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        # authorize aktif untuk ONU configuring pertama
        await job_service.enqueue(
            db, "authorize_onu", olt_id=seeded.olt_a,
            onu_id=seeded.conf_id, created_by=user.id)
        await db.commit()
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        out = await onu_service.enqueue_bulk(
            db, [seeded.conf_serial, seeded.conf_free_serial],
            "delete_onu", user, payload={"reason": "pelanggan_berhenti"})
    assert out[0]["job_id"] is None
    assert "Authorize for this ONU is still running" in out[0]["error"]
    assert out[1]["job_id"] is not None and out[1]["error"] is None


async def test_bulk_set_onu_vlan_egress_provers(seeded):
    """Egress bulk: pembukti ONU lain meloloskan; pembukti diri sendiri
    (service_vlan_ids contains VLAN itu) is not meloloskan."""
    tag = _tag()
    vlan_no = 3000 + int(tag, 16) % 500
    async with SessionLocal() as db:
        vlan = Vlan(vlan_id=vlan_no, name=f"r54-{tag}", type="internet",
                    olt_id=seeded.olt_a, is_active=True)
        db.add(vlan)
        await db.flush()
        vlan_id = vlan.id
        # ONU pembukti: vlan utama = VLAN ini
        prover = await db.get(Onu, seeded.ok_ids[5])
        prover.vlan_id = vlan_id
        # ONU diri: service list memuat VLAN ini tetapi utama bukan
        self_onu = await db.get(Onu, seeded.ok_ids[6])
        self_onu.service_vlan_ids = [vlan_no]
        await db.commit()
    try:
        async with SessionLocal() as db:
            user = await _user(db, seeded)
            out = await onu_service.enqueue_bulk(
                db, [seeded.ok_serials[0]], "set_onu_vlan", user,
                payload={"vlan_id": vlan_id})
        assert out[0]["job_id"] is not None and out[0]["error"] is None
        # cabut pembukti: kini hanya ONU diri yang "membuktikan"
        async with SessionLocal() as db:
            prover = await db.get(Onu, seeded.ok_ids[5])
            prover.vlan_id = None
            await db.commit()
        async with SessionLocal() as db:
            user = await _user(db, seeded)
            out = await onu_service.enqueue_bulk(
                db, [seeded.ok_serials[6]], "set_onu_vlan", user,
                payload={"vlan_id": vlan_id})
        assert out[0]["job_id"] is None
        assert "has no uplink port" in out[0]["error"]
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.olt_id == seeded.olt_a))
            await db.execute(delete(Vlan).where(Vlan.id == vlan_id))
            await db.commit()


# --- E-54-2/3/4: enqueue satuan, kunci OLT, cek pasangan ---------------------


async def test_enqueue_single_slim_and_semantics(seeded):
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        with _QueryCounter() as counter:
            job_id = await onu_service.enqueue_onu_job(
                db, seeded.ok_serials[0], "reboot_onu", user)
        assert job_id > 0
        assert not any("auth_password_enc" in s for s in counter.statements)
        with pytest.raises(ValidationAppError, match="more than one OLT"):
            await onu_service.enqueue_onu_job(db, seeded.amb_serial,
                                              "reboot_onu", user)
        with pytest.raises(NotFoundError):
            await onu_service.enqueue_onu_job(db, "R54TIDAKADA",
                                              "reboot_onu", user)


async def test_lock_olt_reads_fresh_state_under_lock(seeded):
    """Kunci OLT satu pernyataan populate_existing: is_active yang
    berubah after entitas termuat sesi ini terbaca segar di bawah
    kunci, not potret identity map pra-kunci."""
    async with SessionLocal() as db:
        olt = await db.get(Olt, seeded.olt_a)
        assert olt.is_active is True
        async with SessionLocal() as other:
            row = await other.get(Olt, seeded.olt_a)
            row.is_active = False
            await other.commit()
        locked = await olt_repo.lock_olt(db, seeded.olt_a, timeout_ms=1000)
        assert locked is not None and locked.is_active is False
        await db.rollback()


async def test_enqueue_pairing_check_slim(seeded):
    async with SessionLocal() as db:
        with _QueryCounter() as counter:
            with pytest.raises(ValidationAppError, match="belongs to OLT"):
                await job_service.enqueue(
                    db, "reboot_onu", olt_id=seeded.olt_b,
                    onu_id=seeded.ok_ids[0], created_by=seeded.admin_id)
        assert any("SELECT onus.olt_id" in " ".join(s.split())
                   for s in counter.statements), counter.statements
        assert not any("auth_password_enc" in s for s in counter.statements)


# --- E-54-5: Detail ONU ramping ------------------------------------------------


async def test_detail_empty_service_vlans_skips_vlan_query(seeded):
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        with _QueryCounter() as counter:
            detail = await onu_service.get_onu_by_id(
                db, seeded.empty_vlan_id, user)
    assert detail.service_vlans == []
    assert counter.count == 1, counter.statements


async def test_detail_tr069_profile_name_only(seeded):
    async with SessionLocal() as db:
        prof = Tr069Profile(name="R54-ACS", acs_url="http://192.0.2.1:7547",
                            username="acs", password_enc=b"rahasia")
        db.add(prof)
        await db.flush()
        onu = await db.get(Onu, seeded.ok_ids[0])
        onu.tr069_profile_id = prof.id
        await db.commit()
        prof_id = prof.id
    try:
        async with SessionLocal() as db:
            user = await _user(db, seeded)
            with _QueryCounter() as counter:
                detail = await onu_service.get_onu_by_id(
                    db, seeded.ok_ids[0], user)
        assert detail.tr069_profile_name == "R54-ACS"
        assert not any("acs_url" in s for s in counter.statements)
        assert not any("tr069_profiles.password_enc" in s
                       for s in counter.statements)
    finally:
        async with SessionLocal() as db:
            onu = await db.get(Onu, seeded.ok_ids[0])
            onu.tr069_profile_id = None
            await db.execute(delete(Tr069Profile).where(Tr069Profile.id == prof_id))
            await db.commit()


# --- E-54-6/7: stats edges + ambang rx_warn ------------------------------------


async def test_graph_stats_edges_single_statement(seeded):
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        with _QueryCounter() as counter:
            stats = await graph_data_service.stats(db, user)
    by_kind = {s.kind: s for s in stats}
    traffic = by_kind["traffic"]
    assert traffic.rows >= 2
    assert traffic.oldest_at is not None and traffic.newest_at is not None
    assert traffic.oldest_at < traffic.newest_at
    # per jenis: count (mungkin cache) + edges 1 + ukuran 1; bentuk
    # lama edges 2 pernyataan per jenis -> total 8.
    assert counter.count <= 6, counter.statements


def test_signal_warn_value_parity_dict_vs_text():
    """Koersi ambang dari teks JSONB (`->>`) identik dengan dari dict
    settings for semua bentuk Value tersimpan."""
    from app.core.signal import signal_warn_dbm_value
    cases = [
        (-27.5, "-27.5"), ("-27.5", "-27.5"), (-30, "-30"), (0, "0"),
        (5, "5"), (-50, "-50"), (None, None), ("abc", "abc"),
        (True, "true"), (False, "false"), ({"x": 1}, '{"x": 1}'),
        ([1, 2], "[1, 2]"), ("", ""),
    ]
    for stored, text_form in cases:
        assert signal_warn_dbm_value(text_form) == \
            olt_signal_warn_dbm({"signal_warn_dbm": stored}), stored


async def test_rx_warn_thresholds_reads_only_warn_key(seeded):
    async with SessionLocal() as db:
        olt = await db.get(Olt, seeded.olt_a)
        olt.settings = {"signal_warn_dbm": -27.5, "lain": {"besar": [1] * 50}}
        await db.commit()
    async with SessionLocal() as db:
        with _QueryCounter() as counter:
            thresholds = await onu_repo._rx_warn_thresholds(db, None)
    assert thresholds[seeded.olt_a] == -27.5
    assert any("->>" in s for s in counter.statements), counter.statements


async def test_bulk_apply_speed_profile_uses_snapshot(seeded):
    """Potret profile bulk: profile OLT A meloloskan ONU A dan menolak
    ONU B per item, dengan satu muatan speed_profiles (pra-cek), bukan
    db.get per item."""
    tag = _tag()
    async with SessionLocal() as db:
        profile = SpeedProfile(
            name=f"r54-dn-{tag}", direction="download", speed_kbps=10000,
            olt_id=seeded.olt_a, device_profile_id="R54_DN", is_active=True)
        db.add(profile)
        b_onu = Onu(olt_id=seeded.olt_b, pon_port_id=seeded.pon_b,
                    onu_index=7, serial_number=f"R54{tag}B1",
                    name="b1", status="online", config_state="success")
        db.add(b_onu)
        await db.commit()
        profile_id, b_serial = profile.id, b_onu.serial_number
    try:
        async with SessionLocal() as db:
            user = await _user(db, seeded)
            with _QueryCounter() as counter:
                out = await onu_service.enqueue_bulk(
                    db, [seeded.ok_serials[0], b_serial],
                    "apply_speed_profile", user,
                    payload={"download_speed_profile_id": profile_id})
        assert out[0]["job_id"] is not None and out[0]["error"] is None
        assert out[1]["job_id"] is None
        assert "not found for this OLT" in out[1]["error"]
        loads = [s for s in counter.statements if "speed_profiles" in s]
        assert len(loads) == 1, loads
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(
                Job.olt_id.in_([seeded.olt_a, seeded.olt_b])))
            await db.execute(delete(SpeedProfile).where(
                SpeedProfile.id == profile_id))
            await db.commit()


async def test_enqueue_diagnostic_slim(seeded):
    """Diagnostik memakai resolusi ramping: tanpa muatan entitas Onu
    is full (auth_password_enc) di statement mana pun."""
    async with SessionLocal() as db:
        user = await _user(db, seeded)
        with _QueryCounter() as counter:
            job_id = await onu_service.enqueue_diagnostic(
                db, seeded.ok_serials[0], "status", user)
    assert job_id > 0
    assert not any("auth_password_enc" in s for s in counter.statements), \
        counter.statements
    # resolusi 1 + keadaan OLT 1 + kunci advisory 1 + job aktif 1 +
    # enqueue (kunci OLT 3 + pasangan 1 + INSERT 1) = 9, ditambah
    # 2 SET LOCAL lock_timeout dari pengerasan kunci putaran
    # sesudahnya (penghitung menangkapnya sebagai statement).
    assert counter.count <= 11, counter.statements


# --- gerbang nilai polos (unit) -------------------------------------------------


def test_olt_state_gate_messages():
    gate = onu_service._require_olt_state
    with pytest.raises(NotFoundError):
        gate({}, 9)
    with pytest.raises(NotFoundError):
        gate({9: (True, datetime.now(UTC))}, 9)
    with pytest.raises(ConflictError, match="inactive"):
        gate({9: (False, None)}, 9)
    gate({9: (True, None)}, 9)


def test_gate_values_branches():
    gate = onu_service._check_onu_job_gate_values
    # resync boleh dari failed, tidak dari configuring
    gate(config_state="failed", onu_index=None, authorize_active=False,
         job_type="resync_onu")
    with pytest.raises(ConflictError):
        gate(config_state="configuring", onu_index=None,
             authorize_active=False, job_type="resync_onu")
    # delete: configuring + authorize aktif ditolak; tanpa authorize lolos
    with pytest.raises(ConflictError, match="Authorize"):
        gate(config_state="configuring", onu_index=1, authorize_active=True,
             job_type="delete_onu")
    gate(config_state="configuring", onu_index=1, authorize_active=False,
         job_type="delete_onu")
    with pytest.raises(ConflictError):
        gate(config_state="initial", onu_index=None, authorize_active=False,
             job_type="delete_onu")
    # cabang umum menuntut success + index
    with pytest.raises(ConflictError):
        gate(config_state="success", onu_index=None, authorize_active=False,
             job_type="reboot_onu")
    gate(config_state="success", onu_index=3, authorize_active=False,
         job_type="reboot_onu")
    # replace boleh dari failed
    gate(config_state="failed", onu_index=None, authorize_active=False,
         job_type="replace_onu")
